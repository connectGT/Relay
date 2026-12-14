"""Relay terminal CLI supporting Privacy Router mode, HITL approvals, and undo."""

from __future__ import annotations

import argparse
import sys

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from assistant.agent import AssistantAgent
from assistant.config import Settings
from assistant.database import Database
from assistant.llm import LLMError


console = Console()


def _show_notes(db: Database) -> None:
    notes = db.search_notes()
    if not notes:
        console.print("[dim]No notes yet.[/dim]")
        return
    table = Table(title=f"Notes ({len(notes)})")
    table.add_column("Title", style="bold")
    table.add_column("Tags", style="cyan")
    table.add_column("Content")
    for n in notes:
        table.add_row(n["title"], ", ".join(n["tags"]), n["content"])
    console.print(table)


def _show_reminders(db: Database) -> None:
    reminders = db.list_reminders(include_done=True)
    if not reminders:
        console.print("[dim]No reminders yet.[/dim]")
        return
    table = Table(title=f"Reminders ({len(reminders)})")
    table.add_column("When", style="yellow")
    table.add_column("Status")
    table.add_column("Message")
    for r in reminders:
        status = "done" if r["is_done"] else ("DUE" if r["is_overdue"] else "scheduled")
        table.add_row(r["remind_at"], status, r["message"])
    console.print(table)


def _show_tasks(db: Database) -> None:
    tasks = db.list_tasks()
    if not tasks:
        console.print("[dim]No tasks yet.[/dim]")
        return
    table = Table(title=f"Tasks ({len(tasks)})")
    table.add_column("Status")
    table.add_column("Priority")
    table.add_column("Title", style="bold")
    for t in tasks:
        table.add_row(t["status"], t["priority"], t["title"])
    console.print(table)


def _show_audit(db: Database) -> None:
    actions = db.list_audit_log(limit=15)
    if not actions:
        console.print("[dim]No logged actions yet.[/dim]")
        return
    table = Table(title="Activity Log")
    table.add_column("Entity")
    table.add_column("Action")
    table.add_column("Summary")
    table.add_column("State")
    for a in actions:
        table.add_row(
            a["entity_type"],
            a["action"],
            a["summary"],
            "reverted" if a["undone"] else "active",
        )
    console.print(table)


def run_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Relay CLI")
    parser.add_argument("--provider", help="gemini | openai | ollama | demo")
    parser.add_argument("--model", help="Override model name")
    parser.add_argument("--route", choices=["auto", "local", "cloud"], help="Privacy routing mode")
    parser.add_argument("--db", help="SQLite database path")
    parser.add_argument("--once", help="Run a single command and exit")
    args = parser.parse_args(argv)

    settings = Settings.from_env(
        provider=args.provider,
        model=args.model,
        db_path=args.db,
        routing_mode=args.route,
    )
    db = Database(settings.db_path)
    agent = AssistantAgent(db=db, settings=settings)

    if args.once:
        try:
            res = agent.chat(args.once)
            meta = res.meta
            console.print(
                f"[dim]{meta['route']} · {meta['provider']} · {meta['bytes_sent']}B sent · {meta['latency_ms']}ms[/dim]"
            )
            console.print(Markdown(res.reply))
            return 0
        except LLMError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            return 1
        finally:
            db.close()

    console.print(
        Panel(
            f"Privacy Router: [cyan]{settings.routing_mode}[/cyan] | "
            f"Local: [green]{agent.local_client.provider_name}[/green] | "
            f"Cloud: [blue]{settings.cloud_provider if agent.cloud_client else 'not set'}[/blue]\n"
            "Commands: /notes, /reminders, /tasks, /audit, /undo, /reset, /exit",
            title="Relay CLI",
            border_style="cyan",
        )
    )

    try:
        while True:
            try:
                user_input = console.input("\n[bold green]You>[/bold green] ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not user_input:
                continue

            cmd = user_input.lower()
            if cmd in ("/exit", "/quit"):
                break
            if cmd == "/notes":
                _show_notes(db)
                continue
            if cmd == "/reminders":
                _show_reminders(db)
                continue
            if cmd == "/tasks":
                _show_tasks(db)
                continue
            if cmd == "/audit":
                _show_audit(db)
                continue
            if cmd == "/undo":
                reverted = db.undo_action()
                console.print(f"[green]Reverted:[/green] {reverted['summary']}" if reverted else "[dim]Nothing to undo.[/dim]")
                continue
            if cmd == "/reset":
                db.clear_chat_history()
                console.print("[green]Chat cleared.[/green]")
                continue

            try:
                res = agent.chat(user_input)
            except LLMError as exc:
                console.print(f"[red]Error:[/red] {exc}")
                continue

            for ev in res.tool_events:
                console.print(f"[dim]⚡ {ev.label} ({ev.latency_ms}ms)[/dim]")
            console.print(Panel(Markdown(res.reply), title="Relay"))

            approval = res.meta.get("pending_approval")
            if approval:
                ans = console.input(f"[yellow]{approval['summary']} [y/N]:[/yellow] ").strip().lower()
                if ans in ("y", "yes"):
                    out = agent.registry.execute(approval["tool_name"], approval["arguments"])
                    db.resolve_pending_approval(approval["id"], "approved")
                    console.print(f"[green]Confirmed:[/green] {out.get('status')}")
                else:
                    db.resolve_pending_approval(approval["id"], "rejected")
                    console.print("[dim]Canceled.[/dim]")
    finally:
        db.close()

    return 0


if __name__ == "__main__":
    sys.exit(run_cli())
