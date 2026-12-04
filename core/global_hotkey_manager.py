"""
core/global_hotkey_manager.py — OS-level Global Hotkey Manager for SYRA.

Uses the Windows RegisterHotKey / UnregisterHotKey Win32 API on a dedicated
message-loop thread so the shortcut works reliably whether SYRA is:
  - active / focused
  - minimized
  - running in the background / system tray
  - behind another application

Includes:
  - Default shortcut: CTRL + ALT + M
  - Shortcut parsing & normalization
  - Conflict detection (ERROR_HOTKEY_ALREADY_REGISTERED = 1409)
  - Duplicate hotkey registration prevention
  - Enable / disable & dynamic shortcut customization
"""
from __future__ import annotations

import ctypes
import platform
import queue
import threading
from ctypes import wintypes
from typing import Callable, Optional

_IS_WINDOWS = platform.system() == "Windows"

# Win32 constants
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_APP_RELOAD = 0x8001

ERROR_HOTKEY_ALREADY_REGISTERED = 1409

_SPECIAL_VK = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "pause": 0x13,
    "capslock": 0x14,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "plus": 0xBB,
    "minus": 0xBD,
    "comma": 0xBC,
    "period": 0xBE,
    "slash": 0xBF,
    "`": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
}
for _fn in range(1, 25):
    _SPECIAL_VK[f"f{_fn}"] = 0x6F + _fn


def parse_hotkey(combo: str) -> tuple[int, int, str]:
    """
    Parse a human-readable shortcut (e.g. 'ctrl+alt+m', 'CTRL + ALT + M')
    into (win32_modifiers, win32_vk, normalized_string).
    Raises ValueError if invalid or missing a primary key / modifier.
    """
    raw = (combo or "").strip().lower()
    if not raw:
        raise ValueError("Shortcut cannot be empty.")

    tokens = [t.strip() for t in raw.replace("+", " ").split() if t.strip()]
    mods = 0
    mod_names: list[str] = []
    key_tok: Optional[str] = None

    for tok in tokens:
        if tok in ("ctrl", "control"):
            if not (mods & MOD_CONTROL):
                mods |= MOD_CONTROL
                mod_names.append("ctrl")
        elif tok in ("alt", "menu"):
            if not (mods & MOD_ALT):
                mods |= MOD_ALT
                mod_names.append("alt")
        elif tok == "shift":
            if not (mods & MOD_SHIFT):
                mods |= MOD_SHIFT
                mod_names.append("shift")
        elif tok in ("win", "windows", "super", "meta", "cmd"):
            if not (mods & MOD_WIN):
                mods |= MOD_WIN
                mod_names.append("win")
        else:
            if key_tok is not None:
                raise ValueError(f"Multiple primary keys specified: '{key_tok}' and '{tok}'.")
            key_tok = tok

    if key_tok is None:
        raise ValueError("Shortcut must include a key (for example: ctrl+alt+m).")
    if mods == 0 and not key_tok.startswith("f"):
        raise ValueError("Global shortcut must include at least one modifier (Ctrl, Alt, Shift, or Win).")

    if len(key_tok) == 1 and ("a" <= key_tok <= "z" or "0" <= key_tok <= "9"):
        vk = ord(key_tok.upper())
    elif key_tok in _SPECIAL_VK:
        vk = _SPECIAL_VK[key_tok]
    else:
        raise ValueError(f"Unsupported key '{key_tok}'.")

    # Canonical order: ctrl+alt+shift+win+key
    ordered_mods = []
    if mods & MOD_CONTROL:
        ordered_mods.append("ctrl")
    if mods & MOD_ALT:
        ordered_mods.append("alt")
    if mods & MOD_SHIFT:
        ordered_mods.append("shift")
    if mods & MOD_WIN:
        ordered_mods.append("win")
    normalized = "+".join([*ordered_mods, key_tok])
    return mods, vk, normalized


def format_hotkey_display(combo: str) -> str:
    try:
        _, _, norm = parse_hotkey(combo)
        return " + ".join(p.upper() for p in norm.split("+"))
    except Exception:
        return (combo or "CTRL+ALT+M").upper()


class GlobalHotkeyManager:
    """
    Cross-application Windows global hotkey manager using RegisterHotKey.
    Thread-safe, prevents duplicate registrations, and surfaces conflict errors.
    """

    HOTKEY_ID = 0x5359  # 'SY'

    def __init__(
        self,
        on_trigger: Optional[Callable[[], None]] = None,
        default_hotkey: str = "ctrl+alt+m",
        enabled: bool = True,
    ):
        self._on_trigger = on_trigger
        self._lock = threading.RLock()
        self._hotkey_str = default_hotkey
        self._enabled = bool(enabled)

        self._registered_norm: Optional[str] = None
        self._last_error: str = ""
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._ready_event = threading.Event()
        self._cmd_queue: queue.Queue[tuple[str, object, threading.Event, list]] = queue.Queue()
        self._stop_requested = False

    @property
    def current_hotkey(self) -> str:
        with self._lock:
            return self._hotkey_str

    @property
    def current_hotkey_display(self) -> str:
        return format_hotkey_display(self.current_hotkey)

    @property
    def is_enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def is_registered(self) -> bool:
        with self._lock:
            return self._registered_norm is not None

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    def set_callback(self, cb: Optional[Callable[[], None]]) -> None:
        with self._lock:
            self._on_trigger = cb

    def start(self) -> tuple[bool, str]:
        """Start the Win32 message thread and register the configured hotkey if enabled."""
        if not _IS_WINDOWS:
            self._last_error = "Windows RegisterHotKey is only available on Windows."
            return False, self._last_error

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self.apply_hotkey(self._hotkey_str, self._enabled)
            self._stop_requested = False
            self._ready_event.clear()
            self._thread = threading.Thread(
                target=self._win32_loop,
                daemon=True,
                name="SyraGlobalHotkeyThread",
            )
            self._thread.start()

        self._ready_event.wait(timeout=3.0)
        return self.apply_hotkey(self._hotkey_str, self._enabled)

    def stop(self) -> None:
        with self._lock:
            self._stop_requested = True
            tid = self._thread_id
            t = self._thread
        if _IS_WINDOWS and tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=2.0)
        with self._lock:
            self._thread = None
            self._thread_id = None
            self._registered_norm = None

    def apply_hotkey(self, combo: str, enabled: bool = True) -> tuple[bool, str]:
        """
        Update the global shortcut and/or enabled flag.
        Prevents duplicate registration and rolls back cleanly if a conflict occurs.
        """
        try:
            mods, vk, norm = parse_hotkey(combo)
        except ValueError as e:
            with self._lock:
                self._last_error = str(e)
            return False, str(e)

        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._hotkey_str = norm
                self._enabled = bool(enabled)
                if not enabled:
                    self._registered_norm = None
                    self._last_error = ""
                    return True, "Global shortcut disabled."
                # Start thread automatically if caller calls apply_hotkey directly
                return self.start()

            if not enabled:
                res = self._send_thread_cmd("unregister", None)
                self._enabled = False
                self._hotkey_str = norm
                self._registered_norm = None
                self._last_error = ""
                return res

            # Prevent duplicate registration if already registered with exact same combo
            if self._enabled and self._registered_norm == norm:
                self._last_error = ""
                return True, f"Global shortcut {format_hotkey_display(norm)} active."

            ok, msg = self._send_thread_cmd("register", (mods, vk, norm))
            if ok:
                self._enabled = True
                self._hotkey_str = norm
                self._registered_norm = norm
                self._last_error = ""
                return True, msg
            else:
                self._last_error = msg
                return False, msg

    def set_enabled(self, enabled: bool) -> tuple[bool, str]:
        return self.apply_hotkey(self.current_hotkey, enabled=enabled)

    def _send_thread_cmd(self, action: str, payload: object) -> tuple[bool, str]:
        done = threading.Event()
        result_box: list = []
        self._cmd_queue.put((action, payload, done, result_box))
        tid = self._thread_id
        if _IS_WINDOWS and tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, WM_APP_RELOAD, 0, 0)
            except Exception:
                pass
        if not done.wait(timeout=3.0):
            return False, "Timed out updating global hotkey."
        return result_box[0] if result_box else (False, "Unknown hotkey error.")

    def _win32_loop(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        # Force creation of the thread message queue before signaling ready
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self._ready_event.set()

        registered = False
        active_spec: Optional[tuple[int, int, str]] = None

        def _process_commands() -> None:
            nonlocal registered, active_spec
            while True:
                try:
                    action, payload, done, result_box = self._cmd_queue.get_nowait()
                except queue.Empty:
                    break

                if action == "unregister":
                    if registered:
                        user32.UnregisterHotKey(None, self.HOTKEY_ID)
                        registered = False
                        active_spec = None
                    result_box.append((True, "Global shortcut disabled."))
                    done.set()

                elif action == "register":
                    mods, vk, norm = payload  # type: ignore[misc]
                    prev_spec = active_spec
                    if registered:
                        user32.UnregisterHotKey(None, self.HOTKEY_ID)
                        registered = False
                        active_spec = None

                    ctypes.set_last_error(0)
                    ok = bool(user32.RegisterHotKey(None, self.HOTKEY_ID, mods | MOD_NOREPEAT, vk))
                    if ok:
                        registered = True
                        active_spec = (mods, vk, norm)
                        result_box.append((True, f"Global shortcut {format_hotkey_display(norm)} registered."))
                    else:
                        err_code = ctypes.GetLastError()
                        disp = format_hotkey_display(norm)
                        if err_code == ERROR_HOTKEY_ALREADY_REGISTERED:
                            err_msg = f"Shortcut conflict: {disp} is already registered by another application."
                        elif err_code == 5:
                            err_msg = (
                                f"Permission denied registering {disp} (Win32 error 5). "
                                "Ensure SYRA runs in a standard desktop session."
                            )
                        else:
                            err_msg = f"Could not register shortcut {disp} (Win32 error {err_code})."
                        # Roll back to previous working hotkey if we had one
                        if prev_spec is not None:
                            p_mods, p_vk, p_norm = prev_spec
                            if user32.RegisterHotKey(None, self.HOTKEY_ID, p_mods | MOD_NOREPEAT, p_vk):
                                registered = True
                                active_spec = prev_spec
                        result_box.append((False, err_msg))
                    done.set()

        while not self._stop_requested:
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:  # 0 = WM_QUIT, -1 = error
                break
            if msg.message == WM_APP_RELOAD:
                _process_commands()
            elif msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                cb = self._on_trigger
                if cb is not None:
                    try:
                        threading.Thread(
                            target=cb,
                            daemon=True,
                            name="SyraHotkeyDispatch",
                        ).start()
                    except Exception as e:
                        print(f"[GlobalHotkey] Callback error: {e}")
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if registered:
            try:
                user32.UnregisterHotKey(None, self.HOTKEY_ID)
            except Exception:
                pass
