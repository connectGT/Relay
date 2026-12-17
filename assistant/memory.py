"""Hybrid local semantic memory, task-note auto-linking, and daily triage planner."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from assistant.database import Database


_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "your",
        "have",
        "will",
        "into",
        "about",
        "what",
        "when",
        "make",
        "keep",
        "note",
        "task",
        "reminder",
    }
)


def _normalize_token(tok: str) -> str:
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 4 and tok.endswith("ing"):
        return tok[:-3]
    if len(tok) > 4 and tok.endswith("ed"):
        return tok[:-2]
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def _hash_bucket(key: str, dims: int) -> tuple[int, float]:
    digest = hashlib.blake2b(key.encode("utf-8"), digest_size=8).digest()
    val = int.from_bytes(digest[:4], "little")
    sign = 1.0 if (digest[4] & 1) == 0 else -1.0
    return val % dims, sign


def embed_text(text: str, dims: int = 256) -> np.ndarray:
    """Compute an L2-normalized deterministic 256-dim semantic vector (words + char 3-grams)."""
    vec = np.zeros(dims, dtype=np.float32)
    cleaned = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not cleaned:
        return vec

    words = _TOKEN_RE.findall(cleaned)
    for raw_w in words:
        w = _normalize_token(raw_w)
        weight = 0.25 if w in _STOPWORDS else 1.0
        idx, sign = _hash_bucket(f"w:{w}", dims)
        vec[idx] += weight * sign
        if len(w) >= 4:
            for i in range(len(w) - 2):
                idx_g, sign_g = _hash_bucket(f"g:{w[i:i+3]}", dims)
                vec[idx_g] += (0.45 * weight) * sign_g

    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= norm
    return vec


def _entity_text_and_meta(entity_type: str, item: dict[str, Any]) -> tuple[str, str, str]:
    if entity_type == "note":
        tags = " ".join(item.get("tags") or [])
        text = f"{item['title']} {item['content']} {tags}"
        return text, item["title"], item["content"][:140]
    if entity_type == "task":
        text = f"{item['title']} {item.get('priority', '')}"
        return text, item["title"], f"{item.get('priority', 'medium')} priority task"
    text = str(item.get("message", ""))
    return text, text, f"Reminder at {item.get('remind_at', '')}"


def sync_entity_vectors(db: Database) -> dict[tuple[str, int], np.ndarray]:
    """Ensure SQLite vector BLOB cache matches all current notes, tasks, and reminders."""
    cached_rows = db.get_vector_rows()
    cached = {(r["entity_type"], int(r["entity_id"])): r for r in cached_rows}
    vectors: dict[tuple[str, int], np.ndarray] = {}

    sources: list[tuple[str, list[dict[str, Any]]]] = [
        ("note", db.search_notes()),
        ("task", db.list_tasks()),
        ("reminder", db.list_reminders(include_done=True)),
    ]

    for etype, items in sources:
        for item in items:
            eid = int(item["id"])
            text, _, _ = _entity_text_and_meta(etype, item)
            text_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
            row = cached.get((etype, eid))
            if row and row["text_hash"] == text_hash:
                vectors[(etype, eid)] = np.frombuffer(row["vector"], dtype=np.float32).copy()
            else:
                vec = embed_text(text)
                db.upsert_vector(etype, eid, text_hash, vec.tobytes())
                vectors[(etype, eid)] = vec

    return vectors


def _lexical_bonus(query: str, text: str) -> float:
    q_tokens = {_normalize_token(t) for t in _TOKEN_RE.findall(query.lower()) if t not in _STOPWORDS}
    if not q_tokens:
        return 0.0
    t_tokens = {_normalize_token(t) for t in _TOKEN_RE.findall(text.lower())}
    overlap = len(q_tokens & t_tokens)
    return 0.22 * (overlap / len(q_tokens))


def semantic_search(
    db: Database,
    query: str,
    top_k: int = 6,
    entity_types: tuple[str, ...] = ("note", "task", "reminder"),
) -> list[dict[str, Any]]:
    """Rank Notes, Tasks, and Reminders by semantic vector similarity + lexical stem overlap."""
    cleaned = query.strip()
    if not cleaned:
        return []

    q_vec = embed_text(cleaned)
    if float(np.linalg.norm(q_vec)) == 0.0:
        return []

    vectors = sync_entity_vectors(db)
    pools: dict[str, list[dict[str, Any]]] = {
        "note": db.search_notes() if "note" in entity_types else [],
        "task": db.list_tasks() if "task" in entity_types else [],
        "reminder": db.list_reminders(include_done=True) if "reminder" in entity_types else [],
    }

    scored: list[dict[str, Any]] = []
    for etype, items in pools.items():
        for item in items:
            eid = int(item["id"])
            vec = vectors.get((etype, eid))
            if vec is None:
                continue
            text, title, snippet = _entity_text_and_meta(etype, item)
            sim = float(np.dot(q_vec, vec))
            score = sim + _lexical_bonus(cleaned, text)
            if score < 0.16:
                continue
            scored.append(
                {
                    "entity_type": etype,
                    "id": eid,
                    "title": title,
                    "snippet": snippet,
                    "tags": item.get("tags", []) if etype == "note" else [],
                    "score": round(min(score, 0.99), 3),
                }
            )

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]


def attach_related_notes(
    db: Database,
    tasks: list[dict[str, Any]],
    notes: list[dict[str, Any]],
    max_links: int = 2,
    min_score: float = 0.2,
) -> list[dict[str, Any]]:
    """Attach semantically matched Note backlinks inside each Task dictionary."""
    if not tasks or not notes:
        return [{**t, "related_notes": []} for t in tasks]

    vectors = sync_entity_vectors(db)
    note_entries: list[tuple[dict[str, Any], np.ndarray, str]] = []
    for n in notes:
        vec = vectors.get(("note", int(n["id"])))
        if vec is not None:
            txt, _, _ = _entity_text_and_meta("note", n)
            note_entries.append((n, vec, txt))

    enriched: list[dict[str, Any]] = []
    for task in tasks:
        if task.get("status") == "done":
            enriched.append({**task, "related_notes": []})
            continue

        t_vec = vectors.get(("task", int(task["id"])))
        if t_vec is None:
            t_vec = embed_text(task["title"])
        matches: list[dict[str, Any]] = []
        for note, n_vec, n_txt in note_entries:
            score = float(np.dot(t_vec, n_vec)) + _lexical_bonus(task["title"], n_txt)
            if score >= min_score:
                matches.append(
                    {
                        "id": note["id"],
                        "title": note["title"],
                        "score": round(min(score, 0.99), 2),
                    }
                )
        matches.sort(key=lambda m: m["score"], reverse=True)
        enriched.append({**task, "related_notes": matches[:max_links]})
    return enriched


def build_daily_brief(db: Database, now: datetime | None = None) -> dict[str, Any]:
    """Generate morning triage brief, schedule collision warnings, and time-blocked plan."""
    current = (now or datetime.now()).replace(second=0, microsecond=0)
    active_rems = db.list_reminders(include_done=False)
    open_tasks = db.list_tasks(status="todo")
    overdue = [r for r in active_rems if r["is_overdue"]]

    # Parse reminder datetimes cleanly
    parsed_rems: list[tuple[datetime, dict[str, Any]]] = []
    for rem in active_rems:
        try:
            dt = datetime.fromisoformat(rem["remind_at"])
            parsed_rems.append((dt, rem))
        except ValueError:
            continue
    parsed_rems.sort(key=lambda pair: pair[0])

    collisions: list[dict[str, Any]] = []
    for idx in range(len(parsed_rems) - 1):
        dt1, r1 = parsed_rems[idx]
        dt2, r2 = parsed_rems[idx + 1]
        gap_min = int((dt2 - dt1).total_seconds() // 60)
        if 0 <= gap_min <= 45 and dt2 >= current - timedelta(hours=1):
            collisions.append(
                {
                    "type": "reminder_overlap",
                    "gap_minutes": gap_min,
                    "summary": (
                        f"'{r1['message']}' ({dt1.strftime('%H:%M')}) and "
                        f"'{r2['message']}' ({dt2.strftime('%H:%M')}) are {gap_min}m apart."
                    ),
                }
            )

    high_due_by_day: dict[str, list[str]] = {}
    for t in open_tasks:
        if t["priority"] == "high" and t.get("due_at"):
            day = str(t["due_at"])[:10]
            high_due_by_day.setdefault(day, []).append(t["title"])
    for day, titles in high_due_by_day.items():
        if len(titles) >= 2:
            collisions.append(
                {
                    "type": "high_priority_cluster",
                    "day": day,
                    "summary": f"{len(titles)} high-priority tasks share due date {day}: {', '.join(titles[:3])}.",
                }
            )

    # Greedily time-block top 5 open tasks starting at next 30-min boundary (or 09:00 tomorrow if after 21:00)
    if current.hour >= 21:
        slot = (current + timedelta(days=1)).replace(hour=9, minute=0)
    else:
        minute = 30 if current.minute < 30 else 0
        slot = current.replace(minute=minute) + (timedelta(hours=1) if minute == 0 else timedelta(0))

    blocked_windows = [(dt - timedelta(minutes=15), dt + timedelta(minutes=25)) for dt, _ in parsed_rems]
    schedule_blocks: list[dict[str, Any]] = []
    for task in open_tasks[:5]:
        duration = 45 if task["priority"] == "high" else 30
        attempts = 0
        while attempts < 24:
            slot_end = slot + timedelta(minutes=duration)
            clashes = any(not (slot_end <= b_start or slot >= b_end) for b_start, b_end in blocked_windows)
            if not clashes:
                break
            slot += timedelta(minutes=30)
            attempts += 1

        slot_end = slot + timedelta(minutes=duration)
        schedule_blocks.append(
            {
                "task_id": task["id"],
                "title": task["title"],
                "priority": task["priority"],
                "start": slot.isoformat(),
                "end": slot_end.isoformat(),
                "label": f"{slot.strftime('%a %H:%M')}–{slot_end.strftime('%H:%M')}",
                "duration_min": duration,
            }
        )
        slot = slot_end + timedelta(minutes=10)

    return {
        "generated_at": current.isoformat(),
        "overdue_count": len(overdue),
        "upcoming_count": len(active_rems) - len(overdue),
        "open_task_count": len(open_tasks),
        "collisions": collisions,
        "schedule_blocks": schedule_blocks,
    }
