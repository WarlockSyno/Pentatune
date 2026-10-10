"""An adjustable gauge dashboard: dials or big numbers for any logged channel, laid out in a grid."""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QInputDialog, QMenu, QPushButton, QVBoxLayout, QWidget

from . import theme
from .widgets import DialGauge

KEY = "dashboard/layout"
LABELS = {"AFRatio": "AFR"}   # short display names for channels
# what LogTab showed before the dashboard was adjustable: (name, unit, lo, hi)
DEFAULT_CHANNELS = (("RPM", "rpm", 0, 8000), ("BOOST", "psi", -15, 30), ("AFRatio", "AFR", 10, 18),
                    ("FINADV", "deg", -10, 45), ("WGDC", "%", 0, 100), ("KNOCK", "deg", 0, 10))
# default alarm limits (low, high) for channels that have an obvious safe band; a slot's own levels win
DEFAULT_LIMITS = {"BATV": (12.0, 15.0), "COOL": (None, 220.0)}
STALE_S = 5.0  # a channel that hasn't updated for this long, while others have, is shown as old
SLOT_W = 180   # pixels per column when choosing how many fit
MIN_COLS, MAX_COLS = 3, 6


@dataclass
class Slot:
    channel: str
    lo: float
    hi: float
    warn: float | None = None   # None: use the channel's default warn (e.g. overboost from the cal)
    kind: str = "dial"          # "dial" or "number"
    warn_lo: float | None = None   # alarm at or below; None: the channel's default


class NumberReadout(QWidget):
    """A big numeric readout with the same interface as DialGauge (name, unit, lo, hi, warn, set_value)."""

    def __init__(self, name: str, unit: str, lo: float, hi: float, warn: float | None = None):
        super().__init__()
        self.name, self.unit, self.lo, self.hi, self.warn = name, unit, lo, hi, warn
        self.value: float | None = None
        self.warn_lo: float | None = None
        self.peak: float | None = None
        self.valley: float | None = None
        self.stale = 0.0
        self.setMinimumSize(150, 100)

    def set_value(self, v: float | None):
        self.value = v
        self.update()

    def hot(self) -> bool:
        v = self.value
        return v is not None and ((self.warn is not None and v >= self.warn) or
                                  (self.warn_lo is not None and v <= self.warn_lo))

    def text(self) -> str:
        if self.value is None:
            return "-"
        return f"{self.value:.0f}" if abs(self.hi) >= 1000 else f"{self.value:.1f}"

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = theme.colors()
        r = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        p.setPen(self.palette().mid().color())
        p.drawRoundedRect(r, 6, 6)
        hot = self.hot()
        big = QFont(self.font())
        big.setPointSizeF(max(big.pointSizeF(), 9) * 2.6)
        big.setBold(True)
        p.setFont(big)
        p.setPen(QColor(c["muted"]) if self.stale else QColor(c["bad"]) if hot else self.palette().text().color())
        p.drawText(r.adjusted(0, 0, 0, -r.height() * 0.2), Qt.AlignCenter, self.text())
        p.setFont(self.font())
        p.setPen(self.palette().text().color())
        p.drawText(r.adjusted(0, r.height() * 0.6, 0, 0), Qt.AlignCenter, f"{self.name}  {self.unit}")
        if self.value is not None and self.hi != self.lo:   # thin bar showing where in the range it sits
            f = max(0.0, min(1.0, (self.value - self.lo) / (self.hi - self.lo)))
            bar = QRectF(r.left() + 8, r.bottom() - 8, (r.width() - 16) * f, 3)
            p.fillRect(bar, QColor(c["bad"] if hot else c["accent"]))
        p.setPen(QColor(c["muted"]))
        small = r.adjusted(8, 4, -8, 0)
        if self.peak is not None:
            fmt = (lambda v: f"{v:.0f}") if abs(self.hi) >= 1000 else (lambda v: f"{v:.1f}")
            p.drawText(small, Qt.AlignTop | Qt.AlignLeft, f"▼{fmt(self.valley)}  ▲{fmt(self.peak)}")
        if self.stale:
            p.drawText(small, Qt.AlignTop | Qt.AlignRight, f"no data {self.stale:.0f}s")


class Dashboard(QWidget):
    """A grid of gauge slots. Right-click a gauge to change it; the button adds one."""
    changed = Signal()   # layout edited by the user (save it)

    def __init__(self, parent: QWidget | None = None, key: str = KEY):
        super().__init__(parent)
        self.key = key   # settings key the layout is saved under
        self.channels: dict[str, tuple[str, float, float]] = {}   # name -> (unit, lo, hi)
        self.default_warn: dict[str, float | None] = {k: hi for k, (_lo, hi) in DEFAULT_LIMITS.items()}
        self.default_warn_lo: dict[str, float | None] = {k: lo for k, (lo, _hi) in DEFAULT_LIMITS.items()}
        self.seen: dict[str, float] = {}             # channel -> monotonic time of its last value
        self.peaks: dict[str, tuple[float, float]] = {}   # channel -> (valley, peak) since the last reset
        self.slots: list[Slot] = []
        self.gauges: list[QWidget] = []
        self._values: dict = {}
        self._cols = 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.grid = QGridLayout()
        lay.addLayout(self.grid)
        bar = QHBoxLayout()
        bar.addStretch(1)
        self.add_btn = QPushButton("Add gauge")
        self.add_btn.setToolTip("Add a gauge; right-click any gauge to change or remove it")
        self.add_btn.clicked.connect(self._add_clicked)
        bar.addWidget(self.add_btn)
        lay.addLayout(bar)
        self.set_channels(DEFAULT_CHANNELS)
        self.restore(self.default_state())

    # ---- channels -------------------------------------------------------------------------
    def set_channels(self, channels):
        """What can be shown: a list of (name, unit, lo, hi)."""
        self.channels = {n: (u, float(lo), float(hi)) for n, u, lo, hi in channels}
        self._rebuild()

    def set_channel_warn(self, channel: str, warn: float | None):
        """Default warn level for a channel (slots without their own warn use it)."""
        self.default_warn[channel] = warn
        self._rebuild()

    def set_channel_warn_lo(self, channel: str, warn_lo: float | None):
        self.default_warn_lo[channel] = warn_lo
        self._rebuild()

    @staticmethod
    def default_state() -> list[dict]:
        return [asdict(Slot(n, float(lo), float(hi))) for n, _u, lo, hi in DEFAULT_CHANNELS]

    # ---- layout state ---------------------------------------------------------------------
    def layout_state(self) -> list[dict]:
        return [asdict(s) for s in self.slots]

    def restore(self, state) -> bool:
        """Load a layout_state() list; bad entries are skipped. False (and nothing changed) if unusable."""
        slots = []
        for d in state if isinstance(state, list) else []:
            try:
                kind = d.get("kind", "dial")
                warn, wlo = d.get("warn"), d.get("warn_lo")
                slots.append(Slot(str(d["channel"]), float(d["lo"]), float(d["hi"]),
                                  None if warn is None else float(warn), kind if kind in ("dial", "number") else "dial",
                                  None if wlo is None else float(wlo)))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        if not slots and state:
            return False
        self.slots = slots
        self._rebuild()
        return True

    def reset(self):
        self.restore(self.default_state())
        self.changed.emit()

    def save(self, settings):
        settings.setValue(self.key, json.dumps(self.layout_state()))

    def load(self, settings) -> bool:
        """Restore the saved layout; keep the current one if nothing usable is saved."""
        raw = settings.value(self.key)
        if not raw:
            return False
        try:
            return self.restore(json.loads(raw))
        except (TypeError, ValueError):
            return False

    # ---- editing (menus call these; tests call them directly) -----------------------------
    def add_gauge(self, channel: str | None = None, kind: str = "dial") -> int:
        """Add a gauge (default: the first channel not already shown); returns its index."""
        if channel is None:
            shown = {s.channel for s in self.slots}
            channel = next((n for n in self.channels if n not in shown), next(iter(self.channels), "RPM"))
        _u, lo, hi = self.channels.get(channel, ("", 0.0, 100.0))
        self.slots.append(Slot(channel, lo, hi, None, kind))
        self._rebuild()
        self.changed.emit()
        return len(self.slots) - 1

    def remove_gauge(self, i: int):
        del self.slots[i]
        self._rebuild()
        self.changed.emit()

    def change_channel(self, i: int, channel: str):
        """Show another channel in slot i, with that channel's default range and warn."""
        _u, lo, hi = self.channels.get(channel, ("", self.slots[i].lo, self.slots[i].hi))
        self.slots[i] = Slot(channel, lo, hi, None, self.slots[i].kind, None)
        self._rebuild()
        self.changed.emit()

    def set_range(self, i: int, lo: float, hi: float):
        if hi <= lo:
            raise ValueError("high end must be above low end")
        self.slots[i].lo, self.slots[i].hi = float(lo), float(hi)
        self._rebuild()
        self.changed.emit()

    def set_warn(self, i: int, warn: float | None):
        self.slots[i].warn = None if warn is None else float(warn)
        self._rebuild()
        self.changed.emit()

    def set_warn_lo(self, i: int, warn_lo: float | None):
        self.slots[i].warn_lo = None if warn_lo is None else float(warn_lo)
        self._rebuild()
        self.changed.emit()

    def set_kind(self, i: int, kind: str):
        if kind not in ("dial", "number"):
            raise ValueError(kind)
        self.slots[i].kind = kind
        self._rebuild()
        self.changed.emit()

    def move_gauge(self, i: int, j: int):
        self.slots.insert(max(0, min(len(self.slots) - 1, j)), self.slots.pop(i))
        self._rebuild()
        self.changed.emit()

    # ---- values ---------------------------------------------------------------------------
    def set_values(self, vals: dict, now: float | None = None):
        """Update every gauge from a channel -> value dict. A channel missing from it keeps its last value;
        after STALE_S seconds without one (while others still arrive) its gauge greys out and says how old."""
        now = time.monotonic() if now is None else now
        merged = dict(self._values)
        for k, v in vals.items():
            if v is None:
                continue
            v = float(v)
            merged[k] = v
            self.seen[k] = now
            lo, hi = self.peaks.get(k, (v, v))
            self.peaks[k] = (min(lo, v), max(hi, v))
        self._values = merged
        for s, g in zip(self.slots, self.gauges):
            self._show(s, g, now)

    def _show(self, s: Slot, g, now: float):
        v = self._values.get(s.channel)
        age = now - self.seen[s.channel] if s.channel in self.seen else 0.0
        g.stale = age if age >= STALE_S else 0.0
        g.valley, g.peak = self.peaks.get(s.channel, (None, None))
        g.set_value(v)

    def reset_peaks(self):
        self.peaks.clear()
        for s, g in zip(self.slots, self.gauges):
            g.valley = g.peak = None
            g.update()

    def clear_values(self):
        """Forget every value (a new log or connection starts)."""
        self._values, self.seen = {}, {}
        self.reset_peaks()
        for g in self.gauges:
            g.stale = 0.0
            g.set_value(None)

    # ---- widgets --------------------------------------------------------------------------
    def columns(self) -> int:
        return max(MIN_COLS, min(MAX_COLS, self.width() // SLOT_W))

    def _make(self, i: int, s: Slot) -> QWidget:
        unit = self.channels.get(s.channel, ("",))[0]
        warn = s.warn if s.warn is not None else self.default_warn.get(s.channel)
        cls = NumberReadout if s.kind == "number" else DialGauge
        g = cls(LABELS.get(s.channel, s.channel), unit, s.lo, s.hi, warn)
        g.warn_lo = s.warn_lo if s.warn_lo is not None else self.default_warn_lo.get(s.channel)
        g.setContextMenuPolicy(Qt.CustomContextMenu)
        g.customContextMenuRequested.connect(lambda pos, i=i, g=g: self.menu(i).popup(g.mapToGlobal(pos)))
        g.setToolTip(f"{s.channel}: right-click to change or remove")
        self._show(s, g, time.monotonic())
        return g

    def _rebuild(self):
        for g in self.gauges:
            self.grid.removeWidget(g)
            g.hide()            # gone now, not only when the event loop gets to deleteLater
            g.setParent(None)
            g.deleteLater()
        self.gauges = [self._make(i, s) for i, s in enumerate(self.slots)]
        self._place()

    def _place(self):
        self._cols = self.columns()
        for k, g in enumerate(self.gauges):
            self.grid.addWidget(g, k // self._cols, k % self._cols)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.columns() != self._cols:
            for g in self.gauges:
                self.grid.removeWidget(g)
            self._place()

    # ---- menus ----------------------------------------------------------------------------
    def menu(self, i: int) -> QMenu:
        """The context menu for slot i (not shown; the caller pops it up)."""
        s = self.slots[i]
        m = QMenu(self)
        m.aboutToHide.connect(m.deleteLater)    # one menu per right-click: don't keep them
        ch = m.addMenu("Channel")
        for n in self.channels:
            a = ch.addAction(n, lambda n=n: self.change_channel(i, n))
            a.setCheckable(True)
            a.setChecked(n == s.channel)
        m.addAction("Range…", lambda: self._ask_range(i))
        m.addAction("Warn level…", lambda: self._ask_warn(i))
        m.addAction("Low warn level…", lambda: self._ask_warn(i, low=True))
        m.addAction("Reset high/low marks", self.reset_peaks)
        other = "number" if s.kind == "dial" else "dial"
        m.addAction(f"Show as {other}", lambda: self.set_kind(i, other))
        m.addSeparator()
        if i > 0:
            m.addAction("Move left", lambda: self.move_gauge(i, i - 1))
        if i < len(self.slots) - 1:
            m.addAction("Move right", lambda: self.move_gauge(i, i + 1))
        m.addAction("Remove", lambda: self.remove_gauge(i))
        m.addSeparator()
        m.addAction("Reset dashboard", self.reset)
        return m

    def _add_clicked(self):
        m = QMenu(self)
        m.aboutToHide.connect(m.deleteLater)
        for n in self.channels:
            m.addAction(n, lambda n=n: self.add_gauge(n))
        m.popup(self.add_btn.mapToGlobal(self.add_btn.rect().bottomLeft()))

    def _ask_range(self, i: int):
        s = self.slots[i]
        lo, ok = QInputDialog.getDouble(self, s.channel, "Low end", s.lo, -1e6, 1e6, 2)
        if not ok:
            return
        hi, ok = QInputDialog.getDouble(self, s.channel, "High end", s.hi, lo + 0.01, 1e6, 2)
        if ok:
            self.set_range(i, lo, hi)

    def _ask_warn(self, i: int, low: bool = False):
        s = self.slots[i]
        cur = s.warn_lo if low else s.warn
        text, ok = QInputDialog.getText(self, s.channel, f"Warn at or {'below' if low else 'above'} "
                                        "(blank for none/default)", text="" if cur is None else f"{cur:g}")
        if ok:
            try:
                (self.set_warn_lo if low else self.set_warn)(i, float(text) if text.strip() else None)
            except ValueError:
                pass
