# Relay — Privacy-Aware Personal Workspace & Copilot

**Relay** is a personal productivity workspace and AI copilot built with **Python**, **FastAPI**, **SQLite (FTS5)**, and **GSAP**. It pairs a 3-pane workspace (Notion/Claude editorial light mode + Linear matte dark mode) with two core systems features:

1. **Hybrid Privacy & Complexity Router (`assistant/router.py`)**
   - Evaluates each prompt for PII (`email`, `phone`, `ssn`, `card`, `credential`, sensitive keywords) and reasoning complexity.
   - Keeps sensitive or simple single-intent queries **100% local** (`0B sent externally`) via Ollama or the local engine.
   - Escalates complex multi-step queries to **Gemini / OpenAI** only after deterministic PII scrubbing (`[EMAIL_1]`, `[PHONE_1]`), restoring tokens locally on tool execution and response rendering.
   - Surfaces per-turn badges (`Local · 0B sent · 12ms` vs `Cloud · 1 PII scrubbed · 340ms`) and a live **Execution & Router Trace Drawer**.

2. **Reversible Agent Actions (`action_log` + HITL Approval Gates)**
   - Every create, update, complete, and delete operation logs before/after snapshots in SQLite for **1-click Undo** directly from Copilot execution chips or the **Activity Log** view.
   - Destructive tools (`delete_note`, `delete_reminder`, `delete_task`) pause at a **Human-in-the-Loop confirmation card** before mutating data.

## Quick Start

```bash
cd ai-personal-assistant
pip install -r requirements.txt
python run_web.py --provider demo
```

Open **http://127.0.0.1:8000** (or copy `.env.example` to `.env` and set `GEMINI_API_KEY` / `OPENAI_API_KEY` / Ollama to enable live hybrid cloud + local routing).

## Tests

```bash
python -m pytest -v
```
