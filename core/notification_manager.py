"""
core/notification_manager.py — Centralized Proactive Notification & Female TTS Engine.

Features:
  - Priority levels: INFO, LOW, WARNING, CRITICAL
  - Desktop notifications (via PyQt6 QSystemTrayIcon callback or OS fallback)
  - Female voice announcements completely independent of microphone input
  - Quiet hours (supports overnight ranges like 23:00 -> 07:00)
  - Duplicate notification prevention and configurable alert frequency
  - SQLite alert history via AlertHistoryStore
"""
from __future__ import annotations

import platform
import queue
import threading
from datetime import datetime, time as dtime
from typing import Callable, Optional

from core.alert_manager import AlertHistoryStore, AlertPriority, AlertRecord
from memory.config_manager import get_proactive_settings

_IS_WINDOWS = platform.system() == "Windows"


class FemaleTTSSpeaker:
    """
    Output-only female TTS engine running on a dedicated worker thread.
    Completely independent of microphone input and Gemini Live socket state,
    so SYRA can speak notifications or mute/unmute confirmations even when
    the microphone is muted or the Live session is offline.
    """

    _FEMALE_HINTS = ("zira", "heera", "hazel", "aria", "jenny", "sonia", "neerja", "female", "eva", "susan")

    def __init__(self, custom_speaker: Optional[Callable[[str], None]] = None):
        self._custom_speaker = custom_speaker
        self._queue: queue.Queue[Optional[str]] = queue.Queue(maxsize=32)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._speaking = False

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._worker,
                daemon=True,
                name="SyraFemaleTTSThread",
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        try:
            while not self._queue.empty():
                self._queue.get_nowait()
        except Exception:
            pass
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass

    def speak(self, text: str, interrupt_pending: bool = False) -> bool:
        clean = (text or "").strip()
        if not clean:
            return False
        self.start()
        if interrupt_pending:
            try:
                while True:
                    self._queue.get_nowait()
            except queue.Empty:
                pass
        try:
            self._queue.put_nowait(clean)
            return True
        except queue.Full:
            return False

    def _select_female_voice(self, spvoice) -> None:
        try:
            voices = spvoice.GetVoices()
            for i in range(voices.Count):
                v = voices.Item(i)
                desc = str(v.GetDescription() or "").lower()
                if any(h in desc for h in self._FEMALE_HINTS):
                    spvoice.Voice = v
                    return
                try:
                    gender = str(v.GetAttribute("Gender") or "").lower()
                    if gender == "female":
                        spvoice.Voice = v
                        return
                except Exception:
                    pass
        except Exception:
            pass

    def _speak_blocking(self, text: str) -> None:
        if self._custom_speaker is not None:
            self._custom_speaker(text)
            return

        if _IS_WINDOWS:
            try:
                import pythoncom
                import win32com.client
                pythoncom.CoInitialize()
                try:
                    sp = win32com.client.Dispatch("SAPI.SpVoice")
                    self._select_female_voice(sp)
                    sp.Rate = 1
                    sp.Volume = 100
                    sp.Speak(text)
                    return
                finally:
                    pythoncom.CoUninitialize()
            except Exception as e:
                print(f"[FemaleTTS] SAPI fallback error: {e}")

        # Fallback: try core.tts EdgeTTS if installed
        try:
            from core.tts import EdgeTTSEngine
            EdgeTTSEngine(voice="en-IN-NeerjaNeural").speak(text)
        except Exception as e:
            print(f"[FemaleTTS] Voice output unavailable: {e}")

    def _worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None or self._stop_event.is_set():
                break
            self._speaking = True
            try:
                self._speak_blocking(item)
            except Exception as e:
                print(f"[FemaleTTS] Error: {e}")
            finally:
                self._speaking = False


def parse_hhmm(value: str, fallback: dtime) -> dtime:
    try:
        parts = str(value or "").strip().split(":")
        h = max(0, min(23, int(parts[0])))
        m = max(0, min(59, int(parts[1]))) if len(parts) > 1 else 0
        return dtime(hour=h, minute=m)
    except Exception:
        return fallback


def is_quiet_hours(
    enabled: bool,
    start_hhmm: str,
    end_hhmm: str,
    now: Optional[datetime] = None,
) -> bool:
    """Check whether `now` falls within [start_hhmm, end_hhmm) including midnight wrap."""
    if not enabled:
        return False
    cur = (now or datetime.now()).time()
    start = parse_hhmm(start_hhmm, dtime(23, 0))
    end = parse_hhmm(end_hhmm, dtime(7, 0))
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end


class NotificationManager:
    """
    Centralized notification dispatcher for SYRA Proactive Intelligence.
    Handles priority filtering, quiet hours, duplicate prevention, desktop toasts,
    female voice announcements, live-session callbacks, and SQLite history.
    """

    def __init__(
        self,
        history_store: Optional[AlertHistoryStore] = None,
        tts_speaker: Optional[FemaleTTSSpeaker] = None,
        desktop_notifier: Optional[Callable[[str, str, str], None]] = None,
        live_speech_callback: Optional[Callable[[str], None]] = None,
        ui_callback: Optional[Callable[[AlertRecord], None]] = None,
        settings_provider: Optional[Callable[[], dict]] = None,
    ):
        self.history = history_store or AlertHistoryStore()
        self.tts = tts_speaker or FemaleTTSSpeaker()
        self._desktop_notifier = desktop_notifier
        self._live_speech_cb = live_speech_callback
        self._ui_cb = ui_callback
        self._settings_provider = settings_provider or get_proactive_settings
        self._lock = threading.RLock()

    def set_desktop_notifier(self, fn: Optional[Callable[[str, str, str], None]]) -> None:
        with self._lock:
            self._desktop_notifier = fn

    def set_live_speech_callback(self, fn: Optional[Callable[[str], None]]) -> None:
        with self._lock:
            self._live_speech_cb = fn

    def set_ui_callback(self, fn: Optional[Callable[[AlertRecord], None]]) -> None:
        with self._lock:
            self._ui_cb = fn

    def _get_settings(self) -> dict:
        try:
            return self._settings_provider()
        except Exception:
            return get_proactive_settings()

    def in_quiet_hours(self, now: Optional[datetime] = None) -> bool:
        cfg = self._get_settings()
        return is_quiet_hours(
            bool(cfg.get("quiet_hours_enabled", False)),
            str(cfg.get("quiet_hours_start", "23:00")),
            str(cfg.get("quiet_hours_end", "07:00")),
            now=now,
        )

    def _dispatch_desktop(self, title: str, message: str, priority: str) -> bool:
        with self._lock:
            cb = self._desktop_notifier
        if cb is not None:
            try:
                cb(title, message, priority)
                return True
            except Exception as e:
                print(f"[Notify] Desktop notifier callback failed: {e}")
        return False

    def notify(
        self,
        title: str,
        message: str,
        category: str = "system",
        priority: str | AlertPriority = AlertPriority.INFO,
        dedupe_key: str = "",
        cooldown_secs: Optional[float] = None,
        voice_text: Optional[str] = None,
        force_voice: bool = False,
        force_desktop: bool = False,
        bypass_monitoring_off: bool = False,
        now: Optional[datetime] = None,
    ) -> Optional[AlertRecord]:
        cfg = self._get_settings()
        prio = AlertPriority.parse(priority)

        if not bypass_monitoring_off and not cfg.get("monitoring_enabled", True):
            return None

        min_prio = AlertPriority.parse(cfg.get("min_priority", "LOW"))
        if prio < min_prio and not force_voice and not force_desktop:
            return None

        eff_cooldown = (
            float(cfg.get("alert_cooldown_secs", 300))
            if cooldown_secs is None
            else float(cooldown_secs)
        )
        if dedupe_key and self.history.is_duplicate(dedupe_key, eff_cooldown):
            return None

        quiet = self.in_quiet_hours(now=now)
        allow_critical = bool(cfg.get("quiet_hours_allow_critical", True))
        suppress_delivery = quiet and not (prio == AlertPriority.CRITICAL and allow_critical)

        want_desktop = (force_desktop or bool(cfg.get("desktop_notifications_enabled", True))) and not suppress_delivery
        want_voice = (force_voice or bool(cfg.get("voice_announcements_enabled", True))) and not suppress_delivery

        desktop_ok = self._dispatch_desktop(title, message, prio.name) if want_desktop else False

        spoken_ok = False
        if want_voice:
            speech = (voice_text or message).strip()
            if speech:
                spoken_ok = self.tts.speak(speech)

        rec = self.history.record_alert(
            category=category,
            priority=prio.name,
            title=title,
            message=message,
            dedupe_key=dedupe_key,
            spoken=spoken_ok,
            desktop_notified=desktop_ok,
            timestamp=(now.isoformat(timespec="seconds") if now else None),
        )

        with self._lock:
            ui_cb = self._ui_cb
        if ui_cb is not None:
            try:
                ui_cb(rec)
            except Exception as e:
                print(f"[Notify] UI callback failed: {e}")

        return rec

    def speak_feedback(self, text: str, interrupt_pending: bool = True) -> bool:
        """Speak immediate local female TTS feedback (e.g. mic mute/unmute)."""
        return self.tts.speak(text, interrupt_pending=interrupt_pending)

    def shutdown(self) -> None:
        self.tts.stop()
