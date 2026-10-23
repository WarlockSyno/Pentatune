"""Round 15 behaviours on the synthetic tune (tests/synth.py): locks, ramp and weighted nudge, throttle-band hits,
partial restore points, editor rounding, live-point keys, the correction view, log hits and the WOT trigger.
Runs without the private fixtures; tests/test_round15.py has them on the car's tune, plus the parts that need the
car's BIN (Ostrich simulator, build records) or its real descriptions (help pane, key-cycle flag).
The synthetic fuel curve MAPTBL has three points (rows 0..2): x 20, 60, 100 counts (2.31, 6.92, 11.53 psi gauge),
raw y 400, 700, 1000 on a 0.001 ms scale. Expectations are computed by hand."""
import pytest

pytest.importorskip("PySide6")

import test_synth_app  # noqa: E402

from tsmec.cal.parser import CalFile  # noqa: E402

window = test_synth_app.window      # the GUI fixture


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_locks_are_skipped_by_every_writer(synth_lf):
    from tsmec.cal import autotune, curves, fuel, locks, tabletools
    cal = CalFile.load(synth_lf)
    t = cal.by_name["MAPTBL"]
    before = curves.points(t)
    locks.set_locked(cal, "MAPTBL", [1, 2], True)
    assert locks.path_for(synth_lf).exists()
    tabletools.scale(cal, t, [0, 1, 2], percent=10)
    after = curves.points(t)
    assert after[1] == before[1] and after[2] == before[2] and after[0] != before[0]
    curves.set_point_y(cal, t, 1, 1234)                  # drag / typing path
    assert curves.points(t)[1] == before[1]
    fuel.apply_suggestions(cal, "part", [fuel.Suggestion(2, 7, 20, 15.0, 14.0)])   # auto tune path
    assert curves.points(t)[2] == before[2]
    assert not curves.slope_mismatches(t)
    cal2 = CalFile.load(synth_lf)
    assert locks.load(cal2) == {"MAPTBL": {1, 2}}
    assert locks.toggle(cal2, "MAPTBL", [1, 2]) is False and not locks.path_for(synth_lf).exists()
    at = autotune.AutoTune(cal)
    assert at.cal is cal


def test_ramp_and_weighted_nudge(synth_lf):
    from tsmec.cal import cursor, curves, tabletools
    assert tabletools.parse_ramp("0 to 8%") == (0, 8, "pct")
    assert tabletools.parse_ramp("-2% .. +3") == (-2, 3, "pct")
    assert tabletools.parse_ramp("0 to 1.5") == (0, 1.5, "add")
    assert tabletools.parse_ramp("*1.05") is None
    cal = CalFile.load(synth_lf)
    t = cal.by_name["MAPTBL"]
    v0 = tabletools.cells(t)
    tabletools.ramp_change(cal, t, [0, 1, 2], 0, 8, "pct")          # 0%, 4%, 8% across the three cells
    v1 = tabletools.cells(t)
    assert abs(v1[0] - v0[0]) < 1e-9
    assert abs(v1[2] / v0[2] - 1.08) < 0.002 and abs(v1[1] / v0[1] - 1.04) < 0.002
    assert cal.undo_stack[-1][0].startswith("MAPTBL ramp 0 to 8%")
    xs = tabletools.xs(t)
    mid = xs[0] + 0.25 * (xs[1] - xs[0])
    w = cursor.weights(t, mid)
    assert set(w) == {0, 1} and abs(w[0] - 0.75) < 1e-6
    assert cursor.weights(t, -100) == {0: 1.0}
    v1 = tabletools.cells(t)
    ch = tabletools.nudge_weighted(cal, t, w, percent=4)            # 4% x 0.75 = 3%, 4% x 0.25 = 1%
    v2 = tabletools.cells(t)
    assert abs(v2[0] / v1[0] - 1.03) < 0.002 and abs(v2[1] / v1[1] - 1.01) < 0.002 and set(ch) == {0, 1}
    g = cal.by_name["WSGRPM"]                              # byte curve: whole steps on the nearer point(s)
    gp = curves.points(g)
    gx = tabletools.xs(g)
    tabletools.nudge_weighted(cal, g, cursor.weights(g, gx[1] + 0.1 * (gx[2] - gx[1])), steps=1)
    after = curves.points(g)
    assert after[1][1] == gp[1][1] + 1 and after[2] == gp[2]
    assert cursor.interp([(0, 0), (10, 20)], 2.5) == 5 and cursor.interp([(0, 0), (10, 20)], 50) == 20


def test_point_hits_respect_throttle_band(synth_lf):
    from tsmec.cal import cursor, tabletools
    t = CalFile.load(synth_lf).by_name["MAPTBL"]
    xs = tabletools.xs(t)
    rows = [{"MAP": 14.7 + xs[2], "BARO": 14.7, "TPSV": 2.0}, {"MAP": 14.7 + xs[2], "BARO": 14.7, "TPSV": 4.5},
            {"MAP": 14.7 + xs[0], "BARO": 14.7, "TPSV": 2.1}]
    assert cursor.point_hits(t, rows, 2) == [0]           # the WOT row and the row at another point are not hits


def test_history_partial_restore(synth_lf):
    from tsmec.cal import history
    cal = CalFile.load(synth_lf)
    snap = history.save(cal, "base")
    for name in ("MPSHFT", "FANTMP1"):
        t = cal.by_name[name]
        cal.set_raw(t, 0, (t.data[0].value + 3) & 0xFF)
    assert {n for n, _ in history.table_diff(cal, snap)} == {"MPSHFT", "FANTMP1"}
    assert history.restore_tables(cal, snap, ["MPSHFT"]) == 1
    assert [n for n, _ in history.table_diff(cal, snap)] == ["FANTMP1"]


def test_history_dialog_partial(window, synth_lf):
    from PySide6.QtCore import Qt
    from tsmec.app.panels import HistoryDialog
    from tsmec.cal import history
    w, app = window
    w._load(str(synth_lf))
    cal = w.tune.cal
    history.save(cal, "base")
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.data[0].value + 1)
    dlg = HistoryDialog(w, cal)
    assert dlg.tables.count() == 1 and "MPSHFT" in dlg.tables.item(0).text()
    dlg.tables.item(0).setCheckState(Qt.Checked)
    assert dlg.ticked() == ["MPSHFT"]
    assert history.restore_tables(cal, dlg._chosen(), dlg.ticked()) == 1
    assert t.data[0].value == 0x89
    dlg.close()


def test_curve_editor_rounding_and_decimals(qapp, tmp_path):
    import synth
    from PySide6.QtWidgets import QTableWidget
    from tsmec.app.widgets import TableEditor
    crv = synth.byte_curve("CRV", [(20, 10), (60, 20), (100, 30)], xaxis="X 0 255 raw", yaxis="Y 0 127.5 deg")
    cal = CalFile.load(synth.write_synth_mpt(tmp_path / "r.mpt", tables=synth.default_tables() + [crv]))
    t = cal.by_name["CRV"]                                   # 0.5 degree per count
    ed = TableEditor(cal, t)
    grid = ed.findChild(QTableWidget)
    step = abs(t.yaxis.hi - t.yaxis.lo) / 255
    text = grid.item(2, 1).text()
    assert text == "15.0" and ed._dy == 1                    # raw 30: one decimal
    typed = float(text) + step * 0.4 + 10 ** -(ed._dy + 2)
    grid.item(2, 1).setText(f"{typed:.6f}")                  # 15.201: not a multiple of 0.5
    assert "Stored as 15.0" in ed.where.text() and cal.by_name["CRV"].data[1 + 2 * 4 + 1].value == 30
    w = TableEditor(cal, cal.by_name["MAPTBL"])              # 0.001 ms per count: three decimals
    assert w._dy == 3 and w._grid.item(1, 1).text() == "0.700"
    fine = TableEditor(cal, cal.by_name["WSGRPM"])           # 0.1 psi per count: a typed 18.041 rounds to 18.0, nothing to warn about
    fine.findChild(QTableWidget).item(2, 1).setText("18.041")
    assert fine._dy == 1 and fine.where.text() == "" and cal.by_name["WSGRPM"].data[1 + 2 * 4 + 1].value == 180


def test_live_keys_trail_hover_scatter(qapp, synth_lf):
    from tsmec.app.livedata import STORE
    from tsmec.app.widgets import TableEditor
    from tsmec.cal import tabletools
    cal = CalFile.load(synth_lf)
    t = cal.by_name["MAPTBL"]
    ed = TableEditor(cal, t)
    xs = tabletools.xs(t)
    x = xs[0] + 0.5 * (xs[1] - xs[0])
    s = {"MAP": 14.7 + x, "BARO": 14.7, "TPSV": 2.0, "AFRatio": 15.5, "RPM": 3000}
    ed.set_cursor(s)
    assert "1 (50%) and 2 (50%)" in ed.where.text() and len(ed._plot.trail) == 1
    assert ed._grid.item(0, 1).background().color().alpha() > 100
    v0 = tabletools.cells(t)
    ed.live_nudge(1)                                        # +1% x 0.5 weight each = +0.5%
    v1 = tabletools.cells(t)
    assert abs(v1[0] / v0[0] - 1.005) < 0.001 and abs(v1[1] / v0[1] - 1.005) < 0.001 and v1[2] == v0[2]
    pct = ed.live_wideband()
    assert pct is not None and "vs target" in ed.where.text()
    ed.set_cursor(dict(s, TPSV=4.6))
    assert ed.live_wideband() is None and "full throttle" in ed.where.text()
    ed._plot.resize(600, 300)
    ed._plot.grab()     # paint once: sets the frame
    assert "interpolated" in ed._plot.hover_text(x) and "between points 1 and 2" in ed._plot.hover_text(x)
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


def test_correction_view_and_apply_half(qapp, synth_lf):
    from tsmec.app.livedata import STORE
    from tsmec.app.widgets import TableEditor
    from tsmec.cal import autotune, curves, tabletools
    cal = CalFile.load(synth_lf)
    at = autotune.AutoTune(cal, settle=0)
    t = cal.by_name["MAPTBL"]
    m = at.cells[("part", 1)].map_abs
    tgt = at.cells[("part", 1)].target
    for i in range(12):
        at.feed({"MAP": m, "TPSV": 2.0, "AFRatio": tgt * 1.10, "COOL": 190, "RPM": 3000})
    STORE.autotune = at
    try:
        ed = TableEditor(cal, t)
        ed._view_box.setCurrentIndex(2)       # suggested change
        assert ed._grid.item(1, 1).text() == "+10.0%"         # 10% lean: add 10% fuel
        assert ed._grid.item(1, 1).background().color().red() > 150      # lean: red
        before = curves.points(t)[1][1]
        assert ed.apply_corrections(0.5) == 1
        assert abs(curves.points(t)[1][1] / before - 1.05) < 0.002       # half of 10%
        assert at.cells[("part", 1)].samples == 0
        ed._view_box.setCurrentIndex(0)
        assert float(ed._grid.item(1, 1).text()) == pytest.approx(tabletools.cells(t)[1], abs=10 ** -ed._dy)
    finally:
        STORE.autotune = None


def test_log_hits_range_rolling_and_profiles(window, synth_lf, tmp_path):
    from tsmec.app.livedata import STORE
    from tsmec.cal import tabletools
    w, app = window
    w._load(str(synth_lf))
    xs = tabletools.xs(w.tune.cal.by_name["MAPTBL"])
    lines = ["t,RPM,MAP,BARO,TPSV,AFRatio"]
    for i in range(40):
        x = xs[0] if i < 10 else xs[2]
        lines.append(f"{i * 0.1:.1f},{3000 + i * 50},{14.7 + x:.2f},14.7,2.0,14.5")
    log = tmp_path / "pull.csv"
    log.write_text("\n".join(lines), encoding="utf-8")
    w.log.replay(str(log))
    w.tune.show_table("MAPTBL")
    w.tune.ed._grid.selectRow(0)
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


def test_wot_trigger_saves_a_pull(window):
    from tsmec.hwcheck import reports_dir
    w, app = window
    w.log.wot.setChecked(True)
    seq = [(1.0, 1500)] * 10 + [(4.5, 3000 + 100 * i) for i in range(20)] + [(0.5, 1500)]
    for i, (tps, rpm) in enumerate(seq):
        w.log._on_sample(i * 0.1, {"TPSV": tps, "RPM": float(rpm)})
    pulls = list((reports_dir() / "pulls").glob("pull_*.csv"))
    assert len(pulls) == 1 and w.log.pull_writer is None
    assert len(pulls[0].read_text().splitlines()) > 20
