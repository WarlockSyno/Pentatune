"""Computed views in the Tune tab: a grid worked out from several tables, and
the editor for the tune's own views.yaml."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSplitter,
                               QVBoxLayout, QWidget)

from ..cal import tabletools
from ..fsutil import atomic_write
from ..cal import viewedit as VE
from ..cal import views as V
from .widgets import GridView, HeatGrid

TEMPLATE = """# Your own computed views for this tune. Each view is a grid worked out from the tables.
# Expressions: x, y, TABLE[expr] (a curve at a point), TABLE (a single value),
# + - * /, < > <= >= == !=, min(), max(), clamp(v, lo, hi), abs(), if(cond, a, b).
#
# - id: my_timing
#   name: Timing at 3000 rpm by boost
#   group: Spark
#   x: {label: RPM, min: 1000, max: 6000, interval: 500, unit: rpm}
#   y: {label: Boost, min: -10, max: 20, interval: 2, unit: psi}
#   expression: GOVNER[x] + WOTMAP[y]
#   unit: deg
"""


def format_hover(cell, contributions) -> tuple[str, list[str]]:
    """The hover card's text (ticket 51), pure: cell = (axis coordinates, final value) and
    contributions = (source table reference, the value it supplies, note or None) per contributing
    table. Returns (title, lines)."""
    coords, value = cell
    lines = [value]
    for name, val, note in contributions:
        lines.append(f"{name} = {val}" + (f" — {note}" if note else ""))
    return coords, lines


class ViewEditor(QWidget):
    """Shows one computed view. Hover a cell for the table values that made it. Select cells and
    type cell maths to change the view: the change goes back into its curves after a preview."""
    jump = Signal(str)
    applied = Signal()      # curves changed from the view (one undo step)
    edit_requested = Signal()   # the header's "edit my views" link (ticket 53)

    def __init__(self, cal, view: V.View, ev: V.Evaluator):
        super().__init__()
        self.cal, self.view, self.ev = cal, view, ev
        self.dialog: ViewEditDialog | None = None
        lay = QVBoxLayout(self)
        head = QLabel(f"<b>{view.name}</b> &nbsp; computed view ({view.source}) &nbsp;·&nbsp; "
                      '<a href="editviews">edit my views</a>')
        head.linkActivated.connect(self._link)
        lay.addWidget(head)
        f = QLabel(view.expression)
        f.setFont(QFont("monospace"))
        f.setWordWrap(True)
        f.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(f)
        links = " · ".join(f'<a href="{n}">{n}</a>' for n in view.sources)
        src = QLabel(f"From: {links}" + (f"<br><i>{view.note}</i>" if view.note else ""))
        src.setWordWrap(True)
        src.linkActivated.connect(self.jump.emit)
        lay.addWidget(src)
        self.grid = GridView("{:.1f}", f"{view.name} ({view.unit})")
        self.grid.setMinimumHeight(520)
        lay.addWidget(self.grid, 1)
        bad = ev.check(view)
        if bad:
            lay.addWidget(QLabel("Can't compute this view for this tune:\n" + "\n".join(bad)))
            return
        if VE.editable_tables(cal, view):
            row = QHBoxLayout()
            row.addWidget(QLabel("Change the selected cells:"))
            self.op = QLineEdit(placeholderText="+2, -1.5, *1.05, +3%, =12")
            self.op.setMaximumWidth(200)
            self.op.returnPressed.connect(self.preview)
            row.addWidget(self.op)
            b = QPushButton("Preview...")
            b.setToolTip("Works out which curve points to move and shows every cell that would change; "
                         "nothing changes until you apply it")
            b.clicked.connect(self._preview_clicked)
            row.addWidget(b)
            self.msg = QLabel("")
            self.msg.setStyleSheet("color: gray")
            row.addWidget(self.msg, 1)
            lay.insertLayout(lay.count() - 1, row)
        xs, ys = view.x.values, view.y.values[::-1]
        self._xs, self._ys = xs, ys
        z, tips = [], {}
        for r, y in enumerate(ys):
            row = []
            for c, x in enumerate(xs):
                v, parts = ev.cell(view, x, y, breakdown=True)
                row.append(v)
                tips[(r, c)] = (f"{view.x.label} {x:g} {view.x.unit}, {view.y.label} {y:g} {view.y.unit}: "
                                f"{v:.2f} {view.unit}\n" + "\n".join(f"  {k} = {p:.2f}" for k, p in parts.items()))
            z.append(row)
        self.grid.set_grid([f"{y:g} {view.y.unit}" for y in ys], [f"{x:g}" for x in xs], z, tips)
        self.z = z
        self.grid.hover_provider = self._hover_card

    def _link(self, href):
        """The header link opens the views editor; the source-table links jump in the tree."""
        if href == "editviews":
            self.edit_requested.emit()
        else:
            self.jump.emit(href)

    def _hover_card(self, r, c):
        """(title, lines) for the hover card at cell (r, c); None over a gap (ticket 51)."""
        if not (0 <= r < len(self.z) and 0 <= c < len(self.z[0])) or self.z[r][c] is None:
            return None
        x, y = self._xs[c], self._ys[r]
        v, parts, notes = self.ev.cell_notes(self.view, x, y)
        coords = f"{self.view.x.label} {x:g} {self.view.x.unit} · {self.view.y.label} {y:g} {self.view.y.unit}"
        title, lines = format_hover((coords, f"{v:.2f} {self.view.unit}".strip()),
                                    [(k, f"{p:.2f}", None) for k, p in sorted(parts.items())])
        return title, lines + notes

    def _preview_clicked(self):
        self.preview()    # a bound slot: clicked(bool) would otherwise arrive as `cells`

    def selected_cells(self) -> list[tuple[int, int]]:
        return sorted({(i.row(), i.column()) for i in self.grid.heat.selectedIndexes()})

    def preview(self, cells: list[tuple[int, int]] | None = None, text: str | None = None, show: bool = True):
        """Solve the edit and open the preview (tests pass show=False and read self.dialog)."""
        cells = cells if cells is not None else self.selected_cells()
        text = text if text is not None else self.op.text()
        if not cells:
            self.msg.setText("Select one or more cells first.")
            return None
        op = tabletools.parse_op(text)
        if op is None:
            self.msg.setText("Type cell maths: +2, -1.5, *1.05, +3% or =12")
            return None
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            req = VE.requests_from_op(self.z, cells, op)
            opts = VE.options(self.cal, self.view, req)
        finally:
            QApplication.restoreOverrideCursor()
        if not opts:
            self.msg.setText("None of the curves behind these cells can move them (limited or clamped there).")
            return None
        self.msg.setText("")
        self.dialog = ViewEditDialog(self, self.cal, self.view, opts, text)
        self.dialog.applied.connect(self.applied.emit)
        if show:
            self.dialog.open()
        return self.dialog


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


class ViewEditDialog(QDialog):
    """The ways an edit on a view can go into its curves, best first, each with the change in every cell."""
    applied = Signal()

    def __init__(self, parent, cal, view: V.View, opts: list[VE.Option], text: str):
        super().__init__(parent)
        self.cal, self.view, self.opts = cal, view, opts
        self.setWindowTitle(f"Change {view.name}")
        self.resize(1100, 680)
        lay = QVBoxLayout(self)
        n = len(opts[0].result.requested)
        head = QLabel(f"<b>{text}</b> on {n} cell{'s' if n != 1 else ''}. The view has more cells than its curves "
                      "have points, so a change can't stay in one cell: pick which table takes it. The grid shows "
                      "how much every cell would change; the edited cells are bold and underlined.")
        head.setWordWrap(True)
        lay.addWidget(head)
        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(QLabel("Ways to do it (best first)"))
        self.list = QListWidget()
        for o in opts:
            r = o.result
            it = QListWidgetItem(f"{o.label}\n   {self._hit(o)}, {len(r.collateral())} other cells change, "
                                 f"{len(r.changes)} point{'s' if len(r.changes) != 1 else ''}")
            self.list.addItem(it)
        self.list.currentRowChanged.connect(self.show_option)
        ll.addWidget(self.list, 1)
        ll.addWidget(QLabel("Curve points that change"))
        self.points = QListWidget()
        ll.addWidget(self.points, 1)
        self.notes = QLabel("")
        self.notes.setWordWrap(True)
        ll.addWidget(self.notes)
        split.addWidget(left)
        self.grid = HeatGrid()
        split.addWidget(self.grid)
        split.setSizes([360, 740])
        lay.addWidget(split, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Apply | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Apply).setText("Apply (one undo step)")
        bb.button(QDialogButtonBox.Apply).clicked.connect(self.apply)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.list.setCurrentRow(0)

    def _hit(self, o: VE.Option) -> str:
        u = self.view.unit
        return "hits it exactly" if o.miss < 0.005 else f"within {_fmt(o.miss)} {u}"

    @property
    def current(self) -> VE.Option:
        return self.opts[max(0, self.list.currentRow())]

    def show_option(self, i: int):
        if i < 0:
            return
        o = self.opts[i]
        r = o.result
        xs, ys = self.view.x.values, self.view.y.values[::-1]
        diff, tips = {}, {}
        for rr, row in enumerate(r.after):
            for cc, v in enumerate(row):
                d = v - r.before[rr][cc]
                if abs(d) > VE.MOVED or (rr, cc) in r.requested:
                    diff[(rr, cc)] = d
                    tip = f"{self.view.x.label} {xs[cc]:g}, {self.view.y.label} {ys[rr]:g}: " \
                          f"{_fmt(r.before[rr][cc])} -> {_fmt(v)} {self.view.unit}"
                    if (rr, cc) in r.requested:
                        tip = "EDITED. Asked for " + _fmt(r.requested[(rr, cc)]) + ".\n" + tip
                    tips[(rr, cc)] = tip
        span = max((abs(d) for d in diff.values()), default=1.0) or 1.0
        self.grid.fill([f"{y:g}" for y in ys], [f"{x:g}" for x in xs], diff, -span, span, "{:+.1f}", tips)
        for (rr, cc) in r.requested:
            it = self.grid.item(rr, cc)
            if it:
                f = it.font()
                f.setBold(True)
                f.setUnderline(True)
                it.setFont(f)
        self.points.clear()
        for ch in r.changes:
            t = self.cal.by_name[ch.table]
            self.points.addItem(f"{ch.table} at {_fmt(ch.x)} {t.xaxis.unit}: {_fmt(ch.old)} -> {_fmt(ch.new)} "
                                f"{t.yaxis.unit}")
        self.notes.setText("\n".join(r.notes))

    def apply(self):
        VE.apply(self.cal, self.current.result)
        self.applied.emit()
        self.accept()


class ViewsFileDialog(QDialog):
    """Edit views.yaml next to the tune, checked before it is saved."""

    def __init__(self, parent, cal):
        super().__init__(parent)
        self.cal = cal
        self.path = V.views_file(cal)
        self.setWindowTitle(f"Computed views: {self.path.name}")
        self.resize(760, 560)
        lay = QVBoxLayout(self)
        self.notice = QLabel(f"Saved next to your tune as <b>{self.path.name}</b> — your views travel with "
                             "the tune (copies and backups of the tune folder carry them). Built-in views "
                             "are always shown too.")
        self.notice.setWordWrap(True)
        self.notice.setToolTip(str(self.path))      # the full path on hover
        lay.addWidget(self.notice)
        self.text = QPlainTextEdit()
        self.text.setFont(QFont("monospace"))
        self.text.setPlainText(self.path.read_text(encoding="utf-8") if self.path.exists() else TEMPLATE)
        lay.addWidget(self.text, 1)
        self.msg = QLabel("")
        self.msg.setWordWrap(True)
        lay.addWidget(self.msg)
        row = QHBoxLayout()
        check = QPushButton("Check")
        check.clicked.connect(self.check)
        row.addWidget(check)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)

    def check(self) -> bool:
        try:
            vs = V.parse_views(self.text.toPlainText(), self.path.name)
        except Exception as e:
            self.msg.setText(f"⛔ {e}")
            return False
        ev = V.Evaluator(self.cal)
        problems = [f"{v.name}: {p}" for v in vs for p in ev.check(v)]
        self.msg.setText("⚠ " + "; ".join(problems) if problems else f"✓ {len(vs)} view(s) OK")
        return True

    def save(self):
        if not self.check():
            QMessageBox.warning(self, "Computed views", "Fix the error first; nothing was saved.")
            return
        atomic_write(self.path, self.text.toPlainText())
        self.accept()
