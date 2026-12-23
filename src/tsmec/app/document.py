"""The document half of the main window: open, load, save, restore points, compare, known good.
The methods live on a mixin MainWindow inherits, so every one of them stays reachable exactly as before."""
from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)

from .. import APP_NAME, __version__
from ..cal import binimage, history, meta, names
from ..cal.diff import diff
from ..cal.model import Kind
from ..cal.parser import CalFile
from . import crash, commands, startpage
from .settings import str_list
from .tunetab import CompareDialog

PROMPT_MAX_WIDTH = 900      # ~2/3 of a 1366 px laptop screen; a long file name never widens the prompt
PROMPT_MAX_HEIGHT = 720     # an expanded 40-table diff scrolls, it does not grow the prompt
PROMPT_ROWS = 4             # change rows shown before the "+ N more" expander
PROMPT_ROW_WIDTH = 560      # elide width for a change row (the full text rides in the tooltip)
PROMPT_NAME_WIDTH = 520     # elide width for the file name (middle elide keeps the .mpt tail visible)


def _elide(text: str, label: QLabel, width: int, mode=Qt.ElideRight) -> str:
    """Cut variable text to one line of `width` px, keep the full text in the tooltip. Every
    variable-text field in these dialogs degrades by eliding, never by growing the dialog."""
    shown = label.fontMetrics().elidedText(text, mode, width)
    label.setText(shown)
    label.setToolTip(text)
    return shown


def _cell_text(t, raw: int) -> str:
    """One cell as the grid shows it: the engineering value on the table's axis at the grid's
    decimals, a choice's name, or raw hex when the table has no scale to show it through."""
    try:
        if t.kind == Kind.CHOICE:
            for option, value in t.choice_options():
                if value == raw:
                    return option
        ax = t.yaxis or t.xaxis
        if ax is not None and t.kind in (Kind.SCALAR, Kind.WORD, Kind.ARRAY, Kind.CURVE, Kind.WCURVE):
            rmax = 0xFFFF if t.kind == Kind.WORD else 0xFF
            step = abs(ax.to_eng(ax.lo + (ax.hi - ax.lo) / rmax) - ax.to_eng(ax.lo)) if rmax else 0.0
            dec = max(0, min(4, math.ceil(-math.log10(step) - 1e-9))) if step > 0 else 2
            return f"{ax.to_eng(raw, rmax):.{dec}f}"
    except Exception:
        pass
    return f"0x{raw & 0xFFFF:X}"


class UnsavedChangesDialog(QDialog):
    """The rich unsaved-changes prompt (#55): names the tune, lists what changed since the last
    save (table, display name, cell count, one was → now value per table), says a snapshot of the
    tune as it is now will be kept in History on save, and owns the honest failure path. Every
    _maybe_save() caller (close, open another tune, open a BIN) shows this same prompt."""

    def __init__(self, parent):
        super().__init__(parent)
        self.chosen = "cancel"
        self.setWindowTitle("Unsaved changes")
        self.setFixedWidth(PROMPT_MAX_WIDTH)   # hard cap: min AND max, so wide system fonts (Windows) cannot push past it
        self.setMaximumHeight(PROMPT_MAX_HEIGHT)
        tune = parent.tune
        cal = tune.cal
        name = cal.path.name if cal and cal.path and cal.path.name else ""
        self.untitled = not name
        lay = QVBoxLayout(self)

        to = QLabel("Save changes to")
        self.name_label = QLabel()
        tail = QLabel("before closing?")
        if name:
            self._name = name
            _elide(name, self.name_label, PROMPT_NAME_WIDTH, Qt.ElideMiddle)
        else:
            self._name = "this tune"
            self.name_label.setText("this tune")
        self.name_label.setMaximumWidth(PROMPT_NAME_WIDTH)
        self.title_labels = [to, self.name_label, tail]
        head = QHBoxLayout()
        for lab in self.title_labels:
            head.addWidget(lab)
        tail.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        to.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        lay.addLayout(head)

        base = self._diff_base(cal, tune)
        changes = history.table_changes(cal, base) if cal is not None and base is not None else []
        self.rows: list[QLabel] = []
        rows_box = QVBoxLayout()
        rows_box.setSpacing(2)
        for cname, n, was, now in changes:
            t = cal.by_name[cname]
            text = (f"{cname} - {names.display_name(t)}: {n} cell{'s' if n != 1 else ''}, "
                    f"{_cell_text(t, was)[:24]} → {_cell_text(t, now)[:24]}")
            lab = QLabel()
            _elide(text, lab, PROMPT_ROW_WIDTH)
            lab.setMaximumWidth(PROMPT_ROW_WIDTH)
            self.rows.append(lab)
            rows_box.addWidget(lab)
        for lab in self.rows[PROMPT_ROWS:]:
            lab.hide()
        hidden = max(0, len(self.rows) - PROMPT_ROWS)
        self.expander = QPushButton(f"+ {hidden} more…")
        self.expander.setFlat(True)
        self.expander.setVisible(hidden > 0)
        self.expander.setToolTip("Show every changed table")
        self.expander.clicked.connect(self._expand)
        rows_box.addWidget(self.expander)
        rows_box.addStretch(1)
        inner = QWidget()
        inner.setLayout(rows_box)
        self.rows_area = QScrollArea()
        self.rows_area.setWidgetResizable(True)
        self.rows_area.setFrameShape(QFrame.NoFrame)
        self.rows_area.setWidget(inner)
        if self.rows:
            self.rows_area.setMaximumHeight(30 * min(len(self.rows), PROMPT_ROWS))
        else:
            self.rows_area.hide()
        lay.addWidget(self.rows_area)

        self.other_label = QLabel()
        if base is None:
            text = "Changed since it was opened (nothing saved to compare with yet)."
        else:
            text = "Other settings changed (no table values - header, notes or flags)."
        self.other_label.setVisible(not changes)
        _elide(text, self.other_label, PROMPT_ROW_WIDTH)
        lay.addWidget(self.other_label)

        self.snapshot_line = QLabel("A snapshot of the tune as it is now will be kept in History when "
                                    "you save - Discard still lets you recover this state from File > History.")
        self.snapshot_line.setWordWrap(True)
        lay.addWidget(self.snapshot_line)

        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        lay.addWidget(self.error_label)

        btns = QHBoxLayout()
        self.save_btn = QPushButton("Save as..." if self.untitled else "Save")
        self.save_btn.setDefault(True)
        self.save_as_btn = QPushButton("Save as...")
        self.save_as_btn.hide()
        self.discard_btn = QPushButton("Discard")
        self.cancel_btn = QPushButton("Cancel")
        self.save_btn.clicked.connect(lambda: self._pick("save"))
        self.save_as_btn.clicked.connect(lambda: self._pick("save_as"))
        self.discard_btn.clicked.connect(lambda: self._pick("discard"))
        self.cancel_btn.clicked.connect(lambda: self._pick("cancel"))
        btns.addStretch(1)
        for b in (self.save_btn, self.save_as_btn, self.discard_btn, self.cancel_btn):
            btns.addWidget(b)
        lay.addLayout(btns)

    @staticmethod
    def _diff_base(cal, tune):
        """What the change list diffs against: the newest snapshot in History (the last save), or,
        when there is none yet, the file as it was loaded. None for a tune never saved anywhere."""
        try:
            snaps = history.snapshots(cal.path)
        except (OSError, ValueError):   # no path at all (a tune never saved anywhere)
            snaps = []
        return snaps[0] if snaps else tune.saved

    def _pick(self, choice: str):
        self.chosen = choice
        self.done(QDialog.Accepted if choice != "cancel" else QDialog.Rejected)

    def _expand(self):
        for lab in self.rows:
            lab.show()
        self.expander.hide()
        # the "+ N more" expander absorbs overflow: an internal scroll, never an unbounded prompt
        self.rows_area.setMaximumHeight(PROMPT_MAX_HEIGHT - 400)

    def mark_save_failed(self, msg: str):
        """A failed save keeps this prompt open: an error line plus a Save as... affordance,
        instead of silently not closing."""
        self.error_label.setText(msg)
        self.error_label.setVisible(True)
        self.save_as_btn.setVisible(True)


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
        if path and self._tune_swap_guard("open another calibration"):
            self._load(path)

    def close_cal(self):
        """File > Close calibration (Ctrl+W): back to the start page, and the next launch opens
        nothing. Never writes the tune and never touches the recent list — its only disk writes
        are the session keys it removes, so startup has no last_cal to reopen."""
        if not self.tune.cal:
            return
        if not self._maybe_save():
            return          # cancelled or the save failed: the tune stays exactly as it was
        if not self._tune_swap_guard("close the calibration"):
            return          # a device is still serving this tune: the user keeps it loaded
        crash.crumb(f"closed tune {self.tune.cal.path.name}")
        self._unload_tune()

    def _tune_swap_guard(self, action: str) -> bool:
        """Shared gate for every path that swaps or abandons a tune while a device is connected
        (Close calibration, Open calibration..., Open BIN as template): the device keeps serving
        the last-uploaded image whatever the editor shows, so say so once and let the user decide.
        True = carry on. No tune open means nothing is being abandoned, so no warning. Quit is not
        a caller: closing the window disconnects the device anyway."""
        if self.tune.cal is None:
            return True
        info = self._hw_info()
        if info is None:
            return True
        box = QMessageBox(QMessageBox.Question, "Device still connected",
                          f"The {info.name} is still connected and serving this tune's last-uploaded "
                          f"image.\n\n{action.capitalize()} anyway?", parent=self)
        proceed = box.addButton(f"{action.split()[0].capitalize()} anyway", QMessageBox.AcceptRole)
        cancel = box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is proceed

    def _unload_tune(self):
        """The inverse of _loaded(): every consumer back to its no-tune state, then the start page.
        Keeps the recent list (the way back), the ASM/port/unit settings, any device connection and
        any live log or replay; wipes the per-session state (a close is a clean slate)."""
        self.tune.unload()
        self.log.set_cal(None)
        self.analyze.hist.set_cal(None)
        self.undo_panel.set_cal(None)
        self.tuning_act.setChecked(False)
        for key in ("last_cal", "ui/last_cal_path", "ui/pinned", "ui/last_table"):
            self.settings.remove(key)
        self._title()
        self._sync_hardware_ui()
        # follow mode off without set_follow()'s set_live() side path (the tune is gone; _follow
        # guards on self.cal, but the combo and the radio must move too)
        self.follow_box.setCurrentIndex(self.follow_box.findData("off"))
        self.follow_acts["off"].setChecked(True)
        self.show_start_page()
        self.statusBar().showMessage("No calibration open")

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
        if not self._tune_swap_guard("open a BIN as a new tune"):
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
        """The same rich prompt for every caller (close, open another tune, open a BIN): it names
        the tune, lists what changed since the last save, and mentions the History snapshot. True
        when it is safe to carry on (saved, or the user chose Discard); False on Cancel or a failed
        save, which keeps the prompt open with an error line and keeps the edits."""
        if not self.tune.dirty:
            return True
        dlg = UnsavedChangesDialog(self)
        while True:
            dlg.exec()
            if dlg.chosen == "save":
                if self.save():
                    return True
                dlg.mark_save_failed("The save didn't finish - your edits are still open. "
                                     "Use Save as... to pick another name or place.")
                continue
            if dlg.chosen == "save_as":
                self.save_as()
                if not self.tune.dirty:
                    return True
                continue            # the file dialog was cancelled: back to the prompt
            return dlg.chosen == "discard"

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
