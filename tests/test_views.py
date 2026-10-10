import pytest

from tsmec.cal import timing, views
from tsmec.cal.parser import CalFile


def test_builtin_timing_views_track_the_exact_model(car_mpt):
    cal = CalFile.load(car_mpt)
    ev = views.Evaluator(cal)
    vs = {v.id: v for v in views.builtin()}
    for vid, full in (("timing_full", True), ("timing_part", False)):
        v = vs[vid]
        assert ev.check(v) == []
        worst = max(abs(ev.cell(v, x, y) - timing.total_advance(cal, full, x, y))
                    for x in v.x.values for y in v.y.values)
        assert worst < 1.0          # degrees vs the ECU's byte arithmetic
    val, parts = ev.cell(vs["timing_full"], 3000, 5, breakdown=True)
    assert set(parts) >= {"GOVNER[3000]", "WOTMAP[5]"}


def test_view_grid_follows_edits(car_mpt):
    cal = CalFile.load(car_mpt)
    v = views.parse_views("""
- id: t
  name: test
  x: {min: 0, max: 6000, interval: 1000}
  y: {min: 0, max: 10, interval: 5}
  expression: if(y > 4, GOVNER[x] - 1, GOVNER[x]) + MPSHFT * 0
""")[0]
    ev = views.Evaluator(cal)
    g = ev.grid(v)
    assert len(g) == 3 and len(g[0]) == 7
    assert g[0][3] == pytest.approx(g[2][3] - 1)        # top row is y = 10
    t = cal.by_name["GOVNER"]
    cal.set_raw(t, 2, t.data[2].value + 4)                # point 1's y: +4 counts
    ev.invalidate()
    step = t.yaxis.to_eng(4) - t.yaxis.to_eng(0)
    assert ev.grid(v)[2][0] == pytest.approx(g[2][0] + step)   # x = 0 sits on point 1


@pytest.mark.parametrize("bad", ["GOVNER[x", "foo(1)", "1 +", "__import__('os')", "GOVNER[x]; 1"])
def test_bad_expressions_are_refused(bad):
    with pytest.raises(views.ViewError):
        views.View("b", "b", views.Axis("x", 0, 1, 1), views.Axis("y", 0, 1, 1), bad)


def test_unknown_table_is_reported(car_mpt):
    cal = CalFile.load(car_mpt)
    v = views.View("b", "b", views.Axis("x", 0, 1, 1), views.Axis("y", 0, 1, 1), "NOPE[x] + OPTN1")
    probs = views.Evaluator(cal).check(v)
    assert any("NOPE" in p for p in probs) and any("OPTN1" in p for p in probs)
