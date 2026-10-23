"""Fuel by target AFR on the synthetic tune (tests/synth.py): retargeting rescales pulsewidth, log suggestions.
Runs without the private fixtures. The MP Tuner model oracle for delivered AFR (11.26 / 11.43 on the car's
tune) stays in tests/test_cal.py: it compares against numbers from MP Tuner itself, which an invented tune cannot give.
Expectations are computed by hand from the values in synth.py."""
import pytest

from tsmec.cal import curves, fuel
from tsmec.cal.parser import CalFile


def ys(cal, name):
    return [y for _, y in curves.points(cal.by_name[name])]


def test_full_throttle_retarget_scales_pulsewidth_and_undoes(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["WOTTBL"]
    before = curves.points(t)                                    # raw y 500, 800, 1200
    fuel.set_targets(cal, "full", [v * 0.9 for v in fuel.targets(cal, "full")])      # 11.5 -> 10.35 everywhere
    got = ys(cal, "WOTTBL")                                      # y / 0.9: 555.6, 888.9, 1333.3
    assert all(abs(g - e) <= 1 for g, e in zip(got, (556, 889, 1333)))
    assert curves.slope_mismatches(t) == []
    assert fuel.targets(cal, "full")[20] == pytest.approx(10.35, abs=0.01)
    cal.undo()
    assert curves.points(t) == before and fuel.targets(cal, "full") == [11.5] * 61


def test_part_throttle_retarget_uses_the_target_at_each_points_map(synth_lf):
    cal = CalFile.load(synth_lf)
    # MAPTBL x = 20, 60, 100 counts = 17.0, 21.6, 26.2 psi absolute: the first sits on the 14.7 part of the
    # target list (indices 0..19), the other two on the 13.0 part (20..60)
    fuel.set_targets(cal, "part", [12.0] * 61)
    got = ys(cal, "MAPTBL")                                      # 400 * 14.7/12, 700 * 13/12, 1000 * 13/12
    assert all(abs(g - e) <= 1 for g, e in zip(got, (490, 758, 1083)))
    assert curves.slope_mismatches(cal.by_name["MAPTBL"]) == []


def test_log_suggestion_is_measured_over_target_and_applies(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["WOTTBL"]
    x, y = curves.points(t)[2]                                   # x = 120, y = 1200
    m = fuel.point_map_abs(t, x)
    assert m == pytest.approx(120 * 29.4 / 255 + 14.7)           # the x axis is gauge psi; +14.7 for absolute
    rows = [{"MAP": m, "AFRatio": 11.5 * 1.05, "TPSV": 4.6} for _ in range(20)]
    s = fuel.suggest(cal, "full", rows)
    assert len(s) == 1 and s[0].point == 2 and s[0].factor == pytest.approx(1.05)
    fuel.apply_suggestions(cal, "full", s)
    assert abs(ys(cal, "WOTTBL")[2] - 1260) <= 1                 # 1200 * 1.05
    assert ys(cal, "WOTTBL")[:2] == [500, 800]                   # other points untouched
