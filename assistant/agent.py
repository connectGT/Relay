"""Relay ReAct Agent combining Hybrid Privacy Routing, SSE streaming, and HITL Approval Gates."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterator

from assistant.config import Settings
from assistant.database import Database
from assistant.llm import (
    LLMClient,
    LLMError,
    LocalRuleClient,
    build_cloud_client,
    build_local_client,
)
from assistant.router import RouteDecision, build_privacy_xray, classify_and_route, restore_pii
from assistant.tools import ToolRegistry


@dataclass(slots=True)
class ToolEvent:
    name: str
    label: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    latency_ms: float
    action_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "arguments": self.arguments,
            "result": self.result,
            "latency_ms": self.latency_ms,
            "action_id": self.action_id,
        }


@dataclass(slots=True)
class AgentReply:
    reply: str
    tool_events: list[ToolEvent] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


def build_system_prompt(current_time: datetime | None = None) -> str:
    now = (current_time or datetime.now()).replace(microsecond=0)
    return (
        "You are Relay, a personal productivity copilot backed by SQLite.\n"
        f"Current local date and time: {now.isoformat()} ({now.strftime('%A')}).\n\n"
        "Guidelines:\n"
        "1. Use tools to save/search/delete notes, manage reminders, manage tasks, or undo actions.\n"
        "2. Resolve relative dates ('tomorrow at 9am', 'in 15 minutes') to ISO-8601 (YYYY-MM-DDTHH:MM:SS).\n"
        "3. When referring to notes, tasks, or reminders in your reply, use their title or text—never expose raw internal database IDs like '#1'.\n"
        "4. If the user references an item by title before deleting or completing, search/list first to obtain the exact ID for the tool call.\n"
        "5. Keep replies concise, direct, and grounded strictly in tool results."
    )


class AssistantAgent:
    """Orchestrates Privacy Router selection, streaming ReAct loop, and HITL safety gates."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        cloud_client: LLMClient | None = None,
        local_client: LLMClient | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.registry = ToolRegistry(db)
        self._fallback_local = LocalRuleClient()

        self.cloud_client = cloud_client or (
            build_cloud_client(settings) if settings.has_cloud_credentials else None
        )
        self.local_client = local_client or build_local_client(settings)

    def _select_client(
        self, decision: RouteDecision
    ) -> tuple[LLMClient, RouteDecision]:
        if decision.route == "cloud" and self.cloud_client is not None:
            return self.cloud_client, decision
        return self.local_client, decision

    def chat_stream(
        self,
        user_message: str,
        session_id: str = "default",
        routing_mode: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        cleaned = user_message.strip()
        if not cleaned:
            raise ValueError("Message cannot be empty.")

        turn_start = time.perf_counter()
        mode = routing_mode or self.settings.routing_mode
        decision = classify_and_route(
            cleaned,
            routing_mode=mode,
            cloud_available=self.cloud_client is not None,
        )
        active_client, decision = self._select_client(decision)
        effective_route = decision.route
        effective_reason = decision.reason

        yield {
            "type": "route",
            "route": effective_route,
            "provider": active_client.provider_name,
            "model": active_client.model_name,
            "reason": effective_reason,
            "complexity": decision.complexity,
            "pii_count": decision.pii_count,
            "pii_types": decision.pii_types,
        }

        history = self.db.get_chat_history(session_id=session_id, limit=12)
        messages: list[dict[str, Any]] = [
            {"role": item["role"], "content": item["content"]} for item in history
        ]
        prompt_for_llm = (
            decision.scrubbed_prompt if effective_route == "cloud" else cleaned
        )
        messages.append({"role": "user", "content": prompt_for_llm})

        system_prompt = build_system_prompt()
        tool_events: list[ToolEvent] = []
        trace_steps: list[dict[str, Any]] = []
        total_bytes_sent = 0
        pending_approval: dict[str, Any] | None = None
        final_reply = "Done."

        for step_idx in range(self.settings.max_tool_iterations):
            llm_t0 = time.perf_counter()
            try:
                response = active_client.generate(
                    system_prompt=system_prompt,
                    messages=messages,
                    registry=self.registry,
                )
            except LLMError as exc:
                # Graceful fallback if local Ollama isn't running
                if effective_route == "local" and active_client is not self._fallback_local:
                    active_client = self._fallback_local
                    effective_reason = f"{effective_reason} (Ollama unreachable; used local rule engine)"
                    response = active_client.generate(
                        system_prompt=system_prompt,
                        messages=messages,
                        registry=self.registry,
                    )
                else:
                    raise exc

            llm_ms = round((time.perf_counter() - llm_t0) * 1000, 1)
            total_bytes_sent += response.bytes_sent
            trace_steps.append(
                {
                    "step": step_idx + 1,
                    "phase": "llm_call",
                    "provider": active_client.provider_name,
                    "latency_ms": llm_ms,
                    "bytes_sent": response.bytes_sent,
                    "tool_calls": [c.name for c in response.tool_calls],
                }
            )

            if not response.tool_calls:
                raw_text = response.text or "Done."
                final_reply = str(restore_pii(raw_text, decision.restore_map))
                break

            messages.append({"role": "assistant_raw", "raw": response.raw_assistant_message})
            results_payload: list[dict[str, Any]] = []

            for call in response.tool_calls:
                real_args = restore_pii(call.arguments, decision.restore_map)
                assert isinstance(real_args, dict)
                tool_def = self.registry.get(call.name)

                # Human-in-the-Loop Gate for destructive tools
                if tool_def and tool_def.requires_approval:
                    summary = self.registry.describe_approval(call.name, real_args)
                    pending_approval = self.db.create_pending_approval(
                        tool_name=call.name,
                        arguments=real_args,
                        summary=summary,
                        session_id=session_id,
                    )
                    trace_steps.append(
                        {
                            "step": step_idx + 1,
                            "phase": "hitl_gate",
                            "tool": call.name,
                            "approval_id": pending_approval["id"],
                            "summary": summary,
                        }
                    )
                    final_reply = f"Approval required before deleting: {summary}"
                    yield {"type": "approval_required", "approval": pending_approval}
                    break

                t0 = time.perf_counter()
                output = self.registry.execute(call.name, real_args)
                tool_ms = round((time.perf_counter() - t0) * 1000, 1)
                action_id = output.get("action_id")
                label = tool_def.label if tool_def and tool_def.label else call.name
                ev = ToolEvent(
                    name=call.name,
                    label=label,
                    arguments=real_args,
                    result=output,
                    latency_ms=tool_ms,
                    action_id=action_id if isinstance(action_id, int) else None,
                )
                tool_events.append(ev)
                trace_steps.append(
                    {
                        "step": step_idx + 1,
                        "phase": "tool_exec",
                        "tool": call.name,
                        "latency_ms": tool_ms,
                        "status": output.get("status", "ok"),
                    }
                )
                yield {"type": "tool_result", **ev.to_dict()}
                results_payload.append(
                    {"tool_call_id": call.id, "name": call.name, "output": output}
                )

            if pending_approval is not None:
                break

            messages.append({"role": "tool_results", "results": results_payload})
        else:
            final_reply = "Reached maximum reasoning steps. Please try a narrower request."

        # Stream reply tokens smoothly
        for chunk in re.findall(r"\S+\s*|\n", final_reply) or [final_reply]:
            yield {"type": "token", "delta": chunk}

        total_ms = round((time.perf_counter() - turn_start) * 1000, 1)
        xray = build_privacy_xray(
            cleaned,
            routing_mode=mode,
            cloud_available=self.cloud_client is not None,
        )
        meta = {
            "route": effective_route,
            "provider": active_client.provider_name,
            "model": active_client.model_name,
            "reason": effective_reason,
            "pii_count": decision.pii_count,
            "pii_types": decision.pii_types,
            "bytes_sent": total_bytes_sent if effective_route == "cloud" else 0,
            "latency_ms": total_ms,
            "pending_approval": pending_approval,
            "xray": xray,
        }

        trace_record = self.db.record_trace(
            {
                **meta,
                "steps": trace_steps,
            },
            session_id=session_id,
        )

        serialized_events = [e.to_dict() for e in tool_events]
        self.db.append_chat_message("user", cleaned, session_id=session_id)
        self.db.append_chat_message(
            "assistant",
            final_reply,
            tool_events=serialized_events,
            meta=meta,
            session_id=session_id,
        )

        yield {
            "type": "done",
            "reply": final_reply,
            "tool_events": serialized_events,
            "meta": meta,
            "trace": trace_record,
        }

    def chat(
        self,
        user_message: str,
        session_id: str = "default",
        routing_mode: str | None = None,
    ) -> AgentReply:
        done_payload: dict[str, Any] | None = None
        for ev in self.chat_stream(
            user_message=user_message,
            session_id=session_id,
            routing_mode=routing_mode,
        ):
            if ev["type"] == "done":
                done_payload = ev
        assert done_payload is not None
        return AgentReply(
            reply=done_payload["reply"],
            tool_events=[
                ToolEvent(**e) for e in done_payload["tool_events"]
            ],
            meta=done_payload["meta"],
        )
