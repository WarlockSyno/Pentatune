"""Synthetic tests for the pre-release UX polish: in-app docs and contextual GUI visibility."""
from __future__ import annotations

import os
from pathlib import Path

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


def _menu_action(menu, prefix: str):
    return next(a for a in menu.actions() if a.text().startswith(prefix))


def test_user_guide_loads_sections_and_filters(_session_qapp):
    from tsmec.app import helpdocs

    p = helpdocs.user_guide_path()
    assert p is not None and p.name == "user-guide.md"
    md = helpdocs.user_guide_markdown()
    assert "Pentatune User Guide" in md
    sections = helpdocs.guide_sections(md)
    assert len(sections) >= 8 and sections[0][0] == "Overview"

    dlg = helpdocs.UserGuideDialog(None)
    assert dlg.toc.count() == len(sections) + 1
    assert "Pentatune" in dlg.viewer.toPlainText()

    dlg.search.setText("Ostrich")
    assert 0 < dlg.toc.count() < len(sections) + 1
    dlg.search.setText("zzz-definitely-no-match-xyz")
    assert dlg.toc.count() == 0 and "No topics matched" in dlg.viewer.toPlainText()
    dlg.search.setText("")
    assert dlg.toc.count() == len(sections) + 1
    dlg.close()


def test_shortcuts_and_about_dialogs(_session_qapp):
    from PySide6.QtWidgets import QTableWidget
    from tsmec.app import helpdocs

    sc = helpdocs.ShortcutsDialog(None)
    tables = sc.findChildren(QTableWidget)
    assert len(tables) == 2
    counts = sorted(t.rowCount() for t in tables)
    assert counts[0] == len(helpdocs.ICONS_LEGEND) and counts[1] > 15
    sc.close()

    opened = []
    ab = helpdocs.AboutDialog(None, open_guide=lambda: opened.append(True))
    assert "Pentatune" in ab.windowTitle()
    ab.close()


def test_help_menu_and_start_page_expose_docs(window):
    from PySide6.QtWidgets import QPushButton
    w, _app = window

    help_menu = next(a.menu() for a in w.menuBar().actions() if a.text().replace("&", "") == "Help")
    texts = [a.text() for a in help_menu.actions() if not a.isSeparator()]
    assert any("User guide" in t for t in texts)
    assert any("Keyboard shortcuts" in t for t in texts)
    assert any("help pane" in t.lower() for t in texts)
    assert any("About Pentatune" in t for t in texts)

    btn_texts = [b.text() for b in w.start_page.findChildren(QPushButton)]
    assert "User guide..." in btn_texts


def test_tune_actions_and_follow_open_tune_state(window, synth_lf):
    w, _app = window
    file_menu = next(a.menu() for a in w.menuBar().actions() if a.text().replace("&", "") == "File")
    build_menu = next(a.menu() for a in w.menuBar().actions() if a.text().replace("&", "") == "Build")
    save_act = _menu_action(file_menu, "Save")
    build_act = _menu_action(build_menu, "Build BIN")

    # No tune open: tune-dependent actions disabled, safety badge, empty tree hidden
    assert not save_act.isEnabled()
    assert not build_act.isEnabled()
    assert not w.undo_act.isEnabled() and not w.redo_act.isEnabled()
    assert w.health.isHidden()
    assert w.tune.left_panel.isHidden()

    # Load a tune: tune-dependent actions enabled, safety badge and tree visible
    w._load(str(synth_lf))
    assert save_act.isEnabled() and build_act.isEnabled()
    assert not w.undo_act.isEnabled() and not w.redo_act.isEnabled()
    assert not w.health.isHidden()
    assert not w.tune.left_panel.isHidden()
    assert "⚠ 0" not in w.health.text()

    # Edit enables Undo; undo enables Redo
    cal = w.tune.cal
    t = cal.by_name["MPSHFT"]
    with cal.edit("test"):
        cal.set_raw(t, 0, t.data[0].value ^ 1)
    w.tune._changed("MPSHFT")
    assert w.undo_act.isEnabled() and not w.redo_act.isEnabled()
    w.tune.undo()
    assert not w.undo_act.isEnabled() and w.redo_act.isEnabled()


def test_panic_and_ostrich_controls_follow_connected_device(window, synth_lf, monkeypatch):
    from tsmec import onerom
    w, _app = window
    w._load(str(synth_lf))

    # Disconnected: PANIC toolbar button, Back button, and duplicate label are hidden; every Ostrich menu item stays
    # visible but the ones that need a device are disabled (ticket 15)
    assert w.toolbar.widgetForAction(w.panic_act) is None
    assert not w._panic_sep.isVisible()
    assert not w._resume_tb_act.isVisible()
    assert w.ost_label.isHidden()
    w.ostrich_menu.aboutToShow.emit()
    assert all(a.isVisible() for a in w.ostrich_menu.actions())
    assert not w.panic_act.isEnabled() and not w.ost_banks_act.isEnabled() and not w.ab_act.isEnabled()
    assert not w.ost_commit_act.isEnabled() and not w.disconnect_act.isEnabled() and not w.trace_act.isEnabled()
    assert w.ost_connect_act.isEnabled() and w.ost_one_connect_act.isEnabled()
    w.ostrich_menu.aboutToHide.emit()

    # Connected to simulated Ostrich (has banks and trace): PANIC toolbar button & banks show, One ROM commit stays hidden
    assert w._ostrich_open("")
    assert w.toolbar.widgetForAction(w.panic_act) is not None and w._panic_sep.isVisible()
    assert not w.ost_label.isHidden() and not w._resume_tb_act.isVisible()
    w.ostrich_menu.aboutToShow.emit()
    assert w.panic_act.isEnabled() and w.ost_banks_act.isEnabled() and w.ab_act.isEnabled() and w.trace_act.isEnabled()
    assert w.disconnect_act.isEnabled() and not w.ost_commit_act.isEnabled() and w.ost_commit_act.isVisible()
    w.ostrich_menu.aboutToHide.emit()

    # After PANIC: Back-to-working-bank toolbar button appears; after resume it hides again
    w._bank_bad = {}
    w.ostrich_panic("test")
    assert w.panicked and w._resume_tb_act.isVisible()
    w.ostrich_resume()
    assert not w.panicked and not w._resume_tb_act.isVisible()

    # Disconnect hides toolbar PANIC and status label again
    w.ostrich_disconnect()
    assert w.toolbar.widgetForAction(w.panic_act) is None and w.ost_label.isHidden()

    # Connected to One ROM (no banks, no trace): One ROM commit shows, PANIC/banks/trace stay hidden
    from test_onerom import FakeTool
    from tsmec import ostrich
    fake_tool = FakeTool(ostrich.demo_image(w.tune.cal))
    monkeypatch.setattr(onerom, "find_tool", lambda: "onerom")
    monkeypatch.setattr(onerom.OneRom, "_subprocess", staticmethod(fake_tool))
    assert w.onerom_connect()
    assert w.toolbar.widgetForAction(w.panic_act) is None and not w._panic_sep.isVisible()
    assert not w.ost_label.isHidden()
    w.ostrich_menu.aboutToShow.emit()
    assert w.ost_commit_act.isEnabled() and w.disconnect_act.isEnabled()
    assert not w.panic_act.isEnabled() and not w.ost_banks_act.isEnabled() and not w.ab_act.isEnabled() and not w.trace_act.isEnabled()
    assert w.panic_act.isVisible() and w.ost_banks_act.isVisible() and w.trace_act.isVisible()
    w.ostrich_menu.aboutToHide.emit()
    w.ostrich_disconnect()
    assert w.ost_label.isHidden()


def test_curve_editor_hides_inactive_live_scatter_and_autotune_controls(_session_qapp, synth_lf):
    from tsmec.app.livedata import STORE
    from tsmec.app.widgets import TableEditor
    from tsmec.cal import autotune, tabletools
    from tsmec.cal.parser import CalFile

    cal = CalFile.load(synth_lf)
    t = cal.by_name["MAPTBL"]
    STORE.set_replay([])
    STORE.recent.clear()
    STORE.autotune = None
    ed = TableEditor(cal, t)

    # Offline editing: scatter, colour, live buttons, and auto-tune Apply buttons are hidden
    assert ed._scat.isHidden() and ed._scol.isHidden()
    assert ed._live_btns.isHidden()
    assert ed._apply_all.isHidden() and ed._apply_half.isHidden()

    # Replay rows arrive: scatter combo appears; colour stays hidden until a scatter channel is chosen
    xs = tabletools.xs(t)
    s = {"MAP": 14.7 + xs[0], "BARO": 14.7, "TPSV": 2.0, "AFRatio": 14.7, "WBAFR": 14.2, "RPM": 3000}
    try:
        STORE.set_replay([dict(s, t=i * 0.1) for i in range(10)])
        assert not ed._scat.isHidden() and ed._scol.isHidden()
        ed._scat.setCurrentIndex(1)
        assert not ed._scol.isHidden()

        # Live cursor shows live buttons; clearing cursor + trail hides them again
        ed.set_cursor(s)
        assert not ed._live_btns.isHidden()
        ed._plot.clear_trail()
        ed.set_cursor(None)
        assert ed._live_btns.isHidden()

        # Auto-tune ready points show and enable Apply buttons
        at = autotune.AutoTune(cal, settle=0)
        m = at.cells[("part", 1)].map_abs
        tgt = at.cells[("part", 1)].target
        for _ in range(12):
            at.feed({"MAP": m, "TPSV": 2.0, "AFRatio": tgt * 1.1, "COOL": 190, "RPM": 3000})
        STORE.autotune = at
        STORE.changed.emit()
        assert not ed._apply_all.isHidden() and ed._apply_all.isEnabled()
        assert not ed._apply_half.isHidden() and ed._apply_half.isEnabled()
    finally:
        STORE.set_replay([])
        STORE.autotune = None


def test_log_tab_controls_follow_source_and_session(window, tmp_path):
    w, _app = window
    log = w.log
    # Idle on Simulated data: save_last and mark disabled, reconnect hidden
    assert not log.save_last.isEnabled()
    assert not log.mark_btn.isEnabled()
    assert log.reconnect.isHidden()

    # Selecting a real port shows reconnect
    log.port.addItem("/dev/ttyUSB0")
    log.port.setCurrentText("/dev/ttyUSB0")
    assert not log.reconnect.isHidden()
    log.port.setCurrentIndex(0)
    assert log.reconnect.isHidden()

    # Replaying a log enables Marker
    csv = tmp_path / "sample.csv"
    csv.write_text("t,RPM,MAP,BARO,TPSV,AFRatio\n0.0,2000,14.7,14.7,1.5,14.7\n0.1,2100,15.0,14.7,1.6,14.6\n",
                   encoding="utf-8")
    log.replay(str(csv))
    assert log.mark_btn.isEnabled()


def test_settings_dialog_explains_optional_fields(_session_qapp):
    from PySide6.QtWidgets import QLabel
    from tsmec.app.tunetab import SettingsDialog

    dlg = SettingsDialog(None)
    labels = " ".join(lab.text() for lab in dlg.findChildren(QLabel))
    assert "built-in" in labels.lower()
    assert "optional" in labels.lower()
    dlg.close()


def test_packaging_spec_bundles_user_guide():
    root = Path(__file__).resolve().parents[1]
    spec = (root / "packaging" / "tsmec.spec").read_text(encoding="utf-8")
    assert "user-guide.md" in spec


def test_live_buttons_follow_live_source_and_hidden_shortcuts_cannot_nudge(_session_qapp, synth_lf):
    """Ticket 21: the arrow nudges, Wideband fix and Clear trail show only while a live source
    (logged sample, replay row or Ostrich trace point) feeds the table, hide again when it stops,
    and their keyboard shortcuts edit nothing while the buttons are hidden."""

    from PySide6.QtWidgets import QPushButton
    from tsmec.app.livedata import STORE
    from tsmec.app.widgets import TableEditor
    from tsmec.cal import tabletools
    from tsmec.cal.parser import CalFile

    cal = CalFile.load(synth_lf)
    t = cal.by_name["MAPTBL"]
    STORE.set_replay([])
    STORE.recent.clear()
    STORE.autotune = None
    ed = TableEditor(cal, t)
    ed.show()
    xs = tabletools.xs(t)
    s = {"MAP": 14.7 + xs[0], "BARO": 14.7, "TPSV": 2.0, "AFRatio": 14.7, "WBAFR": 14.2, "RPM": 3000}

    # 1. Tune open, no live source: the whole live bar is hidden
    assert ed._live_x is None and ed._plot.active is None and not ed._plot.trail
    assert ed._live_btns.isHidden()
    # The shortcuts (QActions armed on the editor: Ctrl+Up / Ctrl+Down / Ctrl+Shift+W) stay
    # active while the buttons are hidden, but with no live position they edit nothing
    before = tabletools.cells(t)
    act = lambda name: next(a for a in ed.actions() if a.text() == name)
    act("\u25b2").trigger(); act("\u25bc").trigger(); act("Wideband fix").trigger()
    assert tabletools.cells(t) == before
    assert ed.live_nudge(1) == {} and ed.live_wideband() is None

    # 2. A live position arrives (logger running / replay row): the bar appears
    ed.set_cursor(s)
    assert not ed._live_btns.isHidden()
    cells = tabletools.cells(t)
    act("\u25b2").trigger()
    assert tabletools.cells(t) != cells            # the shortcut action really nudges while live
    nudged = tabletools.cells(t)
    # Clearing the trail mid-run keeps the bar: there is still a live position to step
    next(b for b in ed._live_btns.findChildren(QPushButton) if b.text() == "Clear trail").click()
    assert not ed._plot.trail and not ed._live_btns.isHidden()

    # Stopping (the empty sample the app sends when logging/replay stops) hides it again
    ed.set_cursor({})
    assert ed._live_btns.isHidden()

    # 3. An Ostrich trace point keeps the bar up; when the trace stops and the trail has faded
    #    (nothing drawn for longer than the plot's trail window), the bar hides again
    ed.set_active(2)
    assert not ed._live_btns.isHidden()
    ed._plot.add_trail(xs[1])
    x, at = ed._plot.trail[-1]
    ed._plot.trail[-1] = (x, at - 10 * ed._plot.TRAIL_S)     # faded: older than the trail window
    ed.set_active(None)
    assert ed._live_btns.isHidden()
    # A still-fresh trail keeps the bar until it is cleared
    ed.set_active(2)
    ed._plot.add_trail(xs[1])
    ed.set_active(None)
    assert not ed._live_btns.isHidden()
    next(b for b in ed._live_btns.findChildren(QPushButton) if b.text() == "Clear trail").click()
    assert ed._live_btns.isHidden()
    # And the shortcut actions are harmless again now that everything is hidden
    act("\u25b2").trigger()
    assert tabletools.cells(t) == nudged


def test_stopped_replay_hides_the_live_bar(window, synth_lf, tmp_path):
    """Ticket 21, app level: opening a replay shows the live bar on the open table; stopping the
    replay hides it again."""
    w, _app = window
    w._load(str(synth_lf))
    w.tune.go("MAPTBL")
    ed = w.tune.ed
    assert ed._live_btns.isHidden()
    csv = tmp_path / "sample.csv"
    csv.write_text("t,RPM,MAP,BARO,TPSV,AFRatio\n0.0,2000,14.7,14.7,1.5,14.7\n0.1,2100,15.0,14.7,1.6,14.6\n",
                   encoding="utf-8")
    w.log.replay(str(csv))
    assert not ed._live_btns.isHidden()            # replay rows feed the table
    w.log._stop_replay()
    assert w.tune.live in (None, {})               # the stop clears the app-wide live sample
    assert w.tune.ed._live_btns.isHidden()         # and the bar hides again


def test_workspace_actions_removed_shortcuts_freed_and_setting_ignored(window, synth_lf):
    """Ticket 26: no Workspace: actions anywhere, Ctrl+1/2/3 free, an old saved workspace
    setting is ignored without error, and opening a tune still works."""
    w, _app = window
    all_acts = []
    stack = [m.menu() for m in w.menuBar().actions()]
    while stack:
        cur = stack.pop()
        for a in cur.actions():
            if a.menu() is not None:
                stack.append(a.menu())
            else:
                all_acts.append(a)
    all_acts += [a for a in w.toolbar.actions() if not a.isSeparator()]

    texts = [a.text() for a in all_acts]
    assert not any(t.startswith("Workspace:") for t in texts)
    assert not hasattr(w, "ws_acts")
    assert not hasattr(w, "ws_group")
    assert not hasattr(w, "_ws_sep")
    assert not hasattr(w, "set_workspace")

    bound = {s.toString() for a in all_acts for s in a.shortcuts()}
    for key in ("Ctrl+1", "Ctrl+2", "Ctrl+3"):
        assert key not in bound, f"{key} is still bound to something"

    # A workspace setting saved by an older build must be ignored, not crash or change the layout.
    w.settings.setValue("ui/workspace", "review")
    w._load(str(synth_lf))
    assert w.tune.cal is not None
