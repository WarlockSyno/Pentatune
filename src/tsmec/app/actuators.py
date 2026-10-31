"""DRB tools: actuator tests and clearing stored fault codes over the diagnostic link."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout)

from ..logger import drb
from ..logger.protocol import LinkError, SimulatedEcu
from . import theme

SIM_ECU = "Simulated ECU (try it without hardware)"
RESEND_MS = 2000      # re-send the running test so the ECU's own timer doesn't end it (inferred)


class ActuatorDialog(QDialog):
    """Pick a port, then run one actuator test at a time, or clear the stored codes. Key on, engine off."""

    def __init__(self, parent, ports: list[str], busy: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Actuator tests and clear codes")
        self.resize(560, 560)
        self.link: drb.Drb | None = None
        self.running = 0
        lay = QVBoxLayout(self)
        intro = QLabel("Uses the DRB link on the logger cable at 7812 baud. <b>Key on, engine off</b>: the ECU "
                       "refuses both with the engine running. Traced from the firmware, not yet tried on a car.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.addItems([p for p in ports if not p.lower().startswith(("(sim", "simulated"))] + [SIM_ECU])
        form.addRow("Port", self.port)
        lay.addLayout(form)
        self.list = QListWidget()
        for t in drb.TESTS:
            it = QListWidgetItem(f"{t.name}" + (f"   ({t.risky})" if t.risky else ""))
            it.setData(Qt.UserRole, t.sub)
            self.list.addItem(it)
        self.list.setCurrentRow(0)
        lay.addWidget(self.list, 1)
        self.allow = QCheckBox("Allow tests that fire the coil, pulse injectors or run the fuel pump")
        lay.addWidget(self.allow)
        row = QHBoxLayout()
        self.start_btn = QPushButton("Start test")
        self.start_btn.clicked.connect(self.start)
        self.stop_btn = QPushButton("Stop test")
        self.stop_btn.clicked.connect(self.stop)
        self.clear_btn = QPushButton("Clear stored codes")
        self.clear_btn.setToolTip("Sends the DRB clear command 25 times; the ECU erases the list on the last one")
        self.clear_btn.clicked.connect(self.clear_codes)
        for b in (self.start_btn, self.stop_btn, self.clear_btn):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.bb = bb
        self._clearing = False
        self.timer = QTimer(self)
        self.timer.setInterval(RESEND_MS)
        self.timer.timeout.connect(self._keep_going)
        if busy:
            for w in (self.start_btn, self.clear_btn):
                w.setEnabled(False)
            self._say(busy, "warn")
        self._buttons()

    def _say(self, text: str, state: str = ""):
        c = theme.colors()
        self.status.setStyleSheet(f"color:{c[state]}" if state else "")
        self.status.setText(text)

    def _buttons(self):
        self.stop_btn.setEnabled(bool(self.running))

    def _open(self) -> drb.Drb:
        if self.link is None:
            name = self.port.currentText()
            if name == SIM_ECU:
                port = SimulatedEcu()
                port.ram[0x24:0x26] = bytes([0x08, 0x02])   # two stored codes to clear
            else:
                import serial
                port = serial.Serial(name, drb.LOW_BAUD, timeout=0.5)
            self.link = drb.Drb(port, settle=0.0 if name == SIM_ECU else 0.15)
        return self.link

    def start(self):
        it = self.list.currentItem()
        if not it:
            return
        t = drb.BY_SUB[it.data(Qt.UserRole)]
        if t.risky and t.sub in (0x01, 0x04, 0x05, 0x0A, 0x14) and not self.allow.isChecked():
            self._say(f"{t.name} {t.risky}. Tick the box above to allow it.", "warn")
            return
        try:
            if self.running:
                self._open().stop()
            ok = self._open().actuator(t.sub)
        except Exception as e:
            self._fail(e)
            return
        if ok:
            self.running = t.sub
            self.timer.start()
            self._say(f"Running: {t.name}. Stop test ends it.", "good")
        else:
            self.running = 0
            self.timer.stop()
            self._say("The ECU refused the test: is the engine stopped (key on, engine off)?", "bad")
        self._buttons()

    def _keep_going(self):
        if not self.running:
            return
        try:
            alive = self._open().keep_alive(self.running)
        except Exception as e:
            self._fail(e)
            return
        if not alive:
            # the repeat stream carries only idle 0x00: the ECU expired or refused the test
            self.running = 0
            self.timer.stop()
            self._say("The ECU is no longer running the test.", "warn")
            self._buttons()

    def stop(self):
        self.timer.stop()
        was, self.running = self.running, 0
        if was and self.link:
            try:
                self.link.stop()
            except Exception as e:
                self._fail(e)
                return
        self._say("Stopped.")
        self._buttons()

    def clear_codes(self):
        self.stop()
        # the 25 sends keep the window responsive, so nothing else may use the link meanwhile
        locked = (self.start_btn, self.stop_btn, self.clear_btn, self.bb)
        was = [w.isEnabled() for w in locked]
        for w in locked:
            w.setEnabled(False)
        self._clearing = True
        try:
            self._open().clear_codes(lambda n: (self._say(f"Clearing... {n}/25"), QApplication.processEvents()))
        except Exception as e:
            self._fail(e)
            return
        finally:
            self._clearing = False
            for w, on in zip(locked, was):
                w.setEnabled(on)
            self._buttons()
        self._say("Stored fault codes cleared.", "good")

    def _fail(self, e: Exception):
        self.timer.stop()
        self.running = 0
        self._close_link()
        self._say(f"{e}" if isinstance(e, LinkError) else f"{type(e).__name__}: {e}", "bad")
        self._buttons()

    def _close_link(self):
        if self.link:
            try:
                self.link.port.close()
            except Exception:       # closing a port that may already be gone
                pass
        self.link = None

    def done(self, r):
        if self._clearing:      # Esc / window close mid-clear: finish the clear first
            return
        self.stop()
        self._close_link()
        super().done(r)
