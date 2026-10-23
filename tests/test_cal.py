import re

import pytest

from conftest import FIX

from tsmec.cal import curves
from tsmec.cal.model import Kind
from tsmec.cal.parser import CalFile


@pytest.mark.synth_twin("test_synth_cal.py::test_round_trip_is_byte_exact")
def test_round_trip_is_byte_exact(car_mpt):
    cal = CalFile.load(car_mpt)
    assert cal.text().encode("latin-1") == car_mpt.read_bytes()


@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_cal.py::test_every_tagged_table_is_found")
def test_every_tagged_table_is_found():
    for name in ("car_3bar.mpt", "protect.tpl"):
        text = (FIX / name).read_text(encoding="latin-1")
        cal = CalFile.load(FIX / name)
        assert len(cal.tables) == len(re.findall(r"(?m)^\s*;mptblcname", text))  # not commented-out ones


@pytest.mark.synth_twin("test_synth_cal.py::test_known_values_and_kinds")
def test_known_values(car_mpt):
    cal = CalFile.load(car_mpt)
    assert cal.map_bar == 3.0
    assert round(cal.value("MPSHFT"), 1) == 13.7   # overboost cut, from the earlier review
    assert round(cal.value("STGROF")) == 3040       # launch cut
    assert round(cal.value("STGRON")) == 2624       # launch resume
    assert cal.by_name["OPTN1"].kind == Kind.BITFIELD


@pytest.mark.synth_twin("test_synth_cal.py::test_edit_changes_only_that_token")
def test_edit_changes_only_that_token(car_mpt):
    cal = CalFile.load(car_mpt)
    before = cal.lines[:]
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.yaxis.to_raw(24.0))
    cal.save()
    after = CalFile.load(car_mpt)
    assert round(after.value("MPSHFT"), 1) == 24.0
    diff = [i for i, (a, b) in enumerate(zip(before, after.lines)) if a != b]
    assert diff == [t.data[0].line]


@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_cal.py::test_stored_slopes_match_the_points", "test_synth_cal.py::test_a_hand_edited_slope_is_detected")
def test_curve_slopes_match_stored_data():
    cal = CalFile.load(FIX / "car_3bar.mpt")
    total = bad = 0
    for t in cal.tables:
        if t.kind == Kind.CURVE and curves.has_slope(t):
            total += len(curves.points(t)) - 1
            bad += len(curves.slope_mismatches(t))
    assert total > 200 and bad <= 4  # 4 hand-edited slopes in the stock data


@pytest.mark.synth_twin("test_synth_cal.py::test_curve_edit_rewrites_neighbour_slopes")
def test_curve_edit_rewrites_neighbour_slopes(car_mpt):
    cal = CalFile.load(car_mpt)
    t = cal.by_name["WSGRPM"]
    curves.set_point_y(cal, t, 1, 100)
    assert curves.points(t)[1][1] == 100
    assert curves.slope_mismatches(t) == []


def test_fuel_delivered_matches_mp_tuner_model(car_mpt):
    from tsmec.cal import fuel
    cal = CalFile.load(car_mpt)
    wot = [d for d in fuel.delivered(cal, "full") if d.pw_us > 0]
    assert [round(d.afr, 2) for d in wot[:2]] == [11.26, 11.43]
    assert all(d.target == 11.5 for d in wot)
    eng = fuel.Engine.from_cal(cal)
    assert abs(eng.afr(30, eng.pw_us(30, 11.5)) - 11.5) < 1e-9
