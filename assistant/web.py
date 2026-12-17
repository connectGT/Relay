"""FastAPI server for Relay (Workspace + Streaming Copilot + Approval Gates + Traces)."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from typing import Any, Iterator

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from assistant.agent import AssistantAgent
from assistant.config import PROJECT_ROOT, Settings
from assistant.database import Database
from assistant.ingest import extract_chat_text_from_bytes, ingest_whatsapp_chat
from assistant.llm import LLMClient, LLMError
from assistant.memory import attach_related_notes, build_daily_brief, semantic_search
from assistant.router import build_privacy_xray
from assistant.tools import normalize_datetime


STATIC_DIR = PROJECT_ROOT / "static"


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1)
    session_id: str = Field(default="default")
    routing_mode: str = Field(default="auto")


class NoteRequest(BaseModel):
    title: str = Field(..., min_length=1)
    content: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)


class NoteUpdateRequest(BaseModel):
    title: str | None = None
    content: str | None = None
    tags: list[str] | None = None


class ReminderRequest(BaseModel):
    message: str = Field(..., min_length=1)
    remind_at: str = Field(..., min_length=1)
    recurrence: str = Field(default="none")


class ReminderUpdateRequest(BaseModel):
    message: str | None = None
    remind_at: str | None = None
    recurrence: str | None = None


class TaskRequest(BaseModel):
    title: str = Field(..., min_length=1)
    priority: str = Field(default="medium")
    due_at: str | None = Field(default=None)


class TaskUpdateRequest(BaseModel):
    title: str | None = None
    priority: str | None = None
    status: str | None = None
    due_at: str | None = None


class SnoozeRequest(BaseModel):
    minutes: int = Field(default=10, ge=1, le=1440)


class XRayRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    routing_mode: str = Field(default="auto")


def _ics_escape(val: str) -> str:
    return (
        val.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _to_ics_dt(iso_str: str) -> str:
    dt = datetime.fromisoformat(iso_str)
    return dt.strftime("%Y%m%dT%H%M%S")


def create_app(
    settings: Settings | None = None,
    cloud_client: LLMClient | None = None,
    local_client: LLMClient | None = None,
) -> FastAPI:
    resolved = settings or Settings.from_env()
    db = Database(resolved.db_path)
    agent = AssistantAgent(
        db=db,
        settings=resolved,
        cloud_client=cloud_client,
        local_client=local_client,
    )

    application = FastAPI(title="Relay", version="2.0.0")
    application.state.db = db
    application.state.settings = resolved
    application.state.agent = agent

    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.middleware("http")
    async def no_cache_assets(request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        if request.url.path in ("/", "/sw.js", "/manifest.json") or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
            response.headers["Pragma"] = "no-cache"
        return response

    @application.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @application.get("/manifest.json", include_in_schema=False)
    def manifest() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "manifest.json",
            media_type="application/manifest+json",
        )

    @application.get("/sw.js", include_in_schema=False)
    def service_worker() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "sw.js",
            media_type="application/javascript",
            headers={"Service-Worker-Allowed": "/"},
        )

    @application.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        icon_path = STATIC_DIR / "icon-192.png"
        if icon_path.exists():
            return FileResponse(icon_path, media_type="image/png")
        return Response(status_code=204)

    @application.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "app": "Relay",
            "routing_mode": resolved.routing_mode,
            "local_provider": agent.local_client.provider_name,
            "local_model": agent.local_client.model_name,
            "cloud_configured": agent.cloud_client is not None,
            "cloud_provider": resolved.cloud_provider if agent.cloud_client else None,
            "cloud_model": resolved.cloud_model if agent.cloud_client else None,
        }

    @application.get("/api/state")
    def get_state(session_id: str = "default") -> dict[str, Any]:
        raw_notes = db.search_notes()
        raw_tasks = db.list_tasks()
        tasks_linked = attach_related_notes(db, raw_tasks, raw_notes)
        return {
            "health": health(),
            "today": db.get_today_overview(),
            "tasks": tasks_linked,
            "reminders": db.list_reminders(include_done=True),
            "notes": raw_notes,
            "audit": db.list_audit_log(limit=40),
            "traces": db.list_traces(session_id=session_id, limit=20),
            "ingest_batches": db.list_ingest_batches(limit=10),
            "brief": build_daily_brief(db),
            "history": db.get_chat_history(session_id=session_id),
        }

    @application.get("/api/semantic/search")
    def api_semantic_search(q: str = "", limit: int = 8) -> dict[str, Any]:
        return {"query": q, "results": semantic_search(db, q, top_k=max(1, min(limit, 20)))}

    @application.post("/api/privacy/xray")
    def api_privacy_xray(payload: XRayRequest) -> dict[str, Any]:
        return build_privacy_xray(
            payload.prompt,
            routing_mode=payload.routing_mode,
            cloud_available=agent.cloud_client is not None,
        )

    @application.get("/api/brief")
    def api_daily_brief() -> dict[str, Any]:
        return build_daily_brief(db)

    @application.get("/api/export/calendar.ics", include_in_schema=False)
    def export_calendar_ics() -> Response:
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Relay//Personal Workspace//EN",
            "CALSCALE:GREGORIAN",
            "X-WR-CALNAME:Relay Schedule",
        ]
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")

        rrule_map = {
            "daily": "RRULE:FREQ=DAILY",
            "weekdays": "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
            "weekly": "RRULE:FREQ=WEEKLY",
        }
        for rem in db.list_reminders(include_done=False):
            try:
                start_dt = datetime.fromisoformat(rem["remind_at"])
            except ValueError:
                continue
            end_dt = start_dt + timedelta(minutes=15)
            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:relay-reminder-{rem['id']}@relay.local",
                    f"DTSTAMP:{stamp}",
                    f"DTSTART:{start_dt.strftime('%Y%m%dT%H%M%S')}",
                    f"DTEND:{end_dt.strftime('%Y%m%dT%H%M%S')}",
                    f"SUMMARY:{_ics_escape(rem['message'])}",
                    "DESCRIPTION:Scheduled via Relay Copilot",
                ]
            )
            if rrule_map.get(rem.get("recurrence", "none")):
                lines.append(rrule_map[rem["recurrence"]])
            lines.extend(
                [
                    "BEGIN:VALARM",
                    "TRIGGER:-PT10M",
                    "ACTION:DISPLAY",
                    f"DESCRIPTION:{_ics_escape(rem['message'])}",
                    "END:VALARM",
                    "END:VEVENT",
                ]
            )

        prio_map = {"high": "1", "medium": "5", "low": "9"}
        for task in db.list_tasks(status="todo"):
            if not task.get("due_at"):
                continue
            try:
                start_dt = datetime.fromisoformat(task["due_at"])
            except ValueError:
                continue
            end_dt = start_dt + timedelta(minutes=30)
            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:relay-task-{task['id']}@relay.local",
                    f"DTSTAMP:{stamp}",
                    f"DTSTART:{start_dt.strftime('%Y%m%dT%H%M%S')}",
                    f"DTEND:{end_dt.strftime('%Y%m%dT%H%M%S')}",
                    f"SUMMARY:{_ics_escape('[Task] ' + task['title'])}",
                    f"PRIORITY:{prio_map.get(task['priority'], '5')}",
                    "END:VEVENT",
                ]
            )

        lines.append("END:VCALENDAR")
        ics_body = "\r\n".join(lines) + "\r\n"
        return Response(
            content=ics_body,
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="relay-schedule.ics"'},
        )

    @application.post("/api/chat")
    def chat(payload: ChatRequest) -> dict[str, Any]:
        try:
            res = agent.chat(
                payload.message,
                session_id=payload.session_id,
                routing_mode=payload.routing_mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "reply": res.reply,
            "tool_events": [e.to_dict() for e in res.tool_events],
            "meta": res.meta,
        }

    @application.post("/api/chat/stream")
    def chat_stream(payload: ChatRequest) -> StreamingResponse:
        def _events() -> Iterator[str]:
            try:
                for event in agent.chat_stream(
                    payload.message,
                    session_id=payload.session_id,
                    routing_mode=payload.routing_mode,
                ):
                    yield f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
            except (ValueError, LLMError) as exc:
                yield f"event: error\ndata: {json.dumps({'type': 'error', 'error': str(exc)})}\n\n"

        return StreamingResponse(
            _events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @application.post("/api/approvals/{approval_id}/confirm")
    def confirm_approval(approval_id: str) -> dict[str, Any]:
        approval = db.get_pending_approval(approval_id)
        if not approval:
            raise HTTPException(status_code=404, detail="Approval request not found")
        if approval["status"] != "pending":
            raise HTTPException(status_code=400, detail="Approval already resolved")

        t0 = time.perf_counter()
        result = agent.registry.execute(approval["tool_name"], approval["arguments"])
        tool_ms = round((time.perf_counter() - t0) * 1000, 1)
        db.resolve_pending_approval(approval_id, "approved")

        tool_def = agent.registry.get(approval["tool_name"])
        event = {
            "name": approval["tool_name"],
            "label": tool_def.label if tool_def else approval["tool_name"],
            "arguments": approval["arguments"],
            "result": result,
            "latency_ms": tool_ms,
            "action_id": result.get("action_id"),
        }
        reply_text = (
            f"Confirmed and executed: {approval['summary'].rstrip('?')}."
            if result.get("status") == "ok"
            else f"Could not complete action: {result.get('error', 'Failed')}"
        )
        db.append_chat_message(
            "assistant",
            reply_text,
            tool_events=[event],
            meta={"route": "local", "provider": "hitl-gate", "model": "user-approved", "bytes_sent": 0, "latency_ms": tool_ms},
            session_id=approval["session_id"],
        )
        return {"status": "approved", "reply": reply_text, "tool_event": event}

    @application.post("/api/approvals/{approval_id}/reject")
    def reject_approval(approval_id: str) -> dict[str, Any]:
        approval = db.get_pending_approval(approval_id)
        if not approval:
            raise HTTPException(status_code=404, detail="Approval request not found")
        if approval["status"] != "pending":
            raise HTTPException(status_code=400, detail="Approval already resolved")
        db.resolve_pending_approval(approval_id, "rejected")
        reply_text = f"Canceled: {approval['summary'].rstrip('?')}. Nothing was deleted."
        db.append_chat_message(
            "assistant",
            reply_text,
            meta={"route": "local", "provider": "hitl-gate", "model": "user-canceled", "bytes_sent": 0, "latency_ms": 0},
            session_id=approval["session_id"],
        )
        return {"status": "rejected", "reply": reply_text}

    @application.post("/api/undo")
    def undo(action_id: int | None = None) -> dict[str, Any]:
        reverted = db.undo_action(action_id=action_id)
        if not reverted:
            raise HTTPException(status_code=404, detail="Nothing to undo")
        return {"undone": reverted}

    @application.get("/api/audit")
    def list_audit() -> dict[str, Any]:
        return {"actions": db.list_audit_log()}

    @application.get("/api/ingest/batches")
    def list_ingest_batches() -> dict[str, Any]:
        return {"batches": db.list_ingest_batches()}

    @application.post("/api/ingest/whatsapp")
    async def ingest_whatsapp(
        file: UploadFile | None = File(default=None),
        text: str = Form(default=""),
        source_name: str = Form(default=""),
        routing_mode: str = Form(default="auto"),
        ignore_history: bool = Form(default=False),
        session_id: str = Form(default="default"),
    ) -> dict[str, Any]:
        max_bytes = 10 * 1024 * 1024
        if file is not None:
            raw = await file.read()
            if len(raw) > max_bytes:
                raise HTTPException(status_code=400, detail="Uploaded file exceeds 10 MB limit.")
            try:
                resolved_name, raw_text = extract_chat_text_from_bytes(
                    file.filename or "WhatsApp Chat", raw
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            label = source_name.strip() or resolved_name
        else:
            raw_text = text.strip()
            if not raw_text:
                raise HTTPException(
                    status_code=400,
                    detail="Upload a WhatsApp .zip/.txt export or paste chat messages.",
                )
            label = source_name.strip() or "Pasted WhatsApp Chat"

        try:
            return ingest_whatsapp_chat(
                agent,
                raw_text,
                source_name=label,
                routing_mode=routing_mode,
                ignore_history=ignore_history,
                session_id=session_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @application.get("/api/traces")
    def list_traces(session_id: str = "default") -> dict[str, Any]:
        return {"traces": db.list_traces(session_id=session_id)}

    @application.delete("/api/history")
    def clear_history(session_id: str = "default") -> dict[str, Any]:
        return {"deleted": db.clear_chat_history(session_id=session_id)}

    # Notes
    @application.get("/api/notes")
    def list_notes(query: str = "") -> dict[str, Any]:
        return {"notes": db.search_notes(query=query)}

    @application.post("/api/notes")
    def create_note(payload: NoteRequest) -> dict[str, Any]:
        note, action_id = db.create_note(payload.title, payload.content, payload.tags)
        return {"note": note, "action_id": action_id}

    @application.patch("/api/notes/{note_id}")
    def update_note(note_id: int, payload: NoteUpdateRequest) -> dict[str, Any]:
        res = db.update_note(note_id, title=payload.title, content=payload.content, tags=payload.tags)
        if not res:
            raise HTTPException(status_code=404, detail="Note not found")
        note, action_id = res
        return {"note": note, "action_id": action_id}

    @application.delete("/api/notes/{note_id}")
    def delete_note(note_id: int) -> dict[str, Any]:
        deleted, action_id = db.delete_note(note_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Note not found")
        return {"deleted": note_id, "action_id": action_id}

    # Reminders
    @application.get("/api/reminders")
    def list_reminders(include_done: bool = True) -> dict[str, Any]:
        return {"reminders": db.list_reminders(include_done=include_done)}

    @application.post("/api/reminders")
    def create_reminder(payload: ReminderRequest) -> dict[str, Any]:
        try:
            iso = normalize_datetime(payload.remind_at)
            rem, action_id = db.create_reminder(
                payload.message, iso, recurrence=payload.recurrence
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"reminder": rem, "action_id": action_id}

    @application.patch("/api/reminders/{reminder_id}")
    def update_reminder(reminder_id: int, payload: ReminderUpdateRequest) -> dict[str, Any]:
        try:
            iso = normalize_datetime(payload.remind_at) if payload.remind_at else None
            res = db.update_reminder(
                reminder_id,
                message=payload.message,
                remind_at=iso,
                recurrence=payload.recurrence,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not res:
            raise HTTPException(status_code=404, detail="Reminder not found")
        rem, action_id = res
        return {"reminder": rem, "action_id": action_id}

    @application.post("/api/reminders/{reminder_id}/complete")
    def complete_reminder(reminder_id: int) -> dict[str, Any]:
        res = db.complete_reminder(reminder_id)
        if not res:
            raise HTTPException(status_code=404, detail="Reminder not found")
        rem, action_id = res
        return {"reminder": rem, "action_id": action_id}

    @application.post("/api/reminders/{reminder_id}/snooze")
    def snooze_reminder(reminder_id: int, payload: SnoozeRequest | None = None) -> dict[str, Any]:
        mins = payload.minutes if payload else 10
        res = db.snooze_reminder(reminder_id, minutes=mins)
        if not res:
            raise HTTPException(status_code=404, detail="Reminder not found")
        rem, action_id = res
        return {"reminder": rem, "action_id": action_id}

    @application.delete("/api/reminders/{reminder_id}")
    def delete_reminder(reminder_id: int) -> dict[str, Any]:
        deleted, action_id = db.delete_reminder(reminder_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Reminder not found")
        return {"deleted": reminder_id, "action_id": action_id}

    # Tasks
    @application.get("/api/tasks")
    def list_tasks(query: str = "") -> dict[str, Any]:
        return {"tasks": db.list_tasks(query=query)}

    @application.post("/api/tasks")
    def create_task(payload: TaskRequest) -> dict[str, Any]:
        try:
            due_iso = normalize_datetime(payload.due_at) if payload.due_at else None
            task, action_id = db.create_task(payload.title, payload.priority, due_iso)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"task": task, "action_id": action_id}

    @application.patch("/api/tasks/{task_id}")
    def update_task(task_id: int, payload: TaskUpdateRequest) -> dict[str, Any]:
        try:
            due_iso = normalize_datetime(payload.due_at) if payload.due_at else None
            res = db.update_task(
                task_id,
                title=payload.title,
                priority=payload.priority,
                status=payload.status,
                due_at=due_iso,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not res:
            raise HTTPException(status_code=404, detail="Task not found")
        task, action_id = res
        return {"task": task, "action_id": action_id}

    @application.delete("/api/tasks/{task_id}")
    def delete_task(task_id: int) -> dict[str, Any]:
        deleted, action_id = db.delete_task(task_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Task not found")
        return {"deleted": task_id, "action_id": action_id}

    return application


app = create_app()
