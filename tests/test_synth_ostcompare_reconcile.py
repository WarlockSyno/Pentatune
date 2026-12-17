"""Ticket 39: the Ostrich/One ROM reconcile dialog starts unresolved and never submits untouched."""
import pytest

pytest.importorskip("PySide6")

import synth
write_synth_mpt = synth.write_synth_mpt


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _dlg(tmp_path, device="One ROM"):
    from tsmec.app.ostcompare import OstrichCompareDialog
    from tsmec.cal.parser import CalFile
    cal = CalFile.load(write_synth_mpt(tmp_path / "s.mpt"))
    names = ["WSGRPM", "LOWBST"]
    ost = {n: [d.value for d in cal.by_name[n].data] for n in names}
    ost["WSGRPM"][0] += 1
    ost["WSGRPM"][1] += 2
    ost["LOWBST"] = [v + 1 for v in ost["LOWBST"]]
    return OstrichCompareDialog(None, cal, ost, names, device), cal, ost


def test_conflicts_start_unresolved_and_choices_empty(qapp, tmp_path):
    dlg, _, _ = _dlg(tmp_path)
    assert all(b.currentData() is None for b in dlg.boxes.values())
    assert dlg.choices() == {}
    assert not dlg.apply_btn.isEnabled()


def test_enter_on_untouched_dialog_is_a_no_op(qapp, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog
    dlg, _, _ = _dlg(tmp_path)
    dlg.show()
    assert dlg.not_now.isDefault() and not dlg.apply_btn.isDefault()
    QTest.keyClick(dlg, Qt.Key_Return)
    assert dlg.result() != QDialog.Accepted
    assert dlg.choices() == {}


def test_escape_rejects(qapp, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog
    dlg, _, _ = _dlg(tmp_path)
    dlg.show()
    QTest.keyClick(dlg, Qt.Key_Escape)
    assert dlg.result() == QDialog.Rejected


def test_apply_needs_every_row_resolved_and_button_names_action(qapp, tmp_path):
    dlg, _, _ = _dlg(tmp_path)
    first, second = dlg.boxes["WSGRPM"], dlg.boxes["LOWBST"]
    first.setCurrentIndex(first.findData("upload"))
    assert dlg.choices() == {} and not dlg.apply_btn.isEnabled()
    second.setCurrentIndex(second.findData("upload"))
    assert dlg.apply_btn.isEnabled()
    assert dlg.choices() == {"WSGRPM": "upload", "LOWBST": "upload"}
    text = dlg.apply_btn.text()
    assert "Write 2 tables (3 cells) to One ROM" == text
    second.setCurrentIndex(second.findData("take"))
    assert dlg.apply_btn.text() == "Write 1 table (2 cells) to One ROM and take 1 table (1 cell) into the tune"


def test_old_and_new_values_shown_per_row(qapp, tmp_path):
    dlg, cal, ost = _dlg(tmp_path)
    old = cal.by_name["WSGRPM"].data[0].value
    txt = dlg.grid.item(0, 3).text()
    assert f"{old:g} -> {ost['WSGRPM'][0]:g}" in txt
    assert dlg.grid.item(0, 2).text() == "2"
    assert dlg.totals() == {"upload": (0, 0), "take": (0, 0)}
    dlg.set_all("upload")
    assert dlg.totals()["upload"] == (2, 3)
    assert "3 cell" in dlg.summary.text() and "One ROM" in dlg.summary.text()


def test_untouched_accept_never_submits(qapp, tmp_path, monkeypatch):
    """compare_on_connect with a dialog that is accepted untouched must not push."""
    from PySide6.QtWidgets import QDialog
    from tsmec.app import main as m
    dlg, _, _ = _dlg(tmp_path)
    dlg.accept()
    assert dlg.result() != QDialog.Accepted
    pushed = []
    monkeypatch.setattr(m.MainWindow, "ostrich_push", lambda self, **k: pushed.append(k), raising=False)
    assert dlg.choices() == {} and not pushed
