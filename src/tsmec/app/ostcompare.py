"""Round 15 widgets: the log hit bar and the Ostrich compare-on-connect dialog."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import theme


class HitBar(QWidget):
    """A strip the length of the replayed log: ticks where a curve point was used, and a range
    you drag across (double-click clears it). Click jumps the replay there."""
    jump = Signal(int)
    range_changed = Signal(object)     # (first, last) row, or None

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(18)
        self.setMaximumHeight(22)
        self.n = 0
        self.hits: list[int] = []
        self.range: tuple[int, int] | None = None
        self._press: int | None = None
        self.setToolTip("Ticks: samples that used the selected curve point. Click to jump there; drag to pick a "
                        "time range; double-click to clear the range.")

    def set_rows(self, n: int):
        self.n, self.hits, self.range = n, [], None
        self.update()

    def set_hits(self, hits: list[int]):
        self.hits = hits
        self.update()

    def _row(self, x: float) -> int:
        return max(0, min(self.n - 1, int(x / max(1, self.width()) * self.n)))

    def set_range(self, r: tuple[int, int] | None):
        self.range = r
        self.update()
        self.range_changed.emit(r)

    def mousePressEvent(self, e):
        if self.n:
            self._press = self._row(e.position().x())
            self._before = self.range

    def mouseMoveEvent(self, e):
        if self._press is not None:
            b = self._row(e.position().x())
            self.range = (min(self._press, b), max(self._press, b))
            self.update()

    def mouseReleaseEvent(self, e):
        if self._press is None:
            return
        b = self._row(e.position().x())
        a, self._press = self._press, None
        if abs(b - a) < max(2, self.n // 200):
            self.range = getattr(self, "_before", None)   # a click, not a drag: keep the range
            self.update()
            self.jump.emit(a)
        else:
            self.set_range((min(a, b), max(a, b)))

    def mouseDoubleClickEvent(self, e):
        self.set_range(None)

    def paintEvent(self, _):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, self.palette().alternateBase())
        if not self.n:
            return
        if self.range:
            a, b = self.range
            c = QColor(theme.colors()["accent"])
            c.setAlpha(70)
            p.fillRect(QRectF(a / self.n * w, 0, max(2, (b - a + 1) / self.n * w), h), c)
        p.setPen(QColor(theme.colors()["warn"]))
        for i in self.hits:
            x = int((i + 0.5) / self.n * w)
            p.drawLine(x, 2, x, h - 2)


class OstrichCompareDialog(QDialog):
    """The Ostrich / One ROM and the open tune differ: per table, keep the tune's values (they are written
    to the device) or take the device's into the tune. Every table starts UNRESOLVED; the commit button is
    disabled until each one is decided, and it names the action. 'Not now' is the default and answers Escape.
    `choices()` -> {table: "upload" | "take"}, empty until every table is resolved."""

    PENDING = "Choose..."
    MAX_SHOWN = 4                       # cell changes spelled out in the row; the tooltip lists them all

    def __init__(self, parent, cal, ost_values: dict, names: list[str], device: str = "Ostrich"):
        super().__init__(parent)
        from ..cal import names as nm
        self.device = device or "Ostrich"
        self.setWindowTitle(f"{self.device} differs from this tune")
        self.resize(760, 460)
        lay = QVBoxLayout(self)
        self.intro = QLabel(f"{len(names)} table(s) on the {self.device} differ from the open tune. Decide each one: "
                            f"keep the tune's values (they are written to the {self.device}) or take the "
                            f"{self.device}'s values into the tune (one undo step). Nothing is sent or changed until "
                            "every table is decided and you confirm. Only do this if the device holds the same "
                            "firmware version.")
        self.intro.setWordWrap(True)
        lay.addWidget(self.intro)
        self.diffs: dict[str, list[tuple[int, float, float]]] = {}
        self.grid = QTableWidget(len(names), 5)
        self.grid.setHorizontalHeaderLabels(["Table", "Name", "Cells", f"Tune -> {self.device}", "Use"])
        self.grid.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.grid.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.grid.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.boxes: dict[str, QComboBox] = {}
        for r, n in enumerate(names):
            t = cal.by_name[n]
            diffs = [(i, d.value, v) for i, (d, v) in enumerate(zip(t.data, ost_values[n])) if d.value != v]
            self.diffs[n] = diffs
            fmt = lambda x: f"{x:g}"
            shown = [f"[{i}] {fmt(a)} -> {fmt(b)}" for i, a, b in diffs[:self.MAX_SHOWN]]
            if len(diffs) > self.MAX_SHOWN:
                shown.append(f"+{len(diffs) - self.MAX_SHOWN} more")
            tip = "\n".join(f"cell {i}: tune {fmt(a)}, {self.device} {fmt(b)}" for i, a, b in diffs)
            for c, text in enumerate((n, nm.display_name(t), str(len(diffs)), "; ".join(shown))):
                it = QTableWidgetItem(text)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                it.setToolTip(tip)
                self.grid.setItem(r, c, it)
            box = QComboBox()
            box.addItem(self.PENDING, None)
            box.addItem(f"Keep tune (write to {self.device})", "upload")
            box.addItem(f"Take {self.device}'s (into tune)", "take")
            box.currentIndexChanged.connect(self._refresh)
            self.grid.setCellWidget(r, 4, box)
            self.boxes[n] = box
        lay.addWidget(self.grid, 1)
        row = QHBoxLayout()
        for text, key in ((f"All: keep tune (write to {self.device})", "upload"),
                          (f"All: take {self.device}'s", "take")):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, k=key: self.set_all(k))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        bb = QDialogButtonBox()
        self.apply_btn = bb.addButton("Apply", QDialogButtonBox.AcceptRole)
        self.not_now = bb.addButton("Not now", QDialogButtonBox.RejectRole)
        self.apply_btn.setAutoDefault(False)
        self.not_now.setAutoDefault(True)
        self.not_now.setDefault(True)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._refresh()

    def _count(self, key: str) -> tuple[int, int]:
        ns = [n for n, b in self.boxes.items() if b.currentData() == key]
        return len(ns), sum(len(self.diffs[n]) for n in ns)

    def unresolved(self) -> list[str]:
        return [n for n, b in self.boxes.items() if b.currentData() is None]

    def totals(self) -> dict[str, tuple[int, int]]:
        """{"upload": (tables, cells), "take": (tables, cells)} over the tables decided so far."""
        return {"upload": self._count("upload"), "take": self._count("take")}

    def _refresh(self, *_):
        left = self.unresolved()
        (ut, uc), (dt, dc) = self._count("upload"), self._count("take")
        self.summary.setText(f"Writes to the {self.device}: {ut} table(s), {uc} cell(s).  Takes from the "
                             f"{self.device}: {dt} table(s), {dc} cell(s).  Undecided: {len(left)}.")
        parts = []
        if ut:
            parts.append(f"Write {ut} table{'s' * (ut != 1)} ({uc} cell{'s' * (uc != 1)}) to {self.device}")
        if dt:
            parts.append(f"{'take' if parts else 'Take'} {dt} table{'s' * (dt != 1)} ({dc} cell{'s' * (dc != 1)}) "
                         "into the tune")
        if left:
            self.apply_btn.setText(f"Decide {len(left)} more table{'s' * (len(left) != 1)}")
        else:
            self.apply_btn.setText(" and ".join(parts))
        self.apply_btn.setEnabled(not left)

    def accept(self):
        if self.unresolved():           # belt and braces: nothing resolved-by-default ever commits
            return
        super().accept()

    def set_all(self, key: str):
        for b in self.boxes.values():
            b.setCurrentIndex(b.findData(key))

    def choices(self) -> dict[str, str]:
        if self.unresolved():
            return {}
        return {n: b.currentData() for n, b in self.boxes.items()}
