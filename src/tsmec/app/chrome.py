"""Usability pieces: status lights, the units dialog and the first-run setup assistant."""
from __future__ import annotations

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget)

from ..cal import units
from . import theme

THEME_KEY = "ui/theme"
SETUP_KEY = "setup_done"
THEME_LABELS = {"system": "Follow the system", "light": "Light", "dark": "Dark"}


class Light(QWidget):
    """A coloured dot and a short label for the status bar: good, warn, bad or off. Clickable."""
    clicked = Signal()

    def __init__(self, text: str):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(4)
        self.dot = QLabel("●")
        self.label = QLabel(text)
        lay.addWidget(self.dot)
        lay.addWidget(self.label)
        self.state = "off"
        self.setCursor(Qt.PointingHandCursor)
        self.set("off", text)

    def set(self, state: str, text: str | None = None, tip: str = ""):
        self.state = state
        c = theme.colors()
        color = {"good": c["good"], "warn": c["warn"], "bad": c["bad"]}.get(state, c["muted"])
        self.dot.setStyleSheet(f"color:{color}")
        if text is not None:
            self.label.setText(text)
        self.setToolTip(tip)

    def mousePressEvent(self, e):
        self.clicked.emit()
        super().mousePressEvent(e)


class Badge(QLabel):
    """A bold coloured tag such as "TUNING MODE ON"; hidden when off."""

    def __init__(self, text: str, tip: str = ""):
        super().__init__(text)
        self.setToolTip(tip)
        self.hide()

    def show_as(self, on: bool):
        c = theme.colors()
        self.setStyleSheet(f"background:{c['warn']};color:#111;font-weight:bold;padding:1px 6px;border-radius:3px")
        self.setVisible(on)


def _unit_boxes(form: QFormLayout, prefs: units.Prefs) -> dict:
    boxes = {}
    names = {"temperature": "Temperature", "pressure": "Pressure", "mixture": "Mixture", "speed": "Speed"}
    shown = {"F": "°F", "C": "°C", "lambda": "Lambda (λ)"}
    for q, choices in units.SYSTEMS.items():
        b = QComboBox()
        for ch in choices:
            b.addItem(shown.get(ch, ch), ch)
        b.setCurrentIndex(max(0, b.findData(getattr(prefs, q))))
        form.addRow(names[q], b)
        boxes[q] = b
    st = QDoubleSpinBox()
    st.setRange(5, 20)
    st.setDecimals(2)
    st.setValue(prefs.stoich)
    st.setToolTip("Stoichiometric AFR used for lambda: 14.7 for gasoline, about 9.8 for E85")
    form.addRow("Stoich AFR (for λ)", st)
    boxes["stoich"] = st
    return boxes


def _prefs_from(boxes: dict) -> units.Prefs:
    return units.Prefs(**{q: boxes[q].currentData() for q in units.SYSTEMS}, stoich=boxes["stoich"].value())


class UnitsDialog(QDialog):
    """View > Units: how temperatures, pressures, mixture and speed are shown. The tune is unchanged."""

    def __init__(self, parent, settings: QSettings):
        super().__init__(parent)
        self.setWindowTitle("Display units")
        self.settings = settings
        form = QFormLayout(self)
        note = QLabel("Only changes what the table editors show and accept. The tune itself stays in "
                      "MP Tuner's units (°F, psi, AFR, mph). Spark advance is never converted.")
        note.setWordWrap(True)
        form.addRow(note)
        preset = QComboBox()
        preset.addItem("Choose a preset...", None)
        for name in units.PRESETS:
            preset.addItem(name, name)
        form.addRow("Preset", preset)
        self.boxes = _unit_boxes(form, units.load(settings))

        def pick(i):
            name = preset.itemData(i)
            if name:
                p = units.PRESETS[name]
                for q in units.SYSTEMS:
                    self.boxes[q].setCurrentIndex(self.boxes[q].findData(getattr(p, q)))
        preset.currentIndexChanged.connect(pick)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def prefs(self) -> units.Prefs:
        return _prefs_from(self.boxes)

    def _ok(self):
        units.save(self.settings, self.prefs())
        self.accept()


class SetupDialog(QDialog):
    """First-run setup: the firmware ASM, the logger and wideband ports, units and theme.
    Every field can be left as it is and changed later from File > Settings, Tools and View."""

    def __init__(self, parent, settings: QSettings, ports: list[str]):
        super().__init__(parent)
        self.setWindowTitle("Set up Pentatune")
        self.setMinimumWidth(620)
        self.settings = s = settings
        lay = QVBoxLayout(self)
        intro = QLabel("<b>Welcome.</b> A few things the suite needs to know. Anything left blank can be set "
                       "later; this assistant is also under File > Setup assistant.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        lay.addLayout(form)

        self.asm = QLineEdit(s.value("asm", ""))
        self.asm.setPlaceholderText("tsmec.asm from your firmware folder")
        b = QPushButton("Browse...")
        b.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.asm)
        row.addWidget(b)
        form.addRow("Firmware ASM", row)
        hint = QLabel("Needed for logging (channel addresses), building a BIN and the learned-values view.")
        hint.setStyleSheet("color: gray")
        hint.setWordWrap(True)
        form.addRow("", hint)

        from .. import portwatch
        roles = portwatch.load(s)
        lg = roles["log"]
        self.log_port = QComboBox()
        self.log_port.setEditable(True)
        self.log_port.addItem(f"Auto-detect (now {lg.port})" if lg.port and not lg.manual else "Auto-detect")
        self.log_port.addItems([p for p in ports if p])
        if lg.manual and lg.port:
            self.log_port.setCurrentText(lg.port)
        form.addRow("ECU logger port", self.log_port)

        self.wb_port = QComboBox()
        self.wb_port.setEditable(True)
        self.wb_port.addItem("(none)")
        self.wb_port.addItems([p for p in ports if p and not p.startswith("(") and p != "Simulated data"])
        if s.value("wb_port", ""):
            self.wb_port.setCurrentText(s.value("wb_port", ""))
        hint = QLabel("Auto-detect finds the Ostrich and the logger cable by their USB serial numbers every "
                      "5 seconds, even when they come back under a new name. Pick a port only if it guesses wrong.")
        hint.setStyleSheet("color: gray")
        hint.setWordWrap(True)
        form.addRow("", hint)
        self.wb_kind = QComboBox()
        self.wb_kind.addItem("AEM (ASCII, 9600 baud)", "aem")
        self.wb_kind.addItem("Innovate MTS: LC-1, LC-2, LM-2 (19200 baud)", "innovate")
        self.wb_kind.setCurrentIndex(max(0, self.wb_kind.findData(s.value("wb_kind", "aem"))))
        form.addRow("Serial wideband port", self.wb_port)
        form.addRow("Wideband type", self.wb_kind)

        self.units = _unit_boxes(form, units.load(s))

        self.theme = QComboBox()
        for k, label in THEME_LABELS.items():
            self.theme.addItem(label, k)
        self.theme.setCurrentIndex(max(0, self.theme.findData(s.value(THEME_KEY, "system"))))
        form.addRow("Theme", self.theme)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Save")
        bb.button(QDialogButtonBox.Cancel).setText("Skip for now")
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self._skip)
        lay.addWidget(bb)

    def _browse(self):
        p, _ = QFileDialog.getOpenFileName(self, "Firmware ASM", self.asm.text(), "Assembly (*.asm)")
        if p:
            self.asm.setText(p)

    def save(self):
        s = self.settings
        s.setValue("asm", self.asm.text().strip())
        from .. import portwatch
        lp = self.log_port.currentText().strip()
        if lp.startswith("Auto-detect") or not lp:
            portwatch.unpin(s, "log")
        else:
            portwatch.pin(s, "log", lp)
        wb = self.wb_port.currentText().strip()
        if wb != s.value("wb_port", ""):
            portwatch.pin(s, "wb", "" if wb.startswith("(") else wb)
        s.setValue("wb_kind", self.wb_kind.currentData())
        units.save(s, _prefs_from(self.units))
        s.setValue(THEME_KEY, self.theme.currentData())
        s.setValue(SETUP_KEY, True)

    def _ok(self):
        self.save()
        self.accept()

    def _skip(self):
        self.settings.setValue(SETUP_KEY, True)   # don't ask on every start
        self.reject()
