"""
core/alert_manager.py — Alert priorities, deduplication, and SQLite alert history.
Stores alerts in database/alert_history.db without storing sensitive audio data.
"""
from __future__ import annotations

import sqlite3
import sys
import threading
import time
from contextlib import closing
from dataclasses import dataclass, asdict
from datetime import datetime
from enum import IntEnum
from pathlib import Path
from typing import Optional


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


DEFAULT_ALERT_DB_PATH = _base_dir() / "database" / "alert_history.db"


class AlertPriority(IntEnum):
    INFO = 0
    LOW = 1
    WARNING = 2
    CRITICAL = 3

    @classmethod
    def parse(cls, value: str | "AlertPriority" | int) -> "AlertPriority":
        if isinstance(value, cls):
            return value
        if isinstance(value, int):
            try:
                return cls(value)
            except ValueError:
                return cls.INFO
        s = str(value or "INFO").strip().upper()
        return cls.__members__.get(s, cls.INFO)


@dataclass
class AlertRecord:
    id: int
    timestamp: str
    category: str
    priority: str
    title: str
    message: str
    dedupe_key: str
    spoken: bool
    desktop_notified: bool
    acknowledged: bool

    def to_dict(self) -> dict:
        return asdict(self)


class AlertHistoryStore:
    """Thread-safe SQLite store for alert history and duplicate suppression."""

    def __init__(self, db_path: Path | str | None = None):
        self.db_path = Path(db_path) if db_path else DEFAULT_ALERT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._last_seen: dict[str, float] = {}
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alert_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    category TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    dedupe_key TEXT NOT NULL DEFAULT '',
                    spoken INTEGER NOT NULL DEFAULT 0,
                    desktop_notified INTEGER NOT NULL DEFAULT 0,
                    acknowledged INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alert_ts ON alert_history(timestamp DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alert_dedupe ON alert_history(dedupe_key, timestamp)"
            )
            conn.commit()

    def is_duplicate(self, dedupe_key: str, cooldown_secs: float, now_mono: float | None = None) -> bool:
        """True if an alert with `dedupe_key` was emitted within `cooldown_secs`."""
        if not dedupe_key or cooldown_secs <= 0:
            return False
        now = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            last = self._last_seen.get(dedupe_key)
            if last is not None and (now - last) < cooldown_secs:
                return True
        return False

    def mark_emitted(self, dedupe_key: str, now_mono: float | None = None) -> None:
        if not dedupe_key:
            return
        now = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            self._last_seen[dedupe_key] = now

    def reset_dedupe(self, dedupe_key: str | None = None) -> None:
        with self._lock:
            if dedupe_key is None:
                self._last_seen.clear()
            else:
                self._last_seen.pop(dedupe_key, None)

    def record_alert(
        self,
        category: str,
        priority: str | AlertPriority,
        title: str,
        message: str,
        dedupe_key: str = "",
        spoken: bool = False,
        desktop_notified: bool = False,
        timestamp: Optional[str] = None,
    ) -> AlertRecord:
        prio = AlertPriority.parse(priority).name
        ts = timestamp or datetime.now().isoformat(timespec="seconds")
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                """
                INSERT INTO alert_history
                    (timestamp, category, priority, title, message, dedupe_key, spoken, desktop_notified, acknowledged)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (ts, category, prio, title, message, dedupe_key, int(bool(spoken)), int(bool(desktop_notified))),
            )
            conn.commit()
            row_id = int(cur.lastrowid)
        if dedupe_key:
            self.mark_emitted(dedupe_key)
        return AlertRecord(
            id=row_id,
            timestamp=ts,
            category=category,
            priority=prio,
            title=title,
            message=message,
            dedupe_key=dedupe_key,
            spoken=bool(spoken),
            desktop_notified=bool(desktop_notified),
            acknowledged=False,
        )

    def get_history(
        self,
        limit: int = 100,
        category: str | None = None,
        min_priority: str | AlertPriority | None = None,
        unacknowledged_only: bool = False,
    ) -> list[AlertRecord]:
        clauses: list[str] = []
        params: list = []
        if category:
            clauses.append("category = ?")
            params.append(category)
        if unacknowledged_only:
            clauses.append("acknowledged = 0")
        sql = "SELECT * FROM alert_history"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, int(limit)))

        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(sql, params).fetchall()

        min_p = AlertPriority.parse(min_priority) if min_priority is not None else None
        out: list[AlertRecord] = []
        for r in rows:
            if min_p is not None and AlertPriority.parse(r["priority"]) < min_p:
                continue
            out.append(
                AlertRecord(
                    id=r["id"],
                    timestamp=r["timestamp"],
                    category=r["category"],
                    priority=r["priority"],
                    title=r["title"],
                    message=r["message"],
                    dedupe_key=r["dedupe_key"],
                    spoken=bool(r["spoken"]),
                    desktop_notified=bool(r["desktop_notified"]),
                    acknowledged=bool(r["acknowledged"]),
                )
            )
        return out

    def acknowledge_alert(self, alert_id: int) -> bool:
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute("UPDATE alert_history SET acknowledged = 1 WHERE id = ?", (alert_id,))
            conn.commit()
            return cur.rowcount > 0

    def acknowledge_all(self) -> int:
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute("UPDATE alert_history SET acknowledged = 1 WHERE acknowledged = 0")
            conn.commit()
            return cur.rowcount

    def clear_history(self) -> int:
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute("DELETE FROM alert_history")
            conn.commit()
            self._last_seen.clear()
            return cur.rowcount
