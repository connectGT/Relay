"""Tests for ToolRegistry HITL approval flags and tool handlers."""

import pytest

from assistant.database import Database
from assistant.tools import ToolRegistry, normalize_datetime


@pytest.fixture
def registry() -> ToolRegistry:
    db = Database(":memory:")
    yield ToolRegistry(db)
    db.close()


def test_tool_schemas_and_approval_flags(registry: ToolRegistry) -> None:
    assert len(registry.to_openai_tools()) == 12
    assert len(registry.to_gemini_tools()[0]["functionDeclarations"]) == 12
    assert registry.get("delete_task").requires_approval is True
    assert registry.get("delete_note").requires_approval is True
    assert registry.get("delete_reminder").requires_approval is True
    assert registry.get("create_task").requires_approval is False


def test_normalize_datetime() -> None:
    assert normalize_datetime("2026-12-15 09:30") == "2026-12-15T09:30:00"
    with pytest.raises(ValueError):
        normalize_datetime("invalid")


def test_tool_execution_and_undo(registry: ToolRegistry) -> None:
    t = registry.execute("create_task", {"title": "Final demo", "priority": "high"})
    assert t["status"] == "ok"
    assert isinstance(t["action_id"], int)

    undo = registry.execute("undo_last_action", {})
    assert undo["status"] == "ok"
    assert registry.execute("list_tasks", {})["count"] == 0
