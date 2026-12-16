"""The Tools-menu dialogs that rewrite whole tables (MAP sensor, injectors, revision notes) on the synthetic
tune (tests/synth.py): runs without the private fixtures; tests/test_dialogs.py has them on the car's tune and
the channel picker. exec() is replaced by a stub that drives the real widgets inside the dialog, so every
assertion is about what reached the CalFile. The synthetic tune is a 2-bar tune, so the MAP change goes 2 -> 3."""
import pytest

pytest.importorskip("PySide6")


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def tune(synth_lf):
    from tsmec.cal.parser import CalFile
    return CalFile.load(synth_lf)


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
def test_map_selection_reaches_the_model_in_one_reversible_undo_step(qapp, tune, monkeypatch):
    from tsmec.app.dialogs import map_sensor_dialog
    before_text, before_map_tbl = tune.text(), [d.value for d in tune.by_name["MAPTBL"].data]
    _auto_close(monkeypatch, True, lambda d: _pick_bar(d, 3.0))
    warns = map_sensor_dialog(None, tune)
    assert isinstance(warns, list) and tune.map_bar == 3.0
    assert [d.value for d in tune.by_name["MAPTBL"].data] != before_map_tbl   # actually rescaled
    assert len(tune.undo_stack) == 1
    tune.undo()
    assert tune.map_bar == 2.0 and tune.text() == before_text


def test_map_picking_the_current_bar_changes_nothing(qapp, tune, monkeypatch):
    from tsmec.app.dialogs import map_sensor_dialog
    before = tune.text()
    _auto_close(monkeypatch, True)
    assert map_sensor_dialog(None, tune) is None          # the combo starts on 2.0
    assert tune.text() == before and not tune.undo_stack


def test_map_cancel_after_touching_the_combo_leaves_no_trace(qapp, tune, monkeypatch):
    from tsmec.app.dialogs import map_sensor_dialog
    before = tune.text()
    _auto_close(monkeypatch, False, lambda d: _pick_bar(d, 3.0))
    assert map_sensor_dialog(None, tune) is None
    assert tune.text() == before and not tune.undo_stack and tune.map_bar == 2.0


# ---------- MAP sensor named presets ----------
def _pick_preset(dlg, key):
    from PySide6.QtWidgets import QComboBox
    for box in dlg.findChildren(QComboBox):
        i = box.findData(key)
        if i != -1:
            box.setCurrentIndex(i)
            return box
    raise AssertionError(f"no combo holds {key!r}")          # pragma: no cover


def test_map_sensor_combo_lists_the_presets_and_the_tunes_bar_presets(qapp, tune, monkeypatch):
    from PySide6.QtWidgets import QComboBox
    from tsmec.app.dialogs import map_sensor_dialog
    seen = {}
    _auto_close(monkeypatch, False, lambda d: seen.update(
        items=[d.findChild(QComboBox).itemData(i) for i in range(d.findChild(QComboBox).count())]))
    assert map_sensor_dialog(None, tune) is None
    data = seen["items"]
    assert "gm-12223861" in data and "volvo-s60-3bar" in data
    for bar in (1.0, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5):
        assert bar in data                                   # the tune's own bar presets stay listed
    assert tune.map_bar == 2.0


def test_map_preset_preview_shows_the_diff_errors_and_the_fuel_warning_without_applying(qapp, tune, monkeypatch):
    from PySide6.QtWidgets import QPlainTextEdit
    from tsmec.app.dialogs import map_sensor_dialog
    before = tune.text()
    seen = {}

    def probe(d):
        box = _pick_preset(d, "gm-12223861")                 # selecting the preset builds the preview
        seen["preview"] = d.findChild(QPlainTextEdit).toPlainText()
        seen["selection"] = box.currentData()
        seen["untouched"] = tune.text() == before and not tune.undo_stack

    _auto_close(monkeypatch, False, probe)
    assert map_sensor_dialog(None, tune) is None             # cancel: nothing applied
    assert seen["untouched"]                                 # the preview applied and undid, net zero
    assert seen["selection"] == "gm-12223861"
    text = seen["preview"]
    assert "MAP sensor 2 -> 3 bar" in text                   # the bar follows the preset
    assert "0x07" in text and "0x00F1" in text               # the fitted constants
    assert "-0.48" in text and "0.11" in text                # worst-case and rms error
    assert "1 psi" in text and "retune" in text.lower()      # fuel is keyed to MAP; nothing is retuned


def test_map_preset_reaches_the_model_in_one_reversible_undo_step(qapp, tune, monkeypatch):
    from tsmec.app.dialogs import map_sensor_dialog
    before = tune.text()
    _auto_close(monkeypatch, True, lambda d: _pick_preset(d, "gm-12223861"))
    warns = map_sensor_dialog(None, tune)
    assert isinstance(warns, list) and tune.map_bar == 3.0
    assert tune.raw("MAPMULT") == 0x07
    assert len(tune.undo_stack) == 1                         # preview + apply = one kept undo step
    tune.undo()
    assert tune.map_bar == 2.0 and tune.text() == before


# ---------- injectors ----------
def test_injector_size_reaches_header_and_fuel_tables_in_one_undo_step(qapp, tune, monkeypatch):
    from tsmec.app.dialogs import injector_dialog
    before = tune.text()
    y_before = tune.by_name["MAPTBL"].data[4].value        # point 1 of the fuel curve: 700
    _auto_close(monkeypatch, True, lambda d: _set_size(d, 80.0))
    injector_dialog(None, tune)
    assert tune.header["mpinjsize"] == "80.0"
    assert abs(tune.by_name["MAPTBL"].data[4].value - y_before * 55 / 80) <= 1
    assert len(tune.undo_stack) == 1
    tune.undo()
    assert tune.text() == before


def test_injector_keeping_the_current_size_changes_nothing(qapp, tune, monkeypatch):
    from tsmec.app.dialogs import injector_dialog
    before, stack = tune.text(), len(tune.undo_stack)
    _auto_close(monkeypatch, True)                            # spinbox starts at 55.0, the tune's injector size
    assert injector_dialog(None, tune) is None
    assert tune.text() == before and len(tune.undo_stack) == stack


def test_injector_cancel_after_typed_size_leaves_no_trace(qapp, tune, monkeypatch):
    from tsmec.app.dialogs import injector_dialog
    before = tune.text()
    _auto_close(monkeypatch, False, lambda d: _set_size(d, 80.0))
    assert injector_dialog(None, tune) is None
    assert tune.text() == before and not tune.undo_stack


def test_injector_without_mpinjsize_warns_and_touches_nothing(qapp, tune, monkeypatch, _no_modal_boxes):
    from tsmec.app.dialogs import injector_dialog
    before = tune.text()
    del tune.header["mpinjsize"]
    _auto_close(monkeypatch, True, lambda d: _set_size(d, 80.0))
    assert injector_dialog(None, tune) is None
    assert ("warning", "This calibration doesn't record its injector size (;mpinjsize).") in _no_modal_boxes
    assert tune.text() == before and not tune.undo_stack   # and exec was never reached


# ---------- revision notes ----------
def test_notes_cancel_after_typing_leaves_no_trace(qapp, tune, monkeypatch):
    from PySide6.QtWidgets import QPlainTextEdit
    from tsmec.cal import meta
    from tsmec.app.dialogs import notes_dialog
    text, before = meta.revision_notes(tune), tune.text()
    assert text == "Synthetic calibration for the test suite.\nInvented numbers; not a real tune."
    _auto_close(monkeypatch, False,
                lambda d: d.findChild(QPlainTextEdit).setPlainText(text + "\nnot saved"))
    assert notes_dialog(None, tune) is False
    assert tune.text() == before and meta.revision_notes(tune) == text


def test_notes_accept_with_edits_rewrites_the_block(qapp, tune, monkeypatch):
    from PySide6.QtWidgets import QPlainTextEdit
    from tsmec.cal import meta
    from tsmec.app.dialogs import notes_dialog
    text = meta.revision_notes(tune)
    _auto_close(monkeypatch, True,
                lambda d: d.findChild(QPlainTextEdit).setPlainText(text + "\nmultiplied injectors fitted"))
    assert notes_dialog(None, tune) is True
    assert meta.revision_notes(tune) == text + "\nmultiplied injectors fitted"
    assert ";multiplied injectors fitted" in tune.text()


def test_notes_accept_unchanged_returns_false(qapp, tune, monkeypatch):
    from tsmec.app.dialogs import notes_dialog
    before = tune.text()
    _auto_close(monkeypatch, True)
    assert notes_dialog(None, tune) is False
    assert tune.text() == before


def test_notes_missing_block_informs_without_opening_a_dialog(qapp, tune, monkeypatch, _no_modal_boxes):
    from tsmec.cal import meta
    from tsmec.app.dialogs import notes_dialog
    monkeypatch.setattr(meta, "revision_notes", lambda cal: None)
    assert notes_dialog(None, tune) is False
    assert ("information", "This calibration has no revision notes block.") in _no_modal_boxes
