"""Round 15: where edits live, live-point keys, trail, correction view, rolling log, hits, help pane,
key-cycle flag, restore points, event log, keep awake, locks, ramp, A/B banks and rounding."""

import pytest

from conftest import FIX


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(qapp):
    from tsmec.app.main import MainWindow
    w = MainWindow()
    w.review_act.setChecked(False)
    yield w, qapp
    w.tune.dirty = False
    w.close()


def _cal(car_mpt):
    from tsmec.cal.parser import CalFile
    return CalFile.load(car_mpt)


# ---------- core ----------
def test_editstate_image_values_and_take(car_mpt):
    from tsmec.cal import editstate
    cal = _cal(car_mpt)
    img = (FIX / "car_3bar.bin").read_bytes()
    vals = editstate.image_values(cal, img)
    assert vals == editstate.cal_values(cal)             # the fixture BIN was built from this tune
    assert editstate.differing(cal, vals) == set()
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.data[0].value + 1)
    assert editstate.differing(cal, vals) == {"MPSHFT"}
    assert editstate.take(cal, vals, ["MPSHFT"]) == 1 and editstate.differing(cal, vals) == set()
    cal.undo()
    assert editstate.differing(cal, vals) == {"MPSHFT"}
    editstate.record_bin(cal, vals, "Built smec.bin")
    got = editstate.last_bin(cal)
    assert got[0] == vals and got[1] == "Built smec.bin"
    w = editstate.where(["MPSHFT", "GOVNER"], {"MPSHFT"}, {"MPSHFT"}, None)
    assert w["MPSHFT"].badge() == "FO" and w["GOVNER"].badge() == ""
    assert "Ostrich: not sent" in w["MPSHFT"].text() and "BIN" not in w["MPSHFT"].text()


@pytest.mark.synth_twin("test_synth_round15.py::test_locks_are_skipped_by_every_writer")
def test_locks_are_skipped_by_every_writer(car_mpt):
    from tsmec.cal import autotune, curves, fuel, locks, tabletools
    cal = _cal(car_mpt)
    t = cal.by_name["MAPTBL"]
    before = curves.points(t)
    locks.set_locked(cal, "MAPTBL", [2, 3], True)
    assert locks.path_for(car_mpt).exists()
    tabletools.scale(cal, t, [1, 2, 3, 4], percent=10)
    after = curves.points(t)
    assert after[2] == before[2] and after[3] == before[3] and after[1] != before[1]
    curves.set_point_y(cal, t, 2, 1234)                  # drag / typing path
    assert curves.points(t)[2] == before[2]
    fuel.apply_suggestions(cal, "part", [fuel.Suggestion(3, 7, 20, 15.0, 14.0)])   # auto tune path
    assert curves.points(t)[3] == before[3]
    assert not curves.slope_mismatches(t)
    cal2 = _cal(car_mpt)
    assert locks.load(cal2) == {"MAPTBL": {2, 3}}
    assert locks.toggle(cal2, "MAPTBL", [2, 3]) is False and not locks.path_for(car_mpt).exists()
    at = autotune.AutoTune(cal)
    assert at.cal is cal


@pytest.mark.synth_twin("test_synth_round15.py::test_ramp_and_weighted_nudge")
def test_ramp_and_weighted_nudge(car_mpt):
    from tsmec.cal import cursor, curves, tabletools
    assert tabletools.parse_ramp("0 to 8%") == (0, 8, "pct")
    assert tabletools.parse_ramp("-2% .. +3") == (-2, 3, "pct")
    assert tabletools.parse_ramp("0 to 1.5") == (0, 1.5, "add")
    assert tabletools.parse_ramp("*1.05") is None
    cal = _cal(car_mpt)
    t = cal.by_name["MAPTBL"]
    v0 = tabletools.cells(t)
    tabletools.ramp_change(cal, t, [2, 3, 4, 5, 6], 0, 8, "pct")
    v1 = tabletools.cells(t)
    assert abs(v1[2] - v0[2]) < 1e-9
    assert abs(v1[6] / v0[6] - 1.08) < 0.002 and abs(v1[4] / v0[4] - 1.04) < 0.002
    assert cal.undo_stack[-1][0].startswith("MAPTBL ramp 0 to 8%")
    xs = tabletools.xs(t)
    mid = xs[3] + 0.25 * (xs[4] - xs[3])
    w = cursor.weights(t, mid)
    assert set(w) == {3, 4} and abs(w[3] - 0.75) < 1e-6
    assert cursor.weights(t, -100) == {0: 1.0}
    v1 = tabletools.cells(t)
    ch = tabletools.nudge_weighted(cal, t, w, percent=4)
    v2 = tabletools.cells(t)
    assert abs(v2[3] / v1[3] - 1.03) < 0.002 and abs(v2[4] / v1[4] - 1.01) < 0.002 and set(ch) == {3, 4}
    g = cal.by_name["GOVNER"]                             # byte curve: whole steps on the nearer point(s)
    gp = curves.points(g)
    gx = tabletools.xs(g)
    tabletools.nudge_weighted(cal, g, cursor.weights(g, gx[2] + 0.1 * (gx[3] - gx[2])), steps=1)
    after = curves.points(g)
    assert after[2][1] == gp[2][1] + 1 and after[3] == gp[3]
    assert cursor.interp([(0, 0), (10, 20)], 2.5) == 5 and cursor.interp([(0, 0), (10, 20)], 50) == 20


@pytest.mark.synth_twin("test_synth_round15.py::test_point_hits_respect_throttle_band")
def test_point_hits_respect_throttle_band(car_mpt):
    from tsmec.cal import cursor, tabletools
    cal = _cal(car_mpt)
    t = cal.by_name["MAPTBL"]
    x = tabletools.xs(t)[4]
    rows = [{"MAP": 14.7 + x, "BARO": 14.7, "TPSV": 2.0}, {"MAP": 14.7 + x, "BARO": 14.7, "TPSV": 4.5},
            {"MAP": 14.7 + tabletools.xs(t)[1], "BARO": 14.7, "TPSV": 2.1}]
    assert cursor.point_hits(t, rows, 4) == [0]


def test_rolling_buffer_and_wot_trigger(tmp_path):
    from tsmec.analysis.report import load_log
    from tsmec.logger.rolling import PROFILES, Rolling, WotTrigger
    r = Rolling(seconds=10)
    for i in range(300):
        r.add(i * 0.1, {"RPM": 1000 + i, "TPSV": 1.0})
    assert abs(r.span() - 10) < 0.11 and r.rows[0]["t"] >= 19.8
    n = r.save(tmp_path / "last.csv", last=5)
    _, rows = load_log(tmp_path / "last.csv")
    assert n == len(rows) == 51 and rows[-1]["RPM"] == 1299
    trig = WotTrigger()
    seq = [(1.0, 900), (4.5, 3000), (4.6, 5000), (2.0, 5500), (4.5, 5600), (0.5, 3000), (0.5, 1500), (4.4, 2500)]
    evs = [trig.feed({"TPSV": tps, "RPM": rpm}) for tps, rpm in seq]
    assert evs == [None, "start", None, None, None, None, "rearm", "start"] and trig.pulls == 2
    assert "RPM" in PROFILES["WOT pull"] and "AFRatio" in PROFILES["Cruise"]


def test_startup_only_flag():
    from tsmec.cal import startup
    assert startup.when_read("PRSHOT") == "key" and startup.when_read("CLTIME") == "start"
    assert startup.when_read("BAUDLO") is None and "key cycle" in startup.note("MININC")


@pytest.mark.synth_twin("test_synth_round15.py::test_history_partial_restore")
def test_history_partial_restore(car_mpt):
    from tsmec.cal import history
    cal = _cal(car_mpt)
    snap = history.save(cal, "base")
    for name in ("MPSHFT", "GOVNER"):
        t = cal.by_name[name]
        cal.set_raw(t, 1 if name == "GOVNER" else 0, (t.data[1 if name == "GOVNER" else 0].value + 3) & 0xFF)
    assert {n for n, _ in history.table_diff(cal, snap)} == {"MPSHFT", "GOVNER"}
    assert history.restore_tables(cal, snap, ["MPSHFT"]) == 1
    assert [n for n, _ in history.table_diff(cal, snap)] == ["GOVNER"]


def test_event_log_and_keep_awake(tmp_path):
    from tsmec.app.eventlog import EventLog
    from tsmec.app.keepawake import KeepAwake
    log = EventLog(tmp_path)
    got = []
    log.added.connect(got.append)
    log.add("build", "Built smec.bin")
    assert got and got[0][1] == "build"
    text = log.path().read_text(encoding="utf-8")
    assert "build" in text and "Built smec.bin" in text
    k = KeepAwake()
    k.hold("logging")            # TSMEC_KEEPAWAKE=0 in tests: a no-op
    assert not k.active and k.how == "turned off"
    k.release("logging")
    assert not k.reasons


def test_help_pane_html(car_mpt):
    from tsmec.app.helppane import html_for, related
    cal = _cal(car_mpt)
    h = html_for(cal, cal.by_name["PRSHOT"], note="check me")
    assert "key cycle" in h and "check me" in h and "Units and resolution" in h and "ASM lines" in h
    assert "AMTEMP" in related(cal, "AMTPSW") or "AMTPSW" in related(cal, "AMTEMP")


# ---------- editor ----------
@pytest.mark.synth_twin("test_synth_round15.py::test_curve_editor_rounding_and_decimals")
def test_curve_editor_rounding_and_decimals(qapp, car_mpt):
    from PySide6.QtWidgets import QTableWidget
    from tsmec.app.widgets import TableEditor
    cal = _cal(car_mpt)
    ed = TableEditor(cal, cal.by_name["GOVNER"])
    grid = ed.findChild(QTableWidget)
    t = cal.by_name["GOVNER"]
    step = abs(t.yaxis.hi - t.yaxis.lo) / 255
    text = grid.item(2, 1).text()
    assert ed._dy == 1 and len(text.split(".")[1]) == 1       # 0.5 degree steps: one decimal
    typed = float(text) + step * 0.4 + 10 ** -(ed._dy + 2)
    grid.item(2, 1).setText(f"{typed:.6f}")
    assert "Stored as" in ed.where.text()
    w = TableEditor(cal, cal.by_name["MAPTBL"])
    assert w._dy == 0 and "." not in w._grid.item(3, 1).text()   # 1 uSec steps: no decimals (was .2f)


@pytest.mark.synth_twin("test_synth_round15.py::test_live_keys_trail_hover_scatter")
def test_live_keys_trail_hover_scatter(qapp, car_mpt):
    from tsmec.app.livedata import STORE
    from tsmec.app.widgets import TableEditor
    from tsmec.cal import tabletools
    cal = _cal(car_mpt)
    t = cal.by_name["MAPTBL"]
    ed = TableEditor(cal, t)
    xs = tabletools.xs(t)
    x = xs[5] + 0.5 * (xs[6] - xs[5])
    s = {"MAP": 14.7 + x, "BARO": 14.7, "TPSV": 2.0, "AFRatio": 15.5, "RPM": 3000}
    ed.set_cursor(s)
    assert "6 (50%) and 7 (50%)" in ed.where.text() and len(ed._plot.trail) == 1
    assert ed._grid.item(5, 1).background().color().alpha() > 100
    v0 = tabletools.cells(t)
    ed.live_nudge(1)
    v1 = tabletools.cells(t)
    assert abs(v1[5] / v0[5] - 1.005) < 0.001 and abs(v1[6] / v0[6] - 1.005) < 0.001 and v1[4] == v0[4]
    pct = ed.live_wideband()
    assert pct is not None and "vs target" in ed.where.text()
    ed.set_cursor(dict(s, TPSV=4.6))
    assert ed.live_wideband() is None and "full throttle" in ed.where.text()
    ed._plot.resize(600, 300)
    ed._plot.grab()     # paint once: sets the frame
    assert "interpolated" in ed._plot.hover_text(x) and "between points 6 and 7" in ed._plot.hover_text(x)
    STORE.set_replay([dict(s, t=i * 0.1, WBAFR=11 + i * 0.1) for i in range(20)])
    try:
        from PySide6.QtWidgets import QComboBox
        scat = [b for b in ed.findChildren(QComboBox) if b.itemText(1).startswith("Scatter")][0]
        scat.setCurrentIndex(1)          # WBAFR
        assert len(ed._plot.scatter) == 20
        ed._plot.grab()
    finally:
        STORE.set_replay([])
    ed._plot.clear_trail()
    assert not ed._plot.trail


@pytest.mark.synth_twin("test_synth_round15.py::test_correction_view_and_apply_half")
def test_correction_view_and_apply_half(qapp, car_mpt):
    from tsmec.app.livedata import STORE
    from tsmec.app.widgets import TableEditor
    from tsmec.cal import autotune, curves, tabletools
    cal = _cal(car_mpt)
    at = autotune.AutoTune(cal, settle=0)
    t = cal.by_name["MAPTBL"]
    m = at.cells[("part", 4)].map_abs
    tgt = at.cells[("part", 4)].target
    for i in range(12):
        at.feed({"MAP": m, "TPSV": 2.0, "AFRatio": tgt * 1.10, "COOL": 190, "RPM": 3000})
    STORE.autotune = at
    try:
        ed = TableEditor(cal, t)
        ed._view_box.setCurrentIndex(2)       # suggested change
        assert ed._grid.item(4, 1).text() == "+10.0%"
        assert ed._grid.item(4, 1).background().color().red() > 150      # lean: red
        before = curves.points(t)[4][1]
        assert ed.apply_corrections(0.5) == 1
        assert abs(curves.points(t)[4][1] / before - 1.05) < 0.002
        assert at.cells[("part", 4)].samples == 0
        ed._view_box.setCurrentIndex(0)
        assert float(ed._grid.item(4, 1).text()) == pytest.approx(tabletools.cells(t)[4], abs=10 ** -ed._dy)
    finally:
        STORE.autotune = None


# ---------- window ----------
def _ostrich(w):
    from tsmec.ostrich import Ostrich, SimulatedOstrich
    sim = SimulatedOstrich((FIX / "car_3bar.bin").read_bytes())
    w.ostrich_dev = Ostrich(sim)
    w.ostrich_dev.detect()
    return sim


def test_where_badges_compare_on_connect_and_ab(window, car_mpt):
    from tsmec.app import eventlog
    w, app = window
    w._load(str(car_mpt))
    sim = _ostrich(w)
    cal = w.tune.cal
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.data[0].value - 2)      # the tune now differs from the Ostrich
    w._bind_ostrich(ask=False)
    assert " ⇡" in w.tune.items["MPSHFT"].text(0) and " ●" in w.tune.items["MPSHFT"].text(0)
    w.tune.show_table("MPSHFT")
    assert "Ostrich: not sent" in w.tune.ed.where_lbl.text()
    w.compare_on_connect({"MPSHFT": "take"})    # take the Ostrich's value into the tune
    assert " ⇡" not in w.tune.items["MPSHFT"].text(0) and " ●" not in w.tune.items["MPSHFT"].text(0)
    assert any("Took 1 table" in e[2] for e in eventlog.LOG.events)
    w.live_act.trigger()                        # ticket 37: arm live updates for this connection
    cal.set_raw(t, 0, t.data[0].value + 1)
    w.tune._changed("MPSHFT")                   # the armed live update sends it: in sync again
    assert " ⇡" not in w.tune.items["MPSHFT"].text(0)
    w.ostrich_copy_b(confirm=False)
    assert sim.banks[2] == sim.banks[0]
    w.ostrich_ab()
    assert sim.emu == 2 and "bank B" in w.ost_label.text()
    w.ostrich_ab()
    assert sim.emu == 0
    w.ostrich_disconnect()
    assert w.tune.ost_values is None


def test_build_records_bin_and_restore_point(window, car_mpt, tmp_path):
    from tsmec.cal import history
    w, app = window
    w._load(str(car_mpt))
    out = tmp_path / "build"
    out.mkdir()
    (out / "smec.bin").write_bytes((FIX / "car_3bar.bin").read_bytes())
    w._after_build(out / "smec.bin")
    assert w.tune.bin_values and any(s.note == "Built smec.bin" for s in history.snapshots(car_mpt))
    t = w.tune.cal.by_name["GOVNER"]
    w.tune.cal.set_raw(t, 1, (t.data[1].value + 1) & 0xFF)
    w.tune._changed("GOVNER")
    assert " ◇" in w.tune.items["GOVNER"].text(0)


def test_help_dock_lock_and_key_marks(window, car_mpt):
    from tsmec.cal import locks
    w, app = window
    w._load(str(car_mpt))
    w.tune.show_table("PRSHOT")
    assert "key cycle" in w.help.toPlainText()
    assert "🔑" in w.tune.items["PRSHOT"].text(0)
    locks.set_locked(w.tune.cal, "GOVNER", [1], True)
    w.tune.show_table("GOVNER")
    w.tune.mark_changes()
    assert "🔒" in w.tune.items["GOVNER"].text(0)
    assert "🔒" in w.tune.ed._grid.verticalHeaderItem(1).text()


@pytest.mark.synth_twin("test_synth_round15.py::test_log_hits_range_rolling_and_profiles")
def test_log_hits_range_rolling_and_profiles(window, car_mpt, tmp_path):
    from tsmec.app.livedata import STORE
    from tsmec.cal import tabletools
    w, app = window
    w._load(str(car_mpt))
    xs = tabletools.xs(w.tune.cal.by_name["MAPTBL"])
    lines = ["t,RPM,MAP,BARO,TPSV,AFRatio"]
    for i in range(40):
        x = xs[3] if i < 10 else xs[6]
        lines.append(f"{i * 0.1:.1f},{3000 + i * 50},{14.7 + x:.2f},14.7,2.0,14.5")
    log = tmp_path / "pull.csv"
    log.write_text("\n".join(lines))
    w.log.replay(str(log))
    w.tune.show_table("MAPTBL")
    w.tune.ed._grid.selectRow(3)
    assert w.log._hits == list(range(10)) and "10 samples" in w.log.hits_label.text()
    w.log._next_hit()
    assert w.log.slider.value() in range(10)
    w.log.hitbar.set_range((10, 39))
    assert STORE.range == (10, 39) and len(STORE.rows()) == 30
    w.log._autotune_log()
    assert w.log.autotune.at.seen == 30
    w.log._stop_replay()
    assert STORE.range is None and not STORE.replay
    for i in range(50):
        w.log._on_sample(i * 0.1, {"RPM": 2000.0, "TPSV": 1.0})
    assert w.log.save_rolling(str(tmp_path / "last.csv")) == 50
    w.log.set_profile(["RPM", "MAP"])
    assert w.log._chosen() == ["RPM", "MAP"]


@pytest.mark.synth_twin("test_synth_round15.py::test_wot_trigger_saves_a_pull")
def test_wot_trigger_saves_a_pull(window, car_mpt, tmp_path):
    from tsmec.hwcheck import reports_dir
    w, app = window
    w.log.wot.setChecked(True)
    seq = [(1.0, 1500)] * 10 + [(4.5, 3000 + 100 * i) for i in range(20)] + [(0.5, 1500)]
    for i, (tps, rpm) in enumerate(seq):
        w.log._on_sample(i * 0.1, {"TPSV": tps, "RPM": float(rpm)})
    pulls = list((reports_dir() / "pulls").glob("pull_*.csv"))
    assert len(pulls) == 1 and w.log.pull_writer is None
    assert len(pulls[0].read_text().splitlines()) > 20


@pytest.mark.synth_twin("test_synth_round15.py::test_history_dialog_partial")
def test_history_dialog_partial(window, car_mpt):
    from PySide6.QtCore import Qt
    from tsmec.app.panels import HistoryDialog
    from tsmec.cal import history
    w, app = window
    w._load(str(car_mpt))
    cal = w.tune.cal
    history.save(cal, "base")
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.data[0].value + 1)
    dlg = HistoryDialog(w, cal)
    assert dlg.tables.count() == 1 and "MPSHFT" in dlg.tables.item(0).text()
    dlg.tables.item(0).setCheckState(Qt.Checked)
    assert dlg.ticked() == ["MPSHFT"]
    assert history.restore_tables(cal, dlg._chosen(), dlg.ticked()) == 1
    dlg.close()
