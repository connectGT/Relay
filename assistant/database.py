"""SQLite persistence for Relay with FTS5 search, reversible audit log, HITL approvals, and traces."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator


VALID_PRIORITIES = ("low", "medium", "high")
VALID_STATUSES = ("todo", "done")
VALID_RECURRENCES = ("none", "daily", "weekdays", "weekly")


def _next_occurrence(remind_at: str, recurrence: str, ref_now: datetime | None = None) -> str:
    """Compute next recurring reminder timestamp strictly in the future."""
    now_dt = (ref_now or datetime.now()).replace(microsecond=0)
    try:
        base_dt = datetime.fromisoformat(remind_at).replace(microsecond=0)
    except ValueError:
        base_dt = now_dt

    step_days = 7 if recurrence == "weekly" else 1
    candidate = base_dt + timedelta(days=step_days)
    if recurrence == "weekdays":
        while candidate.weekday() >= 5:
            candidate += timedelta(days=1)

    while candidate <= now_dt:
        candidate += timedelta(days=step_days)
        if recurrence == "weekdays":
            while candidate.weekday() >= 5:
                candidate += timedelta(days=1)

    return candidate.replace(microsecond=0).isoformat()


def now_iso() -> str:
    """Return current local timestamp formatted as YYYY-MM-DDTHH:MM:SS."""
    return datetime.now().replace(microsecond=0).isoformat()


class Database:
    """Thread-safe SQLite store backing workspace entities, undo snapshots, approvals, and traces."""

    def __init__(self, db_path: str | Path) -> None:
        self.is_memory = str(db_path) == ":memory:"
        self.db_path = Path(":memory:") if self.is_memory else Path(db_path)
        self._lock = threading.RLock()
        self._mem_conn: sqlite3.Connection | None = None

        if self.is_memory:
            self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._mem_conn.row_factory = sqlite3.Row
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self.init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self.is_memory:
                assert self._mem_conn is not None
                yield self._mem_conn
                self._mem_conn.commit()
                return

            conn = sqlite3.connect(self.db_path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_db(self) -> None:
        """Create tables, FTS5 index, and safe column migrations."""
        with self._connect() as conn:
            if not self.is_memory:
                conn.execute("PRAGMA journal_mode = WAL;")

            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
                    note_id UNINDEXED,
                    title,
                    content,
                    tags
                );

                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message TEXT NOT NULL,
                    remind_at TEXT NOT NULL,
                    recurrence TEXT NOT NULL DEFAULT 'none',
                    is_done INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    priority TEXT NOT NULL DEFAULT 'medium',
                    status TEXT NOT NULL DEFAULT 'todo',
                    due_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL DEFAULT 'default',
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tool_events TEXT NOT NULL DEFAULT '[]',
                    meta TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS action_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_type TEXT NOT NULL,
                    entity_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    before_state TEXT,
                    after_state TEXT,
                    undone INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_approvals (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL DEFAULT 'default',
                    tool_name TEXT NOT NULL,
                    arguments TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS trace_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL DEFAULT 'default',
                    route TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    pii_count INTEGER NOT NULL DEFAULT 0,
                    pii_types TEXT NOT NULL DEFAULT '[]',
                    bytes_sent INTEGER NOT NULL DEFAULT 0,
                    latency_ms REAL NOT NULL DEFAULT 0.0,
                    steps TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ingested_messages (
                    fingerprint TEXT PRIMARY KEY,
                    source_name TEXT NOT NULL DEFAULT '',
                    sender TEXT NOT NULL DEFAULT '',
                    sent_at TEXT NOT NULL DEFAULT '',
                    excerpt TEXT NOT NULL DEFAULT '',
                    batch_id INTEGER,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ingest_batches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_name TEXT NOT NULL,
                    total_messages INTEGER NOT NULL DEFAULT 0,
                    new_messages INTEGER NOT NULL DEFAULT 0,
                    skipped_messages INTEGER NOT NULL DEFAULT 0,
                    items_created INTEGER NOT NULL DEFAULT 0,
                    route TEXT NOT NULL DEFAULT 'local',
                    provider TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS semantic_vectors (
                    entity_type TEXT NOT NULL,
                    entity_id INTEGER NOT NULL,
                    text_hash TEXT NOT NULL,
                    vector BLOB NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (entity_type, entity_id)
                );
                """
            )

            chat_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(chat_messages)").fetchall()
            }
            if "meta" not in chat_cols:
                conn.execute(
                    "ALTER TABLE chat_messages ADD COLUMN meta TEXT NOT NULL DEFAULT '{}'"
                )

            trace_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(trace_events)").fetchall()
            }
            if "xray" not in trace_cols:
                conn.execute(
                    "ALTER TABLE trace_events ADD COLUMN xray TEXT NOT NULL DEFAULT '{}'"
                )

            rem_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(reminders)").fetchall()
            }
            if "recurrence" not in rem_cols:
                conn.execute(
                    "ALTER TABLE reminders ADD COLUMN recurrence TEXT NOT NULL DEFAULT 'none'"
                )

            # Backfill FTS5 if notes already exist
            notes_count = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
            fts_count = conn.execute("SELECT COUNT(*) FROM notes_fts").fetchone()[0]
            if notes_count > 0 and fts_count == 0:
                for row in conn.execute("SELECT * FROM notes").fetchall():
                    self._sync_note_fts(conn, row)

    def close(self) -> None:
        with self._lock:
            if self._mem_conn is not None:
                self._mem_conn.close()
                self._mem_conn = None

    # ------------------------------------------------------------------
    # Internal serializers & audit helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _note_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "content": row["content"],
            "tags": json.loads(row["tags"] or "[]"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _reminder_dict(row: sqlite3.Row, ref_now: str | None = None) -> dict[str, Any]:
        now = ref_now or now_iso()
        is_done = bool(row["is_done"])
        rec = row["recurrence"] if "recurrence" in row.keys() and row["recurrence"] in VALID_RECURRENCES else "none"
        return {
            "id": row["id"],
            "message": row["message"],
            "remind_at": row["remind_at"],
            "recurrence": rec,
            "is_done": is_done,
            "is_overdue": (not is_done) and (row["remind_at"] <= now),
            "created_at": row["created_at"],
        }

    @staticmethod
    def _task_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "priority": row["priority"],
            "status": row["status"],
            "due_at": row["due_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _sync_note_fts(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        tags_text = " ".join(json.loads(row["tags"] or "[]"))
        conn.execute("DELETE FROM notes_fts WHERE note_id = ?", (row["id"],))
        conn.execute(
            "INSERT INTO notes_fts (note_id, title, content, tags) VALUES (?, ?, ?, ?)",
            (row["id"], row["title"], row["content"], tags_text),
        )

    @staticmethod
    def _record_action(
        conn: sqlite3.Connection,
        entity_type: str,
        entity_id: int,
        action: str,
        summary: str,
        before_state: dict[str, Any] | None = None,
        after_state: dict[str, Any] | None = None,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO action_log (entity_type, entity_id, action, summary, before_state, after_state, undone, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                entity_type,
                entity_id,
                action,
                summary,
                json.dumps(before_state) if before_state is not None else None,
                json.dumps(after_state) if after_state is not None else None,
                now_iso(),
            ),
        )
        return int(cur.lastrowid or 0)

    # ------------------------------------------------------------------
    # Notes CRUD & FTS5 search
    # ------------------------------------------------------------------
    def create_note(
        self, title: str, content: str, tags: list[str] | None = None
    ) -> tuple[dict[str, Any], int]:
        clean_tags = _normalize_tags(tags)
        ts = now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO notes (title, content, tags, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (title.strip(), content.strip(), json.dumps(clean_tags), ts, ts),
            )
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (cur.lastrowid,)).fetchone()
            assert row is not None
            self._sync_note_fts(conn, row)
            note = self._note_dict(row)
            action_id = self._record_action(
                conn, "note", note["id"], "create", f"Saved note '{note['title']}'", after_state=note
            )
        return note, action_id

    def get_note(self, note_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        return self._note_dict(row) if row else None

    def search_notes(self, query: str = "") -> list[dict[str, Any]]:
        clean = query.strip()
        with self._connect() as conn:
            if not clean:
                rows = conn.execute("SELECT * FROM notes ORDER BY updated_at DESC, id DESC").fetchall()
                return [self._note_dict(r) for r in rows]

            tokens = re.findall(r"[A-Za-z0-9_]+", clean)
            if tokens:
                expr = " OR ".join(f"{t}*" for t in tokens)
                try:
                    fts_rows = conn.execute(
                        """
                        SELECT n.*
                        FROM notes_fts f
                        JOIN notes n ON n.id = f.note_id
                        WHERE notes_fts MATCH ?
                        ORDER BY bm25(notes_fts, 2.0, 1.0, 1.5), n.id DESC
                        """,
                        (expr,),
                    ).fetchall()
                    if fts_rows:
                        return [self._note_dict(r) for r in fts_rows]
                except sqlite3.OperationalError:
                    pass

            like = f"%{clean}%"
            rows = conn.execute(
                "SELECT * FROM notes WHERE title LIKE ? OR content LIKE ? OR tags LIKE ? ORDER BY id DESC",
                (like, like, like),
            ).fetchall()
            return [self._note_dict(r) for r in rows]

    def update_note(
        self,
        note_id: int,
        title: str | None = None,
        content: str | None = None,
        tags: list[str] | None = None,
    ) -> tuple[dict[str, Any], int] | None:
        existing = self.get_note(note_id)
        if not existing:
            return None
        new_title = title.strip() if title is not None else existing["title"]
        new_content = content.strip() if content is not None else existing["content"]
        new_tags = _normalize_tags(tags) if tags is not None else existing["tags"]
        ts = now_iso()

        with self._connect() as conn:
            conn.execute(
                "UPDATE notes SET title = ?, content = ?, tags = ?, updated_at = ? WHERE id = ?",
                (new_title, new_content, json.dumps(new_tags), ts, note_id),
            )
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
            assert row is not None
            self._sync_note_fts(conn, row)
            updated = self._note_dict(row)
            action_id = self._record_action(
                conn,
                "note",
                note_id,
                "update",
                f"Updated note '{updated['title']}'",
                before_state=existing,
                after_state=updated,
            )
        return updated, action_id

    def delete_note(self, note_id: int) -> tuple[bool, int]:
        existing = self.get_note(note_id)
        if not existing:
            return False, 0
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            conn.execute("DELETE FROM notes_fts WHERE note_id = ?", (note_id,))
            conn.execute("DELETE FROM semantic_vectors WHERE entity_type = 'note' AND entity_id = ?", (note_id,))
            if cur.rowcount > 0:
                action_id = self._record_action(
                    conn,
                    "note",
                    note_id,
                    "delete",
                    f"Deleted note '{existing['title']}'",
                    before_state=existing,
                )
                return True, action_id
        return False, 0

    # ------------------------------------------------------------------
    # Reminders CRUD
    # ------------------------------------------------------------------
    def create_reminder(
        self, message: str, remind_at: str, recurrence: str = "none"
    ) -> tuple[dict[str, Any], int]:
        rec = (recurrence or "none").strip().lower()
        if rec not in VALID_RECURRENCES:
            raise ValueError(f"Recurrence must be one of {VALID_RECURRENCES}")
        ts = now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO reminders (message, remind_at, recurrence, is_done, created_at) VALUES (?, ?, ?, 0, ?)",
                (message.strip(), remind_at, rec, ts),
            )
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (cur.lastrowid,)).fetchone()
            assert row is not None
            rem = self._reminder_dict(row, ts)
            rec_label = f" ({rec})" if rec != "none" else ""
            action_id = self._record_action(
                conn,
                "reminder",
                rem["id"],
                "create",
                f"Scheduled reminder '{rem['message']}'{rec_label}",
                after_state=rem,
            )
        return rem, action_id

    def get_reminder(self, reminder_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
        return self._reminder_dict(row) if row else None

    def list_reminders(
        self, include_done: bool = False, only_due: bool = False
    ) -> list[dict[str, Any]]:
        now = now_iso()
        sql = "SELECT * FROM reminders WHERE 1=1"
        params: list[Any] = []
        if not include_done:
            sql += " AND is_done = 0"
        if only_due:
            sql += " AND is_done = 0 AND remind_at <= ?"
            params.append(now)
        sql += " ORDER BY is_done ASC, remind_at ASC, id ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._reminder_dict(r, now) for r in rows]

    def update_reminder(
        self,
        reminder_id: int,
        message: str | None = None,
        remind_at: str | None = None,
        recurrence: str | None = None,
    ) -> tuple[dict[str, Any], int] | None:
        existing = self.get_reminder(reminder_id)
        if not existing:
            return None
        new_msg = message.strip() if message is not None else existing["message"]
        new_at = remind_at if remind_at is not None else existing["remind_at"]
        new_rec = recurrence.strip().lower() if recurrence is not None else existing.get("recurrence", "none")
        if new_rec not in VALID_RECURRENCES:
            raise ValueError(f"Recurrence must be one of {VALID_RECURRENCES}")
        with self._connect() as conn:
            conn.execute(
                "UPDATE reminders SET message = ?, remind_at = ?, recurrence = ? WHERE id = ?",
                (new_msg, new_at, new_rec, reminder_id),
            )
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
            assert row is not None
            updated = self._reminder_dict(row)
            action_id = self._record_action(
                conn,
                "reminder",
                reminder_id,
                "update",
                f"Updated reminder '{updated['message']}'",
                before_state=existing,
                after_state=updated,
            )
        return updated, action_id

    def complete_reminder(self, reminder_id: int) -> tuple[dict[str, Any], int] | None:
        existing = self.get_reminder(reminder_id)
        if not existing:
            return None
        rec = existing.get("recurrence", "none")
        with self._connect() as conn:
            if rec != "none":
                next_at = _next_occurrence(existing["remind_at"], rec)
                conn.execute(
                    "UPDATE reminders SET remind_at = ?, is_done = 0 WHERE id = ?",
                    (next_at, reminder_id),
                )
                row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
                assert row is not None
                done = self._reminder_dict(row)
                summary = f"Completed '{done['message']}' ({rec} · next {next_at})"
            else:
                conn.execute("UPDATE reminders SET is_done = 1 WHERE id = ?", (reminder_id,))
                row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
                assert row is not None
                done = self._reminder_dict(row)
                summary = f"Completed reminder '{done['message']}'"

            action_id = self._record_action(
                conn,
                "reminder",
                reminder_id,
                "complete",
                summary,
                before_state=existing,
                after_state=done,
            )
        return done, action_id

    def snooze_reminder(self, reminder_id: int, minutes: int = 10) -> tuple[dict[str, Any], int] | None:
        existing = self.get_reminder(reminder_id)
        if not existing:
            return None
        now_dt = datetime.now().replace(microsecond=0)
        try:
            base_dt = datetime.fromisoformat(existing["remind_at"])
        except ValueError:
            base_dt = now_dt
        target_dt = (max(now_dt, base_dt) + timedelta(minutes=max(1, int(minutes)))).replace(microsecond=0)
        new_at = target_dt.isoformat()
        with self._connect() as conn:
            conn.execute("UPDATE reminders SET remind_at = ?, is_done = 0 WHERE id = ?", (new_at, reminder_id))
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
            assert row is not None
            updated = self._reminder_dict(row)
            action_id = self._record_action(
                conn,
                "reminder",
                reminder_id,
                "snooze",
                f"Snoozed reminder '{updated['message']}' by {minutes}m",
                before_state=existing,
                after_state=updated,
            )
        return updated, action_id

    def delete_reminder(self, reminder_id: int) -> tuple[bool, int]:
        existing = self.get_reminder(reminder_id)
        if not existing:
            return False, 0
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
            conn.execute("DELETE FROM semantic_vectors WHERE entity_type = 'reminder' AND entity_id = ?", (reminder_id,))
            if cur.rowcount > 0:
                action_id = self._record_action(
                    conn,
                    "reminder",
                    reminder_id,
                    "delete",
                    f"Deleted reminder '{existing['message']}'",
                    before_state=existing,
                )
                return True, action_id
        return False, 0

    # ------------------------------------------------------------------
    # Tasks CRUD
    # ------------------------------------------------------------------
    def create_task(
        self, title: str, priority: str = "medium", due_at: str | None = None
    ) -> tuple[dict[str, Any], int]:
        prio = priority.strip().lower()
        if prio not in VALID_PRIORITIES:
            raise ValueError(f"Priority must be one of {VALID_PRIORITIES}")
        ts = now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO tasks (title, priority, status, due_at, created_at, updated_at) VALUES (?, ?, 'todo', ?, ?, ?)",
                (title.strip(), prio, due_at, ts, ts),
            )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
            assert row is not None
            task = self._task_dict(row)
            action_id = self._record_action(
                conn,
                "task",
                task["id"],
                "create",
                f"Created task '{task['title']}'",
                after_state=task,
            )
        return task, action_id

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._task_dict(row) if row else None

    def list_tasks(
        self, status: str | None = None, priority: str | None = None, query: str = ""
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM tasks WHERE 1=1"
        params: list[Any] = []
        if status:
            st = status.strip().lower()
            if st not in VALID_STATUSES:
                raise ValueError(f"Status must be one of {VALID_STATUSES}")
            sql += " AND status = ?"
            params.append(st)
        if priority:
            pr = priority.strip().lower()
            if pr not in VALID_PRIORITIES:
                raise ValueError(f"Priority must be one of {VALID_PRIORITIES}")
            sql += " AND priority = ?"
            params.append(pr)
        if query.strip():
            sql += " AND title LIKE ?"
            params.append(f"%{query.strip()}%")
        sql += " ORDER BY CASE status WHEN 'todo' THEN 0 ELSE 1 END, CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, COALESCE(due_at, '9999-12-31T23:59:59') ASC, id DESC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._task_dict(r) for r in rows]

    def update_task(
        self,
        task_id: int,
        title: str | None = None,
        priority: str | None = None,
        status: str | None = None,
        due_at: str | None = None,
    ) -> tuple[dict[str, Any], int] | None:
        existing = self.get_task(task_id)
        if not existing:
            return None
        new_title = title.strip() if title is not None else existing["title"]
        new_prio = priority.strip().lower() if priority is not None else existing["priority"]
        new_status = status.strip().lower() if status is not None else existing["status"]
        if new_prio not in VALID_PRIORITIES:
            raise ValueError(f"Priority must be one of {VALID_PRIORITIES}")
        if new_status not in VALID_STATUSES:
            raise ValueError(f"Status must be one of {VALID_STATUSES}")
        new_due = due_at if due_at is not None else existing["due_at"]
        ts = now_iso()

        with self._connect() as conn:
            conn.execute(
                "UPDATE tasks SET title = ?, priority = ?, status = ?, due_at = ?, updated_at = ? WHERE id = ?",
                (new_title, new_prio, new_status, new_due, ts, task_id),
            )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            assert row is not None
            updated = self._task_dict(row)
            action_id = self._record_action(
                conn,
                "task",
                task_id,
                "update",
                f"Updated task '{updated['title']}' ({updated['status']})",
                before_state=existing,
                after_state=updated,
            )
        return updated, action_id

    def delete_task(self, task_id: int) -> tuple[bool, int]:
        existing = self.get_task(task_id)
        if not existing:
            return False, 0
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            conn.execute("DELETE FROM semantic_vectors WHERE entity_type = 'task' AND entity_id = ?", (task_id,))
            if cur.rowcount > 0:
                action_id = self._record_action(
                    conn,
                    "task",
                    task_id,
                    "delete",
                    f"Deleted task '{existing['title']}'",
                    before_state=existing,
                )
                return True, action_id
        return False, 0

    # ------------------------------------------------------------------
    # Audit Log, Undo & HITL Pending Approvals
    # ------------------------------------------------------------------
    def list_audit_log(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM action_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {
                "id": r["id"],
                "entity_type": r["entity_type"],
                "entity_id": r["entity_id"],
                "action": r["action"],
                "summary": r["summary"],
                "undone": bool(r["undone"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def undo_action(self, action_id: int | None = None) -> dict[str, Any] | None:
        with self._connect() as conn:
            if action_id is not None:
                log_row = conn.execute(
                    "SELECT * FROM action_log WHERE id = ? AND undone = 0", (action_id,)
                ).fetchone()
            else:
                log_row = conn.execute(
                    "SELECT * FROM action_log WHERE undone = 0 ORDER BY id DESC LIMIT 1"
                ).fetchone()

            if not log_row:
                return None

            etype = log_row["entity_type"]
            eid = int(log_row["entity_id"])
            action = log_row["action"]
            before = json.loads(log_row["before_state"]) if log_row["before_state"] else None

            if etype == "note":
                if action == "create":
                    conn.execute("DELETE FROM notes WHERE id = ?", (eid,))
                    conn.execute("DELETE FROM notes_fts WHERE note_id = ?", (eid,))
                elif action == "delete" and before:
                    conn.execute(
                        "INSERT OR REPLACE INTO notes (id, title, content, tags, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            before["id"],
                            before["title"],
                            before["content"],
                            json.dumps(before.get("tags", [])),
                            before["created_at"],
                            before["updated_at"],
                        ),
                    )
                    restored = conn.execute("SELECT * FROM notes WHERE id = ?", (before["id"],)).fetchone()
                    if restored:
                        self._sync_note_fts(conn, restored)
                elif action == "update" and before:
                    conn.execute(
                        "UPDATE notes SET title = ?, content = ?, tags = ?, updated_at = ? WHERE id = ?",
                        (
                            before["title"],
                            before["content"],
                            json.dumps(before.get("tags", [])),
                            before["updated_at"],
                            eid,
                        ),
                    )
                    restored = conn.execute("SELECT * FROM notes WHERE id = ?", (eid,)).fetchone()
                    if restored:
                        self._sync_note_fts(conn, restored)

            elif etype == "reminder":
                if action == "create":
                    conn.execute("DELETE FROM reminders WHERE id = ?", (eid,))
                elif action == "delete" and before:
                    conn.execute(
                        "INSERT OR REPLACE INTO reminders (id, message, remind_at, recurrence, is_done, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            before["id"],
                            before["message"],
                            before["remind_at"],
                            before.get("recurrence", "none"),
                            1 if before.get("is_done") else 0,
                            before["created_at"],
                        ),
                    )
                elif action in ("update", "complete", "snooze") and before:
                    conn.execute(
                        "UPDATE reminders SET message = ?, remind_at = ?, recurrence = ?, is_done = ? WHERE id = ?",
                        (
                            before["message"],
                            before["remind_at"],
                            before.get("recurrence", "none"),
                            1 if before.get("is_done") else 0,
                            eid,
                        ),
                    )

            elif etype == "task":
                if action == "create":
                    conn.execute("DELETE FROM tasks WHERE id = ?", (eid,))
                elif action == "delete" and before:
                    conn.execute(
                        "INSERT OR REPLACE INTO tasks (id, title, priority, status, due_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            before["id"],
                            before["title"],
                            before["priority"],
                            before["status"],
                            before.get("due_at"),
                            before["created_at"],
                            before["updated_at"],
                        ),
                    )
                elif action == "update" and before:
                    conn.execute(
                        "UPDATE tasks SET title = ?, priority = ?, status = ?, due_at = ?, updated_at = ? WHERE id = ?",
                        (
                            before["title"],
                            before["priority"],
                            before["status"],
                            before.get("due_at"),
                            before["updated_at"],
                            eid,
                        ),
                    )

            conn.execute("UPDATE action_log SET undone = 1 WHERE id = ?", (log_row["id"],))
            return {
                "id": log_row["id"],
                "entity_type": etype,
                "entity_id": eid,
                "action": action,
                "summary": log_row["summary"],
            }

    def create_pending_approval(
        self, tool_name: str, arguments: dict[str, Any], summary: str, session_id: str = "default"
    ) -> dict[str, Any]:
        approval_id = uuid.uuid4().hex[:10]
        ts = now_iso()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO pending_approvals (id, session_id, tool_name, arguments, summary, status, created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                (approval_id, session_id, tool_name, json.dumps(arguments), summary, ts),
            )
        return {
            "id": approval_id,
            "session_id": session_id,
            "tool_name": tool_name,
            "arguments": arguments,
            "summary": summary,
            "status": "pending",
            "created_at": ts,
        }

    def get_pending_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM pending_approvals WHERE id = ?", (approval_id,)
            ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "tool_name": row["tool_name"],
            "arguments": json.loads(row["arguments"]),
            "summary": row["summary"],
            "status": row["status"],
            "created_at": row["created_at"],
        }

    def resolve_pending_approval(self, approval_id: str, status: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE pending_approvals SET status = ? WHERE id = ?", (status, approval_id)
            )

    def record_trace(self, trace: dict[str, Any], session_id: str = "default") -> dict[str, Any]:
        ts = now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO trace_events (session_id, route, provider, model, reason, pii_count, pii_types, bytes_sent, latency_ms, steps, xray, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    trace["route"],
                    trace["provider"],
                    trace["model"],
                    trace["reason"],
                    int(trace.get("pii_count", 0)),
                    json.dumps(trace.get("pii_types", [])),
                    int(trace.get("bytes_sent", 0)),
                    float(trace.get("latency_ms", 0.0)),
                    json.dumps(trace.get("steps", [])),
                    json.dumps(trace.get("xray", {})),
                    ts,
                ),
            )
            trace_id = int(cur.lastrowid or 0)
        return {**trace, "id": trace_id, "created_at": ts}

    def list_traces(self, session_id: str = "default", limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM trace_events WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "route": r["route"],
                "provider": r["provider"],
                "model": r["model"],
                "reason": r["reason"],
                "pii_count": r["pii_count"],
                "pii_types": json.loads(r["pii_types"] or "[]"),
                "bytes_sent": r["bytes_sent"],
                "latency_ms": r["latency_ms"],
                "steps": json.loads(r["steps"] or "[]"),
                "xray": json.loads(r["xray"] or "{}") if "xray" in r.keys() else {},
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Chat History & Today Brief
    # ------------------------------------------------------------------
    def append_chat_message(
        self,
        role: str,
        content: str,
        tool_events: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
        session_id: str = "default",
    ) -> dict[str, Any]:
        ts = now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO chat_messages (session_id, role, content, tool_events, meta, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, role, content, json.dumps(tool_events or []), json.dumps(meta or {}), ts),
            )
            msg_id = int(cur.lastrowid or 0)
        return {
            "id": msg_id,
            "role": role,
            "content": content,
            "tool_events": tool_events or [],
            "meta": meta or {},
            "created_at": ts,
        }

    def get_chat_history(self, session_id: str = "default", limit: int = 24) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM (SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                (session_id, limit),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "role": r["role"],
                "content": r["content"],
                "tool_events": json.loads(r["tool_events"] or "[]"),
                "meta": json.loads(r["meta"] or "{}") if "meta" in r.keys() else {},
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def clear_chat_history(self, session_id: str = "default") -> int:
        with self._connect() as conn:
            conn.execute("DELETE FROM trace_events WHERE session_id = ?", (session_id,))
            return conn.execute(
                "DELETE FROM chat_messages WHERE session_id = ?", (session_id,)
            ).rowcount

    def get_today_overview(self) -> dict[str, Any]:
        today_prefix = datetime.now().strftime("%Y-%m-%d")
        active_reminders = self.list_reminders(include_done=False)
        overdue = [r for r in active_reminders if r["is_overdue"]]
        today_rems = [
            r for r in active_reminders if not r["is_overdue"] and r["remind_at"].startswith(today_prefix)
        ]
        open_tasks = self.list_tasks(status="todo")
        notes = self.search_notes()
        return {
            "date": today_prefix,
            "overdue_reminders": overdue,
            "today_reminders": today_rems,
            "upcoming_reminders": [r for r in active_reminders if not r["is_overdue"]][:6],
            "open_tasks": open_tasks,
            "recent_notes": notes[:4],
            "counts": {
                "tasks_open": len(open_tasks),
                "reminders_pending": len(active_reminders),
                "reminders_overdue": len(overdue),
                "notes": len(notes),
            },
        }

    # ------------------------------------------------------------------
    # Incremental Chat Ingestion & Deduplication
    # ------------------------------------------------------------------
    def filter_new_fingerprints(self, fingerprints: list[str]) -> set[str]:
        """Return subset of fingerprints that have not yet been ingested."""
        if not fingerprints:
            return set()
        seen: set[str] = set()
        unique_fps = list(dict.fromkeys(fingerprints))
        with self._connect() as conn:
            for idx in range(0, len(unique_fps), 400):
                chunk = unique_fps[idx : idx + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT fingerprint FROM ingested_messages WHERE fingerprint IN ({placeholders})",
                    chunk,
                ).fetchall()
                for row in rows:
                    seen.add(row["fingerprint"])
        return {fp for fp in unique_fps if fp not in seen}

    def record_ingest_batch(
        self,
        *,
        source_name: str,
        total_messages: int,
        new_messages: int,
        skipped_messages: int,
        items_created: int,
        route: str,
        provider: str,
        messages_to_mark: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Persist ingest summary and mark processed message fingerprints."""
        ts = now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO ingest_batches
                (source_name, total_messages, new_messages, skipped_messages, items_created, route, provider, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_name,
                    int(total_messages),
                    int(new_messages),
                    int(skipped_messages),
                    int(items_created),
                    route,
                    provider,
                    ts,
                ),
            )
            batch_id = int(cur.lastrowid or 0)
            if messages_to_mark:
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO ingested_messages
                    (fingerprint, source_name, sender, sent_at, excerpt, batch_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            m["fingerprint"],
                            source_name,
                            m.get("sender", ""),
                            m.get("sent_at", ""),
                            m.get("excerpt", "")[:160],
                            batch_id,
                            ts,
                        )
                        for m in messages_to_mark
                    ],
                )
        return {
            "id": batch_id,
            "source_name": source_name,
            "total_messages": total_messages,
            "new_messages": new_messages,
            "skipped_messages": skipped_messages,
            "items_created": items_created,
            "route": route,
            "provider": provider,
            "created_at": ts,
        }

    def list_ingest_batches(self, limit: int = 20) -> list[dict[str, Any]]:
        """List recent WhatsApp/chat import runs with duplicate skip statistics."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ingest_batches ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def has_duplicate_entity(self, tool_name: str, arguments: dict[str, Any]) -> bool:
        """Entity-level safety net preventing duplicate active tasks/reminders/notes."""
        if tool_name == "create_task":
            target = _normalize_entity_text(str(arguments.get("title", "")))
            if not target:
                return True
            with self._connect() as conn:
                rows = conn.execute("SELECT title FROM tasks WHERE status = 'todo'").fetchall()
            return any(_normalize_entity_text(r["title"]) == target for r in rows)

        if tool_name == "create_reminder":
            target_msg = _normalize_entity_text(str(arguments.get("message", "")))
            target_at = str(arguments.get("remind_at", ""))[:16]
            if not target_msg:
                return True
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT message, remind_at FROM reminders WHERE is_done = 0"
                ).fetchall()
            return any(
                _normalize_entity_text(r["message"]) == target_msg
                and (not target_at or r["remind_at"][:16] == target_at)
                for r in rows
            )

        if tool_name == "save_note":
            target_title = _normalize_entity_text(str(arguments.get("title", "")))
            target_content = _normalize_entity_text(str(arguments.get("content", "")))
            if not target_title or not target_content:
                return True
            with self._connect() as conn:
                rows = conn.execute("SELECT title, content FROM notes").fetchall()
            return any(
                _normalize_entity_text(r["title"]) == target_title
                and _normalize_entity_text(r["content"]) == target_content
                for r in rows
            )

        return False

    def get_vector_rows(self, entity_type: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT entity_type, entity_id, text_hash, vector FROM semantic_vectors"
        params: tuple[Any, ...] = ()
        if entity_type:
            sql += " WHERE entity_type = ?"
            params = (entity_type,)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def upsert_vector(self, entity_type: str, entity_id: int, text_hash: str, vector_blob: bytes) -> None:
        ts = now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO semantic_vectors (entity_type, entity_id, text_hash, vector, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(entity_type, entity_id)
                DO UPDATE SET text_hash = excluded.text_hash, vector = excluded.vector, updated_at = excluded.updated_at
                """,
                (entity_type, int(entity_id), text_hash, vector_blob, ts),
            )


def _normalize_entity_text(text: str) -> str:
    return re.sub(r"\W+", " ", (text or "").lower()).strip()


def _normalize_tags(tags: list[str] | str | None) -> list[str]:
    if not tags:
        return []
    raw = tags.split(",") if isinstance(tags, str) else tags
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw:
        t = str(item).strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            cleaned.append(t)
    return cleaned
