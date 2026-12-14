"""Tests for SQLite persistence, FTS5 search, audit log undo, and approvals."""

from datetime import datetime, timedelta

import pytest

from assistant.database import Database


@pytest.fixture
def db() -> Database:
    instance = Database(":memory:")
    yield instance
    instance.close()


def test_notes_fts5_and_undo(db: Database) -> None:
    note, _ = db.create_note("Presentation Outline", "Cover architecture and demo", tags=["capstone"])
    assert len(db.search_notes("architecture")) == 1

    updated, _ = db.update_note(note["id"], content="Updated slides plan")
    assert updated["content"] == "Updated slides plan"

    deleted, _ = db.delete_note(note["id"])
    assert deleted is True
    assert db.get_note(note["id"]) is None

    # Undo delete -> restores note + FTS entry
    reverted_del = db.undo_action()
    assert reverted_del is not None and reverted_del["action"] == "delete"
    assert db.get_note(note["id"])["content"] == "Updated slides plan"
    assert len(db.search_notes("slides")) == 1

    # Undo update -> reverts content
    db.undo_action()
    assert db.get_note(note["id"])["content"] == "Cover architecture and demo"


def test_reminders_and_tasks_crud(db: Database) -> None:
    past = (datetime.now() - timedelta(minutes=5)).replace(microsecond=0).isoformat()
    r1, _ = db.create_reminder("Stretch", past)
    assert r1["is_overdue"] is True
    done_rem, _ = db.complete_reminder(r1["id"])
    assert done_rem["is_done"] is True

    t1, _ = db.create_task("Write tests", priority="high")
    t2, _ = db.update_task(t1["id"], status="done")
    assert t2["status"] == "done"

    with pytest.raises(ValueError):
        db.create_task("Bad", priority="urgent")

    overview = db.get_today_overview()
    assert overview["counts"]["tasks_open"] == 0
