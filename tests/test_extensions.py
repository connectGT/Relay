"""Tests for PDF/Image OCR ingest, semantic memory links, Privacy X-Ray, brief, snooze, and ICS export."""

from __future__ import annotations

import io
from datetime import datetime, timedelta
from pathlib import Path

import fitz
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from assistant.config import Settings
from assistant.llm import LocalRuleClient
from assistant.web import create_app


def _settings(db_path: Path) -> Settings:
    return Settings(
        cloud_provider="gemini",
        cloud_model="gemini-2.5-flash",
        cloud_api_key="fake-key",
        cloud_base_url="https://example.test",
        local_provider="demo",
        local_model="local-rule-engine",
        ollama_base_url="http://127.0.0.1:11434",
        routing_mode="auto",
        db_path=db_path,
    )


def _make_pdf_bytes(lines: list[str]) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    y = 72
    for line in lines:
        page.insert_text((72, y), line, fontsize=12)
        y += 22
    data = doc.tobytes()
    doc.close()
    return data


def _make_png_notice(lines: list[str]) -> bytes:
    img = Image.new("RGB", (900, 260), "white")
    draw = ImageDraw.Draw(img)
    font = None
    for candidate in (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\segoeui.ttf"):
        if Path(candidate).exists():
            font = ImageFont.truetype(candidate, 28)
            break
    y = 40
    for line in lines:
        draw.text((40, y), line, fill="black", font=font)
        y += 56
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_pdf_and_screenshot_ingest_with_semantic_links_brief_snooze_xray_and_ics(tmp_path: Path) -> None:
    client = TestClient(create_app(settings=_settings(tmp_path / "ext.db"), local_client=LocalRuleClient()))

    # 1. PDF Upload -> tasks + reminders + notes
    pdf_bytes = _make_pdf_bytes(
        [
            "Please prepare presentation slides for internship evaluation",
            "Remind me to check viva schedule tomorrow at 10am",
            "Note: Architecture slides cover SQLite WAL, FTS5, and Privacy Router",
        ]
    )
    res_pdf = client.post(
        "/api/ingest/whatsapp",
        files={"file": ("internship_notice.pdf", pdf_bytes, "application/pdf")},
    )
    assert res_pdf.status_code == 200
    counts = res_pdf.json()["counts"]
    assert counts["tasks"] >= 1
    assert counts["reminders"] >= 1
    assert counts["notes"] >= 1

    # Re-uploading identical PDF skips 100%
    res_pdf2 = client.post(
        "/api/ingest/whatsapp",
        files={"file": ("internship_notice.pdf", pdf_bytes, "application/pdf")},
    )
    assert res_pdf2.status_code == 200
    assert res_pdf2.json()["counts"]["new_messages"] == 0
    assert res_pdf2.json()["counts"]["items_created"] == 0

    # 2. Image Screenshot OCR Upload -> extracts text cleanly
    png_bytes = _make_png_notice(
        [
            "Please submit project attendance form",
            "Note: Mentor review in Room 204",
        ]
    )
    res_img = client.post(
        "/api/ingest/whatsapp",
        files={"file": ("whatsapp_screenshot.png", png_bytes, "image/png")},
    )
    assert res_img.status_code == 200
    assert res_img.json()["counts"]["items_created"] >= 1

    # 3. Semantic memory & auto-linked notes inside open Tasks
    sem = client.get("/api/semantic/search", params={"q": "presentation architecture slides"}).json()
    assert len(sem["results"]) >= 1
    state = client.get("/api/state").json()
    linked_task = next((t for t in state["tasks"] if "presentation" in t["title"].lower()), None)
    assert linked_task is not None
    assert len(linked_task["related_notes"]) >= 1

    # 4. Privacy X-Ray endpoint shows scrubbed diff & masked samples
    xray = client.post(
        "/api/privacy/xray",
        json={"prompt": "Email alice@example.com or call 415-555-0192", "routing_mode": "auto"},
    ).json()
    assert xray["route"] == "local"
    assert xray["pii_count"] == 2
    assert "[EMAIL_1]" in xray["scrubbed_preview"]
    assert "[PHONE_1]" in xray["scrubbed_preview"]
    assert len(xray["redactions"]) == 2

    # 5. Reminder collisions + snooze + daily brief
    t0 = (datetime.now() + timedelta(hours=2)).replace(second=0, microsecond=0)
    r_a = client.post("/api/reminders", json={"message": "Call advisor", "remind_at": t0.isoformat()}).json()["reminder"]
    client.post(
        "/api/reminders",
        json={"message": "Sync team", "remind_at": (t0 + timedelta(minutes=20)).isoformat()},
    )
    brief = client.get("/api/brief").json()
    assert len(brief["collisions"]) >= 1
    assert len(brief["schedule_blocks"]) >= 1

    snoozed = client.post(f"/api/reminders/{r_a['id']}/snooze", json={"minutes": 15}).json()["reminder"]
    assert snoozed["remind_at"] != r_a["remind_at"]

    # 6. Dated task + Google Calendar / iCal .ics export
    client.post(
        "/api/tasks",
        json={"title": "Final rehearsal", "priority": "high", "due_at": (t0 + timedelta(hours=4)).isoformat()},
    )
    ics = client.get("/api/export/calendar.ics")
    assert ics.status_code == 200
    assert "text/calendar" in ics.headers["content-type"]
    assert "BEGIN:VCALENDAR" in ics.text
    assert "BEGIN:VEVENT" in ics.text
    assert "BEGIN:VALARM" in ics.text
    assert "Final rehearsal" in ics.text


def test_recurring_reminders_advance_undo_and_emit_rrule(tmp_path: Path) -> None:
    client = TestClient(create_app(settings=_settings(tmp_path / "recur.db"), local_client=LocalRuleClient()))

    past_time = (datetime.now() - timedelta(days=1)).replace(hour=9, minute=30, second=0, microsecond=0).isoformat()
    created = client.post(
        "/api/reminders",
        json={"message": "Daily internship log", "remind_at": past_time, "recurrence": "daily"},
    )
    assert created.status_code == 200
    rem = created.json()["reminder"]
    assert rem["recurrence"] == "daily"

    # Completing recurring reminder advances remind_at strictly into the future instead of marking done
    completed = client.post(f"/api/reminders/{rem['id']}/complete")
    assert completed.status_code == 200
    nxt = completed.json()["reminder"]
    assert nxt["is_done"] is False
    assert nxt["remind_at"] > datetime.now().isoformat()
    assert nxt["remind_at"].endswith("09:30:00")

    # 1-click Undo restores previous occurrence timestamp
    assert client.post("/api/undo").status_code == 200
    restored = client.get("/api/reminders").json()["reminders"][0]
    assert restored["remind_at"] == past_time

    # Natural language LocalRuleClient recurrence parsing + ICS RRULE
    chat = client.post(
        "/api/chat",
        json={"message": "Remind me every weekday at 10am to check emails", "routing_mode": "local"},
    )
    assert chat.status_code == 200
    rems = client.get("/api/reminders").json()["reminders"]
    wk = next(r for r in rems if "check emails" in r["message"].lower())
    assert wk["recurrence"] == "weekdays"

    ics = client.get("/api/export/calendar.ics").text
    assert "RRULE:FREQ=DAILY" in ics
    assert "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR" in ics


def test_pwa_manifest_service_worker_and_offline_script(tmp_path: Path) -> None:
    client = TestClient(create_app(settings=_settings(tmp_path / "pwa.db"), local_client=LocalRuleClient()))

    manifest = client.get("/manifest.json")
    assert manifest.status_code == 200
    data = manifest.json()
    assert data["short_name"] == "Relay"
    assert data["display"] == "standalone"
    assert len(data["icons"]) >= 2

    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.headers.get("service-worker-allowed") == "/"
    assert "relay-shell" in sw.text

    offline_js = client.get("/static/offline.js")
    assert offline_js.status_code == 200
    assert "RelayOffline" in offline_js.text

    assert client.get("/favicon.ico").status_code == 200
