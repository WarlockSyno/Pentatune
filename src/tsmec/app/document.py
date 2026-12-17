"""The document half of the main window: open, load, save, restore points, compare, known good.
The methods live on a mixin MainWindow inherits, so every one of them stays reachable exactly as before."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from .. import APP_NAME, __version__
from ..cal import binimage, meta
from ..cal.diff import diff
from ..cal.parser import CalFile
from . import crash, commands, startpage
from .settings import str_list
from .tunetab import CompareDialog


class DocumentMixin:
    """Document lifecycle for the main window, moved verbatim out of MainWindow."""

    def review_before_save(self) -> bool:
        """Show what's about to be saved. False if the user cancels."""
        tune = self.tune
        if not self.review_act.isChecked() or not tune.saved or not tune.changed_tables():
            return True
        dlg = commands.ReviewDialog(self, tune.saved, tune.cal, meta.revision_notes(tune.cal) is not None)
        dlg.revert.connect(tune._revert)
        if dlg.exec() != QDialog.Accepted:
            return False
        self.apply_review(dlg)
        return True

    def apply_review(self, dlg):
        if dlg.dont.isChecked():
            self.review_act.setChecked(False)
            self.settings.setValue("ui/review_save", False)
        note = dlg.note.toPlainText().strip()
        if note and dlg.note.isEnabled():
            old = (meta.revision_notes(self.tune.cal) or "").rstrip()
            meta.set_revision_notes(self.tune.cal, (old + "\n" if old else "") + f"{datetime.now():%Y-%m-%d}: {note}")

    def known_good(self):
        from ..cal import knowngood
        return knowngood.load(self.tune.cal.path) if self.tune.cal else None

    def _is_known_good(self) -> bool:
        kg = self.known_good()
        return bool(kg) and not diff(kg[0], self.tune.cal)

    def mark_known_good(self, note: str | None = None):
        from ..cal import knowngood
        if not self.tune.cal:
            return
        if note is None:
            from PySide6.QtWidgets import QInputDialog
            note, ok = QInputDialog.getText(self, "Mark as known good",
                                            "What ran fine? (e.g. 3 WOT pulls to 18 psi, no knock)")
            if not ok:
                return
        info = knowngood.mark(self.tune.cal, note)
        self.statusBar().showMessage(f"Marked as known good ({info['marked']}). Pre-flight and Revert to known "
                                     "good now compare against this version.", 6000)

    def revert_known_good(self):
        from ..cal import transfer
        kg = self.known_good()
        if not kg:
            QMessageBox.information(self, "Known good", "No known-good version yet: File > Mark as known good "
                                    "after a run that went well.")
            return
        names_ = [d.cname for d in diff(kg[0], self.tune.cal) if d.status == "changed"]
        if not names_:
            self.statusBar().showMessage("Already the same as the known-good version", 4000)
            return
        transfer.copy_tables(kg[0], self.tune.cal, names_, respect_locks=False)
        self._whole_change(f"Reverted {len(names_)} table(s) to the known-good version "
                           f"({kg[1].get('marked', '?')}); Ctrl+Z to undo")

    def _title(self):
        cal = self.tune.cal
        name = cal.path.name if cal else ""
        self.setWindowTitle(f"{name}{' *' if self.tune.dirty else ''} — {APP_NAME} {__version__}")
        self._sync_tune_ui()

    # ----- file -----
    def open_cal(self):
        if not self._maybe_save():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open calibration", "", "Calibration (*.mpt *.tpl);;All files (*)")
        if path:
            self._load(path)

    def _load(self, path: str):
        try:
            self.tune.load(path)
        except Exception as e:  # show, don't crash, on a malformed file
            QMessageBox.critical(self, "Couldn't open", str(e))
            if str(self.settings.value("last_cal") or "") == path:
                self.settings.remove("last_cal")         # don't retry a file that won't load on every start
            recent = [p for p in str_list(self.settings.value("recent_cals")) if p != path]
            self.settings.setValue("recent_cals", recent)
            return
        crash.crumb(f"opened tune {Path(path).name}")
        self.settings.setValue("last_cal", path)
        recent = [p for p in str_list(self.settings.value("recent_cals")) if p != path]
        self.settings.setValue("recent_cals", [path] + recent[:7])
        self._loaded()

    def _loaded(self):
        cal = self.tune.cal
        model = meta.describe_model(cal)
        self.statusBar().showMessage(f"{cal.path.name}  ·  {len(cal.tables)} tables  ·  {cal.map_bar:g}-bar MAP  ·  "
                                     f"{cal.header.get('mpinjsize', '?')} lb/hr" + (f"  ·  {model}" if model else ""))
        self.log.set_cal(cal)
        self.analyze.hist.set_cal(cal)
        from ..cal import tuningmode
        self.tuning_act.setChecked(tuningmode.is_enabled(cal))
        self.undo_panel.set_cal(cal)
        self._title()
        self._sync_hardware_ui()
        if self._hw_connected():
            self._bind_ostrich()
        self._restore_tune_view()
        if self.tune.editor.widget() is getattr(self, "start_page", None):
            # a tune is open but nothing was restored (first load): never leave the start page
            # in the editor, or its recent-tunes list goes stale under a loaded tune
            card = startpage.TuneCard(cal, self.findings.count())
            card.open_table.connect(self.tune.show_table)
            self.tune.editor.setWidget(card)

    def _template(self, title: str) -> str | None:
        """The open tune, or ask for one, to read a BIN with."""
        if self.tune.cal and not self.tune.dirty:
            r = QMessageBox.question(self, title, f"Use {self.tune.cal.path.name} as the template?\n\nThe template "
                                     "supplies the table layout and names, so it has to match the BIN's firmware.",
                                     QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return None
            if r == QMessageBox.Yes:
                return str(self.tune.cal.path)
        path, _ = QFileDialog.getOpenFileName(self, "Template tune for this BIN", "",
                                              "Calibration (*.mpt *.tpl);;All files (*)")
        return path or None

    def open_bin(self):
        if not self._maybe_save():
            return
        bin_path, _ = QFileDialog.getOpenFileName(self, "Open BIN", "", "ROM image (*.bin);;All files (*)")
        if not bin_path:
            return
        tmpl = self._template("Open BIN")
        if not tmpl:
            return
        try:
            cal, notes = binimage.load(tmpl, bin_path)
        except Exception as e:
            QMessageBox.critical(self, "Couldn't read BIN", str(e))
            return
        self.tune.set_cal(cal, dirty=True)
        self._loaded()
        QMessageBox.information(self, Path(bin_path).name, "\n".join(notes) + f"\n\nSave writes {cal.path.name}; "
                                "use Save as to pick another name.")

    def _restore_point(self, note: str, confirm: bool = False) -> bool:
        """An automatic snapshot (File > History) before or after something big. False when it could not be
        taken (the user is told in the status bar); with `confirm` they are also asked whether to carry on
        without the safety net, and True then means they chose to. True when saved or nothing to snapshot."""
        from ..cal import history
        cal = self.tune.cal
        if not cal or not cal.path:
            return True
        try:
            history.save(cal, note)
            return True
        except OSError as e:
            err = e
        msg = f"No restore point taken ({note}): {err}"
        self.statusBar().showMessage(msg, 15000)
        from . import eventlog
        eventlog.add("alarm", msg)
        if not confirm:
            return False
        return QMessageBox.question(
            self, "No restore point",
            f"{note}: a restore point could not be saved ({err}).\n\nIf you carry on, File > History will not "
            "hold the tune as it is now, so this step cannot be rolled back from there.\n\n"
            "Continue without a restore point?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _snapshot(self):
        from ..cal import history
        try:
            history.save(self.tune.cal)
        except OSError as e:  # read-only folder: saving still worked
            self.statusBar().showMessage(f"Saved, but no snapshot: {e}", 6000)

    def _write_tune(self, path=None) -> bool:
        """Write the tune, keeping a History copy of the file it replaces. False (after telling the user) when
        the write fails; the edits stay open and dirty."""
        from ..cal import history
        cal = self.tune.cal
        target = Path(path or cal.path)
        try:
            history.save_disk(target)      # the bytes on disk now, before they are overwritten
        except OSError:
            pass                           # no snapshot folder: the save itself is what matters
        try:
            cal.save(path)
        except (OSError, UnicodeError) as e:
            QMessageBox.critical(self, "Couldn't save", f"{target.name} was not saved: {e}\n\nYour edits are still "
                                 "open. Free some space or fix the folder's permissions, or use Save as to pick "
                                 "another place.")
            return False
        return True

    def save(self) -> bool:
        """Save the open tune. True when it is on disk (or there was nothing to save); False when the review
        was cancelled or the write failed, so callers must not carry on as if it were saved."""
        if not self.tune.cal:
            return True
        if not self.review_before_save():
            return False
        if not self._write_tune():
            return False
        self._snapshot()
        self.tune.dirty = False
        self.tune.mark_saved()
        self.statusBar().showMessage(f"Saved {self.tune.cal.path.name}", 4000)
        self._title()
        return True

    def save_as(self):
        if not self.tune.cal:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save calibration as", str(self.tune.cal.path), "Calibration (*.mpt *.tpl)")
        if path:
            if not self._write_tune(path):
                return
            self.tune.cal.path = Path(path)
            self._snapshot()
            self.tune.dirty = False
            self.tune.mark_saved()
            self.settings.setValue("last_cal", path)
            self._title()

    def _maybe_save(self) -> bool:
        if not self.tune.dirty:
            return True
        r = QMessageBox.question(self, "Unsaved changes", "Save changes to the calibration?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Cancel:
            return False
        if r == QMessageBox.Save:
            return self.save()
        return True

    def compare(self):
        if not self.tune.cal:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Compare with", str(self.tune.cal.path.parent),
                                              "Calibration or BIN (*.mpt *.tpl *.bin);;All files (*)")
        if not path:
            return
        try:
            if path.lower().endswith(".bin"):  # read with this tune's layout
                other, _ = binimage.load(self.tune.cal.path, path)
                other.path = Path(path)
            else:
                other = CalFile.load(path)
        except Exception as e:
            QMessageBox.critical(self, "Couldn't open", str(e))
            return
        self._compare_with(other)

    def _compare_with(self, other: CalFile):
        dlg = CompareDialog(self, self.tune.cal, other)
        dlg.jump.connect(lambda n: (self.tabs.setCurrentWidget(self.tune), self.tune.show_table(n)))
        dlg.show()
