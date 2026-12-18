"""Editors for each kind of table, plus a small strip chart for live logs."""
from __future__ import annotations

import math
from collections import deque

from PySide6.QtCore import QEvent, QPointF, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QCursor, QColor, QFont, QPainter, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame,
                               QHeaderView, QLabel, QMessageBox, QPushButton, QSlider, QSplitter,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..cal import curves, meta, ramp, timing, units
from . import theme
from ..cal.model import Kind, Table
from ..cal.parser import CalFile


def _first_sentence(text: str) -> str:
    """Up to the first full stop that ends a sentence (not "0.5" or "e.g.")."""
    import re
    m = re.search(r"(?<!e\.g)(?<!i\.e)\.(\s|$)", text)
    return text[:m.start() + 1] if m and m.start() + 1 < len(text) else text


HEAT = True   # colour table cells by value (View > Heat colours); set by the main window
UNITS = units.Prefs()   # display units (View > Units); the tune itself always stays in MPTune's units


class TableEditor(QWidget):
    """Shows one table and writes edits straight into the CalFile.

    `saved` is the tune as it is on disk: cells that differ from it are shown in bold
    with the saved value in the tooltip."""
    changed = Signal(str)
    note_requested = Signal(str)
    point_selected = Signal(str, int)     # a single curve point picked in the grid

    def __init__(self, cal: CalFile, t: Table, saved: CalFile | None = None, note: str = ""):
        super().__init__()
        self.cal, self.t = cal, t
        self.saved_t = saved.by_name.get(t.cname) if saved is not None else None
        self._plot = self._grid = self._split = None
        self._decorate = lambda: None
        lay = QVBoxLayout(self)
        from html import escape
        from ..cal import names
        doc = names.description(t)
        title = QLabel(f"<span style='font-size:13pt'><b>{escape(names.display_name(t))}</b></span>"
                       f" &nbsp; <span style='color:#888'>{t.cname} · {escape(t.lname)}</span>"
                       f" &nbsp; <a href='note'>{'Edit note' if note else 'Add note'}</a>")
        title.setTextInteractionFlags(Qt.TextBrowserInteraction)
        title.linkActivated.connect(lambda _: self.note_requested.emit(t.cname))
        lay.addWidget(title)
        source = {"asm": "From the firmware.", "tune": "From the tune file (MPTune's text).",
                  "inferred": "Inferred from the name; not confirmed in the firmware.", "name": ""}[doc.basis]
        full = escape(doc.text) + (f" <i style='color:#888'>{source}</i>" if source else "")
        if doc.tune_text and doc.basis != "tune" and doc.tune_text != doc.text:
            full += f"<br><span style='color:#888'>MPTune says: {escape(doc.tune_text)}</span>"
        first = _first_sentence(doc.text)
        short = escape(first) + (" <a href='more'>more</a>" if first != doc.text or "MPTune says" in full
                                 or source else "")
        d = QLabel(short)
        d.setWordWrap(True)
        d.setTextInteractionFlags(Qt.TextBrowserInteraction)
        d.setToolTip(f"<div style='max-width:520px'>{full}</div>")

        def toggle(link):
            d.setText(full + " <a href='less'>less</a>" if link == "more" else short)
        d.linkActivated.connect(toggle)
        self.desc = d
        lay.addWidget(d)
        from ..cal import startup
        self.where_lbl = QLabel("")
        self.where_lbl.setStyleSheet("color: gray")
        self.where_lbl.setToolTip("Where this table's current values are: saved to the tune file, sent to the "
                                  "Ostrich, built into the last BIN")
        self.where_lbl.hide()
        lay.addWidget(self.where_lbl)
        if startup.note(t.cname):
            k = QLabel(("🔑 " if startup.when_read(t.cname) == "key" else "⏻ ") + escape(startup.note(t.cname)))
            k.setWordWrap(True)
            k.setStyleSheet("background: rgba(242,201,76,0.25); padding: 4px; border-radius: 3px")
            lay.addWidget(k)
        if note:
            n = QLabel(f"📝 {escape(note)}")
            n.setWordWrap(True)
            n.setStyleSheet("background: rgba(242,201,76,0.25); padding: 4px; border-radius: 3px")
            lay.addWidget(n)
        lay.addWidget(self._body())
        lay.addStretch(1)

    def set_where(self, text: str):
        self.where_lbl.setText(text)
        self.where_lbl.setVisible(bool(text))

    def _u(self, ax):
        """(to display, from display, unit label) for values on axis `ax` of this table."""
        if ax is None:
            return (lambda v: v), (lambda v: v), ""
        ctx = (self.t, ax)
        return (lambda v: units.to_display(v, ax.unit, UNITS, ctx)[0],
                lambda v: units.from_display(v, ax.unit, UNITS, ctx),
                units.label(ax.unit, UNITS, ctx))

    def _body(self) -> QWidget:
        k = self.t.kind
        if self.t.cname == meta.MODEL_TABLE and meta.model_years(self.cal):
            return self._model()
        if self.t.tbltype == 16 and "mp3dytable" in self.t.tags:
            return self._timing()
        if ramp.is_ramp(self.t):
            return self._ramp()
        if k == Kind.SCALAR and self.t.yaxis:
            return self._scalar()
        if k == Kind.BITFIELD:
            return self._bits()
        if k == Kind.CHOICE and self.t.choice_options():
            return self._choice()
        if k in (Kind.CURVE, Kind.WCURVE):
            return self._curve()
        if k in (Kind.ARRAY, Kind.WORD):
            return self._array()
        return self._raw()

    def _done(self):
        self.changed.emit(self.t.cname)

    def _typed(self, text: str) -> float | None:
        """A number typed into a grid cell. `1,5` is 1.5. None (the cell reverts) for text; an ambiguous or
        non-finite entry also says why, so the revert is not silent."""
        from ..cal.tabletools import NumberRefused, parse_number
        try:
            return parse_number(text)
        except NumberRefused as e:
            QMessageBox.warning(self, "Cell value", f"{e}\n\nThe cell was left as it was.")
        except ValueError:
            pass
        return None

    def _maths(self, text: str, idx: list[int], back=None, fwd=None) -> bool:
        """Cell maths typed into a grid cell ("*1.05", "+10", "=12.5"): apply to the selection."""
        from ..cal import tabletools
        from .celltools import is_maths
        if not is_maths(text):
            return False
        try:
            tabletools.apply_op(self.cal, self.t, idx, text, back, fwd)
        except (ValueError, IndexError):
            return False
        self._done()
        return True

    def _scalar(self) -> QWidget:
        t, ax = self.t, self.t.yaxis
        w = QWidget()
        f = QFormLayout(w)
        fwd, back, lab = self._u(ax)
        spin = QDoubleSpinBox()
        step = fwd(ax.lo + (ax.hi - ax.lo) / 255) - fwd(ax.lo)
        spin.setRange(min(fwd(ax.lo), fwd(ax.hi)), max(fwd(ax.lo), fwd(ax.hi)))
        spin.setDecimals(3 if abs(step) < 0.1 else 2 if abs(step) < 10 else 0)
        spin.setSingleStep(abs(step))
        spin.setSuffix(f" {lab}")
        spin.setValue(fwd(ax.to_eng(t.data[0].value)))
        raw = QLabel(t.data[0].text)

        def commit():
            r = ax.to_raw(back(spin.value()))
            if r != t.data[0].value:
                with self.cal.edit(t.cname):
                    self.cal.set_raw(t, 0, r)
                self._done()
            raw.setText(t.data[0].text)
            typed, held = spin.value(), fwd(ax.to_eng(r))
            spin.blockSignals(True)
            spin.setValue(held)  # snap to what the ECU can hold
            spin.blockSignals(False)
            stored.setText(f"Stored as {held:.{spin.decimals()}f}: the nearest value the ECU can hold "
                           f"(you typed {typed:g})." if abs(typed - held) > 0.5 * 10 ** -spin.decimals() else "")
        spin.editingFinished.connect(commit)
        stored = QLabel("")
        f.addRow(ax.name, spin)
        f.addRow("Raw", raw)
        f.addRow("", stored)
        self.where = stored
        return w

    def _bits(self) -> QWidget:
        t = self.t
        w = QWidget()
        lay = QVBoxLayout(w)
        from ..cal.firmware_features import bit_symbols
        firmware = {b: (sym, note) for sym, (b, note) in bit_symbols(self.cal, t.cname).items()}
        for i, name in enumerate(t.choices[:8]):
            cb = QCheckBox(f"bit {i}: {name.replace('_', ' ')}")
            if i in firmware:   # MPTune's label can differ from what the firmware tests (OPTN1 nitrous bits)
                sym, note = firmware[i]
                cb.setText(cb.text() + f"   [firmware: {sym}{' - ' + note if note else ''}]")
            cb.setChecked(bool(t.data[0].value >> i & 1))

            def toggle(on, i=i):
                v = t.data[0].value
                with self.cal.edit(f"{t.cname} bit {i}"):
                    self.cal.set_raw(t, 0, v | (1 << i) if on else v & ~(1 << i))
                self._done()
            cb.toggled.connect(toggle)
            lay.addWidget(cb)
        return w

    def _choice(self) -> QWidget:
        t = self.t
        box = QComboBox()
        opts = t.choice_options()
        for label, raw in opts:
            box.addItem(f"{label}  ({raw:#04x})", raw)
        cur = [i for i, (_, r) in enumerate(opts) if r == t.data[0].value]
        if cur:
            box.setCurrentIndex(cur[0])

        def pick(i):
            with self.cal.edit(t.cname):
                self.cal.set_raw(t, 0, box.itemData(i))
            self._done()
        box.currentIndexChanged.connect(pick)
        return box

    def _decimals(self, ax, raw_max: int, fwd) -> int:
        """Enough decimals to show every value the axis can hold, and no more."""
        if ax is None:
            return 0
        step = abs(fwd(ax.lo + (ax.hi - ax.lo) / raw_max) - fwd(ax.lo))
        if step <= 0:
            return 2
        return max(0, min(4, math.ceil(-math.log10(step) - 1e-9)))

    def _curve(self) -> QWidget:
        from PySide6.QtGui import QAction, QKeySequence
        from PySide6.QtWidgets import QHBoxLayout, QPushButton
        from ..cal import fuel, locks
        from .livedata import STORE
        t = self.t
        xa, ya = t.xaxis, t.yaxis
        pts = curves.points(t)
        w = QSplitter(Qt.Vertical)
        w.setChildrenCollapsible(False)
        plot = CurvePlot()
        w.addWidget(plot)
        side = QWidget()
        lay = QVBoxLayout(side)
        lay.setContentsMargins(0, 0, 0, 0)
        w.addWidget(side)
        self._split = w
        grid = QTableWidget(len(pts), 2)
        fx, _bx, lx = self._u(xa)
        fy, by, ly = self._u(ya)
        self._fx, self._fy = fx, fy
        grid.setHorizontalHeaderLabels([f"{xa.name} ({lx})" if xa else "x", f"{ya.name} ({ly})" if ya else "y"])
        grid.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        y_max = 0xFFFF if t.kind == Kind.WCURVE else 0xFF
        eng_y = lambda y: fy(ya.to_eng(y, y_max)) if ya else y
        eng_x = lambda x: fx(xa.to_eng(x)) if xa else x
        dx, dy = self._decimals(xa, 0xFF, fx), self._decimals(ya, y_max, fy)
        self._dy = dy
        self._fuel = {v: k for k, v in fuel.TABLES.items()}.get(t.cname) if t.kind == Kind.WCURVE else None
        self._view = "value"
        plot.decimals = (dx, dy)

        def refresh():
            p = curves.points(t)
            plot.set_points([(eng_x(x), eng_y(y)) for x, y in p])
            lk = locks.locked(self.cal, t.cname)
            cells = self._at_cells()
            grid.blockSignals(True)
            grid.setVerticalHeaderLabels([f"{i + 1} 🔒" if i in lk else str(i + 1) for i in range(len(p))])
            for i, (x, y) in enumerate(p):
                xi = QTableWidgetItem(f"{eng_x(x):.{dx}f}")
                xi.setFlags(xi.flags() & ~Qt.ItemIsEditable)  # TODO: x edits re-sort points
                grid.setItem(i, 0, xi)
                yi = QTableWidgetItem(self._view_text(i, f"{eng_y(y):.{dy}f}", cells))
                if self._view != "value" or i in lk:
                    yi.setFlags(yi.flags() & ~Qt.ItemIsEditable)
                grid.setItem(i, 1, yi)
            grid.blockSignals(False)
            self._decorate()
            self._sync_correction_btns(cells)
        self._refresh = refresh

        def edited(item):
            if item.column() != 1 or self._view != "value":
                return
            if self._maths(item.text(), sorted(set(selected_rows(grid)) | {item.row()}), by, fy):
                refresh()
                show_overlay()
                return
            v = self._typed(item.text())
            if v is None:
                refresh()
                return
            row = item.row()
            raw = ya.to_raw(by(v), y_max) if ya else max(0, min(y_max, int(v)))
            curves.set_point_y(self.cal, t, row, raw)
            refresh()         # replaces the grid items: don't touch `item` after this
            self._done()
            self._stored_as(v, eng_y(curves.points(t)[row][1]), row)
        from .celltools import CellTools, overlay_options, selected_rows
        grid.itemChanged.connect(edited)
        grid.itemSelectionChanged.connect(lambda: self._point_picked(selected_rows(grid)))
        over = QComboBox()
        over.addItem("No overlay", None)
        for label, fn in overlay_options(self.cal, t):
            over.addItem(label, fn)

        def show_overlay(_=None):
            fn = over.currentData()
            try:
                pts = [(fx(x), fy(y)) for x, y in fn()] if fn else []
                plot.set_overlays([(over.currentText(), pts, "#9b51e0")] if fn else [])
            except (KeyError, ValueError) as e:
                plot.set_overlays([])
                self.where.setText(f"Overlay unavailable: {e}")
        over.currentIndexChanged.connect(show_overlay)
        self._overlay = show_overlay

        # log scatter: logged values drawn over the curve on their own right-hand axis
        chans = ["WBAFR", "AFRatio", "PkRT", "RT1", "FINADV", "WGDC", "InjPW", "MAP", "RPM", "TPSV", "COOL"]
        scat, scol = QComboBox(), QComboBox()
        scat.addItem("No log scatter", None)
        scol.addItem("Colour: none", None)
        for c in chans:
            scat.addItem(f"Scatter: {c}", c)
            scol.addItem(f"Colour: {c}", c)
        scat.setToolTip("Draw logged samples over the curve (live, or the replayed log or its selected range), "
                        "on their own scale at the right")
        scol.setToolTip("Colour each scatter dot by another channel, blue low to red high")

        def show_scatter(_=None):
            has_log = bool(STORE.rows())
            ch, cc = scat.currentData(), scol.currentData()
            scat.setVisible(has_log)
            scol.setVisible(has_log and ch is not None)
            scol.setEnabled(ch is not None)
            if not has_log or ch is None:
                plot.set_scatter([], "")
                return
            from ..cal import cursor
            pts = []
            for r in STORE.rows()[-6000:]:
                x, v = cursor.axis_value(t, r), r.get(ch)
                if x is None or v is None:
                    continue
                pts.append((fx(x), v, r.get(cc) if cc else None))
            plot.set_scatter(pts, ch + (f", colour {cc}" if cc else ""))
        scat.currentIndexChanged.connect(show_scatter)
        scol.currentIndexChanged.connect(show_scatter)
        self._scat, self._scol = scat, scol
        self._scatter = show_scatter
        show_scatter()

        def after_tool():
            refresh()
            show_overlay()
            self._done()
        self._after = after_tool
        orow = QHBoxLayout()
        orow.addWidget(over, 1)
        orow.addWidget(scat, 1)
        orow.addWidget(scol, 1)
        lay.addLayout(orow)
        if self._fuel:   # auto tune's view of this table, in the grid
            vrow = QHBoxLayout()
            view = QComboBox()
            for key, label in (("value", "Show: values"), ("afr", "Show: measured AFR / target"),
                               ("suggest", "Show: suggested change"), ("hits", "Show: samples (hits)")):
                view.addItem(label, key)
            view.setToolTip("What the grid shows. The other views come from auto tune (Log tab > Fuel): lean "
                            "points (more fuel needed) are red, rich ones blue")
            self._apply_all = QPushButton("Apply all")
            self._apply_all.setToolTip("Apply auto tune's correction to this table's ready points (one undo step)")
            self._apply_half = QPushButton("Apply half")
            self._apply_half.setToolTip("Apply half of each correction, to creep up on it")
            self._apply_all.clicked.connect(lambda: self.apply_corrections(1.0))
            self._apply_half.clicked.connect(lambda: self.apply_corrections(0.5))

            def pick_view(_=None):
                self._view = view.currentData()
                refresh()
            view.currentIndexChanged.connect(pick_view)
            self._view_box = view
            for x in (view, self._apply_all, self._apply_half):
                vrow.addWidget(x)
            vrow.addStretch(1)
            lay.addLayout(vrow)
        tools = CellTools(self.cal, t, grid, lambda: selected_rows(grid), after_tool)
        tools.units(fy, by, ly)
        lay.addWidget(tools)
        lay.addWidget(grid)
        self._plot, self._grid = plot, grid
        refresh()
        plot.labels = (f"{xa.name} ({lx})" if xa else "x", f"{ya.name} ({ly})" if ya else "y")
        plot.editable = ya is not None

        def dragged(i, v):
            raw = ya.to_raw(by(v), y_max)
            if locks.is_locked(self.cal, t.cname, i):
                self.where.setText(f"Point {i + 1} is locked: unlock it (Table tools) to change it.")
            elif raw != curves.points(t)[i][1]:
                curves.set_point_y(self.cal, t, i, raw)
                self._done()
            refresh()
            show_overlay()
        plot.point_dragged.connect(dragged)
        plot.setMinimumHeight(220)
        grid.setMinimumHeight(min(420, 40 + 30 * len(pts)))
        self._decorate = lambda: self._shade_curve(grid)
        self._decorate()
        # live bar: where the ECU is, and keys that edit right there (buttons hidden until live/replay/trace)
        live = QHBoxLayout()
        self.where = QLabel("")
        self.where.setWordWrap(True)
        live.addWidget(self.where, 1)
        self._live_btns = QWidget()
        bl = QHBoxLayout(self._live_btns)
        bl.setContentsMargins(0, 0, 0, 0)
        btns = [("▲", lambda: self.live_nudge(1), "Ctrl+Up",
                 "Raise the point(s) the ECU is reading now, weighted by how much it uses each (Ctrl+Up)"),
                ("▼", lambda: self.live_nudge(-1), "Ctrl+Down",
                 "Lower the point(s) the ECU is reading now, weighted (Ctrl+Down)")]
        if self._fuel:
            btns.append(("Wideband fix", self.live_wideband, "Ctrl+Shift+W",
                         "Correct the fuel at the live point by measured AFR / target AFR, weighted, capped "
                         "at 15% (Ctrl+Shift+W)"))

        def clear_trail():
            plot.clear_trail()
            self._sync_live_btns()
        btns.append(("Clear trail", clear_trail, None, "Forget the trail of recent live positions"))
        for text, fn, key, tip in btns:
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            bl.addWidget(b)
            if key:
                a = QAction(text, self)
                a.setShortcut(QKeySequence(key))
                a.setShortcutContext(Qt.WidgetWithChildrenShortcut)
                a.triggered.connect(fn)
                self.addAction(a)
        self._live_btns.setVisible(False)
        live.addWidget(self._live_btns)
        lay.addLayout(live)
        bad = curves.slope_mismatches(t)
        if bad:
            lay.addWidget(QLabel(f"Stored slope disagrees with the points after point(s) {', '.join(str(i + 1) for i in bad)}."))
        STORE.changed.connect(self._store_changed)
        STORE.range_changed.connect(self._store_changed)
        return w

    def _store_changed(self):
        """New samples, a new replay or a new range: redraw what depends on them."""
        try:
            if getattr(self, "_scatter", None):
                self._scatter()
            if self._view != "value":
                self._refresh()
            elif self._fuel:
                self._sync_correction_btns()
        except RuntimeError:     # this editor's widgets are already gone
            pass

    def _sync_correction_btns(self, cells: dict | None = None):
        """Show auto-tune Apply buttons on fuel curves only when auto-tune data or a correction view is active."""
        if not getattr(self, "_apply_all", None):
            return
        from .livedata import STORE
        cells = self._at_cells() if cells is None else cells
        at = STORE.autotune
        has_samples = any(c.samples for c in cells.values())
        ready_n = len([c for c in (at.ready() if at else []) if c.which == self._fuel and c.point in cells])
        show = has_samples or self._view != "value"
        self._apply_all.setVisible(show)
        self._apply_half.setVisible(show)
        self._apply_all.setEnabled(ready_n > 0)
        self._apply_half.setEnabled(ready_n > 0)

    def _sync_live_btns(self):
        box = getattr(self, "_live_btns", None)
        if box is not None and self._plot is not None:
            box.setVisible(self._live_x is not None or self._plot.active is not None or self._plot.has_trail())

    # ----- auto tune's view of a fuel table -----
    def _at_cells(self) -> dict:
        from .livedata import STORE
        at = STORE.autotune
        if not self._fuel or at is None or getattr(at, "cal", None) is not self.cal:
            return {}
        return {p: c for (wh, p), c in at.cells.items() if wh == self._fuel}

    def _view_text(self, i: int, value: str, cells: dict) -> str:
        if self._view == "value":
            return value
        c = cells.get(i)
        if c is None or not c.samples:
            return "" if self._view != "hits" else "0"
        if self._view == "afr":
            return f"{c.measured:.2f} / {c.target:.2f}"
        if self._view == "suggest":
            return f"{(c.factor - 1) * 100:+.1f}%"
        return str(c.samples)

    def apply_corrections(self, share: float = 1.0) -> int:
        """Apply auto tune's ready corrections to this table only (all, or `share` of each)."""
        from ..cal import fuel
        from .livedata import STORE
        at = STORE.autotune
        cells = self._at_cells()
        ready = [c for c in (at.ready() if at else []) if c.which == self._fuel and c.point in cells]
        if not ready:
            self.where.setText(f"No point has enough samples yet ({at.min_samples if at else 10}+ steady, warm "
                               "samples per point). Keep logging or replay a log in Log > Fuel.")
            return 0
        sugg = [fuel.Suggestion(c.point, c.map_abs, c.samples, c.target * (1 + (c.factor - 1) * share), c.target)
                for c in ready]
        fuel.apply_suggestions(self.cal, self._fuel, sugg, at.limit)
        for c in ready:
            c.afrs.clear(); c.targets.clear()     # used up: the next correction comes from new samples
        self._after()
        self.where.setText(f"Applied {'half of ' if share < 1 else ''}the correction to {len(ready)} point(s), "
                           f"capped at ±{at.limit * 100:.0f}%. One undo step.")
        return len(ready)

    def _shade_curve(self, grid: QTableWidget):
        if self._view == "value":
            self._shade(grid, [(i, 1, i) for i in range(grid.rowCount())])
            return
        cells = self._at_cells()
        grid.blockSignals(True)
        for i in range(grid.rowCount()):
            it = grid.item(i, 1)
            c = cells.get(i)
            if it is None:
                continue
            it.setData(Qt.BackgroundRole, None)
            it.setData(Qt.ForegroundRole, None)
            if c is None or not c.samples:
                continue
            d = c.factor - 1
            if self._view == "hits" or abs(d) < 0.01:
                continue
            k = min(1.0, abs(d) / 0.10)
            bg = QColor(214, 69, 69, int(60 + 160 * k)) if d > 0 else QColor(47, 128, 237, int(60 + 160 * k))
            it.setBackground(bg)
            it.setToolTip(f"{c.samples} samples, AFR {c.measured:.2f} vs target {c.target:.2f}: "
                          f"{'lean' if d > 0 else 'rich'}, {d * 100:+.1f}% fuel"
                          + ("" if c.samples >= 10 else " (not enough samples yet)"))
        grid.blockSignals(False)

    def _stored_as(self, typed: float, stored: float, row: int):
        """Say so when a typed value can't be held exactly."""
        from ..cal import locks
        if locks.is_locked(self.cal, self.t.cname, row):
            self.where.setText(f"Point {row + 1} is locked: unlock it (Table tools) to change it.")
        elif abs(typed - stored) > 0.5 * 10 ** -self._dy:
            self.where.setText(f"Stored as {stored:.{self._dy}f}: the nearest value the ECU can hold "
                               f"(you typed {typed:g}).")

    def _point_picked(self, rows: list[int]):
        if len(rows) == 1:
            self.point_selected.emit(self.t.cname, rows[0])

    # ----- live cursor: where the ECU is in this table -----
    def set_cursor(self, sample: dict | None):
        """Mark the logged x value (and the two points around it, shaded by weight) on a curve."""
        if not self._plot:
            return
        from ..cal import cursor
        x = cursor.axis_value(self.t, sample) if sample else None
        self._live_x, self._live_sample = x, sample
        if x is None:
            self._plot.set_cursor(None)
            self._plot.clear_trail()      # stopped: the recent positions are gone with it
            self._mark({})
            self.where.setText("")
            self._sync_live_btns()
            return
        wts = cursor.weights(self.t, x)
        ax = self.t.xaxis
        xd, lab = units.to_display(x, ax.unit, UNITS, (self.t, ax))
        self._plot.set_cursor(xd)
        self._plot.add_trail(xd)
        self._mark(wts)
        parts = " and ".join(f"{i + 1} ({w * 100:.0f}%)" for i, w in sorted(wts.items()))
        self.where.setText(f"Live: {ax.name} {xd:.1f} {lab}, using point {parts}")
        self._sync_live_btns()

    _live_x = None
    _live_sample = None

    def live_nudge(self, steps: int) -> dict:
        """Raise or lower the point(s) the ECU is reading now. Word tables (fuel, dwell) move by 1%
        times each point's weight; byte tables by one resolution step on the point(s) it leans on."""
        from ..cal import cursor, tabletools
        if not self._plot or self._live_x is None:
            if self._plot:
                self.where.setText("No live position: start logging or replay a log first.")
            return {}
        wts = cursor.weights(self.t, self._live_x)
        if curves.is_word(self.t):
            ch = tabletools.nudge_weighted(self.cal, self.t, wts, percent=float(steps))
        else:
            ch = tabletools.nudge_weighted(self.cal, self.t, wts, steps=steps)
        self._after()
        self.set_cursor(self._live_sample)
        moved = [i for i, d in ch.items() if abs(d) > 1e-12]
        self.where.setText((f"{'Raised' if steps > 0 else 'Lowered'} point(s) "
                            + ", ".join(str(i + 1) for i in moved)) if moved else
                           "Nothing moved: the live point(s) are locked or at the end of their range.")
        return ch

    def live_wideband(self) -> float | None:
        """Fuel table: scale the live point(s) by measured AFR / target AFR (weighted, capped at 15%)."""
        from ..cal import cursor, fuel, tabletools
        s = self._live_sample
        if not self._fuel or not s or self._live_x is None:
            self.where.setText("No live position: start logging or replay a log first.")
            return None
        afr = s.get("WBAFR", s.get("AFRatio"))
        band = cursor.throttle_band(s)
        if afr is None or "MAP" not in s:
            self.where.setText("This sample has no AFR or MAP reading.")
            return None
        if band and band != self._fuel:
            self.where.setText(f"The ECU is on the {fuel.LABELS[band].lower()} table right now, not this one.")
            return None
        target = fuel.afr_at(fuel.targets(self.cal, self._fuel), s["MAP"])
        pct = max(-15.0, min(15.0, (afr / target - 1) * 100))
        tabletools.nudge_weighted(self.cal, self.t, cursor.weights(self.t, self._live_x), percent=pct)
        self._after()
        self.set_cursor(s)
        self.where.setText(f"AFR {afr:.2f} vs target {target:.2f}: {pct:+.1f}% fuel at the live point(s).")
        return pct

    def set_active(self, point: int | None):
        """Mark the point the Ostrich saw the ECU read."""
        if not self._plot:
            return
        self._plot.set_active(point)
        self._mark({point: 1.0} if point is not None else {})
        if point is not None:
            self.where.setText(f"Ostrich trace: the ECU is using point {point + 1}")
        self._sync_live_btns()

    def _mark(self, rows):
        """Shade rows by how much the ECU uses them: {row: weight} (a set means weight 1)."""
        g = self._grid
        self._decorate()
        if not isinstance(rows, dict):
            rows = {r: 1.0 for r in rows}
        g.blockSignals(True)
        for r, wt in rows.items():
            for c in range(g.columnCount()):
                it = g.item(r, c)
                if it:
                    it.setBackground(QColor(255, 170, 60, int(50 + 205 * wt)))
                    it.setForeground(QColor("#111"))
        g.blockSignals(False)

    # ----- cell colours: heat map and changed-vs-saved -----
    def _shade(self, grid: QTableWidget, cells: list[tuple[int, int, int]]):
        """Colour grid cells. `cells` holds (row, col, tabletools index) for each value cell."""
        from ..cal import tabletools
        from . import theme
        try:
            vals = tabletools.cells(self.t)
        except ValueError:
            return
        old = None
        if self.saved_t is not None:
            try:
                old = tabletools.cells(self.saved_t)
            except ValueError:
                old = None
        lo, hi = (min(vals), max(vals)) if vals else (0, 0)
        show = self._u(self.t.yaxis)[0] if not ramp.is_ramp(self.t) else (lambda v: v)
        grid.blockSignals(True)
        for r, c, i in cells:
            it = grid.item(r, c)
            if it is None or i >= len(vals):
                continue
            if HEAT and hi > lo:
                bg = theme.heat(vals[i], lo, hi)
                it.setBackground(bg)
                it.setForeground(theme.text_on(bg))
            else:
                it.setData(Qt.BackgroundRole, None)
                it.setData(Qt.ForegroundRole, None)
            f = it.font()
            diff = old is not None and i < len(old) and abs(old[i] - vals[i]) > 1e-9
            f.setBold(diff)
            f.setUnderline(diff)
            it.setFont(f)
            it.setToolTip(f"Changed. Saved value: {round(show(old[i]), 3):g}" if diff else "")
        grid.blockSignals(False)

    def changed_cells(self) -> list[int]:
        """Indexes of cells that differ from the saved file."""
        from ..cal import tabletools
        if self.saved_t is None:
            return []
        try:
            a, b = tabletools.cells(self.t), tabletools.cells(self.saved_t)
        except ValueError:
            return []
        return [i for i, (x, y) in enumerate(zip(a, b)) if abs(x - y) > 1e-9]

    def resizeEvent(self, e):
        # Plot beside the grid when there is room, above it otherwise.
        if self._split is not None:
            want = Qt.Horizontal if e.size().width() >= 880 else Qt.Vertical
            if self._split.orientation() != want:
                self._split.setOrientation(want)
        super().resizeEvent(e)

    def _model(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        boxes = []
        for i, (label, opts) in enumerate((("Model year", meta.model_years(self.cal)),
                                           ("Engine / transmission", meta.engines(self.cal)))):
            box = QComboBox()
            cur = meta.model_code(self.cal)[i]
            known = False
            for code, name in opts:
                box.addItem(f"{name}  ({code:02X})", code)
                if code == cur:
                    box.setCurrentIndex(box.count() - 1)
                    known = True
            if not known:
                box.addItem(f"Unlisted ({cur:02X})", cur)
                box.setCurrentIndex(box.count() - 1)
            f.addRow(label, box)
            boxes.append(box)

        def pick(_=None):
            meta.set_model_code(self.cal, boxes[0].currentData(), boxes[1].currentData())
            raw.setText(self.t.data[0].text)
            self._done()
        for b in boxes:
            b.currentIndexChanged.connect(pick)
        raw = QLabel(self.t.data[0].text)
        f.addRow("Raw", raw)
        return w

    def _timing(self) -> QWidget:
        g = timing.grid(self.cal, self.t)
        w = QWidget()
        lay = QVBoxLayout(w)
        note = QLabel("Computed from GOVNER, HOTMAP / WOTMAP, MAPMUL, RPMLMT and SPKLMT the way the ECU adds them "
                      "(warm engine, no knock retard). Read only here: open Total timing under Computed views in the "
                      "tree to edit and preview changes back into the source curves.")
        note.setWordWrap(True)
        lay.addWidget(note)
        grid = GridView("{:.1f}", "Total advance, deg")
        rows = list(range(len(g.map_psi)))[::-1]
        grid.set_grid([f"{g.map_psi[r]:+.0f} psi" for r in rows], [f"{r:.0f}" for r in g.rpm],
                      [g.deg[r] for r in rows])
        grid.setMinimumHeight(min(520, 60 + 24 * len(rows)))
        lay.addWidget(grid)
        return w

    def _ramp(self) -> QWidget:
        t = self.t
        w = QWidget()
        lay = QVBoxLayout(w)
        f = QFormLayout()
        rx, my = t.xaxis, t.yaxis
        spins = []
        for i, (label, ax) in enumerate((("Rpm low", rx), ("Rpm high", rx), ("MAP low", my), ("MAP high", my))):
            fwd, back, lab = self._u(ax)
            sp = QDoubleSpinBox()
            sp.setRange(min(fwd(ax.lo), fwd(ax.hi)), max(fwd(ax.lo), fwd(ax.hi)))
            sp.setDecimals(0 if ax.unit == "rpm" else 2)
            sp.setSingleStep(abs(fwd(ax.hi) - fwd(ax.lo)) / 255)
            sp.setSuffix(f" {lab}")
            sp.setValue(fwd(ax.to_eng(ramp.boundaries(t)[i])))
            f.addRow(label, sp)
            spins.append((sp, ax, back))
        lay.addLayout(f)
        grid = QTableWidget(10, 4)
        grid.setHorizontalHeaderLabels(["Ramp rich", "Ramp lean", "Limit rich", "Limit lean"])
        grid.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        view = GridView("{:.0f}", "Ramp rich kicks")

        def show_grid():
            rlo, rhi, mlo, mhi = ramp.boundaries(t)
            cols = [f"< {rx.to_eng(rlo):.0f}", f"{rx.to_eng(rlo):.0f}-{rx.to_eng(rhi):.0f}", f"≥ {rx.to_eng(rhi):.0f} rpm"]
            fm, _b, lm = self._u(my)
            rows = [f"≥ {fm(my.to_eng(mhi)):.1f}", f"{fm(my.to_eng(mlo)):.1f} to {fm(my.to_eng(mhi)):.1f}",
                    f"< {fm(my.to_eng(mlo)):.1f} {lm}"]
            z = [[ramp.cell(t, "ramp", c + 3 * m)[0] for c in range(3)] for m in (2, 1, 0)]
            view.set_grid(rows, cols, z)

        def refresh():
            grid.blockSignals(True)
            grid.setVerticalHeaderLabels([ramp.cell_label(t, c) for c in range(10)])
            for c in range(10):
                for j, sec in enumerate(ramp.SECTIONS):
                    for k, v in enumerate(ramp.cell(t, sec, c)):
                        it = QTableWidgetItem(str(v))
                        it.setToolTip(f"{ramp.percent(v):.2f}% per kick (value / 512)")
                        grid.setItem(c, j * 2 + k, it)
            grid.blockSignals(False)
            self._shade(grid, [(r, c, r * 4 + c) for r in range(10) for c in range(4)])
            show_grid()

        def bounds():
            vals = [ax.to_raw(back(sp.value())) for sp, ax, back in spins]
            if tuple(vals) != ramp.boundaries(t):
                ramp.set_boundaries(self.cal, t, *vals)
                refresh()
                self._done()
        for sp, *_ in spins:
            sp.editingFinished.connect(bounds)

        def edited(item):
            c, col = item.row(), item.column()
            from .celltools import selected_cells
            if self._maths(item.text(), sorted(set(selected_cells(grid, 4)) | {c * 4 + col})):
                refresh()
                return
            sec = ramp.SECTIONS[col // 2]
            v = self._typed(item.text())
            if v is None:
                refresh()
                return
            v = max(0, min(255, int(v)))
            rich, lean = ramp.cell(t, sec, c)
            ramp.set_cell(self.cal, t, sec, c, v if col % 2 == 0 else rich, v if col % 2 else lean)
            refresh()
            self._done()
        grid.itemChanged.connect(edited)
        refresh()
        from .celltools import CellTools, selected_cells

        def after_tool():
            refresh()
            self._done()
        lay.addWidget(CellTools(self.cal, t, grid, lambda: selected_cells(grid, 4), after_tool))
        grid.setMinimumHeight(330)
        lay.addWidget(QLabel("Kicks per O2 switch, in 1/512ths (hover for %). Rich kicks are added when the O2 "
                             "reads lean; lean kicks when it reads rich."))
        lay.addWidget(grid)
        view.setMinimumHeight(260)
        lay.addWidget(QLabel("Ramp rich kicks by cell (idle cell not shown):"))
        lay.addWidget(view)
        return w

    def _array(self) -> QWidget:
        """Arrays and words: one editable value per cell, with the table tools."""
        from ..cal import tabletools
        from .celltools import CellTools, selected_rows
        t = self.t
        w = QWidget()
        lay = QVBoxLayout(w)
        grid = QTableWidget(len(tabletools.cells(t)), 1)
        fy, by, ly = self._u(t.yaxis)
        grid.setHorizontalHeaderLabels([f"{t.yaxis.name} ({ly})" if t.yaxis else "Value"])
        grid.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)

        from ..cal import locks
        rmax = 0xFFFF if t.kind == Kind.WORD else 0xFF
        dy = self._dy = self._decimals(t.yaxis, rmax, fy) if t.yaxis else 0

        def refresh():
            lk = locks.locked(self.cal, t.cname)
            grid.blockSignals(True)
            grid.setVerticalHeaderLabels([f"{lab} 🔒" if i in lk else lab
                                          for i, lab in enumerate(tabletools.labels(t))])
            for i, v in enumerate(tabletools.cells(t)):
                it = QTableWidgetItem(f"{fy(v):.{dy}f}")
                if i in lk:
                    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                grid.setItem(i, 0, it)
            grid.blockSignals(False)
            self._shade(grid, [(i, 0, i) for i in range(grid.rowCount())])

        def edited(item):
            if self._maths(item.text(), sorted(set(selected_rows(grid)) | {item.row()}), by, fy):
                refresh()
                return
            row = item.row()
            v = self._typed(item.text())
            try:
                if v is not None:
                    tabletools.set_value(self.cal, t, [row], by(v))
            except ValueError:
                v = None
            refresh()
            self._done()
            if v is not None:
                self._stored_as(v, fy(tabletools.cells(t)[row]), row)
        grid.itemChanged.connect(edited)
        refresh()

        def after_tool():
            refresh()
            self._done()
        tools = CellTools(self.cal, t, grid, lambda: selected_rows(grid), after_tool)
        tools.units(fy, by, ly)
        lay.addWidget(tools)
        lay.addWidget(grid)
        self.where = QLabel("")
        lay.addWidget(self.where)
        return w

    def _raw(self) -> QWidget:
        lab = QLabel(f"Type {self.t.tbltype} is not decoded yet. Raw data:\n\n" +
                     " ".join(d.text for d in self.t.data))
        lab.setWordWrap(True)
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
        return lab


class CurvePlot(QWidget):
    """A curve with its points. Hover anywhere for the interpolated value (or a point for its own);
    drag a point up or down to edit it (`point_dragged(index, new_y)` fires on release) when
    `editable` is set. Optional: a live cursor with a fading trail of recent positions, and a
    scatter of logged samples on their own right-hand scale."""
    point_dragged = Signal(int, float)
    TRAIL_S = 20.0

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(200)
        self.setMouseTracking(True)
        self.editable = False
        self.labels = ("x", "y")
        self.decimals = (1, 2)
        self._drag: int | None = None
        self._frame = None      # (m, w, h, x0, x1, y0, y1) from the last paint
        self.pts: list[tuple[float, float]] = []
        self.cursor_x: float | None = None
        self.active: int | None = None
        self.overlays: list[tuple[str, list[tuple[float, float]], str]] = []   # (label, points, colour)
        self.trail: deque = deque(maxlen=400)     # (x, monotonic time)
        self.scatter: list[tuple[float, float, float | None]] = []   # (x, value, colour value)
        self.scatter_label = ""
        self.hover_x: float | None = None

    def set_overlays(self, overlays: list[tuple[str, list[tuple[float, float]], str]]):
        """Reference lines drawn behind the curve, in the same units (another table, target AFR)."""
        self.overlays = overlays
        self.update()

    def set_points(self, pts):
        self.pts = pts
        self.update()

    def set_cursor(self, x: float | None):
        self.cursor_x = x
        self.update()

    def add_trail(self, x: float):
        import time
        self.trail.append((x, time.monotonic()))

    def clear_trail(self):
        self.trail.clear()
        self.update()

    def has_trail(self) -> bool:
        """True while any trail point is still young enough to be drawn (the fading trail)."""
        import time
        now = time.monotonic()
        return any(now - at < self.TRAIL_S for _x, at in self.trail)

    def set_scatter(self, pts: list[tuple[float, float, float | None]], label: str = ""):
        self.scatter, self.scatter_label = pts, label
        self.update()

    def set_active(self, i: int | None):
        self.active = i
        self.update()

    def interp(self, x: float) -> float | None:
        from ..cal.cursor import interp
        return interp(self.pts, x)

    def paintEvent(self, _):
        import time
        if len(self.pts) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        m = 24
        mr = 46 if self.scatter else m      # room for the scatter's own scale
        w, h = self.width() - m - mr, self.height() - 2 * m
        xs = [x for x, _ in self.pts]
        ys = [y for _, y in self.pts] + [y for _, o, _c in self.overlays for _x, y in o]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        if y1 == y0:
            y0, y1 = y0 - 1, y1 + 1
        if self._drag is not None and self._frame:   # keep the scale still while dragging
            _m, _w, _h, x0, x1, y0, y1 = self._frame
        self._frame = (m, w, h, x0, x1, y0, y1)
        X = lambda x: m + (x - x0) / ((x1 - x0) or 1) * w
        Y = lambda y: m + h - (y - y0) / (y1 - y0) * h
        p.setPen(QPen(self.palette().mid().color(), 1))
        p.drawRect(m, m, w, h)
        if self.scatter:
            sv = [v for _x, v, _c in self.scatter]
            s0, s1 = min(sv), max(sv)
            if s1 == s0:
                s0, s1 = s0 - 1, s1 + 1
            cv = [c for _x, _v, c in self.scatter if c is not None]
            c0, c1 = (min(cv), max(cv)) if cv else (0, 0)
            p.setPen(Qt.NoPen)
            for x, v, c in self.scatter:
                if not x0 <= x <= x1:
                    continue
                col = theme.heat(c, c0, c1) if c is not None and c1 > c0 else QColor(120, 120, 120)
                col = QColor(col)
                col.setAlpha(150)
                p.setBrush(col)
                p.drawEllipse(QPointF(X(x), m + h - (v - s0) / (s1 - s0) * h), 2.2, 2.2)
            p.setBrush(Qt.NoBrush)
            p.setPen(self.palette().text().color())
            fm = p.fontMetrics()
            for v, yy in ((s1, m + 10), (s0, m + h)):
                txt = f"{v:.1f}"
                p.drawText(int(m + w + 4), int(yy), txt)
            p.drawText(int(m + w + 4), int(m + h / 2), fm.elidedText(self.scatter_label.split(",")[0], Qt.ElideRight, mr - 6))
        for k, (label, pts, colour) in enumerate(self.overlays):
            pts = [(x, y) for x, y in pts if x0 <= x <= x1]
            if len(pts) < 2:
                continue
            p.setPen(QPen(QColor(colour), 2, Qt.DashLine))
            p.drawPolyline(QPolygonF([QPointF(X(x), Y(y)) for x, y in pts]))
            p.drawText(m + w - 8 - p.fontMetrics().horizontalAdvance(label), m + 16 + 16 * k, label)
        p.setPen(QPen(QColor(theme.colors()["accent"]), 2))
        p.drawPolyline(QPolygonF([QPointF(X(x), Y(y)) for x, y in self.pts]))
        for x, y in self.pts:
            p.drawEllipse(QPointF(X(x), Y(y)), 3, 3)
        hot = QColor(theme.colors()["warn"])
        now = time.monotonic()
        p.setPen(Qt.NoPen)
        for x, at in self.trail:      # fading trail of where the ECU has been
            age = now - at
            if age > self.TRAIL_S or not x0 <= x <= x1:
                continue
            c = QColor(hot)
            c.setAlpha(int(200 * (1 - age / self.TRAIL_S)))
            p.setBrush(c)
            y = self.interp(x)
            p.drawEllipse(QPointF(X(x), Y(y)), 3.5, 3.5)
        p.setBrush(Qt.NoBrush)
        if self.cursor_x is not None:
            cx = max(x0, min(x1, self.cursor_x))
            p.setPen(QPen(hot, 2, Qt.DashLine))
            p.drawLine(QPointF(X(cx), m), QPointF(X(cx), m + h))
            cy = self.interp(cx)            # the exact spot on the curve, with its value
            p.setPen(QPen(hot, 2))
            p.setBrush(hot)
            p.drawPolygon(QPolygonF([QPointF(X(cx), Y(cy) - 6), QPointF(X(cx) + 6, Y(cy)),
                                     QPointF(X(cx), Y(cy) + 6), QPointF(X(cx) - 6, Y(cy))]))
            p.setBrush(Qt.NoBrush)
            p.drawText(QPointF(X(cx) + 8, Y(cy) + 16), f"{cy:.{self.decimals[1]}f}")
        if self.hover_x is not None and self._drag is None and x0 <= self.hover_x <= x1:
            hy = self.interp(self.hover_x)
            p.setPen(QPen(self.palette().mid().color(), 1, Qt.DotLine))
            p.drawLine(QPointF(X(self.hover_x), m), QPointF(X(self.hover_x), m + h))
            p.drawEllipse(QPointF(X(self.hover_x), Y(hy)), 4, 4)
        if self.active is not None and 0 <= self.active < len(self.pts):
            ax, ay = self.pts[self.active]
            p.setPen(QPen(hot, 3))
            p.drawEllipse(QPointF(X(ax), Y(ay)), 7, 7)
        if self._drag is not None and 0 <= self._drag < len(self.pts):
            dx, dy = self.pts[self._drag]
            p.setPen(QPen(hot, 2))
            p.drawEllipse(QPointF(X(dx), Y(dy)), 6, 6)
            p.drawText(QPointF(X(dx) + 9, Y(dy) - 9), f"{dy:.{self.decimals[1]}f}")
        p.setPen(self.palette().text().color())
        p.drawText(m, m - 6, f"{y1:.1f}")
        p.drawText(m, self.height() - 6, f"{y0:.1f}   ({x0:.0f} … {x1:.0f})")

    def x_at(self, px: float) -> float | None:
        if not self._frame:
            return None
        m, w, h, x0, x1, y0, y1 = self._frame
        if not m <= px <= m + w:
            return None
        return x0 + (px - m) / (w or 1) * (x1 - x0)

    # ----- hover and drag -----
    def _nearest(self, pos, radius: float = 10) -> int | None:
        if not self._frame or not self.pts:
            return None
        m, w, h, x0, x1, y0, y1 = self._frame
        best, bd = None, radius * radius
        for i, (x, y) in enumerate(self.pts):
            px = m + (x - x0) / ((x1 - x0) or 1) * w
            py = m + h - (y - y0) / ((y1 - y0) or 1) * h
            d = (px - pos.x()) ** 2 + (py - pos.y()) ** 2
            if d <= bd:
                best, bd = i, d
        return best

    def y_at(self, py: float) -> float:
        """The y value at a pixel height, on the scale last painted."""
        m, w, h, x0, x1, y0, y1 = self._frame
        return y0 + (m + h - py) / h * (y1 - y0)

    def mousePressEvent(self, e):
        i = self._nearest(e.position()) if self.editable and e.button() == Qt.LeftButton else None
        if i is not None:
            self._drag = i
            self.setCursor(Qt.SizeVerCursor)
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._drag is not None:
            x, _ = self.pts[self._drag]
            self.pts = list(self.pts)
            self.pts[self._drag] = (x, self.y_at(pos.y()))
            self.update()
            return
        from PySide6.QtWidgets import QToolTip
        i = self._nearest(pos)
        dx, dy = self.decimals
        if i is not None:
            x, y = self.pts[i]
            self.hover_x = None
            QToolTip.showText(e.globalPosition().toPoint(),
                              f"Point {i + 1}\n{self.labels[0]}: {x:.{dx}f}\n{self.labels[1]}: {y:.{dy}f}"
                              + ("\nDrag up or down to change" if self.editable else ""), self)
            self.setCursor(Qt.SizeVerCursor if self.editable else Qt.ArrowCursor)
        else:
            self.unsetCursor()
            self.hover_x = self.x_at(pos.x())
            if self.hover_x is not None:
                QToolTip.showText(e.globalPosition().toPoint(), self.hover_text(self.hover_x), self)
        self.update()
        super().mouseMoveEvent(e)

    def hover_text(self, x: float) -> str:
        """What the ECU would look up at x: the straight line between the points either side."""
        dx, dy = self.decimals
        y = self.interp(x)
        j = next((k for k, (px, _) in enumerate(self.pts) if px > x), len(self.pts))
        where = (f"between points {j} and {j + 1}" if 0 < j < len(self.pts) else
                 "before the first point (flat)" if j == 0 else "past the last point (flat)")
        return f"{self.labels[0]}: {x:.{dx}f}\n{self.labels[1]}: {y:.{dy}f}  (interpolated, {where})"

    def leaveEvent(self, e):
        self.hover_x = None
        self.update()
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            i, self._drag = self._drag, None
            self.unsetCursor()
            self.point_dragged.emit(i, self.pts[i][1])
        super().mouseReleaseEvent(e)


class HeatGrid(QTableWidget):
    """A read-only grid of numbers coloured from blue (low) to red (high)."""

    def __init__(self):
        super().__init__()
        self.setEditTriggers(QTableWidget.NoEditTriggers)

    def fill(self, rows: list[str], cols: list[str], values: dict[tuple[int, int], float],
             lo: float, hi: float, fmt: str = "{:.1f}", tips: dict[tuple[int, int], str] | None = None):
        self.clear()
        self.setRowCount(len(rows))
        self.setColumnCount(len(cols))
        self.setVerticalHeaderLabels(rows)
        self.setHorizontalHeaderLabels(cols)
        for (i, j), v in values.items():
            it = QTableWidgetItem(fmt.format(v))
            bg = theme.heat(v, lo, hi)
            it.setBackground(bg)
            it.setForeground(theme.text_on(bg))
            it.setTextAlignment(Qt.AlignCenter)
            if tips and (i, j) in tips:
                it.setToolTip(tips[(i, j)])
            self.setItem(i, j, it)
        self.resizeColumnsToContents()


class TallButton(QPushButton):
    """A push button whose minimumSizeHint guarantees a real hit target (ticket 41): setMinimumHeight
    alone raises the layout minimum but leaves minimumSizeHint at the style's 25 px."""

    def __init__(self, text: str = "", min_h: int = 44):
        super().__init__(text)
        self.min_h = min_h

    def minimumSizeHint(self):
        h = super().minimumSizeHint()
        return QSize(h.width(), max(h.height(), self.min_h))


class TallSlider(QSlider):
    """A slider whose minimumSizeHint is a real hit target (ticket 41)."""

    def __init__(self, orientation, min_h: int = 44):
        super().__init__(orientation)
        self.min_h = min_h

    def minimumSizeHint(self):
        h = super().minimumSizeHint()
        return QSize(h.width(), max(h.height(), self.min_h))


class StripChart(QWidget):
    """Rolling plot of one channel.

    The buffer holds (t, value-or-None) points: x comes from the samples' t when
    it is known (a readable time axis is drawn along the bottom edge) and falls
    back to buffer index when it is not. A None value is a gap in the series and
    breaks the line instead of being collapsed (ticket 41).
    """

    def __init__(self, name: str, unit: str, lo: float, hi: float, limit: float | None = None, n: int = 300):
        super().__init__()
        self.name, self.unit, self.lo, self.hi, self.limit = name, unit, lo, hi, limit
        self.buf: deque[tuple] = deque(maxlen=n)      # (t or None, value or None)
        self.setMinimumHeight(70)

    def push(self, v: float, t: float | None = None):
        self.buf.append((t, v))
        self.update()

    def set_window(self, pts: list[tuple]):
        """Show exactly these (t, value-or-None) points (log replay); gaps stay gaps."""
        self.buf = deque((tuple(p) for p in pts[-self.buf.maxlen:]), maxlen=self.buf.maxlen)
        self.update()

    def time_axis(self) -> tuple[float, float] | None:
        """The (first, last) sample t of the window, or None when the samples carry no t."""
        ts = [t for t, _ in self.buf if t is not None]
        if len(ts) < 2 or ts[-1] <= ts[0]:
            return None
        return (ts[0], ts[-1])

    def x_at(self, t: float) -> float:
        """Pixel x for sample time t in the current window (or index position without t)."""
        w = self.width() or 2
        pad = 2.0
        span = self.time_axis()
        if span:
            t0, t1 = span
            return pad + (t - t0) / (t1 - t0) * (w - 2 * pad)
        pts = [p for p in self.buf]
        i = next((i for i, (pt, _) in enumerate(pts) if pt == t), 0)
        return pad + (i / max(1, len(pts) - 1)) * (w - 2 * pad)

    def breaks(self) -> int:
        """How many line breaks the None gaps in the window produce."""
        pts = [v for _, v in self.buf]
        return sum(1 for i in range(1, len(pts)) if pts[i - 1] is None and pts[i] is not None) \
            + (1 if pts and pts[0] is None else 0) \
            + (1 if len(pts) > 1 and pts[0] is not None and None in pts else 0)

    def _polylines(self, W, Y) -> list[list[QPointF]]:
        """The window as one polyline per run of real values; None gaps split it."""
        out, run = [], []
        for i, (t, v) in enumerate(self.buf):
            if v is None:
                if len(run) > 1:
                    out.append(run)
                run = []
                continue
            x = self.x_at(t) if t is not None else 2.0 + i / max(1, len(self.buf) - 1) * (W - 4)
            run.append(QPointF(x, Y(v)))
        if len(run) > 1:
            out.append(run)
        return out

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(QPen(self.palette().mid().color(), 1))
        p.drawRect(0, 0, w - 1, h - 1)
        Y = lambda v: h - 14 - (max(self.lo, min(self.hi, v)) - self.lo) / (self.hi - self.lo) * (h - 22)
        if self.limit is not None:
            p.setPen(QPen(QColor(theme.colors()["bad"]), 1, Qt.DashLine))
            p.drawLine(QPointF(0, Y(self.limit)), QPointF(w, Y(self.limit)))
        lines = self._polylines(w, Y)
        if lines:
            p.setPen(QPen(QColor(theme.colors()["accent"]), 1.5))
            for run in lines:
                p.drawPolyline(QPolygonF(run))
        p.setPen(self.palette().text().color())
        last = next((v for _, v in reversed(self.buf) if v is not None), None)
        p.drawText(6, 16, f"{self.name}  {'-' if last is None else f'{last:.1f}'} {self.unit}")
        span = self.time_axis()               # shared readable time axis along the bottom (ticket 41)
        if span:
            t0, t1 = span
            p.setPen(self.palette().mid().color())
            p.drawLine(QPointF(0, h - 12), QPointF(w, h - 12))
            p.setPen(self.palette().text().color())
            f = QFont(self.font())
            f.setPointSizeF(max(7.0, f.pointSizeF() - 1))
            p.setFont(f)
            p.drawText(4, h - 2, f"{t0:.1f}s")
            p.drawText(QRectF(0, h - 14, w, 13), Qt.AlignCenter, f"span {t1 - t0:.1f}s")
            p.drawText(QRectF(0, h - 14, w - 4, 13), Qt.AlignRight, f"{t1:.1f}s")


class DialGauge(QWidget):
    """A round gauge for the dashboard."""

    def __init__(self, name: str, unit: str, lo: float, hi: float, warn: float | None = None):
        super().__init__()
        self.name, self.unit, self.lo, self.hi, self.warn = name, unit, lo, hi, warn
        self.value: float | None = None
        self.warn_lo: float | None = None     # alarm at or below (e.g. low battery)
        self.peak: float | None = None        # session high and low marks
        self.valley: float | None = None
        self.stale = 0.0                      # seconds since this channel last updated, when too long
        self.setMinimumSize(150, 150)

    def set_value(self, v: float | None):
        self.value = v
        self.update()

    def hot(self) -> bool:
        v = self.value
        return v is not None and ((self.warn is not None and v >= self.warn) or
                                  (self.warn_lo is not None and v <= self.warn_lo))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        side = min(self.width(), self.height()) - 12
        r = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        span = self.hi - self.lo or 1
        frac = lambda v: max(0.0, min(1.0, (v - self.lo) / span))
        # 240 degree sweep from lower left (225 deg) clockwise
        p.setPen(QPen(self.palette().mid().color(), 8, Qt.SolidLine, Qt.FlatCap))
        p.drawArc(r.adjusted(8, 8, -8, -8), 225 * 16, -240 * 16)
        if self.warn is not None:  # thin red band outside the track from the limit up
            p.setPen(QPen(QColor(theme.colors()["bad"]), 3, Qt.SolidLine, Qt.FlatCap))
            a = 225 - 240 * frac(self.warn)
            p.drawArc(r.adjusted(1, 1, -1, -1), int(a * 16), int(-(a + 15) * 16))
        if self.warn_lo is not None:  # and from the bottom up to the low limit
            p.setPen(QPen(QColor(theme.colors()["bad"]), 3, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(r.adjusted(1, 1, -1, -1), 225 * 16, int(-240 * frac(self.warn_lo) * 16))
        for mark in (self.peak, self.valley):  # short ticks for the session high and low
            if mark is not None:
                a = math.radians(225 - 240 * frac(mark))
                c = r.center()
                p.setPen(QPen(QColor(theme.colors()["muted"]), 3))
                p.drawLine(QPointF(c.x() + (side / 2 - 18) * math.cos(a), c.y() - (side / 2 - 18) * math.sin(a)),
                           QPointF(c.x() + (side / 2 + 2) * math.cos(a), c.y() - (side / 2 + 2) * math.sin(a)))
        if self.value is not None:
            f = frac(self.value)
            hot = self.hot()
            color = theme.colors()["muted"] if self.stale else theme.colors()["bad" if hot else "accent"]
            p.setPen(QPen(QColor(color), 8, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(r.adjusted(8, 8, -8, -8), 225 * 16, int(-240 * f * 16))
            ang = math.radians(225 - 240 * f)
            c = r.center()
            r0, r1 = side / 2 - 34, side / 2 - 14  # a short needle, clear of the readout
            p.setPen(QPen(self.palette().text().color(), 2))
            p.drawLine(QPointF(c.x() + r0 * math.cos(ang), c.y() - r0 * math.sin(ang)),
                       QPointF(c.x() + r1 * math.cos(ang), c.y() - r1 * math.sin(ang)))
        p.setPen(QColor(theme.colors()["muted"]) if self.stale else self.palette().text().color())
        big = QFont(self.font())
        big.setPointSizeF(big.pointSizeF() * 1.6)
        big.setBold(True)
        p.setFont(big)
        txt = "-" if self.value is None else (f"{self.value:.0f}" if abs(self.hi) >= 1000 else f"{self.value:.1f}")
        p.drawText(r.adjusted(0, side * 0.2, 0, 0), Qt.AlignCenter, txt)
        p.setFont(self.font())
        p.drawText(r.adjusted(0, side * 0.55, 0, 0), Qt.AlignCenter, f"{self.name}  {self.unit}")
        if self.stale:
            p.drawText(r.adjusted(0, -side * 0.25, 0, 0), Qt.AlignCenter, f"no data {self.stale:.0f}s")


class SurfaceView(QWidget):
    """A 3D surface of a grid, drawn with QPainter (no OpenGL needed). Drag to rotate; click a point to
    select it (Ctrl+click adds or removes one)."""
    clicked = Signal(int, int, bool)     # (row, col) in this view's own order, additive

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(360)
        self.rows: list[str] = []
        self.cols: list[str] = []
        self.z: list[list[float | None]] = []
        self.yaw, self.pitch = -35.0, 30.0
        self._drag = None
        self._moved = 0.0
        self._proj = None            # the last paint's projection, for picking
        self.selected: set[tuple[int, int]] = set()
        self.zlabel = ""

    def set_data(self, rows: list[str], cols: list[str], z: list[list[float | None]], zlabel: str = ""):
        self.rows, self.cols, self.z, self.zlabel = rows, cols, z, zlabel
        self.update()

    def mousePressEvent(self, e):
        self._drag = e.position()
        self._moved = 0.0

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            d = e.position() - self._drag
            self._drag = e.position()
            self._moved += abs(d.x()) + abs(d.y())
            self.yaw += d.x() * 0.5
            self.pitch = max(5.0, min(85.0, self.pitch + d.y() * 0.5))
            self.update()

    def mouseReleaseEvent(self, e):
        self._drag = None
        if self._moved < 4:          # a click, not a rotate
            hit = self.point_at(e.position())
            if hit:
                self.clicked.emit(hit[0], hit[1], bool(e.modifiers() & Qt.ControlModifier))

    def point_at(self, pos, radius: float = 30.0) -> tuple[int, int] | None:
        """The grid point drawn nearest `pos` (within `radius` px), as (row, col)."""
        if not self._proj:
            return None
        best, hit = radius * radius, None
        for r, row in enumerate(self.z):
            for c, v in enumerate(row):
                if v is None:
                    continue
                q, _ = self._proj(c, r, v)
                d = (q.x() - pos.x()) ** 2 + (q.y() - pos.y()) ** 2
                if d < best:
                    best, hit = d, (r, c)
        return hit

    def set_selected(self, cells: set[tuple[int, int]]):
        self.selected = set(cells)
        self.update()

    def paintEvent(self, _):
        vals = [v for row in self.z for v in row if v is not None]
        if not vals or len(self.z) < 2 or len(self.z[0]) < 2:
            return
        lo, hi = min(vals), max(vals)
        span = (hi - lo) or 1.0
        nr, nc = len(self.z), len(self.z[0])
        cy, sy = math.cos(math.radians(self.yaw)), math.sin(math.radians(self.yaw))
        cp, sp = math.cos(math.radians(self.pitch)), math.sin(math.radians(self.pitch))
        def raw(c: float, r: float, v: float):
            # grid normalised to -1..1 on x (cols) and y (rows), z to 0..0.9
            x = c / (nc - 1) * 2 - 1
            y = r / (nr - 1) * 2 - 1
            z = (v - lo) / span * 0.9
            xr, yr = x * cy - y * sy, x * sy + y * cy
            return xr, z * cp - yr * sp, yr * cp + z * sp

        # fit the whole surface (both z extremes at every corner) inside the widget
        ext = [raw(c, r, v) for c in (0, nc - 1) for r in (0, nr - 1) for v in (lo, hi)]
        x0, x1 = min(e[0] for e in ext), max(e[0] for e in ext)
        y0, y1 = min(e[1] for e in ext), max(e[1] for e in ext)
        m = 70
        scale = min((self.width() - 2 * m) / ((x1 - x0) or 1), (self.height() - 2 * m - 20) / ((y1 - y0) or 1))
        ox = self.width() / 2 - (x0 + x1) / 2 * scale
        oy = 20 + self.height() / 2 + (y0 + y1) / 2 * scale

        def proj(c: float, r: float, v: float):
            xr, up, depth = raw(c, r, v)
            return QPointF(ox + xr * scale, oy - up * scale), depth

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        quads = []
        for r in range(nr - 1):
            for c in range(nc - 1):
                corners = [(c, r), (c + 1, r), (c + 1, r + 1), (c, r + 1)]
                vs = [self.z[rr][cc] for cc, rr in corners]
                if any(v is None for v in vs):
                    continue
                pts = [proj(cc, rr, v) for (cc, rr), v in zip(corners, vs)]
                depth = sum(d for _, d in pts) / 4
                quads.append((depth, [q for q, _ in pts], sum(vs) / 4))
        quads.sort(key=lambda q: -q[0])  # far first
        edge = QPen(QColor(0, 0, 0, 90), 0.6)
        for _, pts, v in quads:
            p.setPen(edge)
            p.setBrush(theme.heat(v, lo, lo + span))
            p.drawPolygon(QPolygonF(pts))
        # axis labels at the grid edges
        p.setPen(self.palette().text().color())
        for c in range(0, nc, max(1, nc // 6)):
            pt, _ = proj(c, -0.08 * (nr - 1), lo)
            p.drawText(pt, self.cols[c])
        for r in range(0, nr, max(1, nr // 6)):
            pt, _ = proj(-0.12 * (nc - 1), r, lo)
            p.drawText(pt, self.rows[r])
        self._proj = proj
        if self.selected:
            p.setPen(QPen(QColor(0, 0, 0), 1.5))
            p.setBrush(QColor(255, 255, 255))
            for r, c in self.selected:
                if r < nr and c < nc and self.z[r][c] is not None:
                    p.drawEllipse(proj(c, r, self.z[r][c])[0], 5, 5)
            p.setPen(self.palette().text().color())
        p.drawText(8, 18, f"{self.zlabel}  {lo:.1f} to {hi:.1f}   (drag to rotate, click to select, "
                   "Ctrl+click for more)")


class HoverCard(QFrame):
    """A frameless, click-through info card that follows the cursor over a view (ticket 51). It never
    takes a mouse event or focus, so it cannot block the grid or the 3D surface under it."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        pal = self.palette()
        self.setStyleSheet(f"background: {pal.color(QPalette.ToolTipBase).name()}; "
                           f"color: {pal.color(QPalette.ToolTipText).name()}; border: 1px solid gray;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        self.title = QLabel()
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)
        self.body = QLabel()
        self.body.setWordWrap(True)
        self.setMaximumWidth(420)        # the UI bar: a width cap; the full text stays in the tooltip
        lay.addWidget(self.title)
        lay.addWidget(self.body)
        self.hide()

    def popup(self, title: str, lines: list[str], anchor: QPoint):
        """Show the card near the global cursor position `anchor`, flipping to stay on screen."""
        self.title.setText(title)
        self.title.setVisible(bool(title))
        text = "\n".join(lines)
        self.body.setText(text)
        self.body.setVisible(bool(lines))
        self.setToolTip((title + "\n" if title else "") + text)      # the full text on hover
        self.adjustSize()
        self._place(anchor)
        self.show()
        self.raise_()

    def _place(self, anchor: QPoint):
        scr = self.screen() or QApplication.primaryScreen()
        avail = scr.availableGeometry() if scr else QRect(0, 0, 1280, 800)
        off = 18
        x, y = anchor.x() + off, anchor.y() + off
        if x + self.width() > avail.right():
            x = anchor.x() - self.width() - off          # flip at the right edge
        if y + self.height() > avail.bottom():
            y = anchor.y() - self.height() - off         # flip at the bottom edge
        self.move(max(avail.left(), min(x, avail.right() - self.width())),
                  max(avail.top(), min(y, avail.bottom() - self.height())))


class GridView(QWidget):
    """A grid shown as a 2D heat map or a 3D surface, with a toggle."""

    def __init__(self, fmt: str = "{:.1f}", zlabel: str = ""):
        super().__init__()
        from PySide6.QtWidgets import QHBoxLayout, QPushButton, QStackedWidget
        self.fmt, self.zlabel = fmt, zlabel
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.b2, self.b3 = QPushButton("2D"), QPushButton("3D")
        for b in (self.b2, self.b3):
            b.setCheckable(True)
            b.setMaximumWidth(60)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.stack = QStackedWidget()
        self.heat = HeatGrid()
        self.surface = SurfaceView()
        self.stack.addWidget(self.heat)
        self.stack.addWidget(self.surface)
        lay.addWidget(self.stack, 1)
        self.b2.clicked.connect(lambda: self.set_mode("2d"))
        self.b3.clicked.connect(lambda: self.set_mode("3d"))
        # one selection for both: the 2D grid holds it, the surface shows it and can change it
        self.surface.clicked.connect(self._surface_clicked)
        self.heat.itemSelectionChanged.connect(self._sync_surface)
        self.set_mode(GridView.mode)
        # the hover card (ticket 51): shows what makes up the hovered cell, refreshes only on cell
        # change, and never takes a click or focus
        self.card = HoverCard(self)
        self.hover_provider = None        # (row, col) -> (title, lines) | None, in heat-map order
        self._hover_cell: tuple[int, int] | None = None
        for w in (self.heat.viewport(), self.surface):
            w.setMouseTracking(True)
            w.installEventFilter(self)

    def eventFilter(self, obj, ev) -> bool:
        t = ev.type()
        if t == QEvent.MouseMove and self.hover_provider is not None:
            cell = self._cell_at(obj, ev.position())
            if cell != self._hover_cell:      # refresh only when the cell under the cursor changes
                self._hover_cell = cell
                self._show_card()
        elif t == QEvent.Leave and self._hover_cell is not None:
            self._hover_cell = None
            self.card.hide()
        return False

    def _cell_at(self, obj, pos) -> tuple[int, int] | None:
        """The grid cell (heat-map order) under the cursor, or None over headers and blank space."""
        if obj is self.heat.viewport():
            idx = self.heat.indexAt(pos.toPoint())
            return (idx.row(), idx.column()) if idx.isValid() else None
        hit = self.surface.point_at(pos)      # the surface is drawn bottom row first
        if hit is None:
            return None
        r, c = hit
        hr = self.heat.rowCount() - 1 - r
        return (hr, c) if 0 <= hr < self.heat.rowCount() and 0 <= c < self.heat.columnCount() else None

    def _show_card(self):
        if self._hover_cell is None:
            self.card.hide()
            return
        got = self.hover_provider(*self._hover_cell) if self.hover_provider else None
        if got is None:       # a gap: a clear no-data line instead of stale content
            self.card.popup("No data for this cell.", [], QCursor.pos())
        else:
            title, lines = got
            self.card.popup(title, list(lines), QCursor.pos())

    def _surface_clicked(self, r: int, c: int, add: bool):
        from PySide6.QtWidgets import QTableWidgetSelectionRange
        hr = self.heat.rowCount() - 1 - r          # the surface is drawn bottom row first
        rng = QTableWidgetSelectionRange(hr, c, hr, c)
        if not add:
            self.heat.clearSelection()
            self.heat.setCurrentCell(hr, c)
        else:
            on = self.heat.item(hr, c) is not None and self.heat.item(hr, c).isSelected()
            self.heat.setRangeSelected(rng, not on)

    def _sync_surface(self):
        n = self.heat.rowCount()
        self.surface.set_selected({(n - 1 - i.row(), i.column()) for i in self.heat.selectedIndexes()})

    mode = "2d"  # remembered across tables for this run

    def set_mode(self, mode: str):
        GridView.mode = mode
        self.stack.setCurrentIndex(1 if mode == "3d" else 0)
        self.b2.setChecked(mode == "2d")
        self.b3.setChecked(mode == "3d")

    def set_grid(self, rows: list[str], cols: list[str], z: list[list[float | None]],
                 tips: dict[tuple[int, int], str] | None = None):
        """rows[0] is drawn at the top of the 2D map; z[r][c]."""
        self._hover_cell = None
        self.card.hide()
        vals = {(r, c): v for r, row in enumerate(z) for c, v in enumerate(row) if v is not None}
        flat = list(vals.values()) or [0.0]
        self.heat.fill(rows, cols, vals, min(flat), max(flat), self.fmt, tips)
        # the surface wants low rows at the front: flip so the 2D top row is at the back
        self.surface.set_data(rows[::-1], cols, z[::-1], self.zlabel)

    def clear(self):
        self._hover_cell = None
        self.card.hide()
        self.heat.clear()
        self.surface.set_data([], [], [])
