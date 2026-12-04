from __future__ import annotations

import json
import math
import os
import platform
import random
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import psutil
from memory.config_manager import normalize_assistant_name

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}

from PyQt6.QtCore import (
    QEasingCurve, QMimeData, QObject, QParallelAnimationGroup, QPointF,
    QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer, QUrl, pyqtSignal,
)
from PyQt6.QtGui import (
    QAction, QBrush, QColor, QConicalGradient, QDragEnterEvent, QDropEvent, QFont, QIcon,
    QFontDatabase, QKeySequence, QLinearGradient, QPainter, QPainterPath,
    QPen, QPixmap, QPolygonF, QRadialGradient, QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMenu, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QStackedWidget, QSystemTrayIcon, QTextEdit, QVBoxLayout, QWidget, QProgressBar,
)
from ui_components.microphone_status import MicrophoneControlOverlay, MicrophoneStatusBadge
from ui_components.proactive_dashboard import ProactiveIntelligenceOverlay, ProactiveStatusPill

# ── Which Mark this is ───────────────────────────────────────────────────────
# One constant, read by the window title, the header badge and the PROTOCOL
# panel. It used to be typed separately in each of those places, and they drifted:
# Mark 52 and 53 shipped showing "PROTOCOL XLIX" — the number from Mark 49 — and
# Mark 55 shipped titled "MARK 54". Deriving the protocol from the name means a
# release bump is this one line.
APP_VERSION  = "Exclusive sumit"
APP_PROTOCOL = "EXCLUSIVE SUMIT"


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


BASE_DIR   = _base_dir()
CONFIG_DIR = BASE_DIR / "config"
API_FILE   = CONFIG_DIR / "api_keys.json"


def _read_full_config() -> dict:
    """Read api_keys.json config dict. Returns {} on any error."""
    try:
        return json.loads(API_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


# The new layout is a three-column HUD: diagnostics rail, reactor, cognitive
# rail. It needs more horizontal room than the old one, so the default window
# is wider and the minimum guards the three columns against collapsing.
_DEFAULT_W, _DEFAULT_H = 1600, 900
_MIN_W,     _MIN_H     = 1280, 720
_RIGHT_W = 460
_HEADER_H = 64
_FOOTER_H = 58
_DIAGNOSTICS_H = 112

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"


class C:
    BG        = "#080512"
    PANEL     = "#0e0920"
    PANEL2    = "#140e2c"
    CARD      = "#181135"
    CARD_HI   = "#24194c"
    BORDER    = "#2d1b54"
    BORDER_B  = "#522b96"
    BORDER_A  = "#3d2070"
    PRI       = "#ff2a85"
    PRI_DIM   = "#b81b5c"
    PRI_GHO   = "#33081a"
    ACC       = "#9d4edd"
    ACC2      = "#00f0ff"
    GREEN     = "#00ffaa"
    GREEN_D   = "#00b372"
    RED       = "#ff3366"
    MUTED_C   = "#ff4477"
    TEXT      = "#fce7f3"
    TEXT_DIM  = "#866d9e"
    TEXT_MED  = "#be9ddb"
    WHITE     = "#fff0f8"
    DARK      = "#06040d"
    BAR_BG    = "#160f2d"


# Keys tied to the accent colour — status colours (ACC, GREEN, RED…) stay fixed
_HUE_LINKED = (
    "BG", "PANEL", "PANEL2", "CARD", "CARD_HI", "BORDER", "BORDER_B", "BORDER_A",
    "PRI", "PRI_DIM", "PRI_GHO", "TEXT", "TEXT_DIM", "TEXT_MED",
    "WHITE", "DARK", "BAR_BG",
)
_PALETTE_DEFAULTS: dict[str, str] = {k: getattr(C, k) for k in _HUE_LINKED}

DEFAULT_UI_COLOR = _PALETTE_DEFAULTS["PRI"]


def apply_ui_accent(accent_hex: str) -> bool:
    """
    Re-derives the whole teal-family palette from the chosen accent colour
    (hue shift — brightness/saturation ratios are preserved, design stays intact).
    Painted elements (reactor, gauges, waveform) pick up the new colour on the
    next frame; stylesheet-based panels pick it up when they are rebuilt.
    """
    import colorsys

    accent_hex = (accent_hex or "").strip().lower()
    if not (accent_hex.startswith("#") and len(accent_hex) == 7):
        return False
    try:
        int(accent_hex[1:], 16)
    except ValueError:
        return False

    def _hsv(h: str) -> tuple[float, float, float]:
        r = int(h[1:3], 16) / 255
        g = int(h[3:5], 16) / 255
        b = int(h[5:7], 16) / 255
        return colorsys.rgb_to_hsv(r, g, b)

    base_h            = _hsv(_PALETTE_DEFAULTS["PRI"])[0]
    acc_h, acc_s, _av = _hsv(accent_hex)
    dh   = acc_h - base_h
    grey = acc_s < 0.08   # near-grey accent → the whole theme is desaturated

    for key, hex0 in _PALETTE_DEFAULTS.items():
        h, s, v = _hsv(hex0)
        if grey:
            s *= 0.15
        r, g, b = colorsys.hsv_to_rgb((h + dh) % 1.0, s, v)
        setattr(C, key, "#{:02x}{:02x}{:02x}".format(
            int(r * 255 + 0.5), int(g * 255 + 0.5), int(b * 255 + 0.5)))
    return True


def current_palette() -> dict[str, str]:
    """A snapshot of the accent-linked colours currently on class C."""
    return {k: getattr(C, k) for k in _HUE_LINKED}


def retheme_all_widgets(old: dict[str, str], new: dict[str, str]) -> None:
    """
    LIVE full theme change. Replaces the old palette colours with the new ones
    in EVERY widget's stylesheet across the app and repaints them. This way the
    colour change applies INSTANTLY across the whole interface — panels, buttons,
    borders included — not just the painted elements. No restart needed.
    """
    mapping = {old[k].lower(): new[k].lower()
               for k in old if old[k].lower() != new.get(k, old[k]).lower()}
    if not mapping:
        return
    app = QApplication.instance()
    if app is None:
        return
    for w in app.allWidgets():
        try:
            ss = w.styleSheet()
            if ss:
                s2 = ss
                for o, n in mapping.items():
                    if o in s2:
                        s2 = s2.replace(o, n)
                if s2 != ss:
                    w.setStyleSheet(s2)
            w.update()
        except Exception:
            pass


def qcol(h: str, a: int = 255) -> QColor:
    c = QColor(h); c.setAlpha(a); return c


def _mono(size: int, bold: bool = False) -> QFont:
    """The one type family in this interface. Everything readable is set in it,
    so a size is the only decision a caller has to make."""
    f = QFont("Consolas" if _OS == "Windows" else "DejaVu Sans Mono", size,
              QFont.Weight.Bold if bold else QFont.Weight.Normal)
    f.setStyleHint(QFont.StyleHint.Monospace)
    return f


def _fmt_gb(n: float) -> str:
    return f"{n:.1f} GB" if n < 100 else f"{n:.0f} GB"


# ── Windows GPU via NVML DLL (no subprocess, no console window) ──────────────
_nvml_lib: object = None   # cached ctypes DLL
_nvml_ok:  object = None   # None=untested, True=works, False=unavailable


def _nvml_gpu_windows() -> tuple[float, float, float]:
    """NVIDIA (utilisation %, VRAM used %, temperature °C) via nvml.dll directly
    — zero subprocess. Any value that can't be read comes back as -1."""
    global _nvml_lib, _nvml_ok
    if _nvml_ok is False:
        return (-1.0, -1.0, -1.0)
    try:
        import ctypes

        class _Util(ctypes.Structure):
            _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

        class _Mem(ctypes.Structure):
            _fields_ = [("total", ctypes.c_ulonglong),
                        ("free",  ctypes.c_ulonglong),
                        ("used",  ctypes.c_ulonglong)]

        if _nvml_lib is None:
            for dll_name in ("nvml", r"C:\Windows\System32\nvml.dll"):
                try:
                    lib = ctypes.WinDLL(dll_name)
                    lib.nvmlInit_v2()
                    _nvml_lib = lib
                    break
                except Exception:
                    continue

        if _nvml_lib is None:
            import pynvml  # type: ignore
            pynvml.nvmlInit()
            h = pynvml.nvmlDeviceGetHandleByIndex(0)
            _nvml_ok = True
            mi = pynvml.nvmlDeviceGetMemoryInfo(h)
            return (float(pynvml.nvmlDeviceGetUtilizationRates(h).gpu),
                    float(mi.used) / max(1, mi.total) * 100.0,
                    float(pynvml.nvmlDeviceGetTemperature(h, 0)))

        dev = ctypes.c_void_p()
        _nvml_lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev))
        util = _Util()
        _nvml_lib.nvmlDeviceGetUtilizationRates(dev, ctypes.byref(util))

        vram = -1.0
        try:
            mem = _Mem()
            _nvml_lib.nvmlDeviceGetMemoryInfo(dev, ctypes.byref(mem))
            if mem.total:
                vram = mem.used / mem.total * 100.0
        except Exception:
            pass

        temp = -1.0
        try:
            t = ctypes.c_uint()
            _nvml_lib.nvmlDeviceGetTemperature(dev, 0, ctypes.byref(t))
            temp = float(t.value)
        except Exception:
            pass

        _nvml_ok = True
        return (float(util.gpu), vram, temp)
    except Exception:
        _nvml_ok = False
        return (-1.0, -1.0, -1.0)


class _SysMetrics:
    """Background sampler. The UI never touches psutil/NVML on the Qt thread —
    it reads the last snapshot, which is a plain dict copy under a lock."""

    def __init__(self):
        self.cpu  = 0.0
        self.mem  = 0.0
        self.net  = 0.0
        self.up   = 0.0   # MB/s out
        self.down = 0.0   # MB/s in
        self.gpu  = -1.0
        self.vram = -1.0
        self.gtmp = -1.0
        self.tmp  = -1.0
        self.disk = 0.0
        self.mem_used  = 0.0   # GB
        self.mem_total = 0.0   # GB
        self.disk_used  = 0.0  # GB
        self.disk_total = 0.0  # GB
        self._lock = threading.Lock()
        self._last_net = psutil.net_io_counters()
        self._last_net_t = time.time()
        self._running = True
        # Probe caches — GPU (NVML) and temperature (WMI) are the expensive
        # queries; initialise their handles once and reuse them instead of
        # rebuilding a connection on every poll.
        self._slow_tick = 0            # gpu/temp/disk refreshed every 3rd cycle
        self._pynvml    = None         # cached pynvml module + device handle
        self._pynvml_h  = None
        self._pynvml_ok = None         # None=untested, False=unavailable here
        self._nv_unix   = None         # cached (lib, dev) for Linux/macOS NVML
        self._wmi_conn  = None         # cached WMI connection (creating one is slow)
        self._wmi_ok    = None         # None=untested, False=unavailable here
        t = threading.Thread(target=self._loop, daemon=True)
        t.start()

    def _loop(self):
        while self._running:
            try:
                self._update()
            except Exception:
                pass
            time.sleep(2.0)

    def _update(self):
        cpu = psutil.cpu_percent(interval=None)
        vm  = psutil.virtual_memory()
        mem = vm.percent
        mem_used  = (vm.total - vm.available) / (1024 ** 3)
        mem_total = vm.total / (1024 ** 3)

        nc  = psutil.net_io_counters()
        now = time.time()
        dt  = now - self._last_net_t
        if dt > 0:
            up   = (nc.bytes_sent - self._last_net.bytes_sent) / dt / (1024 * 1024)
            down = (nc.bytes_recv - self._last_net.bytes_recv) / dt / (1024 * 1024)
        else:
            up = down = 0.0
        net = up + down
        self._last_net   = nc
        self._last_net_t = now

        # GPU, temperature and disk change slowly and are the most expensive
        # probes (NVML / WMI / stat) — refresh them every 3rd cycle (~6 s)
        # instead of every cycle, reusing the previous reading in between.
        self._slow_tick = (self._slow_tick + 1) % 3
        if self._slow_tick == 1:
            gpu, vram, gtmp = self._get_gpu()
            tmp = self._get_temp()
            disk, d_used, d_total = self._get_disk()
        else:
            gpu, vram, gtmp = self.gpu, self.vram, self.gtmp
            tmp = self.tmp
            disk, d_used, d_total = self.disk, self.disk_used, self.disk_total

        with self._lock:
            self.cpu = cpu
            self.mem = mem
            self.mem_used  = mem_used
            self.mem_total = mem_total
            self.net = net
            self.up  = up
            self.down = down
            self.gpu = gpu
            self.vram = vram
            self.gtmp = gtmp
            self.tmp = tmp
            self.disk = disk
            self.disk_used  = d_used
            self.disk_total = d_total

    def _get_disk(self) -> tuple[float, float, float]:
        try:
            root = "C:\\" if _OS == "Windows" else "/"
            du = psutil.disk_usage(root)
            return (du.percent, du.used / (1024 ** 3), du.total / (1024 ** 3))
        except Exception:
            return (0.0, 0.0, 0.0)

    def _get_gpu(self) -> tuple[float, float, float]:
        # pynvml — subprocess-free; initialise once and reuse the handle.
        # Re-initialising NVML on every poll is slow, so cache it and stop
        # retrying pynvml entirely once it proves unavailable here.
        if self._pynvml_ok is not False:
            try:
                if self._pynvml_h is None:
                    import pynvml  # type: ignore
                    pynvml.nvmlInit()
                    self._pynvml    = pynvml
                    self._pynvml_h  = pynvml.nvmlDeviceGetHandleByIndex(0)
                    self._pynvml_ok = True
                pv, h = self._pynvml, self._pynvml_h
                util = float(pv.nvmlDeviceGetUtilizationRates(h).gpu)
                try:
                    mi = pv.nvmlDeviceGetMemoryInfo(h)
                    vram = float(mi.used) / max(1, mi.total) * 100.0
                except Exception:
                    vram = -1.0
                try:
                    gtmp = float(pv.nvmlDeviceGetTemperature(h, 0))
                except Exception:
                    gtmp = -1.0
                return (util, vram, gtmp)
            except Exception:
                self._pynvml_ok = False

        # Windows: nvml.dll via ctypes (already cached in _nvml_gpu_windows)
        if _OS == "Windows":
            return _nvml_gpu_windows()

        # Linux / macOS: libnvidia-ml shared lib via ctypes — init once, reuse
        try:
            import ctypes

            class _Util(ctypes.Structure):
                _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

            class _Mem(ctypes.Structure):
                _fields_ = [("total", ctypes.c_ulonglong),
                            ("free",  ctypes.c_ulonglong),
                            ("used",  ctypes.c_ulonglong)]

            if self._nv_unix is None:
                _lib = "libnvidia-ml.so.1" if _OS == "Linux" else "libnvidia-ml.dylib"
                nv = ctypes.CDLL(_lib)
                nv.nvmlInit_v2()
                dev = ctypes.c_void_p()
                nv.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev))
                self._nv_unix = (nv, dev)

            nv, dev = self._nv_unix
            u = _Util()
            nv.nvmlDeviceGetUtilizationRates(dev, ctypes.byref(u))
            vram = -1.0
            try:
                m = _Mem()
                nv.nvmlDeviceGetMemoryInfo(dev, ctypes.byref(m))
                if m.total:
                    vram = m.used / m.total * 100.0
            except Exception:
                pass
            gtmp = -1.0
            try:
                t = ctypes.c_uint()
                nv.nvmlDeviceGetTemperature(dev, 0, ctypes.byref(t))
                gtmp = float(t.value)
            except Exception:
                pass
            return (float(u.gpu), vram, gtmp)
        except Exception:
            pass

        return (-1.0, -1.0, -1.0)   # N/A — zero subprocess on all platforms

    def _get_temp(self) -> float:
        # psutil — works on Linux; occasionally Windows with driver support
        try:
            temps = psutil.sensors_temperatures()
            for name in ["coretemp", "k10temp", "cpu_thermal", "acpitz",
                         "cpu-thermal", "zenpower", "it8688"]:
                if name in temps and temps[name]:
                    return temps[name][0].current
            for entries in temps.values():
                if entries:
                    return entries[0].current
        except Exception:
            pass

        # Windows: wmi module (pure Python COM, zero subprocess). Reuse a single
        # connection — building a fresh wmi.WMI() on every poll spins up a COM
        # connection each time and is very slow. Give up after one failure.
        if _OS == "Windows" and self._wmi_ok is not False:
            try:
                if self._wmi_conn is None:
                    import wmi  # type: ignore
                    self._wmi_conn = wmi.WMI(namespace="root/wmi")
                tz = self._wmi_conn.MSAcpi_ThermalZoneTemperature()
                if tz:
                    return (tz[0].CurrentTemperature / 10.0) - 273.15
            except Exception:
                self._wmi_ok   = False
                self._wmi_conn = None

        return -1.0   # N/A — zero subprocess on all platforms

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "cpu": self.cpu, "mem": self.mem, "net": self.net,
                "up": self.up, "down": self.down,
                "gpu": self.gpu, "vram": self.vram, "gtmp": self.gtmp,
                "tmp": self.tmp, "disk": self.disk,
                "mem_used": self.mem_used, "mem_total": self.mem_total,
                "disk_used": self.disk_used, "disk_total": self.disk_total,
            }


_metrics = _SysMetrics()


# ─────────────────────────────────────────────────────────────────────────────
#  Panel primitives — the diagnostics/cognitive rails are built from these
# ─────────────────────────────────────────────────────────────────────────────

class CornerCard(QFrame):
    """A framed block with a title and clipped corner ticks.

    Every card in the two side rails is one of these, so the corner ticks, the
    title rule and the inner padding are defined once instead of being redrawn
    by hand in each builder."""

    def __init__(self, title: str = "", parent=None, tick: int = 9,
                 title_color: str | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._tick  = tick
        self._title = title
        self._tcol  = title_color or C.WHITE
        self.setStyleSheet("background: transparent; border: none;")

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(13, 9, 13, 11)
        self._lay.setSpacing(6)

        if title:
            row = QHBoxLayout(); row.setSpacing(6); row.setContentsMargins(0, 0, 0, 0)
            self._title_lbl = QLabel(title)
            self._title_lbl.setFont(_mono(10, True))
            self._title_lbl.setStyleSheet(
                f"color: {self._tcol}; background: transparent; letter-spacing: 1px;")
            row.addWidget(self._title_lbl)
            row.addStretch()
            self._title_extra = QLabel("")
            self._title_extra.setFont(_mono(9, True))
            self._title_extra.setStyleSheet(
                f"color: {C.PRI}; background: transparent;")
            row.addWidget(self._title_extra)
            self._lay.addLayout(row)

            rule = QFrame()
            rule.setFixedHeight(1)
            rule.setStyleSheet(f"background: {C.BORDER}; border: none;")
            self._lay.addWidget(rule)
        else:
            self._title_lbl = None
            self._title_extra = None

    def body(self) -> QVBoxLayout:
        return self._lay

    def set_extra(self, text: str, color: str | None = None):
        if self._title_extra is not None:
            self._title_extra.setText(text)
            self._title_extra.setStyleSheet(
                f"color: {color or C.PRI}; background: transparent;")

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)

        # Body: a soft diagonal wash, brighter at the top-left, so stacked cards
        # read as separate plates instead of one flat block.
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        g.setColorAt(0.0, qcol(C.CARD_HI, 210))
        g.setColorAt(0.55, qcol(C.CARD, 235))
        g.setColorAt(1.0, qcol(C.PANEL, 245))
        p.setBrush(QBrush(g))
        p.setPen(QPen(qcol(C.BORDER_A, 190), 1))
        p.drawRoundedRect(r, 5, 5)

        # Corner ticks — glowing cyber bracket motif.
        t = self._tick
        p.setPen(QPen(qcol(C.PRI, 220), 1.6))
        for x, y, dx, dy in ((r.left(), r.top(), 1, 1), (r.right(), r.top(), -1, 1),
                             (r.left(), r.bottom(), 1, -1), (r.right(), r.bottom(), -1, -1)):
            p.drawLine(QPointF(x + dx * 2, y), QPointF(x + dx * t, y))
            p.drawLine(QPointF(x, y + dy * 2), QPointF(x, y + dy * t))
        p.end()


class RingGauge(QWidget):
    """Circular percentage dial — CPU and storage read as a shape first."""

    def __init__(self, diameter: int = 86, color: str = C.PRI,
                 thickness: int = 8, parent=None):
        super().__init__(parent)
        self._d = diameter
        self._color = color
        self._thick = thickness
        self._value = 0.0
        self._shown = 0.0        # eased value, so the ring sweeps rather than jumps
        self._text  = "--"
        self.setFixedSize(diameter, diameter)
        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._ease)
        self._tmr.start(7)   # ~144 Hz smooth gauge animation

    def set_value(self, pct: float, text: str | None = None):
        self._value = max(0.0, min(100.0, pct))
        self._text  = text if text is not None else f"{self._value:.0f}%"

    def _ease(self):
        d = self._value - self._shown
        if abs(d) < 0.15:
            if self._shown != self._value:
                self._shown = self._value
                self.update()
            return
        self._shown += d * 0.18
        self.update()

    def _bar_colour(self) -> QColor:
        if self._value > 85:
            return qcol(C.RED)
        if self._value > 65:
            return qcol(C.ACC)
        return qcol(self._color)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self._thick
        r = QRectF(t / 2 + 2, t / 2 + 2, self.width() - t - 4, self.height() - t - 4)

        p.setPen(QPen(qcol(C.BAR_BG), t, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(r)

        col = self._bar_colour()
        p.setPen(QPen(qcol(col.name(), 55), t + 6, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap))
        p.drawArc(r, 90 * 16, int(-self._shown * 3.6 * 16))
        p.setPen(QPen(col, t, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(r, 90 * 16, int(-self._shown * 3.6 * 16))

        p.setPen(QPen(qcol(C.BORDER_A, 120), 1))
        inner = r.adjusted(t, t, -t, -t)
        p.drawEllipse(inner)

        p.setFont(_mono(max(9, self._d // 6), True))
        p.setPen(QPen(qcol(C.WHITE), 1))
        p.drawText(QRectF(0, 0, self.width(), self.height()),
                   Qt.AlignmentFlag.AlignCenter, self._text)
        p.end()


class Sparkline(QWidget):
    """Rolling history plot. Fed one sample per metric tick; keeps its own
    buffer so the panel has a shape even when a value is flat."""

    def __init__(self, color: str = C.PRI, points: int = 64, height: int = 54,
                 grid: bool = True, parent=None):
        super().__init__(parent)
        self._color = color
        self._grid  = grid
        self._buf: deque[float] = deque([0.0] * points, maxlen=points)
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def push(self, v: float):
        self._buf.append(max(0.0, min(100.0, v)))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), qcol(C.DARK, 170))

        if self._grid:
            p.setPen(QPen(qcol(C.BORDER, 110), 1, Qt.PenStyle.DotLine))
            for i in range(1, 4):
                y = H * i / 4
                p.drawLine(QPointF(0, y), QPointF(W, y))

        n = len(self._buf)
        if n < 2 or W < 4:
            p.end(); return
        step = W / (n - 1)
        pts = [QPointF(i * step, H - 2 - (v / 100.0) * (H - 6))
               for i, v in enumerate(self._buf)]

        fill = QPainterPath()
        fill.moveTo(0, H)
        for pt in pts:
            fill.lineTo(pt)
        fill.lineTo(W, H)
        fill.closeSubpath()
        g = QLinearGradient(0, 0, 0, H)
        g.setColorAt(0.0, qcol(self._color, 85))
        g.setColorAt(1.0, qcol(self._color, 0))
        p.fillPath(fill, QBrush(g))

        line = QPainterPath()
        line.moveTo(pts[0])
        for pt in pts[1:]:
            line.lineTo(pt)
        p.setPen(QPen(qcol(self._color, 235), 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(line)
        p.end()


class SegBar(QWidget):
    """Segmented level bar. The blocks make a glance-read of 'how full' easier
    than a continuous fill, and match the RAM/GPU rows in the reference."""

    def __init__(self, color: str = C.PRI, height: int = 12, seg: int = 4,
                 gap: int = 2, parent=None):
        super().__init__(parent)
        self._color = color
        self._value = 0.0
        self._seg   = seg
        self._gap   = gap
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_value(self, pct: float):
        v = max(0.0, min(100.0, pct))
        if abs(v - self._value) < 0.4:
            return
        self._value = v
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), qcol(C.BAR_BG))
        p.setPen(QPen(qcol(C.BORDER_A, 150), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(0.5, 0.5, W - 1, H - 1))

        if self._value > 85:
            col = qcol(C.RED)
        elif self._value > 65:
            col = qcol(C.ACC)
        else:
            col = qcol(self._color)

        unit = self._seg + self._gap
        n_total = max(1, int((W - 4) // unit))
        n_on    = int(round(n_total * self._value / 100.0))
        for i in range(n_on):
            x = 2 + i * unit
            p.fillRect(QRectF(x, 2, self._seg, H - 4), col)
        p.end()


class VoiceWave(QWidget):
    """The 'voice recognition' trace: a mirrored envelope driven by the live
    audio level, so it is the actual microphone/voice signal rather than a
    decorative loop. Silence collapses it to a flat line, which is the honest
    reading."""

    def __init__(self, provider=None, height: int = 76, parent=None):
        super().__init__(parent)
        self._provider = provider     # callable() -> 0.0–1.0
        self._phase = 0.0
        self._amp   = 0.0
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._tmr.start(7)   # ~144 Hz voice trace

    def _step(self):
        raw = 0.0
        if self._provider:
            try:
                raw = float(self._provider())
            except Exception:
                raw = 0.0
        self._amp += (raw - self._amp) * 0.35
        self._phase += 0.45
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        cy = H / 2
        p.setPen(QPen(qcol(C.BORDER, 120), 1))
        p.drawLine(QPointF(4, cy), QPointF(W - 4, cy))

        bw, gap = 2, 3
        n = max(1, int((W - 10) // (bw + gap)))
        mid = (n - 1) / 2.0
        amp = self._amp
        for i in range(n):
            env = (1.0 - abs(i - mid) / mid) ** 0.8 if mid else 1.0
            wob = 0.45 + 0.55 * abs(math.sin(self._phase * 0.35 + i * 0.55))
            h = 1.5 + amp * (H * 0.44) * env * wob
            x = 5 + i * (bw + gap)
            col = qcol(C.PRI, 235) if h > H * 0.18 else qcol(C.PRI_DIM, 200)
            p.fillRect(QRectF(x, cy - h, bw, h * 2), col)
        p.end()


class MicStrip(QWidget):
    """The bar under the reactor: waveform out to both sides of a mic key.

    The mic is the mute control — it's the biggest thing you can hit, and mute
    is the control people reach for fastest, so it gets the centre."""

    clicked = pyqtSignal()

    def __init__(self, provider=None, parent=None):
        super().__init__(parent)
        self._provider = provider
        self._amp = 0.0
        self._phase = 0.0
        self.muted = False
        self._hover = False
        self.setFixedHeight(96)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._tmr.start(7)   # ~144 Hz mic strip

    def _step(self):
        raw = 0.0
        if self._provider:
            try:
                raw = float(self._provider())
            except Exception:
                raw = 0.0
        self._amp += (raw - self._amp) * 0.4
        self._phase += 1.0
        self.update()

    def _orb_rect(self) -> QRectF:
        r = 34
        return QRectF(self.width() / 2 - r, self.height() / 2 - r, r * 2, r * 2)

    def enterEvent(self, e):
        self._hover = True; self.update()

    def leaveEvent(self, e):
        self._hover = False; self.update()

    def mousePressEvent(self, e):
        if self._orb_rect().adjusted(-8, -8, 8, 8).contains(e.position()):
            self.clicked.emit()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        cx, cy = W / 2, H / 2
        base = qcol(C.MUTED_C) if self.muted else qcol(C.PRI)

        # ── side waveforms ───────────────────────────────────────────────────
        bw, gap = 2, 4
        span = max(0, int(W / 2 - 66))
        n = max(1, span // (bw + gap))
        amp = 0.0 if self.muted else self._amp
        for i in range(n):
            frac = i / max(1, n - 1)
            env  = (1.0 - frac) ** 0.55
            wob  = 0.35 + 0.65 * abs(math.sin(self._phase * 0.13 + i * 0.5))
            idle = 2.0 + 1.5 * math.sin(self._phase * 0.07 + i * 0.4)
            h = idle + amp * 30.0 * env * wob
            col = qcol(base.name(), int(70 + 165 * env))
            off = 60 + i * (bw + gap)
            p.fillRect(QRectF(cx - off - bw, cy - h, bw, h * 2), col)
            p.fillRect(QRectF(cx + off, cy - h, bw, h * 2), col)

        # ── mic key ──────────────────────────────────────────────────────────
        orb = self._orb_rect()
        glow = QRadialGradient(orb.center(), orb.width() * 0.9)
        glow.setColorAt(0.0, qcol(base.name(), 120 if not self.muted else 90))
        glow.setColorAt(1.0, qcol(base.name(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(orb.adjusted(-22, -22, 22, 22))

        ring = orb.adjusted(-9, -9, 9, 9)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(qcol(base.name(), 110), 1.4))
        p.drawArc(ring, int(self._phase * 4 * 16) % (360 * 16), 110 * 16)
        p.drawArc(ring, (int(self._phase * 4 * 16) + 180 * 16) % (360 * 16), 110 * 16)

        g = QRadialGradient(orb.center() - QPointF(0, orb.height() * 0.3), orb.width())
        g.setColorAt(0.0, qcol(C.CARD_HI, 255))
        g.setColorAt(1.0, qcol(C.DARK, 255))
        p.setBrush(QBrush(g))
        p.setPen(QPen(base, 2 if self._hover else 1.5))
        p.drawEllipse(orb)

        # Mic glyph, drawn rather than set as an emoji so it stays crisp and
        # follows the accent colour when the theme changes.
        p.setPen(QPen(qcol(C.WHITE if not self.muted else C.MUTED_C), 2.0,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(QBrush(qcol(C.WHITE if not self.muted else C.MUTED_C)))
        cap = QRectF(cx - 5.5, cy - 16, 11, 20)
        p.drawRoundedRect(cap, 5.5, 5.5)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(cx - 11, cy - 10, 22, 22), 180 * 16, 180 * 16)
        p.drawLine(QPointF(cx, cy + 11), QPointF(cx, cy + 17))
        p.drawLine(QPointF(cx - 7, cy + 17), QPointF(cx + 7, cy + 17))

        if self.muted:
            p.setPen(QPen(qcol(C.MUTED_C), 2.4, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(cx - 16, cy + 16), QPointF(cx + 16, cy - 16))
        p.end()


class HudCanvas(QWidget):
    """The reactor. Concentric arc banks, a node-network field behind them and
    a core plate carrying the assistant's name and state.

    The animation state steps at 60 Hz but the paint is throttled when nothing
    is happening — the drawing is heavy and an idle reactor used to pin a core."""

    def __init__(self, face_path: str, assistant_name: str = "SYRA", parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMinimumSize(340, 340)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.muted    = False
        self.speaking = False
        self.state    = "INITIALISING"
        self._assistant_name = assistant_name

        self._tick       = 0
        self._scale      = 1.0
        self._tgt_scale  = 1.0
        self._halo       = 55.0
        self._tgt_halo   = 55.0
        self._last_t     = time.time()
        self._scan       = 0.0
        self._scan2      = 180.0
        self._rings      = [0.0, 120.0, 240.0, 60.0, 300.0]
        self._pulses: list[float] = [0.0, 50.0, 100.0]
        self._blink      = True
        self._blink_tick = 0
        self._particles: list[list[float]] = []
        self._face_px: QPixmap | None = None
        # Rescaled-face cache: the smooth rescale is expensive, so we keep the
        # last result and only rebuild it when the (quantised) size changes.
        self._face_cache: QPixmap | None = None
        self._face_cache_sz = -1
        # Static node-network layer, pre-rendered once per size/theme into a
        # pixmap so paintEvent blits it in one call instead of re-plotting
        # hundreds of nodes and edges every 16 ms.
        self._net_cache: QPixmap | None = None
        self._net_key = None
        # Repaint throttle counter (idle frames drop to ~20 Hz — see _step()).
        self._paint_tick = 0
        self._motion_phase = 0.0
        self._load_face(face_path)

        # Live audio reactivity: _live_amp is written from the audio threads
        # (0.0–1.0), _amp_disp is the smoothed value the paint code reads.
        self._live_amp  = 0.0
        self._amp_disp  = 0.0
        self._base_scale = 1.0    # slow "breathing" target; amp is added per-frame
        self._base_halo  = 55.0

        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._tmr.start(7)   # ~144 Hz for ultra-smooth animations

    # ── audio in ─────────────────────────────────────────────────────────────
    def set_audio_level(self, level: float) -> None:
        """Thread-safe entry point for the audio threads. Stores the louder of
        the incoming level and the current value so brief gaps between chunks
        don't make the waveform stutter; _step() decays it back down."""
        try:
            lv = float(level)
        except (TypeError, ValueError):
            return
        if lv < 0.0:
            lv = 0.0
        elif lv > 1.0:
            lv = 1.0
        if lv > self._live_amp:
            self._live_amp = lv

    def audio_level(self) -> float:
        """The smoothed level, for the side panels that draw their own traces."""
        return self._amp_disp

    def _load_face(self, path: str):
        try:
            from PIL import Image, ImageDraw
            import io
            img = Image.open(path).convert("RGBA")
            sz  = min(img.size)
            img = img.resize((sz, sz), Image.LANCZOS)
            mk  = Image.new("L", (sz, sz), 0)
            ImageDraw.Draw(mk).ellipse((2, 2, sz - 2, sz - 2), fill=255)
            img.putalpha(mk)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            px = QPixmap(); px.loadFromData(buf.getvalue())
            self._face_px = px
        except Exception:
            self._face_px = None
        # New source image → drop the rescaled cache so it rebuilds on next paint.
        self._face_cache    = None
        self._face_cache_sz = -1

    def _make_network(self, W: int, H: int) -> QPixmap:
        """Pre-render the node field: points scattered in the annulus around the
        reactor, joined to their near neighbours. Seeded so it is stable across
        rebuilds — the field should not reshuffle when the window is resized."""
        pm = QPixmap(max(1, W), max(1, H))
        pm.fill(Qt.GlobalColor.transparent)
        gp = QPainter(pm)
        gp.setRenderHint(QPainter.RenderHint.Antialiasing)

        rnd = random.Random(0xA5CE)
        cx, cy = W / 2, H / 2
        fw = min(W, H)
        r_in, r_out = fw * 0.40, max(fw * 0.40, min(W, H) * 0.72)

        nodes: list[tuple[float, float, float]] = []
        for _ in range(120):
            ang = rnd.uniform(0, 2 * math.pi)
            rad = rnd.uniform(r_in, r_out)
            x, y = cx + math.cos(ang) * rad, cy + math.sin(ang) * rad
            if -20 < x < W + 20 and -20 < y < H + 20:
                nodes.append((x, y, rnd.uniform(0.6, 2.2)))

        gp.setPen(QPen(qcol(C.PRI, 26), 1))
        for i, (x1, y1, _s) in enumerate(nodes):
            for x2, y2, _s2 in nodes[i + 1:]:
                d = math.hypot(x1 - x2, y1 - y2)
                if d < fw * 0.13:
                    gp.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        gp.setPen(Qt.PenStyle.NoPen)
        for x, y, s in nodes:
            gp.setBrush(QBrush(qcol(C.PRI, 70 if s < 1.4 else 130)))
            gp.drawEllipse(QPointF(x, y), s, s)
        gp.end()
        return pm

    def _step(self):
        self._tick += 1
        self._motion_phase = (self._motion_phase + 0.018) % (2 * math.pi)
        now = time.time()

        # ── Live audio reactivity ────────────────────────────────────────────
        # Audio threads push peaks into _live_amp; decay it toward silence so
        # gaps between chunks fade out instead of freezing, then smooth it.
        self._live_amp *= 0.86
        self._amp_disp += (self._live_amp - self._amp_disp) * 0.45
        amp = self._amp_disp

        # Slow "breathing" base target (random shimmer), refreshed on a timer.
        if now - self._last_t > (0.12 if self.speaking else 0.5):
            if self.speaking:
                self._base_scale = 1.03
                self._base_halo  = 122.0
            elif self.muted:
                self._base_scale = random.uniform(0.998, 1.002)
                self._base_halo  = random.uniform(15, 28)
            else:
                self._base_scale = random.uniform(1.001, 1.008)
                self._base_halo  = random.uniform(48, 68)
            self._last_t = now

        # Every frame, the live audio level lifts the target on top of the base
        # — this is what makes the core visibly pulse to the actual voice.
        if self.muted:
            self._tgt_scale, self._tgt_halo = self._base_scale, self._base_halo
        elif self.speaking:
            self._tgt_scale = self._base_scale + amp * 0.13
            self._tgt_halo  = self._base_halo  + amp * 95.0
        else:
            self._tgt_scale = self._base_scale + amp * 0.06
            self._tgt_halo  = self._base_halo  + amp * 75.0

        sp = 0.38 if self.speaking else (0.30 if amp > 0.02 else 0.15)
        self._scale += (self._tgt_scale - self._scale) * sp
        self._halo  += (self._tgt_halo  - self._halo)  * sp

        # Rings/scanners spin faster while speaking, reacting to loudness.
        boost  = 1.0 + amp * 1.6
        speeds = ([1.3, -0.9, 2.0, -1.5, 0.7] if self.speaking
                  else [0.55, -0.35, 0.9, -0.6, 0.28])
        for i, spd in enumerate(speeds):
            self._rings[i] = (self._rings[i] + spd * boost) % 360

        self._scan  = (self._scan  + (3.0 if self.speaking else 1.3) * boost) % 360
        self._scan2 = (self._scan2 + (-2.0 if self.speaking else -0.75) * boost) % 360

        fw  = min(self.width(), self.height())
        lim = fw * 0.74
        spd = 4.2 if self.speaking else 2.0
        self._pulses = [r + spd for r in self._pulses if r + spd < lim]
        if len(self._pulses) < 3 and random.random() < (0.07 if self.speaking else 0.025):
            self._pulses.append(0.0)

        if self.speaking and random.random() < 0.28:
            cx, cy = self.width() / 2, self.height() / 2
            ang = random.uniform(0, 2 * math.pi)
            r_s = fw * 0.28
            self._particles.append([
                cx + math.cos(ang) * r_s, cy + math.sin(ang) * r_s,
                math.cos(ang) * random.uniform(0.9, 2.4),
                math.sin(ang) * random.uniform(0.9, 2.4) - 0.4, 1.0,
            ])
        self._particles = [
            [p[0]+p[2], p[1]+p[3], p[2]*0.97, p[3]*0.97, p[4]-0.028]
            for p in self._particles if p[4] > 0
        ]

        self._blink_tick += 1
        if self._blink_tick >= 38:
            self._blink = not self._blink
            self._blink_tick = 0
            _blinked = True
        else:
            _blinked = False

        # Repaint throttling — advancing the animation state above is cheap at
        # 60 Hz, but the paint is heavy. Repaint every frame while something is
        # actually happening (speaking, audio, thinking) or when the blink
        # toggles; otherwise drop to ~20 Hz so an idle reactor stops pinning a
        # CPU core. The visuals stay smooth because the state keeps stepping.
        self._paint_tick = (self._paint_tick + 1) % 3
        active = (self.speaking or amp > 0.02
                  or self.state in ("THINKING", "PROCESSING"))
        if active or _blinked or self._paint_tick == 0:
            self.update()

    # ── drawing helpers ──────────────────────────────────────────────────────
    def _arc_bank(self, p: QPainter, cx, cy, r, base_deg, segments, width, col):
        """One ring of broken arcs. `segments` is a list of (start, length) in
        degrees relative to the ring's own rotation."""
        rect = QRectF(cx - r, cy - r, r * 2, r * 2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(col, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        for start, length in segments:
            p.drawArc(rect, int((base_deg + start) * 16), int(length * 16))

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():      # device not ready (e.g. 0-size during layout) — skip cleanly
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), qcol(C.BG))

        W, H = self.width(), self.height()
        cx, cy = W / 2, H / 2
        fw = min(W, H)
        accent = C.MUTED_C if self.muted else C.PRI

        # node network — blitted from a cached layer; rebuilt only when the size
        # or the theme's primary colour changes (so live re-theming still works).
        _nkey = (W, H, C.PRI)
        if self._net_cache is None or self._net_key != _nkey:
            self._net_cache = self._make_network(W, H)
            self._net_key   = _nkey
        p.drawPixmap(0, 0, self._net_cache)

        # ambient core glow
        glow = QRadialGradient(QPointF(cx, cy), fw * 0.52)
        glow.setColorAt(0.0, qcol(accent, min(120, int(self._halo * 0.75))))
        glow.setColorAt(0.45, qcol(accent, min(48, int(self._halo * 0.3))))
        glow.setColorAt(1.0, qcol(accent, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QPointF(cx, cy), fw * 0.52, fw * 0.52)

        # outer graticule: thin circle + degree ticks + labels
        r_out = fw * 0.485
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(qcol(accent, 70), 1))
        p.drawEllipse(QPointF(cx, cy), r_out, r_out)
        p.drawEllipse(QPointF(cx, cy), r_out * 0.94, r_out * 0.94)

        p.setPen(QPen(qcol(accent, 120), 1))
        for deg in range(0, 360, 5):
            rad = math.radians(deg)
            inn = r_out * (0.955 if deg % 30 else 0.925)
            p.drawLine(
                QPointF(cx + r_out * 0.99 * math.cos(rad), cy - r_out * 0.99 * math.sin(rad)),
                QPointF(cx + inn * math.cos(rad), cy - inn * math.sin(rad)),
            )

        p.setFont(_mono(6))
        p.setPen(QPen(qcol(C.TEXT_DIM, 190), 1))
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            lr  = r_out * 1.035
            p.drawText(QRectF(cx + lr * math.cos(rad) - 18,
                              cy - lr * math.sin(rad) - 7, 36, 14),
                       Qt.AlignmentFlag.AlignCenter, f"{deg:03d}°")

        # pulse rings
        for pr in self._pulses:
            a   = max(0, int(150 * (1.0 - pr / (fw * 0.74))))
            p.setPen(QPen(qcol(accent, a), 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), pr, pr)

        # ── arc banks ────────────────────────────────────────────────────────
        halo = self._halo
        banks = [
            (0.445, 3.0, [(0, 68), (96, 42), (168, 96), (292, 34)], 0),
            (0.400, 9.0, [(12, 54), (108, 78), (232, 40)],          1),
            (0.352, 2.0, [(0, 120), (150, 60), (240, 84)],          2),
            (0.305, 6.0, [(40, 96), (168, 52), (250, 70)],          3),
            (0.258, 1.6, [(0, 340)],                                4),
        ]
        for frac, wdt, segs, idx in banks:
            a_val = max(30, min(255, int(90 + halo * (0.9 - idx * 0.12))))
            self._arc_bank(p, cx, cy, fw * frac, self._rings[idx], segs,
                           wdt * (1.0 + self._amp_disp * 0.35), qcol(accent, a_val))

        # sweeping scanners
        sr = fw * 0.462
        sa = min(230, int(80 + halo))
        ex = 75 if self.speaking else 44
        srect = QRectF(cx - sr, cy - sr, sr * 2, sr * 2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(qcol(accent, sa), 2.2))
        p.drawArc(srect, int(self._scan * 16), int(ex * 16))
        p.setPen(QPen(qcol(C.ACC, sa // 2), 1.4))
        p.drawArc(srect, int(self._scan2 * 16), int(ex * 16))

        p.setFont(_mono(max(9, int(fw * 0.024)), True))
        p.setPen(QPen(qcol(C.WHITE, 235), 1))
        p.drawText(QRectF(0, H * 0.045, W, 18),
                   Qt.AlignmentFlag.AlignCenter, f"{self._assistant_name.upper()} AI")
        p.setFont(_mono(max(7, int(fw * 0.015))))
        p.setPen(QPen(qcol(C.ACC2, 220), 1))
        p.drawText(QRectF(0, H * 0.045 + 17, W, 14),
                   Qt.AlignmentFlag.AlignCenter, "VOICE MODE • REALTIME")

        # ── core plate ───────────────────────────────────────────────────────
        r_core = fw * 0.215 * self._scale
        plate = QRadialGradient(QPointF(cx, cy - r_core * 0.35), r_core * 1.7)
        plate.setColorAt(0.0, qcol(C.CARD_HI, 255))
        plate.setColorAt(0.7, qcol(C.PANEL, 252))
        plate.setColorAt(1.0, qcol(C.BG, 250))
        p.setPen(QPen(qcol(accent, 170), 1.4))
        p.setBrush(QBrush(plate))
        p.drawEllipse(QPointF(cx, cy), r_core, r_core)
        p.setPen(QPen(qcol(accent, 60), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), r_core * 0.88, r_core * 0.88)

        name = self._assistant_name.upper()
        if self._face_px:
            fsz = int(r_core * 1.7)
            # Quantise the target size so the expensive smooth rescale only runs
            # when it visibly changes — not on every 1 px "breathing" step.
            q_sz = max(1, (fsz // 4) * 4)
            if self._face_cache is None or self._face_cache_sz != q_sz:
                self._face_cache = self._face_px.scaled(
                    q_sz, q_sz,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self._face_cache_sz = q_sz
            scaled = self._face_cache
            float_y = math.sin(self._motion_phase) * (2.5 + self._amp_disp * 1.5)
            float_x = math.cos(self._motion_phase * 0.5) * 1.2
            tilt = math.sin(self._motion_phase * 0.65) * 0.55
            p.save()
            p.translate(cx + float_x, cy + float_y)
            p.rotate(tilt)
            p.drawPixmap(QPointF(-scaled.width() / 2, -scaled.height() / 2), scaled)
            p.restore()
        else:
            p.setFont(_mono(max(6, int(fw * 0.019))))
            p.setPen(QPen(qcol(C.TEXT_DIM), 1))
            p.drawText(QRectF(cx - r_core, cy - r_core * 0.62, r_core * 2, 16),
                       Qt.AlignmentFlag.AlignCenter, f"{name} CORE • 144Hz")

            title = QFont(_mono(max(14, int(fw * 0.072)), True))
            title.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, fw * 0.006)
            p.setFont(title)
            grad = QLinearGradient(cx - r_core, cy, cx + r_core, cy)
            grad.setColorAt(0.0, qcol(C.WHITE))
            grad.setColorAt(0.5, qcol(C.TEXT))
            grad.setColorAt(1.0, qcol(C.WHITE))
            p.setPen(QPen(QBrush(grad), 1))
            p.drawText(QRectF(cx - r_core, cy - r_core * 0.30, r_core * 2, r_core * 0.7),
                       Qt.AlignmentFlag.AlignCenter, name[:9])

        # state lines under the name
        if self.muted:
            s_txt, s_col = "MUTED", qcol(C.MUTED_C)
        elif self.speaking:
            s_txt, s_col = "SPEAKING", qcol(C.ACC)
        elif self.state in ("THINKING", "PROCESSING"):
            s_txt, s_col = self.state, qcol(C.ACC2)
        elif self.state == "LISTENING":
            s_txt, s_col = "ONLINE • 144Hz", qcol(C.GREEN)
        else:
            s_txt, s_col = self.state, qcol(C.PRI)

        p.setFont(_mono(max(7, int(fw * 0.023)), True))
        p.setPen(QPen(s_col, 1))
        p.drawText(QRectF(cx - r_core, cy + r_core * 0.86, r_core * 2, 18),
                   Qt.AlignmentFlag.AlignCenter, s_txt)

        p.setFont(_mono(max(6, int(fw * 0.0165))))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        sub = "VOICE MODE • REALTIME" if not self.muted else "MICROPHONE OFF"
        p.drawText(QRectF(cx - r_core, cy + r_core * 1.08, r_core * 2, 14),
                   Qt.AlignmentFlag.AlignCenter, sub)

        # particles
        for pt in self._particles:
            a = max(0, min(255, int(pt[4] * 255)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(qcol(accent, a)))
            p.drawEllipse(QPointF(pt[0], pt[1]), 2.2, 2.2)

        # corner brackets frame the whole reactor area
        bl = 22
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(qcol(accent, 150), 1.6))
        m = 10
        for bx, by, dx, dy in ((m, m, 1, 1), (W - m, m, -1, 1),
                               (m, H - m, 1, -1), (W - m, H - m, -1, -1)):
            p.drawLine(QPointF(bx, by), QPointF(bx + dx * bl, by))
            p.drawLine(QPointF(bx, by), QPointF(bx, by + dy * bl))

        p.end()   # end deterministically so the backing store never flushes an active painter


class MetricBar(QWidget):
    """Compact labelled bar. The rails use the richer cards above, but this is
    still the right shape for a one-line readout, and it keeps the older
    metric-widget API intact for anything wired to it."""

    def __init__(self, label: str, color: str = C.PRI, parent=None):
        super().__init__(parent)
        self._label = label
        self._color = color
        self._value = 0.0       # 0–100
        self._text  = "--"
        self.setFixedHeight(34)
        self.setMinimumWidth(80)

    def set_value(self, pct: float, text: str):
        v = max(0.0, min(100.0, pct))
        if v == self._value and text == self._text:
            return          # unchanged — skip the repaint
        self._value = v
        self._text  = text
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()

        p.setBrush(QBrush(qcol(C.PANEL2)))
        p.setPen(QPen(qcol(C.BORDER_A), 1))
        p.drawRoundedRect(QRectF(1, 1, W - 2, H - 2), 4, 4)

        bar_h, bar_x = 4, 6
        bar_y  = H - bar_h - 5
        bar_w  = W - 12
        fill_w = int(bar_w * self._value / 100)

        p.setBrush(QBrush(qcol(C.BAR_BG)))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 2, 2)

        if self._value > 85:
            bar_col = qcol(C.RED)
        elif self._value > 65:
            bar_col = qcol(C.ACC)
        else:
            bar_col = qcol(self._color)

        if fill_w > 0:
            p.setBrush(QBrush(bar_col))
            p.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, bar_h), 2, 2)

        p.setFont(_mono(7, True))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(8, 4, 50, 14),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._label)

        p.setFont(_mono(9, True))
        p.setPen(QPen(bar_col if self._text != "--" else qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(0, 3, W - 6, 16),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._text)
        p.end()


# ─────────────────────────────────────────────────────────────────────────────
#  Window chrome — header plate, load meter, footer status
# ─────────────────────────────────────────────────────────────────────────────

class LogoMark(QWidget):
    """The SYRA emblem in the title bar, with a rotating cyber neon halo."""

    def __init__(self, size: int = 34, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._a = 0.0
        self._pixmap = None
        face_file = Path(__file__).resolve().parent / "assets" / "syra_logo.png"
        if face_file.exists():
            try:
                from PIL import Image, ImageDraw
                import io
                img = Image.open(face_file).convert("RGBA")
                sz = min(img.size)
                img = img.resize((size - 4, size - 4), Image.LANCZOS)
                mk = Image.new("L", (size - 4, size - 4), 0)
                ImageDraw.Draw(mk).ellipse((0, 0, size - 4, size - 4), fill=255)
                img.putalpha(mk)
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                px = QPixmap()
                px.loadFromData(buf.getvalue())
                self._pixmap = px
            except Exception:
                self._pixmap = None

        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._spin)
        self._tmr.start(7)   # ~144 Hz header logo spin

    def _spin(self):
        self._a = (self._a + 2.2) % 360
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(2.0, 2.0, self.width() - 4, self.height() - 4)
        c = r.center()

        # Outer rotating anime neon halo
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(qcol(C.PRI, 240), 1.8))
        p.drawArc(r, int(self._a * 16), 110 * 16)
        p.setPen(QPen(qcol(C.ACC, 240), 1.8))
        p.drawArc(r, int((self._a + 180) * 16), 110 * 16)

        if self._pixmap:
            p.drawPixmap(int(c.x() - self._pixmap.width() / 2),
                         int(c.y() - self._pixmap.height() / 2),
                         self._pixmap)
        else:
            p.setBrush(QBrush(qcol(C.DARK)))
            p.setPen(QPen(qcol(C.PRI, 180), 1.4))
            p.drawEllipse(r.adjusted(3, 3, -3, -3))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(qcol(C.ACC)))
            p.drawEllipse(c, r.width() * 0.16, r.width() * 0.16)
        p.end()


class ClockPlate(QWidget):
    """The angled plate that carries the time. It juts below the header line,
    which is what makes the top edge feel like a machined panel rather than a
    toolbar."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(292, 48)
        self._time = "--:--:--"
        self._date = ""

    def set_time(self, t: str, d: str):
        self._time, self._date = t, d
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        cut = 26
        poly = QPolygonF([
            QPointF(0, 0), QPointF(W, 0), QPointF(W - cut, H),
            QPointF(cut, H),
        ])
        g = QLinearGradient(0, 0, 0, H)
        g.setColorAt(0.0, qcol(C.CARD_HI, 235))
        g.setColorAt(1.0, qcol(C.DARK, 245))
        p.setBrush(QBrush(g))
        p.setPen(QPen(qcol(C.BORDER_B, 220), 1.3))
        p.drawPolygon(poly)

        f = _mono(19, True)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.4)
        p.setFont(f)
        p.setPen(QPen(qcol(C.WHITE), 1))
        p.drawText(QRectF(0, 3, W, H - 18), Qt.AlignmentFlag.AlignCenter, self._time)

        p.setFont(_mono(7))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(0, H - 17, W, 14), Qt.AlignmentFlag.AlignCenter, self._date)
        p.end()


class LoadMeter(QWidget):
    """Header readout: a caption, a percentage and a thin bar underneath.
    Used for the global system load, which is the one number worth carrying at
    the top of the window."""

    def __init__(self, caption: str, width: int = 150, parent=None):
        super().__init__(parent)
        self._caption = caption
        self._value = 0.0
        self.setFixedSize(width, 34)

    def set_value(self, pct: float):
        v = max(0.0, min(100.0, pct))
        if abs(v - self._value) < 0.5:
            return
        self._value = v
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        W, H = self.width(), self.height()
        p.setFont(_mono(8))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(0, 2, W - 34, 14),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self._caption)
        p.setFont(_mono(9, True))
        p.setPen(QPen(qcol(C.WHITE), 1))
        p.drawText(QRectF(W - 40, 2, 40, 14),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   f"{self._value:.0f}%")

        y = H - 9
        p.fillRect(QRectF(0, y, W, 3), qcol(C.BAR_BG))
        col = qcol(C.RED) if self._value > 85 else (
              qcol(C.ACC) if self._value > 65 else qcol(C.PRI))
        p.fillRect(QRectF(0, y, W * self._value / 100.0, 3), col)
        p.end()


class StatusStrip(QWidget):
    """Footer state readout. All four states stay visible and the live one is
    bracketed — you can see at a glance what the assistant can be doing, not
    only what it is doing."""

    _STATES = ("LISTENING", "THINKING", "SPEAKING", "IDLE")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._state = "IDLE"
        self.setFixedHeight(30)
        self.setMinimumWidth(360)

    def set_state(self, state: str):
        s = (state or "").upper()
        if s in ("PROCESSING",):
            s = "THINKING"
        if s in ("MUTED", "INITIALISING", "OFFLINE"):
            s = "IDLE"
        if s not in self._STATES:
            s = "IDLE"
        if s == self._state:
            return
        self._state = s
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        p.setBrush(QBrush(qcol(C.CARD, 220)))
        p.setPen(QPen(qcol(C.BORDER_A, 200), 1))
        p.drawRoundedRect(QRectF(0.5, 0.5, W - 1, H - 1), 4, 4)

        x = 12
        p.setFont(_mono(9, True))
        p.setPen(QPen(qcol(C.TEXT_MED), 1))
        cap = "STATUS:"
        p.drawText(QRectF(x, 0, 70, H),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, cap)
        x += 62

        colour = {"LISTENING": C.GREEN, "THINKING": C.ACC2,
                  "SPEAKING": C.ACC, "IDLE": C.TEXT_DIM}
        for i, s in enumerate(self._STATES):
            live = (s == self._state)
            txt = f"● {s}" if live else s
            p.setFont(_mono(9, live))
            w = p.fontMetrics().horizontalAdvance(txt) + 8
            if live:
                p.setBrush(QBrush(qcol(colour[s], 38)))
                p.setPen(QPen(qcol(colour[s], 180), 1))
                p.drawRoundedRect(QRectF(x - 4, 4, w + 6, H - 8), 6, 6)
            p.setPen(QPen(qcol(colour[s] if live else C.TEXT_DIM), 1))
            p.drawText(QRectF(x, 0, w, H),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, txt)
            x += w + (4 if live else 0)
            if i < len(self._STATES) - 1:
                p.setPen(QPen(qcol(C.BORDER_B), 1))
                p.setFont(_mono(9))
                p.drawText(QRectF(x, 0, 14, H), Qt.AlignmentFlag.AlignCenter, "•")
                x += 14
        p.end()


class LogWidget(QTextEdit):
    _sig = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        # Cap scrollback so an hours-long session can't grow the document
        # without bound — keeps memory flat and every insert cheap. Oldest
        # lines drop off the top automatically.
        self.document().setMaximumBlockCount(600)
        self.setFont(_mono(9))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet(f"""
            QTextEdit {{
                background: {C.DARK};
                color: {C.TEXT};
                border: 1px solid {C.BORDER};
                border-radius: 3px;
                padding: 6px 8px;
                selection-background-color: {C.PRI_GHO};
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 6px;
                border: none;
            }}
            QScrollBar::handle:vertical {{
                background: {C.BORDER_B};
                border-radius: 3px;
                min-height: 20px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0; border: none;
            }}
        """)
        self._queue: list[str] = []
        self._typing  = False
        self._text    = ""
        self._pos     = 0
        self._tag     = "sys"
        self._ai_name_lc = "syra"   # updated when assistant name changes
        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._sig.connect(self._enqueue)

    def append_log(self, text: str):
        self._sig.emit(text)

    def _enqueue(self, text: str):
        self._queue.append(text)
        if not self._typing:
            self._next()

    def _next(self):
        if not self._queue:
            self._typing = False
            return
        self._typing = True
        self._text   = self._queue.pop(0)
        self._pos    = 0
        tl = self._text.lower()
        _ai_pfx = f"{self._ai_name_lc}:"
        if   tl.startswith("you:"):                              self._tag = "you"
        elif tl.startswith(_ai_pfx) or tl.startswith("jarvis:"): self._tag = "ai"
        elif tl.startswith("file:"):                             self._tag = "file"
        elif "err" in tl:                                        self._tag = "err"
        else:                                                    self._tag = "sys"
        self._tmr.start(6)

    def _step(self):
        if self._pos < len(self._text):
            ch  = self._text[self._pos]
            cur = self.textCursor()
            fmt = cur.charFormat()
            col = {
                "you":  qcol(C.WHITE),
                "ai":   qcol(C.PRI),
                "err":  qcol(C.RED),
                "file": qcol(C.GREEN),
                "sys":  qcol(C.ACC2),
            }.get(self._tag, qcol(C.TEXT))
            fmt.setForeground(QBrush(col))
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText(ch, fmt)
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            self._pos += 1
        else:
            self._tmr.stop()
            cur = self.textCursor()
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText("\n")
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            QTimer.singleShot(20, self._next)


_FILE_ICONS = {
    "image":   ("🖼", "#00d4ff"), "video":   ("🎬", "#ff6b00"),
    "audio":   ("🎵", "#cc44ff"), "pdf":     ("📄", "#ff4444"),
    "word":    ("📝", "#4488ff"), "excel":   ("📊", "#44bb44"),
    "code":    ("💻", "#ffcc00"), "archive": ("📦", "#ff8844"),
    "pptx":    ("📊", "#ff6622"), "text":    ("📃", "#aaaaaa"),
    "data":    ("🔧", "#88ddff"), "unknown": ("📎", "#888888"),
}
_EXT_TO_CAT = {
    **dict.fromkeys(["jpg","jpeg","png","gif","webp","bmp","tiff","svg","ico"], "image"),
    **dict.fromkeys(["mp4","avi","mov","mkv","wmv","flv","webm","m4v"],         "video"),
    **dict.fromkeys(["mp3","wav","ogg","m4a","aac","flac","wma","opus"],        "audio"),
    **dict.fromkeys(["pdf"],                                                     "pdf"),
    **dict.fromkeys(["doc","docx"],                                              "word"),
    **dict.fromkeys(["xls","xlsx","ods"],                                        "excel"),
    **dict.fromkeys(["ppt","pptx"],                                              "pptx"),
    **dict.fromkeys(["py","js","ts","jsx","tsx","html","css","java","c","cpp",
                     "cs","go","rs","rb","php","swift","kt","sh","sql","lua"],   "code"),
    **dict.fromkeys(["zip","rar","tar","gz","7z","bz2","xz"],                   "archive"),
    **dict.fromkeys(["txt","md","rst","log"],                                    "text"),
    **dict.fromkeys(["csv","tsv","json","xml"],                                  "data"),
}


def _file_category(path: Path) -> str:
    return _EXT_TO_CAT.get(path.suffix.lower().lstrip("."), "unknown")


def _fmt_size(size: int) -> str:
    if   size < 1024:    return f"{size} B"
    elif size < 1024**2: return f"{size/1024:.1f} KB"
    elif size < 1024**3: return f"{size/1024**2:.1f} MB"
    else:                return f"{size/1024**3:.1f} GB"


class FileDropZone(QWidget):
    file_selected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(84)
        self._current_file: str | None = None
        self._hovering  = False
        self._drag_over = False
        self._dash_offset = 0.0
        self._anim_tmr = QTimer(self)
        self._anim_tmr.timeout.connect(self._animate)
        self._anim_tmr.start(40)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._canvas = _DropCanvas(self)
        layout.addWidget(self._canvas)

    def _animate(self):
        # The marching-ants dashed border is only meaningful while the user is
        # hovering or dragging a file over the zone. When idle, skip the repaint
        # entirely instead of redrawing the whole zone 25×/s forever — that idle
        # repaint held the GIL and stole time from the audio/response threads.
        if not (self._hovering or self._drag_over):
            return
        self._dash_offset = (self._dash_offset + 0.8) % 20
        self._canvas.update()

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._drag_over = True; self._canvas.update()

    def dragLeaveEvent(self, e):
        self._drag_over = False; self._canvas.update()

    def dropEvent(self, e: QDropEvent):
        self._drag_over = False
        urls = e.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if Path(path).is_file():
                self._set_file(path)
        self._canvas.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._browse()

    def enterEvent(self, e):
        self._hovering = True; self._canvas.update()

    def leaveEvent(self, e):
        self._hovering = False; self._canvas.update()

    def current_file(self) -> str | None:
        return self._current_file

    def clear_file(self):
        self._current_file = None; self._canvas.update()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select a file", str(Path.home()),
            "All Files (*.*);;"
            "Images (*.jpg *.jpeg *.png *.gif *.webp *.bmp *.svg);;"
            "Documents (*.pdf *.docx *.txt *.md *.pptx);;"
            "Data (*.csv *.xlsx *.json *.xml);;"
            "Code (*.py *.js *.ts *.html *.css *.java *.cpp *.go);;"
            "Audio (*.mp3 *.wav *.ogg *.m4a *.aac *.flac);;"
            "Video (*.mp4 *.avi *.mov *.mkv *.wmv *.webm);;"
            "Archives (*.zip *.rar *.tar *.gz *.7z)",
        )
        if path:
            self._set_file(path)

    def _set_file(self, path: str):
        self._current_file = path
        self._canvas.update()
        self.file_selected.emit(path)


class _DropCanvas(QWidget):
    def __init__(self, zone: FileDropZone):
        super().__init__(zone)
        self._z = zone

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        z    = self._z
        W, H = self.width(), self.height()
        pad  = 3
        rect = QRectF(pad, pad, W - pad * 2, H - pad * 2)

        bg_col = qcol(C.CARD_HI if z._drag_over else (C.CARD if z._hovering else C.DARK))
        p.setBrush(QBrush(bg_col)); p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, 4, 4)

        if z._current_file:   border_col = qcol(C.GREEN, 200)
        elif z._drag_over:    border_col = qcol(C.PRI, 230)
        elif z._hovering:     border_col = qcol(C.BORDER_B, 200)
        else:                 border_col = qcol(C.BORDER, 160)

        pen = QPen(border_col, 1.3, Qt.PenStyle.DashLine)
        pen.setDashOffset(z._dash_offset)
        p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 4, 4)

        if z._current_file:   self._paint_file(p, W, H)
        elif z._drag_over:    self._paint_drag_over(p, W, H)
        else:                 self._paint_idle(p, W, H, z._hovering)
        p.end()

    def _paint_idle(self, p, W, H, hover):
        cx, cy = W / 2, H / 2
        col = qcol(C.PRI_DIM if not hover else C.PRI)
        p.setPen(QPen(col, 1.8)); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(cx, cy - 18), QPointF(cx, cy - 2))
        p.drawLine(QPointF(cx - 7, cy - 11), QPointF(cx, cy - 18))
        p.drawLine(QPointF(cx + 7, cy - 11), QPointF(cx, cy - 18))
        p.drawLine(QPointF(cx - 13, cy - 2), QPointF(cx + 13, cy - 2))
        p.setFont(_mono(8))
        p.setPen(QPen(qcol(C.PRI_DIM if not hover else C.TEXT), 1))
        p.drawText(QRectF(0, cy + 2, W, 15), Qt.AlignmentFlag.AlignCenter,
                   "Drop a file here, or click to browse")
        p.setFont(_mono(8))
        p.setPen(QPen(qcol(C.TEXT_MED, 220), 1))
        p.drawText(QRectF(0, cy + 17, W, 13), Qt.AlignmentFlag.AlignCenter,
                   "Images · Video · Audio · PDF · Documents · Code · Data")

    def _paint_drag_over(self, p, W, H):
        cx, cy = W / 2, H / 2
        p.setFont(QFont("Courier New", 18))
        p.setPen(QPen(qcol(C.PRI), 1))
        p.drawText(QRectF(0, cy - 26, W, 30), Qt.AlignmentFlag.AlignCenter, "⬇")
        p.setFont(_mono(8, True))
        p.drawText(QRectF(0, cy + 6, W, 16), Qt.AlignmentFlag.AlignCenter,
                   "Release to load")

    def _paint_file(self, p, W, H):
        path = Path(self._z._current_file)
        cat  = _file_category(path)
        icon, icon_col = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        try:
            size_str = _fmt_size(path.stat().st_size)
        except OSError:
            size_str = "—"
        ext_str  = path.suffix.upper().lstrip(".") or "FILE"

        block_x, block_w = 8, 48
        p.setFont(QFont("Segoe UI Emoji", 19) if _OS == "Windows" else QFont("Arial", 19))
        p.setPen(QPen(qcol(icon_col), 1))
        p.drawText(QRectF(block_x, 0, block_w, H), Qt.AlignmentFlag.AlignCenter, icon)

        tx = block_x + block_w + 4
        tw = W - tx - 34

        p.setFont(_mono(8, True))
        p.setPen(QPen(qcol(C.WHITE), 1))
        name = path.name if len(path.name) <= 30 else path.name[:27] + "..."
        p.drawText(QRectF(tx, H * 0.16, tw, 15),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)

        p.setFont(_mono(7))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(tx, H * 0.16 + 16, tw, 13),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   f"{ext_str}  ·  {size_str}")

        p.setFont(_mono(6))
        p.setPen(QPen(qcol(C.PRI_DIM, 190), 1))
        par = str(path.parent)
        if len(par) > 38: par = "…" + par[-37:]
        p.drawText(QRectF(tx, H * 0.16 + 30, tw, 12),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, par)

        p.setFont(_mono(9, True))
        p.setPen(QPen(qcol(C.RED, 190), 1))
        p.drawText(QRectF(W - 30, 0, 26, H), Qt.AlignmentFlag.AlignCenter, "✕")

    def mousePressEvent(self, e):
        z = self._z
        if z._current_file and e.pos().x() > self.width() - 32:
            z.clear_file()
        else:
            z.mousePressEvent(e)


class _CameraPreview(QWidget):
    """Floating overlay that briefly shows what the camera captured."""

    _W, _H = 244, 188

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            _CameraPreview {{
                background: rgba(0, 6, 10, 242);
                border: 1px solid {C.PRI};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._W)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 5, 6, 6)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        title = QLabel("VISUAL INPUT")
        title.setFont(_mono(7, True))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(title)
        hdr.addStretch()
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(16, 16)
        close_btn.setFont(_mono(8))
        close_btn.setStyleSheet(
            f"color: {C.TEXT_DIM}; background: transparent; border: none;"
        )
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(close_btn)
        lay.addLayout(hdr)

        self._img_lbl = QLabel()
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_lbl.setStyleSheet("background: transparent;")
        lay.addWidget(self._img_lbl)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

        self.hide()

    def show_frame(self, img_bytes: bytes) -> None:
        px = QPixmap()
        px.loadFromData(img_bytes)
        if not px.isNull():
            max_w = self._W - 12
            scaled = px.scaled(
                max_w, 160,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._img_lbl.setPixmap(scaled)
            self._img_lbl.setFixedSize(scaled.width(), scaled.height())
            self.adjustSize()
        self.show()
        self.raise_()
        self._timer.start(6_000)   # auto-dismiss after 6 s


class SetupOverlay(QWidget):
    done = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            SetupOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)

        detected = {"darwin": "mac", "windows": "windows"}.get(
            _OS.lower(), "linux"
        )
        self._sel_os = detected

        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 22, 30, 22)
        layout.setSpacing(8)

        def _lbl(txt, font_size=9, bold=False, color=C.PRI,
                 align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt)
            w.setAlignment(align)
            w.setFont(_mono(font_size, bold))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        layout.addWidget(_lbl("INITIALISATION REQUIRED", 13, True))
        layout.addWidget(_lbl("Set up your assistant before first boot.", 9, color=C.PRI_DIM))
        layout.addSpacing(6)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};"); layout.addWidget(sep)
        layout.addSpacing(4)

        layout.addWidget(_lbl("GEMINI API KEY", 8, color=C.TEXT_DIM,
                               align=Qt.AlignmentFlag.AlignLeft))
        self._key_input = QLineEdit()
        self._key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_input.setPlaceholderText("AIza…")
        self._key_input.setFont(_mono(10))
        self._key_input.setFixedHeight(32)
        self._key_input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        layout.addWidget(self._key_input)
        layout.addSpacing(12)

        sep2 = QFrame(); sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER};"); layout.addWidget(sep2)
        layout.addSpacing(4)

        layout.addWidget(_lbl("OPERATING SYSTEM", 8, color=C.TEXT_DIM,
                               align=Qt.AlignmentFlag.AlignLeft))
        det_name = {"windows": "Windows", "mac": "macOS", "linux": "Linux"}[detected]
        layout.addWidget(_lbl(f"Auto-detected: {det_name}", 8, color=C.ACC2,
                               align=Qt.AlignmentFlag.AlignLeft))

        os_row = QHBoxLayout(); os_row.setSpacing(6)
        self._os_btns: dict[str, QPushButton] = {}
        for key, label in [("windows","⊞  Windows"),("mac","  macOS"),("linux","🐧  Linux")]:
            btn = QPushButton(label)
            btn.setFont(_mono(9, True))
            btn.setFixedHeight(32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, k=key: self._sel(k))
            os_row.addWidget(btn)
            self._os_btns[key] = btn
        layout.addLayout(os_row)
        self._sel(detected)
        layout.addSpacing(12)

        init_btn = QPushButton("▸  INITIALISE SYSTEMS")
        init_btn.setFont(_mono(10, True))
        init_btn.setFixedHeight(36)
        init_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        init_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{
                background: {C.PRI_GHO}; border: 1px solid {C.PRI};
            }}
        """)
        init_btn.clicked.connect(self._submit)
        layout.addWidget(init_btn)

    def _sel(self, key: str):
        self._sel_os = key
        pal = {"windows":(C.PRI,"#001a22"),"mac":(C.ACC2,"#1a1400"),"linux":(C.GREEN,"#001a0d")}
        for k, btn in self._os_btns.items():
            if k == key:
                fg, bg = pal[k]
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: {fg}; color: {bg};
                        border: none; border-radius: 3px; font-weight: bold;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: #000d12; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px;
                    }}
                    QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
                """)

    def _submit(self):
        key = self._key_input.text().strip()
        if not key:
            self._key_input.setStyleSheet(
                self._key_input.styleSheet() +
                f" QLineEdit {{ border: 1px solid {C.RED}; }}"
            )
            return
        self.done.emit(key, self._sel_os)


class HueWheel(QWidget):
    """
    Circular colour picker. The user drags the handle (small white circle)
    around the wheel to choose from ALL hues. The filled circle in the centre
    is a live preview of the selected colour.
    """

    hue_picked    = pyqtSignal(str)   # while dragging (live)
    hue_committed = pyqtSignal(str)   # when the handle is released

    _RING = 16   # ring thickness (px)

    def __init__(self, initial_hex: str = DEFAULT_UI_COLOR, parent=None):
        super().__init__(parent)
        self.setFixedSize(148, 148)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hue  = 0.53
        self._drag = False
        self.set_color(initial_hex)

    # ── API ──────────────────────────────────────────────────────────────────
    def color(self) -> str:
        return QColor.fromHsvF(self._hue, 1.0, 1.0).name()

    def set_color(self, hex_str: str):
        c = QColor((hex_str or "").strip())
        if c.isValid() and c.hsvHueF() >= 0:
            self._hue = c.hsvHueF()
            self.update()

    # ── geometry helpers ─────────────────────────────────────────────────────
    def _ring_rect(self) -> QRectF:
        m = self._RING / 2 + 3
        return QRectF(self.rect()).adjusted(m, m, -m, -m)

    def _hue_from_pos(self, pos: QPointF) -> float:
        c  = QRectF(self.rect()).center()
        dx = pos.x() - c.x()
        dy = c.y() - pos.y()          # screen y goes down — flip to math axis
        ang = math.atan2(dy, dx)      # [-π, π], counter-clockwise
        return (ang / (2 * math.pi)) % 1.0

    # ── drawing ──────────────────────────────────────────────────────────────
    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect   = self._ring_rect()
        center = rect.center()

        grad = QConicalGradient(center, 0)
        for i in range(0, 361, 20):
            grad.setColorAt(i / 360.0, QColor.fromHsvF((i % 360) / 360.0, 1.0, 1.0))
        p.setPen(QPen(QBrush(grad), self._RING))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(rect)

        # centre preview circle
        preview = QColor.fromHsvF(self._hue, 1.0, 1.0)
        inner   = rect.adjusted(30, 30, -30, -30)
        p.setPen(QPen(qcol(C.BORDER_B), 1))
        p.setBrush(QBrush(preview))
        p.drawEllipse(inner)

        # draggable handle
        r   = rect.width() / 2
        ang = self._hue * 2 * math.pi
        hx  = center.x() + r * math.cos(ang)
        hy  = center.y() - r * math.sin(ang)
        p.setPen(QPen(QColor("#00060a"), 2))
        p.setBrush(QBrush(QColor("#ffffff")))
        p.drawEllipse(QPointF(hx, hy), 7.5, 7.5)
        p.end()

    # ── drag handling ────────────────────────────────────────────────────────
    def mousePressEvent(self, e):
        self._drag = True
        self._hue  = self._hue_from_pos(e.position())
        self.update()
        self.hue_picked.emit(self.color())

    def mouseMoveEvent(self, e):
        if self._drag:
            self._hue = self._hue_from_pos(e.position())
            self.update()
            self.hue_picked.emit(self.color())

    def mouseReleaseEvent(self, e):
        if self._drag:
            self._drag = False
            self.hue_committed.emit(self.color())


class CustomizeOverlay(QWidget):
    """Floating overlay — change assistant name, user name, UI colour and voice."""

    saved = pyqtSignal(str, str, str, str)   # assistant_name, user_name, ui_color, voice
    _OW, _OH = 400, 588

    def __init__(self, assistant_name="SYRA", user_name="",
                 ui_color=DEFAULT_UI_COLOR, voice="", parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            CustomizeOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(8)

        def _lbl(txt, fs=9, bold=False, color=C.PRI, align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt); w.setAlignment(align)
            w.setFont(_mono(fs, bold))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        _fs = (f"QLineEdit {{ background: #000d12; color: {C.TEXT}; "
               f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
               f"QLineEdit:focus {{ border: 1px solid {C.PRI}; }}")

        lay.addWidget(_lbl("CUSTOMISE ASSISTANT", 12, True))
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        lay.addWidget(_lbl("ASSISTANT NAME", 8, color=C.TEXT_DIM,
                            align=Qt.AlignmentFlag.AlignLeft))
        self._name_input = QLineEdit(assistant_name)
        self._name_input.setFont(_mono(10))
        self._name_input.setFixedHeight(32)
        self._name_input.setStyleSheet(_fs)
        lay.addWidget(self._name_input)

        lay.addSpacing(4)
        lay.addWidget(_lbl("YOUR NAME  (leave blank for default sir / efendim)", 8,
                            color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._user_input = QLineEdit(user_name)
        self._user_input.setPlaceholderText("e.g.  Tony   (leave blank for auto)")
        self._user_input.setFont(_mono(10))
        self._user_input.setFixedHeight(32)
        self._user_input.setStyleSheet(_fs)
        lay.addWidget(self._user_input)

        # ── Assistant voice — Gemini prebuilt voices ─────────────────────────
        # Names are language-neutral proper nouns, so the row reads the same in
        # every locale. Selecting one and applying rebuilds the Live session.
        from memory.config_manager import AVAILABLE_VOICES, DEFAULT_VOICE
        lay.addSpacing(4)
        lay.addWidget(_lbl("ASSISTANT VOICE", 8, color=C.TEXT_DIM,
                            align=Qt.AlignmentFlag.AlignLeft))
        self._sel_voice   = (voice or DEFAULT_VOICE)
        if self._sel_voice not in AVAILABLE_VOICES:
            self._sel_voice = DEFAULT_VOICE
        self._voice_btns: dict[str, QPushButton] = {}
        voice_row = QHBoxLayout(); voice_row.setSpacing(4)
        for _v in AVAILABLE_VOICES:
            b = QPushButton(_v)
            b.setCheckable(True)
            b.setFixedHeight(28)
            b.setFont(_mono(8, True))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, name=_v: self._on_voice_pick(name))
            self._voice_btns[_v] = b
            voice_row.addWidget(b)
        lay.addLayout(voice_row)
        self._refresh_voice_btns()

        # ── UI colour — colour wheel ─────────────────────────────────────────
        lay.addSpacing(4)
        clr_hdr = QHBoxLayout()
        clr_hdr.addWidget(_lbl("UI COLOUR  —  drag the handle", 8,
                               color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        clr_hdr.addStretch()
        df_btn = QPushButton("DEFAULT")
        df_btn.setFixedSize(64, 20)
        df_btn.setFont(_mono(7, True))
        df_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        df_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        df_btn.clicked.connect(lambda: self._set_color(DEFAULT_UI_COLOR))
        clr_hdr.addWidget(df_btn)
        lay.addLayout(clr_hdr)

        self._initial_color = (ui_color or DEFAULT_UI_COLOR).strip().lower()
        self._sel_color     = self._initial_color
        self.on_preview     = None   # callable(hex) — live preview; MainWindow wires it

        self._wheel = HueWheel(self._sel_color)
        wheel_row = QHBoxLayout()
        wheel_row.addStretch(); wheel_row.addWidget(self._wheel); wheel_row.addStretch()
        lay.addLayout(wheel_row)
        self._wheel.hue_picked.connect(self._on_wheel_pick)
        self._wheel.hue_committed.connect(self._on_wheel_commit)

        self._hex_input = QLineEdit(self._sel_color)
        self._hex_input.setPlaceholderText("#00d4ff   (custom hex colour)")
        self._hex_input.setFont(_mono(10))
        self._hex_input.setFixedHeight(28)
        self._hex_input.setStyleSheet(_fs)
        self._hex_input.textEdited.connect(self._on_hex_edited)
        lay.addWidget(self._hex_input)

        lay.addSpacing(6)
        btn_row = QHBoxLayout(); btn_row.setSpacing(8)

        save_btn = QPushButton("▸  APPLY CHANGES")
        save_btn.setFixedHeight(34)
        save_btn.setFont(_mono(9, True))
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        save_btn.clicked.connect(self._save)
        btn_row.addWidget(save_btn)

        cancel_btn = QPushButton("CANCEL")
        cancel_btn.setFixedHeight(34)
        cancel_btn.setFont(_mono(9))
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        cancel_btn.clicked.connect(self._cancel)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)

    # ── voice selection ──────────────────────────────────────────────────────
    def _on_voice_pick(self, name: str):
        self._sel_voice = name
        self._refresh_voice_btns()

    def _refresh_voice_btns(self):
        """Highlight the selected voice pill; dim the rest."""
        for name, b in self._voice_btns.items():
            on = (name == self._sel_voice)
            b.setChecked(on)
            if on:
                b.setStyleSheet(f"""
                    QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI};
                        border: 1px solid {C.PRI}; border-radius: 3px; }}
                """)
            else:
                b.setStyleSheet(f"""
                    QPushButton {{ background: transparent; color: {C.TEXT_MED};
                        border: 1px solid {C.BORDER}; border-radius: 3px; }}
                    QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
                """)

    # ── colour flow ──────────────────────────────────────────────────────────
    def _set_color(self, hx: str, update_wheel: bool = True, preview: bool = True):
        """Updates the selected colour; hex box + wheel stay in sync, theme is live-previewed."""
        self._sel_color = hx.strip().lower()
        self._hex_input.blockSignals(True)
        self._hex_input.setText(self._sel_color)
        self._hex_input.blockSignals(False)
        if update_wheel:
            self._wheel.set_color(self._sel_color)
        if preview and self.on_preview:
            self.on_preview(self._sel_color)

    def _on_wheel_pick(self, hx: str):
        # While dragging: update the hex box, don't apply the theme yet
        self._sel_color = hx
        self._hex_input.blockSignals(True)
        self._hex_input.setText(hx)
        self._hex_input.blockSignals(False)

    def _on_wheel_commit(self, hx: str):
        # Handle released → live-preview the whole interface
        self._set_color(hx, update_wheel=False)

    def _on_hex_edited(self, text: str):
        t = text.strip().lower()
        if t.startswith("#") and len(t) == 7:
            try:
                int(t[1:], 16)
            except ValueError:
                return
            self._set_color(t, update_wheel=True, preview=True)

    def _cancel(self):
        # If a preview was applied, revert to the colour from launch
        if self.on_preview and self._sel_color != self._initial_color:
            self.on_preview(self._initial_color)
        self.hide()

    def _save(self):
        name = self._name_input.text().strip() or "SYRA"
        user = self._user_input.text().strip()
        self.saved.emit(name, user, self._sel_color or DEFAULT_UI_COLOR, self._sel_voice)
        self.hide()


class PluginManagerOverlay(QWidget):
    """Floating overlay — lists discovered plugins with per-plugin ON/OFF toggles."""

    _OW = 420

    def __init__(self, plugins: list[dict], parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            PluginManagerOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(6)

        hdr = QLabel("🧩  PLUGIN MANAGER")
        hdr.setFont(_mono(12, True))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        if not plugins:
            empty = QLabel("No plugins found in /plugins.")
            empty.setFont(_mono(8))
            empty.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(empty)

        for p in plugins:
            lay.addLayout(self._build_row(p))

        lay.addSpacing(4)
        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(30)
        close_btn.setFont(_mono(9))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        close_btn.clicked.connect(self.hide)
        lay.addWidget(close_btn)
        self.adjustSize()

    def _build_row(self, p: dict) -> QHBoxLayout:
        row = QHBoxLayout(); row.setSpacing(6)

        label_text = p["name"] if p["valid"] else f"{p['name']}  (⚠ {p['file']})"
        lbl = QLabel(label_text)
        lbl.setFont(_mono(8))
        lbl.setStyleSheet(f"color: {C.TEXT if p['valid'] else C.TEXT_DIM}; background: transparent;")
        lbl.setToolTip(p["description"] if p["valid"] else p["error"])
        lbl.setWordWrap(False)
        row.addWidget(lbl, stretch=1)

        btn = QPushButton()
        btn.setFixedSize(72, 24)
        btn.setFont(_mono(7, True))
        if not p["valid"]:
            btn.setText("BROKEN")
            btn.setEnabled(False)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
            """)
        else:
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._style_toggle(btn, p["enabled"])
            btn.clicked.connect(lambda _, name=p["name"], b=btn: self._toggle(name, b))
        row.addWidget(btn)
        return row

    def _style_toggle(self, btn: QPushButton, enabled: bool):
        if enabled:
            btn.setText("ON")
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            btn.setText("OFF")
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
            """)

    def _toggle(self, name: str, btn: QPushButton):
        from memory.config_manager import get_plugin_enabled, save_plugin_enabled
        new_val = not get_plugin_enabled(name)
        save_plugin_enabled(name, new_val)
        self._style_toggle(btn, new_val)


class _HudOverlay(QWidget):
    """Base for the floating panels placed by hand over the reactor.

    They are children of the central widget but sit in no layout, so Qt never
    invalidates the region they occupy when they hide or shrink: the reactor
    keeps painting around them and their last frame stays on screen as a ghost.
    Any overlay positioned with _centre_overlay needs this."""

    def hideEvent(self, e):
        p = self.parentWidget()
        if p is not None:
            # Repaint exactly what we were covering, before we stop covering it.
            p.update(self.geometry())
        super().hideEvent(e)

    def closeEvent(self, e):
        p = self.parentWidget()
        if p is not None:
            p.update(self.geometry())
        super().closeEvent(e)


class ConfirmBanner(_HudOverlay):
    """The gate in front of an action that cannot be taken back.

    The old confirmation was a tool parameter the model filled in itself, which
    means it confirmed its own shutdown requests. This is the interface asking,
    and the answer travels from a human finger to core/confirm.py without the
    model in the loop. Nothing blocks while it is up: the assistant keeps
    talking, so this costs no latency — unlike the old gate, which spent two
    tool round trips on every power command."""

    answered = pyqtSignal(bool)
    _OW = 430

    def __init__(self, title: str, detail: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            ConfirmBanner {{
                background: rgba(14, 3, 0, 250);
                border: 1px solid {C.ACC};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(8)

        hdr = QLabel("⚠  CONFIRM")
        hdr.setFont(_mono(11, True))
        hdr.setStyleSheet(f"color: {C.ACC}; background: transparent;")
        lay.addWidget(hdr)

        ttl = QLabel(title)
        ttl.setWordWrap(True)
        ttl.setFont(_mono(10, True))
        ttl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        lay.addWidget(ttl)

        if detail:
            dtl = QLabel(detail)
            dtl.setWordWrap(True)
            dtl.setFont(_mono(8))
            dtl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            lay.addWidget(dtl)

        row = QHBoxLayout(); row.setSpacing(8)

        yes = QPushButton("▸  CONFIRM")
        yes.setFixedHeight(32)
        yes.setFont(_mono(9, True))
        yes.setCursor(Qt.CursorShape.PointingHandCursor)
        yes.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.ACC};
                border: 1px solid {C.ACC}; border-radius: 3px; }}
            QPushButton:hover {{ background: rgba(255,107,0,40); }}
        """)
        yes.clicked.connect(lambda: self.answered.emit(True))
        row.addWidget(yes)

        no = QPushButton("CANCEL")
        no.setFixedHeight(32)
        no.setFont(_mono(9))
        no.setCursor(Qt.CursorShape.PointingHandCursor)
        no.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        no.clicked.connect(lambda: self.answered.emit(False))
        row.addWidget(no)
        lay.addLayout(row)

        # Default focus on CANCEL: if someone hits Enter without reading, the
        # safe answer wins.
        no.setDefault(True)
        no.setFocus()


class AudioDeviceOverlay(_HudOverlay):
    """Choose which microphone SYRA listens to and which speakers it uses.

    Both audio streams used to open with no `device=` at all, so they always
    took the OS default — which on Windows moves by itself the moment a headset
    is plugged in. 'SYRA can't hear me' is usually 'SYRA is listening to the
    webcam'."""

    picked = pyqtSignal()      # emitted after Apply, when something changed
    _OW = 460

    def __init__(self, parent=None):
        super().__init__(parent)
        from core.audio_devices import list_devices, DEFAULT_LABEL
        from memory.config_manager import get_input_device, get_output_device

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            AudioDeviceOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(6)

        hdr = QLabel("🎧  AUDIO DEVICES")
        hdr.setFont(_mono(12, True))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        _combo_css = (
            f"QComboBox {{ background: #000d12; color: {C.TEXT}; "
            f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
            f"QComboBox:hover {{ border-color: {C.BORDER_B}; }}"
            f"QComboBox QAbstractItemView {{ background: #000d12; color: {C.TEXT}; "
            f"selection-background-color: {C.PRI_GHO}; border: 1px solid {C.BORDER}; }}"
        )

        def _row(label: str, kind: str, current: str) -> QComboBox:
            cap = QLabel(label)
            cap.setFont(_mono(8))
            cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(cap)

            box = QComboBox()
            box.setFont(_mono(9))
            box.setFixedHeight(30)
            box.setStyleSheet(_combo_css)
            # The list is served from a cache warmed on a background thread at
            # startup, so opening this panel never blocks the Qt thread on the
            # host audio API.
            box.addItem(DEFAULT_LABEL, "")
            for name in list_devices(kind):
                box.addItem(name, name)
            idx = box.findData(current) if current else 0
            box.setCurrentIndex(idx if idx >= 0 else 0)
            if current and idx < 0:
                # Saved device is not plugged in right now. Show it rather than
                # silently resetting the user's choice to default.
                box.addItem(f"{current}  (not connected)", current)
                box.setCurrentIndex(box.count() - 1)
            lay.addWidget(box)
            return box

        self._in_box  = _row("MICROPHONE — what the assistant hears you with",
                             "input", get_input_device())
        lay.addSpacing(4)
        self._out_box = _row("SPEAKERS — what the assistant talks through",
                             "output", get_output_device())

        note = QLabel("Applying reconnects the session. Your conversation is kept.")
        note.setWordWrap(True)
        note.setFont(_mono(7))
        note.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        lay.addSpacing(6)
        lay.addWidget(note)

        row = QHBoxLayout(); row.setSpacing(8)
        ok = QPushButton("▸  APPLY")
        ok.setFixedHeight(32)
        ok.setFont(_mono(9, True))
        ok.setCursor(Qt.CursorShape.PointingHandCursor)
        ok.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
        """)
        ok.clicked.connect(self._apply)
        row.addWidget(ok)

        cancel = QPushButton("CLOSE")
        cancel.setFixedHeight(32)
        cancel.setFont(_mono(9))
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        cancel.clicked.connect(self.hide)
        row.addWidget(cancel)
        lay.addLayout(row)

    def _apply(self):
        from memory.config_manager import (
            get_input_device, get_output_device,
            save_input_device, save_output_device,
        )
        new_in  = self._in_box.currentData()  or ""
        new_out = self._out_box.currentData() or ""
        changed = (new_in != get_input_device()) or (new_out != get_output_device())
        save_input_device(new_in)
        save_output_device(new_out)
        self.hide()
        # Only rebuild the session if something actually moved — a no-op Apply
        # should not cost a reconnect.
        if changed:
            self.picked.emit()


class MemoryOverlay(_HudOverlay):
    """Everything the assistant has stored about you, and when it learned it.

    Memory used to be a 2200-character store that deleted its oldest entries
    when full and mentioned it only on stdout. The cap is gone; this panel is
    the other half of that change — a memory you cannot inspect is a memory you
    cannot trust, and 'delete' has to be something the person can do."""

    _OW = 520

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            MemoryOverlay {{
                background: rgba(0, 6, 10, 246);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(20, 16, 20, 16)
        self._lay.setSpacing(5)
        self._rebuild()

    def _clear_layout(self):
        """Take every item out of the layout and detach it from the widget tree
        in this call.

        deleteLater() on its own is not enough: it queues destruction for the
        next event-loop pass, and until then the old rows are still children of
        this widget and still paint — which is what drew half of the previous
        panel over the new one."""
        while self._lay.count():
            item = self._lay.takeAt(0)
            w = item.widget()
            if w is not None:
                # hide() stops it painting in this frame; deleteLater() frees it
                # safely afterwards. setParent(None) would also stop the paint,
                # but it turns the widget into a top-level window for the moment
                # between the two calls, which is not something to leave lying
                # around inside a click handler.
                w.hide()
                w.deleteLater()
                continue
            sub = item.layout()
            if sub is not None:
                while sub.count():
                    si = sub.takeAt(0)
                    sw = si.widget()
                    if sw is not None:
                        sw.hide()
                        sw.deleteLater()
                sub.deleteLater()

    def _settle(self, before):
        """Size the panel to its content, re-centre it, and repaint what the old
        size covered.

        The re-size has to happen here rather than at the end of _rebuild
        because Qt has not polished the freshly-created children at that point,
        so the size hint it would read is the empty-layout one. Measured: a
        first adjustSize() returned 32 px for a panel whose content needed 155,
        and a second call — after the same widgets had been through the event
        loop — returned 155. So this runs twice: once now, once on the next
        turn, from _rebuild.

        The re-centre and the repaint are needed because the overlay is placed
        by hand and is in no layout: shrinking it leaves it off-centre and
        leaves its former pixels on screen, since nothing tells the parent that
        region changed. The repaint has to cover the union of the old and new
        rectangles."""
        self._lay.invalidate()
        self._lay.activate()
        self.updateGeometry()
        self.adjustSize()

        p = self.parentWidget()
        if p is None:
            self.update()
            return
        self.move(max(0, (p.width()  - self.width())  // 2),
                  max(0, (p.height() - self.height()) // 2))
        p.update(before.united(self.geometry()))
        self.update()

    def _rebuild(self):
        before = self.geometry()
        self._clear_layout()

        from memory.memory_manager import all_entries_for_ui

        hdr = QLabel("🧠  WHAT THE ASSISTANT REMEMBERS")
        hdr.setFont(_mono(12, True))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._lay.addWidget(hdr)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        self._lay.addWidget(sep)

        rows = all_entries_for_ui()

        cap = QLabel(f"{len(rows)} stored facts — newest first. "
                     f"Nothing here is sent anywhere; it lives in "
                     f"memory/long_term.json on this machine.")
        cap.setWordWrap(True)
        cap.setFont(_mono(7))
        cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._lay.addWidget(cap)

        if not rows:
            empty = QLabel("Nothing stored yet.")
            empty.setFont(_mono(9))
            empty.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            self._lay.addWidget(empty)
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFixedHeight(min(420, 34 * len(rows) + 10))
            scroll.setStyleSheet(
                f"QScrollArea {{ border: 1px solid {C.BORDER}; border-radius: 3px; "
                f"background: transparent; }}"
            )
            inner = QWidget()
            ilay  = QVBoxLayout(inner)
            ilay.setContentsMargins(6, 6, 6, 6)
            ilay.setSpacing(3)

            for r in rows:
                line = QHBoxLayout(); line.setSpacing(6)
                txt = QLabel(f"<b>{r['key'].replace('_', ' ')}</b> "
                             f"<span style='color:{C.TEXT_MED}'>— {r['value']}</span>")
                txt.setWordWrap(True)
                txt.setFont(_mono(8))
                txt.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
                line.addWidget(txt, 1)

                meta = QLabel(f"{r['category'][:4]} · {r['updated'] or '—'}")
                meta.setFont(_mono(7))
                meta.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
                line.addWidget(meta)

                rm = QPushButton("✕")
                rm.setFixedSize(20, 20)
                rm.setFont(_mono(8, True))
                rm.setCursor(Qt.CursorShape.PointingHandCursor)
                rm.setToolTip("Forget this")
                rm.setStyleSheet(f"""
                    QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px; }}
                    QPushButton:hover {{ color: {C.RED}; border-color: {C.RED}; }}
                """)
                rm.clicked.connect(
                    lambda _=False, c=r["category"], k=r["key"]: self._forget(c, k))
                line.addWidget(rm)

                holder = QWidget()
                holder.setLayout(line)
                ilay.addWidget(holder)

            ilay.addStretch()
            scroll.setWidget(inner)
            self._lay.addWidget(scroll)

        close = QPushButton("CLOSE")
        close.setFixedHeight(30)
        close.setFont(_mono(9))
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        close.clicked.connect(self.hide)
        self._lay.addWidget(close)

        self._settle(before)
        # …and again once Qt has polished the new children, because the size
        # hint is not final until then. Harmless when the first pass already
        # got it right: _settle is idempotent.
        QTimer.singleShot(0, lambda g=before: self._settle(g))

    def _forget(self, category: str, key: str):
        from memory.memory_manager import forget
        forget(key, category)
        # Rebuild on the NEXT event-loop turn, not inside this click handler.
        # The rebuild destroys the very ✕ button that emitted this signal, and
        # Qt is entitled to touch the sender after a slot returns; tearing it
        # down mid-emission is how a widget ends up half-alive on screen.
        QTimer.singleShot(0, self._rebuild)


class ClipboardPanel(QWidget):
    """Floating panel shown when text is copied — offers quick actions."""

    action_requested = pyqtSignal(str)
    _W, _H = 326, 112

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            ClipboardPanel {{
                background: rgba(0, 8, 14, 248);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._W)
        self._clip_text = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 7)
        lay.setSpacing(4)

        hdr = QHBoxLayout(); hdr.setSpacing(4)
        icon_lbl = QLabel("CLIPBOARD DETECTED")
        icon_lbl.setFont(_mono(7, True))
        icon_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        hdr.addWidget(icon_lbl); hdr.addStretch()
        x_btn = QPushButton("✕")
        x_btn.setFixedSize(16, 16)
        x_btn.setFont(_mono(8))
        x_btn.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        x_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        x_btn.clicked.connect(self.hide)
        hdr.addWidget(x_btn)
        lay.addLayout(hdr)

        self._preview = QLabel()
        self._preview.setFont(_mono(8))
        self._preview.setStyleSheet(f"""
            color: {C.TEXT}; background: {C.PANEL2};
            border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 6px;
        """)
        self._preview.setWordWrap(False)
        self._preview.setFixedHeight(28)
        lay.addWidget(self._preview)

        btn_row = QHBoxLayout(); btn_row.setSpacing(4)
        _bs = (f"QPushButton {{ background: {C.PANEL2}; color: {C.TEXT_MED}; "
               f"border: 1px solid {C.BORDER}; border-radius: 2px; }}"
               f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B}; }}")
        for label, cmd_fmt in [
            ("TRANSLATE", "Translate this text to English: {text}"),
            ("SUMMARISE", "Summarise this: {text}"),
            ("EXPLAIN",   "Explain this: {text}"),
            ("FIX",       "Fix grammar and spelling: {text}"),
        ]:
            b = QPushButton(label)
            b.setFixedHeight(22)
            b.setFont(_mono(7, True))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(_bs)
            b.clicked.connect(lambda _, c=cmd_fmt: self._trigger(c))
            btn_row.addWidget(b)
        lay.addLayout(btn_row)

        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(self.hide)
        self.hide()

    def _trigger(self, cmd_fmt: str):
        if self._clip_text:
            self.action_requested.emit(cmd_fmt.format(text=self._clip_text[:800]))
        self.hide()

    def show_clipboard(self, text: str):
        self._clip_text = text
        preview = text[:58].replace('\n', ' ')
        if len(text) > 58:
            preview += "…"
        self._preview.setText(f'"{preview}"')
        self.show(); self.raise_()
        self._dismiss_timer.start(8000)


class PluginSettingsOverlay(QWidget):
    """Floating overlay — renders per-plugin settings forms.

    Fully generic: it iterates the settings schemas a plugin declared via its
    PLUGIN_SETTINGS constant (delivered by PluginRegistry.settings_schemas) and
    builds a form for each. It knows NOTHING about any specific plugin, so the
    core stays clean and plugins remain pure drop-in — install a plugin that
    declares fields (e.g. the 3D-printer suite) and its section appears here;
    install none and this panel simply says there's nothing to configure.
    """

    _test_done = pyqtSignal(str, bool, str)   # namespace, ok, message
    _OW = 460

    def __init__(self, sections: list[dict], parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            PluginSettingsOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self._sections = sections or []
        self._widgets: dict[tuple, object] = {}    # (namespace, key) -> input widget
        self._types:   dict[tuple, str]    = {}     # (namespace, key) -> field type
        self._status_labels: dict[str, QLabel] = {} # namespace -> status QLabel
        self._test_done.connect(self._on_test_done)

        self._fs = (f"QLineEdit {{ background: #000d12; color: {C.TEXT}; "
                    f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
                    f"QLineEdit:focus {{ border: 1px solid {C.PRI}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(8)

        root.addWidget(self._lbl("⚙  PLUGIN SETTINGS", 12, True))
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        root.addWidget(sep)

        if not self._sections:
            root.addWidget(self._lbl(
                "No configurable plugins are installed.\nDrop a plugin that needs "
                "settings (like the 3D-printer suite) into the plugins folder and "
                "it will show up here.", 9, color=C.TEXT_DIM))
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setStyleSheet("QScrollArea { background: transparent; }")
            inner = QWidget()
            inner.setStyleSheet("background: transparent;")
            form = QVBoxLayout(inner)
            form.setContentsMargins(0, 0, 6, 0)
            form.setSpacing(6)
            for sec in self._sections:
                self._build_section(form, sec)
            form.addStretch(1)
            scroll.setWidget(inner)
            root.addWidget(scroll, 1)

        # ── bottom buttons ───────────────────────────────────────────────────
        btn_row = QHBoxLayout(); btn_row.setSpacing(8)
        if self._sections:
            save_btn = QPushButton("▸  SAVE")
            save_btn.setFixedHeight(34)
            save_btn.setFont(_mono(9, True))
            save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            save_btn.setStyleSheet(f"""
                QPushButton {{ background: transparent; color: {C.PRI};
                    border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
                QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
            """)
            save_btn.clicked.connect(self._save_all)
            btn_row.addWidget(save_btn)

        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(34)
        close_btn.setFont(_mono(9))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        close_btn.clicked.connect(self.hide)
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)

    # ── helpers ───────────────────────────────────────────────────────────────
    def _lbl(self, txt, fs=9, bold=False, color=C.PRI,
             align=Qt.AlignmentFlag.AlignLeft):
        w = QLabel(txt); w.setAlignment(align); w.setWordWrap(True)
        w.setFont(_mono(fs, bold))
        w.setStyleSheet(f"color: {color}; background: transparent;")
        return w

    def _build_section(self, form: QVBoxLayout, sec: dict):
        ns     = sec.get("namespace") or sec.get("plugin") or "plugin"
        title  = sec.get("title") or ns
        fields = sec.get("fields") or []
        values = sec.get("values") or {}

        form.addSpacing(4)
        form.addWidget(self._lbl(title, 10, True, C.PRI))

        for field in fields:
            if not isinstance(field, dict) or not field.get("key"):
                continue
            key   = field["key"]
            ftype = (field.get("type") or "text").lower()
            label = field.get("label") or key
            default = field.get("default")
            stored  = values.get(key, default)

            form.addWidget(self._lbl(label.upper(), 8, color=C.TEXT_DIM))

            if ftype == "choice":
                w = QComboBox()
                w.addItems([str(o) for o in field.get("options", [])])
                w.setFont(_mono(9))
                w.setFixedHeight(30)
                w.setStyleSheet(
                    f"QComboBox {{ background: #000d12; color: {C.TEXT}; "
                    f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 2px 8px; }}"
                    f"QComboBox QAbstractItemView {{ background: #000d12; color: {C.TEXT}; "
                    f"selection-background-color: {C.PRI_GHO}; }}")
                if stored is not None:
                    w.setCurrentText(str(stored))
            elif ftype == "toggle":
                w = QPushButton()
                w.setCheckable(True)
                w.setChecked(bool(stored))
                w.setFixedHeight(28)
                w.setFont(_mono(8, True))
                w.setCursor(Qt.CursorShape.PointingHandCursor)
                self._style_toggle(w)
                w.toggled.connect(lambda _=False, b=w: self._style_toggle(b))
            else:  # text / password
                w = QLineEdit("" if stored is None else str(stored))
                w.setFont(_mono(10))
                w.setFixedHeight(30)
                w.setStyleSheet(self._fs)
                if field.get("placeholder"):
                    w.setPlaceholderText(str(field["placeholder"]))
                if ftype == "password":
                    w.setEchoMode(QLineEdit.EchoMode.Password)

            self._widgets[(ns, key)] = w
            self._types[(ns, key)]   = ftype
            form.addWidget(w)

        # optional test/connect action button + status line
        action = sec.get("action")
        if isinstance(action, dict) and callable(action.get("run")):
            form.addSpacing(2)
            ab = QPushButton(str(action.get("label") or "TEST"))
            ab.setFixedHeight(30)
            ab.setFont(_mono(8, True))
            ab.setCursor(Qt.CursorShape.PointingHandCursor)
            ab.setStyleSheet(f"""
                QPushButton {{ background: #00091a; color: {C.PRI};
                    border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
                QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
            """)
            ab.clicked.connect(lambda _=False, n=ns: self._run_action(n))
            form.addWidget(ab)

        status = self._lbl("", 8, color=C.TEXT_DIM)
        self._status_labels[ns] = status
        form.addWidget(status)

        line = QFrame(); line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet(f"color: {C.BORDER}; margin: 4px 0;")
        form.addWidget(line)

    def _style_toggle(self, btn: QPushButton):
        on = btn.isChecked()
        btn.setText("ON" if on else "OFF")
        if on:
            btn.setStyleSheet(f"QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI}; "
                              f"border: 1px solid {C.PRI}; border-radius: 3px; }}")
        else:
            btn.setStyleSheet(f"QPushButton {{ background: transparent; color: {C.TEXT_MED}; "
                              f"border: 1px solid {C.BORDER}; border-radius: 3px; }}")

    # ── data ──────────────────────────────────────────────────────────────────
    def _gather(self, ns: str) -> dict:
        out = {}
        for (n, key), w in self._widgets.items():
            if n != ns:
                continue
            t = self._types.get((n, key), "text")
            if t == "choice":
                out[key] = w.currentText()
            elif t == "toggle":
                out[key] = w.isChecked()
            else:
                out[key] = w.text().strip()
        return out

    def _save_ns(self, ns: str):
        from memory.config_manager import save_plugin_config
        save_plugin_config(ns, self._gather(ns))

    def _save_all(self):
        for sec in self._sections:
            ns = sec.get("namespace") or sec.get("plugin")
            if ns:
                self._save_ns(ns)
                lbl = self._status_labels.get(ns)
                if lbl:
                    lbl.setText("Saved ✓")
                    lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")

    def _run_action(self, ns: str):
        sec = next((s for s in self._sections
                    if (s.get("namespace") or s.get("plugin")) == ns), None)
        if not sec:
            return
        run_fn = (sec.get("action") or {}).get("run")
        if not callable(run_fn):
            return
        self._save_ns(ns)                 # persist what the user typed before testing
        values = self._gather(ns)
        lbl = self._status_labels.get(ns)
        if lbl:
            lbl.setText("Testing…")
            lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")

        def worker():
            try:
                res = run_fn(values)
                if isinstance(res, tuple) and len(res) == 2:
                    ok, msg = bool(res[0]), str(res[1])
                else:
                    ok, msg = bool(res), str(res)
            except Exception as e:
                ok, msg = False, str(e)
            self._test_done.emit(ns, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_test_done(self, ns: str, ok: bool, msg: str):
        lbl = self._status_labels.get(ns)
        if not lbl:
            return
        lbl.setText(msg)
        color = C.PRI if ok else "#ff6b6b"
        lbl.setStyleSheet(f"color: {color}; background: transparent;")


class RemoteKeyOverlay(QWidget):
    """Floating overlay — QR code for instant phone pairing + manual key fallback."""

    closed = pyqtSignal()

    _OW, _OH = 400, 465

    def __init__(self, url: str, key: str, auto_login_url: str = "",
                 manual_url: str = "", expiry_secs: int = 600, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            RemoteKeyOverlay {{
                background: rgba(0, 4, 12, 0.95);
                border: 1px solid {C.BORDER_B};
                border-radius: 14px;
            }}
        """)
        self._expiry          = time.time() + expiry_secs
        self._on_new_key      = None
        self._auto_login_url  = auto_login_url
        self._manual_url      = manual_url or url

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 16, 24, 16)
        lay.setSpacing(5)

        def _lbl(txt, fs=9, bold=False, color=C.PRI,
                 align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt)
            w.setAlignment(align)
            w.setFont(_mono(fs, bold))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            w.setWordWrap(True)
            return w

        lay.addWidget(_lbl("REMOTE ACCESS", 12, True))
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 1px 0;")
        lay.addWidget(sep)

        # ── QR code ───────────────────────────────────────────────────────────
        self._qr_label = QLabel()
        self._qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._qr_label.setFixedSize(176, 176)
        self._qr_label.setStyleSheet(
            "background: white; border-radius: 10px; padding: 4px;"
        )
        qr_row = QHBoxLayout()
        qr_row.addStretch()
        qr_row.addWidget(self._qr_label)
        qr_row.addStretch()
        lay.addLayout(qr_row)

        self._update_qr(auto_login_url)

        lay.addWidget(_lbl("Scan with your phone camera to connect", 8, color=C.TEXT_DIM))

        sep2 = QFrame(); sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER}; margin: 1px 0;")
        lay.addWidget(sep2)

        lay.addWidget(_lbl("Or enter manually:", 7, color=C.TEXT_DIM,
                           align=Qt.AlignmentFlag.AlignLeft))

        self._url_lbl = QLabel(self._manual_url)
        self._url_lbl.setFont(_mono(8))
        self._url_lbl.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        self._url_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._url_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self._url_lbl)

        self._key_lbl = QLabel(key)
        self._key_lbl.setFont(_mono(26, True))
        self._key_lbl.setStyleSheet(f"""
            color: {C.ACC};
            background: {C.PANEL2};
            border: 1px solid {C.BORDER_B};
            border-radius: 8px;
            padding: 6px 4px;
            letter-spacing: 10px;
        """)
        self._key_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._key_lbl)

        self._timer_lbl = QLabel()
        self._timer_lbl.setFont(_mono(8))
        self._timer_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._timer_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._timer_lbl)

        btn_row = QHBoxLayout(); btn_row.setSpacing(8)
        new_btn = QPushButton("NEW KEY")
        new_btn.setFixedHeight(32)
        new_btn.setFont(_mono(8, True))
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 5px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        new_btn.clicked.connect(self._refresh_key)
        btn_row.addWidget(new_btn)

        close_btn = QPushButton("DISMISS")
        close_btn.setFixedHeight(32)
        close_btn.setFont(_mono(8, True))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 5px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
        """)
        close_btn.clicked.connect(self._do_close)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)

        self._ctimer = QTimer(self)
        self._ctimer.timeout.connect(self._tick)
        self._ctimer.start(1000)
        self._tick()

    def set_new_key_callback(self, fn) -> None:
        self._on_new_key = fn

    def _update_qr(self, url: str) -> None:
        if not url:
            self._qr_label.setText("—")
            return
        try:
            import qrcode as _qrmod
            from io import BytesIO
            qr = _qrmod.QRCode(
                box_size=5, border=2,
                error_correction=_qrmod.constants.ERROR_CORRECT_M,
            )
            qr.add_data(url)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            buf = BytesIO()
            img.save(buf, format="PNG")
            px = QPixmap()
            px.loadFromData(buf.getvalue())
            self._qr_label.setPixmap(
                px.scaled(170, 170,
                          Qt.AspectRatioMode.KeepAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
            )
        except ImportError:
            self._qr_label.setText("pip install\nqrcode[pil]")
            self._qr_label.setFont(_mono(8))
            self._qr_label.setStyleSheet(
                "color: #888; background: white; border-radius: 10px; padding: 4px;"
            )
        except Exception:
            self._qr_label.setText(url[:28])
            self._qr_label.setFont(_mono(7))
            self._qr_label.setStyleSheet(
                f"color: {C.PRI}; background: white; border-radius: 10px; padding: 4px;"
            )

    def _tick(self):
        remaining = max(0, int(self._expiry - time.time()))
        m, s = divmod(remaining, 60)
        self._timer_lbl.setText(f"Key expires in  {m:02d}:{s:02d}")
        if remaining == 0:
            self._do_close()

    def mark_connected(self) -> None:
        """Call from any thread when a phone successfully connects."""
        self._ctimer.stop()
        self._key_lbl.setText("CONNECTED")
        self._key_lbl.setStyleSheet(f"""
            color: {C.GREEN};
            background: rgba(34,197,94,0.08);
            border: 2px solid rgba(34,197,94,0.4);
            border-radius: 8px;
            padding: 6px 4px;
            letter-spacing: 4px;
        """)
        self._qr_label.setText("✓")
        self._qr_label.setFont(QFont("Courier New", 54, QFont.Weight.Bold))
        self._qr_label.setStyleSheet(
            "color: #00ff88; background: #001a0d; border-radius: 10px;"
        )
        self._timer_lbl.setText("Phone connected — assistant ready")
        self._timer_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent;")

    def _refresh_key(self):
        if self._on_new_key:
            result = self._on_new_key()
            if result:
                url    = result[0]
                key    = result[1]
                auto   = result[2] if len(result) >= 3 else ""
                manual = result[3] if len(result) >= 4 else url
                self._manual_url     = manual or url
                self._url_lbl.setText(self._manual_url)
                self._key_lbl.setText(key)
                self._auto_login_url = auto
                self._update_qr(auto or url)
                self._expiry = time.time() + 600
                self._key_lbl.setStyleSheet(f"""
                    color: {C.ACC};
                    background: {C.PANEL2};
                    border: 1px solid {C.BORDER_B};
                    border-radius: 8px;
                    padding: 6px 4px;
                    letter-spacing: 10px;
                """)
                self._timer_lbl.setStyleSheet(
                    f"color: {C.TEXT_MED}; background: transparent;"
                )
                self._ctimer.start(1000)
                self._tick()

    def _do_close(self):
        self._ctimer.stop()
        self.hide()
        self.closed.emit()


class MainWindow(QMainWindow):
    _log_sig        = pyqtSignal(str)
    _state_sig      = pyqtSignal(str)
    _content_sig    = pyqtSignal(str, str)   # (title, text) — thread-safe content display
    _reconfig_sig   = pyqtSignal()           # trigger setup overlay from any thread
    _camera_sig     = pyqtSignal(bytes)      # show camera frame preview (small overlay)
    _cam_stream_sig = pyqtSignal(bool)       # True=start live stream, False=stop
    _cam_frame_sig  = pyqtSignal(bytes)      # live camera frame → reactor area
    _clipboard_sig  = pyqtSignal(str)        # clipboard text changed (thread-safe)
    _confirm_sig    = pyqtSignal(str, str)   # (title, detail) — irreversible-action gate
    _confirm_hide_sig = pyqtSignal()
    _wake_dl_sig    = pyqtSignal(bool, str)  # wake-word install finished (ok, message)
    _mic_state_sig  = pyqtSignal(bool)       # thread-safe MIC ON / MIC MUTED update
    _tray_notify_sig = pyqtSignal(str, str, str)  # (title, message, priority)
    _proactive_state_sig = pyqtSignal(dict)  # thread-safe proactive dashboard state

    def __init__(self, face_path: str):
        super().__init__()
        self._face_path = face_path

        # Load customization from config
        _cfg = _read_full_config()
        self._assistant_name = normalize_assistant_name(_cfg.get("assistant_name"))
        _display = self._assistant_name.upper()

        # Apply the saved UI colour BEFORE panels/stylesheets are built
        _ui_color = (_cfg.get("ui_color") or "").strip()
        if _ui_color and _ui_color.lower() != DEFAULT_UI_COLOR:
            apply_ui_accent(_ui_color)

        self.setWindowTitle(f"{_display} — {APP_VERSION}")
        icon_path = BASE_DIR / "config" / "syra.ico"
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumSize(_MIN_W, _MIN_H)
        self.resize(_DEFAULT_W, _DEFAULT_H)

        screen = QApplication.primaryScreen().availableGeometry()
        self.move(
            max(0, (screen.width()  - _DEFAULT_W) // 2),
            max(0, (screen.height() - _DEFAULT_H) // 2),
        )

        self.on_text_command   = None
        self.on_remote_clicked = None   # callable: () -> (url, key) | None
        self.on_interrupt      = None   # callable: () -> None — stop mid-speech
        self.on_voice_change   = None   # callable: () -> None — rebuild session with new voice
        self.on_audio_device_change = None  # callable: () -> None — reopen audio streams
        self._confirm_overlay  = None   # live ConfirmBanner, if one is on screen
        self.get_plugins       = None   # callable: () -> list[dict], set by JarvisLive
        self.get_plugin_settings = None # callable: () -> list[dict] settings schemas
        self.on_wake_toggle    = None   # callable: (enable: bool) -> str, set by JarvisLive
        self.on_wake_manual    = None   # callable: () -> None — manual sleep/wake
        self.wake_get_state    = None   # callable: () -> dict {enabled, awake, ready}
        self.on_mute_toggle    = None   # callable: () -> None (routes through MicrophoneController)
        self.on_set_muted      = None   # callable: (bool) -> None
        self.get_mic_control_state = None
        self.on_apply_mic_hotkey   = None
        self.get_proactive_state   = None
        self.on_update_proactive_settings  = None
        self.on_create_proactive_reminder  = None
        self.on_snooze_proactive_reminder  = None
        self.on_edit_proactive_reminder    = None
        self.on_delete_proactive_reminder  = None
        self.on_complete_proactive_reminder = None
        self.on_list_proactive_reminders   = None
        self.on_ack_all_proactive_alerts   = None
        self.on_clear_proactive_alerts     = None
        self.on_run_daily_briefing         = None
        self.on_run_proactive_check        = None
        self.on_app_closing                = None
        self._muted            = False
        self._current_file: str | None = None
        self._remote_overlay: RemoteKeyOverlay | None = None
        self._customize_overlay: CustomizeOverlay | None = None
        self._mic_ctrl_overlay: MicrophoneControlOverlay | None = None
        self._proactive_overlay: ProactiveIntelligenceOverlay | None = None
        self._tray_icon: QSystemTrayIcon | None = None
        # resizeEvent can fire during the first show(), before the tail of this
        # constructor runs, so every handle it reads has to exist by now.
        self._overlay: SetupOverlay | None = None
        self._last_clock_t = time.time()
        self._ping_ms = 0.0

        central = QWidget()
        central.setStyleSheet(f"background: {C.BG};")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())
        self._diagnostics_row = self._build_left_panel()
        root.addWidget(self._diagnostics_row)

        body = QHBoxLayout()
        body.setContentsMargins(12, 8, 12, 8)
        body.setSpacing(12)

        # Centre column: reactor + mic strip + resizable content panel
        self.hud = HudCanvas(face_path, _display)
        self.hud.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._content_panel = self._build_content_panel()

        # Live camera container — replaces the reactor when the stream is on
        _cam_cont = QWidget()
        _cam_cont.setStyleSheet("background: #000308;")
        _cam_v = QVBoxLayout(_cam_cont)
        _cam_v.setContentsMargins(0, 0, 0, 0)
        _cam_v.setSpacing(0)
        _cam_hdr = QHBoxLayout()
        _cam_hdr.setContentsMargins(8, 5, 8, 5)
        _cam_title = QLabel("CAMERA FEED")
        _cam_title.setFont(_mono(8, True))
        _cam_title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _cam_hdr.addWidget(_cam_title)
        _cam_hdr.addStretch()
        _cam_x = QPushButton("✕  CLOSE")
        _cam_x.setFont(_mono(8, True))
        _cam_x.setCursor(Qt.CursorShape.PointingHandCursor)
        _cam_x.setStyleSheet(f"""
            QPushButton {{
                color: {C.TEXT_DIM}; background: transparent;
                border: none; padding: 2px 6px;
            }}
            QPushButton:hover {{ color: {C.PRI}; }}
        """)
        _cam_x.clicked.connect(self.stop_camera_stream)
        _cam_hdr.addWidget(_cam_x)
        _cam_v.addLayout(_cam_hdr)
        self._cam_live_lbl = QLabel()
        self._cam_live_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cam_live_lbl.setStyleSheet("background: transparent;")
        self._cam_live_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        _cam_v.addWidget(self._cam_live_lbl, stretch=1)

        # Stack: 0 = reactor, 1 = live camera
        self._hud_cam_stack = QStackedWidget()
        self._hud_cam_stack.addWidget(self.hud)
        self._hud_cam_stack.addWidget(_cam_cont)

        # The mic strip lives with the reactor, above the splitter handle, so
        # the content panel can be dragged open without pushing it off-screen.
        reactor_col = QWidget()
        reactor_col.setStyleSheet("background: transparent;")
        rc = QVBoxLayout(reactor_col)
        rc.setContentsMargins(0, 0, 0, 0)
        rc.setSpacing(0)
        rc.addWidget(self._hud_cam_stack, stretch=1)
        self._mic_strip = MicStrip(provider=self.hud.audio_level)
        self._mic_strip.clicked.connect(self._toggle_mute)
        rc.addWidget(self._mic_strip, stretch=0)

        self._center_split = QSplitter(Qt.Orientation.Vertical)
        self._center_split.setHandleWidth(4)
        self._center_split.setStyleSheet(f"""
            QSplitter::handle {{ background: {C.BORDER}; height: 4px; }}
            QSplitter::handle:hover {{ background: {C.PRI_DIM}; }}
        """)
        self._center_split.addWidget(reactor_col)
        self._center_split.addWidget(self._content_panel)
        self._center_split.setStretchFactor(0, 3)
        self._center_split.setStretchFactor(1, 1)
        self._center_split.setCollapsible(0, False)
        body.addWidget(self._center_split, stretch=1)

        self._right_panel = self._build_right_panel()
        body.addWidget(self._right_panel, stretch=0)

        root.addLayout(body, stretch=1)
        root.addWidget(self._build_footer())

        # Quick-access drawer (floating overlay, built after the central layout)
        self._quick_drawer = self._build_quick_drawer()
        self._update_autostart_btn(self._check_autostart())
        from memory.config_manager import get_brief_enabled as _gbe
        self._update_brief_btn(_gbe())

        self._clock_tmr = QTimer(self)
        self._clock_tmr.timeout.connect(self._tick_clock)
        self._clock_tmr.start(1000)
        self._tick_clock()

        # Metric update timer
        self._metric_tmr = QTimer(self)
        self._metric_tmr.timeout.connect(self._update_metrics)
        self._metric_tmr.start(2000)
        self._update_metrics()

        self._log_sig.connect(self._log.append_log)
        self._state_sig.connect(self._apply_state)
        self._content_sig.connect(self._show_content)
        self._reconfig_sig.connect(self._show_setup)
        self._camera_sig.connect(self._show_camera_frame)
        self._confirm_sig.connect(self._show_confirm_banner)
        self._confirm_hide_sig.connect(self._hide_confirm_banner)
        self._cam_stream_sig.connect(self._on_cam_stream)
        self._cam_frame_sig.connect(self._on_cam_frame)
        self._clipboard_sig.connect(self._show_clipboard_panel)
        self._wake_dl_sig.connect(self._on_wake_install_done)
        self._mic_state_sig.connect(self._apply_mic_muted)
        self._tray_notify_sig.connect(self._show_tray_notification)
        self._proactive_state_sig.connect(self._apply_proactive_state)
        self._cam_stop = threading.Event()
        self._init_tray_icon()

        # Camera preview overlay (child of central widget, positioned in resizeEvent)
        self._cam_preview = _CameraPreview(self.centralWidget())

        # Clipboard panel (child of central widget, bottom-center)
        self._clipboard_panel = ClipboardPanel(self.centralWidget())
        self._clipboard_panel.action_requested.connect(self._on_clipboard_action)
        QApplication.clipboard().dataChanged.connect(self._on_clipboard_changed)

        self._overlay: SetupOverlay | None = None
        self._ready = self._check_config()
        if not self._ready:
            self._show_setup()

        sc_mute = QShortcut(QKeySequence("F4"), self)
        sc_mute.activated.connect(self._toggle_mute)
        sc_full = QShortcut(QKeySequence("F11"), self)
        sc_full.activated.connect(self._toggle_fullscreen)
        sc_intr = QShortcut(QKeySequence("Escape"), self)
        sc_intr.activated.connect(self._do_interrupt)

    # ══════════════════════════════════════════════════════════════════════
    #  Header
    # ══════════════════════════════════════════════════════════════════════

    def _build_header(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(_HEADER_H)
        w.setStyleSheet(
            f"background: {C.DARK}; border-bottom: 1px solid {C.BORDER_B};")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(18, 0, 18, 0)
        lay.setSpacing(14)

        left = QHBoxLayout()
        left.setSpacing(11)
        left.addWidget(LogoMark(38))

        _disp = self._assistant_name.upper()
        self._assistant_lbl = QLabel(_disp)
        self._assistant_lbl.setFont(_mono(15, True))
        self._assistant_lbl.setStyleSheet(f"color: {C.WHITE}; background: transparent;")
        left.addWidget(self._assistant_lbl)
        self._title_lbl = QLabel("EXCLUSIVE SUMIT")
        self._title_lbl.setFont(_mono(9, True))
        self._title_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        left.addWidget(self._title_lbl)
        lay.addLayout(left, 3)

        center = QHBoxLayout()
        center.setSpacing(10)
        self._sub_lbl = QLabel("  EXCLUSIVE SUMIT • ANIME 144Hz  ")
        self._sub_lbl.setFont(_mono(9, True))
        self._sub_lbl.setStyleSheet(f"""
            color: {C.PRI};
            background: {C.PRI_GHO};
            border: 1px solid {C.PRI_DIM};
            border-radius: 9px;
            padding: 2px 8px;
        """)
        center.addStretch(1)
        center.addWidget(self._sub_lbl)

        self._drawer_btn = QPushButton("⚙")
        self._drawer_btn.setFixedSize(30, 30)
        self._drawer_btn.setFont(QFont("Courier New", 11))
        self._drawer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._drawer_btn.setToolTip("Settings and controls")
        self._drawer_btn.setCheckable(True)
        self._drawer_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 4px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI_DIM}; }}
            QPushButton:checked {{ color: {C.PRI}; border-color: {C.PRI};
                                   background: {C.PRI_GHO}; }}
        """)
        self._drawer_btn.clicked.connect(self._toggle_drawer)
        center.addWidget(self._drawer_btn)
        center.addStretch(1)
        lay.addLayout(center, 3)

        right = QHBoxLayout()
        right.setSpacing(16)
        self._clock_plate = ClockPlate()
        right.addWidget(self._clock_plate)

        self._ping_lbl = QLabel("PING: --")
        self._ping_lbl.setFont(_mono(9))
        self._ping_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._ping_lbl.setToolTip("Interface responsiveness — how late the 1 s "
                                  "tick arrives. High values mean the UI thread "
                                  "is busy.")
        right.addWidget(self._ping_lbl)

        self._load_meter = LoadMeter("SYSTEM LOAD", 178)
        right.addWidget(self._load_meter)
        right.addSpacing(4)

        control_style = f"""
            QPushButton {{
                background: {C.PANEL2}; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER_B}; border-radius: 4px;
                font-family: "Segoe UI Symbol", "Consolas";
                font-size: 15px;
            }}
            QPushButton:hover {{
                background: {C.CARD_HI}; color: {C.WHITE};
                border-color: {C.PRI};
            }}
        """
        self._min_btn = QPushButton("—")
        self._min_btn.setToolTip("Minimize")
        self._max_btn = QPushButton("□")
        self._max_btn.setToolTip("Maximize")
        self._close_btn = QPushButton("×")
        self._close_btn.setToolTip("Close")
        for button in (self._min_btn, self._max_btn, self._close_btn):
            button.setFixedSize(30, 30)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(control_style)
        self._close_btn.setStyleSheet(control_style + f"""
            QPushButton:hover {{
                background: {C.RED}; color: {C.WHITE}; border-color: {C.RED};
            }}
        """)
        self._min_btn.clicked.connect(self.showMinimized)
        self._max_btn.clicked.connect(self._toggle_maximize)
        self._close_btn.clicked.connect(self.close)
        right.addWidget(self._min_btn)
        right.addWidget(self._max_btn)
        right.addWidget(self._close_btn)
        lay.addLayout(right, 5)
        return w

    def _tick_clock(self):
        now = time.time()
        # A 1 s timer that fires late means the Qt thread was blocked. That is
        # the one latency figure worth showing here, so the header reports it
        # rather than a network ping the app never actually measures.
        late = max(0.0, (now - self._last_clock_t - 1.0)) * 1000.0
        self._last_clock_t = now
        self._ping_ms += (late - self._ping_ms) * 0.4
        col = C.GREEN if self._ping_ms < 25 else (C.ACC2 if self._ping_ms < 120 else C.RED)
        self._ping_lbl.setText(f"PING: {self._ping_ms:.0f}ms")
        self._ping_lbl.setStyleSheet(f"color: {col}; background: transparent;")

        self._clock_plate.set_time(time.strftime("%H:%M:%S"),
                                   time.strftime("%a %d %b %Y"))

    # ══════════════════════════════════════════════════════════════════════
    #  Left rail — system diagnostics
    # ══════════════════════════════════════════════════════════════════════

    def _small(self, text: str, color: str = C.TEXT_DIM, size: int = 8,
               bold: bool = False) -> QLabel:
        l = QLabel(text)
        l.setFont(_mono(size, bold))
        l.setStyleSheet(f"color: {color}; background: transparent;")
        return l

    def _build_left_panel(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(_DIAGNOSTICS_H)
        w.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(12, 8, 12, 0)
        lay.setSpacing(10)

        # ── CPU ──────────────────────────────────────────────────────────────
        cpu_card = CornerCard("CPU", tick=6)
        row = QHBoxLayout()
        row.setSpacing(9)
        self._cpu_ring = RingGauge(54, C.PRI, 6)
        row.addWidget(self._cpu_ring, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(3)
        self._cpu_pct_lbl = self._small("--", C.WHITE, 13, True)
        col.addWidget(self._cpu_pct_lbl)
        col.addWidget(self._small("LOAD HISTORY", C.TEXT_MED, 8))
        self._cpu_spark = Sparkline(C.PRI, 48, 25)
        col.addWidget(self._cpu_spark)
        row.addLayout(col, 1)
        cpu_card.body().addLayout(row)
        lay.addWidget(cpu_card, 1)

        # ── RAM ──────────────────────────────────────────────────────────────
        ram_card = CornerCard("RAM", tick=6)
        ram_row = QHBoxLayout()
        self._ram_pct_lbl = self._small("--%", C.ACC2, 13, True)
        ram_row.addWidget(self._ram_pct_lbl)
        ram_row.addStretch()
        self._ram_lbl = self._small("-- / --", C.WHITE, 9, True)
        ram_row.addWidget(self._ram_lbl)
        ram_card.body().addLayout(ram_row)
        self._ram_bar = SegBar(C.ACC2, 9)
        ram_card.body().addWidget(self._ram_bar)
        lay.addWidget(ram_card, 1)

        # ── GPU ──────────────────────────────────────────────────────────────
        gpu_card = CornerCard("GPU", tick=6)
        grow = QHBoxLayout()
        self._gpu_pct_lbl = self._small("N/A", C.WHITE, 13, True)
        grow.addWidget(self._gpu_pct_lbl)
        grow.addStretch()
        self._gpu_temp_lbl = self._small("TEMP  --", C.ACC2, 9, True)
        grow.addWidget(self._gpu_temp_lbl)
        gpu_card.body().addLayout(grow)
        self._gpu_bar = SegBar(C.PRI, 9)
        gpu_card.body().addWidget(self._gpu_bar)
        lay.addWidget(gpu_card, 1)

        # ── STORAGE ──────────────────────────────────────────────────────────
        st_card = CornerCard("STORAGE", tick=6)
        srow = QHBoxLayout()
        srow.setSpacing(8)
        self._disk_ring = RingGauge(54, C.ACC2, 6)
        srow.addWidget(self._disk_ring, 0, Qt.AlignmentFlag.AlignVCenter)
        scol = QVBoxLayout()
        scol.setSpacing(3)
        self._disk_lbl = self._small("-- / --", C.WHITE, 9, True)
        scol.addWidget(self._disk_lbl)
        scol.addWidget(self._small("CAPACITY USED", C.TEXT_MED, 8))
        srow.addLayout(scol, 1)
        st_card.body().addLayout(srow)
        lay.addWidget(st_card, 1)

        # ── NETWORK ──────────────────────────────────────────────────────────
        net_card = CornerCard("NETWORK", tick=6)
        nrow = QHBoxLayout()
        ncol = QVBoxLayout()
        ncol.setSpacing(2)
        self._up_lbl   = self._small("▲  --", C.ACC2, 9, True)
        self._down_lbl = self._small("▼  --", C.PRI, 9, True)
        ncol.addWidget(self._up_lbl)
        ncol.addWidget(self._down_lbl)
        nrow.addLayout(ncol)
        self._net_spark = Sparkline(C.ACC2, 48, 30)
        nrow.addWidget(self._net_spark, 1)
        net_card.body().addLayout(nrow)
        lay.addWidget(net_card, 1)
        return w

    # ══════════════════════════════════════════════════════════════════════
    #  Right rail — cognitive status
    # ══════════════════════════════════════════════════════════════════════

    def _build_right_panel(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(_RIGHT_W)
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(7)

        # ── voice recognition ────────────────────────────────────────────────
        voice_card = CornerCard("VOICE RECOGNITION")
        self._voice_wave = VoiceWave(provider=self.hud.audio_level, height=48)
        voice_card.body().addWidget(self._voice_wave)
        self._voice_card = voice_card
        lay.addWidget(voice_card)

        # ── process log ──────────────────────────────────────────────────────
        proc_card = CornerCard("PROCESS LOG")
        self._proc_rows: dict[str, QLabel] = {}
        for key, label in (("session",  "SESSION"),
                           ("stream",   "DATA STREAM"),
                           ("memory",   "MEMORY")):
            r = QHBoxLayout(); r.setSpacing(6)
            r.addWidget(self._small(label, C.TEXT_MED, 9, True))
            r.addStretch()
            val = self._small("—", C.TEXT_DIM, 9, True)
            self._proc_rows[key] = val
            r.addWidget(val)
            proc_card.body().addLayout(r)
        lay.addWidget(proc_card)
        self._set_proc("session", "STARTING", C.ACC2)
        self._set_proc("stream", "IDLE", C.TEXT_DIM)
        self._set_proc("memory", "LOADED", C.PRI)

        # ── recent commands (activity log) ───────────────────────────────────
        log_card = CornerCard("RECENT COMMANDS")
        self._log = LogWidget()
        self._log.setPlaceholderText("Your recent commands will appear here.")
        self._log.setMinimumHeight(120)
        log_card.body().addWidget(self._log)
        lay.addWidget(log_card, 1)

        # ── file upload ──────────────────────────────────────────────────────
        file_card = CornerCard("FILE UPLOAD")
        self._drop_zone = FileDropZone()
        self._drop_zone.file_selected.connect(self._on_file_selected)
        file_card.body().addWidget(self._drop_zone)
        self._file_hint = QLabel("No file loaded.")
        self._file_hint.setFont(_mono(7))
        self._file_hint.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._file_hint.setWordWrap(True)
        file_card.body().addWidget(self._file_hint)
        lay.addWidget(file_card)

        # ── proactive intelligence pill & mic status indicator ───────────────
        self._proactive_pill = ProactiveStatusPill()
        self._proactive_pill.clicked.connect(self._open_proactive_dashboard)
        lay.addWidget(self._proactive_pill)

        self._mic_badge = MicrophoneStatusBadge(show_shortcut=True)
        self._mic_badge.clicked.connect(self._toggle_mute)
        lay.addWidget(self._mic_badge)

        pro_row = QHBoxLayout(); pro_row.setSpacing(6)
        self._proactive_btn = QPushButton("⚡ PROACTIVE")
        self._proactive_btn.setFixedHeight(26)
        self._proactive_btn.setFont(_mono(8, True))
        self._proactive_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._proactive_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL2}; color: {C.ACC2};
                border: 1px solid {C.BORDER_B}; border-radius: 3px;
            }}
            QPushButton:hover {{ border-color: {C.ACC2}; background: {C.CARD_HI}; }}
        """)
        self._proactive_btn.clicked.connect(self._open_proactive_dashboard)
        pro_row.addWidget(self._proactive_btn, 1)

        self._mic_ctrl_btn = QPushButton("🎙 MIC CTRL")
        self._mic_ctrl_btn.setFixedHeight(26)
        self._mic_ctrl_btn.setFont(_mono(8, True))
        self._mic_ctrl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mic_ctrl_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL2}; color: {C.PRI};
                border: 1px solid {C.BORDER_B}; border-radius: 3px;
            }}
            QPushButton:hover {{ border-color: {C.PRI}; background: {C.CARD_HI}; }}
        """)
        self._mic_ctrl_btn.clicked.connect(self._open_mic_control)
        pro_row.addWidget(self._mic_ctrl_btn, 1)
        lay.addLayout(pro_row)

        # ── actions ──────────────────────────────────────────────────────────
        act = QHBoxLayout(); act.setSpacing(8)
        self._interrupt_btn = QPushButton("STOP SPEAKING  [ESC]")
        self._interrupt_btn.setFixedHeight(32)
        self._interrupt_btn.setFont(_mono(8, True))
        self._interrupt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._interrupt_btn.setStyleSheet(f"""
            QPushButton {{
                background: #140008; color: {C.MUTED_C};
                border: 1px solid {C.MUTED_C}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: #200010; border-color: #ff6688; }}
            QPushButton:pressed {{ background: #300018; }}
        """)
        self._interrupt_btn.clicked.connect(self._do_interrupt)
        act.addWidget(self._interrupt_btn, 1)

        self._mute_btn = QPushButton("MIC ON")
        self._mute_btn.setFixedHeight(32)
        self._mute_btn.setFixedWidth(104)
        self._mute_btn.setFont(_mono(8, True))
        self._mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mute_btn.clicked.connect(self._toggle_mute)
        act.addWidget(self._mute_btn)
        self._style_mute_btn()
        lay.addLayout(act)
        return w

    def _set_proc(self, key: str, text: str, color: str):
        lbl = self._proc_rows.get(key)
        if lbl is not None:
            lbl.setText(f"// {text}")
            lbl.setStyleSheet(f"color: {color}; background: transparent;")

    # ══════════════════════════════════════════════════════════════════════
    #  Centre content panel + footer
    # ══════════════════════════════════════════════════════════════════════

    def _build_content_panel(self) -> QWidget:
        """
        Collapsible panel below the reactor — search results, news, briefings.
        Hidden by default; appears when show_content() is called.
        """
        w = QWidget()
        w.setObjectName("ContentPanel")
        w.setStyleSheet(f"""
            QWidget#ContentPanel {{
                background: {C.PANEL};
                border: 1px solid {C.BORDER_A};
                border-radius: 5px;
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 8, 12, 10)
        lay.setSpacing(5)

        hdr = QHBoxLayout(); hdr.setSpacing(6)
        self._content_title_lbl = QLabel("BRIEFING")
        f = _mono(9, True)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)
        self._content_title_lbl.setFont(f)
        self._content_title_lbl.setStyleSheet(
            f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(self._content_title_lbl)
        hdr.addStretch()

        self._content_ts_lbl = QLabel("")
        self._content_ts_lbl.setFont(_mono(7))
        self._content_ts_lbl.setStyleSheet(
            f"color: {C.TEXT_DIM}; background: transparent;")
        hdr.addWidget(self._content_ts_lbl)

        dismiss = QPushButton("DISMISS  ✕")
        dismiss.setFont(_mono(7))
        dismiss.setFixedHeight(18)
        dismiss.setCursor(Qt.CursorShape.PointingHandCursor)
        dismiss.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 2px; padding: 0 5px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        dismiss.clicked.connect(w.hide)
        hdr.addWidget(dismiss)
        lay.addLayout(hdr)

        sep = QFrame(); sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {C.BORDER}; border: none;")
        lay.addWidget(sep)

        self._content_display = QTextEdit()
        self._content_display.setReadOnly(True)
        self._content_display.setFont(_mono(9))
        self._content_display.setMinimumHeight(60)
        self._content_display.setFrameShape(QFrame.Shape.NoFrame)
        self._content_display.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._content_display.setStyleSheet(f"""
            QTextEdit {{
                background: {C.DARK};
                color: {C.TEXT};
                border: 1px solid {C.BORDER};
                border-radius: 3px;
                padding: 6px 8px;
                selection-background-color: {C.PRI_GHO};
            }}
            QScrollBar:vertical {{ background: transparent; width: 6px; border: none; }}
            QScrollBar::handle:vertical {{ background: {C.BORDER_B};
                border-radius: 3px; min-height: 16px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0; border: none; }}
        """)
        lay.addWidget(self._content_display)
        return w

    def _show_content(self, title: str, text: str):
        """Slot — runs on the Qt main thread. Updates and shows the panel."""
        self._content_title_lbl.setText(title.upper()[:48])
        self._content_ts_lbl.setText(time.strftime("%H:%M:%S"))
        self._content_display.setPlainText(text)
        self._content_display.moveCursor(
            self._content_display.textCursor().MoveOperation.Start
        )
        first_show = not self._content_panel.isVisible()
        self._content_panel.show()
        if first_show:
            total = self._center_split.height()
            self._center_split.setSizes([max(total - 230, 140), 230])

    def _build_footer(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(_FOOTER_H)
        w.setStyleSheet(f"background: {C.DARK}; border-top: 1px solid {C.BORDER};")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(14, 0, 14, 0)
        lay.setSpacing(12)

        self._status_strip = StatusStrip()
        self._status_strip.setFixedWidth(410)
        lay.addWidget(self._status_strip)

        lay.addSpacing(20)
        lay.addLayout(self._build_input_row(), 1)
        lay.addSpacing(24)

        right = QVBoxLayout(); right.setSpacing(0)
        link = QLabel("EXCLUSIVE SUMIT EDITION")
        link.setFont(_mono(8, True))
        link.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        link.setAlignment(Qt.AlignmentFlag.AlignRight)
        right.addWidget(link)
        self._link_lbl = QLabel("144Hz ONLINE")
        self._link_lbl.setFont(_mono(7, True))
        self._link_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._link_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        right.addWidget(self._link_lbl)
        lay.addLayout(right)
        return w

    def _build_input_row(self) -> QHBoxLayout:
        row = QHBoxLayout(); row.setSpacing(8)
        self._input = QLineEdit()
        self._input.setPlaceholderText(
            f"Ask {self._assistant_name.upper()} anything… (or speak in Hindi)"
        )
        self._input.setFont(_mono(10))
        self._input.setFixedHeight(36)
        self._input.setMinimumWidth(400)
        self._input.setStyleSheet(f"""
            QLineEdit {{
                background: {C.CARD}; color: {C.WHITE};
                border: 1.5px solid {C.BORDER_A}; border-radius: 18px;
                padding: 4px 18px;
                selection-background-color: {C.PRI_GHO};
            }}
            QLineEdit:focus {{
                border: 1.5px solid {C.PRI};
                background: {C.CARD_HI};
            }}
        """)
        self._input.returnPressed.connect(self._send)
        row.addWidget(self._input)

        send = QPushButton("➤")
        send.setFixedSize(36, 36)
        send.setFont(_mono(12, True))
        send.setCursor(Qt.CursorShape.PointingHandCursor)
        send.setToolTip("Send (or press Enter)")
        send.setStyleSheet(f"""
            QPushButton {{
                background: {C.CARD}; color: {C.PRI};
                border: 1.5px solid {C.PRI_DIM}; border-radius: 18px;
            }}
            QPushButton:hover {{
                background: {C.PRI_GHO};
                border: 1.5px solid {C.PRI};
                color: {C.WHITE};
            }}
        """)
        send.clicked.connect(self._send)
        row.addWidget(send)
        return row

    # ══════════════════════════════════════════════════════════════════════
    #  Metrics
    # ══════════════════════════════════════════════════════════════════════

    def _update_metrics(self):
        snap = _metrics.snapshot()

        cpu = snap["cpu"]
        self._cpu_ring.set_value(cpu)
        self._cpu_pct_lbl.setText(f"{cpu:.0f}%")
        self._cpu_spark.push(cpu)

        mem = snap["mem"]
        self._ram_bar.set_value(mem)
        self._ram_pct_lbl.setText(f"{mem:.0f}%")
        if snap["mem_total"] > 0:
            self._ram_lbl.setText(
                f"{_fmt_gb(snap['mem_used'])} / {_fmt_gb(snap['mem_total'])}")

        gpu = snap["gpu"]
        if gpu >= 0:
            self._gpu_pct_lbl.setText(f"{gpu:.0f}%")
            self._gpu_bar.set_value(gpu)
        else:
            self._gpu_pct_lbl.setText("N/A")
            self._gpu_bar.set_value(0)
        gtmp = snap["gtmp"]
        self._gpu_temp_lbl.setText(f"TEMP  {gtmp:.0f}°C" if gtmp >= 0 else "TEMP  --")

        disk = snap["disk"]
        self._disk_ring.set_value(disk)
        if snap["disk_total"] > 0:
            self._disk_lbl.setText(
                f"{_fmt_gb(snap['disk_used'])} / {_fmt_gb(snap['disk_total'])}")

        up, down = snap["up"], snap["down"]

        def _rate(v: float) -> str:
            return f"{v*1024:.0f} KB/s" if v < 1.0 else f"{v:.1f} MB/s"

        self._up_lbl.setText(f"▲  {_rate(up)}")
        self._down_lbl.setText(f"▼  {_rate(down)}")
        self._net_spark.push(min(100.0, snap["net"] * 10))   # 10 MB/s = full scale

        load = cpu * 0.5 + mem * 0.3 + (max(0.0, gpu) if gpu >= 0 else cpu) * 0.2
        self._load_meter.set_value(load)

    # ══════════════════════════════════════════════════════════════════════
    #  Camera
    # ══════════════════════════════════════════════════════════════════════

    def _show_camera_frame(self, img_bytes: bytes):
        """Slot — display the camera preview overlay (main thread)."""
        self._cam_preview.show_frame(img_bytes)
        self._place_cam_preview()

    def _place_cam_preview(self):
        cw = self.centralWidget()
        pw = _CameraPreview._W
        ph = self._cam_preview.height() or _CameraPreview._H
        self._cam_preview.setGeometry(
            max(0, cw.width() - _RIGHT_W - pw - 24),
            max(0, cw.height() - ph - _FOOTER_H - 12),
            pw, ph,
        )

    def _on_cam_stream(self, start: bool) -> None:
        if start:
            self._hud_cam_stack.setCurrentIndex(1)
        else:
            self._hud_cam_stack.setCurrentIndex(0)
            self._cam_live_lbl.clear()

    def _on_cam_frame(self, data: bytes) -> None:
        px = QPixmap()
        px.loadFromData(data)
        if not px.isNull():
            w, h = self._cam_live_lbl.width(), self._cam_live_lbl.height()
            if w > 1 and h > 1:
                self._cam_live_lbl.setPixmap(
                    px.scaled(w, h,
                              Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
                )

    def start_camera_stream(self) -> None:
        self._cam_stop.clear()
        self._cam_stream_sig.emit(True)
        t = threading.Thread(target=self._cam_loop, daemon=True, name="cam-stream")
        t.start()

    def _cam_loop(self) -> None:
        try:
            import cv2
            # Reuse camera index detected by screen_processor (cached in api_keys.json)
            cam_idx = 0
            try:
                cfg = json.loads((CONFIG_DIR / "api_keys.json").read_text())
                cam_idx = int(cfg.get("camera_index", 0))
            except Exception:
                pass
            try:
                backend = cv2.CAP_DSHOW if _OS == "Windows" else cv2.CAP_ANY
            except AttributeError:
                backend = 0
            cap = cv2.VideoCapture(cam_idx, backend)
            if not cap.isOpened():
                cap = cv2.VideoCapture(0)
            if not cap.isOpened():
                return
            # warm-up frames
            for _ in range(5):
                cap.read()
            while not self._cam_stop.wait(0.033) and cap.isOpened():
                ret, frame = cap.read()
                if ret and frame is not None:
                    _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 65])
                    self._cam_frame_sig.emit(buf.tobytes())
            cap.release()
        except Exception as e:
            print(f"[Camera] Stream error: {e}")
        finally:
            self._cam_stream_sig.emit(False)

    def stop_camera_stream(self) -> None:
        self._cam_stop.set()

    # ══════════════════════════════════════════════════════════════════════
    #  Icon generation — SYRA emblem, rendered with Pillow
    # ══════════════════════════════════════════════════════════════════════

    @staticmethod
    def _build_syra_icon(out_path: Path) -> bool:
        """Create a multi-resolution Windows icon from the SYRA logo asset."""
        try:
            from PIL import Image
        except ImportError as e:
            print(f"[Shortcut] Pillow is unavailable; cannot create the SYRA icon: {e}")
            return False

        logo_path = Path(__file__).resolve().parent / "assets" / "syra_logo.png"
        try:
            with Image.open(logo_path) as source:
                logo = source.convert("RGBA")
            sizes = [256, 128, 64, 48, 32, 16]
            frames = [logo.resize((size, size), Image.LANCZOS) for size in sizes]
            frames[0].save(out_path, format="ICO", append_images=frames[1:],
                           sizes=[(s, s) for s in sizes])
            return True
        except Exception as e:
            print(f"[Shortcut] Icon generation failed: {e}")
            return False

    @staticmethod
    def _create_lnk_windows(lnk: str, target: str, args: str,
                            work_dir: str, icon_loc: str) -> None:
        """
        Create a Windows .lnk shortcut WITHOUT launching PowerShell or cmd.
        Tries win32com (pywin32) first; falls back to wscript.exe + VBScript.
        wscript.exe is a GUI-mode host — it never opens a console window.
        """
        try:
            from win32com.client import Dispatch   # type: ignore
            sh = Dispatch("WScript.Shell")
            sc = sh.CreateShortCut(lnk)
            sc.TargetPath       = target
            sc.Arguments        = f'"{args}"'
            sc.WorkingDirectory = work_dir
            sc.Description      = "SYRA"
            sc.IconLocation     = icon_loc
            sc.save()
            return
        except ImportError:
            pass

        vbs = "\n".join([
            'Set ws = CreateObject("WScript.Shell")',
            f'Set sc = ws.CreateShortcut("{lnk}")',
            f'sc.TargetPath = "{target}"',
            f'sc.Arguments = Chr(34) & "{args}" & Chr(34)',
            f'sc.WorkingDirectory = "{work_dir}"',
            'sc.Description = "SYRA"',
            f'sc.IconLocation = "{icon_loc}"',
            'sc.Save',
        ])
        import tempfile
        fd, tmp = tempfile.mkstemp(suffix=".vbs")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(vbs)
            proc = subprocess.Popen(
                ["wscript.exe", "/nologo", tmp],
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
            )
            proc.wait(timeout=10)
        finally:
            try:
                os.unlink(tmp)
            except Exception:
                pass

    @staticmethod
    def _get_desktop_dir() -> Path:
        """
        Resolve the user's REAL desktop directory instead of assuming
        ~/Desktop, which breaks when:
          • OneDrive "Known Folder Move" relocates the desktop
            (C:/Users/x/OneDrive/Desktop) — very common on Win 10/11;
          • the XDG desktop is localized on Linux (~/Masaüstü,
            ~/Schreibtisch, ~/Bureau, …).
        Falls back to ~/Desktop only as a last resort.
        """
        home = Path.home()
        _os = platform.system()

        if _os == "Windows":
            try:
                import ctypes
                from ctypes import wintypes

                class _GUID(ctypes.Structure):
                    _fields_ = [("Data1", wintypes.DWORD),
                                ("Data2", wintypes.WORD),
                                ("Data3", wintypes.WORD),
                                ("Data4", ctypes.c_ubyte * 8)]

                # FOLDERID_Desktop {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}
                fid = _GUID(0xB4BFCC3A, 0xDB2C, 0x424C,
                            (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9,
                                                 0x9A, 0x87, 0xC6, 0x41))
                buf = ctypes.c_wchar_p()
                if ctypes.windll.shell32.SHGetKnownFolderPath(
                        ctypes.byref(fid), 0, None, ctypes.byref(buf)) == 0:
                    p = Path(buf.value)
                    ctypes.windll.ole32.CoTaskMemFree(buf)
                    if p.is_dir():
                        return p
            except Exception:
                pass

            try:
                import winreg
                with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion"
                        r"\Explorer\User Shell Folders") as key:
                    val, _t = winreg.QueryValueEx(key, "Desktop")
                p = Path(os.path.expandvars(val))
                if p.is_dir():
                    return p
            except Exception:
                pass

        elif _os == "Linux":
            try:
                out = subprocess.run(["xdg-user-dir", "DESKTOP"],
                                     capture_output=True, text=True, timeout=5)
                p = Path(out.stdout.strip())
                if out.stdout.strip() and p != home and p.is_dir():
                    return p
            except Exception:
                pass
            try:
                cfg = home / ".config" / "user-dirs.dirs"
                for line in cfg.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("XDG_DESKTOP_DIR"):
                        val = line.split("=", 1)[1].strip().strip('"')
                        p = Path(val.replace("$HOME", str(home)))
                        if p != home and p.is_dir():
                            return p
            except Exception:
                pass

        # macOS: ~/Desktop is always the real path (localization is
        # display-only). Everything else lands here as a last resort.
        return home / "Desktop"

    def _create_desktop_shortcut(self):
        """
        Create a desktop shortcut on Windows / macOS / Linux.
        Never opens a terminal, console, or PowerShell window on any platform.
        """
        import stat as _stat
        script  = Path(__file__).resolve().parent / "main.py"
        python  = Path(sys.executable)
        desktop = self._get_desktop_dir()

        ico_path = Path(__file__).resolve().parent / "config" / "syra.ico"
        if not ico_path.exists():
            self._build_syra_icon(ico_path)

        try:
            _os = platform.system()

            if _os == "Windows":
                pythonw  = python.parent / "pythonw.exe"
                target   = str(pythonw if pythonw.exists() else python)
                lnk      = str(desktop / "SYRA.lnk")
                icon_loc = str(ico_path) if ico_path.exists() else f"{target},0"
                self._create_lnk_windows(lnk, target, str(script),
                                         str(script.parent), icon_loc)

            elif _os == "Darwin":
                app     = desktop / "SYRA.app"
                mac_dir = app / "Contents" / "MacOS"
                res_dir = app / "Contents" / "Resources"
                mac_dir.mkdir(parents=True, exist_ok=True)
                res_dir.mkdir(exist_ok=True)

                launcher = mac_dir / "JARVIS"
                launcher.write_text(
                    "#!/usr/bin/env bash\n"
                    f'cd "{script.parent}"\n'
                    f'exec "{python}" "{script}"\n'
                )
                launcher.chmod(launcher.stat().st_mode
                               | _stat.S_IEXEC | _stat.S_IXGRP | _stat.S_IXOTH)

                (app / "Contents" / "Info.plist").write_text(
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                    '<plist version="1.0"><dict>\n'
                    '  <key>CFBundleExecutable</key><string>JARVIS</string>\n'
                    '  <key>CFBundleIdentifier</key>'
                    '<string>com.jarvis.assistant</string>\n'
                    '  <key>CFBundleName</key><string>SYRA</string>\n'
                    '  <key>CFBundlePackageType</key><string>APPL</string>\n'
                    '  <key>CFBundleVersion</key><string>1.0</string>\n'
                    '</dict></plist>\n'
                )

                try:
                    import PIL.Image
                    icns = res_dir / "AppIcon.icns"
                    PIL.Image.open(ico_path).save(icns, format="ICNS")
                    plist = app / "Contents" / "Info.plist"
                    txt = plist.read_text()
                    plist.write_text(
                        txt.replace(
                            '</dict></plist>',
                            '  <key>CFBundleIconFile</key>'
                            '<string>AppIcon</string>\n</dict></plist>\n',
                        )
                    )
                except Exception:
                    pass  # icon is optional

            else:
                png_path = ico_path.with_suffix(".png")
                if not png_path.exists() and ico_path.exists():
                    try:
                        import PIL.Image
                        PIL.Image.open(ico_path).resize(
                            (256, 256), PIL.Image.LANCZOS
                        ).save(png_path, format="PNG")
                    except Exception:
                        png_path = ico_path  # fallback to .ico

                icon_line = f"Icon={png_path}\n" if png_path.exists() else ""
                desk = desktop / "SYRA.desktop"
                desk.write_text(
                    "[Desktop Entry]\n"
                    "Name=SYRA\n"
                    f"Exec={python} {script}\n"
                    f"Path={script.parent}\n"
                    "Type=Application\n"
                    "Terminal=false\n"
                    "Categories=Utility;\n"
                    + icon_line
                )
                desk.chmod(desk.stat().st_mode | 0o755)

            self._log.append_log("SYS: Desktop shortcut created.")
        except Exception as e:
            self._log.append_log(f"ERR: Shortcut failed — {e}")

    # ══════════════════════════════════════════════════════════════════════
    #  Window behaviour
    # ══════════════════════════════════════════════════════════════════════

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _toggle_maximize(self):
        if self.isMaximized() or self.isFullScreen():
            self.showNormal()
        else:
            self.showMaximized()
        self._update_maximize_button()

    def _update_maximize_button(self):
        if not hasattr(self, "_max_btn"):
            return
        maximized = self.isMaximized() or self.isFullScreen()
        self._max_btn.setText("❐" if maximized else "□")
        self._max_btn.setToolTip("Restore" if maximized else "Maximize")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cw = self.centralWidget()
        self._update_maximize_button()
        if self._overlay and self._overlay.isVisible():
            ow, oh = 460, 390
            self._overlay.setGeometry((cw.width() - ow) // 2,
                                      (cw.height() - oh) // 2, ow, oh)
        if self._remote_overlay and self._remote_overlay.isVisible():
            ow, oh = RemoteKeyOverlay._OW, RemoteKeyOverlay._OH
            self._remote_overlay.setGeometry((cw.width() - ow) // 2,
                                             (cw.height() - oh) // 2, ow, oh)
        if self._customize_overlay and self._customize_overlay.isVisible():
            ow, oh = CustomizeOverlay._OW, CustomizeOverlay._OH
            oh = min(oh, cw.height() - 16)
            self._customize_overlay.setGeometry((cw.width() - ow) // 2,
                                                (cw.height() - oh) // 2, ow, oh)
        if hasattr(self, "_cam_preview"):
            self._place_cam_preview()
        if hasattr(self, "_clipboard_panel") and self._clipboard_panel.isVisible():
            self._position_clipboard_panel()
        if hasattr(self, "_quick_drawer") and self._quick_drawer.isVisible():
            self._position_quick_drawer()

    # ══════════════════════════════════════════════════════════════════════
    #  Quick drawer
    # ══════════════════════════════════════════════════════════════════════

    def _build_quick_drawer(self) -> QWidget:
        """Floating panel shown when the ⚙ header button is toggled."""
        _BTN_STYLE_PRI = f"""
            QPushButton {{
                background: #00091a; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
                text-align: left; padding: 0 8px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
        """
        _BTN_STYLE_DIM = f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B}; }}
        """

        w = QWidget(self.centralWidget())
        w.setObjectName("QuickDrawer")
        w.setStyleSheet(f"""
            QWidget#QuickDrawer {{
                background: {C.DARK};
                border: 1px solid {C.BORDER_B};
                border-top: none;
                border-radius: 0 0 6px 6px;
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(5)

        hdr = QLabel("CONTROLS")
        hdr.setFont(_mono(8, True))
        hdr.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent; "
                          f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(hdr)

        remote_btn = QPushButton("◉  REMOTE CONTROL")
        remote_btn.setFixedHeight(30)
        remote_btn.setFont(_mono(8, True))
        remote_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remote_btn.setStyleSheet(_BTN_STYLE_PRI)
        remote_btn.clicked.connect(self._open_remote)
        lay.addWidget(remote_btn)

        fs_btn = QPushButton("⛶  FULLSCREEN  [F11]")
        fs_btn.setFixedHeight(26)
        fs_btn.setFont(_mono(7))
        fs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        fs_btn.setStyleSheet(_BTN_STYLE_DIM)
        fs_btn.clicked.connect(self._toggle_fullscreen)
        lay.addWidget(fs_btn)

        sc_btn = QPushButton("⊞  CREATE DESKTOP SHORTCUT")
        sc_btn.setFixedHeight(26)
        sc_btn.setFont(_mono(7))
        sc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        sc_btn.setStyleSheet(_BTN_STYLE_DIM)
        sc_btn.clicked.connect(self._create_desktop_shortcut)
        lay.addWidget(sc_btn)

        self._autostart_btn = QPushButton("◉  AUTO-START: OFF")
        self._autostart_btn.setFixedHeight(26)
        self._autostart_btn.setFont(_mono(7))
        self._autostart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._autostart_btn.clicked.connect(self._toggle_autostart)
        lay.addWidget(self._autostart_btn)

        self._brief_btn = QPushButton()
        self._brief_btn.setFixedHeight(26)
        self._brief_btn.setFont(_mono(7))
        self._brief_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._brief_btn.clicked.connect(self._toggle_brief)
        lay.addWidget(self._brief_btn)

        # ── Wake word ────────────────────────────────────────────────────────
        self._wake_btn = QPushButton()
        self._wake_btn.setFixedHeight(26)
        self._wake_btn.setFont(_mono(7))
        self._wake_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._wake_btn.clicked.connect(self._toggle_wake_word)
        lay.addWidget(self._wake_btn)

        self._wake_sleep_btn = QPushButton()
        self._wake_sleep_btn.setFixedHeight(26)
        self._wake_sleep_btn.setFont(_mono(7))
        self._wake_sleep_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._wake_sleep_btn.clicked.connect(self._tap_wake_manual)
        lay.addWidget(self._wake_sleep_btn)
        # Neutral placeholder now; the real state (which may load the model to
        # check readiness) is resolved lazily the first time the drawer opens.
        self._wake_btn.setText("🎙  WAKE WORD")
        self._wake_btn.setStyleSheet(_BTN_STYLE_DIM)
        self._wake_sleep_btn.hide()

        audio_btn = QPushButton("🎧  AUDIO DEVICES")
        audio_btn.setFixedHeight(26)
        audio_btn.setFont(_mono(7))
        audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        audio_btn.setStyleSheet(_BTN_STYLE_DIM)
        audio_btn.clicked.connect(self._open_audio_devices)
        lay.addWidget(audio_btn)

        mem_btn = QPushButton("🧠  MEMORY")
        mem_btn.setFixedHeight(26)
        mem_btn.setFont(_mono(7))
        mem_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        mem_btn.setStyleSheet(_BTN_STYLE_DIM)
        mem_btn.clicked.connect(self._open_memory_panel)
        lay.addWidget(mem_btn)

        plugin_btn = QPushButton("🧩  PLUGINS")
        plugin_btn.setFixedHeight(26)
        plugin_btn.setFont(_mono(7))
        plugin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        plugin_btn.setStyleSheet(_BTN_STYLE_DIM)
        plugin_btn.clicked.connect(self._open_plugin_manager)
        lay.addWidget(plugin_btn)

        settings_btn = QPushButton("⚙  PLUGIN SETTINGS")
        settings_btn.setFixedHeight(26)
        settings_btn.setFont(_mono(7))
        settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        settings_btn.setStyleSheet(_BTN_STYLE_DIM)
        settings_btn.clicked.connect(self._open_plugin_settings)
        lay.addWidget(settings_btn)

        pro_btn = QPushButton("⚡  PROACTIVE DASHBOARD")
        pro_btn.setFixedHeight(26)
        pro_btn.setFont(_mono(7))
        pro_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        pro_btn.setStyleSheet(_BTN_STYLE_PRI)
        pro_btn.clicked.connect(self._open_proactive_dashboard)
        lay.addWidget(pro_btn)

        mic_btn = QPushButton("🎙  MICROPHONE CONTROL")
        mic_btn.setFixedHeight(26)
        mic_btn.setFont(_mono(7))
        mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        mic_btn.setStyleSheet(_BTN_STYLE_DIM)
        mic_btn.clicked.connect(self._open_mic_control)
        lay.addWidget(mic_btn)

        w.adjustSize()
        return w

    def _toggle_drawer(self, checked: bool):
        if checked:
            self._refresh_wake_btns()   # resolve wake state on open (lazy)
            self._position_quick_drawer()
            self._quick_drawer.show()
            self._quick_drawer.raise_()
        else:
            self._quick_drawer.hide()

    def _position_quick_drawer(self):
        if not hasattr(self, "_quick_drawer"):
            return
        _W = 226
        self._quick_drawer.setFixedWidth(_W)
        self._quick_drawer.adjustSize()
        self._quick_drawer.setGeometry(12, _HEADER_H, _W,
                                       self._quick_drawer.sizeHint().height())

    # ══════════════════════════════════════════════════════════════════════
    #  Auto-start
    # ══════════════════════════════════════════════════════════════════════

    def _check_autostart(self) -> bool:
        """Returns True if auto-start is currently registered on this OS."""
        try:
            if _OS == "Windows":
                import winreg
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ)
                try:
                    winreg.QueryValueEx(key, "JARVIS_AI")
                    return True
                except FileNotFoundError:
                    return False
                finally:
                    winreg.CloseKey(key)
            elif _OS == "Darwin":
                return (Path.home() / "Library" / "LaunchAgents"
                        / "com.jarvis.assistant.plist").exists()
            else:
                return (Path.home() / ".config" / "autostart" / "jarvis.desktop").exists()
        except Exception:
            return False

    def _toggle_autostart(self):
        currently_on = self._check_autostart()
        try:
            script = str(Path(__file__).resolve().parent / "main.py")
            if _OS == "Windows":
                import winreg
                reg = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                    winreg.KEY_ALL_ACCESS)
                if currently_on:
                    winreg.DeleteValue(reg, "JARVIS_AI")
                else:
                    pythonw = Path(sys.executable).parent / "pythonw.exe"
                    exe = str(pythonw if pythonw.exists() else sys.executable)
                    winreg.SetValueEx(reg, "JARVIS_AI", 0, winreg.REG_SZ,
                                      f'"{exe}" "{script}"')
                winreg.CloseKey(reg)
            elif _OS == "Darwin":
                plist_dir = Path.home() / "Library" / "LaunchAgents"
                plist_dir.mkdir(parents=True, exist_ok=True)
                plist = plist_dir / "com.jarvis.assistant.plist"
                if currently_on:
                    plist.unlink(missing_ok=True)
                else:
                    plist.write_text(
                        '<?xml version="1.0" encoding="UTF-8"?>\n'
                        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                        '<plist version="1.0"><dict>\n'
                        '  <key>Label</key><string>com.jarvis.assistant</string>\n'
                        '  <key>ProgramArguments</key><array>\n'
                        f'    <string>{sys.executable}</string>\n'
                        f'    <string>{script}</string>\n'
                        '  </array>\n'
                        '  <key>RunAtLoad</key><true/>\n'
                        '</dict></plist>\n'
                    )
            else:
                desk_dir = Path.home() / ".config" / "autostart"
                desk_dir.mkdir(parents=True, exist_ok=True)
                desk = desk_dir / "jarvis.desktop"
                if currently_on:
                    desk.unlink(missing_ok=True)
                else:
                    desk.write_text(
                        "[Desktop Entry]\n"
                        f"Name={self._assistant_name}\n"
                        f"Exec={sys.executable} {script}\n"
                        "Type=Application\nTerminal=false\n"
                        "X-GNOME-Autostart-enabled=true\n"
                    )
            enabled = not currently_on
            self._update_autostart_btn(enabled)
            self._log.append_log(
                f"SYS: Auto-start {'enabled' if enabled else 'disabled'}.")
        except Exception as e:
            self._log.append_log(f"ERR: Auto-start failed — {e}")

    def _update_autostart_btn(self, enabled: bool):
        if not hasattr(self, "_autostart_btn"):
            return
        if enabled:
            self._autostart_btn.setText("◉  AUTO-START: ON")
            self._autostart_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                    text-align: left; padding: 0 8px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            self._autostart_btn.setText("◉  AUTO-START: OFF")
            self._autostart_btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                    text-align: left; padding: 0 8px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
            """)

    def _toggle_brief(self):
        from memory.config_manager import get_brief_enabled, save_brief_enabled
        new_val = not get_brief_enabled()
        save_brief_enabled(new_val)
        self._update_brief_btn(new_val)

    def _update_brief_btn(self, enabled: bool):
        if not hasattr(self, "_brief_btn"):
            return
        if enabled:
            self._brief_btn.setText("☀  MORNING BRIEF: ON")
            self._brief_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                    text-align: left; padding: 0 8px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            self._brief_btn.setText("☀  MORNING BRIEF: OFF")
            self._brief_btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                    text-align: left; padding: 0 8px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
            """)

    # ══════════════════════════════════════════════════════════════════════
    #  Wake word
    # ══════════════════════════════════════════════════════════════════════

    def _wake_state(self) -> dict:
        """Combined state for the two wake-word buttons. Readiness is a cheap,
        deterministic on-disk check now (see core.wake_word.is_ready), so there
        is nothing to cache — the button never flickers to a stale value."""
        if self.wake_get_state:
            try:
                s = self.wake_get_state()
                return {"ready": bool(s.get("ready")),
                        "enabled": bool(s.get("enabled")),
                        "awake": bool(s.get("awake"))}
            except Exception:
                pass
        # Before JarvisLive has wired its callback (drawer built at startup).
        ready, enabled = False, False
        try:
            from core.wake_word import is_ready
            from memory.config_manager import get_wake_word_enabled
            ready, enabled = is_ready(), get_wake_word_enabled()
        except Exception:
            pass
        return {"ready": ready, "enabled": enabled, "awake": True}

    def _refresh_wake_btns(self):
        if not hasattr(self, "_wake_btn"):
            return
        st = self._wake_state()
        _on = f"""
            QPushButton {{ background: #001a08; color: {C.GREEN};
                border: 1px solid {C.GREEN_D}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ background: #002010; }}"""
        _off = f"""
            QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}"""
        self._wake_btn.setEnabled(True)
        if not st["ready"]:
            self._wake_btn.setText("⬇  WAKE WORD: DOWNLOAD")
            self._wake_btn.setStyleSheet(_off)
            self._wake_sleep_btn.hide()
        elif st["enabled"]:
            self._wake_btn.setText("🎙  WAKE WORD: ON")
            self._wake_btn.setStyleSheet(_on)
            self._wake_sleep_btn.show()
            self._wake_sleep_btn.setText("😴  SLEEP NOW" if st["awake"] else "👂  WAKE NOW")
            self._wake_sleep_btn.setStyleSheet(_off)
        else:
            self._wake_btn.setText("🎙  WAKE WORD: OFF")
            self._wake_btn.setStyleSheet(_off)
            self._wake_sleep_btn.hide()

    def _toggle_wake_word(self):
        st = self._wake_state()
        if not st["ready"]:
            # First time: download openwakeword + model in a worker thread.
            self._wake_btn.setText("⬇  DOWNLOADING… (one-time)")
            self._wake_btn.setEnabled(False)

            def _work():
                try:
                    from core.wake_word import install_and_download
                    ok, msg = install_and_download(
                        logger=lambda m: self._log_sig.emit(f"SYS: {m}"))
                except Exception as e:
                    ok, msg = False, str(e)
                if ok and self.on_wake_toggle:
                    try:
                        self.on_wake_toggle(True)   # auto-enable after a successful download
                    except Exception:
                        pass
                self._wake_dl_sig.emit(ok, msg)

            threading.Thread(target=_work, daemon=True).start()
            return
        # Already downloaded → just flip enabled/disabled through JarvisLive.
        if self.on_wake_toggle:
            try:
                self.on_wake_toggle(not st["enabled"])
            except Exception:
                pass
        self._refresh_wake_btns()

    def _on_wake_install_done(self, ok: bool, msg: str):
        self._log_sig.emit(
            f"SYS: {'Wake word ready.' if ok else 'Wake word setup failed: ' + msg}")
        self._refresh_wake_btns()

    def _tap_wake_manual(self):
        if self.on_wake_manual:
            try:
                self.on_wake_manual()
            except Exception:
                pass
        self._refresh_wake_btns()

    # ══════════════════════════════════════════════════════════════════════
    #  Files, remote, customisation
    # ══════════════════════════════════════════════════════════════════════

    def _on_file_selected(self, path: str):
        self._current_file = path
        p    = Path(path)
        cat  = _file_category(p)
        icon, _ = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        try:
            size = _fmt_size(p.stat().st_size)
        except OSError:
            size = "—"
        self._file_hint.setText(
            f"{icon}  {p.name} · {size} — tell {self._assistant_name} what to do with it.")
        self._log.append_log(f"FILE: {p.name} ({size}) loaded")
        if self.on_text_command:
            msg = (
                f"[FILE_UPLOADED] path={path} | name={p.name} | "
                f"type={p.suffix.lstrip('.')} | size={size} | "
                f"Briefly tell the user you can see the file '{p.name}' "
                f"({size}) has been uploaded and ask what they'd like to do with it."
            )
            threading.Thread(target=self.on_text_command, args=(msg,), daemon=True).start()

    def notify_phone_connected(self) -> None:
        if self._remote_overlay and self._remote_overlay.isVisible():
            self._remote_overlay.mark_connected()

    def _open_remote(self):
        if not self.on_remote_clicked:
            self._log.append_log("SYS: Dashboard not running — remote unavailable.")
            return
        result = self.on_remote_clicked()
        if not result:
            self._log.append_log("SYS: Could not generate remote key.")
            return
        url    = result[0]
        key    = result[1]
        auto   = result[2] if len(result) >= 3 else ""
        manual = result[3] if len(result) >= 4 else url
        if self._remote_overlay:
            self._remote_overlay._do_close()
        cw  = self.centralWidget()
        ow, oh = RemoteKeyOverlay._OW, RemoteKeyOverlay._OH
        ov  = RemoteKeyOverlay(url, key, auto_login_url=auto, manual_url=manual,
                               expiry_secs=600, parent=cw)
        ov.set_new_key_callback(self.on_remote_clicked)
        ov.setGeometry((cw.width() - ow) // 2, (cw.height() - oh) // 2, ow, oh)
        ov.closed.connect(lambda: setattr(self, "_remote_overlay", None))
        ov.show()
        ov.raise_()
        self._remote_overlay = ov
        self._log.append_log(f"SYS: Remote key generated — manual: {manual or url}")

    def _open_customize(self):
        cfg = _read_full_config()
        if self._customize_overlay:
            self._customize_overlay.hide()
        cw = self.centralWidget()
        ov = CustomizeOverlay(
            normalize_assistant_name(cfg.get("assistant_name")),
            cfg.get("user_name", ""),
            cfg.get("ui_color", "") or DEFAULT_UI_COLOR,
            cfg.get("voice_name", ""),
            parent=cw,
        )
        ow, oh = CustomizeOverlay._OW, CustomizeOverlay._OH
        oh = min(oh, cw.height() - 16)
        ov.setGeometry((cw.width() - ow) // 2, (cw.height() - oh) // 2, ow, oh)
        ov.on_preview = self._preview_ui_color
        ov.saved.connect(self._apply_name_update)
        ov.show()
        ov.raise_()
        self._customize_overlay = ov

    def _preview_ui_color(self, hex_color: str):
        """Live preview — paints the whole interface the new colour
        (does NOT write to config)."""
        old = current_palette()
        if apply_ui_accent(hex_color):
            retheme_all_widgets(old, current_palette())

    def _apply_name_update(self, name: str, user_name: str, ui_color: str = "",
                           voice: str = ""):
        """Update all name/theme-dependent UI elements and persist to config."""
        self._assistant_name = normalize_assistant_name(name)
        display = self._assistant_name.upper()
        self.setWindowTitle(f"{display} — {APP_VERSION}")
        self._assistant_lbl.setText(display)
        self._input.setPlaceholderText(
            f"Ask {display} anything… (or speak in Hindi)"
        )
        self._log._ai_name_lc = self._assistant_name.lower()
        self.hud._assistant_name = display

        color_changed = False
        if ui_color:
            old = current_palette()
            if apply_ui_accent(ui_color):
                # Live-paint the whole interface (panels, buttons, borders, HUD)
                retheme_all_widgets(old, current_palette())
                color_changed = old["PRI"] != C.PRI

        # Voice change → persist and, if it actually changed, rebuild the Live
        # session so the new voice takes effect (it's fixed at connect time).
        voice_changed = False
        if voice:
            from memory.config_manager import get_voice, save_voice
            if voice != get_voice():
                save_voice(voice)
                voice_changed = True

        try:
            data = _read_full_config()
            data["assistant_name"] = self._assistant_name
            data["user_name"] = user_name.strip()
            if ui_color:
                data["ui_color"] = ui_color.strip().lower()
            API_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")
            self._log.append_log(f"SYS: Identity updated — {display}")
            if color_changed:
                self._log.append_log(f"SYS: UI colour applied — {ui_color}")
            if voice_changed:
                self._log.append_log(f"SYS: Voice set — {voice}")
        except Exception as e:
            self._log.append_log(f"ERR: Config save failed — {e}")

        if voice_changed and self.on_voice_change:
            self.on_voice_change()

    def _centre_overlay(self, ov) -> None:
        """Place a floating overlay in the middle of the reactor and show it."""
        cw = self.centralWidget()
        ov.adjustSize()
        ov.setGeometry(
            max(0, (cw.width()  - ov.width())  // 2),
            max(0, (cw.height() - ov.height()) // 2),
            ov.width(), ov.height(),
        )
        ov.show()
        ov.raise_()

    def _open_audio_devices(self):
        ov = AudioDeviceOverlay(parent=self.centralWidget())
        ov.picked.connect(self._on_audio_devices_applied)
        self._centre_overlay(ov)
        self._audio_overlay = ov            # keep a reference so it isn't GC'd

    def _on_audio_devices_applied(self):
        self._log.append_log("SYS: Audio devices updated.")
        if self.on_audio_device_change:
            self.on_audio_device_change()

    def _open_memory_panel(self):
        ov = MemoryOverlay(parent=self.centralWidget())
        self._centre_overlay(ov)
        self._memory_overlay = ov

    # ── Irreversible-action confirmation ─────────────────────────────────────

    def _show_confirm_banner(self, title: str, detail: str):
        self._hide_confirm_banner()
        ov = ConfirmBanner(title, detail, parent=self.centralWidget())
        ov.answered.connect(self._on_confirm_answered)
        self._centre_overlay(ov)
        self._confirm_overlay = ov

    def _hide_confirm_banner(self):
        ov = getattr(self, "_confirm_overlay", None)
        if ov is not None:
            ov.hide()
            ov.deleteLater()
            self._confirm_overlay = None

    def _on_confirm_answered(self, accepted: bool):
        # Tear the banner down first: core.confirm.resolve() may be about to
        # shut the machine down, and a live widget mid-callback is not where you
        # want to be when that happens.
        self._hide_confirm_banner()
        try:
            from core.confirm import resolve
            resolve(bool(accepted))
        except Exception as e:
            self._log.append_log(f"ERR: Confirmation failed — {e}")

    def _open_plugin_manager(self):
        plugins = self.get_plugins() if self.get_plugins else []
        cw = self.centralWidget()
        ov = PluginManagerOverlay(plugins, parent=cw)
        ov.adjustSize()
        ov.setGeometry((cw.width() - ov.width()) // 2,
                       (cw.height() - ov.height()) // 2,
                       ov.width(), ov.height())
        ov.show()
        ov.raise_()
        self._plugin_manager_overlay = ov   # keep a reference so it isn't GC'd

    def _open_plugin_settings(self):
        sections = self.get_plugin_settings() if self.get_plugin_settings else []
        cw = self.centralWidget()
        ov = PluginSettingsOverlay(sections, parent=cw)
        ow = PluginSettingsOverlay._OW
        oh = min(560, cw.height() - 16)
        ov.setGeometry((cw.width() - ow) // 2, (cw.height() - oh) // 2, ow, oh)
        ov.show()
        ov.raise_()
        self._plugin_settings_overlay = ov   # keep a reference so it isn't GC'd

    # ── Clipboard intelligence ───────────────────────────────────────────────

    def _on_clipboard_changed(self):
        try:
            text = QApplication.clipboard().text().strip()
            if len(text) >= 10:
                self._clipboard_sig.emit(text)
        except Exception:
            pass

    def _show_clipboard_panel(self, text: str):
        self._clipboard_panel.show_clipboard(text)
        self._position_clipboard_panel()

    def _position_clipboard_panel(self):
        cw = self.centralWidget()
        pw = ClipboardPanel._W
        ph = self._clipboard_panel.sizeHint().height() or ClipboardPanel._H
        x = (cw.width() - pw) // 2
        y = cw.height() - ph - _FOOTER_H - 8
        self._clipboard_panel.setGeometry(x, max(0, y), pw, ph)
        self._clipboard_panel.raise_()

    def _on_clipboard_action(self, cmd: str):
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(cmd,), daemon=True).start()

    # ══════════════════════════════════════════════════════════════════════
    #  Input, mute, state
    # ══════════════════════════════════════════════════════════════════════

    def _do_interrupt(self):
        if self.on_interrupt:
            self.on_interrupt()

    def _toggle_mute(self):
        if self.on_mute_toggle:
            try:
                self.on_mute_toggle()
                return
            except Exception:
                pass
        self._apply_mic_muted(not self._muted)

    def _apply_mic_muted(self, muted: bool):
        muted = bool(muted)
        changed = (muted != self._muted)
        self._muted = muted
        self.hud.muted = self._muted
        self._mic_strip.muted = self._muted
        if hasattr(self, "_mic_badge"):
            self._mic_badge.set_muted(self._muted)
        self._style_mute_btn()
        if self._muted:
            self._apply_state("MUTED")
            if changed:
                self._log.append_log("SYS: Microphone muted (MIC MUTED).")
        else:
            self._apply_state("LISTENING")
            if changed:
                self._log.append_log("SYS: Microphone activated (MIC ON).")
        if self._mic_ctrl_overlay and self._mic_ctrl_overlay.isVisible():
            self._mic_ctrl_overlay.refresh_state()

    def _style_mute_btn(self):
        if self._muted:
            self._mute_btn.setText("MIC MUTED")
            self._mute_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #1c040c; color: {C.RED};
                    border: 1px solid {C.RED}; border-radius: 3px;
                }}
            """)
        else:
            self._mute_btn.setText("MIC ON")
            self._mute_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #00140a; color: {C.GREEN};
                    border: 1px solid {C.GREEN}; border-radius: 3px;
                }}
                QPushButton:hover {{ background: #001f10; }}
            """)

    # ── Tray Icon, Proactive Dashboard & Microphone Control ─────────────────

    def _init_tray_icon(self):
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return
            ico_path = BASE_DIR / "config" / "syra.ico"
            icon = QIcon(str(ico_path)) if ico_path.is_file() else self.windowIcon()
            if icon.isNull():
                icon = QIcon(self._face_path)
            tray = QSystemTrayIcon(icon, self)
            tray.setToolTip(f"{self._assistant_name} AI Assistant")

            menu = QMenu(self)
            act_show = QAction("Show / Restore SYRA", self)
            act_show.triggered.connect(lambda: (self.showNormal(), self.activateWindow(), self.raise_()))
            act_mute = QAction("Toggle Microphone Mute", self)
            act_mute.triggered.connect(self._toggle_mute)
            act_brief = QAction("SYRA Daily Briefing", self)
            act_brief.triggered.connect(lambda: self.on_run_daily_briefing() if self.on_run_daily_briefing else None)
            act_quit = QAction("Quit", self)
            act_quit.triggered.connect(self.close)
            menu.addAction(act_show)
            menu.addAction(act_mute)
            menu.addAction(act_brief)
            menu.addSeparator()
            menu.addAction(act_quit)
            tray.setContextMenu(menu)
            tray.activated.connect(lambda reason: (
                (self.showNormal(), self.activateWindow(), self.raise_())
                if reason == QSystemTrayIcon.ActivationReason.DoubleClick else None
            ))
            tray.show()
            self._tray_icon = tray
        except Exception as e:
            print(f"[UI] Tray init skipped: {e}")

    def _show_tray_notification(self, title: str, message: str, priority: str):
        if self._tray_icon is None:
            return
        try:
            p = (priority or "INFO").upper()
            icon_type = QSystemTrayIcon.MessageIcon.Information
            if p == "WARNING":
                icon_type = QSystemTrayIcon.MessageIcon.Warning
            elif p == "CRITICAL":
                icon_type = QSystemTrayIcon.MessageIcon.Critical
            self._tray_icon.showMessage(title, message, icon_type, 6000)
        except Exception:
            pass

    def _apply_proactive_state(self, state: dict):
        if hasattr(self, "_proactive_pill"):
            self._proactive_pill.update_state(state)
        if self._proactive_overlay and self._proactive_overlay.isVisible():
            self._proactive_overlay.refresh(state)

    def _open_mic_control(self):
        if hasattr(self, "_quick_drawer") and self._quick_drawer.isVisible():
            self._quick_drawer.hide()
            self._drawer_btn.setChecked(False)
        cw = self.centralWidget()
        if self._mic_ctrl_overlay is not None:
            self._mic_ctrl_overlay.close()

        def _get_st() -> dict:
            if self.get_mic_control_state:
                return self.get_mic_control_state()
            return {"muted": self._muted, "hotkey": "ctrl+alt+m", "hotkey_enabled": True, "voice_feedback": True, "registered": False, "last_error": ""}

        def _apply_hk(combo: str, enabled: bool, voice_fb: bool) -> tuple[bool, str]:
            if self.on_apply_mic_hotkey:
                ok, msg = self.on_apply_mic_hotkey(combo, enabled, voice_fb)
                from core.global_hotkey_manager import format_hotkey_display
                if hasattr(self, "_mic_badge"):
                    self._mic_badge.set_shortcut_text(format_hotkey_display(combo), enabled)
                return ok, msg
            return False, "Hotkey manager not attached."

        ov = MicrophoneControlOverlay(
            get_state_fn=_get_st,
            on_toggle_mute=self._toggle_mute,
            on_apply_hotkey=_apply_hk,
            parent=cw,
        )
        ov.setFixedWidth(MicrophoneControlOverlay._OW)
        ov.adjustSize()
        self._centre_overlay(ov)
        ov.show()
        ov.raise_()
        self._mic_ctrl_overlay = ov

    def _open_proactive_dashboard(self):
        if hasattr(self, "_quick_drawer") and self._quick_drawer.isVisible():
            self._quick_drawer.hide()
            self._drawer_btn.setChecked(False)
        cw = self.centralWidget()
        if self._proactive_overlay is not None:
            self._proactive_overlay.close()

        ov = ProactiveIntelligenceOverlay(
            get_state_fn=self.get_proactive_state or (lambda: {}),
            on_update_settings=self.on_update_proactive_settings or (lambda d: d),
            on_create_reminder=self.on_create_proactive_reminder or (lambda t: (False, "Unavailable")),
            on_snooze_reminder=self.on_snooze_proactive_reminder or (lambda i, m: None),
            on_edit_reminder=self.on_edit_proactive_reminder or (lambda i, t: None),
            on_delete_reminder=self.on_delete_proactive_reminder or (lambda i: None),
            on_complete_reminder=self.on_complete_proactive_reminder or (lambda i: None),
            on_list_all_reminders=self.on_list_proactive_reminders or (lambda h: []),
            on_ack_all_alerts=self.on_ack_all_proactive_alerts or (lambda: None),
            on_clear_alerts=self.on_clear_proactive_alerts or (lambda: None),
            on_run_briefing=self.on_run_daily_briefing or (lambda: None),
            on_run_check_now=self.on_run_proactive_check or (lambda: {}),
            parent=cw,
        )
        ow = min(ProactiveIntelligenceOverlay._OW, cw.width() - 24)
        oh = min(ProactiveIntelligenceOverlay._OH, cw.height() - 24)
        ov.setGeometry((cw.width() - ow) // 2, (cw.height() - oh) // 2, ow, oh)
        ov.show()
        ov.raise_()
        self._proactive_overlay = ov

    def closeEvent(self, event):
        if self.on_app_closing:
            try:
                self.on_app_closing()
            except Exception:
                pass
        if self._tray_icon:
            try:
                self._tray_icon.hide()
            except Exception:
                pass
        super().closeEvent(event)

    def _send(self):
        txt = self._input.text().strip()
        if not txt:
            return
        self._input.clear()
        self._log.append_log(f"You: {txt}")
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(txt,), daemon=True).start()

    def _apply_state(self, state: str):
        self.hud.state    = state
        self.hud.speaking = (state == "SPEAKING")
        self._status_strip.set_state(state)

        # The process log mirrors what the assistant is actually doing, so it
        # stays a readout rather than four decorative lines.
        if state == "MUTED":
            self._set_proc("session", "ONLINE", C.PRI)
            self._set_proc("stream", "PAUSED", C.TEXT_DIM)
        elif state == "SPEAKING":
            self._set_proc("session", "ONLINE", C.PRI)
            self._set_proc("stream", "OUTBOUND", C.ACC)
        elif state in ("THINKING", "PROCESSING"):
            self._set_proc("session", "ONLINE", C.PRI)
            self._set_proc("stream", "WORKING", C.ACC2)
        elif state == "LISTENING":
            self._set_proc("session", "ONLINE", C.PRI)
            self._set_proc("stream", "ACTIVE", C.GREEN)
        else:
            self._set_proc("session", state[:12].upper() or "—", C.ACC2)
            self._set_proc("stream", "IDLE", C.TEXT_DIM)

    def _check_config(self) -> bool:
        if not API_FILE.exists():
            return False
        try:
            d = json.loads(API_FILE.read_text(encoding="utf-8"))
            return bool(d.get("gemini_api_key")) and bool(d.get("os_system"))
        except Exception:
            return False

    def _show_setup(self):
        ov = SetupOverlay(self.centralWidget())
        cw = self.centralWidget()
        ow, oh = 460, 390
        ov.setGeometry((cw.width() - ow) // 2, (cw.height() - oh) // 2, ow, oh)
        ov.done.connect(self._on_setup_done)
        ov.show()
        ov.raise_()
        self._overlay = ov

    def _on_setup_done(self, key: str, os_name: str):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        API_FILE.write_text(
            json.dumps({"gemini_api_key": key, "os_system": os_name}, indent=4),
            encoding="utf-8",
        )
        self._ready = True
        if self._overlay:
            self._overlay.hide()
            self._overlay = None
        self._apply_state("LISTENING")
        self._assistant_name = normalize_assistant_name(
            _read_full_config().get("assistant_name")
        )
        self._log.append_log(
            f"SYS: Initialised. OS={os_name.upper()}. {self._assistant_name} online.")


class _RootShim:
    def __init__(self, app: QApplication):
        self._app = app

    def mainloop(self):
        self._app.exec()

    def protocol(self, *_):
        pass


class JarvisUI:
    """The façade the rest of the app talks to. Every method here is safe to
    call from a worker thread — anything that touches widgets goes through a
    signal."""

    def __init__(self, face_path: str, size=None):
        self._app = QApplication.instance() or QApplication(sys.argv)
        self._app.setStyle("Fusion")
        self._win = MainWindow(face_path)
        self.root = _RootShim(self._app)
        self._win.showFullScreen()

    @property
    def muted(self) -> bool:
        return self._win._muted

    @muted.setter
    def muted(self, v: bool):
        if self._win.on_set_muted:
            self._win.on_set_muted(bool(v))
        elif bool(v) != self._win._muted:
            self._win._mic_state_sig.emit(bool(v))

    def set_mic_muted_ui(self, muted: bool) -> None:
        """Thread-safe: update visual microphone state (MIC ON / MIC MUTED)."""
        self._win._mic_state_sig.emit(bool(muted))

    def update_mic_shortcut_ui(self, hotkey_display: str, enabled: bool) -> None:
        if hasattr(self._win, "_mic_badge"):
            self._win._mic_badge.set_shortcut_text(hotkey_display, enabled)

    def show_desktop_notification(self, title: str, message: str, priority: str = "INFO") -> None:
        """Thread-safe: emit a desktop tray notification via QSystemTrayIcon."""
        self._win._tray_notify_sig.emit(str(title), str(message), str(priority))

    def update_proactive_state(self, state: dict) -> None:
        """Thread-safe: refresh Proactive Intelligence HUD badge and open overlay."""
        self._win._proactive_state_sig.emit(dict(state))

    @property
    def current_file(self) -> str | None:
        return self._win._drop_zone.current_file()

    @property
    def on_text_command(self):
        return self._win.on_text_command

    @on_text_command.setter
    def on_text_command(self, cb):
        self._win.on_text_command = cb

    @property
    def on_remote_clicked(self):
        return self._win.on_remote_clicked

    @on_remote_clicked.setter
    def on_remote_clicked(self, cb):
        self._win.on_remote_clicked = cb

    @property
    def on_interrupt(self):
        return self._win.on_interrupt

    @on_interrupt.setter
    def on_interrupt(self, cb):
        self._win.on_interrupt = cb

    @property
    def on_voice_change(self):
        return self._win.on_voice_change

    @on_voice_change.setter
    def on_voice_change(self, cb):
        self._win.on_voice_change = cb

    @property
    def on_audio_device_change(self):
        return self._win.on_audio_device_change

    @on_audio_device_change.setter
    def on_audio_device_change(self, cb):
        self._win.on_audio_device_change = cb

    def show_confirm(self, title: str, detail: str) -> None:
        """Thread-safe: raise the irreversible-action gate. Called from action
        handlers running in executor threads, so it goes through a signal."""
        self._win._confirm_sig.emit(str(title)[:120], str(detail)[:300])

    def hide_confirm(self) -> None:
        """Thread-safe: take the gate down."""
        self._win._confirm_hide_sig.emit()

    @property
    def get_plugins(self):
        return self._win.get_plugins

    @get_plugins.setter
    def get_plugins(self, cb):
        self._win.get_plugins = cb

    @property
    def get_plugin_settings(self):
        return self._win.get_plugin_settings

    @get_plugin_settings.setter
    def get_plugin_settings(self, cb):
        self._win.get_plugin_settings = cb

    @property
    def on_wake_toggle(self):
        return self._win.on_wake_toggle

    @on_wake_toggle.setter
    def on_wake_toggle(self, cb):
        self._win.on_wake_toggle = cb

    @property
    def on_wake_manual(self):
        return self._win.on_wake_manual

    @on_wake_manual.setter
    def on_wake_manual(self, cb):
        self._win.on_wake_manual = cb

    @property
    def wake_get_state(self):
        return self._win.wake_get_state

    @wake_get_state.setter
    def wake_get_state(self, cb):
        self._win.wake_get_state = cb

    def set_audio_level(self, level: float) -> None:
        """Thread-safe: feed a 0.0–1.0 live audio level to the reactor and the
        voice trace. Called from the audio threads; a plain float store is
        atomic under the GIL, so no signal/lock is needed for this cosmetic
        value."""
        try:
            self._win.hud.set_audio_level(level)
        except Exception:
            pass

    def notify_phone_connected(self) -> None:
        self._win.notify_phone_connected()

    def set_state(self, state: str):
        self._win._state_sig.emit(state)

    def write_log(self, text: str):
        self._win._log_sig.emit(text)

    def wait_for_api_key(self):
        while not self._win._ready:
            time.sleep(0.1)

    def show_content(self, title: str, text: str):
        """Thread-safe: display content in the panel below the reactor."""
        self._win._content_sig.emit(title[:48], text[:4000])

    def prompt_reconfig(self):
        """Thread-safe: show the API key setup overlay (e.g. after an auth error)."""
        self._win._ready = False
        self._win._reconfig_sig.emit()

    def show_camera_frame(self, img_bytes: bytes):
        """Thread-safe: show a webcam frame in the small overlay (screen captures)."""
        self._win._camera_sig.emit(img_bytes)

    def start_camera_stream(self) -> None:
        """Thread-safe: start the live camera feed in the reactor area."""
        self._win.start_camera_stream()

    def stop_camera_stream(self) -> None:
        """Thread-safe: stop the live camera feed."""
        self._win.stop_camera_stream()

    @property
    def assistant_name(self) -> str:
        return self._win._assistant_name

    def start_speaking(self):
        self.set_state("SPEAKING")

    def stop_speaking(self):
        if not self.muted:
            self.set_state("LISTENING")

    def bind_mic_control(
        self,
        on_mute_toggle=None,
        on_set_muted=None,
        get_state=None,
        on_apply_hotkey=None,
        on_app_closing=None,
    ) -> None:
        self._win.on_mute_toggle = on_mute_toggle
        self._win.on_set_muted = on_set_muted
        self._win.get_mic_control_state = get_state
        self._win.on_apply_mic_hotkey = on_apply_hotkey
        if on_app_closing is not None:
            self._win.on_app_closing = on_app_closing

    def bind_proactive(
        self,
        get_state=None,
        on_update_settings=None,
        on_create_reminder=None,
        on_snooze_reminder=None,
        on_edit_reminder=None,
        on_delete_reminder=None,
        on_complete_reminder=None,
        on_list_reminders=None,
        on_ack_all_alerts=None,
        on_clear_alerts=None,
        on_run_daily_briefing=None,
        on_run_proactive_check=None,
    ) -> None:
        self._win.get_proactive_state = get_state
        self._win.on_update_proactive_settings = on_update_settings
        self._win.on_create_proactive_reminder = on_create_reminder
        self._win.on_snooze_proactive_reminder = on_snooze_reminder
        self._win.on_edit_proactive_reminder = on_edit_reminder
        self._win.on_delete_proactive_reminder = on_delete_reminder
        self._win.on_complete_proactive_reminder = on_complete_reminder
        self._win.on_list_proactive_reminders = on_list_reminders
        self._win.on_ack_all_proactive_alerts = on_ack_all_alerts
        self._win.on_clear_proactive_alerts = on_clear_alerts
        self._win.on_run_daily_briefing = on_run_daily_briefing
        self._win.on_run_proactive_check = on_run_proactive_check