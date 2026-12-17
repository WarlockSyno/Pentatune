"""Fuel by target AFR on the synthetic tune (tests/synth.py): retargeting rescales pulsewidth, log suggestions.
Runs without the private fixtures. The MPTune model oracle for delivered AFR (11.26 / 11.43 on the car's
tune) stays in tests/test_cal.py: it compares against numbers from MPTune itself, which an invented tune cannot give.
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


# ---------- live model AFR at a logged point (ticket 09) ----------
def test_model_afr_is_the_delivered_model_at_every_table_point(synth_lf):
    cal = CalFile.load(synth_lf)
    # each fuel table, picked by throttle position exactly like suggest() does
    for which, tps in (("none", 0.5), ("part", 2.0), ("full", 4.6)):
        for d in fuel.delivered(cal, which):
            assert fuel.model_afr(cal, d.map_abs, tps) == pytest.approx(d.afr)


def test_model_afr_interpolates_the_pulsewidth_between_points(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["WOTTBL"]
    (x1, y1), (x2, y2) = curves.points(t)[1:3]
    m1, m2 = fuel.point_map_abs(t, x1), fuel.point_map_abs(t, x2)
    mid = (m1 + m2) / 2
    eng = fuel.Engine.from_cal(cal)
    assert fuel.model_afr(cal, mid, 4.6) == pytest.approx(eng.afr(mid, (y1 + y2) / 2 * fuel.PW_FACTOR))


def test_model_afr_throttle_mode_boundaries_match_suggest(synth_lf):
    cal = CalFile.load(synth_lf)
    # at the boundary TPS values, the same MAP goes to the same table suggest() would pick
    for which, tps in (("none", 0.89), ("part", 0.9), ("full", 4.0)):
        t = cal.by_name[fuel.TABLES[which]]
        m = fuel.point_map_abs(t, curves.points(t)[0][0])
        assert fuel.model_afr(cal, m, tps) == pytest.approx(fuel.delivered(cal, which)[0].afr)


def test_model_afr_needs_a_throttle_mode_and_a_fuel_model_header(synth_lf, tmp_path):
    from tsmec.cal.parser import CalFile
    cal = CalFile.load(synth_lf)
    assert fuel.model_afr(cal, 20.0, None) is None          # no TPSV: throttle mode unknown
    text = "\n".join(line for line in synth_lf.read_text().splitlines()
                     if "mpfuelparms" not in line) + "\n"
    nohdr = tmp_path / "nohdr.mpt"
    nohdr.write_text(text)
    cal2 = CalFile.load(nohdr)
    with pytest.raises(ValueError):
        fuel.model_afr(cal2, 20.0, 2.0)
