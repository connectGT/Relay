"""LLM provider clients supporting tool calling and byte-level payload telemetry."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

import httpx

from assistant.config import Settings
from assistant.tools import ToolRegistry


class LLMError(RuntimeError):
    """Raised when an LLM provider call fails."""


class LLMConfigurationError(LLMError):
    """Raised when required provider credentials are missing."""


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(slots=True)
class LLMResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_assistant_message: dict[str, Any] = field(default_factory=dict)
    bytes_sent: int = 0


class LLMClient(Protocol):
    provider_name: str
    model_name: str

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        registry: ToolRegistry,
    ) -> LLMResponse:
        ...


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


class GeminiClient:
    """Google Gemini REST client using native functionDeclarations."""

    def __init__(self, settings: Settings, timeout: float = 40.0) -> None:
        if not settings.cloud_api_key:
            raise LLMConfigurationError("GEMINI_API_KEY is not configured.")
        self.settings = settings
        self.timeout = timeout
        self.provider_name = "gemini"
        self.model_name = settings.cloud_model

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        registry: ToolRegistry,
    ) -> LLMResponse:
        contents: list[dict[str, Any]] = []
        for msg in messages:
            role = msg["role"]
            if role == "user":
                contents.append({"role": "user", "parts": [{"text": msg["content"]}]})
            elif role == "assistant":
                contents.append({"role": "model", "parts": [{"text": msg["content"]}]})
            elif role == "assistant_raw":
                contents.append(msg["raw"])
            elif role == "tool_results":
                parts = [
                    {"functionResponse": {"name": r["name"], "response": r["output"]}}
                    for r in msg["results"]
                ]
                contents.append({"role": "user", "parts": parts})

        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "tools": registry.to_gemini_tools(),
        }
        body_bytes = json.dumps(payload).encode("utf-8")
        url = f"{self.settings.cloud_base_url}/models/{self.settings.cloud_model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.settings.cloud_api_key,
        }

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, headers=headers, content=body_bytes)
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMError(f"Gemini API request failed: {exc}") from exc

        candidates = resp.json().get("candidates") or []
        if not candidates:
            raise LLMError("Gemini returned no candidates.")

        content = candidates[0].get("content") or {"role": "model", "parts": []}
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []

        for idx, part in enumerate(content.get("parts") or []):
            if "text" in part and not part.get("thought"):
                text_parts.append(part["text"])
            if "functionCall" in part:
                fc = part["functionCall"]
                tool_calls.append(
                    ToolCall(
                        id=f"gemini_{idx}",
                        name=fc.get("name", ""),
                        arguments=_parse_args(fc.get("args")),
                    )
                )

        return LLMResponse(
            text="\n".join(text_parts).strip(),
            tool_calls=tool_calls,
            raw_assistant_message=content,
            bytes_sent=len(body_bytes),
        )


class OpenAICompatibleClient:
    """Client for OpenAI and compatible /v1/chat/completions endpoints."""

    def __init__(self, settings: Settings, timeout: float = 40.0) -> None:
        if not settings.cloud_api_key and "localhost" not in settings.cloud_base_url:
            raise LLMConfigurationError("OPENAI_API_KEY is not configured.")
        self.settings = settings
        self.timeout = timeout
        self.provider_name = "openai"
        self.model_name = settings.cloud_model

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        registry: ToolRegistry,
    ) -> LLMResponse:
        wire_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in messages:
            role = msg["role"]
            if role in ("user", "assistant"):
                wire_messages.append({"role": role, "content": msg["content"]})
            elif role == "assistant_raw":
                wire_messages.append(msg["raw"])
            elif role == "tool_results":
                for r in msg["results"]:
                    wire_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": r["tool_call_id"],
                            "content": json.dumps(r["output"]),
                        }
                    )

        payload = {
            "model": self.settings.cloud_model,
            "messages": wire_messages,
            "tools": registry.to_openai_tools(),
            "tool_choice": "auto",
        }
        body_bytes = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.settings.cloud_api_key:
            headers["Authorization"] = f"Bearer {self.settings.cloud_api_key}"

        url = f"{self.settings.cloud_base_url}/chat/completions"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, headers=headers, content=body_bytes)
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMError(f"OpenAI API request failed: {exc}") from exc

        choices = resp.json().get("choices") or []
        if not choices:
            raise LLMError("LLM returned no choices.")

        raw_msg = choices[0].get("message") or {}
        tool_calls = [
            ToolCall(
                id=tc.get("id") or f"call_{idx}",
                name=(tc.get("function") or {}).get("name", ""),
                arguments=_parse_args((tc.get("function") or {}).get("arguments")),
            )
            for idx, tc in enumerate(raw_msg.get("tool_calls") or [])
            if (tc.get("function") or {}).get("name")
        ]
        return LLMResponse(
            text=(raw_msg.get("content") or "").strip(),
            tool_calls=tool_calls,
            raw_assistant_message=raw_msg,
            bytes_sent=len(body_bytes),
        )


def _extract_tool_calls_from_text(
    text: str, registry: ToolRegistry
) -> list[ToolCall]:
    """Extract tool-call JSON emitted inside message.content by local models."""
    cleaned = text.strip()
    if not cleaned:
        return []

    # Strip <tool_call>...</tool_call> or markdown ```json ... ``` wrappers if present
    cleaned = re.sub(r"</?tool_call>", "", cleaned).strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.I)
    if fence:
        cleaned = fence.group(1).strip()

    candidates: list[Any] = []
    try:
        parsed = json.loads(cleaned)
        candidates = parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        for m in re.finditer(r"\{[\s\S]*\}", cleaned):
            try:
                obj = json.loads(m.group(0))
                candidates.append(obj)
                break
            except json.JSONDecodeError:
                continue

    calls: list[ToolCall] = []
    for idx, item in enumerate(candidates):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name or registry.get(name) is None:
            continue
        args = _parse_args(item.get("arguments"))
        calls.append(ToolCall(id=f"ollama_text_{idx}", name=name, arguments=args))
    return calls


class OllamaClient:
    """Local Ollama /api/chat client (0B sent externally)."""

    def __init__(self, settings: Settings, timeout: float = 120.0) -> None:
        self.settings = settings
        self.timeout = timeout
        self.provider_name = "ollama"
        self.model_name = settings.local_model

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        registry: ToolRegistry,
    ) -> LLMResponse:
        wire_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in messages:
            role = msg["role"]
            if role in ("user", "assistant"):
                wire_messages.append({"role": role, "content": msg["content"]})
            elif role == "assistant_raw":
                wire_messages.append(msg["raw"])
            elif role == "tool_results":
                for r in msg["results"]:
                    wire_messages.append({"role": "tool", "content": json.dumps(r["output"])})

        url = f"{self.settings.ollama_base_url}/api/chat"
        payload = {
            "model": self.settings.local_model,
            "messages": wire_messages,
            "tools": registry.to_openai_tools(),
            "stream": False,
            "keep_alive": "15m",
        }
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama unavailable at {url}: {exc}") from exc

        raw_msg = resp.json().get("message") or {}
        text = (raw_msg.get("content") or "").strip()
        tool_calls = [
            ToolCall(
                id=f"ollama_{idx}",
                name=(tc.get("function") or {}).get("name", ""),
                arguments=_parse_args((tc.get("function") or {}).get("arguments")),
            )
            for idx, tc in enumerate(raw_msg.get("tool_calls") or [])
            if (tc.get("function") or {}).get("name")
        ]

        normalized_raw = raw_msg
        if not tool_calls and text:
            extracted = _extract_tool_calls_from_text(text, registry)
            if extracted:
                tool_calls = extracted
                text = ""
                normalized_raw = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": c.name, "arguments": c.arguments}}
                        for c in extracted
                    ],
                }

        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
            raw_assistant_message=normalized_raw,
            bytes_sent=0,
        )


class LocalRuleClient:
    """Deterministic on-device tool parser for local privacy execution and offline mode."""

    provider_name = "local-engine"
    model_name = "local-rule-engine"

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        registry: ToolRegistry,
    ) -> LLMResponse:
        last = messages[-1]
        if last["role"] == "tool_results":
            return LLMResponse(text=self._format_results(last["results"]), bytes_sent=0)

        text = last["content"].strip()
        lower = text.lower()

        if any(k in lower for k in ("undo", "revert last")):
            return self._call("undo_last_action", {})

        if m := re.match(r"^(?:save|add|create)\s+(?:a\s+)?note\b[:\-]?\s*(.+)$", text, re.I):
            body = m.group(1).strip()
            title, content = body.split(":", 1) if ":" in body else ("Quick Note", body)
            return self._call("save_note", {"title": title.strip(), "content": content.strip()})

        if m := re.match(r"^delete\s+note\s+(.+)$", text, re.I):
            target = m.group(1).strip().strip("'\"")
            if target.lstrip("#").isdigit():
                return self._call("delete_note", {"note_id": int(target.lstrip("#"))})
            matches = registry.db.search_notes(target)
            if matches:
                return self._call("delete_note", {"note_id": matches[0]["id"]})
            return LLMResponse(text=f"Could not find a note matching '{target}'.", bytes_sent=0)

        if any(k in lower for k in ("list notes", "show notes", "search notes", "find notes", "my notes")):
            m = re.search(r"(?:about|for)\s+(.+)$", text, re.I)
            return self._call("search_notes", {"query": m.group(1).strip() if m else ""})

        if m := re.match(r"^remind\s+me\b\s*(.+)$", text, re.I):
            parsed = self._parse_reminder_intent(m.group(1))
            if parsed:
                return self._call("create_reminder", parsed)

        if m := re.match(r"^delete\s+reminder\s+(.+)$", text, re.I):
            target = m.group(1).strip().strip("'\"")
            if target.lstrip("#").isdigit():
                return self._call("delete_reminder", {"reminder_id": int(target.lstrip("#"))})
            matches = [r for r in registry.db.list_reminders(include_done=True) if target.lower() in r["message"].lower()]
            if matches:
                return self._call("delete_reminder", {"reminder_id": matches[0]["id"]})
            return LLMResponse(text=f"Could not find a reminder matching '{target}'.", bytes_sent=0)

        if any(k in lower for k in ("list reminders", "show reminders", "due reminders", "my reminders")):
            return self._call("list_reminders", {"only_due": "due" in lower})

        if m := re.match(r"^(?:add|create)\s+(?:a\s+)?(?:(high|medium|low)\s+priority\s+)?task\b[:\-]?\s*(.+)$", text, re.I):
            return self._call(
                "create_task",
                {"title": m.group(2).strip(), "priority": (m.group(1) or "medium").lower()},
            )

        if m := re.match(r"^delete\s+task\s+(.+)$", text, re.I):
            target = m.group(1).strip().strip("'\"")
            if target.lstrip("#").isdigit():
                return self._call("delete_task", {"task_id": int(target.lstrip("#"))})
            matches = registry.db.list_tasks(query=target)
            if matches:
                return self._call("delete_task", {"task_id": matches[0]["id"]})
            return LLMResponse(text=f"Could not find a task matching '{target}'.", bytes_sent=0)

        if m := re.match(r"^(?:complete|finish|done)\s+task\s+(.+)$", text, re.I):
            target = m.group(1).strip().strip("'\"")
            if target.lstrip("#").isdigit():
                return self._call("complete_task", {"task_id": int(target.lstrip("#"))})
            matches = registry.db.list_tasks(status="todo", query=target)
            if matches:
                return self._call("complete_task", {"task_id": matches[0]["id"]})
            return LLMResponse(text=f"Could not find an open task matching '{target}'.", bytes_sent=0)

        if any(k in lower for k in ("list tasks", "show tasks", "my tasks", "what tasks")):
            return self._call("list_tasks", {})

        return LLMResponse(
            text=(
                "Handled locally on device. Try natural actions like:\n"
                "• Add high priority task Prepare slides\n"
                "• Remind me to call advisor in 15 minutes\n"
                "• Save note Meeting: Confirm demo time with alex@example.com\n"
                "• Complete task Prepare slides · Delete task Prepare slides · Undo"
            ),
            bytes_sent=0,
        )

    @staticmethod
    def _parse_reminder_intent(rest: str) -> dict[str, Any] | None:
        lower = rest.lower()
        rec = "none"
        freq_patterns = (
            (r"\b(?:every\s+weekdays?|weekdays)\b", "weekdays"),
            (r"\b(?:every\s+week|weekly)\b", "weekly"),
            (r"\b(?:every\s+days?|daily)\b", "daily"),
        )
        cleaned = rest
        for pat, rec_val in freq_patterns:
            if re.search(pat, lower):
                rec = rec_val
                cleaned = re.sub(pat, " ", cleaned, flags=re.I)
                break

        now_dt = datetime.now().replace(second=0, microsecond=0)
        remind_at: str | None = None

        if rel_m := re.search(r"\bin\s+(\d+)\s*(min|minute|minutes|hour|hours)\b", cleaned, re.I):
            amt = int(rel_m.group(1))
            delta = timedelta(hours=amt) if "hour" in rel_m.group(2).lower() else timedelta(minutes=amt)
            remind_at = (now_dt + delta).isoformat()
            cleaned = cleaned[: rel_m.start()] + " " + cleaned[rel_m.end() :]
        else:
            tomorrow = bool(re.search(r"\btomorrow\b", cleaned, re.I))
            cleaned = re.sub(r"\b(?:tomorrow|today)\b", " ", cleaned, flags=re.I)
            t_m = re.search(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", cleaned, re.I) or re.search(
                r"\bat\s+(\d{1,2}):(\d{2})\b", cleaned, re.I
            )
            if t_m:
                hour = int(t_m.group(1))
                minute = int(t_m.group(2) or 0)
                ampm = (t_m.group(3) or "").lower() if t_m.lastindex and t_m.lastindex >= 3 else ""
                if ampm == "pm" and hour != 12:
                    hour += 12
                elif ampm == "am" and hour == 12:
                    hour = 0
                if 0 <= hour <= 23 and 0 <= minute <= 59:
                    target = (now_dt + timedelta(days=1 if tomorrow else 0)).replace(hour=hour, minute=minute)
                    if not tomorrow and target <= now_dt:
                        target += timedelta(days=1)
                    remind_at = target.isoformat()
                    cleaned = cleaned[: t_m.start()] + " " + cleaned[t_m.end() :]

        if not remind_at:
            return None

        msg = re.sub(r"\s+", " ", cleaned).strip()
        msg = re.sub(r"^(?:to\s+|about\s+)", "", msg, flags=re.I).strip(" ,.-")
        if not msg:
            return None
        return {"message": msg, "remind_at": remind_at, "recurrence": rec}

    @staticmethod
    def _call(name: str, arguments: dict[str, Any]) -> LLMResponse:
        return LLMResponse(
            text="",
            tool_calls=[ToolCall(id=f"local_{name}", name=name, arguments=arguments)],
            raw_assistant_message={"role": "assistant", "content": ""},
            bytes_sent=0,
        )

    @staticmethod
    def _format_results(results: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for item in results:
            name, out = item["name"], item["output"]
            if out.get("status") != "ok":
                lines.append(f"Error: {out.get('error', 'Failed')}")
            elif name == "save_note":
                lines.append(f"Saved note \"{out['note']['title']}\".")
            elif name == "search_notes":
                notes = out["notes"]
                lines.append(
                    "No matching notes found."
                    if not notes
                    else "\n".join(f"• {n['title']}: {n['content']}" for n in notes)
                )
            elif name == "create_reminder":
                r = out["reminder"]
                lines.append(f"Scheduled reminder \"{r['message']}\" for {r['remind_at']}.")
            elif name == "list_reminders":
                rems = out["reminders"]
                lines.append(
                    "No active reminders."
                    if not rems
                    else "\n".join(f"• {r['message']} ({r['remind_at']})" for r in rems)
                )
            elif name == "create_task":
                t = out["task"]
                lines.append(f"Created {t['priority']}-priority task \"{t['title']}\".")
            elif name == "complete_task":
                lines.append(f"Marked \"{out['task']['title']}\" as done.")
            elif name == "list_tasks":
                tasks = out["tasks"]
                lines.append(
                    "No tasks found."
                    if not tasks
                    else "\n".join(f"• [{t['priority']}] {t['title']} ({t['status']})" for t in tasks)
                )
            elif name == "undo_last_action":
                lines.append(f"Reverted: {out['undone_action']['summary']}.")
            else:
                lines.append(json.dumps(out))
        return "\n".join(lines)


def build_cloud_client(settings: Settings) -> LLMClient:
    if settings.cloud_provider == "openai":
        return OpenAICompatibleClient(settings)
    return GeminiClient(settings)


def build_local_client(settings: Settings) -> LLMClient:
    if settings.local_provider == "ollama":
        return OllamaClient(settings)
    return LocalRuleClient()
