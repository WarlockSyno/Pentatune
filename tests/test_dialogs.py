"""The Tools-menu dialogs that rewrite whole tables: MAP sensor, injectors, revision
notes, and the log channel picker. exec() is replaced by a stub that drives the real
widgets inside the dialog, so every assertion is about what reached the CalFile."""
import pytest

pytest.importorskip("PySide6")


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def car_cal(car_mpt):
    from tsmec.cal.parser import CalFile
    return CalFile.load(car_mpt)


def _auto_close(monkeypatch, accepted: bool, action=None):
    """QDialog.exec never blocks: run `action(dlg)` on the real widgets, answer the button."""
    from PySide6.QtWidgets import QDialog
    from tsmec.app import dialogs

    class AutoClose(QDialog):
        def exec(self, *args):
            if action:
                action(self)
            return QDialog.Accepted if accepted else QDialog.Rejected

    monkeypatch.setattr(dialogs, "QDialog", AutoClose)


def _pick_bar(dlg, bar):
    from PySide6.QtWidgets import QComboBox
    box = dlg.findChild(QComboBox)
    box.setCurrentIndex(box.findData(bar))


def _set_size(dlg, size):
    from PySide6.QtWidgets import QDoubleSpinBox
    dlg.findChild(QDoubleSpinBox).setValue(size)


# ---------- MAP sensor ----------
@pytest.mark.synth_twin("test_synth_dialogs.py::test_map_selection_reaches_the_model_in_one_reversible_undo_step")
def test_map_selection_reaches_the_model_in_one_reversible_undo_step(qapp, car_cal, monkeypatch):
    from tsmec.app.dialogs import map_sensor_dialog
    before_text, before_map_tbl = car_cal.text(), [d.value for d in car_cal.by_name["MAPTBL"].data]
    _auto_close(monkeypatch, True, lambda d: _pick_bar(d, 2.0))
    warns = map_sensor_dialog(None, car_cal)
    assert isinstance(warns, list) and car_cal.map_bar == 2.0
    assert [d.value for d in car_cal.by_name["MAPTBL"].data] != before_map_tbl   # actually rescaled
    assert len(car_cal.undo_stack) == 1
    car_cal.undo()
    assert car_cal.map_bar == 3.0 and car_cal.text() == before_text


@pytest.mark.synth_twin("test_synth_dialogs.py::test_map_picking_the_current_bar_changes_nothing")
def test_map_picking_the_current_bar_changes_nothing(qapp, car_cal, monkeypatch):
    from tsmec.app.dialogs import map_sensor_dialog
    before = car_cal.text()
    _auto_close(monkeypatch, True)
    assert map_sensor_dialog(None, car_cal) is None          # the combo starts on 3.0
    assert car_cal.text() == before and not car_cal.undo_stack


@pytest.mark.synth_twin("test_synth_dialogs.py::test_map_cancel_after_touching_the_combo_leaves_no_trace")
def test_map_cancel_after_touching_the_combo_leaves_no_trace(qapp, car_cal, monkeypatch):
    from tsmec.app.dialogs import map_sensor_dialog
    before = car_cal.text()
    _auto_close(monkeypatch, False, lambda d: _pick_bar(d, 2.0))
    assert map_sensor_dialog(None, car_cal) is None
    assert car_cal.text() == before and not car_cal.undo_stack and car_cal.map_bar == 3.0


# ---------- injectors ----------
@pytest.mark.synth_twin("test_synth_dialogs.py::test_injector_size_reaches_header_and_fuel_tables_in_one_undo_step")
def test_injector_size_reaches_header_and_fuel_tables_in_one_undo_step(qapp, car_cal, monkeypatch):
    from tsmec.app.dialogs import injector_dialog
    before = car_cal.text()
    y_before = car_cal.by_name["MAPTBL"].data[4].value
    _auto_close(monkeypatch, True, lambda d: _set_size(d, 80.0))
    injector_dialog(None, car_cal)
    assert car_cal.header["mpinjsize"] == "80.0"
    assert abs(car_cal.by_name["MAPTBL"].data[4].value - y_before * 55 / 80) <= 1
    assert len(car_cal.undo_stack) == 1
    car_cal.undo()
    assert car_cal.text() == before


@pytest.mark.synth_twin("test_synth_dialogs.py::test_injector_keeping_the_current_size_changes_nothing")
def test_injector_keeping_the_current_size_changes_nothing(qapp, car_cal, monkeypatch):
    from tsmec.app.dialogs import injector_dialog
    before, stack = car_cal.text(), len(car_cal.undo_stack)
    _auto_close(monkeypatch, True)                            # spinbox starts at 55.0
    assert injector_dialog(None, car_cal) is None
    assert car_cal.text() == before and len(car_cal.undo_stack) == stack


@pytest.mark.synth_twin("test_synth_dialogs.py::test_injector_cancel_after_typed_size_leaves_no_trace")
def test_injector_cancel_after_typed_size_leaves_no_trace(qapp, car_cal, monkeypatch):
    from tsmec.app.dialogs import injector_dialog
    before = car_cal.text()
    _auto_close(monkeypatch, False, lambda d: _set_size(d, 80.0))
    assert injector_dialog(None, car_cal) is None
    assert car_cal.text() == before and not car_cal.undo_stack


@pytest.mark.synth_twin("test_synth_dialogs.py::test_injector_without_mpinjsize_warns_and_touches_nothing")
def test_injector_without_mpinjsize_warns_and_touches_nothing(qapp, car_cal, monkeypatch, _no_modal_boxes):
    from tsmec.app.dialogs import injector_dialog
    before = car_cal.text()
    del car_cal.header["mpinjsize"]
    _auto_close(monkeypatch, True, lambda d: _set_size(d, 80.0))
    assert injector_dialog(None, car_cal) is None
    assert ("warning", "This calibration doesn't record its injector size (;mpinjsize).") in _no_modal_boxes
    assert car_cal.text() == before and not car_cal.undo_stack   # and exec was never reached


# ---------- revision notes ----------
@pytest.mark.synth_twin("test_synth_dialogs.py::test_notes_cancel_after_typing_leaves_no_trace")
def test_notes_cancel_after_typing_leaves_no_trace(qapp, car_cal, monkeypatch):
    from PySide6.QtWidgets import QPlainTextEdit
    from tsmec.cal import meta
    from tsmec.app.dialogs import notes_dialog
    text, before = meta.revision_notes(car_cal), car_cal.text()
    assert text and "T-SMEC_22_ATX_A124_Masi.tpl" in text
    _auto_close(monkeypatch, False,
                lambda d: d.findChild(QPlainTextEdit).setPlainText(text + "\nnot saved"))
    assert notes_dialog(None, car_cal) is False
    assert car_cal.text() == before and meta.revision_notes(car_cal) == text


@pytest.mark.synth_twin("test_synth_dialogs.py::test_notes_accept_with_edits_rewrites_the_block")
def test_notes_accept_with_edits_rewrites_the_block(qapp, car_cal, monkeypatch):
    from PySide6.QtWidgets import QPlainTextEdit
    from tsmec.cal import meta
    from tsmec.app.dialogs import notes_dialog
    text = meta.revision_notes(car_cal)
    _auto_close(monkeypatch, True,
                lambda d: d.findChild(QPlainTextEdit).setPlainText(text + "\nmultiplied injectors fitted"))
    assert notes_dialog(None, car_cal) is True
    assert meta.revision_notes(car_cal) == text + "\nmultiplied injectors fitted"
    assert ";multiplied injectors fitted" in car_cal.text()


@pytest.mark.synth_twin("test_synth_dialogs.py::test_notes_accept_unchanged_returns_false")
def test_notes_accept_unchanged_returns_false(qapp, car_cal, monkeypatch):
    from tsmec.app.dialogs import notes_dialog
    before = car_cal.text()
    _auto_close(monkeypatch, True)
    assert notes_dialog(None, car_cal) is False
    assert car_cal.text() == before


@pytest.mark.synth_twin("test_synth_dialogs.py::test_notes_missing_block_informs_without_opening_a_dialog")
def test_notes_missing_block_informs_without_opening_a_dialog(qapp, car_cal, monkeypatch, _no_modal_boxes):
    from tsmec.cal import meta
    from tsmec.app.dialogs import notes_dialog
    monkeypatch.setattr(meta, "revision_notes", lambda cal: None)
    assert notes_dialog(None, car_cal) is False
    assert ("information", "This calibration has no revision notes block.") in _no_modal_boxes


# ---------- channel picker ----------
def test_channel_picker_round_trips_selections_filters_and_presets(qapp):
    from PySide6.QtWidgets import QPushButton
    from tsmec.app.dialogs import ChannelPicker
    from tsmec.logger.channels import Channel, DEFAULT_NAMES

    def ch(name):
        return Channel(name, f"Sym_{name}", 0x40, "unit", 0.0, 255.0)
    names = list(DEFAULT_NAMES[:3]) + ["ZZZONLY"]
    picker = ChannelPicker(None, [ch(n) for n in names], [names[0]])
    assert picker.chosen() == [names[0]]                      # what it was opened with
    assert picker.count.text().startswith("1 channel(s)")

    from PySide6.QtCore import Qt
    by_name = {picker.list.item(i).data(Qt.UserRole): i for i in range(picker.list.count())}
    picker.list.item(by_name[names[1]]).setCheckState(Qt.Checked)
    assert sorted(picker.chosen()) == sorted([names[0], names[1]])
    assert picker.count.text().startswith("2 channel(s)")

    picker.search.setText(names[1].lower())
    assert picker.list.item(by_name[names[1]]).isHidden() is False
    assert all(picker.list.item(by_name[n]).isHidden() for n in names if n != names[1])
    picker.search.setText("")

    next(b for b in picker.findChildren(QPushButton) if b.text() == "None").click()
    assert picker.chosen() == []
    next(b for b in picker.findChildren(QPushButton) if b.text() == "Defaults").click()
    assert sorted(picker.chosen()) == sorted(DEFAULT_NAMES[:3])   # ZZZONLY is not a default
