"""Tests for incremental WhatsApp .zip/.txt chat ingestion and deduplication."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from assistant.agent import AssistantAgent
from assistant.config import Settings
from assistant.database import Database
from assistant.ingest import extract_chat_text_from_bytes, ingest_whatsapp_chat, parse_whatsapp_chat
from assistant.llm import LocalRuleClient
from assistant.web import create_app


def _make_zip_bytes(filename: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename, text.encode("utf-8"))
    return buf.getvalue()


def _settings(db_path: str | Path = ":memory:") -> Settings:
    return Settings(
        cloud_provider="gemini",
        cloud_model="gemini-2.5-flash",
        cloud_api_key="",
        cloud_base_url="",
        local_provider="demo",
        local_model="local-rule-engine",
        ollama_base_url="http://127.0.0.1:11434",
        routing_mode="local",
        db_path=Path(db_path) if str(db_path) != ":memory:" else ":memory:",  # type: ignore[arg-type]
    )


def test_parse_android_and_ios_whatsapp_with_unicode_and_noise() -> None:
    chat = (
        "\u200e[17/12/26, 8:30:10\u202fPM] Guru: Messages and calls are end-to-end encrypted.\n"
        "\u200e[17/12/26, 8:31:05\u202fPM] Anany: Please finalize slides\n"
        "and prepare backup PDF\n"
        "12/17/26, 8:32\u202fPM - Guru: <Media omitted>\n"
        "12/17/26, 8:33\u202fPM - Anany: Remind me to test demo tomorrow at 10am\n"
    )
    parsed = parse_whatsapp_chat(chat)
    assert len(parsed) == 2
    assert parsed[0].sender == "Anany"
    assert "prepare backup PDF" in parsed[0].body
    assert parsed[1].body == "Remind me to test demo tomorrow at 10am"


def test_reexport_zip_skips_old_messages_and_processes_only_new(tmp_path: Path) -> None:
    chat_v1 = (
        "12/17/26, 10:00 AM - Anany: Please submit internship slides\n"
        "12/17/26, 10:05 AM - Guru: Remind me to call Prof Sharma tomorrow at 9am\n"
        "12/17/26, 10:06 AM - Anany: Note: Viva venue is Lab 304 and agenda https://example.com/viva\n"
    )
    zip_v1 = _make_zip_bytes("_chat.txt", chat_v1)

    settings = _settings(tmp_path / "relay.db")
    client = TestClient(create_app(settings=settings, local_client=LocalRuleClient()))

    # 1st upload: extracts task, reminder, and note
    r1 = client.post(
        "/api/ingest/whatsapp",
        files={"file": ("WhatsApp Chat - Project.zip", zip_v1, "application/zip")},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["counts"]["total_messages"] == 3
    assert d1["counts"]["new_messages"] == 3
    assert d1["counts"]["skipped_duplicates"] == 0
    assert d1["counts"]["tasks"] >= 1
    assert d1["counts"]["reminders"] >= 1
    assert d1["counts"]["notes"] >= 1

    tasks_after_1 = len(client.get("/api/tasks").json()["tasks"])
    rems_after_1 = len(client.get("/api/reminders").json()["reminders"])
    notes_after_1 = len(client.get("/api/notes").json()["notes"])

    # 2nd upload of exact same ZIP (simulates accidental double import / re-export) -> 0 duplicates
    r2 = client.post(
        "/api/ingest/whatsapp",
        files={"file": ("WhatsApp Chat - Project (1).zip", zip_v1, "application/zip")},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["counts"]["total_messages"] == 3
    assert d2["counts"]["new_messages"] == 0
    assert d2["counts"]["skipped_duplicates"] == 3
    assert d2["counts"]["items_created"] == 0
    assert len(client.get("/api/tasks").json()["tasks"]) == tasks_after_1
    assert len(client.get("/api/reminders").json()["reminders"]) == rems_after_1
    assert len(client.get("/api/notes").json()["notes"]) == notes_after_1

    # 3rd upload: same history PLUS 1 new WhatsApp message -> only that 1 new message runs
    chat_v2 = chat_v1 + "12/18/26, 11:00 AM - Anany: Please review architecture diagram\n"
    zip_v2 = _make_zip_bytes("_chat.txt", chat_v2)
    r3 = client.post(
        "/api/ingest/whatsapp",
        files={"file": ("WhatsApp Chat - Project (2).zip", zip_v2, "application/zip")},
    )
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["counts"]["total_messages"] == 4
    assert d3["counts"]["skipped_duplicates"] == 3
    assert d3["counts"]["new_messages"] == 1
    assert d3["counts"]["tasks"] == 1
    assert len(client.get("/api/tasks").json()["tasks"]) == tasks_after_1 + 1

    # Batch history API records all 3 runs
    batches = client.get("/api/ingest/batches").json()["batches"]
    assert len(batches) == 3


def test_zip_validation_and_entity_level_dedup() -> None:
    db = Database(":memory:")
    agent = AssistantAgent(db=db, settings=_settings(), local_client=LocalRuleClient())

    # First plain paste creates task
    res1 = ingest_whatsapp_chat(agent, "Please prepare viva checklist", source_name="paste-1")
    assert res1["counts"]["tasks"] == 1

    # Force ignore_history=True (or paste with new timestamp) still blocks identical active task via Layer-2 check
    res2 = ingest_whatsapp_chat(
        agent,
        "12/18/26, 12:00 PM - Guru: Please prepare viva checklist",
        source_name="paste-2",
        ignore_history=True,
    )
    assert res2["counts"]["skipped_existing_entities"] >= 1
    assert len(db.list_tasks()) == 1

    # Empty / corrupt zip returns clean ValueError
    try:
        extract_chat_text_from_bytes("broken.zip", b"not a zip")
        raise AssertionError("Expected ValueError for invalid zip")
    except ValueError as exc:
        assert "Invalid" in str(exc)
    db.close()
