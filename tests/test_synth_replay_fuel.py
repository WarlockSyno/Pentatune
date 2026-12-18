"""#07/#08: the Fuel sub-tab sample counts, and the skip hint when only MAPV is logged.

The Fuel sub-tab (AutoTunePanel) gets one row per sample of a replayed log when
"Run replayed log" is clicked (Log tab `_autotune_log` -> `run_rows`). Its count
line must describe the log alone: `seen` equals the rows fed, and re-running
replaces the previous run instead of accumulating on to it. A log with MAPV
(volts) but no MAP (psi) used to skip every sample with a MAPV-named reason;
since ticket 49 load_log derives MAP from the MAPV column, so a replayed MAPV
log feeds the panel (tested here), while the hint remains for rows fed straight
to AutoTune that have neither MAP nor MAPV.

Synthetic tune (tests/synth.py); logs are written here, nothing from
tests/fixtures/ is used.
"""
import pytest

pytest.importorskip("PySide6")

import test_synth_app  # noqa: E402

from tsmec.analysis.report import load_log  # noqa: E402
from tsmec.cal.autotune import AutoTune  # noqa: E402
from tsmec.cal.parser import CalFile  # noqa: E402

window = test_synth_app.window      # the GUI fixture

ROWS = 100


def _write_log(path, map_col="MAP"):
    lines = [f"t,RPM,{map_col},TPSV,AFRatio,COOL"]
    for i in range(ROWS):
        lines.append(f"{i * 0.1:.1f},3000,10.0,2.0,14.5,190")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def _replayed(window, synth_lf, tmp_path, map_col="MAP"):
    w, _app = window
    w._load(str(synth_lf))
    w.log.replay(_write_log(tmp_path / "log.csv", map_col))
    return w


# --- #07: the count line describes the replayed log alone -------------------

def test_run_rows_seen_equals_rows_with_and_without_map(synth_lf, tmp_path):
    from tsmec.app.tunetab import AutoTunePanel
    cal = CalFile.load(synth_lf)
    for map_col in ("MAP", "MAPV"):
        panel = AutoTunePanel()
        panel.set_cal(cal)
        _, rows = load_log(_write_log(tmp_path / f"{map_col.lower()}.csv", map_col))
        assert len(rows) == ROWS
        panel.run_rows(rows)
        assert panel.at.seen == ROWS


def test_fuel_count_equals_the_row_count(window, synth_lf, tmp_path):
    w = _replayed(window, synth_lf, tmp_path)
    try:
        w.log._autotune_log()
        assert w.log.autotune.at.seen == ROWS
        assert w.log.autotune.at.used > 0      # warm, steady, with MAP: most rows correct
    finally:
        w.log._stop_replay()


def test_rerunning_the_log_replaces_the_previous_run(window, synth_lf, tmp_path):
    w = _replayed(window, synth_lf, tmp_path)
    try:
        w.log._autotune_log()
        w.log._autotune_log()
        assert w.log.autotune.at.seen == ROWS
    finally:
        w.log._stop_replay()


def test_rerun_over_a_selection_then_the_whole_log(window, synth_lf, tmp_path):
    w = _replayed(window, synth_lf, tmp_path)
    try:
        w.log.hitbar.set_range((10, 39))
        w.log._autotune_log()
        assert w.log.autotune.at.seen == 30
        w.log.hitbar.set_range((0, ROWS - 1))
        w.log._autotune_log()
        assert w.log.autotune.at.seen == ROWS
    finally:
        w.log._stop_replay()


class _FakeTool:
    def __init__(self):
        self.seen = 0

    def feed(self, r):
        self.seen += 1


def test_boost_panel_rerun_does_not_accumulate(window, synth_lf, tmp_path, monkeypatch):
    from tsmec.app.panels import BoostPanel
    w = _replayed(window, synth_lf, tmp_path)
    try:
        p = BoostPanel()
        p.cal = CalFile.load(synth_lf)     # the synthetic tune has no DCWOT table: stub it
        p.refresh = lambda: None           # refresh reads WastegateTune attributes the stub lacks
        monkeypatch.setattr(BoostPanel, "make", lambda self, cal: _FakeTool())
        p.reset()
        w.log._tune_log(p)
        assert p.tool.seen == ROWS
        w.log._tune_log(p)
        assert p.tool.seen == ROWS
    finally:
        w.log._stop_replay()


# --- #08: the skip reason names MAPV when the log has MAPV but no MAP -------

def _mapv_rows(n=ROWS):
    return [{"t": i * 0.1, "RPM": 3000, "MAPV": 2.4, "TPSV": 2.0, "AFRatio": 14.5, "COOL": 190}
            for i in range(n)]


def test_skip_reason_names_mapv_when_only_mapv_is_logged(synth_lf):
    cal = CalFile.load(synth_lf)
    at = AutoTune(cal)
    for r in _mapv_rows():
        at.feed(r)
    assert at.seen == ROWS and at.used == 0
    assert at.skipped == {"missing MAP (this log has MAPV volts; log MAP too)": ROWS}


def test_missing_map_without_mapv_keeps_the_plain_reason(synth_lf):
    cal = CalFile.load(synth_lf)
    at = AutoTune(cal)
    for r in _mapv_rows():
        del r["MAPV"]
        at.feed(r)
    assert at.skipped == {"missing MAP, AFR or TPSV": ROWS}


def test_map_is_used_when_present_alongside_mapv(synth_lf):
    from tsmec.cal import curves
    cal = CalFile.load(synth_lf)
    t = cal.by_name["MAPTBL"]
    m = curves.points(t)[1][0]     # the x of point 1, absolute psi
    at = AutoTune(cal, settle=0)
    for r in _mapv_rows(20):
        at.feed(dict(r, MAP=m))
    assert at.used == 20 and not at.skipped


def test_fuel_subtab_uses_the_derived_map_when_only_mapv_is_logged(window, synth_lf, tmp_path):
    """Ticket 49: load_log derives MAP from the MAPV column through the open tune's
    sensor scale, so a MAPV-only replay feeds the Fuel panel instead of skipping
    every sample with the "missing MAP" hint. The hint itself is still pinned by
    test_skip_reason_names_mapv_when_only_mapv_is_logged on rows fed straight to
    AutoTune (a log with neither MAP nor MAPV)."""
    w = _replayed(window, synth_lf, tmp_path, map_col="MAPV")
    try:
        w.log._autotune_log()
        text = w.log.autotune.status.text()
        used = int(text.split(" of ")[0])
        assert used > 0
        assert "missing MAP" not in text
    finally:
        w.log._stop_replay()
