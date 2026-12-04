"""
core/battery_monitor.py — Smart Battery Monitoring & Alerting for SYRA.

Monitors:
  - Battery percentage
  - Charging / discharging transitions
  - Configurable low (default 20%) and critical (default 10%) thresholds
  - Optional 100% full-charge notification
  - Duplicate alert prevention with hysteresis
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Callable, Optional

import psutil


@dataclass
class BatteryStatus:
    available: bool
    percent: Optional[float]
    plugged: Optional[bool]
    secs_left: Optional[int]
    state_label: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BatteryAlert:
    key: str
    priority: str
    title: str
    message: str


class BatteryMonitor:
    """Stateful battery monitor with hysteresis and duplicate prevention."""

    def __init__(
        self,
        low_threshold: int = 20,
        critical_threshold: int = 10,
        full_alert_enabled: bool = True,
        battery_provider: Optional[Callable[[], object]] = None,
    ):
        self.low_threshold = max(5, min(50, int(low_threshold)))
        self.critical_threshold = max(2, min(self.low_threshold - 1, int(critical_threshold)))
        self.full_alert_enabled = bool(full_alert_enabled)
        self._provider = battery_provider or psutil.sensors_battery

        self._last_plugged: Optional[bool] = None
        self._low_warned: bool = False
        self._critical_warned: bool = False
        self._full_warned: bool = False

    def configure(
        self,
        low_threshold: Optional[int] = None,
        critical_threshold: Optional[int] = None,
        full_alert_enabled: Optional[bool] = None,
    ) -> None:
        if low_threshold is not None:
            self.low_threshold = max(5, min(50, int(low_threshold)))
        if critical_threshold is not None:
            self.critical_threshold = max(2, min(self.low_threshold - 1, int(critical_threshold)))
        if full_alert_enabled is not None:
            self.full_alert_enabled = bool(full_alert_enabled)

    def get_status(self) -> BatteryStatus:
        try:
            batt = self._provider()
        except Exception:
            batt = None

        if batt is None:
            return BatteryStatus(
                available=False,
                percent=None,
                plugged=None,
                secs_left=None,
                state_label="AC / Desktop (No Battery)",
            )

        pct = round(float(batt.percent), 1)
        plugged = bool(batt.power_plugged)
        secs = getattr(batt, "secsleft", None)
        if secs is not None and secs < 0:
            secs = None

        if plugged and pct >= 100:
            label = "Fully Charged"
        elif plugged:
            label = "Charging"
        else:
            label = "Discharging"

        return BatteryStatus(
            available=True,
            percent=pct,
            plugged=plugged,
            secs_left=secs,
            state_label=label,
        )

    def evaluate(self) -> tuple[BatteryStatus, list[BatteryAlert]]:
        status = self.get_status()
        alerts: list[BatteryAlert] = []
        if not status.available or status.percent is None or status.plugged is None:
            return status, alerts

        pct = status.percent
        plugged = status.plugged

        # 1. Charging / discharging state transition
        if self._last_plugged is not None and plugged != self._last_plugged:
            if plugged:
                alerts.append(
                    BatteryAlert(
                        key="battery_power_connected",
                        priority="INFO",
                        title="Charger Connected",
                        message=f"Sir, charger connected. Battery is at {pct:.0f}% and charging.",
                    )
                )
            else:
                alerts.append(
                    BatteryAlert(
                        key="battery_power_disconnected",
                        priority="LOW",
                        title="Running on Battery",
                        message=f"Sir, power disconnected. Running on battery at {pct:.0f}%.",
                    )
                )
        self._last_plugged = plugged

        # 2. Reset latches when plugged in or recovered above hysteresis margin
        if plugged:
            self._low_warned = False
            self._critical_warned = False
            if pct < 98:
                self._full_warned = False
            if self.full_alert_enabled and pct >= 100 and not self._full_warned:
                self._full_warned = True
                alerts.append(
                    BatteryAlert(
                        key="battery_full",
                        priority="INFO",
                        title="Battery Fully Charged",
                        message="Sir, your laptop battery is fully charged at 100%. You may unplug the charger.",
                    )
                )
            return status, alerts

        # Discharging path
        self._full_warned = False
        if pct > self.low_threshold + 3:
            self._low_warned = False
        if pct > self.critical_threshold + 3:
            self._critical_warned = False

        if pct <= self.critical_threshold:
            if not self._critical_warned:
                self._critical_warned = True
                self._low_warned = True
                alerts.append(
                    BatteryAlert(
                        key="battery_critical",
                        priority="CRITICAL",
                        title="Critical Battery Warning",
                        message=f"Sir, battery is critically low at {pct:.0f}%. Please connect your charger immediately!",
                    )
                )
        elif pct <= self.low_threshold:
            if not self._low_warned:
                self._low_warned = True
                alerts.append(
                    BatteryAlert(
                        key="battery_low",
                        priority="WARNING",
                        title="Low Battery Warning",
                        message=f"Sir, your laptop battery is running low at {pct:.0f}%. Please connect your charger.",
                    )
                )

        return status, alerts
