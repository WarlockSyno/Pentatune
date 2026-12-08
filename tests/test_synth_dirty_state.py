"""The edited marker follows "differs from the saved file" (windows-smoke-2026-12 #04): undo back to the saved
state is clean, redo is edited again, an edit that puts the old value back is clean, and a tune with no file on
disk to compare to stays edited. Synthetic tune, offscreen Qt."""
import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def window(tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "settings"))
    app = QApplication.instance() or QApplication([])
    from tsmec.app.main import MainWindow
    w = MainWindow()
    w.review_act.setChecked(False)
    yield w, app
    w.tune.dirty = False
    w.close()


def _edit(w, raw):
    cal = w.tune.cal
    t = cal.by_name["MPSHFT"]
    with cal.edit("test"):
        cal.set_raw(t, 0, raw)
    w.tune._changed("MPSHFT")


def _starred(w):
    return " *" in w.windowTitle()


def test_undo_to_the_saved_state_clears_the_marker_and_redo_sets_it(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    assert not w.tune.dirty and not _starred(w)
    _edit(w, w.tune.cal.by_name["MPSHFT"].data[0].value ^ 0x10)
    assert w.tune.dirty and _starred(w)
    w.tune.undo()
    assert not w.tune.dirty and not _starred(w)
    w.tune.undo(redo=True)
    assert w.tune.dirty and _starred(w)


def test_two_edits_need_two_undos(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    v = w.tune.cal.by_name["MPSHFT"].data[0].value
    _edit(w, v ^ 0x10)
    _edit(w, v ^ 0x20)
    w.tune.undo()
    assert w.tune.dirty and _starred(w)
    w.tune.undo()
    assert not w.tune.dirty and not _starred(w)


def test_an_edit_that_restores_the_old_value_is_clean(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    v = w.tune.cal.by_name["MPSHFT"].data[0].value
    _edit(w, v ^ 0x10)
    _edit(w, v)
    assert not w.tune.dirty and not _starred(w)


def test_undo_past_a_save_is_edited_again(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    v = w.tune.cal.by_name["MPSHFT"].data[0].value
    _edit(w, v ^ 0x10)
    w.save()
    assert not w.tune.dirty and not _starred(w)
    w.tune.undo()                       # back to the pre-edit value, which is no longer what is on disk
    assert w.tune.dirty and _starred(w)
    w.tune.undo(redo=True)              # and redo returns to exactly the saved text
    assert not w.tune.dirty and not _starred(w)


def test_a_tune_with_no_file_to_compare_stays_edited(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    w.tune.saved = None
    _edit(w, w.tune.cal.by_name["MPSHFT"].data[0].value ^ 0x10)
    w.tune.undo()
    assert w.tune.dirty and _starred(w)
