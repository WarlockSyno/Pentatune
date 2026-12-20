"""Side panels and dialogs for the newer tools: safety watchdog, wastegate and
knock tuning from logs, the virtual dyno, tune history, Ostrich banks and the
serial wideband."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QSettings, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from ..analysis import dyno
from ..cal import history
from ..cal.parser import CalFile
from ..hw import commands as HW
from ..hw.service import HardwareService
from ..logger.watchdog import Limits, Watchdog


def _settings() -> QSettings:
    from .settings import open_settings     # TSMEC_SETTINGS (.ini, tests) or Pentatune/Pentatune
    return open_settings()


def _elide(text: str, w: QWidget, width: int, mode=Qt.ElideRight) -> str:
    """One line of text cut to `width` px, for dialogs that cap variable text instead of growing."""
    return w.fontMetrics().elidedText(text, mode, width)


def _fill(table: QTableWidget, rows: list[tuple], dim: list[bool] | None = None, hot: list[int] | None = None):
    table.setRowCount(len(rows))
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            it = QTableWidgetItem(v)
            if dim and dim[i]:
                it.setForeground(QBrush(QColor("#999")))
            elif hot and j in hot:
                it.setForeground(QBrush(QColor("#d64545")))
            table.setItem(i, j, it)


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
    t.setEditTriggers(QTableWidget.NoEditTriggers)
    return t


# ---------------------------------------------------------------- watchdog

class WatchdogPanel(QWidget):
    """Live alarms for overboost, lean under boost, knock, coolant and injector duty."""
    alarm = Signal(object)      # Alarm
    panic = Signal(str)         # reason

    FIELDS = (("overboost_psi", "Overboost above", "psi", 0, 45, 1),
              ("lean_afr", "Lean: AFR above", "", 10, 18, 1),
              ("lean_above_psi", "... with boost above", "psi", 0, 40, 1),
              ("knock_deg", "Knock retard at or above", "°", 0.5, 20, 1),
              ("coolant_f", "Coolant at or above", "°F", 150, 280, 0),
              ("idc_pct", "Injector duty at or above", "%", 50, 120, 0))

    def __init__(self):
        super().__init__()
        self.dog = Watchdog()
        lay = QVBoxLayout(self)
        self.on = QCheckBox("Watch live data")
        self.on.setChecked(True)
        lay.addWidget(self.on)
        form = QFormLayout()
        self.spins = {}
        for key, label, unit, lo, hi, dec in self.FIELDS:
            sp = QDoubleSpinBox()
            sp.setRange(lo, hi)
            sp.setDecimals(dec)
            sp.setSuffix(f" {unit}" if unit else "")
            sp.valueChanged.connect(self._limits)
            form.addRow(label, sp)
            self.spins[key] = sp
        self.beep = QCheckBox("Beep on alarm")
        self.beep.setChecked(True)
        self.auto_panic = QCheckBox("Switch the Ostrich to the safe bank on overboost, lean or knock")
        self.auto_panic.setToolTip("Needs an Ostrich with a safe tune in its safe bank (Ostrich > Banks).")
        form.addRow(self.beep)
        form.addRow(self.auto_panic)
        lay.addLayout(form)
        self.from_tune = QLabel("")
        self.from_tune.setWordWrap(True)
        lay.addWidget(self.from_tune)
        self.list = QListWidget()
        lay.addWidget(self.list, 1)
        clear = QPushButton("Clear alarms")
        clear.clicked.connect(self.list.clear)
        lay.addWidget(clear)
        self._show(Limits())

    def _show(self, lim: Limits):
        for key, sp in self.spins.items():
            sp.blockSignals(True)
            sp.setValue(getattr(lim, key))
            sp.blockSignals(False)
        self._limits()

    def _limits(self, *_):
        lim = self.dog.limits
        for key, sp in self.spins.items():
            setattr(lim, key, sp.value())

    def set_cal(self, cal: CalFile | None):
        lim = Limits.from_cal(cal) if cal else Limits()
        self.from_tune.setText(f"Overboost limit taken from the tune's overboost cut (MPSHFT {lim.overboost_psi:.1f} psi)."
                               if cal and "MPSHFT" in cal.by_name and cal.raw("MPSHFT") != 0xFF else "")
        self._show(lim)

    def feed(self, sample: dict, t: float) -> list:
        if not self.on.isChecked():
            return []
        out = self.dog.check(sample, t)
        for a in out:
            it = QListWidgetItem(f"{t:7.1f}s  {a.message}")
            it.setForeground(QBrush(QColor("#d64545")))
            self.list.insertItem(0, it)
            if self.beep.isChecked():
                QApplication.beep()
            self.alarm.emit(a)
            if self.auto_panic.isChecked() and a.kind in ("overboost", "lean", "knock"):
                self.panic.emit(a.message)
        return out


# ---------------------------------------------------------------- log tuners

class _LogTuner(QWidget):
    """Shared shape: collect live or from a replayed log, show a table, apply in one undo step."""
    applied = Signal()
    HEAD: list[str] = []
    before_apply = None     # the main window keeps a restore point first; False stops the apply

    def __init__(self):
        super().__init__()
        self.tool = None
        self.cal = None
        lay = QVBoxLayout(self)
        self.top = QHBoxLayout()
        lay.addLayout(self.top)
        self.collect = QCheckBox("Collect from live logging")
        self.collect.setChecked(True)
        lay.addWidget(self.collect)
        row = QHBoxLayout()
        self.run_log = QPushButton("Run replayed log")
        self.run_log.setEnabled(False)
        self.apply_btn = QPushButton("Apply to tune")
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self.apply)
        reset = QPushButton("Reset")
        reset.clicked.connect(self.reset)
        for b in (self.run_log, self.apply_btn, reset):
            row.addWidget(b)
        lay.addLayout(row)
        self.status = QLabel("Open a calibration first.")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.needs = QLabel("")
        self.needs.setWordWrap(True)
        lay.addWidget(self.needs)
        self.table = _table(self.HEAD)
        lay.addWidget(self.table, 1)
        self._n = 0

    def make(self, cal):  # pragma: no cover - overridden
        raise NotImplementedError

    def needs_text(self) -> str:
        """The channels and conditions a sample must meet, shown before any data arrives."""
        return ""

    def set_cal(self, cal):
        self.cal = cal
        self.reset()

    def reset(self):
        self.apply_btn.setEnabled(False)
        self.apply_btn.setToolTip("")
        self.needs.setText(self.needs_text())
        try:
            self.tool = self.make(self.cal) if self.cal else None
        except (KeyError, IndexError) as e:
            self.tool = None
            why = f"Not available for this calibration (no {e} table)."
            self.status.setText(why)
            self.apply_btn.setToolTip(f"Disabled: {why}")
            return
        self.refresh()

    def feed(self, row: dict, live: bool = True):
        if self.tool and (self.collect.isChecked() or not live):
            self.tool.feed(row)
            self._n += 1
            if live and self._n % 20 == 0:
                self.refresh()

    def apply(self):
        if not self.tool:
            return
        if self.before_apply and not self.before_apply():
            return      # no restore point, and the user chose not to go on without one
        n = self.tool.apply()
        self.refresh()
        if n:
            self.applied.emit()
            self.status.setText(f"Changed {n} point(s) as one undo step. Log again and repeat.")


class BoostPanel(_LogTuner):
    HEAD = ["Target boost", "Samples", "Short by", "Duty now", "Change"]

    def __init__(self):
        super().__init__()
        self.which = QComboBox()
        self.which.addItem("Turbo 1 (DCWOT)", "DCWOT")
        self.which.addItem("Turbo 2 (T2DCWOT)", "T2DCWOT")
        self.which.currentIndexChanged.connect(lambda _: self.reset())
        self.top.addWidget(QLabel("Duty table"))
        self.top.addWidget(self.which)
        self.top.addStretch(1)

    def make(self, cal):
        from ..cal.boost import WastegateTune
        return WastegateTune(cal, self.which.currentData())

    def needs_text(self) -> str:
        return (f"Needs the {self.which.currentData()} duty table and a log with MAP, BSTT, TPSV and RPM; "
                "samples count only at full throttle above 3000 rpm — samples skip as not at full throttle, "
                "below spool rpm, or throttle just opened before then.")

    def refresh(self):
        wg = self.tool
        if not wg:
            return
        why = ", ".join(f"{k} {v}" for k, v in sorted(wg.skipped.items(), key=lambda kv: -kv[1])[:2])
        more = "more duty" if wg.direction > 0 else "less duty"
        self.status.setText(f"{wg.used} of {wg.seen} samples used" + (f" (skipped: {why})" if why else "") +
                            f". Full throttle above {wg.min_rpm:.0f} rpm only. In this table {more} means more "
                            f"boost (read from its shape). {wg.gain:g}% per psi, at most ±{wg.max_step:g}% per Apply.")
        rows, dim = [], []
        for p in wg.points:
            if not p.samples:
                continue
            c = wg.change(p)
            rows.append((f"{p.target_psi:.1f} psi", str(p.samples), f"{p.error:+.1f} psi", f"{p.duty:.1f}%",
                         f"{c:+.1f}%" if c else "—"))
            dim.append(p.samples < wg.min_samples)
        _fill(self.table, rows, dim, [4])
        self.apply_btn.setEnabled(bool(wg.ready()))


class KnockPanel(_LogTuner):
    HEAD = ["Table, MAP", "Knock events", "Worst", "At rpm", "Advance now", "Pull"]

    def make(self, cal):
        from ..cal.knock import KnockAdvisor
        return KnockAdvisor(cal)

    def needs_text(self) -> str:
        return ("Needs the WOTMAP and HOTMAP spark tables and a log with knock retard (RT1-RT4), MAP and TPSV; "
                "a point needs 2+ knock events before Apply has anything to pull.")

    def refresh(self):
        k = self.tool
        if not k:
            return
        sugg = k.suggestions()
        self.status.setText(f"{k.knocks} knock sample(s) in {k.seen}. A point needs {k.min_events}+ events; the pull "
                            f"is the worst retard + {k.margin:g}°, at most {k.max_step:g}° per Apply. Find the cause "
                            "too (fuel, boost, plugs): pulling timing treats the symptom.")
        rows = []
        for p in sugg:
            rows.append((f"{p.table} {p.map_psi:+.1f} psi", str(p.events), f"{p.worst:.1f}°",
                         f"{p.rpm_at_worst:.0f}", f"{p.advance:.1f}°", f"-{p.retard:.1f}°"))
        _fill(self.table, rows, hot=[5])
        self.apply_btn.setEnabled(bool(sugg))


# ---------------------------------------------------------------- dyno

class DynoPlot(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(260)
        self.points: list[dyno.DynoPoint] = []

    def set_points(self, pts):
        self.points = sorted(pts, key=lambda p: p.rpm)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), self.palette().base())
        if len(self.points) < 2:
            p.drawText(self.rect(), Qt.AlignCenter, "Pick a full-throttle pull")
            return
        m = 40
        w, h = self.width() - 2 * m, self.height() - 2 * m
        r0, r1 = self.points[0].rpm, self.points[-1].rpm
        top = max(max(q.hp for q in self.points), max(q.tq for q in self.points)) * 1.1 or 1
        X = lambda r: m + (r - r0) / ((r1 - r0) or 1) * w
        Y = lambda v: m + h - v / top * h
        p.setPen(QPen(self.palette().mid().color(), 1))
        p.drawRect(m, m, w, h)
        for name, color, get in (("hp", "#d64545", lambda q: q.hp), ("lb-ft", "#2f80ed", lambda q: q.tq)):
            p.setPen(QPen(QColor(color), 2))
            p.drawPolyline(QPolygonF([QPointF(X(q.rpm), Y(get(q))) for q in self.points]))
        p.setPen(self.palette().text().color())
        p.drawText(m, m - 8, f"{top:.0f}")
        p.drawText(m, self.height() - 10, f"{r0:.0f} rpm")
        p.drawText(m + w - 60, self.height() - 10, f"{r1:.0f} rpm")
        p.setPen(QColor("#d64545"))
        p.drawText(m + w - 120, m - 8, "hp")
        p.setPen(QColor("#2f80ed"))
        p.drawText(m + w - 80, m - 8, "lb-ft")


class DynoView(QWidget):
    """Wheel power from acceleration, per full-throttle pull, plus peak injector duty."""

    def __init__(self):
        super().__init__()
        self.rows: list[dict] = []
        s = _settings()
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.weight = QDoubleSpinBox()
        self.weight.setRange(1000, 8000)
        self.weight.setSuffix(" lb")
        self.weight.setValue(float(s.value("dyno_weight", 3000)))
        self.cda = QDoubleSpinBox()
        self.cda.setRange(0, 3)
        self.cda.setDecimals(2)
        self.cda.setSuffix(" m²")
        self.cda.setValue(float(s.value("dyno_cda", 0.65)))
        self.rate = QDoubleSpinBox()
        self.rate.setRange(1, 200)
        self.rate.setSuffix(" Hz")
        self.rate.setValue(20)
        self.rate.setToolTip("Sample rate, used only when the log has no time column")
        self.pull = QComboBox()
        for w in (QLabel("Weight with driver"), self.weight, QLabel("Drag area (CdA)"), self.cda,
                  QLabel("Log rate"), self.rate, QLabel("Pull"), self.pull):
            row.addWidget(w)
        row.addStretch(1)
        lay.addLayout(row)
        for w in (self.weight, self.cda, self.rate):
            w.valueChanged.connect(self._run)
        self.pull.currentIndexChanged.connect(self._run)
        self.plot = DynoPlot()
        lay.addWidget(self.plot, 1)
        self.text = QLabel("")
        self.text.setWordWrap(True)
        lay.addWidget(self.text)

    def set_rows(self, rows: list[dict]):
        self.rows = rows
        self.pulls = dyno.pulls(rows)
        self.pull.blockSignals(True)
        self.pull.clear()
        for i, (a, b) in enumerate(self.pulls):
            r = [x["RPM"] for x in rows[a:b]]
            self.pull.addItem(f"{i + 1}: {min(r):.0f}-{max(r):.0f} rpm", (a, b))
        self.pull.blockSignals(False)
        self._run()

    def _times(self, a: int, b: int) -> list[float]:
        if all("t" in r for r in self.rows[a:b]):
            return [r["t"] for r in self.rows[a:b]]
        return [i / self.rate.value() for i in range(b - a)]

    def _run(self, *_):
        s = _settings()
        s.setValue("dyno_weight", self.weight.value())
        s.setValue("dyno_cda", self.cda.value())
        idc = dyno.peak_duty(self.rows)
        idc_txt = f"Peak injector duty {idc[0]:.0f}% at {idc[1]:.0f} rpm (batch fire, from InjPW). " if idc else ""
        if not self.pulls:
            self.plot.set_points([])
            self.text.setText(idc_txt + "No full-throttle pull with VEHSPD and RPM in this log.")
            return
        a, b = self.pull.currentData()
        pts = dyno.run(self.rows[a:b], self._times(a, b), dyno.Car(self.weight.value(), self.cda.value()))
        self.plot.set_points(pts)
        hp, tq = dyno.peak(pts)
        peaks = f"Peak {hp.hp:.0f} whp at {hp.rpm:.0f} rpm, {tq.tq:.0f} lb-ft at {tq.rpm:.0f} rpm. " if hp else ""
        self.text.setText(peaks + idc_txt + "An estimate from vehicle speed: compare runs on the same road and gear, "
                          "don't read it as a dyno sheet.")


# ---------------------------------------------------------------- history

class HistoryDialog(QDialog):
    """Snapshots taken on every save: compare with the open tune, or restore one."""
    restored = Signal()
    compare = Signal(object)    # CalFile

    def __init__(self, parent, cal: CalFile):
        super().__init__(parent)
        self.cal = cal
        self.setWindowTitle(f"History of {cal.path.name}")
        self.resize(560, 420)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"A snapshot is kept every time you save, and automatically before or after big steps "
                             f"(Ostrich writes, builds, auto tune). In {history.folder(cal.path).name}."))
        self.list = QListWidget()
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        snap = QPushButton("Snapshot now...")
        snap.clicked.connect(self._snap)
        cmp_ = QPushButton("Compare with open tune")
        cmp_.clicked.connect(self._compare)
        rest = QPushButton("Restore whole tune")
        rest.clicked.connect(self._restore)
        for b in (snap, cmp_, rest):
            row.addWidget(b)
        lay.addLayout(row)
        # what THIS snapshot changed (vs the one before it) - above the diff list, never merged
        # into the timestamp row when it is a typed note
        self.detail_caption = QLabel()
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setMaximumWidth(560)
        lay.addWidget(self.detail_caption)
        lay.addWidget(self.detail)
        self.tables_head = QLabel("Tables that differ from the open tune (not the snapshot above; "
                                  "tick the ones to restore):")
        lay.addWidget(self.tables_head)
        self.tables = QListWidget()
        lay.addWidget(self.tables, 1)
        prow = QHBoxLayout()
        self.part = QPushButton("Restore ticked tables")
        self.part.setToolTip("Copy only the ticked tables from this snapshot into the tune (one undo step)")
        self.part.clicked.connect(self._restore_tables)
        prow.addStretch(1)
        prow.addWidget(self.part)
        lay.addLayout(prow)
        self.list.currentItemChanged.connect(lambda *_: self._show_diff())
        self.resize(620, 560)
        self._fill()

    def _fill(self):
        self.list.clear()
        snaps = history.snapshots(self.cal.path)
        for i, s in enumerate(snaps):
            # every row carries a description: the stored note when there is one, otherwise a
            # change summary synthesized at display time vs the snapshot before it
            desc = history.change_description(snaps[i + 1] if i + 1 < len(snaps) else None, s)
            # the summary rides on the row when there is no note - and a first snapshot says so
            # honestly even when it also has one ("before save")
            carry = desc and (not s.note or desc.startswith("first snapshot"))
            text = f"{s.label}   {desc}" if carry else s.label
            it = QListWidgetItem(text)
            it.setToolTip(text)
            it.setData(Qt.UserRole, s)
            it.setData(Qt.UserRole + 1, desc)
            self.list.addItem(it)
        self.list.setTextElideMode(Qt.ElideRight)
        if self.list.count():
            self.list.setCurrentRow(0)
        if not self.list.count():
            self.list.addItem("No snapshots yet: save the tune, or take one now.")

    def _chosen(self):
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _show_diff(self):
        from ..cal import names
        self.tables.clear()
        s = self._chosen()
        if not s:
            self.detail_caption.clear()
            self.detail.clear()
            return
        if s.note:
            self.detail_caption.setText("Note (shown in History):")
            note = s.note
        else:
            self.detail_caption.setText("Changed in this snapshot (vs the previous snapshot):")
            note = self.list.currentItem().data(Qt.UserRole + 1) or ""
        self.detail.setText(_elide(note, self.detail, 540))
        self.detail.setToolTip(note)
        try:
            diff = history.table_diff(self.cal, s)
        except Exception as e:    # unreadable snapshot
            self.tables.addItem(f"Couldn't read this snapshot: {e}")
            return
        for name, n in diff:
            it = QListWidgetItem(f"{name}  {names.display_name(self.cal.by_name[name])}  ({n} cell(s) differ)")
            it.setData(Qt.UserRole, name)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Unchecked)
            self.tables.addItem(it)
        if not diff:
            self.tables.addItem("Same as the open tune.")
        self.part.setEnabled(bool(diff))

    def ticked(self) -> list[str]:
        return [self.tables.item(i).data(Qt.UserRole) for i in range(self.tables.count())
                if self.tables.item(i).data(Qt.UserRole) and self.tables.item(i).checkState() == Qt.Checked]

    def _restore_tables(self):
        s, names_ = self._chosen(), self.ticked()
        if not s or not names_:
            QMessageBox.information(self, "Restore", "Tick the tables to restore first.")
            return
        n = history.restore_tables(self.cal, s, names_)
        self.restored.emit()
        self._show_diff()
        QMessageBox.information(self, "Restore", f"Restored {len(names_)} table(s) ({n} cell(s)) as one undo step.")

    def _snap(self):
        from PySide6.QtWidgets import QInputDialog
        note, ok = QInputDialog.getText(self, "Snapshot", "Note (shown in History, optional):")
        if ok:
            if history.save(self.cal, note) is None:
                QMessageBox.information(self, "Snapshot", "Nothing changed since the last snapshot.")
            self._fill()

    def _compare(self):
        s = self._chosen()
        if s:
            other = CalFile.load(s.path)
            other.path = Path(s.label.replace(":", "-") + ".mpt")
            self.compare.emit(other)

    def _restore(self):
        s = self._chosen()
        if not s:
            return
        r = QMessageBox.question(self, "Restore", f"Restore the tune to {s.label}?\n\nIt is one undo step, "
                                 "and nothing is saved until you save.")
        if r != QMessageBox.Yes:
            return
        try:
            n = history.restore(self.cal, s)
        except ValueError as e:
            QMessageBox.warning(self, "Restore", str(e))
            return
        self.restored.emit()
        QMessageBox.information(self, "Restore", f"Restored: {n} table(s) changed.")


# ---------------------------------------------------------------- Ostrich banks

class BanksDialog(QDialog):
    """Pick the working and safe banks, fill the safe bank, and switch between them."""

    def __init__(self, parent, hw):
        """`hw`: the HardwareService (a device that is already open is wrapped in one)."""
        super().__init__(parent)
        self._owner = parent
        self.hw = hw if isinstance(hw, HardwareService) else HardwareService.for_device(hw, self)
        self._threaded = hasattr(self.hw.executor, "current_session")
        self.setWindowTitle("Ostrich banks")
        s = _settings()
        lay = QVBoxLayout(self)
        intro = QLabel("The Ostrich holds eight banks (0-7). The car runs the <i>emulation</i> bank; edits go to the "
                       "<i>working</i> bank. Put a known-safe tune in the <i>safe</i> bank, and Panic (F12) switches "
                       "the car to it instantly. Bank selection resets at power-up.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.work, self.safe, self.bank_b = QSpinBox(), QSpinBox(), QSpinBox()
        for sp, key, default in ((self.work, "ost_work", 0), (self.safe, "ost_safe", 1), (self.bank_b, "ost_b", 2)):
            sp.setRange(0, 7)
            sp.setValue(int(s.value(key, default)))
        self.bank_b.setToolTip("Bank B for A/B comparison: Ostrich > Copy the working bank to bank B keeps a "
                               "version there, and F9 swaps the car between A (working) and B")
        form.addRow("Working bank", self.work)
        form.addRow("Safe bank", self.safe)
        form.addRow("A/B compare bank (B)", self.bank_b)
        self.state = QLabel("")
        form.addRow("Now", self.state)
        lay.addLayout(form)
        row = QHBoxLayout()
        copy = QPushButton("Copy working bank to safe bank")
        copy.clicked.connect(self._copy)
        load = QPushButton("Write a BIN to safe bank...")
        load.clicked.connect(self._load)
        row.addWidget(copy)
        row.addWidget(load)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._state()

    def _state(self):
        try:
            banks = self.hw.run_blocking(HW.GetBanks())
            self.state.setText(f"car runs bank {banks.emulation}, edits go to bank {banks.rw}")
        except Exception as e:
            self.state.setText(f"couldn't read: {e}")

    def _link_token(self):
        if not self._threaded or self._owner is None:
            return None
        return getattr(self._owner, "_hw_gen", None), getattr(self._owner, "_hw_session", None)

    def _link_current(self, token) -> bool:
        return token is None or token == self._link_token()

    def _busy(self, fn, token=None):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            fn()
        except Exception as e:
            failure = getattr(e, "failure", None)
            if failure is not None and failure.kind == "BankRefused":
                QMessageBox.warning(self, "Banks", failure.message)
            else:
                QMessageBox.critical(self, "Ostrich", str(e))
            return False
        finally:
            QApplication.restoreOverrideCursor()
        if not self._link_current(token):
            return False
        self._state()
        return self._link_current(token)

    def _running_check(self, dst: int) -> bool:
        """Never rewrite the bank the car is running from (a panicked car runs the safe bank)."""
        try:
            running = self.hw.run_blocking(HW.GetBanks(rw=False)).emulation
        except Exception as e:
            QMessageBox.critical(self, "Ostrich", f"Couldn't read which bank the car runs: {e}")
            return False
        if running == dst:
            QMessageBox.warning(self, "Banks", f"The car is running bank {dst} right now. Switch it back to the "
                                "working bank first (Ostrich > Back to the working bank).")
            return False
        return True

    def _copy(self):
        from ..build import checksum
        src, dst = self.work.value(), self.safe.value()
        token = self._link_token()
        if src == dst:
            QMessageBox.warning(self, "Banks", "Pick different working and safe banks.")
            return
        if not self._running_check(dst) or not self._link_current(token):
            return
        try:
            img = self.hw.run_blocking(HW.ReadBank(src)).image
        except Exception as e:
            QMessageBox.critical(self, "Ostrich", str(e))
            return
        if not self._link_current(token):
            return
        if not checksum.is_valid(img) or img[-2:] == b"\xFF\xFF":
            QMessageBox.warning(self, "Banks", f"Bank {src} doesn't hold a working tune (blank, or its checksum is "
                                "bad), so it wasn't copied: a safe bank must run.")
            return
        if QMessageBox.question(self, "Banks", f"Replace the safe bank ({dst}) with a copy of bank {src}?") \
                != QMessageBox.Yes or not self._link_current(token):
            return
        if self._busy(lambda: self.hw.run_blocking(HW.WriteBank(dst, img, forbid_running_bank=self._threaded)), token):
            QMessageBox.information(self, "Banks", f"Bank {self.work.value()} copied to bank {self.safe.value()}.")

    def _load(self):
        from PySide6.QtWidgets import QFileDialog
        from ..build import checksum
        path, _ = QFileDialog.getOpenFileName(self, "Safe tune BIN", "", "ROM image (*.bin);;All files (*)")
        if not path:
            return
        img = Path(path).read_bytes()
        if len(img) != checksum.ROM_SIZE or not checksum.is_valid(img):
            QMessageBox.warning(self, "Banks", "That isn't a 32K BIN with a good checksum; a safe bank must run.")
            return
        token = self._link_token()
        if not self._running_check(self.safe.value()) or not self._link_current(token):
            return
        if self._busy(lambda: self.hw.run_blocking(HW.WriteBank(self.safe.value(), img, forbid_running_bank=self._threaded)), token):
            QMessageBox.information(self, "Banks", f"{Path(path).name} written to bank {self.safe.value()}.")

    def _ok(self):
        if len({self.work.value(), self.safe.value(), self.bank_b.value()}) < 3:
            QMessageBox.warning(self, "Banks", "Pick three different banks: working, safe and B.")
            return
        s = _settings()
        s.setValue("ost_work", self.work.value())
        s.setValue("ost_safe", self.safe.value())
        s.setValue("ost_b", self.bank_b.value())
        self.accept()


# ---------------------------------------------------------------- wideband

class WidebandDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Serial wideband")
        s = _settings()
        form = QFormLayout(self)
        note = QLabel("A wideband with a serial output, read alongside the ECU. Its AFR is logged as WBAFR and used "
                      "instead of the ECU's AFR for auto tune, the watchdog and log analysis.")
        note.setWordWrap(True)
        form.addRow(note)
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.addItem("(none)")
        try:
            from serial.tools import list_ports
            for p in list_ports.comports():
                self.port.addItem(p.device)
        except ImportError:
            pass
        cur = s.value("wb_port", "")
        if cur:
            self.port.setCurrentText(cur)
        self.kind = QComboBox()
        self.kind.addItem("AEM (ASCII, 9600 baud)", "aem")
        self.kind.addItem("Innovate MTS: LC-1, LC-2, LM-2 (19200 baud)", "innovate")
        self.kind.setCurrentIndex(max(0, self.kind.findData(s.value("wb_kind", "aem"))))
        form.addRow("Port", self.port)
        form.addRow("Type", self.kind)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def _ok(self):
        s = _settings()
        port = self.port.currentText().strip()
        if port != s.value("wb_port", ""):
            from .. import portwatch
            portwatch.pin(s, "wb", "" if port.startswith("(") else port)   # followed by its USB serial number
        s.setValue("wb_kind", self.kind.currentData())
        self.accept()
