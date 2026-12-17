"""Incremental WhatsApp chat (.zip / .txt / pasted) ingestion with deduplication."""

from __future__ import annotations

import hashlib
import io
import re
import shutil
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from assistant.agent import AssistantAgent, ToolEvent
from assistant.llm import LLMError, LocalRuleClient, ToolCall
from assistant.router import build_privacy_xray, classify_and_route, restore_pii
from assistant.tools import ToolRegistry, normalize_datetime


_INVISIBLE_CHARS_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\ufeff]")
_NBSP_RE = re.compile(r"[\u00a0\u202f]")

_IOS_LINE_RE = re.compile(
    r"^\[(?P<date>\d{1,4}[/\-.]\d{1,2}[/\-.]\d{1,4}),?\s+"
    r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?)\]\s*"
    r"(?P<rest>.*)$",
    re.I,
)
_ANDROID_LINE_RE = re.compile(
    r"^(?P<date>\d{1,4}[/\-.]\d{1,2}[/\-.]\d{1,4}),?\s+"
    r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?)\s*[-–]\s+"
    r"(?P<rest>.*)$",
    re.I,
)
_SENDER_BODY_RE = re.compile(r"^([^:]{1,80}?):\s+(.*)$", re.S)

_SYSTEM_NOISE_PATTERNS = (
    "messages and calls are end-to-end encrypted",
    "<media omitted>",
    "image omitted",
    "video omitted",
    "audio omitted",
    "sticker omitted",
    "document omitted",
    "gif omitted",
    "contact card omitted",
    "this message was deleted",
    "you deleted this message",
    "waiting for this message",
)

_ALLOWED_INGEST_TOOLS = ("create_task", "create_reminder", "save_note")


@dataclass(slots=True)
class ParsedMessage:
    sent_at: str
    sender: str
    body: str
    fingerprint: str

    def to_mark_dict(self) -> dict[str, str]:
        return {
            "fingerprint": self.fingerprint,
            "sender": self.sender,
            "sent_at": self.sent_at,
            "excerpt": self.body[:160],
        }


def _clean_text(text: str) -> str:
    cleaned = _INVISIBLE_CHARS_RE.sub("", text or "")
    return _NBSP_RE.sub(" ", cleaned)


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")


def _resolve_tesseract_cmd() -> str | None:
    cmd = shutil.which("tesseract")
    if cmd:
        return cmd
    default_win = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
    if default_win.exists():
        return str(default_win)
    return None


def _ocr_image_bytes(raw_bytes: bytes) -> str:
    """Extract text from an image screenshot locally using Pillow + Tesseract OCR."""
    try:
        import pytesseract
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise ValueError("Image OCR requires pillow and pytesseract.") from exc

    tess_cmd = _resolve_tesseract_cmd()
    if not tess_cmd:
        raise ValueError("Tesseract OCR binary was not found on this machine.")
    pytesseract.pytesseract.tesseract_cmd = tess_cmd

    img = Image.open(io.BytesIO(raw_bytes))
    img = ImageOps.exif_transpose(img).convert("L")
    if img.width < 1000:
        scale = 2
        img = img.resize((img.width * scale, img.height * scale), Image.Resampling.LANCZOS)
    img = ImageOps.autocontrast(img)
    img = ImageOps.expand(img, border=24, fill=255)
    return pytesseract.image_to_string(img).strip()


def _extract_pdf_text(raw_bytes: bytes) -> str:
    """Extract text from PDF documents (with local OCR fallback for scanned pages)."""
    try:
        import fitz
    except ImportError as exc:
        raise ValueError("PDF ingestion requires PyMuPDF.") from exc

    doc = fitz.open(stream=raw_bytes, filetype="pdf")
    try:
        pages_text = [page.get_text("text").strip() for page in doc]
        combined = "\n\n".join(t for t in pages_text if t).strip()
        if combined:
            return combined
        # Scanned/image-only PDF fallback
        ocr_chunks: list[str] = []
        for page in list(doc)[:5]:
            pix = page.get_pixmap(dpi=200)
            txt = _ocr_image_bytes(pix.tobytes("png"))
            if txt:
                ocr_chunks.append(txt)
        return "\n\n".join(ocr_chunks).strip()
    finally:
        doc.close()


def extract_chat_text_from_bytes(filename: str, raw_bytes: bytes) -> tuple[str, str]:
    """Read chat/document text from WhatsApp .zip, .txt, .pdf, or screenshot image."""
    name = (filename or "Uploaded File").strip()
    lower_name = name.lower()

    is_pdf = lower_name.endswith(".pdf") or raw_bytes[:4] == b"%PDF"
    if is_pdf:
        text = _extract_pdf_text(raw_bytes)
        if not text:
            raise ValueError("No readable text found inside the uploaded PDF.")
        return name, text

    is_image = lower_name.endswith(_IMAGE_EXTS) or raw_bytes[:4] == b"\x89PNG" or raw_bytes[:3] == b"\xff\xd8\xff"
    if is_image:
        text = _ocr_image_bytes(raw_bytes)
        if not text:
            raise ValueError("No readable text could be OCR-extracted from this image.")
        return name, text

    is_zip = lower_name.endswith(".zip") or raw_bytes[:4] == b"PK\x03\x04"
    if not is_zip:
        text = _decode_bytes(raw_bytes).strip()
        if not text:
            raise ValueError("Uploaded file is empty.")
        return name, text

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid or corrupted ZIP archive.") from exc

    with zf:
        txt_entries = [
            info
            for info in zf.infolist()
            if not info.is_dir()
            and not info.filename.startswith("__MACOSX/")
            and info.filename.lower().endswith(".txt")
            and info.file_size > 0
        ]
        if not txt_entries:
            raise ValueError("No WhatsApp .txt transcript found inside the ZIP archive.")

        # Prefer _chat.txt (iOS) or WhatsApp Chat*.txt first
        txt_entries.sort(
            key=lambda i: (
                0 if i.filename.rsplit("/", 1)[-1].lower() == "_chat.txt" else 1,
                i.filename.lower(),
            )
        )
        chunks: list[str] = []
        for entry in txt_entries:
            decoded = _decode_bytes(zf.read(entry.filename)).strip()
            if decoded:
                chunks.append(decoded)

    combined = "\n".join(chunks).strip()
    if not combined:
        raise ValueError("Extracted WhatsApp text inside the ZIP archive is empty.")
    return name, combined


def _is_system_noise(sender: str, body: str) -> bool:
    norm = re.sub(r"\s+", " ", (body or "").strip()).lower()
    if not norm or norm == "null":
        return True
    if any(pat in norm for pat in _SYSTEM_NOISE_PATTERNS):
        return True
    if not sender and any(
        kw in norm
        for kw in (
            "created group",
            "added ",
            "removed ",
            "left",
            "changed the subject",
            "changed this group",
            "security code changed",
            "joined using this group",
            "pinned a message",
        )
    ):
        return True
    return False


def _compute_fingerprint(sent_at: str, sender: str, body: str, occurrence: int) -> str:
    sent_norm = re.sub(r"\s+", " ", sent_at.strip().lower())
    sender_norm = re.sub(r"\s+", " ", sender.strip().lower())
    body_norm = re.sub(r"\s+", " ", body.strip().lower())
    raw = f"{sent_norm}|{sender_norm}|{body_norm}|{occurrence}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def parse_whatsapp_chat(raw_text: str) -> list[ParsedMessage]:
    """Parse Android, iOS, or pasted WhatsApp chat text into fingerprinted messages."""
    cleaned_raw = _clean_text(raw_text)
    raw_items: list[dict[str, str]] = []
    current: dict[str, str] | None = None

    for line in cleaned_raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        match = _IOS_LINE_RE.match(stripped) or _ANDROID_LINE_RE.match(stripped)
        if match:
            if current is not None:
                raw_items.append(current)
            sent_at = f"{match.group('date')}, {match.group('time')}"
            rest = match.group("rest").strip()
            sb = _SENDER_BODY_RE.match(rest)
            if sb:
                sender, body = sb.group(1).strip(), sb.group(2).strip()
            else:
                sender, body = "", rest
            current = {"sent_at": sent_at, "sender": sender, "body": body}
        elif current is not None:
            current["body"] = f"{current['body']}\n{stripped}"

    if current is not None:
        raw_items.append(current)

    # Fallback when user pastes lines directly without WhatsApp timestamps
    if not raw_items:
        for line in cleaned_raw.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            sb = _SENDER_BODY_RE.match(stripped)
            if sb:
                raw_items.append({"sent_at": "", "sender": sb.group(1).strip(), "body": sb.group(2).strip()})
            else:
                raw_items.append({"sent_at": "", "sender": "", "body": stripped})

    parsed: list[ParsedMessage] = []
    occ_counts: dict[tuple[str, str, str], int] = {}
    for item in raw_items:
        sender = item["sender"].strip()
        body = item["body"].strip()
        sent_at = item["sent_at"].strip()
        if _is_system_noise(sender, body):
            continue

        key = (
            re.sub(r"\s+", " ", sent_at.lower()),
            re.sub(r"\s+", " ", sender.lower()),
            re.sub(r"\s+", " ", body.lower()),
        )
        occ = occ_counts.get(key, 0)
        occ_counts[key] = occ + 1
        fp = _compute_fingerprint(sent_at, sender, body, occ)
        parsed.append(ParsedMessage(sent_at=sent_at, sender=sender, body=body, fingerprint=fp))

    return parsed


def _parse_relative_datetime(text: str, now: datetime) -> str | None:
    lower = text.lower()
    if m := re.search(r"\bin\s+(\d+)\s*(min|minute|minutes|hour|hours)\b", lower):
        amt = int(m.group(1))
        delta = timedelta(hours=amt) if "hour" in m.group(2) else timedelta(minutes=amt)
        return (now + delta).replace(microsecond=0).isoformat()

    base_day: datetime | None = None
    if "day after tomorrow" in lower:
        base_day = now + timedelta(days=2)
    elif "tomorrow" in lower:
        base_day = now + timedelta(days=1)
    elif "today" in lower or "tonight" in lower:
        base_day = now
    else:
        weekdays = {
            "monday": 0,
            "tuesday": 1,
            "wednesday": 2,
            "thursday": 3,
            "friday": 4,
            "saturday": 5,
            "sunday": 6,
        }
        for name, target_wd in weekdays.items():
            if re.search(rf"\b{name}\b", lower):
                days_ahead = (target_wd - now.weekday()) % 7
                if days_ahead == 0:
                    days_ahead = 7
                base_day = now + timedelta(days=days_ahead)
                break

    tm = re.search(r"\b(?:at|by|around|@)?\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", lower)
    tm_24 = re.search(r"\b(?:at|by)\s*(\d{1,2}):(\d{2})\b", lower) if not tm else None

    if tm:
        hour = int(tm.group(1))
        minute = int(tm.group(2) or 0)
        ampm = tm.group(3)
        if ampm == "pm" and hour != 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        target = (base_day or now).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if base_day is None and target <= now:
            target += timedelta(days=1)
        return target.isoformat()

    if tm_24:
        hour, minute = int(tm_24.group(1)), int(tm_24.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            target = (base_day or now).replace(hour=hour, minute=minute, second=0, microsecond=0)
            if base_day is None and target <= now:
                target += timedelta(days=1)
            return target.isoformat()

    if base_day is not None and any(
        cue in lower for cue in ("remind", "deadline", "meeting", "call", "sync", "demo", "viva", "submit")
    ):
        return base_day.replace(hour=9, minute=0, second=0, microsecond=0).isoformat()
    return None


def _clean_task_phrase(body: str) -> str:
    phrase = re.sub(r"\s+", " ", body).strip()
    phrase = re.sub(
        r"^(?:hey\s+[a-z]+[,!]?\s*|hi\s+[a-z]+[,!]?\s*|please\s+|pls\s+|kindly\s+|don't forget to\s+|remember to\s+|remind\s+me\s+(?:to\s+)?|need to\s+|we need to\s+|can you\s+|could you\s+|todo[:\-]?\s*)",
        "",
        phrase,
        flags=re.I,
    )
    phrase = re.sub(r"^(?:to\s+)", "", phrase, flags=re.I)
    phrase = phrase[:120].strip(" .,-")
    if phrase and phrase[0].islower():
        phrase = phrase[0].upper() + phrase[1:]
    return phrase


def _heuristic_extract(messages: list[ParsedMessage], now: datetime) -> list[ToolCall]:
    """Deterministic on-device extractor for WhatsApp messages (0B sent)."""
    calls: list[ToolCall] = []
    note_bullets: list[str] = []
    senders: list[str] = []

    task_cues = (
        "please",
        "pls",
        "need to",
        "have to",
        "don't forget",
        "remember to",
        "todo",
        "submit",
        "prepare",
        "finish",
        "finalize",
        "review",
        "send",
        "fix",
        "update",
        "complete",
        "check",
        "bring",
        "upload",
        "push",
        "share",
    )
    reminder_cues = ("remind", "meeting", "call", "demo", "viva", "sync", "class", "appointment")
    note_cues = ("note:", "agenda", "decided", "summary", "link", "http://", "https://", "room ", "venue", "@", "password")

    for idx, msg in enumerate(messages):
        if msg.sender and msg.sender not in senders:
            senders.append(msg.sender)

        # Split compound sentences cleanly on sentence boundaries
        parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", msg.body) if p.strip()]
        for p_idx, part in enumerate(parts):
            lower = part.lower()
            when_iso = _parse_relative_datetime(part, now)
            has_reminder_cue = any(cue in lower for cue in reminder_cues)
            has_task_cue = any(cue in lower for cue in task_cues)
            has_note_cue = any(cue in lower for cue in note_cues)

            if when_iso and (has_reminder_cue or has_task_cue):
                label = _clean_task_phrase(part)
                if len(label) >= 4:
                    calls.append(
                        ToolCall(
                            id=f"wa_rem_{idx}_{p_idx}",
                            name="create_reminder",
                            arguments={"message": label, "remind_at": when_iso},
                        )
                    )
                if has_task_cue and any(v in lower for v in ("submit", "prepare", "finish", "finalize", "fix", "send", "upload")):
                    priority = "high" if any(k in lower for k in ("urgent", "asap", "final", "important", "viva", "deadline")) else "medium"
                    calls.append(
                        ToolCall(
                            id=f"wa_task_{idx}_{p_idx}",
                            name="create_task",
                            arguments={"title": label, "priority": priority, "due_at": when_iso},
                        )
                    )
                continue

            if has_task_cue:
                title = _clean_task_phrase(part)
                if len(title) >= 4:
                    priority = "high" if any(k in lower for k in ("urgent", "asap", "final", "important", "viva", "today")) else "medium"
                    calls.append(
                        ToolCall(
                            id=f"wa_task_{idx}_{p_idx}",
                            name="create_task",
                            arguments={"title": title, "priority": priority, "due_at": when_iso},
                        )
                    )

            if has_note_cue or len(part) >= 55:
                prefix = f"**{msg.sender}:** " if msg.sender else ""
                note_bullets.append(f"- {prefix}{part}")

    if note_bullets:
        title = (
            f"WhatsApp Summary ({', '.join(senders[:2])})"
            if senders
            else "WhatsApp Chat Notes"
        )
        calls.append(
            ToolCall(
                id="wa_note_summary",
                name="save_note",
                arguments={
                    "title": title[:80],
                    "content": "\n".join(note_bullets[:15]),
                    "tags": ["whatsapp"],
                },
            )
        )
    elif not calls and messages:
        # At minimum preserve non-empty messages as a structured note if no task/reminder matched
        lines = [
            f"- {f'**{m.sender}:** ' if m.sender else ''}{m.body}"
            for m in messages[:12]
        ]
        calls.append(
            ToolCall(
                id="wa_note_fallback",
                name="save_note",
                arguments={
                    "title": f"WhatsApp Notes ({', '.join(senders[:2])})" if senders else "WhatsApp Notes",
                    "content": "\n".join(lines),
                    "tags": ["whatsapp"],
                },
            )
        )

    return calls


class _CreateOnlyRegistry(ToolRegistry):
    """Restricted tool view allowing only non-destructive creation during bulk ingest."""

    def __init__(self, db: Any) -> None:
        super().__init__(db)
        self._tools = {k: v for k, v in self._tools.items() if k in _ALLOWED_INGEST_TOOLS}


def _build_ingest_system_prompt(now: datetime) -> str:
    return (
        "You are Relay's structured WhatsApp chat extractor.\n"
        f"Current local date and time: {now.isoformat()} ({now.strftime('%A')}).\n\n"
        "Extract ONLY genuine items from the provided new WhatsApp messages:\n"
        "1. Call create_task for action items, deliverables, or requests (set priority high/medium/low and due_at if mentioned).\n"
        "2. Call create_reminder ONLY for messages mentioning an explicit date, relative time, meeting, or deadline (resolve to ISO-8601).\n"
        "3. Call save_note for key decisions, links, agendas, contact details, or a concise summary with tag 'whatsapp'.\n"
        "Do NOT invent tasks or repeat chit-chat ('ok', 'thanks', 'haha'). Respond concisely once tools are called."
    )


def ingest_whatsapp_chat(
    agent: AssistantAgent,
    raw_text: str,
    *,
    source_name: str = "WhatsApp Chat",
    routing_mode: str | None = None,
    ignore_history: bool = False,
    session_id: str = "default",
) -> dict[str, Any]:
    """Parse, deduplicate against ingested history, extract structured items, and log trace."""
    t_start = time.perf_counter()
    parsed = parse_whatsapp_chat(raw_text)
    if not parsed:
        raise ValueError("No valid WhatsApp messages found in this export or text.")

    if ignore_history:
        new_messages = list(parsed)
    else:
        unseen_fps = agent.db.filter_new_fingerprints([m.fingerprint for m in parsed])
        new_messages = [m for m in parsed if m.fingerprint in unseen_fps]

    skipped_by_fingerprint = len(parsed) - len(new_messages)
    now = datetime.now().replace(microsecond=0)

    if not new_messages:
        elapsed_ms = round((time.perf_counter() - t_start) * 1000, 1)
        batch = agent.db.record_ingest_batch(
            source_name=source_name,
            total_messages=len(parsed),
            new_messages=0,
            skipped_messages=skipped_by_fingerprint,
            items_created=0,
            route="local",
            provider="dedup-cache",
            messages_to_mark=[],
        )
        reply = (
            f"All {len(parsed)} messages from {source_name} were already imported earlier — "
            "skipped 100% as duplicates."
        )
        meta = {
            "route": "local",
            "provider": "dedup-cache",
            "model": "sha256-fingerprint-index",
            "reason": f"All {len(parsed)} message fingerprints already exist in ingested_messages",
            "pii_count": 0,
            "pii_types": [],
            "bytes_sent": 0,
            "latency_ms": elapsed_ms,
        }
        agent.db.record_trace(
            {**meta, "steps": [{"step": 1, "phase": "dedup_short_circuit", "skipped": skipped_by_fingerprint}]},
            session_id=session_id,
        )
        agent.db.append_chat_message("assistant", reply, tool_events=[], meta=meta, session_id=session_id)
        return {
            "reply": reply,
            "batch": batch,
            "counts": {
                "total_messages": len(parsed),
                "new_messages": 0,
                "skipped_duplicates": skipped_by_fingerprint,
                "skipped_existing_entities": 0,
                "items_created": 0,
                "tasks": 0,
                "reminders": 0,
                "notes": 0,
            },
            "tool_events": [],
            "meta": meta,
        }

    transcript = "\n".join(
        f"[{m.sent_at or 'chat'}] {m.sender + ': ' if m.sender else ''}{m.body}"
        for m in new_messages[:45]
    )
    mode = routing_mode or agent.settings.routing_mode
    decision = classify_and_route(
        transcript,
        routing_mode=mode,
        cloud_available=agent.cloud_client is not None,
    )
    active_client = (
        agent.cloud_client
        if (decision.route == "cloud" and agent.cloud_client is not None)
        else agent.local_client
    )
    effective_route = decision.route if active_client is agent.cloud_client else "local"
    effective_reason = decision.reason
    prompt_body = decision.scrubbed_prompt if effective_route == "cloud" else transcript

    extract_registry = _CreateOnlyRegistry(agent.db)
    tool_calls: list[ToolCall] = []
    trace_steps: list[dict[str, Any]] = [
        {
            "step": 1,
            "phase": "whatsapp_dedup",
            "total_messages": len(parsed),
            "new_messages": len(new_messages),
            "skipped_duplicates": skipped_by_fingerprint,
        }
    ]
    total_bytes_sent = 0
    llm_reply_hint = ""

    if isinstance(active_client, LocalRuleClient):
        t_ext = time.perf_counter()
        tool_calls = _heuristic_extract(new_messages, now)
        trace_steps.append(
            {
                "step": 2,
                "phase": "local_rule_extract",
                "provider": "local-engine",
                "latency_ms": round((time.perf_counter() - t_ext) * 1000, 1),
                "bytes_sent": 0,
                "tool_calls": [c.name for c in tool_calls],
            }
        )
    else:
        t_ext = time.perf_counter()
        try:
            response = active_client.generate(
                system_prompt=_build_ingest_system_prompt(now),
                messages=[
                    {
                        "role": "user",
                        "content": f"Extract tasks, reminders, and summary notes from these WhatsApp messages:\n\n{prompt_body}",
                    }
                ],
                registry=extract_registry,
            )
            total_bytes_sent += response.bytes_sent
            tool_calls = [c for c in response.tool_calls if c.name in _ALLOWED_INGEST_TOOLS]
            llm_reply_hint = str(restore_pii(response.text, decision.restore_map)) if response.text else ""
            trace_steps.append(
                {
                    "step": 2,
                    "phase": "llm_extract",
                    "provider": active_client.provider_name,
                    "latency_ms": round((time.perf_counter() - t_ext) * 1000, 1),
                    "bytes_sent": response.bytes_sent,
                    "tool_calls": [c.name for c in tool_calls],
                }
            )
            if not tool_calls:
                tool_calls = _heuristic_extract(new_messages, now)
                trace_steps.append(
                    {
                        "step": 3,
                        "phase": "heuristic_backfill",
                        "tool_calls": [c.name for c in tool_calls],
                    }
                )
        except LLMError:
            effective_route = "local"
            effective_reason = f"{effective_reason} (Ollama unreachable; used local rule extractor)"
            tool_calls = _heuristic_extract(new_messages, now)
            active_client = agent._fallback_local
            trace_steps.append(
                {
                    "step": 2,
                    "phase": "local_fallback_extract",
                    "provider": "local-engine",
                    "bytes_sent": 0,
                    "tool_calls": [c.name for c in tool_calls],
                }
            )

    tool_events: list[ToolEvent] = []
    skipped_existing_entities = 0
    created_counts = {"tasks": 0, "reminders": 0, "notes": 0}

    for call in tool_calls:
        if call.name not in _ALLOWED_INGEST_TOOLS:
            continue
        real_args = restore_pii(call.arguments, decision.restore_map)
        if not isinstance(real_args, dict):
            continue

        # Normalize datetime strings safely before duplicate check & execution
        if call.name == "create_reminder" and real_args.get("remind_at"):
            try:
                real_args["remind_at"] = normalize_datetime(str(real_args["remind_at"]))
            except ValueError:
                fallback_dt = _parse_relative_datetime(str(real_args["remind_at"]), now)
                if fallback_dt:
                    real_args["remind_at"] = fallback_dt
                else:
                    real_args["remind_at"] = (now + timedelta(hours=1)).isoformat()
        elif call.name == "create_task" and real_args.get("due_at"):
            try:
                real_args["due_at"] = normalize_datetime(str(real_args["due_at"]))
            except ValueError:
                real_args["due_at"] = _parse_relative_datetime(str(real_args["due_at"]), now)

        if agent.db.has_duplicate_entity(call.name, real_args):
            skipped_existing_entities += 1
            continue

        t_tool = time.perf_counter()
        output = agent.registry.execute(call.name, real_args)
        tool_ms = round((time.perf_counter() - t_tool) * 1000, 1)
        if output.get("status") != "ok":
            continue

        tool_def = agent.registry.get(call.name)
        ev = ToolEvent(
            name=call.name,
            label=tool_def.label if tool_def and tool_def.label else call.name,
            arguments=real_args,
            result=output,
            latency_ms=tool_ms,
            action_id=output.get("action_id") if isinstance(output.get("action_id"), int) else None,
        )
        tool_events.append(ev)
        if call.name == "create_task":
            created_counts["tasks"] += 1
        elif call.name == "create_reminder":
            created_counts["reminders"] += 1
        elif call.name == "save_note":
            created_counts["notes"] += 1

    total_ms = round((time.perf_counter() - t_start) * 1000, 1)
    items_created = len(tool_events)
    batch = agent.db.record_ingest_batch(
        source_name=source_name,
        total_messages=len(parsed),
        new_messages=len(new_messages),
        skipped_messages=skipped_by_fingerprint,
        items_created=items_created,
        route=effective_route,
        provider=active_client.provider_name,
        messages_to_mark=[m.to_mark_dict() for m in new_messages],
    )

    parts_summary = []
    if created_counts["tasks"]:
        parts_summary.append(f"{created_counts['tasks']} task(s)")
    if created_counts["reminders"]:
        parts_summary.append(f"{created_counts['reminders']} reminder(s)")
    if created_counts["notes"]:
        parts_summary.append(f"{created_counts['notes']} note(s)")
    created_text = ", ".join(parts_summary) if parts_summary else "no new items"

    reply = (
        f"Imported {source_name}: {len(parsed)} parsed · {skipped_by_fingerprint} duplicates skipped · "
        f"{len(new_messages)} new -> created {created_text}."
    )
    if skipped_existing_entities:
        reply += f" ({skipped_existing_entities} already existed in workspace.)"
    elif llm_reply_hint and not parts_summary:
        reply += f" {llm_reply_hint}"

    meta = {
        "route": effective_route,
        "provider": active_client.provider_name,
        "model": active_client.model_name,
        "reason": effective_reason,
        "pii_count": decision.pii_count,
        "pii_types": decision.pii_types,
        "bytes_sent": total_bytes_sent if effective_route == "cloud" else 0,
        "latency_ms": total_ms,
        "xray": build_privacy_xray(transcript, routing_mode=mode, cloud_available=agent.cloud_client is not None),
    }
    agent.db.record_trace({**meta, "steps": trace_steps}, session_id=session_id)

    serialized_events = [e.to_dict() for e in tool_events]
    agent.db.append_chat_message(
        "user",
        f"[Imported WhatsApp chat: {source_name} ({len(new_messages)} new / {len(parsed)} total)]",
        session_id=session_id,
    )
    agent.db.append_chat_message(
        "assistant",
        reply,
        tool_events=serialized_events,
        meta=meta,
        session_id=session_id,
    )

    return {
        "reply": reply,
        "batch": batch,
        "counts": {
            "total_messages": len(parsed),
            "new_messages": len(new_messages),
            "skipped_duplicates": skipped_by_fingerprint,
            "skipped_existing_entities": skipped_existing_entities,
            "items_created": items_created,
            **created_counts,
        },
        "tool_events": serialized_events,
        "meta": meta,
    }
