"""
actions/daily_briefing.py — SYRA DAILY BRIEFING action tool.
Triggered when the user asks: "SYRA, give me my daily briefing."
"""
from __future__ import annotations

from core.proactive_runtime import get_proactive_engine


def daily_briefing(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    engine = get_proactive_engine(create_if_missing=True)
    if engine is None:
        return "Proactive intelligence engine is not initialized yet."

    result = engine.generate_daily_briefing(speak_summary=False)
    text = result.get("text", "")
    if player is not None and text:
        try:
            player.show_content("SYRA DAILY BRIEFING", text)
            player.write_log("SYS: SYRA Daily Briefing generated.")
        except Exception:
            pass
    return text or "Daily briefing is ready."


TOOL = {
    "name": "daily_briefing",
    "description": (
        "Generates SYRA DAILY BRIEFING with today's reminders, upcoming tasks, "
        "important notifications, battery status, system health, and authorized "
        "calendar events if configured. Call when user asks for their daily briefing."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {},
        "required": [],
    },
    "handler": daily_briefing,
}
