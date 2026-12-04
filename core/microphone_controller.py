"""
core/microphone_controller.py — SYRA Microphone Privacy Controller.

Provides a single thread-safe privacy gate for SYRA's own audio input pipeline
without touching the Windows system-wide microphone device:

WHEN MUTED:
  - Immediately stops SYRA's microphone audio capture
  - Stops sending microphone audio frames to the AI model
  - Disables voice command recognition and wake-word detection
  - Clears pending audio input buffers
  - Sets state to MIC MUTED
  - Speaks "Sir, microphone muted." via independent female TTS

WHEN UNMUTED:
  - Safely restarts SYRA's audio input pipeline
  - Restores voice recognition and wake-word detection (if enabled)
  - Sets state to MIC ACTIVE
  - Speaks "Sir, microphone activated." via independent female TTS
"""
from __future__ import annotations

import threading
from typing import Callable, Optional


MIC_ACTIVE = "MIC ACTIVE"
MIC_MUTED = "MIC MUTED"


class MicrophoneController:
    """Thread-safe controller governing SYRA's microphone privacy state."""

    def __init__(
        self,
        speak_feedback_fn: Optional[Callable[[str], None]] = None,
        voice_feedback_enabled: bool = True,
    ):
        self._lock = threading.RLock()
        self._muted: bool = False
        self._voice_feedback_enabled: bool = bool(voice_feedback_enabled)
        self._speak_feedback_fn = speak_feedback_fn

        self._stop_capture_hooks: list[Callable[[], None]] = []
        self._start_capture_hooks: list[Callable[[], None]] = []
        self._clear_buffer_hooks: list[Callable[[], None]] = []
        self._wake_control_hooks: list[Callable[[bool], None]] = []
        self._state_listeners: list[Callable[[bool], None]] = []

    @property
    def is_muted(self) -> bool:
        with self._lock:
            return self._muted

    @property
    def state_text(self) -> str:
        return MIC_MUTED if self.is_muted else MIC_ACTIVE

    def should_accept_audio(self) -> bool:
        """Hard privacy gate: False whenever muted."""
        return not self._muted

    def should_run_wake_word(self) -> bool:
        """Hard privacy gate: wake-word detection MUST remain disabled while muted."""
        return not self._muted

    def set_voice_feedback_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._voice_feedback_enabled = bool(enabled)

    def set_speak_feedback_fn(self, fn: Optional[Callable[[str], None]]) -> None:
        with self._lock:
            self._speak_feedback_fn = fn

    def register_capture_hooks(
        self,
        on_stop: Optional[Callable[[], None]] = None,
        on_start: Optional[Callable[[], None]] = None,
        on_clear_buffers: Optional[Callable[[], None]] = None,
        on_wake_control: Optional[Callable[[bool], None]] = None,
    ) -> None:
        with self._lock:
            if on_stop and on_stop not in self._stop_capture_hooks:
                self._stop_capture_hooks.append(on_stop)
            if on_start and on_start not in self._start_capture_hooks:
                self._start_capture_hooks.append(on_start)
            if on_clear_buffers and on_clear_buffers not in self._clear_buffer_hooks:
                self._clear_buffer_hooks.append(on_clear_buffers)
            if on_wake_control and on_wake_control not in self._wake_control_hooks:
                self._wake_control_hooks.append(on_wake_control)

    def add_state_listener(self, cb: Callable[[bool], None]) -> None:
        with self._lock:
            if cb not in self._state_listeners:
                self._state_listeners.append(cb)

    def _run_hooks(self, hooks: list[Callable], *args) -> None:
        for fn in hooks:
            try:
                fn(*args)
            except Exception as e:
                print(f"[MicController] Hook error ({getattr(fn, '__name__', fn)}): {e}")

    def mute(self, announce: bool = True) -> bool:
        """Transition to MIC MUTED. Returns True if state changed."""
        with self._lock:
            if self._muted:
                return False
            self._muted = True
            stop_hooks = list(self._stop_capture_hooks)
            clear_hooks = list(self._clear_buffer_hooks)
            wake_hooks = list(self._wake_control_hooks)
            listeners = list(self._state_listeners)
            speak_fn = self._speak_feedback_fn
            want_voice = announce and self._voice_feedback_enabled

        # Execute hard privacy steps outside lock to avoid deadlocks with audio/Qt threads
        self._run_hooks(wake_hooks, False)
        self._run_hooks(stop_hooks)
        self._run_hooks(clear_hooks)
        self._run_hooks(listeners, True)

        if want_voice and speak_fn is not None:
            try:
                speak_fn("Sir, microphone muted.")
            except Exception as e:
                print(f"[MicController] TTS mute feedback error: {e}")
        return True

    def unmute(self, announce: bool = True) -> bool:
        """Transition to MIC ACTIVE. Returns True if state changed."""
        with self._lock:
            if not self._muted:
                return False
            self._muted = False
            clear_hooks = list(self._clear_buffer_hooks)
            start_hooks = list(self._start_capture_hooks)
            wake_hooks = list(self._wake_control_hooks)
            listeners = list(self._state_listeners)
            speak_fn = self._speak_feedback_fn
            want_voice = announce and self._voice_feedback_enabled

        self._run_hooks(clear_hooks)
        self._run_hooks(start_hooks)
        self._run_hooks(wake_hooks, True)
        self._run_hooks(listeners, False)

        if want_voice and speak_fn is not None:
            try:
                speak_fn("Sir, microphone activated.")
            except Exception as e:
                print(f"[MicController] TTS unmute feedback error: {e}")
        return True

    def set_muted(self, muted: bool, announce: bool = True) -> bool:
        return self.mute(announce=announce) if muted else self.unmute(announce=announce)

    def toggle(self, announce: bool = True) -> bool:
        """Toggle mute state. Returns the new `is_muted` boolean."""
        with self._lock:
            target = not self._muted
        self.set_muted(target, announce=announce)
        return target
