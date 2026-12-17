# Relay — Privacy-Aware Personal Workspace & Copilot

**Relay** is a personal productivity workspace and AI copilot built with **Python**, **FastAPI**, **SQLite (FTS5)**, and **GSAP**. It pairs a 3-pane workspace (Notion/Claude editorial light mode + Linear matte dark mode) with two core systems features:

1. **Hybrid Privacy & Complexity Router (`assistant/router.py`)**
   - Evaluates each prompt for PII (`email`, `phone`, `ssn`, `card`, `credential`, sensitive keywords) and reasoning complexity.
   - Keeps sensitive or simple single-intent queries **100% local** (`0B sent externally`) via Ollama (`qwen2.5:7b`) or the on-device rule engine.
   - Escalates complex multi-step queries to **Gemini / OpenAI** only after deterministic PII scrubbing (`[EMAIL_1]`, `[PHONE_1]`), restoring tokens locally on tool execution and response rendering.
   - Surfaces per-turn badges (`Local · 0B sent · 12ms` vs `Cloud · 1 PII scrubbed · 340ms`) and a live **Execution & Router Trace Drawer**.

2. **Reversible Agent Actions (`action_log` + HITL Approval Gates)**
   - Every create, update, complete, and delete operation logs before/after snapshots in SQLite for **1-click Undo** directly from Copilot execution chips or the **Activity Log** view.
   - Destructive tools (`delete_note`, `delete_reminder`, `delete_task`) pause at a **Human-in-the-Loop confirmation card** before mutating data.

3. **Incremental Multi-Format Drop-to-Ingest (`assistant/ingest.py`)**
   - Drop or upload exported WhatsApp **`.zip` / `.txt`**, **`.pdf`** documents, **`.png`/`.jpg` screenshot OCR**, or pasted chats (`POST /api/ingest/whatsapp` or **Import** button / drop directly onto Copilot).
   - **2-Layer Deduplication:** Stores normalized **SHA-256** message fingerprints in SQLite (`ingested_messages`) plus active-entity matching so re-exporting an updated WhatsApp folder later skips all previously processed messages and extracts **only new messages**.

4. **Semantic Memory, Privacy X-Ray, Planner, Recurrence & Offline PWA (`assistant/memory.py`)**
   - Stores deterministic 256-dim `numpy` vectors in SQLite (`semantic_vectors`), attaches clickable **`📎 Related Note`** backlinks directly onto open Tasks, and powers semantic search inside `⌘K`.
   - **Privacy X-Ray Simulator (`POST /api/privacy/xray`):** Inspect exact local vs. cloud-scrubbed payload diffs right inside the Trace drawer.
   - **Focus Timer, Day Planner, Recurring Reminders & Collision Guard (`GET /api/brief`):** Time-blocked daily triage + 25m task focus timer + live reminder alert toasts with **10m snooze** (`POST /api/reminders/{id}/snooze`) + `daily` / `weekdays` / `weekly` auto-advancing reminders.
   - **Google Calendar & `.ics` Export (`GET /api/export/calendar.ics`):** Download iCalendar `.ics` schedules (with `RRULE` & `VALARM`) or open 1-click Google Calendar event links.
   - **Offline-First PWA (`manifest.json`, `sw.js`, `offline.js`):** Installable app with Service Worker shell caching and **IndexedDB** snapshot + outbox queue so you can browse and queue tasks/notes/reminders offline and auto-sync on reconnect.

## Quick Start

### 1-Click Windows Launcher
Double-click [`start_relay.bat`](start_relay.bat) to start Ollama (if installed), launch FastAPI at **http://127.0.0.1:8000**, and open your browser automatically.

### Private Phone Access (Zero Public Exposure via Tailscale)
Double-click [`share_private_tailscale.bat`](share_private_tailscale.bat) to install/connect **Tailscale** and expose `127.0.0.1:8000` strictly to **your own signed-in devices** over encrypted `https://<machine>.ts.net` (`tailscale serve` — never public `funnel`). Open that private HTTPS URL on your phone to install Relay as an offline-ready PWA.

### Manual Setup (Offline Ollama `qwen2.5:7b` or Demo Mode)

```bash
cd Relay
pip install -r requirements.txt
copy .env.example .env

# Pull local model once (after installing Ollama):
ollama pull qwen2.5:7b

# Run with local config (.env) or --provider demo without Ollama:
python run_web.py
```

Open **http://127.0.0.1:8000** (or set `GEMINI_API_KEY` / `OPENAI_API_KEY` in `.env` with `ROUTING_MODE=auto` to enable hybrid cloud + local routing).

## Study & Viva Guide
See [`docs/Relay_Study_and_Viva_Guide.pdf`](docs/Relay_Study_and_Viva_Guide.pdf) for the architecture walkthrough, glossary, team role split, viva Q&A, and 3-minute demo script.

## Tests

```bash
python -m pytest -v
```
