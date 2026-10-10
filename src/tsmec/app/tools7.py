"""Dialogs added with the HP Tuners-style features: copy tables between tunes,
fault codes, tuning mode, firmware feature pages, pump shot and wideband-to-narrowband."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
                               QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..cal import transfer
from ..cal.parser import CalFile


class CopyTablesDialog(QDialog):
    """Pick tables from another tune and copy them into this one (one undo step)."""

    def __init__(self, parent, src: CalFile, dst: CalFile):
        super().__init__(parent)
        self.src, self.dst = src, dst
        self.report: list[tuple[str, str]] = []
        self.setWindowTitle(f"Copy tables from {src.path.name}")
        self.resize(640, 600)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Tables that differ are listed; tick what to copy. A table only copies when its "
                             "type, size and axes match."))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Table", "Status"])
        groups: dict[str, QTreeWidgetItem] = {}
        for t in dst.tables:
            s = src.by_name.get(t.cname)
            if s is None:
                continue
            why = transfer.compatible(s, t)
            same = not why and [d.value for d in s.data] == [d.value for d in t.data]
            if same:
                continue
            g = t.group.replace("_", " ").strip("\\") or "Other"
            if g not in groups:
                groups[g] = QTreeWidgetItem(self.tree, [g])
                groups[g].setFlags(groups[g].flags() | Qt.ItemIsAutoTristate | Qt.ItemIsUserCheckable)
                groups[g].setCheckState(0, Qt.Unchecked)
            it = QTreeWidgetItem(groups[g], [f"{t.cname}  {t.lname}", why or "differs"])
            it.setData(0, Qt.UserRole, t.cname)
            if why:
                it.setDisabled(True)
            else:
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(0, Qt.Unchecked)
        self.tree.expandAll()
        self.tree.resizeColumnToContents(0)
        lay.addWidget(self.tree, 1)
        row = QHBoxLayout()
        for text, on in (("Tick all", True), ("Clear", False)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, on=on: self._all(on))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Copy ticked tables")
        bb.accepted.connect(self._copy)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        if not groups:
            lay.insertWidget(0, QLabel("<b>Every matching table is already the same.</b>"))

    def _items(self):
        for i in range(self.tree.topLevelItemCount()):
            g = self.tree.topLevelItem(i)
            for j in range(g.childCount()):
                yield g.child(j)

    def _all(self, on: bool):
        for it in self._items():
            if not it.isDisabled():
                it.setCheckState(0, Qt.Checked if on else Qt.Unchecked)

    def selected(self) -> list[str]:
        return [it.data(0, Qt.UserRole) for it in self._items()
                if not it.isDisabled() and it.checkState(0) == Qt.Checked]

    def _copy(self):
        names = self.selected()
        if not names:
            self.reject()
            return
        self.report = transfer.copy_tables(self.src, self.dst, names)
        self.accept()


def show_text(parent, title: str, text: str):
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.resize(620, 480)
    lay = QVBoxLayout(dlg)
    ed = QPlainTextEdit(text)
    ed.setReadOnly(True)
    lay.addWidget(ed)
    bb = QDialogButtonBox(QDialogButtonBox.Close)
    bb.rejected.connect(dlg.reject)
    lay.addWidget(bb)
    dlg.exec()


def info(parent, title: str, text: str):
    QMessageBox.information(parent, title, text)


# ---------------------------------------------------------------- feature pages

class FeaturePage(QWidget):
    """One firmware feature: what it does, its option bits and its tables (click to open)."""
    jump = Signal(str)
    changed = Signal(str)

    def __init__(self, cal: CalFile, key: str):
        from PySide6.QtWidgets import QCheckBox, QGroupBox
        from ..cal import firmware_features as ff
        from ..cal.diff import describe
        super().__init__()
        f = ff.feature(cal, key)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"<h3>{f.title}</h3>"))
        d = QLabel(f.description)
        d.setWordWrap(True)
        lay.addWidget(d)
        for n in f.notes:
            lab = QLabel(f"<i>Note:</i> {n}")
            lab.setWordWrap(True)
            lay.addWidget(lab)
        if f.bits:
            box = QGroupBox("Option bits")
            bl = QVBoxLayout(box)
            for b in f.bits:
                cb = QCheckBox(f"{b.table} bit {b.index}: {b.name}")
                cb.setChecked(b.is_set)
                cb.toggled.connect(lambda on, b=b: (ff.set_bit(cal, b.table, b.index, on), self.changed.emit(b.table)))
                bl.addWidget(cb)
            lay.addWidget(box)
        box = QGroupBox("Tables (click to open)")
        tl = QVBoxLayout(box)
        for t in f.tables:
            btn = QPushButton(f"{t.cname}  {t.lname}   ·   {describe(cal, t)}")
            btn.setStyleSheet("text-align:left")
            btn.clicked.connect(lambda _=False, n=t.cname: self.jump.emit(n))
            tl.addWidget(btn)
        if f.missing:
            tl.addWidget(QLabel("Not in this tune: " + ", ".join(f.missing)))
        lay.addWidget(box)
        if f.channels:
            lay.addWidget(QLabel("Log channels: " + ", ".join(f.channels)))
        lay.addStretch(1)


# ---------------------------------------------------------------- fault codes

class FaultsDialog(QDialog):
    """The flash-code list, which faults the tune ignores (FLTMSK), and the light/driver masks."""

    def __init__(self, parent, cal: CalFile, asm: str, values: dict | None = None):
        from PySide6.QtWidgets import QCheckBox, QTabWidget, QTableWidget, QTableWidgetItem, QHeaderView
        from ..cal import faults
        super().__init__(parent)
        self.cal, self.asm, self.changed = cal, asm, False
        self.setWindowTitle("Fault codes")
        self.resize(820, 600)
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs)
        # stored now
        now = QPlainTextEdit(readOnly=True)
        refs = faults.channels_needed(asm)
        if values and any(r.name in values or r.symbol in values for r in refs):
            act = faults.decode(values, asm)
            now.setPlainText("\n".join(f"{f.code:02d}  {f.description}" for f in act) or "No stored faults.")
        else:
            now.setPlainText("Log or replay with the fault list channels to read stored codes: " +
                             ", ".join(f"{r.name} (0x{r.address:02X})" for r in refs) +
                             ".\nThe ECU keeps up to eight fault indexes there, newest last; this decodes them "
                             "with the firmware's own flash-code table.")
        tabs.addTab(now, "Stored now")
        # FLTMSK list
        masked = {f.index for f in faults.masked_faults(cal, asm)}
        fm = faults.fault_map(asm)
        tbl = QTableWidget(len(fm), 3)
        tbl.setHorizontalHeaderLabels(["Ignore", "Code", "Fault"])
        tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        for i, f in enumerate(fm):
            cb = QCheckBox()
            cb.setChecked(f.index in masked)
            cb.setToolTip("Listed in FLTMSK: the fault is not stored and its limp-in reaction is skipped")
            cb.toggled.connect(lambda on, f=f: self._mask(f.code, on))
            tbl.setCellWidget(i, 0, cb)
            tbl.setItem(i, 1, QTableWidgetItem(f"{f.code:02d}"))
            src = "" if f.source == "asm" else "  (description from the standard Chrysler list)"
            tbl.setItem(i, 2, QTableWidgetItem(f.description + src))
        w = QWidget()
        wl = QVBoxLayout(w)
        wl.addWidget(QLabel("Tick a code to have the ECU ignore it (FLTMSK..FLTMSK7 hold the ignored fault "
                            "indexes). Ignoring also skips that fault's limp-in reaction."))
        wl.addWidget(tbl)
        tabs.addTab(w, "Ignored faults")
        # bit masks
        mb = faults.masks(cal, asm)
        bt = QTableWidget(len(mb), 4)
        bt.setHorizontalHeaderLabels(["On", "Mask bit", "Effect", "Faults"])
        bt.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        for i, m in enumerate(mb):
            cb = QCheckBox()
            cb.setChecked(m.is_set)
            cb.toggled.connect(lambda on, m=m: self._bit(m.table, m.bit, on))
            bt.setCellWidget(i, 0, cb)
            bt.setItem(i, 1, QTableWidgetItem(f"{m.table} bit {m.bit}: {m.label}"))
            bt.setItem(i, 2, QTableWidgetItem(m.effect))
            bt.setItem(i, 3, QTableWidgetItem(", ".join(f"{f.code:02d}" for f in m.faults)))
        tabs.addTab(bt, "Light and driver masks")
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.accept)
        lay.addWidget(bb)

    def _mask(self, code: int, on: bool):
        from ..cal import faults
        try:
            faults.set_fault_masked(self.cal, code, on, self.asm)
            self.changed = True
        except ValueError as e:
            QMessageBox.warning(self, "Fault codes", str(e))

    def _bit(self, table: str, bit: int, on: bool):
        from ..cal import faults
        faults.set_mask(self.cal, table, bit, on)
        self.changed = True


# ---------------------------------------------------------------- pump shot

class PumpShotDialog(QDialog):
    def __init__(self, parent, cal: CalFile):
        from PySide6.QtWidgets import QDoubleSpinBox, QFormLayout, QCheckBox
        super().__init__(parent)
        self.cal = cal
        self.setWindowTitle("Accel enrichment (pump shot) calculator")
        self.resize(640, 520)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.dmap, self.dtps, self.cool, self.map = (QDoubleSpinBox() for _ in range(4))
        for sp, lo, hi, val, suf in ((self.dmap, 0, 30, 3, " psi"), (self.dtps, 0, 5, 0.5, " V"),
                                     (self.cool, -40, 260, 195, " °F"), (self.map, -15, 30, 0, " psi")):
            sp.setRange(lo, hi)
            sp.setDecimals(2)
            sp.setValue(val)
            sp.setSuffix(suf)
            sp.valueChanged.connect(self.run)
        self.offidle = QCheckBox("Throttle off idle")
        self.offidle.setChecked(True)
        self.offidle.toggled.connect(self.run)
        form.addRow("MAP jump above its average", self.dmap)
        form.addRow("TPS jump above its average", self.dtps)
        form.addRow("Coolant", self.cool)
        form.addRow("MAP (for % of base fuel)", self.map)
        form.addRow(self.offidle)
        lay.addLayout(form)
        self.out = QPlainTextEdit(readOnly=True)
        lay.addWidget(self.out, 1)
        self.run()

    def run(self, *_):
        from ..cal import pumpshot
        try:
            r = pumpshot.calc(self.cal, self.dmap.value(), self.dtps.value(), self.cool.value(), self.map.value(),
                              self.offidle.isChecked())
            dec = pumpshot.decay(self.cal, self.dmap.value(), self.dtps.value(), self.cool.value())
        except (KeyError, ValueError) as e:
            self.out.setPlainText(f"Can't work it out for this tune: {e}")
            return
        lines = [f"Extra fuel on the first update: {r.us:.0f} us ({r.percent:.0f}% of the {r.base_us:.0f} us "
                 f"MAPTBL pulsewidth). MAP part {r.map.us:.0f} us, TPS part {r.tps.us:.0f} us.",
                 "Then as the averages catch up: " + ", ".join(f"{v:.0f}" for v in dec[:12]) + " us", ""]
        lines += [f"{k}: {v}" for k, v in r.explain.items()]
        lines += ["", "From the firmware (CalculatePartThrottleTransientFuel_MM); 4 us per count is inferred."]
        self.out.setPlainText("\n".join(lines))


# ---------------------------------------------------------------- wideband -> narrowband

class NarrowbandDialog(QDialog):
    """Where the simulated narrowband signal switches, and moving it."""

    def __init__(self, parent, cal: CalFile):
        from PySide6.QtWidgets import QDoubleSpinBox, QFormLayout
        from ..cal import firmware_features as ff
        super().__init__(parent)
        self.cal, self.changed = cal, False
        self.setWindowTitle("Wideband to narrowband")
        lay = QVBoxLayout(self)
        intro = QLabel("With the wideband-to-narrowband option on, the ECU turns the wideband AFR into a fake "
                       "narrowband signal (AFR2NB, plus NBOFFS) so closed loop still works. Closed loop "
                       "aims for the AFR where that signal crosses 0.45 V.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        warn = ff.nb_axis_mismatch(cal)
        if warn:
            w = QLabel(warn)
            w.setWordWrap(True)
            lay.addWidget(w)
        self.now = QLabel()
        lay.addWidget(self.now)
        form = QFormLayout()
        self.afr = QDoubleSpinBox()
        self.afr.setRange(11, 17)
        self.afr.setDecimals(2)
        self.afr.setSingleStep(0.1)
        form.addRow("Switch at AFR", self.afr)
        lay.addLayout(form)
        b = QPushButton("Move switch point")
        b.clicked.connect(self._set)
        lay.addWidget(b)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.accept)
        lay.addWidget(bb)
        self._show()

    def _show(self):
        from ..cal import firmware_features as ff
        try:
            a = ff.nb_switch_afr(self.cal)
        except ValueError as e:
            self.now.setText(str(e))
            return
        self.now.setText(f"Switches at {a:.2f} AFR now." if a else "The curve never crosses 0.45 V.")
        if a:
            self.afr.setValue(a)

    def _set(self):
        from ..cal import firmware_features as ff
        try:
            got = ff.set_nb_switch_afr(self.cal, self.afr.value())
        except ValueError as e:
            QMessageBox.warning(self, "Narrowband", str(e))
            return
        self.changed = True
        self._show()
        self.now.setText(self.now.text() + f"  (closest the table allows to {self.afr.value():.2f}: {got:.2f})")


# ---------------------------------------------------------------- learned values (Log tab)

class LearnedPanel(QWidget):
    """The ECU's adaptives as they change: fuel cells, wastegate cells, knock retard."""

    def __init__(self):
        from PySide6.QtWidgets import QTableWidget, QHeaderView
        super().__init__()
        lay = QVBoxLayout(self)
        self.note = QLabel("Add the adaptive channels in Channels... to watch what the ECU learns. "
                           "Tools > Tuning mode stops it learning while you tune.")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Group", "Channel", "Value"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        lay.addWidget(self.table)
        self.rows: dict[str, int] = {}

    def set_channels(self, chans):
        """chans: tuningmode.adaptive_channels(...)"""
        from PySide6.QtWidgets import QTableWidgetItem
        self.table.setRowCount(len(chans))
        self.rows = {}
        for i, a in enumerate(chans):
            self.rows[a.channel.name] = i
            self.table.setItem(i, 0, QTableWidgetItem(a.group))
            self.table.setItem(i, 1, QTableWidgetItem(f"{a.channel.name} ({a.unit})" if a.unit else a.channel.name))
            self.table.setItem(i, 2, QTableWidgetItem("–"))

    def feed(self, vals: dict):
        for n, i in self.rows.items():
            if n in vals:
                self.table.item(i, 2).setText(f"{vals[n]:.2f}")
