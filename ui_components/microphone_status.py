"""
ui_components/microphone_status.py — Visual Microphone Status Indicator & Control Overlay.

Provides:
  - MicrophoneStatusBadge: Compact HUD indicator showing:
      * MIC ACTIVE: green microphone icon + "MIC ON"
      * MIC MUTED : red crossed microphone icon + "MIC MUTED"
  - MicrophoneControlOverlay: Futuristic HUD overlay for:
      * Live MIC ON / MIC MUTED status & toggle
      * Current global shortcut display (default CTRL + ALT + M)
      * Shortcut customization + key recorder
      * Enable/disable global shortcut toggle
      * Voice feedback toggle + conflict/registration status display
"""
from __future__ import annotations

from typing import Callable, Optional

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from core.global_hotkey_manager import format_hotkey_display, parse_hotkey


def _mono(size: int, bold: bool = False) -> QFont:
    f = QFont("Consolas", size)
    f.setBold(bold)
    return f


def _palette() -> dict[str, str]:
    try:
        from ui import C
        return {
            "BG": C.BG, "PANEL": C.PANEL, "PANEL2": C.PANEL2, "CARD": C.CARD,
            "CARD_HI": C.CARD_HI, "BORDER": C.BORDER, "BORDER_B": C.BORDER_B,
            "PRI": C.PRI, "PRI_DIM": C.PRI_DIM, "PRI_GHO": C.PRI_GHO,
            "ACC2": C.ACC2, "GREEN": C.GREEN, "GREEN_D": C.GREEN_D,
            "RED": C.RED, "MUTED_C": C.MUTED_C, "TEXT": C.TEXT,
            "TEXT_DIM": C.TEXT_DIM, "TEXT_MED": C.TEXT_MED,
            "WHITE": C.WHITE, "DARK": C.DARK,
        }
    except Exception:
        return {
            "BG": "#080512", "PANEL": "#0e0920", "PANEL2": "#140e2c", "CARD": "#181135",
            "CARD_HI": "#24194c", "BORDER": "#2d1b54", "BORDER_B": "#522b96",
            "PRI": "#ff2a85", "PRI_DIM": "#b81b5c", "PRI_GHO": "#33081a",
            "ACC2": "#00f0ff", "GREEN": "#00ffaa", "GREEN_D": "#00b372",
            "RED": "#ff3366", "MUTED_C": "#ff4477", "TEXT": "#fce7f3",
            "TEXT_DIM": "#866d9e", "TEXT_MED": "#be9ddb", "WHITE": "#fff0f8",
            "DARK": "#06040d",
        }


class _MicIconWidget(QWidget):
    """Crisp vector microphone icon: green when active, red crossed when muted."""

    def __init__(self, size: int = 24, parent=None):
        super().__init__(parent)
        self._muted = False
        self.setFixedSize(size, size)

    def set_muted(self, muted: bool) -> None:
        if self._muted != bool(muted):
            self._muted = bool(muted)
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = _palette()
        col = QColor(pal["RED"] if self._muted else pal["GREEN"])
        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0

        p.setPen(QPen(col, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(QBrush(col))
        cap = QRectF(cx - 3.2, cy - 8.5, 6.4, 10.5)
        p.drawRoundedRect(cap, 3.2, 3.2)

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(cx - 6.2, cy - 5.0, 12.4, 11.5), 180 * 16, 180 * 16)
        p.drawLine(QPointF(cx, cy + 6.5), QPointF(cx, cy + 9.5))
        p.drawLine(QPointF(cx - 4.0, cy + 9.5), QPointF(cx + 4.0, cy + 9.5))

        if self._muted:
            slash_col = QColor(pal["RED"])
            p.setPen(QPen(slash_col, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(4.0, h - 4.0), QPointF(w - 4.0, 4.0))
        p.end()


class MicrophoneStatusBadge(QFrame):
    """
    Visible microphone privacy status badge:
      - MIC ACTIVE: Green microphone icon + "MIC ON"
      - MIC MUTED : Red crossed microphone icon + "MIC MUTED"
    """

    clicked = pyqtSignal()

    def __init__(self, parent=None, show_shortcut: bool = True):
        super().__init__(parent)
        self._muted = False
        self._shortcut_txt = "CTRL + ALT + M"
        self._show_shortcut = show_shortcut
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(34)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(8)

        self._icon = _MicIconWidget(22, self)
        lay.addWidget(self._icon)

        self._status_lbl = QLabel("MIC ON")
        self._status_lbl.setFont(_mono(9, True))
        lay.addWidget(self._status_lbl)

        self._sc_lbl = QLabel(f"[{self._shortcut_txt}]")
        self._sc_lbl.setFont(_mono(7, False))
        if not show_shortcut:
            self._sc_lbl.hide()
        lay.addStretch()
        lay.addWidget(self._sc_lbl)

        self._apply_style()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(e)

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self._icon.set_muted(self._muted)
        self._status_lbl.setText("MIC MUTED" if self._muted else "MIC ON")
        self._apply_style()

    def set_shortcut_text(self, text: str, enabled: bool = True) -> None:
        self._shortcut_txt = text
        if enabled:
            self._sc_lbl.setText(f"[{text}]")
        else:
            self._sc_lbl.setText("[HOTKEY OFF]")
        self._apply_style()

    def _apply_style(self) -> None:
        pal = _palette()
        if self._muted:
            fg = pal["RED"]
            bg = "#1c040c"
            border = pal["RED"]
        else:
            fg = pal["GREEN"]
            bg = "#021810"
            border = pal["GREEN_D"]
        self.setStyleSheet(f"""
            MicrophoneStatusBadge {{
                background: {bg};
                border: 1px solid {border};
                border-radius: 5px;
            }}
        """)
        self._status_lbl.setStyleSheet(f"color: {fg}; background: transparent;")
        self._sc_lbl.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent;")


class _ShortcutRecorderEdit(QLineEdit):
    """Line edit that captures key combos when recording mode is active."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._recording = False

    def set_recording(self, active: bool) -> None:
        self._recording = bool(active)
        if active:
            self.setReadOnly(True)
            self.setPlaceholderText("Press desired shortcut (e.g. Ctrl+Alt+M)...")
            self.setFocus()
        else:
            self.setReadOnly(False)

    def keyPressEvent(self, e):
        if not self._recording:
            super().keyPressEvent(e)
            return

        key = e.key()
        if key in (
            Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt,
            Qt.Key.Key_Meta, Qt.Key.Key_AltGr,
        ):
            return

        parts: list[str] = []
        mods = e.modifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            parts.append("ctrl")
        if mods & Qt.KeyboardModifier.AltModifier:
            parts.append("alt")
        if mods & Qt.KeyboardModifier.ShiftModifier:
            parts.append("shift")
        if mods & Qt.KeyboardModifier.MetaModifier:
            parts.append("win")

        if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            parts.append(chr(key).lower())
        elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
            parts.append(chr(key))
        elif Qt.Key.Key_F1 <= key <= Qt.Key.Key_F24:
            parts.append(f"f{key - Qt.Key.Key_F1 + 1}")
        else:
            txt = (e.text() or "").strip().lower()
            if txt:
                parts.append(txt)

        if parts:
            self.setText("+".join(parts))
        self.set_recording(False)


class MicrophoneControlOverlay(QWidget):
    """Futuristic HUD overlay for Microphone Privacy & Global Shortcut settings."""

    closed = pyqtSignal()
    _OW = 500

    def __init__(
        self,
        get_state_fn: Callable[[], dict],
        on_toggle_mute: Callable[[], None],
        on_apply_hotkey: Callable[[str, bool, bool], tuple[bool, str]],
        parent=None,
    ):
        super().__init__(parent)
        self._get_state = get_state_fn
        self._on_toggle_mute = on_toggle_mute
        self._on_apply_hotkey = on_apply_hotkey

        pal = _palette()
        self.setObjectName("MicControlOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            QWidget#MicControlOverlay {{
                background: {pal['PANEL']};
                border: 1.5px solid {pal['PRI']};
                border-radius: 8px;
            }}
        """)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("MICROPHONE CONTROL")
        title.setFont(_mono(11, True))
        title.setStyleSheet(f"color: {pal['PRI']}; background: transparent;")
        hdr.addWidget(title)
        hdr.addStretch()

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(26, 26)
        close_btn.setFont(_mono(10, True))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {pal['TEXT_DIM']};
                border: 1px solid {pal['BORDER']}; border-radius: 4px;
            }}
            QPushButton:hover {{ color: {pal['RED']}; border-color: {pal['RED']}; }}
        """)
        close_btn.clicked.connect(self.close)
        hdr.addWidget(close_btn)
        lay.addLayout(hdr)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {pal['BORDER']}; border: none;")
        lay.addWidget(sep)

        # Live Status Badge + Toggle
        self._badge = MicrophoneStatusBadge(self, show_shortcut=True)
        self._badge.clicked.connect(self._handle_toggle_mute)
        lay.addWidget(self._badge)

        toggle_btn = QPushButton("TOGGLE MICROPHONE MUTE / UNMUTE")
        toggle_btn.setFixedHeight(32)
        toggle_btn.setFont(_mono(8, True))
        toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background: {pal['CARD']}; color: {pal['ACC2']};
                border: 1px solid {pal['ACC2']}; border-radius: 4px;
            }}
            QPushButton:hover {{ background: {pal['CARD_HI']}; }}
        """)
        toggle_btn.clicked.connect(self._handle_toggle_mute)
        lay.addWidget(toggle_btn)

        # Current Shortcut Readout
        info_card = QFrame()
        info_card.setStyleSheet(f"""
            QFrame {{
                background: {pal['DARK']};
                border: 1px solid {pal['BORDER']};
                border-radius: 5px;
            }}
        """)
        ic_lay = QVBoxLayout(info_card)
        ic_lay.setContentsMargins(10, 8, 10, 8)
        ic_lay.setSpacing(6)

        row_cur = QHBoxLayout()
        lbl_cur = QLabel("ACTIVE SHORTCUT:")
        lbl_cur.setFont(_mono(8, True))
        lbl_cur.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent; border: none;")
        row_cur.addWidget(lbl_cur)
        row_cur.addStretch()
        self._cur_sc_lbl = QLabel("CTRL + ALT + M")
        self._cur_sc_lbl.setFont(_mono(9, True))
        self._cur_sc_lbl.setStyleSheet(f"color: {pal['ACC2']}; background: transparent; border: none;")
        row_cur.addWidget(self._cur_sc_lbl)
        ic_lay.addLayout(row_cur)

        # Enable/Disable Global Shortcut & Voice Feedback toggles
        row_togs = QHBoxLayout()
        self._enable_btn = QPushButton("GLOBAL SHORTCUT: ON")
        self._enable_btn.setFixedHeight(28)
        self._enable_btn.setFont(_mono(8, True))
        self._enable_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._enable_btn.clicked.connect(self._flip_hotkey_enabled)
        row_togs.addWidget(self._enable_btn, 1)

        self._voice_btn = QPushButton("VOICE FEEDBACK: ON")
        self._voice_btn.setFixedHeight(28)
        self._voice_btn.setFont(_mono(8, True))
        self._voice_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._voice_btn.clicked.connect(self._flip_voice_feedback)
        row_togs.addWidget(self._voice_btn, 1)
        ic_lay.addLayout(row_togs)

        # Customize shortcut
        lbl_cust = QLabel("CUSTOMIZE SHORTCUT (e.g. ctrl+alt+m):")
        lbl_cust.setFont(_mono(8, True))
        lbl_cust.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent; border: none;")
        ic_lay.addWidget(lbl_cust)

        edit_row = QHBoxLayout()
        self._sc_input = _ShortcutRecorderEdit()
        self._sc_input.setFont(_mono(9, True))
        self._sc_input.setFixedHeight(30)
        self._sc_input.setStyleSheet(f"""
            QLineEdit {{
                background: {pal['CARD']}; color: {pal['WHITE']};
                border: 1px solid {pal['BORDER_B']}; border-radius: 4px; padding: 0 8px;
            }}
            QLineEdit:focus {{ border-color: {pal['PRI']}; }}
        """)
        edit_row.addWidget(self._sc_input, 1)

        rec_btn = QPushButton("CAPTURE")
        rec_btn.setFixedHeight(30)
        rec_btn.setFont(_mono(8, True))
        rec_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        rec_btn.setStyleSheet(f"""
            QPushButton {{
                background: {pal['PANEL2']}; color: {pal['TEXT']};
                border: 1px solid {pal['BORDER_B']}; border-radius: 4px; padding: 0 10px;
            }}
            QPushButton:hover {{ border-color: {pal['ACC2']}; color: {pal['ACC2']}; }}
        """)
        rec_btn.clicked.connect(lambda: self._sc_input.set_recording(True))
        edit_row.addWidget(rec_btn)
        ic_lay.addLayout(edit_row)

        btn_row = QHBoxLayout()
        apply_btn = QPushButton("APPLY SHORTCUT")
        apply_btn.setFixedHeight(30)
        apply_btn.setFont(_mono(8, True))
        apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_btn.setStyleSheet(f"""
            QPushButton {{
                background: {pal['PRI_GHO']}; color: {pal['PRI']};
                border: 1px solid {pal['PRI']}; border-radius: 4px;
            }}
            QPushButton:hover {{ background: {pal['PRI']}; color: {pal['WHITE']}; }}
        """)
        apply_btn.clicked.connect(self._apply_custom_shortcut)
        btn_row.addWidget(apply_btn, 1)

        reset_btn = QPushButton("RESET CTRL+ALT+M")
        reset_btn.setFixedHeight(30)
        reset_btn.setFont(_mono(8, True))
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {pal['TEXT_MED']};
                border: 1px solid {pal['BORDER']}; border-radius: 4px; padding: 0 10px;
            }}
            QPushButton:hover {{ color: {pal['WHITE']}; border-color: {pal['BORDER_B']}; }}
        """)
        reset_btn.clicked.connect(self._reset_default)
        btn_row.addWidget(reset_btn)
        ic_lay.addLayout(btn_row)

        self._status_msg = QLabel("")
        self._status_msg.setFont(_mono(8))
        self._status_msg.setWordWrap(True)
        self._status_msg.setStyleSheet(f"color: {pal['TEXT_DIM']}; background: transparent; border: none;")
        ic_lay.addWidget(self._status_msg)

        lay.addWidget(info_card)

        priv = QLabel(
            "Privacy Guarantee: When MIC MUTED is active, SYRA stops its own audio "
            "capture, drains pending input buffers, and disables wake-word detection "
            "without altering your Windows system microphone for other apps."
        )
        priv.setFont(_mono(7))
        priv.setWordWrap(True)
        priv.setStyleSheet(f"color: {pal['TEXT_DIM']}; background: transparent;")
        lay.addWidget(priv)

        self._hotkey_enabled = True
        self._voice_feedback = True
        self.refresh_state()

    def _style_toggle(self, btn: QPushButton, on_text: str, off_text: str, state: bool) -> None:
        pal = _palette()
        btn.setText(on_text if state else off_text)
        if state:
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a0e; color: {pal['GREEN']};
                    border: 1px solid {pal['GREEN_D']}; border-radius: 4px;
                }}
            """)
        else:
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {pal['TEXT_DIM']};
                    border: 1px solid {pal['BORDER']}; border-radius: 4px;
                }}
            """)

    def refresh_state(self) -> None:
        st = self._get_state()
        muted = bool(st.get("muted", False))
        hk = str(st.get("hotkey", "ctrl+alt+m"))
        self._hotkey_enabled = bool(st.get("hotkey_enabled", True))
        self._voice_feedback = bool(st.get("voice_feedback", True))
        disp = format_hotkey_display(hk)
        err = str(st.get("last_error", "") or "")
        reg = bool(st.get("registered", False))

        self._badge.set_muted(muted)
        self._badge.set_shortcut_text(disp, self._hotkey_enabled)
        self._cur_sc_lbl.setText(disp)
        if not self._sc_input.hasFocus():
            self._sc_input.setText(hk)

        self._style_toggle(self._enable_btn, "GLOBAL SHORTCUT: ON", "GLOBAL SHORTCUT: OFF", self._hotkey_enabled)
        self._style_toggle(self._voice_btn, "VOICE FEEDBACK: ON", "VOICE FEEDBACK: OFF", self._voice_feedback)

        pal = _palette()
        if err:
            self._status_msg.setText(f"⚠ {err}")
            self._status_msg.setStyleSheet(f"color: {pal['RED']}; background: transparent; border: none;")
        elif not self._hotkey_enabled:
            self._status_msg.setText("Global shortcut is disabled.")
            self._status_msg.setStyleSheet(f"color: {pal['TEXT_DIM']}; background: transparent; border: none;")
        elif reg:
            self._status_msg.setText(f"✓ Registered globally ({disp}) — works even when minimized or in other apps.")
            self._status_msg.setStyleSheet(f"color: {pal['GREEN']}; background: transparent; border: none;")

    def _handle_toggle_mute(self) -> None:
        self._on_toggle_mute()
        self.refresh_state()

    def _flip_hotkey_enabled(self) -> None:
        self._hotkey_enabled = not self._hotkey_enabled
        ok, msg = self._on_apply_hotkey(self._sc_input.text().strip() or "ctrl+alt+m", self._hotkey_enabled, self._voice_feedback)
        self._show_result(ok, msg)
        self.refresh_state()

    def _flip_voice_feedback(self) -> None:
        self._voice_feedback = not self._voice_feedback
        ok, msg = self._on_apply_hotkey(self._sc_input.text().strip() or "ctrl+alt+m", self._hotkey_enabled, self._voice_feedback)
        self._show_result(ok, msg)
        self.refresh_state()

    def _apply_custom_shortcut(self) -> None:
        combo = self._sc_input.text().strip()
        try:
            _, _, norm = parse_hotkey(combo)
        except ValueError as e:
            self._show_result(False, str(e))
            return
        ok, msg = self._on_apply_hotkey(norm, self._hotkey_enabled, self._voice_feedback)
        self._show_result(ok, msg)
        self.refresh_state()

    def _reset_default(self) -> None:
        self._sc_input.setText("ctrl+alt+m")
        self._hotkey_enabled = True
        ok, msg = self._on_apply_hotkey("ctrl+alt+m", True, self._voice_feedback)
        self._show_result(ok, msg)
        self.refresh_state()

    def _show_result(self, ok: bool, msg: str) -> None:
        pal = _palette()
        col = pal["GREEN"] if ok else pal["RED"]
        self._status_msg.setText(("✓ " if ok else "⚠ ") + msg)
        self._status_msg.setStyleSheet(f"color: {col}; background: transparent; border: none;")

    def closeEvent(self, e):
        self.closed.emit()
        super().closeEvent(e)
