"""Tools menu dialogs: fuel calculator, injectors, MAP sensor, revision notes,
and the log channel picker."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)

from ..cal import convert, diff, fuel, meta
from ..cal.parser import CalFile


class FuelDialog(QDialog):
    """Target AFR per MAP for one fuel table; applying rescales its pulsewidths."""

    def __init__(self, parent, cal: CalFile):
        super().__init__(parent)
        self.cal = cal
        self.changed = False
        self.sugg: list[fuel.Suggestion] = []
        self.setWindowTitle("Fuel calculator")
        self.resize(760, 640)
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.which = QComboBox()
        for k, label in fuel.LABELS.items():
            self.which.addItem(f"{label} ({fuel.TABLES[k]})", k)
        self.which.setCurrentIndex(1)
        self.which.currentIndexChanged.connect(self._load)
        top.addWidget(QLabel("Table"))
        top.addWidget(self.which)
        top.addStretch(1)
        lay.addLayout(top)

        fill = QHBoxLayout()
        self.f_from, self.f_to, self.f_afr = QDoubleSpinBox(), QDoubleSpinBox(), QDoubleSpinBox()
        for sp, lo, hi, v in ((self.f_from, 0, 60, 15), (self.f_to, 0, 60, 60), (self.f_afr, 8, 20, 11.5)):
            sp.setRange(lo, hi)
            sp.setDecimals(1)
            sp.setValue(v)
        b = QPushButton("Fill")
        b.clicked.connect(self._fill)
        for w in (QLabel("Set"), self.f_from, QLabel("to"), self.f_to, QLabel("psi abs to AFR"), self.f_afr, b):
            fill.addWidget(w)
        fill.addStretch(1)
        lay.addLayout(fill)

        self.grid = QTableWidget(fuel.BINS, 2)
        self.grid.setHorizontalHeaderLabels(["MAP", "Target AFR"])
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        lay.addWidget(self.grid, 2)
        self.out = QPlainTextEdit(readOnly=True)
        self.out.setMaximumHeight(160)
        lay.addWidget(self.out, 1)
        btns = QHBoxLayout()
        apply = QPushButton("Apply targets")
        apply.clicked.connect(self._apply)
        log = QPushButton("Suggest from log...")
        log.clicked.connect(self._suggest)
        self.use = QPushButton("Apply suggestions")
        self.use.setEnabled(False)
        self.use.clicked.connect(self._use)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        for w in (apply, log, self.use):
            btns.addWidget(w)
        btns.addStretch(1)
        btns.addWidget(close)
        lay.addLayout(btns)
        self._load()

    def _key(self) -> str:
        return self.which.currentData()

    def _load(self, *_):
        tgt = fuel.targets(self.cal, self._key())
        for k, v in enumerate(tgt):
            m = QTableWidgetItem(f"{k} psi abs  ({k - fuel.ATMOSPHERIC:+.1f} gauge)")
            m.setFlags(m.flags() & ~Qt.ItemIsEditable)
            self.grid.setItem(k, 0, m)
            self.grid.setItem(k, 1, QTableWidgetItem(f"{v:.2f}"))
        self.sugg = []
        self.use.setEnabled(False)
        text = ("Edit targets, then Apply. Each fuel point's pulsewidth is scaled by old AFR / new AFR "
                "at that point's MAP. Entry k is the target at k psi absolute.")
        try:
            rows = [d for d in fuel.delivered(self.cal, self._key()) if d.pw_us > 0]
        except (ValueError, KeyError):
            rows = []
        if rows:
            text += "\n\nWhat the table delivers now (MPTune's fuel model):\n" + "\n".join(
                f"  point {d.point + 1:2}  {d.map_abs:5.1f} psi abs  {d.pw_us:6.0f} us  AFR {d.afr:5.2f} "
                f"vs target {d.target:5.2f}" for d in rows)
        self.out.setPlainText(text)

    def _fill(self):
        lo, hi = sorted((self.f_from.value(), self.f_to.value()))
        for k in range(fuel.BINS):
            if lo <= k <= hi:
                self.grid.item(k, 1).setText(f"{self.f_afr.value():.2f}")

    def _apply(self):
        try:
            new = [float(self.grid.item(k, 1).text()) for k in range(fuel.BINS)]
            rows = fuel.set_targets(self.cal, self._key(), new)
        except ValueError as e:
            QMessageBox.warning(self, "Fuel calculator", str(e))
            return
        self.changed = True
        self.out.setPlainText("Applied (one undo step):\n" + "\n".join(
            f"  {m:5.1f} psi abs   {a:6} -> {b:6}  ({(b / a - 1) * 100 if a else 0:+.1f}%)" for m, a, b in rows))

    def _suggest(self):
        path, _ = QFileDialog.getOpenFileName(self, "Log for fuel suggestions", "", "Logs (*.csv *.mpl);;All files (*)")
        if not path:
            return
        from ..analysis.report import load_log
        try:
            _, rows = load_log(path)
        except Exception as e:
            QMessageBox.critical(self, "Couldn't read log", str(e))
            return
        self.sugg = fuel.suggest(self.cal, self._key(), rows)
        if not self.sugg:
            self.out.setPlainText("No fuel point had 10 or more samples with MAP, AFRatio and TPSV in this "
                                  "throttle range.")
            return
        self.out.setPlainText("Suggested corrections (applied capped at ±15%):\n" + "\n".join(
            f"  point {g.point + 1:2}  {g.map_abs:5.1f} psi abs  {g.samples:5} samples  AFR {g.measured:5.2f} "
            f"vs target {g.target:5.2f}  fuel {(g.factor - 1) * 100:+.1f}%" for g in self.sugg))
        self.use.setEnabled(True)

    def _use(self):
        fuel.apply_suggestions(self.cal, self._key(), self.sugg)
        self.changed = True
        self.use.setEnabled(False)
        self.out.appendPlainText("\nApplied (one undo step).")


def injector_dialog(parent, cal: CalFile) -> list[str] | None:
    old = float(cal.header.get("mpinjsize", "0") or 0)
    if not old:
        QMessageBox.warning(parent, "Injectors", "This calibration doesn't record its injector size (;mpinjsize).")
        return None
    dlg = QDialog(parent)
    dlg.setWindowTitle("Change injectors")
    f = QFormLayout(dlg)
    sp = QDoubleSpinBox()
    sp.setRange(10, 200)
    sp.setDecimals(1)
    sp.setSuffix(" lb/hr")
    sp.setValue(old)
    f.addRow("Current", QLabel(f"{old:g} lb/hr"))
    f.addRow("New injectors", sp)
    f.addRow(QLabel("Same fuel pressure assumed. Every table tagged for injector scaling is rescaled."))
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    f.addRow(bb)
    if dlg.exec() != QDialog.Accepted or sp.value() == old:
        return None
    return convert.resize_injectors(cal, sp.value())


def map_sensor_dialog(parent, cal: CalFile) -> list[str] | None:
    dlg = QDialog(parent)
    dlg.setWindowTitle("Change MAP sensor")
    f = QFormLayout(dlg)
    box = QComboBox()
    for p in convert.MAP_SENSOR_PRESETS.values():
        box.addItem(f"{p.name}  ({p.bar:g} bar)", p.key)
    box.insertSeparator(box.count())
    for bar in (1.0, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5):
        box.addItem(f"{bar:g} bar (the tune's own choice)", bar)
        if bar == cal.map_bar:
            box.setCurrentIndex(box.count() - 1)
    f.addRow("Current", QLabel(f"{cal.map_bar:g} bar"))
    f.addRow("Sensor", box)
    preview = QPlainTextEdit()
    preview.setReadOnly(True)
    f.addRow(QLabel("Preview"))
    f.addRow(preview)
    f.addRow(QLabel("Rescales every MAP-based table and the sensor constants. Matches MPTune's conversion "
                    "of your car's tune."))

    def _preview():
        """Show what the selection would change: apply on the cal, snapshot the diff, undo."""
        sel = box.currentData()
        lines = []
        if isinstance(sel, str):
            preset = convert.MAP_SENSOR_PRESETS[sel]
            bar = preset.bar
            lines.append(f"{preset.name}: MAPMULT 0x{preset.mult:02X}, MAPADD 0x{preset.add:04X} "
                         f"({preset.source})")
            if preset.worst_psi is not None:
                lines.append(f"worst error {preset.worst_psi:+.2f} psi, rms {preset.rms_psi:.2f} psi "
                             f"against the curve ({preset.curve}) over {preset.v_lo:g}-{preset.v_hi:g} V")
        else:
            bar = sel
        old_bar = cal.map_bar
        depth = len(cal.undo_stack)
        try:
            before = {t.cname: diff.describe(cal, t) for t in cal.tables if t.mapaxis in ("b", "w")}
            warns = convert.change_map_sensor(cal, bar, sel if isinstance(sel, str) else None)
            after = {t.cname: diff.describe(cal, t) for t in cal.tables if t.mapaxis in ("b", "w")}
            if len(cal.undo_stack) > depth:
                cal.undo()                       # nothing is kept until OK
            lines.append(f"MAP sensor {old_bar:g} -> {bar:g} bar")
            lines += [f"{name}: {before[name]}  ->  {after[name]}"
                      for name in before if before[name] != after[name]]
            lines += [f"WARNING  {w}" for w in warns]
        except ValueError as e:
            lines.append(str(e))
        lines.append("Fuel tables are keyed to MAP: a mismatched sensor shifts every cell's effective "
                     "load by about 1 psi. Nothing is retuned automatically.")
        preview.setPlainText("\n".join(lines))

    box.currentIndexChanged.connect(_preview)
    _preview()
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    f.addRow(bb)
    if dlg.exec() != QDialog.Accepted:
        return None
    sel = box.currentData()
    if sel is None or sel == cal.map_bar:
        return None
    if isinstance(sel, str):
        return convert.change_map_sensor(cal, convert.MAP_SENSOR_PRESETS[sel].bar, sel)
    return convert.change_map_sensor(cal, sel)


def notes_dialog(parent, cal: CalFile) -> bool:
    text = meta.revision_notes(cal)
    if text is None:
        QMessageBox.information(parent, "Revision notes", "This calibration has no revision notes block.")
        return False
    dlg = QDialog(parent)
    dlg.setWindowTitle("Revision notes")
    dlg.resize(720, 520)
    lay = QVBoxLayout(dlg)
    lay.addWidget(QLabel(f"Model: {meta.describe_model(cal) or 'unknown'}  ·  MAP sensor {cal.map_bar:g} bar  ·  "
                         f"injectors {cal.header.get('mpinjsize', '?')} lb/hr"))
    ed = QPlainTextEdit(text)
    lay.addWidget(ed)
    bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    lay.addWidget(bb)
    if dlg.exec() != QDialog.Accepted or ed.toPlainText() == text:
        return False
    meta.set_revision_notes(cal, ed.toPlainText())
    return True


class ChannelPicker(QDialog):
    """Pick which RAM channels to log, from everything the ASM tags."""

    def __init__(self, parent, channels, chosen: list[str]):
        super().__init__(parent)
        self.setWindowTitle("Log channels")
        self.resize(560, 620)
        lay = QVBoxLayout(self)
        self.search = QLineEdit(placeholderText="Filter")
        self.search.textChanged.connect(self._filter)
        lay.addWidget(self.search)
        self.list = QListWidget()
        for c in channels:
            it = QListWidgetItem(f"{c.name}  ({c.unit})  {c.symbol}  @{c.address:#04x}")
            it.setData(Qt.UserRole, c.name)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if c.name in chosen else Qt.Unchecked)
            self.list.addItem(it)
        lay.addWidget(self.list)
        self.count = QLabel()
        lay.addWidget(self.count)
        self.list.itemChanged.connect(self._count)
        self._count()
        prow = QHBoxLayout()
        prow.addWidget(QLabel("Preset:"))
        self.preset = QComboBox()
        from ..logger.channels import PRESETS
        for name in PRESETS:
            self.preset.addItem(name)
        self.preset.setToolTip("Named channel sets; names the firmware doesn't tag are skipped")
        self.preset.activated.connect(self._preset)
        prow.addWidget(self.preset)
        prow.addStretch(1)
        lay.addLayout(prow)
        row = QHBoxLayout()
        for text, fn in (("Defaults", self._defaults), ("None", self._none)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)

    def chosen(self) -> list[str]:
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]

    def _count(self, *_):
        n = len(self.chosen())
        # each byte read is a round trip at 62500 baud; words take two
        self.count.setText(f"{n} channel(s). Fewer channels log faster.")

    def _filter(self, text):
        text = text.lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(bool(text) and text not in it.text().lower())

    def _set(self, names):
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setCheckState(Qt.Checked if it.data(Qt.UserRole) in names else Qt.Unchecked)

    def _preset(self, i):
        from ..logger.channels import preset_names
        self._set(preset_names(self.preset.itemText(i)))

    def _defaults(self):
        from ..logger.channels import DEFAULT_NAMES
        self._set(DEFAULT_NAMES)

    def _none(self):
        self._set([])
