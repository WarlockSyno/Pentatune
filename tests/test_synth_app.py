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


# --- ticket 42: a loaded tune must never sit beside the start page --------------------------

def test_first_load_replaces_the_start_page_with_a_tune_card(window, synth_lf):
    from PySide6.QtWidgets import QLabel
    from tsmec.app.startpage import StartPage, TuneCard
    w, app = window
    assert isinstance(w.tune.editor.widget(), StartPage)
    w._load(str(synth_lf))
    app.processEvents()
    card = w.tune.editor.widget()
    assert isinstance(card, TuneCard) and card is not w.start_page
    texts = [l.text() for l in card.findChildren(QLabel)]
    assert not any("No tunes opened yet" in t for t in texts)
    assert any(synth_lf.name in t for t in texts)
    assert any("safety finding" in t for t in texts)
    first = synth.default_tables()[0].cname
    btn_text = card.open_btn.text()
    assert first not in btn_text           # ticket 44: no raw internal table name on a primary button
    assert "..." not in btn_text and "\u2026" not in btn_text   # and never elided into looking broken
    assert first in card.open_btn.toolTip()   # the table name lives on the tooltip instead
    card.open_btn.click()
    app.processEvents()
    assert w.tune.editor.widget() is not card and w.tune.current() == first


def test_second_session_restores_a_table_not_the_start_page(window, synth_lf):
    from tsmec.app.main import MainWindow
    from tsmec.app.startpage import StartPage
    w, app = window
    w._load(str(synth_lf))
    w.tune.show_table("MPSHFT")
    w.settings.setValue("ui/last_cal_path", str(synth_lf))
    w.settings.setValue("ui/last_table", "MPSHFT")
    w.settings.setValue("last_cal", str(synth_lf))
    w.settings.sync()
    w.tune.dirty = False
    w.close()
    app.processEvents()
    w2 = MainWindow()
    try:
        w2.review_act.setChecked(False)
        app.processEvents()
        assert w2.tune.cal is not None and w2.tune.cal.path == synth_lf
        assert not isinstance(w2.tune.editor.widget(), StartPage)
        assert w2.tune.editor.widget() is not w2.start_page
        assert w2.tune.current() == "MPSHFT"
    finally:
        w2.tune.dirty = False
        w2.close()


def test_failed_open_keeps_the_tune_view_and_the_start_page_consistent(window, synth_lf, tmp_path):
    from tsmec.app.startpage import StartPage
    w, app = window
    bad = tmp_path / "bad.mpt"
    bad.write_bytes(b"; this is not a calibration\n")
    w._load(str(bad))
    app.processEvents()
    assert w.tune.cal is None and isinstance(w.tune.editor.widget(), StartPage)
    w._load(str(synth_lf))
    app.processEvents()
    card = w.tune.editor.widget()
    assert not isinstance(card, StartPage)
    w._load(str(bad))
    app.processEvents()
    assert w.tune.editor.widget() is card          # the tune stays; the start page does not return
    assert w.tune.cal is not None and w.tune.cal.path == synth_lf



# ----- ticket 37: live updates are an explicit per-session ARM -----
# The Ostrich here is the app's own SimulatedOstrich (no port); `hw.submit` is replaced with a
# recorder so the tests assert exactly what the window would send to the device.

def _edit(w, name="MPSHFT", delta=1):
    cal = w.tune.cal
    t = cal.by_name[name]
    with cal.edit("test"):
        cal.set_raw(t, 0, t.data[0].value + delta)
    return t


@pytest.fixture
def armed_window(window, synth_lf, monkeypatch):
    """Tune open, connected to the simulated Ostrich, hw.submit recorded. Yields (window, app, pushes, sims)."""
    from tsmec import ostrich as ost
    w, app = window
    w._load(str(synth_lf))
    sims = []

    class Rec(ost.SimulatedOstrich):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            sims.append(self)
    monkeypatch.setattr(ost, "SimulatedOstrich", Rec)
    assert w._ostrich_open("")
    pushes = []
    w.hw.submit = lambda cmd, **kw: pushes.append(cmd)   # record what would reach the device
    yield w, app, pushes, sims
    try:
        del w.hw.submit                                  # the fixture teardown's close runs for real
    except AttributeError:
        pass


def test_fresh_start_disarmed_and_the_stored_preference_arms_nothing(window):
    from tsmec.app import main
    w, app = window
    assert not w.live_act.isChecked()                    # never armed at start
    assert w.live_pref_act.isChecked()                   # the remembered offer (old default) is still on
    w.settings.setValue(main.LIVE_KEY, True)             # exactly what an old build persisted
    w.settings.sync()
    w2 = main.MainWindow()
    try:
        assert not w2.live_act.isChecked()               # an old stored True must not arm anything
        assert w2.live_pref_act.isChecked()
    finally:
        w2.tune.dirty = False
        w2.close()


def test_the_offer_preference_is_remembered_but_is_not_the_armed_state(window):
    from tsmec.app import main
    w, app = window
    w.live_pref_act.trigger()                            # untick the remembered offer
    assert w.settings.value(main.LIVE_KEY) in (False, "false")
    w2 = main.MainWindow()
    try:
        assert not w2.live_pref_act.isChecked()
        assert not w2.live_act.isChecked()
    finally:
        w2.tune.dirty = False
        w2.close()


def test_disarmed_edit_and_undo_send_nothing_even_with_the_old_live_true(armed_window):
    from tsmec.app import main
    w, app, pushes, _sims = armed_window
    w.settings.setValue(main.LIVE_KEY, True)             # old build's persisted choice: not the armed state
    assert pushes == []
    _edit(w)
    w.tune._changed("MPSHFT")
    assert pushes == []                                  # zero pushes before arming
    w.tune.undo()
    assert pushes == []                                  # undo transmits nothing while disarmed
    assert "not armed" in w.ost_label.text()


def test_armed_edit_and_undo_push_and_the_status_shows_the_target(armed_window):
    w, app, pushes, _sims = armed_window
    assert "not armed" in w.ost_label.text()
    w.live_act.trigger()                                 # arm for this device + bank
    assert w.live_act.isChecked()
    assert "ARMED" in w.ost_label.text() and "bank 0" in w.ost_label.text()
    assert w.ost_label.styleSheet() != ""                # prominent, not a buried fragment
    _edit(w)
    w.tune._changed("MPSHFT")
    assert len(pushes) == 1 and type(pushes[0]).__name__ == "Push" and pushes[0].manual is False
    w.tune.undo()                                        # while armed, the undone value is sent
    assert len(pushes) == 2 and type(pushes[1]).__name__ == "Push"
    w.live_act.trigger()                                 # disarm again
    _edit(w)
    w.tune._changed("MPSHFT")
    assert len(pushes) == 2                              # no push after disarming


def test_reconnect_and_document_switch_disarm(armed_window, tmp_path):
    w, app, pushes, _sims = armed_window
    w.live_act.trigger()
    _edit(w)
    w.tune._changed("MPSHFT")
    assert len(pushes) == 1
    del w.hw.submit                                      # reconnect itself runs on the simulator
    w.ostrich_disconnect()
    assert not w.live_act.isChecked()                    # disarm on disconnect
    _edit(w)
    w.tune._changed("MPSHFT")
    assert len(pushes) == 1                              # nothing sent while disconnected
    assert w._ostrich_open("")                           # reconnect: rebinds, still disarmed
    w.hw.submit = lambda cmd, **kw: pushes.append(cmd)
    _edit(w)
    w.tune._changed("MPSHFT")
    assert len(pushes) == 1                              # zero pushes after reconnect until re-armed
    w.live_act.trigger()
    _edit(w)
    w.tune._changed("MPSHFT")
    assert len(pushes) == 2 and type(pushes[1]).__name__ == "Push"
    del w.hw.submit
    other = tmp_path / "other.mpt"
    synth.write_synth_mpt(other, synth.LF)
    w.compare_on_connect = lambda choices=None: {}       # the device differs from the new tune at the
                                                         # switch: answer the compare dialog ourselves
    w._load(str(other))                                  # document switch: rebinds, disarms
    w.hw.submit = lambda cmd, **kw: pushes.append(cmd)
    assert not w.live_act.isChecked()
    _edit(w)
    w.tune._changed("MPSHFT")
    assert len(pushes) == 2                              # zero pushes after the document switch
    w.live_act.trigger()
    _edit(w)
    w.tune._changed("MPSHFT")
    assert len(pushes) == 3 and type(pushes[2]).__name__ == "Push"


def test_the_ostrich_light_and_menu_follow_the_armed_state(armed_window):
    w, app, pushes, _sims = armed_window
    assert "ARMED" not in w.ost_light.toolTip()
    w.live_act.trigger()
    w.update_lights()
    assert "ARMED" in w.ost_light.toolTip()
    w.live_act.trigger()
    w.update_lights()
    assert "ARMED" not in w.ost_light.toolTip()


def test_disarmed_arm_action_is_disabled_without_a_bound_device(window):
    w, app = window
    assert w.live_pref_act.isEnabled()                   # the remembered offer stays usable
    assert not w.live_act.isEnabled() and w.live_act.toolTip()   # arming explains itself
    assert w._ostrich_open("")
    assert not w.live_act.isEnabled()                    # connected, but no tune to bind
    w.ostrich_disconnect()


# --- ticket 05: a tune that names no ECU is announced where it is opened ---------------------

def test_loading_an_undeclared_tune_says_so_in_the_status_bar(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))                               # the synthetic tune carries no ';mpassmfile'
    msg = w.statusBar().currentMessage()
    assert "declares no ECU" in msg and ";mpassmfile" in msg


def test_loading_a_tune_whose_ecu_matches_no_profile_says_so(window, tmp_path):
    w, app = window
    p = tmp_path / "odd.mpt"
    synth.write_synth_mpt(p, header={**synth.HEADER, "mpassmfile": "daytona-vnt.asm"})
    w._load(str(p))
    msg = w.statusBar().currentMessage()
    assert "no profile matches" in msg and "daytona-vnt.asm" in msg


def test_loading_a_declared_tune_announces_nothing(window, tmp_path):
    w, app = window
    p = tmp_path / "declared.mpt"
    synth.write_synth_mpt(p, header={**synth.HEADER, "mpassmfile": "T-SMEC_v19.asm"})
    w._load(str(p))
    assert "declares no ECU" not in w.statusBar().currentMessage()
    assert "no profile matches" not in w.statusBar().currentMessage()
