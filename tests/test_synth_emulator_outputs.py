"""The Emulator tab's prototype screen (ticket 30): the compute/refresh worker,
the stacked output tables, the sliders, the baseline-vs-modified delta view,
the playhead-synced strip charts and the permanent disclaimer.

All tests run on the synthetic tune (tests/synth.py) with the emulator run
injected (the same pattern as tests/test_synth_replay_check.py): no private
fixtures, no ASM, no hardware, offscreen Qt.
"""
import os
import threading
import time

import pytest
import synth

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor                    # noqa: E402
from PySide6.QtWidgets import QApplication          # noqa: E402

from tsmec.app import emulator as EM                # noqa: E402
from tsmec.app.emulator import (DISCLAIMER, GRID_RPM_POINTS, TABLE_SPECS,   # noqa: E402
                                compute_grid, grid_interpolate, knock_retard_ram,
                                map_psi_to_counts, modified_cal_copy, o2_trim_ram)
from tsmec.cal.parser import CalFile                # noqa: E402
from tsmec.emu.scenarios import AD_MAP, Scenario, ScenarioResult  # noqa: E402


# ------------------------------------------------------------------ helpers
def synth_with_wotmap(tmp_path, name="synth.mpt"):
    """The synthetic tune plus a WOTMAP curve, whose x axis is the psi -> MAP
    count conversion the existing spark check already uses."""
    tables = synth.default_tables() + [
        synth.byte_curve("WOTMAP", [(20, 60), (60, 120), (100, 180), (140, 220)],
                         xaxis="MAP 0 29.4 psi", yaxis="Pulsewidth 0 65.535 ms",
                         lname="WOT fuel", extra={"mpmapaxis": "x"}),
    ]
    return synth.write_synth_mpt(tmp_path / name, synth.LF, tables=tables)


def stub_run(*, pw_raw=500, spark_raw=40, wg_raw=100, dwell_raw=1200, rpm_x=8,
             error_above_rpm=None, rows=30):
    """A stand-in for scenarios.run_scenario: constant main-loop rows keyed off
    the scenario's own stimulus (500 raw = 2.0 ms, 40 raw = 20.0 deg)."""

    def run(sc, fw, **kw):
        res = ScenarioResult(name=sc.name)
        rpm = sc.value_at(sc.rpm, sc.duration_ms)
        for i in range(rows):
            res.rows.append({
                "loop": i, "t_us": i * 10750.0, "loop_us": 9000.0,
                "stack_bytes": 10, "inj_pw_raw": pw_raw,
                "spark_adv_raw": spark_raw, "spark_adv_deg": spark_raw / 2,
                "dwell_raw": dwell_raw, "wg_duty_raw": wg_raw,
                "rpm_raw": int(rpm * rpm_x),
                "map_raw": sc.ad[AD_MAP][0][1], "baro_raw": 49,
                "fuel_cut": "", "outputs": "", "faults": "42",
            })
        if error_above_rpm is not None and rpm > error_above_rpm:
            res.error = "chip escalation: stub"
        return res

    return run


def stub_tables(points, spark=20.0, pw=2.0, wg=30.0, dwell=1200.0):
    """A fully valid GridResult for UI tests (injected runner)."""
    maps = sorted({m for _, m in points})
    rpms = sorted({r for r, _ in points})
    tables = {key: [[v for _ in rpms] for _ in maps]
              for key, v in (("spark", spark), ("fuel_pw", pw),
                             ("wg_duty", wg), ("dwell", dwell))}
    return EM.GridResult(points=list(points), tables=tables, invalid={})


def wait_until(app, cond, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


# ------------------------------------------------------- pure: compute_grid
def test_compute_grid_decodes_spark_and_fuel_pw():
    points = [(rpm, 100) for rpm in GRID_RPM_POINTS]
    res = compute_grid(None, points, run=stub_run())
    assert set(res.tables) == {s.key for s in TABLE_SPECS}
    maps = sorted({m for _, m in points})
    for r in range(len(maps)):
        for c in range(len(GRID_RPM_POINTS)):
            assert res.tables["spark"][r][c] == pytest.approx(20.0)    # 40 raw x 0.5 deg
            assert res.tables["fuel_pw"][r][c] == pytest.approx(2.0)   # 500 raw x 0.004 ms
            assert res.tables["wg_duty"][r][c] == pytest.approx(100.0)
            assert res.tables["dwell"][r][c] == pytest.approx(1200.0)
    assert res.invalid == {}


def test_validated_outputs_are_only_the_harness_channels():
    """The validated list is the accuracy harness's own compared channels:
    FINADV (spark) and InjPW (fuel PW). WG duty and dwell stay unvalidated."""
    assert {s.key for s in TABLE_SPECS if s.validated} == {"spark", "fuel_pw"}
    assert {s.key for s in TABLE_SPECS if not s.validated} == {"wg_duty", "dwell"}
    for s in TABLE_SPECS:
        if not s.validated:
            assert "unvalidated" in s.label.lower() or s.note


def test_compute_grid_hides_numbers_where_the_run_failed():
    points = [(rpm, 100) for rpm in GRID_RPM_POINTS]
    res = compute_grid(None, points, run=stub_run(error_above_rpm=3200))
    shown = failed = 0
    for r in range(len(res.tables["spark"])):
        for c, rpm in enumerate(GRID_RPM_POINTS):
            if res.tables["spark"][r][c] is None:
                failed += 1
                assert res.invalid[(r, c)], "a hidden point must say why"
            else:
                shown += 1
    assert shown and failed, "the stub must fail some points and pass others"


def test_compute_grid_reports_progress_and_honours_cancel():
    points = [(rpm, 100) for rpm in GRID_RPM_POINTS]
    seen = []
    cancel = threading.Event()

    def progress(frac):
        seen.append(frac)
        if len(seen) == 2:
            cancel.set()          # cancel as soon as the second point has run

    res = compute_grid(None, points, run=stub_run(), progress=progress,
                       cancelled=cancel.is_set)
    assert seen[0] == pytest.approx(0.0)
    assert seen[-1] == pytest.approx(1.0)
    total = sum(1 for row in res.tables["spark"] for v in row if v is not None)
    assert total < len(points), "cancelling must leave the remaining points uncomputed"


class FakeFw:
    """addr() resolves every symbol: enough for the RAM-event plumbing."""

    def addr(self, name):
        return 0x10 + (len(name) % 16)


def test_compute_grid_ram_inputs_reach_the_scenario_as_events():
    captured = []

    def run(sc, fw, **kw):
        captured.append(sc)
        return stub_run()(sc, fw, **kw)

    ram = {"AutoCalCell1": 140, "Cylinder1Retard": 10}
    points = [(rpm, 100) for rpm in GRID_RPM_POINTS]
    compute_grid(FakeFw(), points, run=run, ram_inputs=ram, duration_ms=1000.0)
    sc = captured[0]
    assert isinstance(sc, Scenario)
    ram_events = [(t, fn) for t, lab, fn in sc.events if "RAM" in lab]
    assert ram_events, "the forced RAM inputs must ride along as scenario events"
    # the writes re-apply across the run (the firmware's own loops would
    # otherwise overwrite the forced values)
    assert ram_events[0][0] == 0.0 and len(ram_events) > 1


def test_map_psi_to_counts_uses_the_wotmap_axis(tmp_path):
    cal = CalFile.load(synth_with_wotmap(tmp_path))
    axis = cal.by_name["WOTMAP"].xaxis
    assert map_psi_to_counts(cal, 10.0) == axis.to_raw(10.0)
    assert map_psi_to_counts(cal, -50.0) == axis.to_raw(axis.lo)   # clamped, never negative
    assert map_psi_to_counts(cal, 500.0) == axis.to_raw(axis.hi)
    plain = CalFile.load(synth.write_synth_mpt(tmp_path / "plain.mpt", synth.LF))
    assert map_psi_to_counts(plain, 10.0) is None                 # no WOTMAP: no conversion


def test_modified_cal_copy_edits_a_copy_not_the_open_tune(tmp_path):
    cal = CalFile.load(synth_with_wotmap(tmp_path))
    before = cal.text()
    copy = modified_cal_copy(cal, 18.0)
    assert cal.by_name["MPSHFT"].data[0].value == 137            # the open tune is untouched
    assert cal.text() == before
    assert copy.by_name["MPSHFT"].data[0].value == 180           # 18.0 psi x 10
    assert copy.text() != cal.text()
    assert copy.path != cal.path                                 # a different file behind the copy
    assert modified_cal_copy(cal, 13.7).text() == cal.text()      # the tune's own value: no change


def test_slider_ram_mappings():
    o2 = o2_trim_ram(10.0)
    assert o2 and all(v == 141 for v in o2.values())              # 128 x 1.10, rounded
    assert all(k.startswith("AutoCalCell") for k in o2)
    assert o2_trim_ram(0.0) == {}                                 # no trim: nothing forced
    assert knock_retard_ram(0.0) == {}
    kr = knock_retard_ram(5.5)
    assert kr and all(v == 11 for v in kr.values())               # half-degree counts
    assert all(v <= 63 for v in knock_retard_ram(31.0).values())  # the firmware caps at 63


def test_grid_interpolate_bilinear_and_none_handling():
    points = [(r, m) for m in (0, 100, 200) for r in (1000, 3000)]
    res = compute_grid(None, points, run=stub_run())
    assert grid_interpolate(res, (1000, 3000), (0, 200), 2000, 100)["spark"] == pytest.approx(20.0)
    tables = {"spark": [[0.0, 10.0], [10.0, 20.0], [20.0, 30.0]]}
    got = grid_interpolate(EM.GridResult(points, tables, {}), (1000, 3000), (0, 200), 2000, 100)
    assert got["spark"] == pytest.approx(15.0)
    hole = {"spark": [[None, 10.0], [10.0, 20.0], [20.0, 30.0]]}
    got = grid_interpolate(EM.GridResult(points, hole, {}), (1000, 3000), (0, 200), 1000, 0)
    assert got["spark"] is None, "a hole in the grid must not invent a number"


def test_compute_grid_survives_pathological_grid_sizes():
    points = [(r * 10, m) for m in range(40) for r in range(40)]   # 1600 points, 40 per axis
    seen = []
    res = compute_grid(None, points, run=stub_run(rows=1), progress=seen.append)
    assert sum(1 for row in res.tables["spark"] for v in row) == 1600
    assert len(seen) == 1601                                       # one update per point + the final one


# ------------------------------------------------------------- UI (offscreen)
@pytest.fixture
def app():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def tab(tmp_path, app):
    cal = CalFile.load(synth_with_wotmap(tmp_path))
    asm = tmp_path / "fake.asm"
    asm.write_text("; not assembled: tests inject the runner\n")
    from tsmec.app.emulator import EmulatorTab
    t = EmulatorTab(lambda: str(asm), lambda: cal, saved=lambda: None)
    yield t, app, cal
    t.stop_worker()


def test_outputs_tab_first_with_disclaimer_and_advanced_runner(tab):
    t, app, cal = tab
    t.show()
    app.processEvents()
    assert t.tabs.tabText(0) == "Outputs"
    assert t.disclaimer.text() == DISCLAIMER
    assert t.disclaimer.isVisible(), "the disclaimer must be permanently visible on the tab"
    adv_i = [i for i in range(t.tabs.count()) if t.tabs.tabText(i) == "Advanced"][0]
    adv = t.tabs.widget(adv_i)
    assert adv.findChild(type(t.routine)) is t.routine            # the routine runner lives under Advanced
    assert "no interrupts" not in EM.INTRO, "the stale INTRO claim must be gone"
    assert "model" in EM.INTRO.lower()


def test_compute_gating_follows_the_tab_s_own_channel_rules(tmp_path, app):
    from tsmec.app.emulator import EmulatorTab
    cal = CalFile.load(synth_with_wotmap(tmp_path))
    plain = CalFile.load(synth.write_synth_mpt(tmp_path / "plain.mpt", synth.LF))
    asm = tmp_path / "fake.asm"
    asm.write_text("; stub\n")

    t = EmulatorTab(lambda: str(asm), lambda: cal, saved=lambda: None)
    t._update_gating()
    ok, why = t.can_compute()
    assert ok and t.compute_btn.isEnabled() and not why
    t.stop_worker()
    t.deleteLater()

    t2 = EmulatorTab(lambda: "", lambda: cal, saved=lambda: None)   # no ASM
    t2._update_gating()
    ok, why = t2.can_compute()
    assert not ok and "firmware" in why.lower() and not t2.compute_btn.isEnabled()
    t2.deleteLater()

    t3 = EmulatorTab(lambda: str(asm), lambda: plain, saved=lambda: None)   # no MAP axis
    t3._update_gating()
    ok, why = t3.can_compute()
    assert not ok and why and not t3.compute_btn.isEnabled()
    assert "map" in why.lower()
    t3.deleteLater()


def test_compute_worker_fills_tables_readouts_and_unvalidated_notes(tab):
    t, app, cal = tab
    got = {}

    def runner(c, points, ram, *, progress=None, cancelled=None):
        got["cal_text"], got["points"], got["ram"] = c.text(), points, ram
        return stub_tables(points)

    t.grid_runner = runner
    t._update_gating()
    t.compute()
    assert wait_until(app, lambda: t._thread is None)
    assert got["cal_text"] == cal.text()
    assert got["points"], "the grid must be built from the rpm x MAP points"
    assert t.tables["spark"].heat.item(0, 0).text() == "20.0"
    assert t.tables["fuel_pw"].heat.item(0, 0).text() == "2.0"
    assert "unvalidated" in t.table_notes["wg_duty"].text().lower()
    assert "unvalidated" in t.table_notes["dwell"].text().lower()
    assert "unvalidated" not in t.table_notes["spark"].text().lower()
    assert t.readouts["spark"].text() and t.readouts["fuel_pw"].text()
    assert "unvalidated" in t.readouts["wg_duty"].toolTip().lower()


def test_max_boost_slider_writes_a_copy_never_the_open_tune(tab):
    t, app, cal = tab
    cals = []

    def runner(c, points, ram, *, progress=None, cancelled=None):
        cals.append(c)
        return stub_tables(points)

    t.grid_runner = runner
    t.max_boost.setValue(180)          # 18.0 psi; the tune holds 13.7
    t.compute()
    assert wait_until(app, lambda: t._thread is None)
    assert len(cals) == 2, "baseline and modified run separately"
    texts = {c.text() for c in cals}
    assert len(texts) == 2
    assert {c.by_name["MPSHFT"].data[0].value for c in cals} == {137, 180}
    assert cal.by_name["MPSHFT"].data[0].value == 137      # the open tune is untouched


def test_ram_sliders_reach_the_runner_and_never_touch_the_tune(tab):
    t, app, cal = tab
    rams = []

    def runner(c, points, ram, *, progress=None, cancelled=None):
        rams.append(ram)
        return stub_tables(points)

    t.grid_runner = runner
    t.o2_trim.setValue(10)
    t.knock_retard.setValue(11)        # the slider ticks in half degrees: 5.5 deg
    text_before = cal.text()
    t.compute()
    assert wait_until(app, lambda: t._thread is None)
    assert rams[0].get("AutoCalCell1") == 141
    assert rams[0].get("Cylinder1Retard") == 11
    assert cal.text() == text_before, "RAM sliders must never edit the tune"


def test_stale_marking_when_the_tune_changes(tab):
    t, app, cal = tab
    t.grid_runner = lambda c, points, ram, *, progress=None, cancelled=None: stub_tables(points)
    t._update_gating()
    assert "stale" not in t.stale_label.text().lower()
    t.compute()
    assert wait_until(app, lambda: t._thread is None)
    assert "stale" not in t.stale_label.text().lower()
    with cal.edit("test"):
        cal.set_raw(cal.by_name["MPSHFT"], 0, 200)
    t._check_stale()
    assert "stale" in t.stale_label.text().lower()
    t._update_gating()
    assert t.compute_btn.isEnabled(), "a stale screen must offer Compute again"
    # a slider move stales the results too
    t.stale_label.setText("")
    t.max_boost.setValue(150)
    t._check_stale()
    assert "stale" in t.stale_label.text().lower()


def test_baseline_vs_modified_delta_shading_and_callout(tab):
    t, app, cal = tab

    def runner(c, points, ram, *, progress=None, cancelled=None):
        # the modified copy (MPSHFT moved) sparks more or less depending on the slider
        boost = c.by_name["MPSHFT"].data[0].value
        return stub_tables(points, spark=20.0 if boost == 137 else (22.0 if boost == 180 else 18.0))

    t.grid_runner = runner
    t.max_boost.setValue(180)
    t.compute()
    assert wait_until(app, lambda: t._thread is None)
    item = t.delta_grid.item(0, 0)
    assert item is not None and item.text().startswith("+2.0")
    greens = {QColor("#27ae60").getRgb()[:3], QColor("#4cc77f").getRgb()[:3]}
    assert item.background().color().getRgb()[:3] in greens, "higher must shade green"
    callout = t.delta_label.text()
    assert "20.0" in callout and "22.0" in callout, "the callout shows baseline and modified at the pointer"
    # a lower value shades red
    t.max_boost.setValue(100)
    t.compute()
    assert wait_until(app, lambda: t._thread is None)
    item = t.delta_grid.item(0, 0)
    reds = {QColor("#d64545").getRgb()[:3], QColor("#ec6a6a").getRgb()[:3]}
    assert item.text().startswith("-")
    assert item.background().color().getRgb()[:3] in reds


def test_show_hide_checkboxes_per_table(tab):
    t, app, cal = tab
    t.grid_runner = lambda c, points, ram, *, progress=None, cancelled=None: stub_tables(points)
    t.compute()
    assert wait_until(app, lambda: t._thread is None)
    t.show()
    app.processEvents()
    box = t.table_boxes["spark"]
    box.setChecked(False)
    assert not t.tables["spark"].isVisible()
    box.setChecked(True)
    assert t.tables["spark"].isVisible()


def test_strip_charts_exist_and_follow_the_playhead(tab):
    t, app, cal = tab
    t.grid_runner = lambda c, points, ram, *, progress=None, cancelled=None: stub_tables(points)
    t.compute()
    assert wait_until(app, lambda: t._thread is None)
    from tsmec.app.widgets import StripChart
    assert t.charts and all(isinstance(c, StripChart) for c in t.charts.values())
    assert "RPM" in t.charts
    t._set_cycle_t(4500)
    assert t.cycle_slider.value() == 4500
    assert t.readouts["rpm"].text()
    for c in t.charts.values():
        assert len(c.buf) > 0, "charts must carry the cycle up to the playhead"
    # scrubbing back rewinds the readouts to the cycle's first keyframe
    t._set_cycle_t(0)
    assert "800" in t.readouts["rpm"].text()
    assert t.play_btn.isEnabled()


def test_compute_failure_shows_an_explaining_state(tab):
    t, app, cal = tab

    def runner(c, points, ram, *, progress=None, cancelled=None):
        raise RuntimeError("boom")

    t.grid_runner = runner
    t.compute()
    assert wait_until(app, lambda: t._thread is None)
    assert "boom" in t.state.text()
    assert t.compute_btn.isEnabled(), "a failed compute must leave the button usable"


def test_cancel_button_stops_the_worker(tab):
    t, app, cal = tab
    started = []

    def runner(c, points, ram, *, progress=None, cancelled=None):
        started.append(1)
        for _ in range(50):
            if cancelled():
                break
            time.sleep(0.01)
        return stub_tables(points)

    t.grid_runner = runner
    t.compute()
    wait_until(app, lambda: bool(started))
    t.cancel_btn.click()
    assert wait_until(app, lambda: t._thread is None, timeout=10)
    assert t.state.text(), "the cancelled run must say so, not fail silently"
