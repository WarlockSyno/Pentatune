"""Ticket 15: menu/toolbar items that cannot apply are shown disabled (with a reason), never hidden.

Offscreen, simulator only: no serial port and no Ostrich is ever opened."""
from __future__ import annotations

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def window(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("TSMEC_PORTWATCH", "0")
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "settings"))
    app = QApplication.instance() or QApplication([])
    from tsmec.app.main import MainWindow
    w = MainWindow()
    w.settings.remove("last_cal")
    w.review_act.setChecked(False)
    assert w.tune.cal is None
    yield w, app
    w.tune.dirty = False
    w.close()


def _all_menu_actions(menu):
    for a in menu.actions():
        if a.menu():
            yield from _all_menu_actions(a.menu())
        elif not a.isSeparator():
            yield a


def _ost(w):
    """Every action of the Ostrich menu (not separators), by the attribute names main.py gives them."""
    names = ("ost_connect_act", "ost_connect_other_act", "ost_one_connect_act", "live_act", "live_pref_act",
             "ost_send_act",
             "ost_compare_act", "trace_act", "ost_banks_act", "panic_act", "resume_act", "ab_act", "ost_copy_act",
             "ost_write_act", "ost_read_act", "ost_commit_act", "disconnect_act")
    acts = {n: getattr(w, n) for n in names}
    assert set(acts.values()) == {a for a in w.ostrich_menu.actions() if not a.isSeparator()}
    return acts


ALWAYS_ON = {"ost_connect_act", "ost_connect_other_act", "ost_one_connect_act", "live_pref_act"}
ARM = {"live_act"}                    # needs a connected device with the tune bound to it
BANKS = {"ost_banks_act", "panic_act", "resume_act", "ab_act", "ost_copy_act"}
CONNECTED = {"ost_write_act", "ost_read_act", "disconnect_act"}
NEEDS_TUNE = {"ost_send_act", "ost_compare_act", "trace_act"}


def _enabled(w):
    return {n for n, a in _ost(w).items() if a.isEnabled()}


def _open_and_close_menu(w, app):
    w.ostrich_menu.popup(w.mapToGlobal(w.rect().center()))
    app.processEvents()
    mid = {n: (a.isVisible(), a.isEnabled()) for n, a in _ost(w).items()}
    w.ostrich_menu.hide()
    app.processEvents()
    return mid


# ----- part A: nothing that needs a tune is enabled without one -----
def test_no_tune_open_tune_only_actions_are_disabled(window):
    w, _app = window
    assert w._tune_actions
    assert not [a.text() for a in w._tune_actions if a.isEnabled()]
    needs_tune = ("Save", "Save as...", "Compare with...", "History (snapshots)...",
                  "Copy tables from another tune...", "Revert to known good", "Find table", "Back", "Forward",
                  "Add / remove favourite", "Fuel calculator...", "Change injectors...", "Change MAP sensor...",
                  "Revision notes...", "Fault codes...", "Tuning mode (adaptives off)", "Pump shot calculator...",
                  "Wideband to narrowband...", "Build BIN", "Undo", "Redo")
    by_text = {}
    for a in _all_menu_actions(w.menuBar()):
        by_text.setdefault(a.text(), []).append(a)
    for t in needs_tune:
        assert t in by_text, t
        assert not any(a.isEnabled() for a in by_text[t]), t
    for a in w.toolbar.actions():
        if a.text() in ("Save", "Compare with...", "Fuel calculator...", "Build BIN"):
            assert not a.isEnabled(), a.text()
    # and the ones that take their own file or need no tune stay usable
    for t in ("Open calibration...", "Verify BIN...", "Settings...", "Setup assistant...", "Hardware check (logger, Ostrich)...",
              "Find devices now", "User guide...", "Drivetrain: gears and tire size...", "Quit"):
        assert all(a.isEnabled() for a in by_text[t]), t


# ----- part B -----
def test_ostrich_menu_without_device_shows_everything_disabled_with_a_reason(window):
    w, app = window
    acts = _ost(w)
    assert _enabled(w) == ALWAYS_ON
    assert all(a.isVisible() for a in acts.values())
    for n, a in acts.items():
        if n in ALWAYS_ON:
            continue
        assert a.toolTip() and a.statusTip(), n
    assert "Connect" in w.panic_act.toolTip() and "connected" in w.disconnect_act.toolTip()
    assert "One ROM" in w.ost_commit_act.toolTip()
    assert w.ostrich_menu.toolTipsVisible()
    before = _enabled(w)
    mid = _open_and_close_menu(w, app)
    assert all(vis for vis, _en in mid.values())              # visible while open
    assert {n for n, (_v, en) in mid.items() if en} == before  # opening never changes who is enabled
    assert all(a.isVisible() for a in acts.values()) and _enabled(w) == before   # nor closing
    w.ostrich_menu.aboutToShow.emit()
    w.ostrich_menu.aboutToHide.emit()
    assert all(a.isVisible() for a in acts.values()) and _enabled(w) == before


def test_banked_ostrich_enables_safety_actions_and_disabling_follows_disconnect(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    assert w._ostrich_open("")                      # the simulator: has banks and trace, no real port
    acts = _ost(w)
    assert _enabled(w) == ALWAYS_ON | BANKS | CONNECTED | NEEDS_TUNE | ARM
    assert w.panic_act.isEnabled() and w.resume_act.isEnabled() and w.ab_act.isEnabled()
    assert not w.ost_commit_act.isEnabled() and w.ost_commit_act.isVisible() and "One ROM" in w.ost_commit_act.toolTip()
    for n in BANKS | CONNECTED | NEEDS_TUNE:
        assert "Connect an Ostrich" not in acts[n].toolTip(), n
    mid = _open_and_close_menu(w, app)
    assert all(vis for vis, _en in mid.values())
    assert {n for n, (_v, en) in mid.items() if en} == ALWAYS_ON | BANKS | CONNECTED | NEEDS_TUNE | ARM
    w.ostrich_disconnect()
    assert _enabled(w) == ALWAYS_ON
    assert not w.panic_act.isEnabled() and not w.resume_act.isEnabled() and not w.ab_act.isEnabled()
    assert all(a.isVisible() for a in acts.values())


def test_connected_without_a_tune_disables_only_the_tune_dependent_items(window):
    w, _app = window
    assert w._ostrich_open("")
    assert _enabled(w) == ALWAYS_ON | BANKS | CONNECTED
    assert "tune" in _ost(w)["live_act"].toolTip().lower()
    for n in NEEDS_TUNE:
        assert "tune" in _ost(w)[n].toolTip().lower(), n
    w.ostrich_disconnect()


def test_one_rom_has_no_bank_items_but_can_commit(window, synth_lf, monkeypatch):
    from test_onerom import FakeTool
    from tsmec import onerom, ostrich
    w, _app = window
    w._load(str(synth_lf))
    monkeypatch.setattr(onerom, "find_tool", lambda: "onerom")
    monkeypatch.setattr(onerom.OneRom, "_subprocess", staticmethod(FakeTool(ostrich.demo_image(w.tune.cal))))
    assert w.onerom_connect()
    assert _enabled(w) == ALWAYS_ON | CONNECTED | ARM | {"ost_send_act", "ost_compare_act", "ost_commit_act"}
    for n in BANKS | {"trace_act"}:
        a = _ost(w)[n]
        assert a.isVisible() and not a.isEnabled() and a.toolTip(), n
    assert "no banks" in w.panic_act.toolTip().lower() or "banks" in w.panic_act.toolTip().lower()
    w.ostrich_disconnect()
    assert _enabled(w) == ALWAYS_ON


def test_safety_actions_keep_working_with_a_banked_device(window, synth_lf):
    w, _app = window
    w._load(str(synth_lf))
    assert w._ostrich_open("")
    w._bank_bad = {}
    w.panic_act.trigger()
    assert w.panicked
    assert w.panic_act.isEnabled() and w.resume_act.isEnabled()
    w.resume_act.trigger()
    assert not w.panicked
    w.ab_act.trigger()
    assert w.on_b
    w.ab_act.trigger()
    assert not w.on_b
    w.ostrich_disconnect()
    assert not (w.panic_act.isEnabled() or w.resume_act.isEnabled() or w.ab_act.isEnabled())


def test_busy_gate_and_applicability_combine(window, synth_lf):
    """The threaded busy gate used to re-enable every gated action; it must not re-enable an inapplicable one,
    and PANIC stays outside the gate."""
    w, _app = window
    w._threaded = True                       # only the gate code path; no worker is started
    w._hw_busy = True
    w._hw_sync_actions()
    assert not w.ost_banks_act.isEnabled() and not w.ost_compare_act.isEnabled()   # no device: still off
    assert w.ost_connect_act.isEnabled() is False                                    # busy gate still applies
    w._hw_busy = False
    w._hw_sync_actions()
    assert not w.ost_banks_act.isEnabled() and w.ost_connect_act.isEnabled()
    w._threaded = False
