"""Tests for AssistantAgent routing, PII restoration, HITL gate, and streaming."""

from typing import Any

import httpx
import pytest

from assistant.agent import AssistantAgent
from assistant.config import Settings
from assistant.database import Database
from assistant.llm import LLMResponse, LocalRuleClient, OllamaClient, ToolCall
from assistant.tools import ToolRegistry


class FakeCloudLLM:
    provider_name = "gemini"
    model_name = "gemini-2.5-flash"

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.seen_prompts: list[str] = []

    def generate(
        self, system_prompt: str, messages: list[dict[str, Any]], registry: ToolRegistry
    ) -> LLMResponse:
        self.seen_prompts.append(str(messages))
        return self._responses.pop(0)


def _settings() -> Settings:
    return Settings(
        cloud_provider="gemini",
        cloud_model="gemini-2.5-flash",
        cloud_api_key="fake-key",
        cloud_base_url="https://example.test",
        local_provider="demo",
        local_model="local-rule-engine",
        ollama_base_url="http://localhost:11434",
        routing_mode="auto",
        db_path=":memory:",  # type: ignore[arg-type]
    )


def test_cloud_route_scrubs_pii_and_restores_locally() -> None:
    db = Database(":memory:")
    fake_cloud = FakeCloudLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="save_note",
                        arguments={"title": "Contact", "content": "Email [EMAIL_1]"},
                    )
                ],
                raw_assistant_message={"role": "model", "parts": []},
                bytes_sent=512,
            ),
            LLMResponse(text="Saved note for [EMAIL_1].", bytes_sent=256),
        ]
    )
    agent = AssistantAgent(
        db=db, settings=_settings(), cloud_client=fake_cloud, local_client=LocalRuleClient()
    )

    reply = agent.chat("Save note Contact: Email alice@example.com", routing_mode="cloud")
    assert "alice@example.com" not in fake_cloud.seen_prompts[0]
    assert "[EMAIL_1]" in fake_cloud.seen_prompts[0]
    assert db.search_notes("alice@example.com")[0]["content"] == "Email alice@example.com"
    assert "alice@example.com" in reply.reply
    assert reply.meta["pii_count"] == 1
    assert reply.meta["bytes_sent"] == 768
    db.close()


def test_hitl_gate_pauses_destructive_delete() -> None:
    db = Database(":memory:")
    task, _ = db.create_task("Delete me later", priority="low")
    agent = AssistantAgent(db=db, settings=_settings(), local_client=LocalRuleClient())

    reply = agent.chat("delete task Delete me later", routing_mode="local")
    approval = reply.meta.get("pending_approval")
    assert approval is not None
    assert approval["tool_name"] == "delete_task"
    # Task is NOT deleted until approved
    assert db.get_task(task["id"]) is not None
    assert reply.meta["bytes_sent"] == 0
    db.close()


def test_ollama_client_parses_content_embedded_tool_json(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeHttp:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "FakeHttp":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def post(self, url: str, **kwargs: Any) -> httpx.Response:
            payload = {
                "message": {
                    "role": "assistant",
                    "content": '```json\n{"name": "create_task", "arguments": {"title": "Ollama task", "priority": "high"}}\n```',
                }
            }
            return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "Client", FakeHttp)
    db = Database(":memory:")
    client = OllamaClient(_settings())
    resp = client.generate("sys", [{"role": "user", "content": "add task"}], ToolRegistry(db))
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].name == "create_task"
    assert resp.tool_calls[0].arguments["title"] == "Ollama task"
    assert resp.bytes_sent == 0
    db.close()
