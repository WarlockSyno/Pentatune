"""Tools > Drivetrain: gear ratios, final drive and tire size, with the expected rpm-vs-mph line for
each gear drawn over the log so you can see the gear detection is right before using it for boost."""
from __future__ import annotations

import json

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from ..cal import drivetrain as D
from . import theme

KEY = "drivetrain"
GEAR_COLORS = ["#2f80ed", "#27ae60", "#f2994a", "#9b51e0", "#d64545", "#00a3a3"]


def load(settings) -> D.Drivetrain:
    try:
        return D.Drivetrain.from_dict(json.loads(settings.value(KEY, "") or "{}"))
    except (ValueError, TypeError):
        return D.Drivetrain()


def save(settings, dt: D.Drivetrain) -> None:
    settings.setValue(KEY, json.dumps(dt.to_dict()))


def parse_ratios(text: str) -> list[float]:
    return [float(x) for x in text.replace(";", ",").replace(":", ",").split(",") if x.strip()]


class GearPlot(QWidget):
    """rpm (up) against true mph (across): logged samples coloured by detected gear, one line per gear."""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(420, 300)
        self.dt: D.Drivetrain | None = None
        self.rows: list[dict] = []
        self.max_rpm, self.max_mph = 7000.0, 140.0

    def set_data(self, dt: D.Drivetrain | None, rows: list[dict]):
        self.dt, self.rows = dt, rows
        mph = [r["TrueMPH"] for r in rows if "TrueMPH" in r]
        self.max_mph = max([60.0] + [m * 1.1 for m in mph])
        self.max_rpm = max([6500.0] + [r.get("RPM", 0) * 1.05 for r in rows])
        self.update()

    def paintEvent(self, _e):
        c = theme.colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        text = self.palette().windowText().color()
        r = QRectF(48, 10, self.width() - 60, self.height() - 40)
        p.setPen(QPen(QColor(c["grid"]), 1))
        for i in range(0, int(self.max_rpm) + 1, 1000):
            y = r.bottom() - i / self.max_rpm * r.height()
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        for m in range(0, int(self.max_mph) + 1, 20):
            x = r.left() + m / self.max_mph * r.width()
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
        p.setPen(text)
        for i in range(0, int(self.max_rpm) + 1, 1000):
            y = r.bottom() - i / self.max_rpm * r.height()
            p.drawText(QRectF(0, y - 8, 44, 16), Qt.AlignRight | Qt.AlignVCenter, f"{i}")
        for m in range(0, int(self.max_mph) + 1, 20):
            x = r.left() + m / self.max_mph * r.width()
            p.drawText(QRectF(x - 20, r.bottom() + 2, 40, 16), Qt.AlignCenter, f"{m}")
        p.drawText(QRectF(r.left(), r.bottom() + 18, r.width(), 16), Qt.AlignCenter, "mph (corrected for tire size)")

        def pt(mph, rpm):
            return QPointF(r.left() + mph / self.max_mph * r.width(), r.bottom() - rpm / self.max_rpm * r.height())
        p.setPen(Qt.NoPen)
        for row in self.rows:
            if "TrueMPH" not in row or "RPM" not in row:
                continue
            g = row.get("Gear")
            col = QColor(GEAR_COLORS[(g - 1) % len(GEAR_COLORS)] if g else c["muted"])
            col.setAlpha(150 if g else 90)
            p.setBrush(col)
            p.drawEllipse(pt(row["TrueMPH"], row["RPM"]), 2.2, 2.2)
        if self.dt and not self.dt.check():
            for g in range(1, len(self.dt.ratios) + 1):
                p.setPen(QPen(QColor(GEAR_COLORS[(g - 1) % len(GEAR_COLORS)]), 2))
                end = min(self.max_mph, self.dt.mph_at(g, self.max_rpm))
                a, b = pt(0, 0), pt(end, self.dt.rpm_at(g, end))
                p.drawLine(a, b)
                p.drawText(b + QPointF(4, 12), f"{g}")
        if not self.rows:
            p.setPen(text)
            p.drawText(r, Qt.AlignCenter, "Start logging or replay a log to see samples here")


class DrivetrainDialog(QDialog):
    def __init__(self, parent, settings, cal=None, rows: list[dict] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Drivetrain: gears and tire size")
        self.settings, self.cal, self.raw_rows = settings, cal, rows or []
        dt = load(settings)
        self.ratios = QLineEdit(", ".join(f"{r:g}" for r in dt.ratios))
        self.ratios.setPlaceholderText("1st, 2nd, 3rd ... e.g. 2.69, 1.55, 1.00")
        self.final = QDoubleSpinBox()
        self.final.setRange(0, 9.99)
        self.final.setDecimals(3)
        self.final.setValue(dt.final)
        self.tire = QLineEdit(dt.tire)
        self.tire.setPlaceholderText("205/60R15, or diameter in inches")
        self.stock = QLineEdit(dt.stock_tire)
        self.stock.setPlaceholderText("blank = same as now")
        self.slip = QDoubleSpinBox()
        self.slip.setRange(0, 30)
        self.slip.setSuffix(" %")
        self.slip.setValue(dt.slip * 100)
        form = QFormLayout()
        form.addRow("Gear ratios", self.ratios)
        form.addRow("Final drive", self.final)
        form.addRow("Tire on the car", self.tire)
        form.addRow("Tire the ECU assumes (stock)", self.stock)
        form.addRow("Converter slip allowed", self.slip)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Gear", "rpm per mph", "rpm at 60 mph", "Log samples"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.plot = GearPlot()
        left = QVBoxLayout()
        left.addLayout(form)
        left.addWidget(self.table)
        left.addWidget(self.note)
        top = QHBoxLayout()
        top.addLayout(left, 2)
        top.addWidget(self.plot, 3)
        self.write_btn = QPushButton("Write gear bands to the tune")
        self.write_btn.clicked.connect(self._write)
        box = QDialogButtonBox(QDialogButtonBox.Close)
        box.addButton(self.write_btn, QDialogButtonBox.ActionRole)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(box)
        for w in (self.ratios, self.tire, self.stock):
            w.textChanged.connect(self._changed)
        for w in (self.final, self.slip):
            w.valueChanged.connect(self._changed)
        self.written: list[str] = []
        self._changed()

    def drivetrain(self) -> D.Drivetrain | None:
        try:
            ratios = parse_ratios(self.ratios.text())
        except ValueError:
            return None
        return D.Drivetrain(ratios, self.final.value(), self.tire.text().strip(), self.stock.text().strip(),
                            self.slip.value() / 100)

    def _changed(self, *_):
        dt = self.drivetrain()
        problems = ["Gear ratios: numbers separated by commas"] if dt is None else dt.check()
        ok = not problems
        if dt is not None:
            save(self.settings, dt)
        rows = D.annotate(dt, self.raw_rows) if ok else []
        self.plot.set_data(dt if ok else None, rows)
        self.table.setRowCount(len(dt.ratios) if ok else 0)
        if ok:
            n = len([r for r in rows if r.get("TrueMPH", 0) >= D.MIN_MPH])
            for g in range(1, len(dt.ratios) + 1):
                hits = sum(1 for r in rows if r.get("Gear") == g)
                for col, txt in enumerate((f"{g} ({dt.ratios[g - 1]:g})", f"{dt.rpm_per_mph(g):.1f}",
                                           f"{dt.rpm_at(g, 60):.0f}", f"{hits}" if rows else "")):
                    it = QTableWidgetItem(txt)
                    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                    if col == 0:
                        it.setForeground(QColor(GEAR_COLORS[(g - 1) % len(GEAR_COLORS)]))
                    self.table.setItem(g - 1, col, it)
            moving = sum(1 for r in rows if "Gear" in r)
            lines = [f"True speed = ECU speed x {dt.speed_factor:.3f}" + ("" if dt.stock_tire else
                     " (enter the stock tire to correct it)") + "."]
            if n:
                lines.append(f"{moving} of {n} moving samples matched a gear; the rest were shifting, slipping "
                             "or off the lines.")
        else:
            lines = problems
        missing = [t for t in (D.BAND_TABLE, D.SPEED_TABLE) if not (self.cal and t in self.cal.by_name)]
        if len(missing) == 2:
            lines.append("This tune's firmware has no gear tables yet (gear detection and the speed constant "
                         "are still to be added), so nothing is written.")
        self.write_btn.setEnabled(ok and self.cal is not None and len(missing) < 2)
        self.note.setText("\n".join(lines))

    def _write(self):
        dt = self.drivetrain()
        if not dt or dt.check() or not self.cal:
            return
        try:
            self.written, missing = D.write_to_tune(self.cal, dt)
        except ValueError as e:
            self.note.setText(str(e))
            return
        self.note.setText(f"Written: {', '.join(self.written)} (one undo step)."
                          + (f" Not in this tune: {', '.join(missing)}." if missing else ""))
