"""
core/proactive_engine.py — Centralized Proactive Intelligence Engine for SYRA.

Coordinates:
  - Battery monitoring (low / critical / charging / full)
  - System health guardian (CPU, RAM, disk, temperature, internet)
  - Intelligent SQLite + APScheduler reminder system
  - Centralized notification manager (desktop toast + female TTS + history + quiet hours)
  - Context-aware intelligence connected to SYRA memory
  - SYRA DAILY BRIEFING generator
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from core.alert_manager import AlertHistoryStore, AlertRecord
from core.battery_monitor import BatteryMonitor, BatteryStatus
from core.notification_manager import FemaleTTSSpeaker, NotificationManager
from core.reminder_manager import Reminder, ReminderManager
from core.system_health_monitor import SystemHealthMonitor, SystemHealthSnapshot
from memory.config_manager import get_proactive_settings, save_proactive_settings


def _check_authorized_calendar_events(now: Optional[datetime] = None) -> tuple[bool, list[str]]:
    """
    Query today's calendar events ONLY if an authorized Google Calendar OAuth token
    exists on disk. Never invents or guesses events.
    Returns (has_integration, list_of_event_strings).
    """
    ref = now or datetime.now()
    base = Path(__file__).resolve().parent.parent
    token_candidates = (
        base / "config" / "calendar_token.json",
        base / "config" / "google_calendar_token.json",
        base / "config" / "token.json",
    )
    token_path = next((p for p in token_candidates if p.is_file()), None)
    if token_path is None:
        return False, []

    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        creds = Credentials.from_authorized_user_file(
            str(token_path),
            scopes=["https://www.googleapis.com/auth/calendar.readonly"],
        )
        if not creds or not creds.valid:
            return False, []

        service = build("calendar", "v3", credentials=creds, cache_discovery=False)
        start_day = ref.replace(hour=0, minute=0, second=0, microsecond=0).astimezone().isoformat()
        end_day = (ref.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).astimezone().isoformat()
        res = service.events().list(
            calendarId="primary",
            timeMin=start_day,
            timeMax=end_day,
            singleEvents=True,
            orderBy="startTime",
            maxResults=10,
        ).execute()
        items = res.get("items", [])
        events: list[str] = []
        for ev in items:
            summary = ev.get("summary", "(Untitled event)")
            start = ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date") or ""
            if "T" in start:
                try:
                    t_label = datetime.fromisoformat(start.replace("Z", "+00:00")).strftime("%I:%M %p")
                except Exception:
                    t_label = start
            else:
                t_label = "All day"
            events.append(f"{t_label} — {summary}")
        return True, events
    except Exception:
        return False, []


class ProactiveIntelligenceEngine:
    """Centralized coordinator for all SYRA proactive monitoring & briefing features."""

    def __init__(
        self,
        notifications: Optional[NotificationManager] = None,
        battery: Optional[BatteryMonitor] = None,
        health: Optional[SystemHealthMonitor] = None,
        reminders: Optional[ReminderManager] = None,
        settings_provider: Optional[Callable[[], dict]] = None,
    ):
        self._settings_provider = settings_provider or get_proactive_settings
        cfg = self._load_cfg()

        self.notifications = notifications or NotificationManager(settings_provider=self._settings_provider)
        self.battery = battery or BatteryMonitor(
            low_threshold=cfg.get("battery_low_threshold", 20),
            critical_threshold=cfg.get("battery_critical_threshold", 10),
            full_alert_enabled=cfg.get("battery_full_alert", True),
        )
        self.health = health or SystemHealthMonitor(
            cpu_threshold=cfg.get("cpu_threshold", 90.0),
            cpu_streak=cfg.get("cpu_streak", 3),
            ram_threshold=cfg.get("ram_threshold", 90.0),
            disk_threshold=cfg.get("disk_threshold", 90.0),
            temp_threshold=cfg.get("temp_threshold", 85.0),
            internet_alerts_enabled=cfg.get("internet_alerts_enabled", True),
        )
        self.reminders = reminders or ReminderManager()
        self.reminders.set_fire_callback(self._on_reminder_fired)

        self._lock = threading.RLock()
        self._running = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state_listeners: list[Callable[[dict], None]] = []

        self._last_battery: Optional[BatteryStatus] = None
        self._last_health: Optional[SystemHealthSnapshot] = None

    def _load_cfg(self) -> dict:
        try:
            return self._settings_provider()
        except Exception:
            return get_proactive_settings()

    def reload_settings(self) -> dict:
        cfg = self._load_cfg()
        self.battery.configure(
            low_threshold=cfg.get("battery_low_threshold"),
            critical_threshold=cfg.get("battery_critical_threshold"),
            full_alert_enabled=cfg.get("battery_full_alert"),
        )
        self.health.configure(
            cpu_threshold=cfg.get("cpu_threshold"),
            cpu_streak=cfg.get("cpu_streak"),
            ram_threshold=cfg.get("ram_threshold"),
            disk_threshold=cfg.get("disk_threshold"),
            temp_threshold=cfg.get("temp_threshold"),
            internet_alerts_enabled=cfg.get("internet_alerts_enabled"),
        )
        return cfg

    def update_settings(self, updates: dict) -> dict:
        cfg = save_proactive_settings(updates)
        self.reload_settings()
        self._emit_state()
        return cfg

    def add_state_listener(self, cb: Callable[[dict], None]) -> None:
        with self._lock:
            if cb not in self._state_listeners:
                self._state_listeners.append(cb)

    def _emit_state(self) -> None:
        snap = self.get_dashboard_state()
        with self._lock:
            listeners = list(self._state_listeners)
        for cb in listeners:
            try:
                cb(snap)
            except Exception:
                pass

    # ── Lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._stop_event.clear()
        self.notifications.tts.start()
        self.reminders.start()
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._monitor_loop,
                    daemon=True,
                    name="SyraProactiveEngineThread",
                )
                self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_event.set()
        self.reminders.stop()
        self.notifications.shutdown()

    @property
    def is_running(self) -> bool:
        return self._running

    # ── Reminder trigger handler ─────────────────────────────────────────────

    def _on_reminder_fired(self, rem: Reminder, overdue: bool = False) -> None:
        prefix = "Overdue reminder" if overdue else "Reminder"
        msg = f"Sir, {prefix.lower()}: {rem.title}."
        self.notifications.notify(
            title=f"SYRA {prefix}",
            message=msg,
            category="reminder",
            priority="WARNING",
            dedupe_key=f"reminder_{rem.id}_{rem.trigger_at}",
            cooldown_secs=10,
            voice_text=msg,
            bypass_monitoring_off=True,  # User explicitly scheduled this reminder
        )
        self._emit_state()

    # ── Monitoring pass ──────────────────────────────────────────────────────

    def run_single_check(self) -> dict:
        cfg = self.reload_settings()
        if not cfg.get("monitoring_enabled", True):
            # Still collect passive snapshot for dashboard display without alerting
            self._last_battery = self.battery.get_status()
            self._last_health = self.health.get_snapshot()
            self._emit_state()
            return self.get_dashboard_state()

        batt_status, batt_alerts = self.battery.evaluate()
        self._last_battery = batt_status
        for ba in batt_alerts:
            self.notifications.notify(
                title=ba.title,
                message=ba.message,
                category="battery",
                priority=ba.priority,
                dedupe_key=ba.key,
            )

        health_snap, health_alerts = self.health.evaluate()
        self._last_health = health_snap
        for ha in health_alerts:
            self.notifications.notify(
                title=ha.title,
                message=ha.message,
                category=ha.category,
                priority=ha.priority,
                dedupe_key=ha.key,
            )

        self._emit_state()
        return self.get_dashboard_state()

    def _monitor_loop(self) -> None:
        # Initial snapshot quickly
        try:
            self.run_single_check()
        except Exception as e:
            print(f"[ProactiveEngine] Initial check error: {e}")

        while not self._stop_event.is_set():
            cfg = self._load_cfg()
            interval = max(3.0, float(cfg.get("monitor_interval_secs", 10)))
            if self._stop_event.wait(interval):
                break
            try:
                self.run_single_check()
            except Exception as e:
                print(f"[ProactiveEngine] Monitor loop error: {e}")

    # ── Context-aware intelligence + Daily Briefing ──────────────────────────

    def get_context_suggestions(self) -> list[str]:
        """
        Derive grounded, non-hallucinated suggestions from SYRA memory,
        pending reminders, and current system state.
        """
        suggestions: list[str] = []
        try:
            from memory.memory_manager import load_memory
            mem = load_memory()
        except Exception:
            mem = {}

        projects = mem.get("projects", {}) or {}
        if isinstance(projects, dict) and projects:
            active = []
            for k, v in list(projects.items())[:3]:
                val = v.get("value", "") if isinstance(v, dict) else str(v or "")
                if val:
                    active.append(val)
            if active:
                suggestions.append(f"Active project in memory: {active[0]}")

        upcoming = self.reminders.get_upcoming_reminders(limit=3)
        if upcoming:
            nxt = upcoming[0]
            suggestions.append(f"Next scheduled reminder: '{nxt.title}' at {nxt.trigger_at}")

        batt = self._last_battery or self.battery.get_status()
        if batt.available and batt.percent is not None and not batt.plugged and batt.percent <= self.battery.low_threshold:
            suggestions.append(f"Battery is at {batt.percent:.0f}% and discharging — consider plugging in.")

        health = self._last_health or self.health.get_snapshot()
        if not health.internet_connected:
            suggestions.append("Internet appears offline — online searches and cloud tools are paused.")
        elif health.ram_percent >= self.health.ram_threshold:
            suggestions.append(f"RAM usage is elevated at {health.ram_percent:.0f}%.")

        return suggestions

    def generate_daily_briefing(self, speak_summary: bool = False) -> dict:
        """
        Compile SYRA DAILY BRIEFING using real, grounded data:
          - Today's reminders
          - Upcoming tasks / reminders
          - Important recent notifications
          - Battery status
          - System health
          - Authorized calendar events (only if configured)
          - Grounded memory context
        """
        now = datetime.now()
        try:
            from memory.memory_manager import load_memory
            mem = load_memory()
        except Exception:
            mem = {}

        identity = mem.get("identity", {}) or {}
        user_name = ""
        if isinstance(identity.get("name"), dict):
            user_name = str(identity["name"].get("value", "")).strip()
        if not user_name:
            try:
                from memory.config_manager import get_user_name
                user_name = get_user_name()
            except Exception:
                pass
        address = user_name or "Sir"

        todays_rems = self.reminders.get_todays_reminders(now=now)
        upcoming_rems = self.reminders.get_upcoming_reminders(limit=8)
        important_alerts = self.notifications.history.get_history(
            limit=5, min_priority="WARNING", unacknowledged_only=False
        )
        batt = self.battery.get_status()
        health = self.health.get_snapshot(force_internet_check=True)
        cal_ok, cal_events = _check_authorized_calendar_events(now=now)
        suggestions = self.get_context_suggestions()

        lines: list[str] = [
            f"SYRA DAILY BRIEFING — {now.strftime('%A, %B %d, %Y at %I:%M %p')}",
            f"Good {'morning' if now.hour < 12 else ('afternoon' if now.hour < 18 else 'evening')}, {address}.",
            "",
            "1. TODAY'S REMINDERS:",
        ]
        if todays_rems:
            for r in todays_rems:
                lines.append(f"   - [{r.status.upper()}] {r.trigger_at[11:16]} — {r.title}")
        else:
            lines.append("   - No reminders scheduled specifically for today.")

        lines.append("")
        lines.append("2. UPCOMING TASKS & REMINDERS:")
        if upcoming_rems:
            for r in upcoming_rems[:5]:
                rec_tag = f" ({r.recurrence})" if r.recurrence != "none" else ""
                lines.append(f"   - #{r.id}: {r.title} at {r.trigger_at}{rec_tag}")
        else:
            lines.append("   - No upcoming pending reminders.")

        lines.append("")
        lines.append("3. IMPORTANT NOTIFICATIONS:")
        if important_alerts:
            for a in important_alerts:
                lines.append(f"   - [{a.priority}] {a.title}: {a.message}")
        else:
            lines.append("   - No recent warnings or critical alerts.")

        lines.append("")
        lines.append("4. BATTERY STATUS:")
        if batt.available and batt.percent is not None:
            lines.append(f"   - {batt.percent:.0f}% ({batt.state_label})")
        else:
            lines.append(f"   - {batt.state_label}")

        lines.append("")
        lines.append("5. SYSTEM HEALTH:")
        temp_part = f", Temp {health.cpu_temp_c:.0f}°C" if health.cpu_temp_c is not None else ""
        net_part = "Online" if health.internet_connected else "Offline"
        lines.append(
            f"   - CPU {health.cpu_percent:.0f}%, RAM {health.ram_percent:.0f}% "
            f"({health.ram_used_gb:.1f}/{health.ram_total_gb:.1f} GB), "
            f"Disk {health.disk_percent:.0f}% used ({health.disk_free_gb:.1f} GB free){temp_part}, "
            f"Internet: {net_part}"
        )

        lines.append("")
        lines.append("6. CALENDAR EVENTS:")
        if cal_ok:
            if cal_events:
                for ev in cal_events:
                    lines.append(f"   - {ev}")
            else:
                lines.append("   - No calendar events found for today.")
        else:
            lines.append("   - No authorized calendar integration configured.")

        if suggestions:
            lines.append("")
            lines.append("7. CONTEXT NOTES:")
            for s in suggestions:
                lines.append(f"   - {s}")

        text = "\n".join(lines)

        # Short voice summary
        rem_count = len(todays_rems)
        batt_voice = (
            f"Battery is at {batt.percent:.0f} percent and {batt.state_label.lower()}."
            if batt.available and batt.percent is not None
            else "System is on AC power."
        )
        spoken_summary = (
            f"Here is your daily briefing, {address}. "
            f"You have {rem_count} reminder{'s' if rem_count != 1 else ''} for today. "
            f"{batt_voice} "
            f"CPU is at {health.cpu_percent:.0f} percent, RAM at {health.ram_percent:.0f} percent, "
            f"and internet is {'connected' if health.internet_connected else 'offline'}."
        )

        if speak_summary:
            self.notifications.speak_feedback(spoken_summary, interrupt_pending=False)

        self.notifications.history.record_alert(
            category="briefing",
            priority="INFO",
            title="SYRA Daily Briefing",
            message=spoken_summary,
            dedupe_key="",
            spoken=speak_summary,
            desktop_notified=False,
        )

        return {
            "text": text,
            "spoken_summary": spoken_summary,
            "todays_reminders": [r.to_dict() for r in todays_rems],
            "upcoming_reminders": [r.to_dict() for r in upcoming_rems],
            "important_notifications": [a.to_dict() for a in important_alerts],
            "battery": batt.to_dict(),
            "health": health.to_dict(),
            "calendar_configured": cal_ok,
            "calendar_events": cal_events,
            "suggestions": suggestions,
        }

    def get_dashboard_state(self) -> dict:
        cfg = self._load_cfg()
        batt = self._last_battery or self.battery.get_status()
        health = self._last_health or self.health.get_snapshot()
        upcoming = self.reminders.get_upcoming_reminders(limit=25)
        history = self.notifications.history.get_history(limit=50)
        return {
            "monitoring_enabled": bool(cfg.get("monitoring_enabled", True)),
            "quiet_hours_active": self.notifications.in_quiet_hours(),
            "settings": cfg,
            "battery": batt.to_dict(),
            "health": health.to_dict(),
            "reminders": [r.to_dict() for r in upcoming],
            "notifications": [h.to_dict() for h in history],
        }
