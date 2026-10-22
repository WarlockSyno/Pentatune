"""Hardware readiness: the hardware check wizard and the pre-flight screen before writing a tune."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                               QHeaderView, QLabel, QListWidget, QListWidgetItem, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from .. import hwcheck
from ..build import checksum
from ..cal import names
from ..cal.diff import diff
from ..cal.parser import CalFile
from ..checks.rules import ERROR, run_all
from ..hw import commands as HW
from ..hw.service import HardwareService
from . import theme

SIM_LOGGER = "Simulated ECU (try it without hardware)"
SIM_OSTRICH = "Simulated Ostrich (try it without hardware)"


def open_folder(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


class HardwareCheckDialog(QDialog):
    """Pick the ECU logger or the Ostrich and a port, run the steps, save the report."""

    def __init__(self, parent, ports: list[str], cal: CalFile | None = None, channels=None,
                 preferred: dict[str, str] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Hardware check")
        self.resize(760, 520)
        self.cal, self.channels, self.report, self.saved_to = cal, channels, None, None
        lay = QVBoxLayout(self)
        intro = QLabel("Checks the first connection one step at a time and stops at the first problem. "
                       "Logger: key on, engine off. Ostrich: plugged into the ECU and USB. "
                       "Nothing is changed on the car; the Ostrich test writes the same bytes back.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.what = QComboBox()
        self.what.addItem("ECU logger (hi-speed serial)", "logger")
        self.what.addItem("Ostrich 2.0", "ostrich")
        self.port = QComboBox()
        self.port.setEditable(True)
        self.ports = ports
        self.preferred = preferred or {}     # kind -> the port auto-detect found for it
        self.what.currentIndexChanged.connect(self._fill_ports)
        form.addRow("Check", self.what)
        form.addRow("Port", self.port)
        lay.addLayout(form)
        self.steps = QListWidget()
        lay.addWidget(self.steps, 1)
        self.result = QLabel("")
        self.result.setWordWrap(True)
        lay.addWidget(self.result)
        row = QHBoxLayout()
        self.run_btn = QPushButton("Run check")
        self.run_btn.clicked.connect(self.run)
        self.folder_btn = QPushButton("Open reports folder")
        self.folder_btn.clicked.connect(lambda: open_folder(hwcheck.reports_dir()))
        row.addWidget(self.run_btn)
        row.addWidget(self.folder_btn)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)
        self._fill_ports()

    def _fill_ports(self, *_):
        self.port.clear()
        sim = SIM_LOGGER if self.what.currentData() == "logger" else SIM_OSTRICH
        self.port.addItems([p for p in self.ports if not p.lower().startswith(("(sim", "simulated"))] + [sim])
        want = self.preferred.get(self.what.currentData(), "")
        if want:
            if self.port.findText(want) < 0:
                self.port.insertItem(0, want)
            self.port.setCurrentIndex(self.port.findText(want))

    def _progress(self, step: hwcheck.Step):
        c = theme.colors()
        it = QListWidgetItem(("✔  " if step.ok else "✘  ") + step.name + (f"\n      {step.detail}" if step.detail else "")
                             + (f"\n      Try: {step.hint}" if step.ok is False and step.hint else ""))
        it.setForeground(QColor(c["good"] if step.ok else c["bad"]))
        self.steps.addItem(it)
        QApplication.processEvents()

    def run(self) -> hwcheck.Report:
        self.steps.clear()
        self.result.setText("Running...")
        QApplication.processEvents()
        kind, port = self.what.currentData(), self.port.currentText().strip()
        sim = port in (SIM_LOGGER, SIM_OSTRICH)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if kind == "logger":
                from ..logger.protocol import SimulatedEcu
                target = SimulatedEcu(bytearray(range(256))) if sim else port
                rep = hwcheck.logger_check(target, self.channels, progress=self._progress,
                                           port_name="simulated ECU" if sim else port)
            else:
                from ..ostrich import SimulatedOstrich, demo_image
                target = SimulatedOstrich(demo_image(self.cal) if self.cal else None) if sim else port
                rep = HardwareService(self).run_blocking(    # its own link, apart from the connected device
                    HW.HardwareCheck(target, self.cal, self._progress, "simulated Ostrich" if sim else port)).report
        finally:
            QApplication.restoreOverrideCursor()
        for s in rep.steps:
            if s.ok is None:
                it = QListWidgetItem("–  " + s.name + "  (not run)")
                it.setForeground(QColor(theme.colors()["muted"]))
                self.steps.addItem(it)
        self.report = rep
        try:
            self.saved_to = hwcheck.save(rep)
            where = f" Report saved to {self.saved_to}"
        except OSError as e:
            self.saved_to, where = None, f" (couldn't save the report: {e})"
        f = rep.failed
        self.result.setText(("<b>All steps passed.</b>" if rep.ok else
                             f"<b>Stopped at: {f.name}.</b> {f.hint}") + where)
        return rep


class PreflightDialog(QDialog):
    """One screen before writing a tune to the car: what changed since the known-good (or saved)
    tune, the safety checks, and the image's checksum and reset vector. One button to go ahead."""

    def __init__(self, parent, action: str, cal: CalFile | None, baseline: CalFile | None, baseline_label: str,
                 image: bytes | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"Pre-flight: {action}")
        self.resize(980, 560)
        lay = QVBoxLayout(self)
        c = theme.colors()
        self.problems: list[str] = []
        checks = QLabel()
        checks.setWordWrap(True)
        lines = []
        if image is not None:
            try:
                ok = checksum.is_valid(image)
                rv = checksum.reset_vector(image)
                lines.append(("✔" if ok else "✘") + f" Checksum {'OK' if ok else 'BAD: the ECU will set fault 53'}")
                rok = checksum.reset_ok(image)
                lines.append(("✔" if rok else "✘") + f" Reset vector {rv:#06x}" + ("" if rok else ": not in ROM, it won't start"))
                if not ok:
                    self.problems.append("checksum")
                if not rok:
                    self.problems.append("reset vector")
            except ValueError as e:
                lines.append(f"✘ {e}")
                self.problems.append("image size")
        else:
            lines.append("• Checksum and reset vector are checked by the build itself")
        findings = run_all(cal) if cal else []
        errors = [f for f in findings if f.severity == ERROR]
        lines.append(("✘" if errors else "✔") + f" Safety checks: {len(errors)} error(s), "
                     f"{len(findings) - len(errors)} warning(s)")
        lines += [f"     ⛔ {f.message}" for f in errors]
        if errors:
            self.problems.append("safety errors")
        checks.setText("<br>".join(l.replace("  ", "&nbsp;&nbsp;") for l in lines))
        lay.addWidget(checks)
        rows = [d for d in diff(baseline, cal) if d.status != "only in this"] if cal and baseline else []
        head = QLabel(f"<b>The open tune: {len(rows)} table(s) differ from {baseline_label}</b>" if baseline else
                      "<b>No known-good or saved tune to compare with.</b> File > Mark as known good after a good run.")
        lay.addWidget(head)
        self.grid = QTableWidget(len(rows), 3)
        self.grid.setHorizontalHeaderLabels(["Table", baseline_label.capitalize() if baseline else "Before", "Now"])
        self.grid.setEditTriggers(QTableWidget.NoEditTriggers)
        self.grid.setColumnWidth(0, 230)
        self.grid.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.grid.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        for r, d in enumerate(rows):
            t = cal.by_name.get(d.cname)
            for col, text in enumerate((f"{d.cname}  {names.display_name(t)}" if t else d.cname, d.a, d.b)):
                self.grid.setItem(r, col, QTableWidgetItem(text))
        self.grid.resizeRowsToContents()
        lay.addWidget(self.grid, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.go = bb.addButton(action, QDialogButtonBox.AcceptRole)
        if self.problems:
            self.go.setText(f"{action} anyway")
            self.go.setStyleSheet(f"color:{c['bad']};font-weight:bold")
            warn = QLabel(f"<b style='color:{c['bad']}'>Problems: {', '.join(self.problems)}.</b> "
                          "Only go ahead if you know why.")
            lay.addWidget(warn)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
