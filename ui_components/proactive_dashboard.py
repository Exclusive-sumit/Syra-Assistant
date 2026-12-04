"""
ui_components/proactive_dashboard.py — PROACTIVE INTELLIGENCE Dashboard UI for SYRA.

Includes:
  - ProactiveStatusPill: Compact live readout widget for the HUD right rail.
  - ProactiveIntelligenceOverlay: Full tabbed dashboard for:
      1. Status & Daily Briefing (monitoring toggle, battery, CPU/RAM/Disk/Temp, internet)
      2. Reminders (natural-language add, upcoming list, snooze/edit/delete/complete, history)
      3. Notification History (filterable by priority, acknowledge/clear)
      4. Alert Settings & Quiet Hours (thresholds, alert frequency, voice/desktop prefs, quiet hours)
"""
from __future__ import annotations

from typing import Callable, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QPushButton, QScrollArea, QSpinBox, QTabWidget,
    QVBoxLayout, QWidget,
)

from ui_components.microphone_status import _mono, _palette


class ProactiveStatusPill(QFrame):
    """Compact live status widget shown in the HUD right rail."""

    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        pal = _palette()
        self.setStyleSheet(f"""
            ProactiveStatusPill {{
                background: {pal['PANEL']};
                border: 1px solid {pal['BORDER_B']};
                border-radius: 5px;
            }}
            ProactiveStatusPill:hover {{
                border-color: {pal['PRI']};
                background: {pal['PANEL2']};
            }}
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(3)

        top = QHBoxLayout()
        top.setSpacing(6)
        self._title = QLabel("PROACTIVE INTELLIGENCE")
        self._title.setFont(_mono(8, True))
        self._title.setStyleSheet(f"color: {pal['PRI']}; background: transparent; border: none;")
        top.addWidget(self._title)
        top.addStretch()

        self._mon_lbl = QLabel("● ACTIVE")
        self._mon_lbl.setFont(_mono(7, True))
        self._mon_lbl.setStyleSheet(f"color: {pal['GREEN']}; background: transparent; border: none;")
        top.addWidget(self._mon_lbl)
        lay.addLayout(top)

        self._detail_lbl = QLabel("BAT: --  |  NET: --  |  REMINDERS: 0")
        self._detail_lbl.setFont(_mono(7))
        self._detail_lbl.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent; border: none;")
        lay.addWidget(self._detail_lbl)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(e)

    def update_state(self, state: dict) -> None:
        pal = _palette()
        mon_on = bool(state.get("monitoring_enabled", True))
        quiet = bool(state.get("quiet_hours_active", False))
        if not mon_on:
            self._mon_lbl.setText("○ OFF")
            self._mon_lbl.setStyleSheet(f"color: {pal['TEXT_DIM']}; background: transparent; border: none;")
        elif quiet:
            self._mon_lbl.setText("☾ QUIET")
            self._mon_lbl.setStyleSheet(f"color: {pal['ACC2']}; background: transparent; border: none;")
        else:
            self._mon_lbl.setText("● ACTIVE")
            self._mon_lbl.setStyleSheet(f"color: {pal['GREEN']}; background: transparent; border: none;")

        batt = state.get("battery") or {}
        if batt.get("available") and batt.get("percent") is not None:
            plug = "⚡" if batt.get("plugged") else ""
            bat_str = f"{plug}{batt['percent']:.0f}%"
        else:
            bat_str = "AC"

        health = state.get("health") or {}
        net_str = "ONLINE" if health.get("internet_connected", True) else "OFFLINE"
        rem_cnt = len(state.get("reminders") or [])
        self._detail_lbl.setText(f"BAT: {bat_str}  |  NET: {net_str}  |  REMINDERS: {rem_cnt}")


class ProactiveIntelligenceOverlay(QWidget):
    """Full PROACTIVE INTELLIGENCE dashboard overlay."""

    closed = pyqtSignal()
    _OW = 760
    _OH = 580

    def __init__(
        self,
        get_state_fn: Callable[[], dict],
        on_update_settings: Callable[[dict], dict],
        on_create_reminder: Callable[[str], tuple[bool, str]],
        on_snooze_reminder: Callable[[int, int], None],
        on_edit_reminder: Callable[[int, str], None],
        on_delete_reminder: Callable[[int], None],
        on_complete_reminder: Callable[[int], None],
        on_list_all_reminders: Callable[[bool], list[dict]],
        on_ack_all_alerts: Callable[[], None],
        on_clear_alerts: Callable[[], None],
        on_run_briefing: Callable[[], None],
        on_run_check_now: Callable[[], dict],
        parent=None,
    ):
        super().__init__(parent)
        self._get_state = get_state_fn
        self._on_update_settings = on_update_settings
        self._on_create_reminder = on_create_reminder
        self._on_snooze = on_snooze_reminder
        self._on_edit = on_edit_reminder
        self._on_delete = on_delete_reminder
        self._on_complete = on_complete_reminder
        self._on_list_reminders = on_list_all_reminders
        self._on_ack_all = on_ack_all_alerts
        self._on_clear_alerts = on_clear_alerts
        self._on_run_briefing = on_run_briefing
        self._on_run_check_now = on_run_check_now

        pal = _palette()
        self.setObjectName("ProactiveOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            QWidget#ProactiveOverlay {{
                background: {pal['PANEL']};
                border: 1.5px solid {pal['PRI']};
                border-radius: 8px;
            }}
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("PROACTIVE INTELLIGENCE")
        title.setFont(_mono(11, True))
        title.setStyleSheet(f"color: {pal['PRI']}; background: transparent;")
        hdr.addWidget(title)
        hdr.addStretch()

        self._master_btn = QPushButton("MONITORING: ON")
        self._master_btn.setFixedHeight(26)
        self._master_btn.setFont(_mono(8, True))
        self._master_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._master_btn.clicked.connect(self._toggle_master_monitoring)
        hdr.addWidget(self._master_btn)

        brief_btn = QPushButton("☀ DAILY BRIEFING")
        brief_btn.setFixedHeight(26)
        brief_btn.setFont(_mono(8, True))
        brief_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        brief_btn.setStyleSheet(f"""
            QPushButton {{
                background: {pal['CARD']}; color: {pal['ACC2']};
                border: 1px solid {pal['ACC2']}; border-radius: 4px; padding: 0 10px;
            }}
            QPushButton:hover {{ background: {pal['CARD_HI']}; }}
        """)
        brief_btn.clicked.connect(self._trigger_briefing)
        hdr.addWidget(brief_btn)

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
        root.addLayout(hdr)

        # Tabs
        self._tabs = QTabWidget()
        self._tabs.setFont(_mono(8, True))
        self._tabs.setStyleSheet(f"""
            QTabWidget::pane {{
                border: 1px solid {pal['BORDER']};
                background: {pal['DARK']};
                border-radius: 4px;
            }}
            QTabBar::tab {{
                background: {pal['PANEL2']};
                color: {pal['TEXT_MED']};
                border: 1px solid {pal['BORDER']};
                padding: 6px 14px;
                margin-right: 2px;
                border-top-left-radius: 4px;
                border-top-right-radius: 4px;
            }}
            QTabBar::tab:selected {{
                background: {pal['CARD']};
                color: {pal['PRI']};
                border-color: {pal['PRI']};
            }}
        """)

        self._tabs.addTab(self._build_status_tab(), "SYSTEM HEALTH")
        self._tabs.addTab(self._build_reminders_tab(), "REMINDERS")
        self._tabs.addTab(self._build_alerts_tab(), "NOTIFICATION HISTORY")
        self._tabs.addTab(self._build_settings_tab(), "SETTINGS & QUIET HOURS")
        root.addWidget(self._tabs, 1)

        self.refresh(self._get_state())

    def _card(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        pal = _palette()
        f = QFrame()
        f.setStyleSheet(f"""
            QFrame {{
                background: {pal['PANEL']};
                border: 1px solid {pal['BORDER']};
                border-radius: 5px;
            }}
        """)
        lay = QVBoxLayout(f)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)
        lbl = QLabel(title)
        lbl.setFont(_mono(8, True))
        lbl.setStyleSheet(f"color: {pal['ACC2']}; background: transparent; border: none;")
        lay.addWidget(lbl)
        return f, lay

    # ── Tab 1: System Health & Status ────────────────────────────────────────

    def _build_status_tab(self) -> QWidget:
        pal = _palette()
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        grid = QGridLayout()
        grid.setSpacing(10)

        c_bat, l_bat = self._card("BATTERY STATUS")
        self._bat_val = QLabel("--")
        self._bat_val.setFont(_mono(13, True))
        self._bat_val.setStyleSheet(f"color: {pal['GREEN']}; background: transparent; border: none;")
        self._bat_sub = QLabel("Checking...")
        self._bat_sub.setFont(_mono(8))
        self._bat_sub.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent; border: none;")
        l_bat.addWidget(self._bat_val)
        l_bat.addWidget(self._bat_sub)
        grid.addWidget(c_bat, 0, 0)

        c_cpu, l_cpu = self._card("CPU & TEMPERATURE")
        self._cpu_val = QLabel("--")
        self._cpu_val.setFont(_mono(13, True))
        self._cpu_val.setStyleSheet(f"color: {pal['PRI']}; background: transparent; border: none;")
        self._cpu_sub = QLabel("TEMP: --")
        self._cpu_sub.setFont(_mono(8))
        self._cpu_sub.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent; border: none;")
        l_cpu.addWidget(self._cpu_val)
        l_cpu.addWidget(self._cpu_sub)
        grid.addWidget(c_cpu, 0, 1)

        c_ram, l_ram = self._card("MEMORY & STORAGE")
        self._ram_val = QLabel("--")
        self._ram_val.setFont(_mono(13, True))
        self._ram_val.setStyleSheet(f"color: {pal['ACC2']}; background: transparent; border: none;")
        self._disk_sub = QLabel("DISK: --")
        self._disk_sub.setFont(_mono(8))
        self._disk_sub.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent; border: none;")
        l_ram.addWidget(self._ram_val)
        l_ram.addWidget(self._disk_sub)
        grid.addWidget(c_ram, 1, 0)

        c_net, l_net = self._card("INTERNET & ENGINE")
        self._net_val = QLabel("--")
        self._net_val.setFont(_mono(13, True))
        self._net_val.setStyleSheet(f"color: {pal['GREEN']}; background: transparent; border: none;")
        self._eng_sub = QLabel("QUIET HOURS: OFF")
        self._eng_sub.setFont(_mono(8))
        self._eng_sub.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent; border: none;")
        l_net.addWidget(self._net_val)
        l_net.addWidget(self._eng_sub)
        grid.addWidget(c_net, 1, 1)

        lay.addLayout(grid)

        row = QHBoxLayout()
        scan_btn = QPushButton("↻ RUN HEALTH CHECK NOW")
        scan_btn.setFixedHeight(30)
        scan_btn.setFont(_mono(8, True))
        scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        scan_btn.setStyleSheet(f"""
            QPushButton {{
                background: {pal['CARD']}; color: {pal['PRI']};
                border: 1px solid {pal['PRI_DIM']}; border-radius: 4px; padding: 0 12px;
            }}
            QPushButton:hover {{ background: {pal['PRI_GHO']}; border-color: {pal['PRI']}; }}
        """)
        scan_btn.clicked.connect(lambda: self.refresh(self._on_run_check_now()))
        row.addWidget(scan_btn)
        row.addStretch()
        lay.addLayout(row)
        lay.addStretch()
        return w

    # ── Tab 2: Reminders ─────────────────────────────────────────────────────

    def _build_reminders_tab(self) -> QWidget:
        pal = _palette()
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        add_row = QHBoxLayout()
        self._rem_input = QLineEdit()
        self._rem_input.setPlaceholderText("e.g. Remind me after 30 minutes to stretch / every day at 7 PM...")
        self._rem_input.setFont(_mono(9))
        self._rem_input.setFixedHeight(32)
        self._rem_input.setStyleSheet(f"""
            QLineEdit {{
                background: {pal['CARD']}; color: {pal['WHITE']};
                border: 1px solid {pal['BORDER_B']}; border-radius: 4px; padding: 0 8px;
            }}
        """)
        self._rem_input.returnPressed.connect(self._add_reminder)
        add_row.addWidget(self._rem_input, 1)

        add_btn = QPushButton("+ ADD REMINDER")
        add_btn.setFixedHeight(32)
        add_btn.setFont(_mono(8, True))
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setStyleSheet(f"""
            QPushButton {{
                background: {pal['PRI_GHO']}; color: {pal['PRI']};
                border: 1px solid {pal['PRI']}; border-radius: 4px; padding: 0 12px;
            }}
            QPushButton:hover {{ background: {pal['PRI']}; color: {pal['WHITE']}; }}
        """)
        add_btn.clicked.connect(self._add_reminder)
        add_row.addWidget(add_btn)
        lay.addLayout(add_row)

        filt_row = QHBoxLayout()
        self._rem_status_lbl = QLabel("")
        self._rem_status_lbl.setFont(_mono(8))
        self._rem_status_lbl.setStyleSheet(f"color: {pal['ACC2']}; background: transparent;")
        filt_row.addWidget(self._rem_status_lbl, 1)

        self._show_rem_hist = QCheckBox("Show History")
        self._show_rem_hist.setFont(_mono(8))
        self._show_rem_hist.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent;")
        self._show_rem_hist.stateChanged.connect(lambda _: self._reload_reminders_list())
        filt_row.addWidget(self._show_rem_hist)
        lay.addLayout(filt_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background: transparent;")
        self._rem_container = QWidget()
        self._rem_container.setStyleSheet("background: transparent;")
        self._rem_list_lay = QVBoxLayout(self._rem_container)
        self._rem_list_lay.setContentsMargins(0, 0, 0, 0)
        self._rem_list_lay.setSpacing(6)
        scroll.setWidget(self._rem_container)
        lay.addWidget(scroll, 1)
        return w

    # ── Tab 3: Notification History ──────────────────────────────────────────

    def _build_alerts_tab(self) -> QWidget:
        pal = _palette()
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        lbl = QLabel("FILTER:")
        lbl.setFont(_mono(8, True))
        lbl.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent;")
        bar.addWidget(lbl)

        self._prio_filter = QComboBox()
        self._prio_filter.addItems(["ALL", "INFO", "LOW", "WARNING", "CRITICAL"])
        self._prio_filter.setFont(_mono(8))
        self._prio_filter.setStyleSheet(f"""
            QComboBox {{
                background: {pal['CARD']}; color: {pal['WHITE']};
                border: 1px solid {pal['BORDER_B']}; border-radius: 3px; padding: 3px 8px;
            }}
        """)
        self._prio_filter.currentTextChanged.connect(lambda _: self.refresh(self._get_state()))
        bar.addWidget(self._prio_filter)
        bar.addStretch()

        ack_btn = QPushButton("✓ ACK ALL")
        ack_btn.setFixedHeight(26)
        ack_btn.setFont(_mono(8, True))
        ack_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ack_btn.setStyleSheet(f"background: {pal['CARD']}; color: {pal['GREEN']}; border: 1px solid {pal['GREEN_D']}; border-radius: 3px; padding: 0 8px;")
        ack_btn.clicked.connect(lambda: (self._on_ack_all(), self.refresh(self._get_state())))
        bar.addWidget(ack_btn)

        clr_btn = QPushButton("CLEAR")
        clr_btn.setFixedHeight(26)
        clr_btn.setFont(_mono(8, True))
        clr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clr_btn.setStyleSheet(f"background: transparent; color: {pal['RED']}; border: 1px solid {pal['RED']}; border-radius: 3px; padding: 0 8px;")
        clr_btn.clicked.connect(lambda: (self._on_clear_alerts(), self.refresh(self._get_state())))
        bar.addWidget(clr_btn)
        lay.addLayout(bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background: transparent;")
        self._alert_container = QWidget()
        self._alert_container.setStyleSheet("background: transparent;")
        self._alert_list_lay = QVBoxLayout(self._alert_container)
        self._alert_list_lay.setContentsMargins(0, 0, 0, 0)
        self._alert_list_lay.setSpacing(6)
        scroll.setWidget(self._alert_container)
        lay.addWidget(scroll, 1)
        return w

    # ── Tab 4: Settings & Quiet Hours ────────────────────────────────────────

    def _build_settings_tab(self) -> QWidget:
        pal = _palette()
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        outer = QVBoxLayout(w)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        grid = QGridLayout()
        grid.setSpacing(8)

        def _spin(min_v: int, max_v: int, suffix: str = "") -> QSpinBox:
            sb = QSpinBox()
            sb.setRange(min_v, max_v)
            if suffix:
                sb.setSuffix(suffix)
            sb.setFont(_mono(9))
            sb.setStyleSheet(f"background: {pal['CARD']}; color: {pal['WHITE']}; border: 1px solid {pal['BORDER_B']}; padding: 3px;")
            return sb

        def _lbl(t: str) -> QLabel:
            l = QLabel(t)
            l.setFont(_mono(8, True))
            l.setStyleSheet(f"color: {pal['TEXT_MED']}; background: transparent;")
            return l

        self._s_bat_low = _spin(5, 50, "%")
        self._s_bat_crit = _spin(2, 30, "%")
        self._s_cpu = _spin(50, 100, "%")
        self._s_ram = _spin(50, 100, "%")
        self._s_disk = _spin(50, 100, "%")
        self._s_temp = _spin(50, 110, "°C")
        self._s_cooldown = _spin(10, 3600, "s")

        grid.addWidget(_lbl("Battery Low Threshold"), 0, 0)
        grid.addWidget(self._s_bat_low, 0, 1)
        grid.addWidget(_lbl("Battery Critical Threshold"), 0, 2)
        grid.addWidget(self._s_bat_crit, 0, 3)

        grid.addWidget(_lbl("CPU Alert Threshold"), 1, 0)
        grid.addWidget(self._s_cpu, 1, 1)
        grid.addWidget(_lbl("RAM Alert Threshold"), 1, 2)
        grid.addWidget(self._s_ram, 1, 3)

        grid.addWidget(_lbl("Disk Used Threshold"), 2, 0)
        grid.addWidget(self._s_disk, 2, 1)
        grid.addWidget(_lbl("Temp Alert Threshold"), 2, 2)
        grid.addWidget(self._s_temp, 2, 3)

        grid.addWidget(_lbl("Alert Cooldown (Freq)"), 3, 0)
        grid.addWidget(self._s_cooldown, 3, 1)

        self._s_bat_full = QCheckBox("100% Battery Notification")
        self._s_net_alert = QCheckBox("Internet Connectivity Alerts")
        self._s_desktop = QCheckBox("Desktop Notifications")
        self._s_voice = QCheckBox("Female Voice Announcements")
        for cb in (self._s_bat_full, self._s_net_alert, self._s_desktop, self._s_voice):
            cb.setFont(_mono(8))
            cb.setStyleSheet(f"color: {pal['TEXT']}; background: transparent;")

        grid.addWidget(self._s_bat_full, 3, 2, 1, 2)
        grid.addWidget(self._s_net_alert, 4, 0, 1, 2)
        grid.addWidget(self._s_desktop, 4, 2, 1, 2)
        grid.addWidget(self._s_voice, 5, 0, 1, 2)

        # Quiet hours
        self._s_quiet = QCheckBox("Enable Quiet Hours")
        self._s_quiet.setFont(_mono(8, True))
        self._s_quiet.setStyleSheet(f"color: {pal['ACC2']}; background: transparent;")
        grid.addWidget(self._s_quiet, 6, 0, 1, 2)

        self._s_quiet_crit = QCheckBox("Allow CRITICAL in Quiet Hours")
        self._s_quiet_crit.setFont(_mono(8))
        self._s_quiet_crit.setStyleSheet(f"color: {pal['TEXT']}; background: transparent;")
        grid.addWidget(self._s_quiet_crit, 6, 2, 1, 2)

        self._s_q_start = QLineEdit("23:00")
        self._s_q_end = QLineEdit("07:00")
        for le in (self._s_q_start, self._s_q_end):
            le.setFont(_mono(9))
            le.setStyleSheet(f"background: {pal['CARD']}; color: {pal['WHITE']}; border: 1px solid {pal['BORDER_B']}; padding: 3px;")

        grid.addWidget(_lbl("Quiet Start (HH:MM)"), 7, 0)
        grid.addWidget(self._s_q_start, 7, 1)
        grid.addWidget(_lbl("Quiet End (HH:MM)"), 7, 2)
        grid.addWidget(self._s_q_end, 7, 3)

        outer.addLayout(grid)

        save_row = QHBoxLayout()
        self._save_msg = QLabel("")
        self._save_msg.setFont(_mono(8))
        self._save_msg.setStyleSheet(f"color: {pal['GREEN']}; background: transparent;")
        save_row.addWidget(self._save_msg, 1)

        save_btn = QPushButton("SAVE ALERT SETTINGS")
        save_btn.setFixedHeight(32)
        save_btn.setFont(_mono(8, True))
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(f"""
            QPushButton {{
                background: {pal['PRI_GHO']}; color: {pal['PRI']};
                border: 1px solid {pal['PRI']}; border-radius: 4px; padding: 0 14px;
            }}
            QPushButton:hover {{ background: {pal['PRI']}; color: {pal['WHITE']}; }}
        """)
        save_btn.clicked.connect(self._save_settings)
        save_row.addWidget(save_btn)
        outer.addLayout(save_row)
        outer.addStretch()
        return w

    # ── Data population & actions ────────────────────────────────────────────

    def _clear_layout(self, layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def refresh(self, state: dict) -> None:
        pal = _palette()
        mon_on = bool(state.get("monitoring_enabled", True))
        self._master_btn.setText("MONITORING: ON" if mon_on else "MONITORING: OFF")
        if mon_on:
            self._master_btn.setStyleSheet(f"background: #001a0e; color: {pal['GREEN']}; border: 1px solid {pal['GREEN_D']}; border-radius: 4px; padding: 0 10px;")
        else:
            self._master_btn.setStyleSheet(f"background: #1c040c; color: {pal['RED']}; border: 1px solid {pal['RED']}; border-radius: 4px; padding: 0 10px;")

        batt = state.get("battery") or {}
        if batt.get("available") and batt.get("percent") is not None:
            pct = float(batt["percent"])
            self._bat_val.setText(f"{pct:.0f}%  ({batt.get('state_label', '')})")
            col = pal["RED"] if pct <= 15 and not batt.get("plugged") else pal["GREEN"]
            self._bat_val.setStyleSheet(f"color: {col}; background: transparent; border: none;")
            self._bat_sub.setText("Plugged In" if batt.get("plugged") else "On Battery")
        else:
            self._bat_val.setText("AC POWER")
            self._bat_sub.setText(str(batt.get("state_label", "No battery detected")))

        h = state.get("health") or {}
        self._cpu_val.setText(f"CPU {h.get('cpu_percent', 0):.0f}%")
        t = h.get("cpu_temp_c")
        self._cpu_sub.setText(f"TEMP: {t:.0f}°C" if t is not None else "TEMP: Sensor N/A")

        self._ram_val.setText(f"RAM {h.get('ram_percent', 0):.0f}% ({h.get('ram_used_gb', 0):.1f}/{h.get('ram_total_gb', 0):.1f} GB)")
        self._disk_sub.setText(f"DISK: {h.get('disk_percent', 0):.0f}% used ({h.get('disk_free_gb', 0):.1f} GB free)")

        net_ok = bool(h.get("internet_connected", True))
        self._net_val.setText("INTERNET ONLINE" if net_ok else "INTERNET OFFLINE")
        self._net_val.setStyleSheet(f"color: {pal['GREEN'] if net_ok else pal['RED']}; background: transparent; border: none;")
        quiet_on = bool(state.get("quiet_hours_active", False))
        self._eng_sub.setText(f"QUIET HOURS: {'ACTIVE' if quiet_on else 'INACTIVE'}  |  UPTIME: {h.get('uptime', '--')}")

        self._reload_reminders_list()
        self._populate_alerts(state.get("notifications") or [])
        self._populate_settings(state.get("settings") or {})

    def _reload_reminders_list(self) -> None:
        pal = _palette()
        include_hist = self._show_rem_hist.isChecked()
        items = self._on_list_reminders(include_hist)
        self._clear_layout(self._rem_list_lay)
        if not items:
            empty = QLabel("No reminders found.")
            empty.setFont(_mono(9))
            empty.setStyleSheet(f"color: {pal['TEXT_DIM']}; background: transparent;")
            self._rem_list_lay.addWidget(empty)
            self._rem_list_lay.addStretch()
            return

        for r in items:
            row_f = QFrame()
            row_f.setStyleSheet(f"QFrame {{ background: {pal['PANEL']}; border: 1px solid {pal['BORDER']}; border-radius: 4px; }}")
            rl = QHBoxLayout(row_f)
            rl.setContentsMargins(8, 6, 8, 6)
            rl.setSpacing(6)

            rid = int(r["id"])
            rec = r.get("recurrence", "none")
            rec_tag = f"  [{rec.upper()}]" if rec and rec != "none" else ""
            info = QLabel(f"#{rid} [{r['status'].upper()}] {r['trigger_at']}{rec_tag}\n{r['title']}")
            info.setFont(_mono(8))
            info.setWordWrap(True)
            info.setStyleSheet(f"color: {pal['TEXT']}; background: transparent; border: none;")
            rl.addWidget(info, 1)

            def _mk_btn(txt: str, col: str, cb: Callable) -> QPushButton:
                b = QPushButton(txt)
                b.setFixedHeight(24)
                b.setFont(_mono(7, True))
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setStyleSheet(f"background: {pal['CARD']}; color: {col}; border: 1px solid {col}; border-radius: 3px; padding: 0 6px;")
                b.clicked.connect(cb)
                return b

            if r["status"] in ("pending", "snoozed"):
                rl.addWidget(_mk_btn("SNOOZE 10m", pal["ACC2"], lambda _=False, i=rid: (self._on_snooze(i, 10), self._reload_reminders_list())))
                rl.addWidget(_mk_btn("DONE", pal["GREEN"], lambda _=False, i=rid: (self._on_complete(i), self._reload_reminders_list())))
            rl.addWidget(_mk_btn("EDIT", pal["TEXT"], lambda _=False, i=rid, t=r["title"]: self._edit_reminder_prompt(i, t)))
            rl.addWidget(_mk_btn("DEL", pal["RED"], lambda _=False, i=rid: (self._on_delete(i), self._reload_reminders_list())))
            self._rem_list_lay.addWidget(row_f)
        self._rem_list_lay.addStretch()

    def _populate_alerts(self, items: list[dict]) -> None:
        pal = _palette()
        filt = self._prio_filter.currentText()
        self._clear_layout(self._alert_list_lay)
        shown = [a for a in items if filt == "ALL" or a.get("priority") == filt]
        if not shown:
            empty = QLabel("No notifications recorded yet.")
            empty.setFont(_mono(9))
            empty.setStyleSheet(f"color: {pal['TEXT_DIM']}; background: transparent;")
            self._alert_list_lay.addWidget(empty)
            self._alert_list_lay.addStretch()
            return

        prio_col = {
            "INFO": pal["ACC2"],
            "LOW": pal["TEXT_MED"],
            "WARNING": "#ffb800",
            "CRITICAL": pal["RED"],
        }
        for a in shown[:60]:
            p = a.get("priority", "INFO")
            col = prio_col.get(p, pal["TEXT"])
            f = QFrame()
            f.setStyleSheet(f"QFrame {{ background: {pal['PANEL']}; border: 1px solid {pal['BORDER']}; border-left: 3px solid {col}; border-radius: 4px; }}")
            fl = QVBoxLayout(f)
            fl.setContentsMargins(8, 5, 8, 5)
            fl.setSpacing(2)
            hdr = QLabel(f"[{p}] {a.get('title', '')}  •  {a.get('timestamp', '')}  ({a.get('category', '')})")
            hdr.setFont(_mono(8, True))
            hdr.setStyleSheet(f"color: {col}; background: transparent; border: none;")
            msg = QLabel(a.get("message", ""))
            msg.setFont(_mono(8))
            msg.setWordWrap(True)
            msg.setStyleSheet(f"color: {pal['TEXT']}; background: transparent; border: none;")
            fl.addWidget(hdr)
            fl.addWidget(msg)
            self._alert_list_lay.addWidget(f)
        self._alert_list_lay.addStretch()

    def _populate_settings(self, s: dict) -> None:
        if not s:
            return
        self._s_bat_low.setValue(int(s.get("battery_low_threshold", 20)))
        self._s_bat_crit.setValue(int(s.get("battery_critical_threshold", 10)))
        self._s_cpu.setValue(int(s.get("cpu_threshold", 90)))
        self._s_ram.setValue(int(s.get("ram_threshold", 90)))
        self._s_disk.setValue(int(s.get("disk_threshold", 90)))
        self._s_temp.setValue(int(s.get("temp_threshold", 85)))
        self._s_cooldown.setValue(int(s.get("alert_cooldown_secs", 300)))
        self._s_bat_full.setChecked(bool(s.get("battery_full_alert", True)))
        self._s_net_alert.setChecked(bool(s.get("internet_alerts_enabled", True)))
        self._s_desktop.setChecked(bool(s.get("desktop_notifications_enabled", True)))
        self._s_voice.setChecked(bool(s.get("voice_announcements_enabled", True)))
        self._s_quiet.setChecked(bool(s.get("quiet_hours_enabled", False)))
        self._s_quiet_crit.setChecked(bool(s.get("quiet_hours_allow_critical", True)))
        self._s_q_start.setText(str(s.get("quiet_hours_start", "23:00")))
        self._s_q_end.setText(str(s.get("quiet_hours_end", "07:00")))

    def _toggle_master_monitoring(self) -> None:
        cur = bool(self._get_state().get("monitoring_enabled", True))
        self._on_update_settings({"monitoring_enabled": not cur})
        self.refresh(self._get_state())

    def _trigger_briefing(self) -> None:
        self._on_run_briefing()
        self.close()

    def _add_reminder(self) -> None:
        txt = self._rem_input.text().strip()
        if not txt:
            return
        ok, msg = self._on_create_reminder(txt)
        pal = _palette()
        self._rem_status_lbl.setText(msg)
        self._rem_status_lbl.setStyleSheet(f"color: {pal['GREEN'] if ok else pal['RED']}; background: transparent;")
        if ok:
            self._rem_input.clear()
            self._reload_reminders_list()

    def _edit_reminder_prompt(self, rid: int, old_title: str) -> None:
        new_title, ok = QInputDialog.getText(self, "Edit Reminder", "Reminder title:", text=old_title)
        if ok and new_title.strip():
            self._on_edit(rid, new_title.strip())
            self._reload_reminders_list()

    def _save_settings(self) -> None:
        updates = {
            "battery_low_threshold": self._s_bat_low.value(),
            "battery_critical_threshold": self._s_bat_crit.value(),
            "battery_full_alert": self._s_bat_full.isChecked(),
            "cpu_threshold": float(self._s_cpu.value()),
            "ram_threshold": float(self._s_ram.value()),
            "disk_threshold": float(self._s_disk.value()),
            "temp_threshold": float(self._s_temp.value()),
            "internet_alerts_enabled": self._s_net_alert.isChecked(),
            "alert_cooldown_secs": self._s_cooldown.value(),
            "desktop_notifications_enabled": self._s_desktop.isChecked(),
            "voice_announcements_enabled": self._s_voice.isChecked(),
            "quiet_hours_enabled": self._s_quiet.isChecked(),
            "quiet_hours_allow_critical": self._s_quiet_crit.isChecked(),
            "quiet_hours_start": self._s_q_start.text().strip() or "23:00",
            "quiet_hours_end": self._s_q_end.text().strip() or "07:00",
        }
        self._on_update_settings(updates)
        self._save_msg.setText("✓ Settings saved and applied.")
        self.refresh(self._get_state())

    def closeEvent(self, e):
        self.closed.emit()
        super().closeEvent(e)
