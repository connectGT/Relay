"""Integration tests for Relay FastAPI endpoints, SSE streaming, HITL approvals, and undo."""

from pathlib import Path

from fastapi.testclient import TestClient

from assistant.config import Settings
from assistant.llm import LocalRuleClient
from assistant.web import create_app


def test_relay_api_flow(tmp_path: Path) -> None:
    settings = Settings(
        cloud_provider="gemini",
        cloud_model="gemini-2.5-flash",
        cloud_api_key="",
        cloud_base_url="",
        local_provider="demo",
        local_model="local-rule-engine",
        ollama_base_url="http://localhost:11434",
        routing_mode="auto",
        db_path=tmp_path / "relay.db",
    )
    client = TestClient(create_app(settings=settings, local_client=LocalRuleClient()))

    home = client.get("/")
    assert home.status_code == 200
    assert "Relay" in home.text

    # Stream creating a task
    stream = client.post(
        "/api/chat/stream",
        json={"message": "add high priority task Prepare presentation", "routing_mode": "local"},
    )
    assert stream.status_code == 200
    assert "event: route" in stream.text
    assert "event: tool_result" in stream.text
    assert "event: token" in stream.text
    assert "event: done" in stream.text

    tasks = client.get("/api/tasks").json()["tasks"]
    assert len(tasks) == 1
    task_id = tasks[0]["id"]

    # Delete via Copilot triggers HITL approval gate
    del_chat = client.post(
        "/api/chat",
        json={"message": "delete task Prepare presentation", "routing_mode": "local"},
    ).json()
    approval = del_chat["meta"]["pending_approval"]
    assert approval is not None
    assert client.get("/api/tasks").json()["tasks"]  # Still present before approval

    # Approve deletion -> executes delete -> still reversible via undo
    confirmed = client.post(f"/api/approvals/{approval['id']}/confirm")
    assert confirmed.status_code == 200
    assert client.get("/api/tasks").json()["tasks"] == []

    # Undo deletion restores task
    assert client.post("/api/undo").status_code == 200
    restored = client.get("/api/tasks").json()["tasks"]
    assert len(restored) == 1
    assert restored[0]["id"] == task_id

    # Trace & audit endpoints populated
    assert len(client.get("/api/traces").json()["traces"]) >= 2
    assert len(client.get("/api/audit").json()["actions"]) >= 2
