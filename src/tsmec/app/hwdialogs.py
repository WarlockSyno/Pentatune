"""Hardware readiness: the hardware check wizard and the pre-flight screen before writing a tune."""
from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from .. import hwcheck
from ..build import checksum
from ..cal import names
from ..cal.diff import TableDiff, diff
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
                rep = HardwareService().run_blocking(    # its own link, apart from the connected device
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


def _image_diff_rows(cal: CalFile, baseline: CalFile, image: bytes) -> list[TableDiff]:
    """Diff rows of the outgoing image against the baseline: a throwaway copy of the open tune with
    each table's values replaced by the ones decoded out of the image bytes (`editstate.image_values`,
    the same decode the live sync uses), so the grid is what would actually be written."""
    import copy

    from ..cal import editstate
    vals = editstate.image_values(cal, image)
    clone = copy.deepcopy(cal)
    for t in clone.tables:
        for i, v in enumerate(vals.get(t.cname, [])):
            if i < len(t.data) and t.data[i].value != v:
                clone.set_raw(t, i, v)
    return [d for d in diff(baseline, clone) if d.status != "only in this"]


def build_stopped_box(parent, detail: str) -> QMessageBox:
    """The 'Build stopped' box: the safe answer (No) is both the default and the Escape button, so
    Enter and Escape both refuse the force-build. The override stays a deliberate mouse click on Yes."""
    box = QMessageBox(QMessageBox.Icon.Warning, "Build stopped", f"{detail}\n\nBuild anyway?",
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    box.setEscapeButton(QMessageBox.StandardButton.No)
    return box


class PreflightDialog(QDialog):
    """One screen before writing a tune to the car: what the OUTGOING image (or, for Build BIN, the
    open tune the BIN will be built from) changes since the known-good (or saved) tune, the safety
    checks, the image's checksum and reset vector, and the destination. One button to go ahead.

    Fail closed (tickets 33/34):
    - With problems, Cancel is the default button, so Enter and Escape both cancel; the "... anyway"
      override is never the default and stays disabled until the explicit checkbox is ticked.
    - Problem classes: `checksum`, `reset vector` and `safety errors` are overridable that way;
      `image size` (a structurally invalid image) is BLOCKING — the override never enables.
    - When an image is given, the diff grid shows the image's own values against the baseline; the
      open tune's unsaved edits are listed separately as local-only."""

    BLOCKING = ("image size",)       # problem classes no amount of intent may override

    def showEvent(self, event):
        super().showEvent(event)
        # QDialogButtonBox re-picks a default button while showing; re-apply ours afterwards so
        # Enter lands on Cancel (problems) or the action itself (clean), never on "... anyway".
        self.cancel.setDefault(not self.problems)
        self.go.setDefault(not self.problems)

    def __init__(self, parent, action: str, cal: CalFile | None, baseline: CalFile | None, baseline_label: str,
                 image: bytes | None = None, image_name: str | None = None, destination: str | None = None):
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
            lines.append(f"Image: {image_name or 'the chosen image'} — {len(image):,} bytes, "
                         f"SHA-256 {hashlib.sha256(image).hexdigest()[:16]}…")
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
        if destination:
            lines.append(f"• Destination: {destination} — its current contents are not read back here")
        findings = run_all(cal) if cal else []
        errors = [f for f in findings if f.severity == ERROR]
        lines.append(("✘" if errors else "✔") + f" Safety checks: {len(errors)} error(s), "
                     f"{len(findings) - len(errors)} warning(s)")
        lines += [f"     ⛔ {f.message}" for f in errors]
        if errors:
            self.problems.append("safety errors")
        checks.setText("<br>".join(l.replace("  ", "&nbsp;&nbsp;") for l in lines))
        lay.addWidget(checks)

        # The diff section: what the outgoing image changes, not what the open tune edited.
        rows: list[TableDiff] = []
        if image is not None and cal and baseline and len(image) == checksum.ROM_SIZE:
            rows = _image_diff_rows(cal, baseline, image)
        elif cal and baseline:
            rows = [d for d in diff(baseline, cal) if d.status != "only in this"]
        if image is not None:
            if baseline:
                subject = (image_name or "the image").capitalize()
                head_text = (f"<b>{subject}: {len(rows)} table(s) differ from {baseline_label}</b>" if rows else
                             f"<b>{subject}: no table differs from {baseline_label}</b>")
            else:
                head_text = ("<b>No known-good or saved tune to compare with.</b> "
                             "File > Mark as known good after a good run.")
        else:
            head_text = (f"<b>The open tune (what the BIN will be built from): {len(rows)} table(s) differ "
                         f"from {baseline_label}</b>" if baseline else
                         "<b>No known-good or saved tune to compare with.</b> "
                         "File > Mark as known good after a good run.")
        head = QLabel(head_text)
        lay.addWidget(head)
        self.grid = QTableWidget(len(rows), 3)
        self.grid.setHorizontalHeaderLabels(["Table", baseline_label.capitalize() if baseline else "Before",
                                             "In the image" if image is not None else "Now"])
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
        # Open-tune edits that are not in the outgoing image: separate section, clearly local-only.
        if image is not None and cal and baseline:
            in_image = {d.cname for d in rows}
            local = [d for d in diff(baseline, cal) if d.status != "only in this" and d.cname not in in_image]
            if local:
                local_lbl = QLabel("<b style='color:" + c["muted"] + "'>Local edits not included in this "
                                   "write:</b> " + "; ".join(f"{d.cname} '{d.a}' → '{d.b}'" for d in local)
                                   + " — they live in the open tune only; save and rebuild to include them.")
                local_lbl.setWordWrap(True)
                lay.addWidget(local_lbl)

        # Fail closed: the override never rides on Enter, and a blocking problem disables it entirely.
        blocking = [p for p in self.problems if p in self.BLOCKING]
        overridable = [p for p in self.problems if p not in self.BLOCKING]
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.cancel = bb.button(QDialogButtonBox.Cancel)
        self.go = bb.addButton(action, QDialogButtonBox.AcceptRole)
        self.confirm: QCheckBox | None = None
        if self.problems:
            self.go.setText(f"{action} anyway")
            self.go.setStyleSheet(f"color:{c['bad']};font-weight:bold")
            if overridable:
                self.confirm = QCheckBox(f"I have read the problems above; {action.lower()} anyway.")
                self.confirm.setChecked(False)
                self.go.setEnabled(False)
                self.confirm.toggled.connect(lambda on: self.go.setEnabled(bool(on) and not blocking))
                lay.addWidget(self.confirm)
            warn_text = f"<b style='color:{c['bad']}'>Problems: {', '.join(self.problems)}.</b> " \
                        "Only go ahead if you know why."
            if blocking:
                warn_text += " A structurally invalid image is blocked and cannot be overridden."
            lay.addWidget(QLabel(warn_text))
        if blocking:
            self.go.setEnabled(False)
        self.go.setDefault(False)
        if self.problems:
            self.go.setAutoDefault(False)
            self.cancel.setDefault(True)      # Enter and Escape both cancel
        else:
            self.go.setAutoDefault(True)      # unchanged clean behaviour: Enter goes ahead
            self.go.setDefault(True)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
