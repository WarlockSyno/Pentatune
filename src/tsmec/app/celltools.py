"""Table tools bar (smooth, interpolate, scale, Paste Special, ...) and curve overlays.

The bar sits above a table editor's grid. It works on the selected cells, using
`cal.tabletools` (one undo step per action), then asks the editor to refresh.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QTableWidget,
                               QToolButton, QWidget)

from . import theme
from ..cal import curves, fuel, tabletools
from ..cal.model import Kind, Table
from ..cal.parser import CalFile

PASTE_LABELS = {"add": "Add", "subtract": "Subtract", "multiply_pct": "Multiply by %",
                "multiply_pct_half": "Multiply by half %", "average": "Average with", "replace": "Replace"}


class CellTools(QWidget):
    """A compact "Table tools" menu for bulk edits, also on the grid's right-click menu.
    `index` maps the grid selection to tabletools indexes.

    Shortcuts while the grid has focus: + / - nudge by one step, Ctrl+Shift+S smooth,
    Ctrl+I interpolate, Ctrl+Shift+C copy with axis, Ctrl+Shift+V paste special."""

    def __init__(self, cal: CalFile, t: Table, grid: QTableWidget, index: Callable[[], list[int]],
                 done: Callable[[], None]):
        super().__init__()
        self.cal, self.t, self.grid, self.index, self.done = cal, t, grid, index, done
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.actions_: list[QAction | None] = []
        for spec in (
                ("Increase (+1 step)", lambda: self.nudge(1), "Raise the selection by the smallest step", ("+", "=")),
                ("Decrease (-1 step)", lambda: self.nudge(-1), "Lower the selection by the smallest step", ("-",)),
                None,
                ("Smooth", self.smooth, "3-point average over the selection; its ends stay put", ("Ctrl+Shift+S",)),
                ("Interpolate", self.interpolate, "Straight line from the first to the last selected cell", ("Ctrl+I",)),
                ("Scale by %...", self.scale, "Multiply by a percentage", ()),
                ("Add...", self.add, "Add a fixed amount", ()),
                ("Set to...", self.set, "Set every selected cell to one value", ()),
                ("Ramp...", self.ramp, "A change that grows across the selection, e.g. 0 to 8% from the first "
                 "selected cell to the last", ("Ctrl+R",)),
                None,
                ("Lock / unlock", self.lock, "Locked cells (🔒) are skipped by auto tune, these tools, cell maths "
                 "and dragging", ("Ctrl+L",)),
                None,
                ("Copy", lambda: self.copy(False), "Copy the values", ("Ctrl+C",)),
                ("Copy with axis", lambda: self.copy(True), "Copy with breakpoints, e.g. for a spreadsheet",
                 ("Ctrl+Shift+C",)),
                ("Paste special...", self.paste, "Add, subtract, multiply by % or average the clipboard in",
                 ("Ctrl+Shift+V",)),
                None,
                ("Revert to saved", self.reset, "Back to the values in the saved file", ())):
            if spec is None:
                self.actions_.append(None)
                continue
            text, fn, tip, keys = spec
            a = QAction(text, self)
            a.setToolTip(tip)
            a.setStatusTip(tip)
            if keys:
                a.setShortcuts([QKeySequence(k) for k in keys])
                a.setShortcutContext(Qt.WidgetWithChildrenShortcut)
                grid.addAction(a)
            a.triggered.connect(fn)
            self.actions_.append(a)
        menu = QMenu(self)
        self.populate(menu)
        b = QToolButton()
        b.setText("Table tools")
        b.setToolTip("Bulk edits on the selected cells. Also on the right-click menu.")
        b.setPopupMode(QToolButton.InstantPopup)
        b.setMenu(menu)
        theme.menu_button(b)
        lay.addWidget(b)
        for text, steps in (("−", -1), ("+", 1)):
            nb = QToolButton()
            nb.setText(text)
            nb.setToolTip(f"{'Raise' if steps > 0 else 'Lower'} the selection by one step ({'+' if steps > 0 else '-'} key)")
            nb.clicked.connect(lambda _=False, s=steps: self.nudge(s))
            lay.addWidget(nb)
        self.math = QLineEdit()
        self.math.setPlaceholderText("Maths: *1.05  +10  -5%  =12.5  0 to 8%")
        self.math.setToolTip("Type an operation and press Enter to apply it to the selected cells.\n"
                             "*1.05 multiply, /2 divide, +10 / -3 add, +5% / -2% percent, =12.5 or 12.5 set.\n"
                             "0 to 8% ramps a change from the first selected cell (0%) to the last (8%).\n"
                             "You can also type these straight into a cell (F2 or double-click first).")
        self.math.setMinimumWidth(190)
        self.math.setMaximumWidth(240)
        self.math.returnPressed.connect(lambda: self.maths(self.math.text()))
        lay.addWidget(self.math)
        hint = QLabel("Right-click the grid for more")
        hint.setStyleSheet("color: gray")
        lay.addWidget(hint)
        lay.addStretch(1)
        grid.setContextMenuPolicy(Qt.CustomContextMenu)
        grid.customContextMenuRequested.connect(self._context)

    fwd = back = staticmethod(lambda v: v)
    unit = "table units"

    def units(self, fwd: Callable[[float], float], back: Callable[[float], float], label: str) -> None:
        """Typed amounts are in display units (°C, kPa, ...); convert them back for tabletools."""
        self.fwd, self.back, self.unit = fwd, back, label or "table units"

    def populate(self, menu: QMenu) -> None:
        for a in self.actions_:
            if a is None:
                menu.addSeparator()
            else:
                menu.addAction(a)

    def _context(self, pos):
        m = QMenu(self.grid)
        self.populate(m)
        m.exec(self.grid.viewport().mapToGlobal(pos))

    def maths(self, text: str) -> bool:
        r = tabletools.parse_ramp(text)
        if r is not None:
            self._ramp(*r)
            self.math.clear()
            return True
        if tabletools.parse_op(text) is None:
            QMessageBox.information(self, "Cell maths", "Try *1.05, /2, +10, -3, +5%, -2%, =12.5, "
                                                        "or a ramp such as 0 to 8%")
            return False
        self._run(lambda cal, t, idx: tabletools.apply_op(cal, t, idx, text, self.back, self.fwd))
        self.math.clear()
        return True

    def nudge(self, steps: int):
        self._run(tabletools.nudge, steps)

    def _sel(self) -> list[int]:
        idx = self.index()
        if not idx:
            QMessageBox.information(self, "Table tools", "Select some cells first.")
        return idx

    def _run(self, fn, *args):
        idx = self._sel()
        if not idx:
            return
        try:
            fn(self.cal, self.t, idx, *args)
        except ValueError as e:
            QMessageBox.warning(self, "Table tools", str(e))
            return
        self.done()

    def smooth(self):
        self._run(tabletools.smooth)

    def interpolate(self):
        self._run(tabletools.interpolate)

    def scale(self):
        v, ok = QInputDialog.getDouble(self, "Scale", "Change by %:", 0, -90, 500, 2)
        if ok:
            self._run(lambda cal, t, idx: tabletools.scale(cal, t, idx, percent=v))

    def add(self):
        v, ok = QInputDialog.getDouble(self, "Add", f"Add ({self.unit}):", 0, -1e6, 1e6, 3)
        if ok:
            d = self.back(v) - self.back(0)
            self._run(lambda cal, t, idx: tabletools.scale(cal, t, idx, add=d))

    def set(self):
        v, ok = QInputDialog.getDouble(self, "Set", f"Value ({self.unit}):", 0, -1e6, 1e6, 3)
        if ok:
            self._run(tabletools.set_value, self.back(v))

    def ramp(self):
        text, ok = QInputDialog.getText(self, "Ramp", "Change from the first selected cell to the last.\n"
                                        f"Percent (0 to 8%) or an amount in {self.unit} (0 to 1.5):", text="0 to 5%")
        if not ok:
            return
        r = tabletools.parse_ramp(text)
        if r is None:
            QMessageBox.information(self, "Ramp", "Try 0 to 8%, -2% to 3% or 0 to 1.5")
            return
        self._ramp(*r)

    def _ramp(self, a: float, b: float, kind: str):
        if kind == "add":
            a, b = self.back(a) - self.back(0), self.back(b) - self.back(0)
        self._run(lambda cal, t, idx: tabletools.ramp_change(cal, t, idx, a, b, kind))

    def lock(self):
        from ..cal import locks
        idx = self._sel()
        if not idx:
            return
        try:
            locks.toggle(self.cal, self.t.cname, idx)
        except OSError as e:
            QMessageBox.warning(self, "Lock", f"Couldn't save the locks: {e}")
        self.done()

    def copy(self, with_axis: bool):
        idx = self._sel()
        if idx:
            QApplication.clipboard().setText(tabletools.copy_text(self.t, idx, with_axis))

    def paste(self):
        idx = self._sel()
        if not idx:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Paste special")
        f = QFormLayout(dlg)
        mode = QComboBox()
        for k in tabletools.PASTE_MODES:
            mode.addItem(PASTE_LABELS.get(k, k), k)
        mode.setCurrentIndex(tabletools.PASTE_MODES.index("multiply_pct"))
        text = QPlainTextEdit(QApplication.clipboard().text())
        text.setToolTip("One number per selected cell (or one for all). An axis row/column is ignored.")
        f.addRow("Operation", mode)
        f.addRow("Values", text)
        f.addRow(QLabel("Multiply by % takes corrections such as a histogram's fuel %."))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        f.addRow(bb)
        if dlg.exec() != QDialog.Accepted:
            return
        try:
            vals = tabletools.parse_clipboard(text.toPlainText()).values
        except tabletools.NumberRefused as e:
            QMessageBox.warning(self, "Paste special", f"{e}\n\nNothing was pasted.")
            return
        if not vals:
            QMessageBox.warning(self, "Paste special", "No numbers found.")
            return
        self._run(tabletools.paste_special, vals, mode.currentData())

    def reset(self):
        if not self.cal.path or not self.cal.path.exists():
            QMessageBox.information(self, "Reset", "This tune hasn't been saved yet.")
            return
        saved = CalFile.load(self.cal.path)
        self._run(tabletools.reset, saved)


def is_maths(text: str) -> bool:
    """Typed into a cell, these apply to the whole selection; a plain number only sets that cell."""
    s = text.strip()
    return bool(s) and (s[0] in "*/+=" or s.endswith("%")) and tabletools.parse_op(s) is not None


def selected_rows(grid: QTableWidget) -> list[int]:
    return sorted({i.row() for i in grid.selectedIndexes()})


def selected_cells(grid: QTableWidget, cols: int) -> list[int]:
    return sorted({i.row() * cols + i.column() for i in grid.selectedIndexes()})


# ---------- overlays on curve plots ----------
def _eng_points(t: Table) -> list[tuple[float, float]]:
    ymax = 0xFFFF if t.kind == Kind.WCURVE else 0xFF
    xa, ya = t.xaxis, t.yaxis
    return [(xa.to_eng(x) if xa else x, ya.to_eng(y, ymax) if ya else y) for x, y in curves.points(t)]


def overlay_options(cal: CalFile, t: Table) -> list[tuple[str, Callable[[], list[tuple[float, float]]]]]:
    """What can be drawn behind this curve: the saved file's version, the
    pulsewidth that hits the target AFR (fuel tables), or another curve with the
    same axes (MP Tuner's "Set As Overlay Table")."""
    out: list[tuple[str, Callable]] = []
    if cal.path and cal.path.exists():
        def saved():
            s = CalFile.load(cal.path)
            return _eng_points(s.by_name[t.cname]) if t.cname in s.by_name else []
        out.append(("Saved version", saved))
    which = {v: k for k, v in fuel.TABLES.items()}.get(t.cname)
    if which and t.kind == Kind.WCURVE and t.yaxis:
        def target():
            eng = fuel.Engine.from_cal(cal)
            tgt = fuel.targets(cal, which)
            pts = []
            for x, _y in curves.points(t):
                m = fuel.point_map_abs(t, x)
                raw = eng.pw_us(m, fuel.afr_at(tgt, m)) / fuel.PW_FACTOR
                pts.append((t.xaxis.to_eng(x), t.yaxis.to_eng(max(0, min(0xFFFF, round(raw))), 0xFFFF)))
            return pts
        try:
            fuel.Engine.from_cal(cal)
            out.append(("Fuel for target AFR", target))
        except ValueError:
            pass
    if t.xaxis and t.yaxis:
        for o in cal.tables:
            if (o is not t and o.kind in (Kind.CURVE, Kind.WCURVE) and o.xaxis and o.yaxis
                    and o.xaxis.unit == t.xaxis.unit and o.yaxis.unit == t.yaxis.unit):
                out.append((f"Table {o.cname}", lambda o=o: _eng_points(o)))
    return out
