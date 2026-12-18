"""Analyze tab views: HP Tuners-style histogram, and two-log compare with markers and range stats."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from ..analysis import filters, histogram, logtools
from ..analysis.report import load_log
from ..cal.model import Kind
from .widgets import GridView

AUTO = "Auto (12 even steps)"


def _channels(rows: list[dict]) -> list[str]:
    return sorted({k for r in rows[:50] for k in r if k not in ("t", "Time")})


def _even(rows: list[dict], ch: str, n: int = 12) -> list[float]:
    vals = [r[ch] for r in rows if isinstance(r.get(ch), (int, float))]
    if not vals:
        return [0.0]
    lo, hi = min(vals), max(vals)
    if hi == lo:
        return [lo]
    return [lo + (hi - lo) * i / (n - 1) for i in range(n)]


class HistogramPanel(QWidget):
    """Any channel binned on any axes, with filter, min hits and copy into a table."""

    def __init__(self):
        super().__init__()
        self.rows: list[dict] = []
        self.cal = None
        self.hist = None
        self.out = None
        lay = QVBoxLayout(self)
        r1 = QHBoxLayout()
        self.x, self.xb, self.y, self.v, self.mode = QComboBox(), QComboBox(), QComboBox(), QComboBox(), QComboBox()
        self.mode.addItems(list(histogram.MODES))
        self.hits = QSpinBox()
        self.hits.setRange(1, 1000)
        self.hits.setValue(5)
        self.hits.setToolTip("Cells with fewer samples are left blank")
        for w in (QLabel("X"), self.x, QLabel("breakpoints"), self.xb, QLabel("Y"), self.y, QLabel("Value"), self.v,
                  self.mode, QLabel("Min hits"), self.hits):
            r1.addWidget(w)
        r1.addStretch(1)
        lay.addLayout(r1)
        r2 = QHBoxLayout()
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter (optional), e.g. COOL > 170 and abs(slope(TPSV, 0.3)) < 0.5")
        self.preset = QComboBox()
        self.preset.addItem("Presets...", "")
        for k, val in filters.PRESETS.items():
            self.preset.addItem(k, val)
        self.preset.activated.connect(self._preset)
        self.pad = QDoubleSpinBox()
        self.pad.setRange(0, 5)
        self.pad.setSingleStep(0.1)
        self.pad.setSuffix(" s")
        self.pad.setToolTip("Also drop this long either side of every filtered-out stretch")
        self.corr = QCheckBox("As fuel correction %")
        self.corr.setToolTip("Value = AFR on a fuel table's MAP axis: shows measured / target - 1, ready for "
                             "Paste special > Multiply by %")
        build = QPushButton("Build")
        build.clicked.connect(self.build)
        for w in (self.filter, self.preset, QLabel("pad"), self.pad, self.corr, build):
            r2.addWidget(w)
        r2.setStretch(0, 1)
        lay.addLayout(r2)
        self.grid = GridView("{:.2f}", "")
        lay.addWidget(self.grid, 1)
        r3 = QHBoxLayout()
        self.info = QLabel("Open a log, pick the channels and press Build.")
        self.info.setWordWrap(True)
        c1, c2 = QPushButton("Copy"), QPushButton("Copy with axis")
        c1.setToolTip("Values only, blanks as 0: select the matching table cells and use Paste special")
        c1.clicked.connect(lambda: self.copy(False))
        c2.clicked.connect(lambda: self.copy(True))
        r3.addWidget(self.info, 1)
        r3.addWidget(c1)
        r3.addWidget(c2)
        lay.addLayout(r3)

    def set_cal(self, cal):
        self.cal = cal
        self.xb.clear()
        self.xb.addItem(AUTO, None)
        if cal:
            for t in cal.tables:
                if t.kind in (Kind.CURVE, Kind.WCURVE) and t.xaxis:
                    self.xb.addItem(f"{t.cname} ({t.xaxis.name})", t.cname)

    def set_rows(self, rows: list[dict]):
        self.rows = rows
        names = _channels(rows)
        for c, extra in ((self.x, []), (self.y, ["(none)"]), (self.v, [])):
            cur = c.currentText()
            c.clear()
            c.addItems(extra + names)
            if cur in extra + names:
                c.setCurrentText(cur)
        for c, want in ((self.x, "MAP"), (self.v, "AFRatio")):
            if c.currentText() not in ("MAP", "AFRatio") and want in names:
                c.setCurrentText(want)
        if "WBAFR" in names:
            self.v.setCurrentText("WBAFR")

    def _preset(self, i: int):
        text = self.preset.itemData(i)
        if text:
            cur = self.filter.text().strip()
            self.filter.setText(f"{cur} and {text}" if cur else text)
        self.preset.setCurrentIndex(0)

    def build(self):
        if not self.rows:
            return
        xc, yc, vc = self.x.currentText(), self.y.currentText(), self.v.currentText()
        yc = None if yc == "(none)" else yc
        table = self.xb.currentData()
        try:
            xbreaks = histogram.axis_from_table(self.cal, table) if table else _even(self.rows, xc)
            ybreaks = _even(self.rows, yc) if yc else None
            mask = None
            text = self.filter.text().strip()
            times = filters.times_or_rate(self.rows)
            if text:
                mask = filters.compile_filter(text).mask(self.rows, times)
                if self.pad.value() > 0:
                    mask = filters.pad(mask, times, self.pad.value())
            h = histogram.Histogram(xc, xbreaks, yc, ybreaks, vc, self.mode.currentText(), self.hits.value())
            h.fill(self.rows, mask)
        except (ValueError, KeyError) as e:
            QMessageBox.warning(self, "Histogram", str(e))
            return
        self.hist, self.out = h, h.cells
        label = f"{self.mode.currentText()} {vc}"
        if self.corr.isChecked():
            fn = self._target_fn(table)
            if fn is None:
                QMessageBox.information(self, "Histogram", "Fuel correction needs X breakpoints from a fuel table "
                                        "(MAPIDL, MAPTBL or WOTTBL) and no Y channel.")
            elif not yc:
                self.out = histogram.correction_pct(h, fn)
                label = "fuel correction %"
        used = sum(1 for row in h.hits for n in row if n)
        total = sum(n for row in h.hits for n in row)
        kept = sum(mask) if mask is not None else len(self.rows)
        self.info.setText(f"{kept} of {len(self.rows)} samples pass the filter; {total} binned into {used} cell(s). "
                          f"Cells under {self.hits.value()} hits are blank.")
        cols = [f"{b:.4g}" for b in h.x_breaks]
        rows = [f"{b:.4g}" for b in h.y_breaks] if yc else [label]
        tips = {(r, c): f"{h.hits[r][c]} samples" for r in range(len(rows)) for c in range(len(cols))}
        z = self.out
        if yc:   # high y at the top, like the other grids
            rows, z = rows[::-1], z[::-1]
            tips = {(len(rows) - 1 - r, c): v for (r, c), v in tips.items()}
        self.grid.zlabel = label
        self.grid.set_grid(rows, cols, z, tips)

    def _target_fn(self, table):
        from ..cal import fuel
        which = {v: k for k, v in fuel.TABLES.items()}.get(table)
        if not which or not self.cal:
            return None
        tgt = fuel.targets(self.cal, which)
        return lambda x: fuel.afr_at(tgt, x)

    def copy(self, with_axis: bool):
        if self.hist:
            QApplication.clipboard().setText(self.hist.copy_text(with_axis, self.out, "" if with_axis else "0"))


class TracePlot(QWidget):
    """Two logs' channel against time, markers, and a dragged range."""
    picked = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(240)
        self.series: list[tuple[str, list[float], list[float], str]] = []
        self.marks: list[tuple[float, str]] = []
        self.sel: tuple[float, float] | None = None
        self._drag = None
        self._span = (0.0, 1.0)
        self.xlabel = ""

    def set_series(self, series, marks, xlabel: str = ""):
        self.series, self.marks, self.sel, self.xlabel = series, marks, None, xlabel
        ts = [t for _l, tt, _v, _c in series for t in tt]
        self._span = (min(ts), max(ts)) if ts else (0.0, 1.0)
        self.update()

    def _t(self, x: float) -> float:
        t0, t1 = self._span
        return t0 + (x - 30) / max(1, self.width() - 40) * ((t1 - t0) or 1)

    def mousePressEvent(self, e):
        self._drag = self._t(e.position().x())

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self.sel = tuple(sorted((self._drag, self._t(e.position().x()))))
            self.update()

    def mouseReleaseEvent(self, _):
        if self.sel and self.sel[1] > self.sel[0]:
            self.picked.emit(*self.sel)
        self._drag = None

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        m, w, h = 30, self.width() - 40, self.height() - 40
        p.setPen(QPen(self.palette().mid().color(), 1))
        p.drawRect(m, 10, w, h)
        vals = [v for _l, _t, vv, _c in self.series for v in vv if not math.isnan(v)]
        if not vals:
            return
        lo, hi = min(vals), max(vals)
        hi = hi if hi > lo else lo + 1
        t0, t1 = self._span
        X = lambda t: m + (t - t0) / ((t1 - t0) or 1) * w
        Y = lambda v: 10 + h - (v - lo) / (hi - lo) * h
        if self.sel:
            p.fillRect(int(X(self.sel[0])), 10, int(X(self.sel[1]) - X(self.sel[0])), h, QColor(47, 128, 237, 40))
        for k, (label, ts, vs, colour) in enumerate(self.series):
            p.setPen(QPen(QColor(colour), 1.5))
            seg = []
            for t, v in zip(ts, vs):
                if math.isnan(v):
                    if len(seg) > 1:
                        p.drawPolyline(QPolygonF(seg))
                    seg = []
                else:
                    seg.append(QPointF(X(t), Y(v)))
            if len(seg) > 1:
                p.drawPolyline(QPolygonF(seg))
            p.drawText(m + 6, 26 + 16 * k, p.fontMetrics().elidedText(label, Qt.ElideRight, w - 6))
        p.setPen(QPen(QColor("#27ae60"), 2))
        for t, text in self.marks:
            p.drawLine(QPointF(X(t), 10), QPointF(X(t), 10 + h))
            p.drawText(QPointF(X(t) + 3, 10 + h - 4), text[:24])
        p.setPen(self.palette().text().color())
        text = f"{lo:.4g} … {hi:.4g}    {t0:.1f}s … {t1:.1f}s   (drag for stats)"
        if self.xlabel:
            text += f"    {self.xlabel}"
        p.drawText(m, self.height() - 12, p.fontMetrics().elidedText(text, Qt.ElideRight, w))


class LogCompare(QWidget):
    """Overlay a second log on the open one (time offset, auto-aligned on rpm), with markers and range stats.
    When both logs are pull packs (recorded with a tune open), "Compare tunes" diffs the two tunes."""
    compare_tunes = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.a: list[dict] = []
        self.b: list[dict] = []
        self.a_path = self.b_path = ""
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        ob = QPushButton("Second log...")
        ob.clicked.connect(self.open_b)
        self.ch = QComboBox()
        self.ch.currentIndexChanged.connect(self.redraw)
        self.offset = QDoubleSpinBox()
        self.offset.setRange(-3600, 3600)
        self.offset.setDecimals(2)
        self.offset.setSuffix(" s")
        self.offset.setToolTip("Shift the second log later by this much")
        self.offset.valueChanged.connect(self.redraw)
        auto = QPushButton("Auto align")
        auto.setToolTip("Best match of the RPM traces")
        auto.clicked.connect(self.auto)
        self.reset_btn = QPushButton("Reset offset")
        self.reset_btn.setToolTip("Put the offset back to 0 s and redraw")
        self.reset_btn.setEnabled(False)
        self.reset_btn.clicked.connect(self._reset_offset)
        self.blabel = QLabel("No second log")
        self.tunes_btn = QPushButton("Compare tunes")
        self.tunes_btn.setToolTip("Both logs were recorded with the suite: compare the tunes that were running")
        self.tunes_btn.clicked.connect(self._compare_tunes)
        self.tunes_btn.setEnabled(False)
        for w in (ob, self.blabel, QLabel("Channel"), self.ch, QLabel("Offset"), self.offset, auto,
                  self.reset_btn, self.tunes_btn):
            row.addWidget(w)
        row.addStretch(1)
        lay.addLayout(row)
        self.plot = TracePlot()
        self.plot.picked.connect(self.range_stats)
        lay.addWidget(self.plot, 1)
        self.stats = QLabel("Drag across the chart for min / max / average over that stretch.")
        self.stats.setWordWrap(True)
        self.stats.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.stats)

    def set_rows(self, rows: list[dict], path: str = ""):
        self.a, self.a_path = rows, path
        self._update_packs()
        cur = self.ch.currentText()
        self.ch.blockSignals(True)
        self.ch.clear()
        self.ch.addItems(_channels(rows))
        self.ch.setCurrentText(cur if cur else "RPM")
        self.ch.blockSignals(False)
        self.redraw()

    def open_b(self):
        path, _ = QFileDialog.getOpenFileName(self, "Second log", "", "Logs (*.csv *.mpl);;All files (*)")
        if path:
            self.load_b(path)

    def load_b(self, path: str):
        try:
            self.b = load_log(path)[1]
        except Exception as e:
            QMessageBox.critical(self, "Couldn't read log", str(e))
            return
        self.b_path = path
        self._sync_blabel()
        self._update_packs()
        self.redraw()

    def _fname(self, path: str) -> str:
        from pathlib import Path
        return Path(path).name if path else ""

    def _sync_blabel(self):
        """The second log's file name, marked (shifted) whenever an offset is applied."""
        if not self.b_path:
            return
        name = self._fname(self.b_path)
        if self.offset.value():
            name += " (shifted)"
        self.blabel.setText(name)

    def _reset_offset(self):
        self.offset.setValue(0)
        self.stats.setText("Offset reset to 0 s.")

    def _update_packs(self):
        from ..analysis import pullpack
        self.tunes_btn.setEnabled(bool(pullpack.load(self.a_path) and pullpack.load(self.b_path)))

    def _compare_tunes(self):
        from ..analysis import pullpack
        a, b = pullpack.load(self.a_path), pullpack.load(self.b_path)
        if a and b:
            self.compare_tunes.emit(a[0], b[0])

    def auto(self):
        if not (self.a and self.b):
            return
        try:
            off = logtools.auto_offset(self.a, filters.times_or_rate(self.a), self.b, filters.times_or_rate(self.b), "RPM")
        except (ValueError, KeyError) as e:
            self.stats.setText(f"Auto align failed: {e} (offset unchanged).")
            QMessageBox.information(self, "Auto align", str(e))
            return
        if off is None:
            self.stats.setText("Auto align: the RPM traces don't overlap enough to align (offset unchanged).")
            QMessageBox.information(self, "Auto align", "The RPM traces don't overlap enough to align.")
            return
        self.offset.setValue(off)
        self.stats.setText(f"Auto align: aligned the second log {off:+.2f} s." if off
                           else "Auto align: the traces already line up; offset left at 0.00 s.")

    def redraw(self, *_):
        ch = self.ch.currentText()
        if not self.a or not ch:
            return
        off = self.offset.value()
        ta = filters.times_or_rate(self.a)
        series = [(self._fname(self.a_path) or "This log", ta,
                   [float(r.get(ch, math.nan)) for r in self.a], "#2f80ed")]
        if self.b:
            b_name = self._fname(self.b_path) or "Second log"
            if off:
                b_name += " (shifted)"
            tb = filters.times_or_rate(self.b)
            series.append((b_name, [t + off for t in tb],
                           [float(r.get(ch, math.nan)) for r in self.b], "#f2994a"))
        marks = logtools.read_markers(self.a_path) if self.a_path else []
        xlabel = "seconds from each log's start"
        if off:
            xlabel += f" (offset {off:+.2f} s)"
        self.plot.set_series(series, marks, xlabel)
        self.plot.setToolTip("\n".join(s[0] for s in series))
        self._sync_blabel()
        self.reset_btn.setEnabled(bool(off))

    def range_stats(self, t0: float, t1: float):
        ch = self.ch.currentText()
        names = [c for c in dict.fromkeys([ch, "RPM", "MAP", "AFRatio", "WBAFR", "FINADV"]) if c]
        lines = []
        for label, rows, off in ((self._fname(self.a_path) or "This log", self.a, 0.0),
                                 (self._fname(self.b_path) or "Second log", self.b, self.offset.value())):
            if not rows:
                continue
            have = [n for n in names if n in rows[0]]
            st = logtools.stats(rows, [t + off for t in filters.times_or_rate(rows)], t0, t1, have)
            parts = [f"{n} {s.min:.4g}/{s.avg:.4g}/{s.max:.4g}" for n, s in st.items() if s.count]
            lines.append(f"{label}, {t0:.2f}–{t1:.2f} s (min/avg/max): " + ("; ".join(parts) or "no samples"))
        self.stats.setText("\n".join(lines))
