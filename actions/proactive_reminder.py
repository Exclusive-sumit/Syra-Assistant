"""
actions/proactive_reminder.py — Natural-language SQLite + APScheduler reminder tool.
Supports creating, editing, deleting, snoozing, completing, and listing reminders,
including recurring reminders and memory-grounded deadline checks.
"""
from __future__ import annotations

from datetime import datetime

from core.proactive_runtime import get_proactive_engine


def manage_reminders(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    engine = get_proactive_engine(create_if_missing=True)
    if engine is None:
        return "Reminder engine is unavailable."

    rm = engine.reminders
    action = str(parameters.get("action", "create")).strip().lower()

    if action == "create":
        command = str(parameters.get("command", "")).strip()
        title = str(parameters.get("title", "")).strip()
        date_str = str(parameters.get("date", "")).strip()
        time_str = str(parameters.get("time", "")).strip()
        recurrence = str(parameters.get("recurrence", "none")).strip().lower() or "none"

        if date_str and time_str:
            try:
                dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
            except ValueError:
                return "Invalid date or time format. Use YYYY-MM-DD and HH:MM."
            if dt <= datetime.now() and recurrence == "none":
                return "That time has already passed. Please choose a future time."
            rem = rm.create_reminder(
                title=title or command or "Reminder",
                trigger_at=dt,
                recurrence=recurrence,
                source="voice",
            )
            if player:
                player.write_log(f"[Reminder] #{rem.id} scheduled for {rem.trigger_at} — {rem.title}")
            return (
                f"Reminder #{rem.id} created: '{rem.title}' at {rem.trigger_at}"
                + (f" (repeats: {rem.recurrence})" if rem.recurrence != "none" else "")
            )

        if not command and title:
            command = title
        rem, parsed = rm.create_from_natural_language(command, source="voice")
        if rem is None:
            return parsed.clarification_message or "Please specify when you want to be reminded."
        if player:
            player.write_log(f"[Reminder] #{rem.id} scheduled for {rem.trigger_at} — {rem.title}")
        extra = f" (repeats: {rem.recurrence})" if rem.recurrence != "none" else ""
        return f"Reminder #{rem.id} set for {rem.trigger_at}: {rem.title}{extra}."

    elif action == "list":
        show_history = bool(parameters.get("include_history", False))
        items = rm.list_reminders(include_history=show_history, limit=25)
        if not items:
            return "You have no scheduled reminders."
        lines = [
            f"#{r.id} [{r.status.upper()}] {r.trigger_at} — {r.title}"
            + (f" (repeats: {r.recurrence})" if r.recurrence != "none" else "")
            for r in items
        ]
        out = "\n".join(lines)
        if player:
            player.show_content("REMINDERS", out)
        return out

    elif action == "snooze":
        rid = parameters.get("reminder_id")
        if rid is None:
            upcoming = rm.get_upcoming_reminders(limit=1)
            if not upcoming:
                return "No active reminder found to snooze."
            rid = upcoming[0].id
        mins = int(parameters.get("minutes", 10) or 10)
        rem = rm.snooze_reminder(int(rid), minutes=mins)
        if rem is None:
            return f"Reminder #{rid} was not found."
        if player:
            player.write_log(f"[Reminder] #{rem.id} snoozed {mins}m → {rem.trigger_at}")
        return f"Reminder #{rem.id} snoozed by {mins} minutes to {rem.trigger_at}."

    elif action == "edit":
        rid = parameters.get("reminder_id")
        if rid is None:
            return "Please specify reminder_id to edit."
        title = parameters.get("title")
        date_str = str(parameters.get("date", "")).strip()
        time_str = str(parameters.get("time", "")).strip()
        recurrence = parameters.get("recurrence")
        trigger_at = None
        if date_str and time_str:
            try:
                trigger_at = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
            except ValueError:
                return "Invalid date or time format. Use YYYY-MM-DD and HH:MM."
        rem = rm.edit_reminder(
            int(rid),
            title=title,
            trigger_at=trigger_at,
            recurrence=recurrence,
        )
        if rem is None:
            return f"Reminder #{rid} was not found."
        return f"Reminder #{rem.id} updated: '{rem.title}' at {rem.trigger_at}."

    elif action == "delete":
        rid = parameters.get("reminder_id")
        if rid is None:
            return "Please specify reminder_id to delete."
        ok = rm.delete_reminder(int(rid))
        return f"Reminder #{rid} deleted." if ok else f"Reminder #{rid} was not found."

    elif action == "complete":
        rid = parameters.get("reminder_id")
        if rid is None:
            return "Please specify reminder_id to complete."
        rem = rm.complete_reminder(int(rid))
        return f"Reminder #{rid} marked completed." if rem else f"Reminder #{rid} was not found."

    return "Unknown reminder action. Use create, list, edit, delete, snooze, or complete."


TOOL = {
    "name": "manage_reminders",
    "description": (
        "Create, list, edit, delete, snooze, or complete persistent reminders using SQLite "
        "and APScheduler. Supports natural language like 'Remind me after 30 minutes', "
        "'Remind me tomorrow at 8 AM', 'Remind me every day at 7 PM', or 'Remind me about my "
        "assignment deadline'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "create | list | edit | delete | snooze | complete",
            },
            "command": {
                "type": "STRING",
                "description": "Natural-language reminder request (e.g. 'Remind me after 30 minutes to drink water')",
            },
            "reminder_id": {
                "type": "INTEGER",
                "description": "Reminder ID for edit, delete, snooze, or complete",
            },
            "title": {
                "type": "STRING",
                "description": "Reminder title (optional for create/edit)",
            },
            "date": {
                "type": "STRING",
                "description": "Date in YYYY-MM-DD format (optional)",
            },
            "time": {
                "type": "STRING",
                "description": "Time in HH:MM 24h format (optional)",
            },
            "recurrence": {
                "type": "STRING",
                "description": "none | daily | weekly | hourly | interval:<seconds>",
            },
            "minutes": {
                "type": "INTEGER",
                "description": "Snooze duration in minutes (default 10)",
            },
            "include_history": {
                "type": "BOOLEAN",
                "description": "Include fired/completed reminders when listing",
            },
        },
        "required": ["action"],
    },
    "handler": manage_reminders,
}
