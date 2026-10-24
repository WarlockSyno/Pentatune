import pytest

from conftest import FIX

from tsmec.cal.convert import change_map_sensor, resize_injectors
from tsmec.cal.parser import CalFile

# Tables the owner tuned by hand after MP Tuner made the 3-bar file.
TUNED = {"WSGRPM", "LOWBST", "STGBST", "WSGTIM", "WSGCLT", "WSGCHG", "MXSBST", "WSGPRT", "PTEADJ",
         "MAPIDL", "MAPTBL", "WOTTBL"}


@pytest.mark.needs_fixtures("protect.tpl")
def test_two_to_three_bar_matches_mp_tuner():
    two = CalFile.load(FIX / "protect.tpl")
    three = CalFile.load(FIX / "car_3bar.mpt")
    assert change_map_sensor(two, 3.0) == []
    same = off_by_slope = 0
    for t in three.tables:
        if not t.mapaxis or t.cname in TUNED:
            continue
        a = [d.value for d in two.by_name[t.cname].data]
        b = [d.value for d in t.data]
        diffs = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        if not diffs:
            same += 1
        else:  # only 1/256-count slope rounding allowed
            assert all(abs(a[i] - b[i]) <= 1 for i in diffs), t.cname
            off_by_slope += 1
    assert same >= 85 and off_by_slope <= 3
    assert two.map_bar == 3.0
    assert two.by_name["MPSHFT"].tags["mpyaxis"] == three.by_name["MPSHFT"].tags["mpyaxis"]


@pytest.mark.needs_fixtures("protect.tpl")
@pytest.mark.synth_twin("test_synth_convert.py::test_map_change_is_one_undo_step")
def test_map_change_is_one_undo_step():
    cal = CalFile.load(FIX / "protect.tpl")
    before = cal.text()
    change_map_sensor(cal, 3.0)
    cal.undo()
    assert cal.text() == before and cal.map_bar == 2.0


@pytest.mark.synth_twin("test_synth_convert.py::test_injector_resize_scales_fuel")
def test_injector_resize_scales_fuel(car_mpt):
    cal = CalFile.load(car_mpt)
    t = cal.by_name["MAPTBL"]
    y_before = t.data[4].value
    fuel_parms_before = cal.header["mpfuelparms"]
    resize_injectors(cal, 80.0)
    assert abs(t.data[4].value - y_before * 55 / 80) <= 1
    assert cal.header["mpinjsize"] == "80.0"
    assert cal.header["mpfuelparms"] == fuel_parms_before


@pytest.mark.synth_twin("test_synth_fuel.py::test_full_throttle_retarget_scales_pulsewidth_and_undoes", "test_synth_fuel.py::test_part_throttle_retarget_uses_the_target_at_each_points_map")
def test_fuel_targets_scale_pulsewidth(car_mpt):
    from tsmec.cal import curves, fuel
    cal = CalFile.load(car_mpt)
    t = cal.by_name["WOTTBL"]
    before = curves.points(t)
    tgt = fuel.targets(cal, "full")
    rich = [v * 0.9 for v in tgt]          # 10% richer everywhere
    fuel.set_targets(cal, "full", rich)
    for (x, y0), (_x, y1) in zip(before, curves.points(t)):
        assert abs(y1 - y0 / 0.9) <= 1
    assert curves.slope_mismatches(t) == []
    assert abs(fuel.targets(cal, "full")[20] - tgt[20] * 0.9) < 0.01
    cal.undo()
    assert curves.points(t) == before


@pytest.mark.synth_twin("test_synth_fuel.py::test_log_suggestion_is_measured_over_target_and_applies")
def test_fuel_suggestions_from_log(car_mpt):
    from tsmec.cal import curves, fuel
    cal = CalFile.load(car_mpt)
    t = cal.by_name["WOTTBL"]
    x, y = curves.points(t)[2]
    m = fuel.point_map_abs(t, x)
    target = fuel.afr_at(fuel.targets(cal, "full"), m)
    rows = [{"MAP": m, "AFRatio": target * 1.05, "TPSV": 4.6} for _ in range(20)]
    s = fuel.suggest(cal, "full", rows)
    assert len(s) == 1 and s[0].point == 2 and abs(s[0].factor - 1.05) < 1e-6
    fuel.apply_suggestions(cal, "full", s)
    assert abs(curves.points(t)[2][1] - y * 1.05) <= 1
