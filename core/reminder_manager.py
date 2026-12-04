"""
core/reminder_manager.py — Intelligent Reminder System with SQLite + APScheduler.

Supports:
  - Natural-language reminder parsing:
      * "Remind me after 30 minutes ..."
      * "Remind me tomorrow at 8 AM ..."
      * "Remind me every day at 7 PM ..."
      * "Remind me about my assignment deadline" (checks SYRA memory, never invents dates)
  - Create, edit, delete, snooze, complete reminders
  - Recurring reminders (daily, weekly, hourly, interval:<secs>)
  - Pending & historical reminder queries
  - Automatic restoration of pending & recurring reminders across restarts
"""
from __future__ import annotations

import re
import sqlite3
import sys
import threading
from contextlib import closing
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


DEFAULT_REMINDERS_DB_PATH = _base_dir() / "database" / "reminders.db"

_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}


@dataclass
class Reminder:
    id: int
    title: str
    message: str
    trigger_at: str
    recurrence: str
    status: str
    snooze_count: int
    created_at: str
    updated_at: str
    last_fired_at: str
    source: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ParsedReminder:
    ok: bool
    title: str
    trigger_at: Optional[datetime]
    recurrence: str
    needs_clarification: bool = False
    clarification_message: str = ""
    memory_context: str = ""


def _parse_time_parts(hour_s: str, min_s: Optional[str], ampm: Optional[str]) -> tuple[int, int]:
    hour = int(hour_s)
    minute = int(min_s) if min_s is not None else 0
    if ampm:
        ap = ampm.lower().replace(".", "")
        if ap == "pm" and hour < 12:
            hour += 12
        elif ap == "am" and hour == 12:
            hour = 0
    return max(0, min(23, hour)), max(0, min(59, minute))


def _clean_reminder_title(raw: str) -> str:
    txt = re.sub(r"\s+", " ", (raw or "")).strip(" ,.-:")
    # Strip leading filler phrases
    txt = re.sub(
        r"^(?:hey\s+)?(?:syra|jarvis|please|can\s+you|remind\s+me)\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip(" ,.-:")
    txt = re.sub(r"^(?:to|about|for|that)\s+", "", txt, flags=re.IGNORECASE).strip(" ,.-:")
    return txt[:200] if txt else "Reminder"


def _search_memory_for_deadline(topic: str) -> tuple[Optional[datetime], str]:
    """Look up stored deadlines/dates in SYRA memory without ever inventing one."""
    try:
        from memory.memory_manager import load_memory
        mem = load_memory()
    except Exception:
        return None, ""

    topic_words = [w for w in re.split(r"[^\w]+", topic.lower()) if len(w) > 2]
    matches: list[str] = []
    found_dt: Optional[datetime] = None

    for cat, items in mem.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            val = entry.get("value", "") if isinstance(entry, dict) else str(entry or "")
            hay = f"{key} {val}".lower()
            if any(w in hay for w in topic_words) or any(
                kw in hay for kw in ("deadline", "assignment", "exam", "submission", "due")
            ):
                matches.append(f"{cat}/{key}: {val}")
                # Check for an explicit ISO date YYYY-MM-DD in stored memory
                m = re.search(r"\b(\d{4}-\d{2}-\d{2})(?:\s+(\d{1,2}:\d{2}))?\b", val)
                if m and found_dt is None:
                    try:
                        d_part = m.group(1)
                        t_part = m.group(2) or "09:00"
                        cand = datetime.strptime(f"{d_part} {t_part}", "%Y-%m-%d %H:%M")
                        if cand > datetime.now():
                            found_dt = cand
                    except Exception:
                        pass

    return found_dt, "; ".join(matches[:3])


def parse_reminder_command(text: str, now: Optional[datetime] = None) -> ParsedReminder:
    """
    Parse natural-language reminder requests into a structured schedule.
    Never invents personal dates or deadlines when none are specified or stored.
    """
    ref = now or datetime.now()
    src = (text or "").strip()
    if not src:
        return ParsedReminder(
            ok=False, title="", trigger_at=None, recurrence="none",
            needs_clarification=True,
            clarification_message="Please tell me what and when to remind you.",
        )

    work = src
    recurrence = "none"
    target_dt: Optional[datetime] = None

    # 1. Recurring patterns: "every day at 7 PM", "daily at 8 am", "every 2 hours"
    m_int = re.search(
        r"\bevery\s+(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)\b",
        work,
        flags=re.IGNORECASE,
    )
    if m_int:
        qty = max(1, int(m_int.group(1)))
        unit = m_int.group(2).lower()
        if unit.startswith("sec"):
            delta = timedelta(seconds=qty)
        elif unit.startswith("min"):
            delta = timedelta(minutes=qty)
        elif unit.startswith("h"):
            delta = timedelta(hours=qty)
        else:
            delta = timedelta(days=qty)
        secs = max(5, int(delta.total_seconds()))
        recurrence = f"interval:{secs}"
        target_dt = ref + delta
        work = (work[:m_int.start()] + " " + work[m_int.end():]).strip()

    m_daily = re.search(
        r"\b(?:every\s+day|everyday|daily)\s*(?:at\s*)?(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\b",
        work,
        flags=re.IGNORECASE,
    )
    if m_daily and target_dt is None:
        h, m = _parse_time_parts(m_daily.group(1), m_daily.group(2), m_daily.group(3))
        recurrence = "daily"
        cand = ref.replace(hour=h, minute=m, second=0, microsecond=0)
        if cand <= ref:
            cand += timedelta(days=1)
        target_dt = cand
        work = (work[:m_daily.start()] + " " + work[m_daily.end():]).strip()

    # "every morning/evening/night at X"
    m_tod_rec = re.search(
        r"\bevery\s+(morning|afternoon|evening|night)\s*(?:at\s*(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?)?\b",
        work,
        flags=re.IGNORECASE,
    )
    if m_tod_rec and target_dt is None:
        period = m_tod_rec.group(1).lower()
        if m_tod_rec.group(2):
            h, m = _parse_time_parts(m_tod_rec.group(2), m_tod_rec.group(3), m_tod_rec.group(4))
        else:
            h, m = {"morning": (8, 0), "afternoon": (14, 0), "evening": (19, 0), "night": (21, 0)}[period]
        recurrence = "daily"
        cand = ref.replace(hour=h, minute=m, second=0, microsecond=0)
        if cand <= ref:
            cand += timedelta(days=1)
        target_dt = cand
        work = (work[:m_tod_rec.start()] + " " + work[m_tod_rec.end():]).strip()

    # "every Monday at 9 AM"
    m_wk = re.search(
        r"\bevery\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\s*(?:at\s*)?(\d{1,2})?(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\b",
        work,
        flags=re.IGNORECASE,
    )
    if m_wk and target_dt is None:
        wd = _WEEKDAYS[m_wk.group(1).lower()]
        if m_wk.group(2):
            h, m = _parse_time_parts(m_wk.group(2), m_wk.group(3), m_wk.group(4))
        else:
            h, m = (9, 0)
        recurrence = "weekly"
        days_ahead = (wd - ref.weekday()) % 7
        cand = (ref + timedelta(days=days_ahead)).replace(hour=h, minute=m, second=0, microsecond=0)
        if cand <= ref:
            cand += timedelta(days=7)
        target_dt = cand
        work = (work[:m_wk.start()] + " " + work[m_wk.end():]).strip()

    # 2. Relative durations: "after 30 minutes", "in 2 hours", "30 minutes later"
    m_rel = re.search(
        r"\b(?:after|in)\s+(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)\b",
        work,
        flags=re.IGNORECASE,
    )
    if m_rel and target_dt is None:
        qty = max(1, int(m_rel.group(1)))
        unit = m_rel.group(2).lower()
        if unit.startswith("sec"):
            delta = timedelta(seconds=qty)
        elif unit.startswith("min"):
            delta = timedelta(minutes=qty)
        elif unit.startswith("h"):
            delta = timedelta(hours=qty)
        else:
            delta = timedelta(days=qty)
        target_dt = ref + delta
        work = (work[:m_rel.start()] + " " + work[m_rel.end():]).strip()

    # 3. Explicit YYYY-MM-DD [at] HH:MM
    m_iso = re.search(
        r"\b(?:on\s+)?(\d{4}-\d{2}-\d{2})\s*(?:at\s*)?(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\b",
        work,
        flags=re.IGNORECASE,
    )
    if m_iso and target_dt is None:
        d_obj = datetime.strptime(m_iso.group(1), "%Y-%m-%d")
        h, m = _parse_time_parts(m_iso.group(2), m_iso.group(3), m_iso.group(4))
        target_dt = d_obj.replace(hour=h, minute=m, second=0, microsecond=0)
        work = (work[:m_iso.start()] + " " + work[m_iso.end():]).strip()

    # 4. "tomorrow [at] 8 AM", "today [at] 6 PM", "tonight [at] 9 PM"
    m_day = re.search(
        r"\b(tomorrow|today|tonight)\s*(?:at\s*)?(?:(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?)?\b",
        work,
        flags=re.IGNORECASE,
    )
    if m_day and target_dt is None:
        kw = m_day.group(1).lower()
        base_d = ref + timedelta(days=1) if kw == "tomorrow" else ref
        if m_day.group(2):
            h, m = _parse_time_parts(m_day.group(2), m_day.group(3), m_day.group(4))
        else:
            h, m = (9, 0) if kw == "tomorrow" else ((20, 0) if kw == "tonight" else (ref.hour, ref.minute))
        cand = base_d.replace(hour=h, minute=m, second=0, microsecond=0)
        if kw == "today" and cand <= ref:
            cand += timedelta(days=1)
        target_dt = cand
        work = (work[:m_day.start()] + " " + work[m_day.end():]).strip()

    # 5. Bare "at 8 AM" / "at 19:30"
    m_at = re.search(
        r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\b",
        work,
        flags=re.IGNORECASE,
    )
    if m_at and target_dt is None:
        h, m = _parse_time_parts(m_at.group(1), m_at.group(2), m_at.group(3))
        cand = ref.replace(hour=h, minute=m, second=0, microsecond=0)
        if cand <= ref:
            cand += timedelta(days=1)
        target_dt = cand
        work = (work[:m_at.start()] + " " + work[m_at.end():]).strip()

    title = _clean_reminder_title(work)

    # 6. No explicit time -> check SYRA memory for stored deadline context (never invent!)
    if target_dt is None:
        mem_dt, mem_ctx = _search_memory_for_deadline(title)
        if mem_dt is not None:
            return ParsedReminder(
                ok=True,
                title=title,
                trigger_at=mem_dt,
                recurrence=recurrence,
                memory_context=mem_ctx,
            )
        hint = f" (Found in memory: {mem_ctx})" if mem_ctx else ""
        return ParsedReminder(
            ok=False,
            title=title,
            trigger_at=None,
            recurrence=recurrence,
            needs_clarification=True,
            clarification_message=(
                f"I don't have an exact date or time stored for '{title}'. "
                f"When should I remind you?{hint}"
            ),
            memory_context=mem_ctx,
        )

    return ParsedReminder(
        ok=True,
        title=title,
        trigger_at=target_dt,
        recurrence=recurrence,
    )


def _compute_next_occurrence(current_dt: datetime, recurrence: str, now: Optional[datetime] = None) -> Optional[datetime]:
    rec = (recurrence or "none").strip().lower()
    ref = now or datetime.now()
    if rec in ("", "none"):
        return None
    if rec == "daily":
        nxt = current_dt + timedelta(days=1)
        while nxt <= ref:
            nxt += timedelta(days=1)
        return nxt
    if rec == "weekly":
        nxt = current_dt + timedelta(days=7)
        while nxt <= ref:
            nxt += timedelta(days=7)
        return nxt
    if rec == "hourly":
        nxt = current_dt + timedelta(hours=1)
        while nxt <= ref:
            nxt += timedelta(hours=1)
        return nxt
    if rec.startswith("interval:"):
        try:
            secs = max(5, int(rec.split(":", 1)[1]))
            nxt = current_dt + timedelta(seconds=secs)
            while nxt <= ref:
                nxt += timedelta(seconds=secs)
            return nxt
        except Exception:
            return None
    return None


class ReminderManager:
    """Persistent reminder engine backed by SQLite + APScheduler."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        on_fire: Optional[Callable[[Reminder, bool], None]] = None,
    ):
        self.db_path = Path(db_path) if db_path else DEFAULT_REMINDERS_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._on_fire = on_fire
        self._lock = threading.RLock()
        self._scheduler: Optional[BackgroundScheduler] = None
        self._started = False
        self._init_db()

    def set_fire_callback(self, cb: Optional[Callable[[Reminder, bool], None]]) -> None:
        with self._lock:
            self._on_fire = cb

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    trigger_at TEXT NOT NULL,
                    recurrence TEXT NOT NULL DEFAULT 'none',
                    status TEXT NOT NULL DEFAULT 'pending',
                    snooze_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_fired_at TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'voice'
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_rem_status_trigger ON reminders(status, trigger_at)"
            )
            conn.commit()

    def _row_to_reminder(self, row: sqlite3.Row) -> Reminder:
        return Reminder(
            id=int(row["id"]),
            title=row["title"],
            message=row["message"],
            trigger_at=row["trigger_at"],
            recurrence=row["recurrence"],
            status=row["status"],
            snooze_count=int(row["snooze_count"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_fired_at=row["last_fired_at"],
            source=row["source"],
        )

    # ── Lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._scheduler = BackgroundScheduler(
                job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 3600}
            )
            self._scheduler.start()
            self._started = True
        self.restore_reminders()

    def stop(self) -> None:
        with self._lock:
            if self._scheduler is not None:
                try:
                    self._scheduler.shutdown(wait=False)
                except Exception:
                    pass
                self._scheduler = None
            self._started = False

    def _job_id(self, reminder_id: int) -> str:
        return f"syra_reminder_{reminder_id}"

    def _schedule_job(self, rem: Reminder) -> None:
        with self._lock:
            if not self._started or self._scheduler is None:
                return
            if rem.status not in ("pending", "snoozed"):
                return
            try:
                run_dt = datetime.fromisoformat(rem.trigger_at)
            except Exception:
                return
            job_id = self._job_id(rem.id)
            try:
                self._scheduler.remove_job(job_id)
            except Exception:
                pass
            if run_dt <= datetime.now():
                run_dt = datetime.now() + timedelta(milliseconds=250)
            self._scheduler.add_job(
                self._handle_trigger,
                trigger=DateTrigger(run_date=run_dt),
                args=[rem.id],
                id=job_id,
                replace_existing=True,
            )

    def _unschedule_job(self, reminder_id: int) -> None:
        with self._lock:
            if self._scheduler is not None:
                try:
                    self._scheduler.remove_job(self._job_id(reminder_id))
                except Exception:
                    pass

    def restore_reminders(self) -> int:
        """Restore all pending/snoozed reminders from SQLite on startup."""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM reminders WHERE status IN ('pending', 'snoozed') ORDER BY trigger_at ASC"
            ).fetchall()
        restored = 0
        now = datetime.now()
        for row in rows:
            rem = self._row_to_reminder(row)
            try:
                dt = datetime.fromisoformat(rem.trigger_at)
            except Exception:
                continue
            if dt <= now:
                # Fire missed reminder cleanly in background
                self._handle_trigger(rem.id, overdue=True)
            else:
                self._schedule_job(rem)
            restored += 1
        return restored

    def _handle_trigger(self, reminder_id: int, overdue: bool = False) -> None:
        rem = self.get_reminder(reminder_id)
        if rem is None or rem.status not in ("pending", "snoozed"):
            return

        now = datetime.now()
        now_iso = now.isoformat(timespec="seconds")
        try:
            orig_dt = datetime.fromisoformat(rem.trigger_at)
        except Exception:
            orig_dt = now

        next_dt = _compute_next_occurrence(orig_dt, rem.recurrence, now=now)

        with self._lock, closing(self._connect()) as conn:
            if next_dt is not None:
                conn.execute(
                    """
                    UPDATE reminders
                    SET trigger_at = ?, status = 'pending', last_fired_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (next_dt.isoformat(timespec="seconds"), now_iso, now_iso, reminder_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE reminders
                    SET status = 'fired', last_fired_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (now_iso, now_iso, reminder_id),
                )
            conn.commit()

        updated = self.get_reminder(reminder_id)
        if next_dt is not None and updated is not None:
            self._schedule_job(updated)

        cb = self._on_fire
        if cb is not None:
            try:
                cb(rem, overdue)
            except Exception as e:
                print(f"[ReminderManager] Fire callback error: {e}")

    # ── CRUD ─────────────────────────────────────────────────────────────────

    def create_reminder(
        self,
        title: str,
        trigger_at: datetime | str,
        recurrence: str = "none",
        message: Optional[str] = None,
        source: str = "voice",
    ) -> Reminder:
        dt = datetime.fromisoformat(trigger_at) if isinstance(trigger_at, str) else trigger_at
        dt_iso = dt.replace(microsecond=0).isoformat(timespec="seconds")
        now_iso = datetime.now().isoformat(timespec="seconds")
        clean_title = (title or "Reminder").strip()[:200]
        clean_msg = (message or f"Reminder: {clean_title}").strip()[:400]
        rec = (recurrence or "none").strip().lower()

        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                """
                INSERT INTO reminders
                    (title, message, trigger_at, recurrence, status, snooze_count, created_at, updated_at, last_fired_at, source)
                VALUES (?, ?, ?, ?, 'pending', 0, ?, ?, '', ?)
                """,
                (clean_title, clean_msg, dt_iso, rec, now_iso, now_iso, source),
            )
            conn.commit()
            rid = int(cur.lastrowid)

        rem = self.get_reminder(rid)
        assert rem is not None
        self._schedule_job(rem)
        return rem

    def create_from_natural_language(self, text: str, source: str = "voice", now: Optional[datetime] = None) -> tuple[Optional[Reminder], ParsedReminder]:
        parsed = parse_reminder_command(text, now=now)
        if not parsed.ok or parsed.trigger_at is None:
            return None, parsed
        rem = self.create_reminder(
            title=parsed.title,
            trigger_at=parsed.trigger_at,
            recurrence=parsed.recurrence,
            message=f"Sir, reminder: {parsed.title}",
            source=source,
        )
        return rem, parsed

    def get_reminder(self, reminder_id: int) -> Optional[Reminder]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (int(reminder_id),)).fetchone()
        return self._row_to_reminder(row) if row else None

    def edit_reminder(
        self,
        reminder_id: int,
        title: Optional[str] = None,
        message: Optional[str] = None,
        trigger_at: Optional[datetime | str] = None,
        recurrence: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Optional[Reminder]:
        existing = self.get_reminder(reminder_id)
        if existing is None:
            return None

        new_title = title.strip()[:200] if title is not None else existing.title
        new_msg = message.strip()[:400] if message is not None else (
            f"Sir, reminder: {new_title}" if title is not None else existing.message
        )
        if trigger_at is not None:
            dt = datetime.fromisoformat(trigger_at) if isinstance(trigger_at, str) else trigger_at
            new_trigger = dt.replace(microsecond=0).isoformat(timespec="seconds")
        else:
            new_trigger = existing.trigger_at
        new_rec = recurrence.strip().lower() if recurrence is not None else existing.recurrence
        new_status = status.strip().lower() if status is not None else existing.status
        now_iso = datetime.now().isoformat(timespec="seconds")

        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                UPDATE reminders
                SET title = ?, message = ?, trigger_at = ?, recurrence = ?, status = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_title, new_msg, new_trigger, new_rec, new_status, now_iso, int(reminder_id)),
            )
            conn.commit()

        updated = self.get_reminder(reminder_id)
        if updated and updated.status in ("pending", "snoozed"):
            self._schedule_job(updated)
        else:
            self._unschedule_job(reminder_id)
        return updated

    def delete_reminder(self, reminder_id: int) -> bool:
        self._unschedule_job(reminder_id)
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute("DELETE FROM reminders WHERE id = ?", (int(reminder_id),))
            conn.commit()
            return cur.rowcount > 0

    def snooze_reminder(self, reminder_id: int, minutes: int = 10) -> Optional[Reminder]:
        existing = self.get_reminder(reminder_id)
        if existing is None:
            return None
        mins = max(1, int(minutes))
        new_dt = (datetime.now() + timedelta(minutes=mins)).replace(microsecond=0)
        now_iso = datetime.now().isoformat(timespec="seconds")

        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                UPDATE reminders
                SET trigger_at = ?, status = 'snoozed', snooze_count = snooze_count + 1, updated_at = ?
                WHERE id = ?
                """,
                (new_dt.isoformat(timespec="seconds"), now_iso, int(reminder_id)),
            )
            conn.commit()

        updated = self.get_reminder(reminder_id)
        if updated:
            self._schedule_job(updated)
        return updated

    def complete_reminder(self, reminder_id: int) -> Optional[Reminder]:
        return self.edit_reminder(reminder_id, status="completed")

    def list_reminders(
        self,
        status: Optional[str] = None,
        include_history: bool = True,
        limit: int = 100,
    ) -> list[Reminder]:
        with self._lock, closing(self._connect()) as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE status = ? ORDER BY trigger_at ASC LIMIT ?",
                    (status.lower(), int(limit)),
                ).fetchall()
            elif not include_history:
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE status IN ('pending', 'snoozed') ORDER BY trigger_at ASC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reminders ORDER BY trigger_at DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [self._row_to_reminder(r) for r in rows]

    def get_upcoming_reminders(self, limit: int = 20) -> list[Reminder]:
        return self.list_reminders(include_history=False, limit=limit)

    def get_todays_reminders(self, now: Optional[datetime] = None) -> list[Reminder]:
        today_prefix = (now or datetime.now()).strftime("%Y-%m-%d")
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM reminders
                WHERE trigger_at LIKE ? AND status IN ('pending', 'snoozed', 'fired')
                ORDER BY trigger_at ASC
                """,
                (f"{today_prefix}%",),
            ).fetchall()
        return [self._row_to_reminder(r) for r in rows]
