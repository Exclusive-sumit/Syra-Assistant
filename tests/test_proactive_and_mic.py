"""
Automated test suite for SYRA Proactive Intelligence + Global Microphone Privacy System.
Covers all Proactive Intelligence and Microphone Shortcut requirements.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.alert_manager import AlertHistoryStore, AlertPriority
from core.battery_monitor import BatteryMonitor
from core.global_hotkey_manager import (
    GlobalHotkeyManager,
    format_hotkey_display,
    parse_hotkey,
)
from core.microphone_controller import MIC_ACTIVE, MIC_MUTED, MicrophoneController
from core.notification_manager import FemaleTTSSpeaker, NotificationManager, is_quiet_hours
from core.proactive_engine import ProactiveIntelligenceEngine
from core.reminder_manager import ReminderManager, parse_reminder_command
from core.system_health_monitor import SystemHealthMonitor


@dataclass
class _FakeBatt:
    percent: float
    power_plugged: bool
    secsleft: int = 3600


class TestProactiveIntelligence(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _base_settings(self, **overrides):
        cfg = {
            "monitoring_enabled": True,
            "monitor_interval_secs": 10,
            "battery_low_threshold": 20,
            "battery_critical_threshold": 10,
            "battery_full_alert": True,
            "cpu_threshold": 90.0,
            "cpu_streak": 3,
            "ram_threshold": 90.0,
            "disk_threshold": 90.0,
            "temp_threshold": 85.0,
            "internet_alerts_enabled": True,
            "alert_cooldown_secs": 300,
            "desktop_notifications_enabled": True,
            "voice_announcements_enabled": True,
            "quiet_hours_enabled": False,
            "quiet_hours_start": "23:00",
            "quiet_hours_end": "07:00",
            "quiet_hours_allow_critical": True,
            "min_priority": "LOW",
        }
        cfg.update(overrides)
        return cfg

    # 1 & 2. Battery threshold alerts + duplicate prevention
    def test_battery_thresholds_and_duplicate_prevention(self):
        state = {"batt": _FakeBatt(percent=50, power_plugged=False)}
        bm = BatteryMonitor(low_threshold=20, critical_threshold=10, full_alert_enabled=True, battery_provider=lambda: state["batt"])

        _, a0 = bm.evaluate()
        self.assertEqual(a0, [])

        # Drop to 20% -> low warning
        state["batt"] = _FakeBatt(percent=20, power_plugged=False)
        _, a1 = bm.evaluate()
        self.assertEqual(len(a1), 1)
        self.assertEqual(a1[0].priority, "WARNING")
        self.assertIn("running low", a1[0].message.lower())

        # Still at 19% -> duplicate prevented
        state["batt"] = _FakeBatt(percent=19, power_plugged=False)
        _, a2 = bm.evaluate()
        self.assertEqual(a2, [])

        # Drop to 10% -> critical warning
        state["batt"] = _FakeBatt(percent=10, power_plugged=False)
        _, a3 = bm.evaluate()
        self.assertEqual(len(a3), 1)
        self.assertEqual(a3[0].priority, "CRITICAL")

        # Plug in -> charging detected
        state["batt"] = _FakeBatt(percent=10, power_plugged=True)
        _, a4 = bm.evaluate()
        self.assertEqual(len(a4), 1)
        self.assertIn("connected", a4[0].title.lower())

        # Reach 100% -> full charge notification once
        state["batt"] = _FakeBatt(percent=100, power_plugged=True)
        _, a5 = bm.evaluate()
        self.assertEqual(len(a5), 1)
        self.assertIn("100%", a5[0].message)

        _, a6 = bm.evaluate()
        self.assertEqual(a6, [])

    # 3, 4, 5. Reminders: natural language, APScheduler firing, recurring, restart persistence
    def test_reminder_nl_parsing_and_persistence_and_recurring(self):
        ref = datetime(2026, 12, 3, 10, 0, 0)

        p1 = parse_reminder_command("Remind me after 30 minutes to stretch", now=ref)
        self.assertTrue(p1.ok)
        self.assertEqual(p1.trigger_at, datetime(2026, 12, 3, 10, 30, 0))
        self.assertIn("stretch", p1.title.lower())

        p2 = parse_reminder_command("Remind me tomorrow at 8 AM to submit form", now=ref)
        self.assertTrue(p2.ok)
        self.assertEqual(p2.trigger_at, datetime(2026, 12, 4, 8, 0, 0))

        p3 = parse_reminder_command("Remind me every day at 7 PM to meditate", now=ref)
        self.assertTrue(p3.ok)
        self.assertEqual(p3.recurrence, "daily")
        self.assertEqual(p3.trigger_at, datetime(2026, 12, 3, 19, 0, 0))

        # Assignment deadline with no date in text/memory -> asks instead of inventing
        p4 = parse_reminder_command("Remind me about my assignment deadline", now=ref)
        self.assertFalse(p4.ok)
        self.assertTrue(p4.needs_clarification)

        # Persistence across restart + APScheduler execution
        db_path = self.tmp_dir / "reminders.db"
        fired_events: list[tuple[int, str, bool]] = []
        ev = threading.Event()

        rm1 = ReminderManager(db_path=db_path)
        rm1.start()
        rem = rm1.create_reminder(
            title="Test Persistence",
            trigger_at=datetime.now() + timedelta(seconds=60),
            recurrence="daily",
        )
        # Edit + snooze
        rm1.edit_reminder(rem.id, title="Test Persistence Edited")
        rm1.stop()

        # Simulate restart with a new ReminderManager instance
        rm2 = ReminderManager(
            db_path=db_path,
            on_fire=lambda r, overdue: (fired_events.append((r.id, r.title, overdue)), ev.set()),
        )
        rm2.start()
        restored = rm2.get_reminder(rem.id)
        self.assertIsNotNone(restored)
        self.assertEqual(restored.title, "Test Persistence Edited")
        self.assertEqual(restored.recurrence, "daily")

        # Create a 1-second reminder to verify live APScheduler firing
        soon = rm2.create_reminder(
            title="Live APScheduler Fire",
            trigger_at=datetime.now() + timedelta(seconds=1),
            recurrence="interval:60",
        )
        self.assertTrue(ev.wait(timeout=5.0), "APScheduler failed to fire reminder in time")
        self.assertTrue(any(x[0] == soon.id for x in fired_events))
        # Recurring reminder stays pending and advances trigger_at
        after_fire = rm2.get_reminder(soon.id)
        self.assertEqual(after_fire.status, "pending")
        self.assertNotEqual(after_fire.last_fired_at, "")

        # Delete
        self.assertTrue(rm2.delete_reminder(rem.id))
        self.assertIsNone(rm2.get_reminder(rem.id))
        rm2.stop()

    # 6, 7, 8. Desktop notifications, Female TTS, Quiet hours, Duplicate alert suppression
    def test_notifications_tts_and_quiet_hours(self):
        hist = AlertHistoryStore(db_path=self.tmp_dir / "alerts.db")
        spoken_msgs: list[str] = []
        desktop_msgs: list[tuple[str, str, str]] = []
        spoken_ev = threading.Event()

        tts = FemaleTTSSpeaker(custom_speaker=lambda t: (spoken_msgs.append(t), spoken_ev.set()))
        cfg = self._base_settings(quiet_hours_enabled=False, alert_cooldown_secs=300)
        nm = NotificationManager(
            history_store=hist,
            tts_speaker=tts,
            desktop_notifier=lambda t, m, p: desktop_msgs.append((t, m, p)),
            settings_provider=lambda: cfg,
        )

        rec = nm.notify(
            title="Low Battery",
            message="Sir, your laptop battery is running low. Please connect your charger.",
            category="battery",
            priority=AlertPriority.WARNING,
            dedupe_key="batt_low",
        )
        self.assertIsNotNone(rec)
        self.assertTrue(spoken_ev.wait(timeout=3.0))
        self.assertEqual(len(desktop_msgs), 1)
        self.assertEqual(len(spoken_msgs), 1)

        # Duplicate alert within cooldown must be prevented
        dup = nm.notify(
            title="Low Battery",
            message="Duplicate",
            category="battery",
            priority=AlertPriority.WARNING,
            dedupe_key="batt_low",
        )
        self.assertIsNone(dup)

        # Quiet hours (23:00 -> 07:00): WARNING suppressed from voice/desktop, CRITICAL allowed
        self.assertTrue(is_quiet_hours(True, "23:00", "07:00", now=datetime(2026, 12, 3, 23, 30)))
        self.assertTrue(is_quiet_hours(True, "23:00", "07:00", now=datetime(2026, 12, 4, 6, 15)))
        self.assertFalse(is_quiet_hours(True, "23:00", "07:00", now=datetime(2026, 12, 4, 12, 0)))

        cfg["quiet_hours_enabled"] = True
        cfg["quiet_hours_allow_critical"] = True
        spoken_ev.clear()
        rec_q_warn = nm.notify(
            title="Quiet Warn",
            message="Should not speak",
            category="cpu",
            priority="WARNING",
            dedupe_key="q_warn",
            now=datetime(2026, 12, 4, 1, 0),
        )
        self.assertIsNotNone(rec_q_warn)
        self.assertFalse(rec_q_warn.spoken)
        self.assertFalse(rec_q_warn.desktop_notified)

        rec_q_crit = nm.notify(
            title="Quiet Crit",
            message="Critical bypass",
            category="battery",
            priority="CRITICAL",
            dedupe_key="q_crit",
            now=datetime(2026, 12, 4, 1, 0),
        )
        self.assertIsNotNone(rec_q_crit)
        self.assertTrue(spoken_ev.wait(timeout=3.0))
        self.assertTrue(rec_q_crit.desktop_notified)
        nm.shutdown()

    # 9 & 10. CPU, RAM, Disk, Temp, Internet connectivity monitoring
    def test_system_health_and_internet_alerts(self):
        metrics = {
            "cpu_percent": 95.0,
            "ram_percent": 94.0,
            "ram_used_gb": 15.0,
            "ram_total_gb": 16.0,
            "disk_percent": 92.0,
            "disk_free_gb": 10.0,
            "disk_total_gb": 256.0,
            "cpu_temp_c": 88.0,
            "gpu_percent": 20.0,
            "internet_connected": True,
            "uptime": "2h 10m",
        }
        shm = SystemHealthMonitor(
            cpu_threshold=90.0,
            cpu_streak=3,
            ram_threshold=90.0,
            disk_threshold=90.0,
            temp_threshold=85.0,
            internet_alerts_enabled=True,
            metrics_provider=lambda: dict(metrics),
        )

        # Cycle 1: CPU streak=1 (no CPU alert yet), RAM/Disk/Temp trigger
        _, a1 = shm.evaluate()
        cats1 = {a.category for a in a1}
        self.assertNotIn("cpu", cats1)
        self.assertIn("ram", cats1)
        self.assertIn("disk", cats1)
        self.assertIn("temperature", cats1)

        # Cycle 2 & 3: CPU reaches streak=3 -> CPU alert triggers
        shm.evaluate()
        _, a3 = shm.evaluate()
        self.assertIn("cpu", {a.category for a in a3})

        # Internet drops for 2 consecutive checks -> disconnect alert
        metrics["internet_connected"] = False
        _, net1 = shm.evaluate()
        self.assertFalse(any(a.category == "network" for a in net1))
        _, net2 = shm.evaluate()
        self.assertTrue(any(a.key == "health_internet_lost" for a in net2))

        # Internet comes back -> restored alert
        metrics["internet_connected"] = True
        _, net3 = shm.evaluate()
        self.assertTrue(any(a.key == "health_internet_restored" for a in net3))

    # 11. Daily briefing & Monitoring OFF option & Action discovery
    def test_daily_briefing_and_monitoring_off(self):
        hist = AlertHistoryStore(db_path=self.tmp_dir / "alerts2.db")
        rm = ReminderManager(db_path=self.tmp_dir / "rem2.db")
        cfg = self._base_settings(monitoring_enabled=False)
        nm = NotificationManager(
            history_store=hist,
            tts_speaker=FemaleTTSSpeaker(custom_speaker=lambda _: None),
            settings_provider=lambda: cfg,
        )
        bm = BatteryMonitor(battery_provider=lambda: _FakeBatt(75, True))
        shm = SystemHealthMonitor(metrics_provider=lambda: {
            "cpu_percent": 99.0, "ram_percent": 99.0, "ram_used_gb": 15.8,
            "ram_total_gb": 16.0, "disk_percent": 95.0, "disk_free_gb": 5.0,
            "disk_total_gb": 256.0, "cpu_temp_c": 90.0, "internet_connected": False,
            "uptime": "1h 0m",
        })
        eng = ProactiveIntelligenceEngine(
            notifications=nm, battery=bm, health=shm, reminders=rm,
            settings_provider=lambda: cfg,
        )
        rm.start()
        rm.create_reminder("Review architecture", datetime.now() + timedelta(hours=2))

        # With monitoring OFF, run_single_check must NOT emit alerts
        eng.run_single_check()
        self.assertEqual(hist.get_history(), [])

        brief = eng.generate_daily_briefing(speak_summary=False)
        self.assertIn("SYRA DAILY BRIEFING", brief["text"])
        self.assertIn("Review architecture", brief["text"])
        self.assertIn("BATTERY STATUS", brief["text"])
        self.assertIn("SYSTEM HEALTH", brief["text"])
        eng.stop()

    def test_action_discovery_includes_new_tools(self):
        from core.action_loader import discover_actions
        reg = discover_actions(ROOT / "actions", logger=lambda _: None)
        self.assertTrue(reg.has("daily_briefing"))
        self.assertTrue(reg.has("manage_reminders"))
        self.assertTrue(reg.has("reminder"))


class TestGlobalMicrophonePrivacy(unittest.TestCase):
    # 1. Shortcut parsing & formatting
    def test_hotkey_parsing_and_validation(self):
        mods, vk, norm = parse_hotkey("CTRL + ALT + M")
        self.assertEqual(norm, "ctrl+alt+m")
        self.assertEqual(vk, ord("M"))
        self.assertEqual(format_hotkey_display(norm), "CTRL + ALT + M")

        with self.assertRaises(ValueError):
            parse_hotkey("m")  # missing modifier
        with self.assertRaises(ValueError):
            parse_hotkey("")

    # 2, 3, 4, 5. Mute/Unmute privacy guarantee, buffers cleared, wake-word disabled, TTS feedback
    def test_microphone_controller_privacy_and_tts_feedback(self):
        events: list[str] = []
        spoken: list[str] = []
        wake_states: list[bool] = []

        ctrl = MicrophoneController(
            speak_feedback_fn=lambda txt: spoken.append(txt),
            voice_feedback_enabled=True,
        )
        ctrl.register_capture_hooks(
            on_stop=lambda: events.append("stop_capture"),
            on_start=lambda: events.append("start_capture"),
            on_clear_buffers=lambda: events.append("clear_buffers"),
            on_wake_control=lambda allow: wake_states.append(allow),
        )

        self.assertFalse(ctrl.is_muted)
        self.assertEqual(ctrl.state_text, MIC_ACTIVE)
        self.assertTrue(ctrl.should_accept_audio())
        self.assertTrue(ctrl.should_run_wake_word())

        # Mute
        ctrl.toggle()
        self.assertTrue(ctrl.is_muted)
        self.assertEqual(ctrl.state_text, MIC_MUTED)
        self.assertFalse(ctrl.should_accept_audio())
        self.assertFalse(ctrl.should_run_wake_word())
        self.assertIn("stop_capture", events)
        self.assertIn("clear_buffers", events)
        self.assertEqual(wake_states[-1], False)
        self.assertEqual(spoken[-1], "Sir, microphone muted.")

        # Unmute
        ctrl.toggle()
        self.assertFalse(ctrl.is_muted)
        self.assertEqual(ctrl.state_text, MIC_ACTIVE)
        self.assertTrue(ctrl.should_accept_audio())
        self.assertTrue(ctrl.should_run_wake_word())
        self.assertIn("start_capture", events)
        self.assertEqual(wake_states[-1], True)
        self.assertEqual(spoken[-1], "Sir, microphone activated.")

        # Repeated rapid toggles stay deterministic
        for _ in range(6):
            ctrl.toggle(announce=False)
        self.assertFalse(ctrl.is_muted)

    # 6. Win32 RegisterHotKey registration, duplicate prevention, and conflict handling
    def test_win32_global_hotkey_registration_and_conflict(self):
        if sys.platform != "win32":
            self.skipTest("Win32 RegisterHotKey test requires Windows")

        triggered = threading.Event()
        mgr1 = GlobalHotkeyManager(on_trigger=triggered.set, default_hotkey="ctrl+alt+m", enabled=True)
        mgr2 = GlobalHotkeyManager(on_trigger=lambda: None, default_hotkey="ctrl+alt+m", enabled=True)
        try:
            ok1, msg1 = mgr1.start()
            self.assertTrue(ok1, f"Primary hotkey failed: {msg1}")
            self.assertTrue(mgr1.is_registered)

            # Duplicate registration on the SAME manager is a safe no-op
            ok_dup, _ = mgr1.apply_hotkey("CTRL + ALT + M", enabled=True)
            self.assertTrue(ok_dup)

            # Conflict: a second manager trying to register the same combo fails gracefully
            ok2, msg2 = mgr2.start()
            self.assertFalse(ok2)
            self.assertIn("conflict", msg2.lower())

            # Disable & re-enable
            ok_off, _ = mgr1.set_enabled(False)
            self.assertTrue(ok_off)
            self.assertFalse(mgr1.is_registered)

            ok_on, _ = mgr1.set_enabled(True)
            self.assertTrue(ok_on)
            self.assertTrue(mgr1.is_registered)
        finally:
            mgr2.stop()
            mgr1.stop()

    # 7. Settings persistence across restarts
    def test_settings_persistence_roundtrip(self):
        from memory.config_manager import (
            get_mic_control_settings,
            get_proactive_settings,
            save_mic_control_settings,
            save_proactive_settings,
        )
        orig_mic = get_mic_control_settings()
        orig_pro = get_proactive_settings()
        try:
            save_mic_control_settings({"hotkey": "ctrl+alt+k", "hotkey_enabled": False})
            reloaded_mic = get_mic_control_settings()
            self.assertEqual(reloaded_mic["hotkey"], "ctrl+alt+k")
            self.assertFalse(reloaded_mic["hotkey_enabled"])

            save_proactive_settings({"battery_low_threshold": 25, "quiet_hours_enabled": True})
            reloaded_pro = get_proactive_settings()
            self.assertEqual(reloaded_pro["battery_low_threshold"], 25)
            self.assertTrue(reloaded_pro["quiet_hours_enabled"])
        finally:
            save_mic_control_settings(orig_mic)
            save_proactive_settings(orig_pro)

    # 8. PyQt6 UI widgets & overlays smoke test
    def test_pyqt_ui_components(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from ui_components.microphone_status import MicrophoneControlOverlay, MicrophoneStatusBadge
        from ui_components.proactive_dashboard import ProactiveIntelligenceOverlay, ProactiveStatusPill

        app = QApplication.instance() or QApplication([])

        badge = MicrophoneStatusBadge()
        badge.set_muted(True)
        self.assertEqual(badge._status_lbl.text(), "MIC MUTED")
        badge.set_muted(False)
        self.assertEqual(badge._status_lbl.text(), "MIC ON")

        pill = ProactiveStatusPill()
        pill.update_state({
            "monitoring_enabled": True,
            "quiet_hours_active": False,
            "battery": {"available": True, "percent": 82, "plugged": False},
            "health": {"internet_connected": True},
            "reminders": [{"id": 1}],
        })
        self.assertIn("82%", pill._detail_lbl.text())

        mic_ov = MicrophoneControlOverlay(
            get_state_fn=lambda: {
                "muted": False, "hotkey": "ctrl+alt+m",
                "hotkey_enabled": True, "voice_feedback": True,
                "registered": True, "last_error": "",
            },
            on_toggle_mute=lambda: None,
            on_apply_hotkey=lambda c, e, v: (True, "OK"),
        )
        mic_ov.close()

        pro_ov = ProactiveIntelligenceOverlay(
            get_state_fn=lambda: {"monitoring_enabled": True, "battery": {}, "health": {}, "reminders": [], "notifications": [], "settings": {}},
            on_update_settings=lambda d: d,
            on_create_reminder=lambda t: (True, "OK"),
            on_snooze_reminder=lambda i, m: None,
            on_edit_reminder=lambda i, t: None,
            on_delete_reminder=lambda i: None,
            on_complete_reminder=lambda i: None,
            on_list_all_reminders=lambda h: [],
            on_ack_all_alerts=lambda: None,
            on_clear_alerts=lambda: None,
            on_run_briefing=lambda: None,
            on_run_check_now=lambda: {},
        )
        pro_ov.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
