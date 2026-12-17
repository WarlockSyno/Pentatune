"""Pre-flight write review and fail-closed buttons, on the synthetic tune (tests/synth.py).

Ticket 33: the review must describe the image actually being sent — the chosen BIN's
identity, the destination, a diff of the outgoing bytes against the verified baseline —
and keep open-tune findings in their own section. Ticket 34: with problems present the
dialog fails closed — Cancel is the default, Enter and Escape cancel, the "... anyway"
override is never the default and needs a deliberate checkbox, and a structurally
invalid image (wrong size) cannot be overridden at all. No write is ever submitted
here: a bare PreflightDialog has no hardware behind it, and the assertions are about
dialog state and key results.
"""
import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def tunes(synth_lf):
    """(saved baseline, open tune) — two independent copies of the synthetic .mpt."""
    from tsmec.cal.parser import CalFile
    return CalFile.load(synth_lf), CalFile.load(synth_lf)


def nudge_wottbl(cal):
    from tsmec.cal import tabletools
    tabletools.nudge(cal, cal.by_name["WOTTBL"], [2], 5)


def labels(dlg):
    from PySide6.QtWidgets import QLabel
    return [l.text() for l in dlg.findChildren(QLabel)]


def label_text(dlg):
    return "<br>".join(labels(dlg))


# ---------- ticket 33: the review describes the outgoing image ----------

def test_write_review_describes_the_image_not_the_open_tune(qapp, tunes):
    from tsmec.app.hwdialogs import PreflightDialog
    from tsmec.ostrich import demo_image
    saved, open_cal = tunes
    nudge_wottbl(open_cal)                     # a local edit that is NOT in the BIN
    img = demo_image(saved)                    # the outgoing BIN == the saved baseline
    dlg = PreflightDialog(None, "Write to Ostrich bank 0", open_cal, saved, "the saved file",
                          img, image_name="engine.bin", destination="Ostrich bank 0")
    assert dlg.grid.rowCount() == 0            # nothing outgoing differs from the baseline
    text = label_text(dlg)
    assert "engine.bin" in text                # the chosen file is named
    assert "Ostrich bank 0" in text            # the destination is stated
    assert "not read" in text.lower()          # ...and its contents are explicitly not read
    assert "WOTTBL" in text and "not included in this write" in text   # the edit, labelled local-only
    head = [t for t in labels(dlg) if t.startswith("<b>")][0]
    assert "no table differs" in head.lower()


def test_image_grid_agrees_with_image_values(qapp, tunes):
    from tsmec.app.hwdialogs import PreflightDialog
    from tsmec.cal import editstate
    from tsmec.ostrich import demo_image
    saved, open_cal = tunes
    nudge_wottbl(open_cal)
    img = demo_image(open_cal)                 # the BIN carries the local edit
    dlg = PreflightDialog(None, "Write to Ostrich bank 0", open_cal, saved, "the saved file", img)
    changed = {name for name, vals in editstate.image_values(open_cal, img).items()
               if vals != editstate.cal_values(saved)[name]}
    assert changed == {"WOTTBL"}
    assert dlg.grid.rowCount() == len(changed)
    for r in range(dlg.grid.rowCount()):
        assert dlg.grid.item(r, 0).text().startswith("WOTTBL")
        assert dlg.grid.item(r, 1).text() != dlg.grid.item(r, 2).text()   # before vs image


def test_build_bin_review_keeps_the_build_line_and_labels_the_open_tune(qapp, tunes):
    from tsmec.app.hwdialogs import PreflightDialog
    saved, open_cal = tunes
    nudge_wottbl(open_cal)
    dlg = PreflightDialog(None, "Build BIN", open_cal, saved, "the saved file", None,
                          destination="a new BIN (smec.bin)")
    text = label_text(dlg)
    assert "checked by the build" in text.lower()
    assert "a new BIN (smec.bin)" in text
    assert dlg.grid.rowCount() == 1            # the open-tune edit is what will be built
    assert dlg.grid.item(0, 0).text().startswith("WOTTBL")
    head = [t for t in labels(dlg) if t.startswith("<b>")][0]
    assert "open tune" in head.lower()


# ---------- ticket 34: fail closed ----------

def test_problems_fail_closed_and_enter_escape_cancel(qapp, tunes):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QCheckBox, QDialog
    from tsmec.app.hwdialogs import PreflightDialog
    from tsmec.ostrich import demo_image
    saved, open_cal = tunes
    dlg = PreflightDialog(None, "Write to Ostrich bank 0", open_cal, saved, "the saved file",
                          demo_image(saved))
    assert dlg.problems                        # the synthetic tune trips safety errors on purpose
    assert not dlg.go.isDefault() and not dlg.go.autoDefault()
    assert dlg.cancel.isDefault()
    assert not dlg.go.isEnabled()              # off until the deliberate confirm
    box = dlg.findChild(QCheckBox)
    assert box is not None and not box.isChecked()
    dlg.show()
    assert dlg.cancel.isDefault() and not dlg.go.isDefault()   # still true after the box's show pass
    QTest.keyClick(dlg, Qt.Key_Return)
    assert dlg.result() == QDialog.Rejected    # Enter cancels, it does not write
    dlg.show()
    QTest.keyClick(dlg, Qt.Key_Escape)
    assert dlg.result() == QDialog.Rejected
    box.setChecked(True)                       # the explicit, deliberate override
    assert dlg.go.isEnabled()
    dlg.go.click()                             # a bare dialog: this only closes it, no write exists
    assert dlg.result() == QDialog.Accepted

def test_invalid_image_blocks_the_override(qapp, tunes):
    from PySide6.QtWidgets import QCheckBox
    from tsmec.app.hwdialogs import PreflightDialog
    saved, open_cal = tunes
    dlg = PreflightDialog(None, "Write to Ostrich bank 0", open_cal, saved, "the saved file",
                          bytes(0x7000))
    assert "image size" in dlg.problems        # structurally invalid: blocking class
    assert not dlg.go.isEnabled()
    box = dlg.findChild(QCheckBox)
    if box is not None:
        box.setChecked(True)
    assert not dlg.go.isEnabled()              # still off: blocking cannot be overridden
    assert dlg.cancel.isDefault()


def test_only_blocking_problems_show_no_override_at_all(qapp):
    from tsmec.app.hwdialogs import PreflightDialog
    from PySide6.QtWidgets import QCheckBox
    dlg = PreflightDialog(None, "Write to Ostrich bank 0", None, None, "the saved file", bytes(0x7000))
    assert dlg.problems == ["image size"]
    assert dlg.findChild(QCheckBox) is None
    assert not dlg.go.isEnabled() and dlg.cancel.isDefault()


def test_clean_dialog_keeps_go_as_the_default(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog
    from tsmec.app.hwdialogs import PreflightDialog
    dlg = PreflightDialog(None, "Build BIN", None, None, "the saved file", None)
    assert not dlg.problems
    assert dlg.go.isDefault() and not dlg.cancel.isDefault()
    assert dlg.go.isEnabled() and "anyway" not in dlg.go.text()
    dlg.show()
    assert dlg.go.isDefault() and not dlg.cancel.isDefault()   # still true after the box's show pass
    QTest.keyClick(dlg, Qt.Key_Return)
    assert dlg.result() == QDialog.Accepted


# ---------- ticket 34: the "Build stopped" box stays safe ----------

def test_build_stopped_box_defaults_to_no(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox
    from tsmec.app import hwdialogs
    box = hwdialogs.build_stopped_box(None, "Safety check failed: MPSHFT overboost cut")
    assert box.defaultButton() is box.button(QMessageBox.StandardButton.No)
    assert box.escapeButton() is box.button(QMessageBox.StandardButton.No)
    clicked = []
    box.buttonClicked.connect(lambda b: clicked.append(b))
    box.show()
    QTest.keyClick(box, Qt.Key_Return)
    assert clicked == [box.button(QMessageBox.StandardButton.No)]
    assert box.result() == QMessageBox.StandardButton.No
    box.show()
    QTest.keyClick(box, Qt.Key_Escape)
    assert box.result() == QMessageBox.StandardButton.No
