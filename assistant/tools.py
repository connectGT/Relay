"""Tool registry with HITL destructive-action flags and reversible action IDs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from dateutil import parser as date_parser

from assistant.database import VALID_PRIORITIES, VALID_RECURRENCES, VALID_STATUSES, Database, now_iso


def normalize_datetime(value: str) -> str:
    """Parse a date/time string into local ISO-8601 format (YYYY-MM-DDTHH:MM:SS)."""
    if not value or not isinstance(value, str):
        raise ValueError("Datetime string cannot be empty.")
    try:
        parsed = date_parser.parse(value.strip())
    except (ValueError, OverflowError) as exc:
        raise ValueError(
            f"Invalid datetime '{value}'. Use ISO format like '2026-12-15T09:00:00'."
        ) from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed.replace(microsecond=0).isoformat()


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., dict[str, Any]]
    requires_approval: bool = False
    label: str = ""

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def to_gemini_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ToolRegistry:
    """Registry exposing 12 typed tools with approval gates on destructive mutations."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._tools: dict[str, Tool] = {}
        self._register_tools()

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def to_openai_tools(self) -> list[dict[str, Any]]:
        return [t.to_openai_schema() for t in self._tools.values()]

    def to_gemini_tools(self) -> list[dict[str, Any]]:
        return [{"functionDeclarations": [t.to_gemini_schema() for t in self._tools.values()]}]

    def describe_approval(self, name: str, arguments: dict[str, Any]) -> str:
        """Build a human-friendly confirmation prompt without exposing raw DB IDs."""
        if name == "delete_note":
            note = self.db.get_note(int(arguments.get("note_id", 0)))
            title = note["title"] if note else "selected note"
            return f"Delete note '{title}'?"
        if name == "delete_reminder":
            rem = self.db.get_reminder(int(arguments.get("reminder_id", 0)))
            msg = rem["message"] if rem else "selected reminder"
            return f"Delete reminder '{msg}'?"
        if name == "delete_task":
            task = self.db.get_task(int(arguments.get("task_id", 0)))
            title = task["title"] if task else "selected task"
            return f"Delete task '{title}'?"
        return f"Confirm action '{name}'?"

    def execute(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        tool = self._tools.get(name)
        if not tool:
            return {"status": "error", "error": f"Unknown tool '{name}'."}
        try:
            return tool.handler(**(arguments or {}))
        except (TypeError, ValueError) as exc:
            return {"status": "error", "error": str(exc)}
        except Exception as exc:
            return {"status": "error", "error": f"Tool '{name}' failed: {exc}"}

    def _register_tools(self) -> None:
        tools = [
            Tool(
                name="save_note",
                label="Saved note",
                description="Save a note with a title, Markdown body content, and optional tags.",
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Short note title."},
                        "content": {"type": "string", "description": "Note body (Markdown supported)."},
                        "tags": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional tags.",
                        },
                    },
                    "required": ["title", "content"],
                },
                handler=self._save_note,
            ),
            Tool(
                name="search_notes",
                label="Searched notes",
                description="Search saved notes with SQLite FTS5 ranking, or list all notes when empty.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query."},
                    },
                    "required": [],
                },
                handler=self._search_notes,
            ),
            Tool(
                name="delete_note",
                label="Deleted note",
                requires_approval=True,
                description="Delete a note by ID (requires user approval before execution).",
                parameters={
                    "type": "object",
                    "properties": {
                        "note_id": {"type": "integer", "description": "Numeric ID of the note."},
                    },
                    "required": ["note_id"],
                },
                handler=self._delete_note,
            ),
            Tool(
                name="create_reminder",
                label="Scheduled reminder",
                description="Create a time-based reminder using ISO-8601 datetime and optional recurrence.",
                parameters={
                    "type": "object",
                    "properties": {
                        "message": {"type": "string", "description": "Reminder message."},
                        "remind_at": {"type": "string", "description": "ISO-8601 datetime string."},
                        "recurrence": {
                            "type": "string",
                            "enum": list(VALID_RECURRENCES),
                            "description": "Optional repeat interval: none, daily, weekdays, or weekly.",
                        },
                    },
                    "required": ["message", "remind_at"],
                },
                handler=self._create_reminder,
            ),
            Tool(
                name="list_reminders",
                label="Checked reminders",
                description="List active, due, or completed reminders.",
                parameters={
                    "type": "object",
                    "properties": {
                        "include_done": {"type": "boolean", "description": "Include completed reminders."},
                        "only_due": {"type": "boolean", "description": "Return only overdue/due reminders."},
                    },
                    "required": [],
                },
                handler=self._list_reminders,
            ),
            Tool(
                name="complete_reminder",
                label="Completed reminder",
                description="Mark a reminder as done by numeric ID.",
                parameters={
                    "type": "object",
                    "properties": {
                        "reminder_id": {"type": "integer", "description": "Numeric ID of the reminder."},
                    },
                    "required": ["reminder_id"],
                },
                handler=self._complete_reminder,
            ),
            Tool(
                name="delete_reminder",
                label="Deleted reminder",
                requires_approval=True,
                description="Delete a reminder by ID (requires user approval before execution).",
                parameters={
                    "type": "object",
                    "properties": {
                        "reminder_id": {"type": "integer", "description": "Numeric ID of the reminder."},
                    },
                    "required": ["reminder_id"],
                },
                handler=self._delete_reminder,
            ),
            Tool(
                name="create_task",
                label="Created task",
                description="Create a new task with optional priority and due date.",
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Actionable task title."},
                        "priority": {
                            "type": "string",
                            "enum": list(VALID_PRIORITIES),
                            "description": "Priority: low, medium, or high.",
                        },
                        "due_at": {"type": "string", "description": "Optional ISO-8601 due datetime."},
                    },
                    "required": ["title"],
                },
                handler=self._create_task,
            ),
            Tool(
                name="list_tasks",
                label="Listed tasks",
                description="List tasks filtered by status, priority, or keyword.",
                parameters={
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "enum": list(VALID_STATUSES)},
                        "priority": {"type": "string", "enum": list(VALID_PRIORITIES)},
                        "query": {"type": "string"},
                    },
                    "required": [],
                },
                handler=self._list_tasks,
            ),
            Tool(
                name="complete_task",
                label="Completed task",
                description="Mark a task as done by numeric ID.",
                parameters={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "integer", "description": "Numeric ID of the task."},
                    },
                    "required": ["task_id"],
                },
                handler=self._complete_task,
            ),
            Tool(
                name="delete_task",
                label="Deleted task",
                requires_approval=True,
                description="Delete a task by ID (requires user approval before execution).",
                parameters={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "integer", "description": "Numeric ID of the task."},
                    },
                    "required": ["task_id"],
                },
                handler=self._delete_task,
            ),
            Tool(
                name="undo_last_action",
                label="Reverted action",
                description="Undo the most recent create, update, complete, or delete action.",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=self._undo_last_action,
            ),
        ]
        for tool in tools:
            self._tools[tool.name] = tool

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------
    def _save_note(
        self, title: str, content: str, tags: list[str] | None = None
    ) -> dict[str, Any]:
        if not str(title).strip() or not str(content).strip():
            raise ValueError("Note title and content cannot be empty.")
        note, action_id = self.db.create_note(title=title, content=content, tags=tags)
        return {"status": "ok", "action_id": action_id, "note": note}

    def _search_notes(self, query: str = "") -> dict[str, Any]:
        notes = self.db.search_notes(query=query)
        if not notes and query.strip():
            from assistant.memory import sync_and_search

            sem_hits = sync_and_search(self.db, query, top_k=5, entity_types=("note",))
            seen: set[int] = set()
            for hit in sem_hits:
                nid = int(hit["id"])
                if nid not in seen:
                    note = self.db.get_note(nid)
                    if note:
                        notes.append(note)
                        seen.add(nid)
        return {"status": "ok", "count": len(notes), "notes": notes}

    def _delete_note(self, note_id: int) -> dict[str, Any]:
        deleted, action_id = self.db.delete_note(int(note_id))
        if not deleted:
            return {"status": "error", "error": "Note not found."}
        return {"status": "ok", "action_id": action_id, "deleted_note_id": int(note_id)}

    def _create_reminder(
        self, message: str, remind_at: str, recurrence: str = "none"
    ) -> dict[str, Any]:
        if not str(message).strip():
            raise ValueError("Reminder message cannot be empty.")
        iso = normalize_datetime(remind_at)
        rem, action_id = self.db.create_reminder(
            message=message, remind_at=iso, recurrence=recurrence
        )
        return {"status": "ok", "action_id": action_id, "reminder": rem, "current_time": now_iso()}

    def _list_reminders(
        self, include_done: bool = False, only_due: bool = False
    ) -> dict[str, Any]:
        reminders = self.db.list_reminders(
            include_done=bool(include_done), only_due=bool(only_due)
        )
        return {"status": "ok", "count": len(reminders), "reminders": reminders}

    def _complete_reminder(self, reminder_id: int) -> dict[str, Any]:
        res = self.db.complete_reminder(int(reminder_id))
        if not res:
            return {"status": "error", "error": "Reminder not found."}
        rem, action_id = res
        return {"status": "ok", "action_id": action_id, "reminder": rem}

    def _delete_reminder(self, reminder_id: int) -> dict[str, Any]:
        deleted, action_id = self.db.delete_reminder(int(reminder_id))
        if not deleted:
            return {"status": "error", "error": "Reminder not found."}
        return {"status": "ok", "action_id": action_id, "deleted_reminder_id": int(reminder_id)}

    def _create_task(
        self, title: str, priority: str = "medium", due_at: str | None = None
    ) -> dict[str, Any]:
        if not str(title).strip():
            raise ValueError("Task title cannot be empty.")
        due_iso = normalize_datetime(due_at) if due_at else None
        task, action_id = self.db.create_task(title=title, priority=priority, due_at=due_iso)
        return {"status": "ok", "action_id": action_id, "task": task}

    def _list_tasks(
        self, status: str | None = None, priority: str | None = None, query: str = ""
    ) -> dict[str, Any]:
        tasks = self.db.list_tasks(status=status, priority=priority, query=query)
        return {"status": "ok", "count": len(tasks), "tasks": tasks}

    def _complete_task(self, task_id: int) -> dict[str, Any]:
        res = self.db.update_task(int(task_id), status="done")
        if not res:
            return {"status": "error", "error": "Task not found."}
        task, action_id = res
        return {"status": "ok", "action_id": action_id, "task": task}

    def _delete_task(self, task_id: int) -> dict[str, Any]:
        deleted, action_id = self.db.delete_task(int(task_id))
        if not deleted:
            return {"status": "error", "error": "Task not found."}
        return {"status": "ok", "action_id": action_id, "deleted_task_id": int(task_id)}

    def _undo_last_action(self) -> dict[str, Any]:
        reverted = self.db.undo_action()
        if not reverted:
            return {"status": "error", "error": "There are no recent actions to undo."}
        return {"status": "ok", "undone_action": reverted}
