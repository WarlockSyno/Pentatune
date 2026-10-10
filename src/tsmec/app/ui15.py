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
    """On connect, when the Ostrich and the tune differ: per table, keep the tune's values (upload them)
    or take the Ostrich's. `choices()` -> {table: "upload" | "take"}."""

    def __init__(self, parent, cal, ost_values: dict, names: list[str]):
        super().__init__(parent)
        from ..cal import names as nm
        self.setWindowTitle("Ostrich differs from this tune")
        self.resize(640, 420)
        lay = QVBoxLayout(self)
        intro = QLabel(f"{len(names)} table(s) on the Ostrich differ from the open tune. For each one, keep the "
                       "tune's values (they are sent to the Ostrich) or take the Ostrich's values into the tune "
                       "(one undo step). Only do this if the Ostrich holds the same firmware version.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.grid = QTableWidget(len(names), 4)
        self.grid.setHorizontalHeaderLabels(["Table", "Name", "Cells", "Use"])
        self.grid.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.grid.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.boxes: dict[str, QComboBox] = {}
        for r, n in enumerate(names):
            t = cal.by_name[n]
            diff = sum(1 for d, v in zip(t.data, ost_values[n]) if d.value != v)
            for c, text in enumerate((n, nm.display_name(t), str(diff))):
                it = QTableWidgetItem(text)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.grid.setItem(r, c, it)
            box = QComboBox()
            box.addItem("Keep tune (upload)", "upload")
            box.addItem("Take Ostrich's", "take")
            self.grid.setCellWidget(r, 3, box)
            self.boxes[n] = box
        lay.addWidget(self.grid, 1)
        row = QHBoxLayout()
        for text, key in (("All: keep tune", "upload"), ("All: take Ostrich's", "take")):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, k=key: self.set_all(k))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        bb = QDialogButtonBox()
        bb.addButton("Apply", QDialogButtonBox.AcceptRole)
        bb.addButton("Not now", QDialogButtonBox.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def set_all(self, key: str):
        for b in self.boxes.values():
            b.setCurrentIndex(b.findData(key))

    def choices(self) -> dict[str, str]:
        return {n: b.currentData() for n, b in self.boxes.items()}
