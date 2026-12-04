"""
core/system_health_monitor.py — System Health Guardian for SYRA.

Monitors:
  - CPU usage (streak-gated to ignore transient spikes)
  - RAM usage
  - Disk space (system drive)
  - Internet connectivity (lightweight socket check with transition hysteresis)
  - Supported hardware temperatures (psutil / Windows WMI / NVML)
"""
from __future__ import annotations

import platform
import socket
import time
from dataclasses import dataclass, asdict
from typing import Callable, Optional

import psutil

from actions.system_monitor import _get_cpu_temp, _get_gpu_usage

_IS_WINDOWS = platform.system() == "Windows"


def probe_internet_connection(timeout: float = 1.5) -> bool:
    """Lightweight connectivity probe without spawning subprocesses."""
    endpoints = (("1.1.1.1", 53), ("8.8.8.8", 53))
    for host, port in endpoints:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


@dataclass
class SystemHealthSnapshot:
    cpu_percent: float
    ram_percent: float
    ram_used_gb: float
    ram_total_gb: float
    disk_percent: float
    disk_free_gb: float
    disk_total_gb: float
    cpu_temp_c: Optional[float]
    gpu_percent: Optional[float]
    internet_connected: bool
    uptime: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class HealthAlert:
    key: str
    category: str
    priority: str
    title: str
    message: str


class SystemHealthMonitor:
    """Stateful system health guardian that avoids noisy transient alerts."""

    def __init__(
        self,
        cpu_threshold: float = 90.0,
        cpu_streak: int = 3,
        ram_threshold: float = 90.0,
        disk_threshold: float = 90.0,
        temp_threshold: float = 85.0,
        internet_alerts_enabled: bool = True,
        metrics_provider: Optional[Callable[[], dict]] = None,
        internet_probe: Optional[Callable[[], bool]] = None,
    ):
        self.cpu_threshold = float(cpu_threshold)
        self.cpu_streak_required = max(1, int(cpu_streak))
        self.ram_threshold = float(ram_threshold)
        self.disk_threshold = float(disk_threshold)
        self.temp_threshold = float(temp_threshold)
        self.internet_alerts_enabled = bool(internet_alerts_enabled)

        self._metrics_provider = metrics_provider
        self._internet_probe = internet_probe or probe_internet_connection

        self._cpu_streak = 0
        self._net_fail_streak = 0
        self._last_internet_state: Optional[bool] = None
        self._last_internet_check: float = 0.0
        self._cached_internet: bool = True
        self._last_disk_check: float = 0.0
        self._cached_disk: tuple[float, float, float] = (0.0, 0.0, 0.0)

    def configure(
        self,
        cpu_threshold: Optional[float] = None,
        cpu_streak: Optional[int] = None,
        ram_threshold: Optional[float] = None,
        disk_threshold: Optional[float] = None,
        temp_threshold: Optional[float] = None,
        internet_alerts_enabled: Optional[bool] = None,
    ) -> None:
        if cpu_threshold is not None:
            self.cpu_threshold = float(cpu_threshold)
        if cpu_streak is not None:
            self.cpu_streak_required = max(1, int(cpu_streak))
        if ram_threshold is not None:
            self.ram_threshold = float(ram_threshold)
        if disk_threshold is not None:
            self.disk_threshold = float(disk_threshold)
        if temp_threshold is not None:
            self.temp_threshold = float(temp_threshold)
        if internet_alerts_enabled is not None:
            self.internet_alerts_enabled = bool(internet_alerts_enabled)

    def _collect_raw(self, check_internet_now: bool = True) -> SystemHealthSnapshot:
        if self._metrics_provider is not None:
            d = self._metrics_provider()
            return SystemHealthSnapshot(
                cpu_percent=float(d.get("cpu_percent", 0.0)),
                ram_percent=float(d.get("ram_percent", 0.0)),
                ram_used_gb=float(d.get("ram_used_gb", 0.0)),
                ram_total_gb=float(d.get("ram_total_gb", 0.0)),
                disk_percent=float(d.get("disk_percent", 0.0)),
                disk_free_gb=float(d.get("disk_free_gb", 0.0)),
                disk_total_gb=float(d.get("disk_total_gb", 0.0)),
                cpu_temp_c=d.get("cpu_temp_c"),
                gpu_percent=d.get("gpu_percent"),
                internet_connected=bool(d.get("internet_connected", True)),
                uptime=str(d.get("uptime", "0h 0m")),
            )

        cpu = float(psutil.cpu_percent(interval=None))
        vm = psutil.virtual_memory()
        ram_pct = float(vm.percent)
        ram_used = round((vm.total - vm.available) / (1024 ** 3), 1)
        ram_total = round(vm.total / (1024 ** 3), 1)

        now = time.monotonic()
        if (now - self._last_disk_check) >= 20.0 or self._cached_disk[2] == 0.0:
            try:
                root = "C:\\" if _IS_WINDOWS else "/"
                du = psutil.disk_usage(root)
                self._cached_disk = (
                    round(float(du.percent), 1),
                    round(du.free / (1024 ** 3), 1),
                    round(du.total / (1024 ** 3), 1),
                )
            except Exception:
                pass
            self._last_disk_check = now

        if check_internet_now and (now - self._last_internet_check) >= 15.0:
            try:
                self._cached_internet = bool(self._internet_probe())
            except Exception:
                self._cached_internet = False
            self._last_internet_check = now

        temp = _get_cpu_temp()
        gpu = _get_gpu_usage()

        uptime_secs = max(0.0, time.time() - psutil.boot_time())
        uh = int(uptime_secs // 3600)
        um = int((uptime_secs % 3600) // 60)

        return SystemHealthSnapshot(
            cpu_percent=round(cpu, 1),
            ram_percent=round(ram_pct, 1),
            ram_used_gb=ram_used,
            ram_total_gb=ram_total,
            disk_percent=self._cached_disk[0],
            disk_free_gb=self._cached_disk[1],
            disk_total_gb=self._cached_disk[2],
            cpu_temp_c=round(temp, 1) if temp > 0 else None,
            gpu_percent=round(gpu, 1) if gpu >= 0 else None,
            internet_connected=self._cached_internet,
            uptime=f"{uh}h {um}m",
        )

    def get_snapshot(self, force_internet_check: bool = False) -> SystemHealthSnapshot:
        if force_internet_check:
            self._last_internet_check = 0.0
        return self._collect_raw(check_internet_now=True)

    def evaluate(self) -> tuple[SystemHealthSnapshot, list[HealthAlert]]:
        snap = self._collect_raw(check_internet_now=True)
        alerts: list[HealthAlert] = []

        # CPU sustained check
        if snap.cpu_percent >= self.cpu_threshold:
            self._cpu_streak += 1
            if self._cpu_streak >= self.cpu_streak_required:
                prio = "CRITICAL" if snap.cpu_percent >= 97.0 else "WARNING"
                alerts.append(
                    HealthAlert(
                        key="health_cpu_high",
                        category="cpu",
                        priority=prio,
                        title="High CPU Usage",
                        message=f"Sir, CPU usage has remained high at {snap.cpu_percent:.0f}%. You may want to close heavy applications.",
                    )
                )
        else:
            self._cpu_streak = 0

        # RAM check
        if snap.ram_percent >= self.ram_threshold:
            prio = "CRITICAL" if snap.ram_percent >= 96.0 else "WARNING"
            alerts.append(
                HealthAlert(
                    key="health_ram_high",
                    category="ram",
                    priority=prio,
                    title="High Memory Usage",
                    message=f"Sir, RAM usage is at {snap.ram_percent:.0f}% ({snap.ram_used_gb:.1f}/{snap.ram_total_gb:.1f} GB). Consider freeing up memory.",
                )
            )

        # Disk space check
        if snap.disk_percent >= self.disk_threshold:
            prio = "CRITICAL" if snap.disk_percent >= 96.0 else "WARNING"
            alerts.append(
                HealthAlert(
                    key="health_disk_low",
                    category="disk",
                    priority=prio,
                    title="Low Disk Space",
                    message=f"Sir, primary disk is {snap.disk_percent:.0f}% full with only {snap.disk_free_gb:.1f} GB free.",
                )
            )

        # Hardware temperature check
        if snap.cpu_temp_c is not None and snap.cpu_temp_c >= self.temp_threshold:
            prio = "CRITICAL" if snap.cpu_temp_c >= 95.0 else "WARNING"
            alerts.append(
                HealthAlert(
                    key="health_temp_high",
                    category="temperature",
                    priority=prio,
                    title="High Hardware Temperature",
                    message=f"Sir, CPU temperature has reached {snap.cpu_temp_c:.0f} degrees Celsius. Please check ventilation.",
                )
            )

        # Internet connectivity transition check
        if self.internet_alerts_enabled:
            if not snap.internet_connected:
                self._net_fail_streak += 1
                if self._last_internet_state is not False and self._net_fail_streak >= 2:
                    self._last_internet_state = False
                    alerts.append(
                        HealthAlert(
                            key="health_internet_lost",
                            category="network",
                            priority="WARNING",
                            title="Internet Disconnected",
                            message="Sir, internet connection appears to be lost.",
                        )
                    )
            else:
                self._net_fail_streak = 0
                if self._last_internet_state is False:
                    alerts.append(
                        HealthAlert(
                            key="health_internet_restored",
                            category="network",
                            priority="INFO",
                            title="Internet Restored",
                            message="Sir, internet connection has been restored.",
                        )
                    )
                self._last_internet_state = True

        return snap, alerts
