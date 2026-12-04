"""
core/proactive_runtime.py — Shared runtime accessors for ProactiveIntelligenceEngine,
MicrophoneController, and GlobalHotkeyManager so auto-discovered actions/*.py tools
and UI overlays share the exact live instances managed by main.py.
"""
from __future__ import annotations

import threading
from typing import Optional

from core.global_hotkey_manager import GlobalHotkeyManager
from core.microphone_controller import MicrophoneController
from core.proactive_engine import ProactiveIntelligenceEngine

_lock = threading.Lock()
_engine: Optional[ProactiveIntelligenceEngine] = None
_mic_controller: Optional[MicrophoneController] = None
_hotkey_manager: Optional[GlobalHotkeyManager] = None


def register_proactive_engine(engine: ProactiveIntelligenceEngine) -> None:
    global _engine
    with _lock:
        _engine = engine


def get_proactive_engine(create_if_missing: bool = True) -> Optional[ProactiveIntelligenceEngine]:
    global _engine
    with _lock:
        if _engine is None and create_if_missing:
            _engine = ProactiveIntelligenceEngine()
            _engine.start()
        return _engine


def register_mic_controller(ctrl: MicrophoneController) -> None:
    global _mic_controller
    with _lock:
        _mic_controller = ctrl


def get_mic_controller() -> Optional[MicrophoneController]:
    with _lock:
        return _mic_controller


def register_hotkey_manager(mgr: GlobalHotkeyManager) -> None:
    global _hotkey_manager
    with _lock:
        _hotkey_manager = mgr


def get_hotkey_manager() -> Optional[GlobalHotkeyManager]:
    with _lock:
        return _hotkey_manager
