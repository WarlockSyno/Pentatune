"""GUI smoke tests on the synthetic tune (tests/synth.py): the main window loads it, flags the planted
faults, opens every kind of table editor, and edits/undoes. Runs without the private fixtures
(offscreen Qt). tests/test_app_smoke.py has the wider tour against the owner's real tune.
"""
import os

import pytest
import synth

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
    w.review_act.setChecked(False)     # the review dialog is modal; tested on its own
    yield w, app
    w.tune.dirty = False
    w.close()


def _findings(w):
    return [w.findings.item(i).text() for i in range(w.findings.count())]


def test_opens_tune_and_flags_the_planted_faults(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    texts = _findings(w)
    assert len(texts) == len(synth.DEFAULT_FAULTS) == 2, texts
    assert any("MPSHFT" in t for t in texts) and any("Fan" in t for t in texts)
    assert w.tune.cal.path == synth_lf and not w.tune.dirty


def test_every_kind_of_table_opens_an_editor(window, synth_lf):
    from PySide6.QtWidgets import QLabel
    w, app = window
    w._load(str(synth_lf))
    names = [t.cname for t in w.tune.cal.tables]
    assert len(names) == len(synth.default_tables())
    for name in names:
        w.tune.show_table(name)
        app.processEvents()
        assert w.tune.editor.widget() is not None, name
        texts = [l.text() for l in w.tune.editor.widget().findChildren(QLabel)]
        assert not any("not decoded" in t for t in texts), name


def test_edit_then_undo_restores_value_and_clears_the_finding(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    cal = w.tune.cal
    t = cal.by_name["MPSHFT"]
    before = t.data[0].value
    with cal.edit("test"):
        cal.set_raw(t, 0, t.yaxis.to_raw(24.0))
    w.tune._changed("MPSHFT")
    assert not any("MPSHFT" in e for e in _findings(w))
    assert w.tune.dirty
    w.tune.undo()
    assert t.data[0].value == before
    assert any("MPSHFT" in e for e in _findings(w))


def test_saving_writes_only_the_edited_token(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    original = synth_lf.read_text(encoding="latin-1")
    cal = w.tune.cal
    cal.set_raw(cal.by_name["MPSHFT"], 0, 200)
    w.tune._changed("MPSHFT")
    cal.save()
    new = synth_lf.read_text(encoding="latin-1")
    changed = [(a, b) for a, b in zip(original.split("\n"), new.split("\n")) if a != b]
    assert len(changed) == 1 and "0x89" in changed[0][0] and "0xC8" in changed[0][1]


def test_fuel_dialog_applies_targets_and_undoes(window, synth_lf):
    from tsmec.app.dialogs import FuelDialog
    w, app = window
    w._load(str(synth_lf))
    cal = w.tune.cal
    before = [d.value for d in cal.by_name["WOTTBL"].data]
    dlg = FuelDialog(w, cal)
    dlg.which.setCurrentIndex(2)           # full throttle
    dlg.f_from.setValue(0)
    dlg.f_to.setValue(60)
    dlg.f_afr.setValue(11.0)
    dlg._fill()
    dlg._apply()
    assert dlg.changed
    assert [d.value for d in cal.by_name["WOTTBL"].data] != before
    w.tune.refresh_all()
    w.tune.undo()
    assert [d.value for d in cal.by_name["WOTTBL"].data] == before


def test_crlf_tune_opens_too(window, tmp_path):
    w, app = window
    p = synth.write_synth_mpt(tmp_path / "crlf.mpt", synth.CRLF)
    w._load(str(p))
    assert len(_findings(w)) == 2
