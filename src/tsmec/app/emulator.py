"""Emulator tab: run the firmware's own routines against the open tune."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QComboBox, QCompleter, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSplitter,
                               QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from .widgets import GridView

INTRO = ("Assembles the open tune into the firmware (built-in assembler, no ASxxxx needed) and runs the ECU's own "
         "routines on a 68HC11 interpreter. Routine level only: you set the RAM inputs; there are no interrupts, "
         "timers or sensors yet.")


class EmulatorTab(QWidget):
    def __init__(self, asm_path, cal):
        super().__init__()
        self.asm_path, self.cal = asm_path, cal       # callables
        self.fw = None
        lay = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        lay.addWidget(intro)
        row = QHBoxLayout()
        self.load_btn = QPushButton("Assemble tune into firmware")
        self.load_btn.clicked.connect(self.load)
        self.state = QLabel("Not assembled yet.")
        row.addWidget(self.load_btn)
        row.addWidget(self.state, 1)
        lay.addLayout(row)
        tabs = QTabWidget()
        scroll = QScrollArea()           # ticket 36: the Emulator page scrolls inside itself instead
        scroll.setWidgetResizable(True)  # of raising the whole window's minimum past a laptop
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(tabs)
        lay.addWidget(scroll, 1)

        spark = QWidget()
        sl = QVBoxLayout(spark)
        r = QHBoxLayout()
        self.which = QComboBox()
        self.which.addItems(["Full throttle", "Part throttle"])
        go = QPushButton("Run SparkAdvance over rpm x MAP")
        go.clicked.connect(self.spark)
        r.addWidget(self.which)
        r.addWidget(go)
        r.addStretch(1)
        sl.addLayout(r)
        self.spark_msg = QLabel("Runs the firmware's SparkAdvance at each grid point (warm, no knock, no nitrous) and "
                                "compares it with the Tune tab's timing view.")
        self.spark_msg.setWordWrap(True)
        sl.addWidget(self.spark_msg)
        self.grid = GridView("{:.1f}", "Spark (deg)")
        sl.addWidget(self.grid, 1)
        tabs.addTab(spark, "Spark check")

        run = QWidget()
        rl = QVBoxLayout(run)
        r = QHBoxLayout()
        self.routine = QComboBox()
        self.routine.setEditable(True)
        self.routine.setMinimumWidth(320)
        self.routine.setInsertPolicy(QComboBox.NoInsert)
        self.outputs = QLineEdit(placeholderText="Outputs to show, e.g. CalculatedSparkAdvance")
        go = QPushButton("Run")
        go.clicked.connect(self.run)
        for w in (QLabel("Routine"), self.routine, self.outputs, go):
            r.addWidget(w)
        rl.addLayout(r)
        split = QSplitter()
        self.inputs = QTableWidget(8, 2)
        self.inputs.setHorizontalHeaderLabels(["RAM input", "Value (0-255)"])
        self.inputs.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.out = QPlainTextEdit(readOnly=True)
        split.addWidget(self.inputs)
        split.addWidget(self.out)
        rl.addWidget(split, 1)
        tabs.addTab(run, "Run a routine")
        self._preset()

    def _preset(self):
        self.routine.setEditText("SparkAdvance_TempAboveTMPSWP")
        self.outputs.setText("CalculatedSparkAdvance")
        for i, (k, v) in enumerate((("EngineRpm_HB", "125"), ("MapValue", "116"), ("BitFlags_4f", "0x81"))):
            self.inputs.setItem(i, 0, QTableWidgetItem(k))
            self.inputs.setItem(i, 1, QTableWidgetItem(v))

    def load(self) -> bool:
        from ..emu.firmware import Firmware
        cal, asm = self.cal(), self.asm_path()
        if not cal:
            QMessageBox.information(self, "Emulator", "Open a calibration first.")
            return False
        if not asm or not Path(asm).exists():
            QMessageBox.information(self, "Emulator", "Set the firmware ASM in File > Settings first.")
            return False
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.fw = Firmware(asm, cal)
        except Exception as e:
            QMessageBox.critical(self, "Emulator", f"Couldn't assemble: {e}")
            return False
        finally:
            QApplication.restoreOverrideCursor()
        names = self.fw.routines()
        cur = self.routine.currentText()
        self.routine.clear()
        self.routine.addItems(names)
        self.routine.setEditText(cur)
        comp = QCompleter(names)
        comp.setCaseSensitivity(Qt.CaseInsensitive)
        comp.setFilterMode(Qt.MatchContains)
        self.routine.setCompleter(comp)
        self.state.setText(f"Assembled {Path(asm).name} with {cal.path.name}: {len(names)} routines. "
                           "Re-assemble after editing the tune.")
        return True

    def spark(self):
        from ..emu.firmware import spark_check
        if not self.fw and not self.load():
            return
        cal = self.cal()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            sc = spark_check(self.fw, cal, full=self.which.currentIndex() == 0)
        except Exception as e:
            QMessageBox.critical(self, "Emulator", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()
        rows = list(range(len(sc.map_psi)))[::-1]
        z = [[sc.firmware[r][c] for c in range(len(sc.rpm))] for r in rows]
        tips = {}
        for i, r in enumerate(rows):
            for c in range(len(sc.rpm)):
                if sc.firmware[r][c] != sc.model[r][c]:
                    tips[(i, c)] = f"Firmware {sc.firmware[r][c]:.1f}°, suite model {sc.model[r][c]:.1f}°"
        self.grid.set_grid([f"{sc.map_psi[r]:+.0f} psi" for r in rows], [f"{x:.0f}" for x in sc.rpm], z, tips)
        bad = sc.mismatches
        n = len(sc.rpm) * len(sc.map_psi)
        self.spark_msg.setText(f"The firmware and the suite's timing model agree at all {n} points." if not bad else
                               f"{len(bad)} of {n} points differ (hover a cell). First: {bad[0][0]:.0f} rpm, "
                               f"{bad[0][1]:+.0f} psi: firmware {bad[0][2]:.1f}°, model {bad[0][3]:.1f}°.")

    def run(self):
        if not self.fw and not self.load():
            return
        inputs = {}
        for i in range(self.inputs.rowCount()):
            k, v = self.inputs.item(i, 0), self.inputs.item(i, 1)
            if k and k.text().strip():
                try:
                    inputs[k.text().strip()] = int((v.text() if v else "0").strip(), 0)
                except ValueError:
                    QMessageBox.warning(self, "Emulator", f"{k.text()}: value must be a number (12, 0x0C, 0b1100).")
                    return
        outs = [o.strip() for o in self.outputs.text().replace(",", " ").split() if o.strip()]
        try:
            r = self.fw.run(self.routine.currentText().strip(), inputs, outs)
        except Exception as e:  # unknown symbol, unimplemented opcode, runaway loop
            self.out.setPlainText(f"Stopped: {e}")
            return
        lines = [f"Returned after {r.steps} instructions.", ""]
        lines += [f"{k} = {v} (0x{v:02X})" for k, v in r.ram.items()]
        lines += ["", "RAM writes, in order:"] + [f"  {n} <- {v} (0x{v:02X})" for n, v in r.writes[:200]]
        self.out.setPlainText("\n".join(lines))
