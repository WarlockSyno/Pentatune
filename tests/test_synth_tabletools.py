"""Table tools (smooth, interpolate, paste special, cell maths, reset) on the synthetic tune
(tests/synth.py). Runs without the private fixtures; tests/test_tabletools.py has the real-tune versions.
Expectations are computed by hand from the values in synth.py (raw counts, so no unit confusion)."""
import pytest

from tsmec.cal import curves, tabletools as tt
from tsmec.cal.parser import CalFile


def ys(cal, name):
    return [y for _, y in curves.points(cal.by_name[name])]


def test_cells_match_editor_values(synth_lf):
    cal = CalFile.load(synth_lf)
    wg = cal.by_name["WSGRPM"]
    assert tt.cells(wg) == [pytest.approx(y / 10) for y in (60, 120, 180, 170)]          # 0.1 psi per count
    assert tt.xs(wg) == [pytest.approx(x * 32) for x in (20, 60, 100, 140)]               # 32 rpm per count
    assert len(tt.cells(cal.by_name["MPSHFT"])) == 1 and tt.cells(cal.by_name["MPSHFT"])[0] == pytest.approx(13.7)
    assert tt.cells(cal.by_name["MAPGRD"]) == [pytest.approx(v * 29.4 / 255) for v in (20, 30, 40, 50, 60, 70)]


def test_smooth_is_one_undo_step_and_keeps_the_ends(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["WSGRPM"]
    before = tt.cells(t)
    tt.smooth(cal, t, [0, 1, 2, 3])
    after = tt.cells(t)
    assert after[0] == before[0] and after[3] == before[3] and after != before
    assert len(cal.undo_stack) == 1
    assert curves.slope_mismatches(t) == []
    rough = lambda v: sum(abs(v[i - 1] - 2 * v[i] + v[i + 1]) for i in range(1, len(v) - 1))  # noqa: E731
    assert rough(after) < rough(before)
    cal.undo()
    assert tt.cells(t) == before


def test_interpolate_is_a_straight_line_by_x(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["WSGRPM"]
    tt.interpolate(cal, t, [0, 1, 2, 3])
    got = ys(cal, "WSGRPM")
    # from raw 60 at x=20 to raw 170 at x=140, x spaced 40 apart: 96.7 and 133.3
    assert got[0] == 60 and got[3] == 170
    assert abs(got[1] - 96.67) <= 1 and abs(got[2] - 133.33) <= 1
    assert curves.slope_mismatches(t) == []


def test_paste_special_multiply_and_undo(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["MAPTBL"]
    original = cal.text()
    clip = tt.parse_clipboard(tt.copy_text(t, [0, 1], with_axis=True))
    assert len(clip.row_labels) == 2 and len(clip.col_labels) == 1
    tt.paste_special(cal, t, [0, 1], [10, 10], "multiply_pct")
    got = ys(cal, "MAPTBL")
    assert abs(got[0] - 440) <= 1 and abs(got[1] - 770) <= 1 and got[2] == 1000        # untouched point stays
    assert curves.slope_mismatches(t) == []
    tt.paste_special(cal, t, [0], [10], "multiply_pct_half")
    assert abs(ys(cal, "MAPTBL")[0] - 462) <= 1                                        # 440 * 1.05
    cal.undo()
    cal.undo()
    assert cal.text() == original


def test_paste_modes_and_clamp(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["WSGRPM"]
    v0 = tt.cells(t)
    tt.paste_special(cal, t, [0], [2], "add")
    assert tt.cells(t)[0] == pytest.approx(v0[0] + 2, abs=0.1)
    tt.paste_special(cal, t, [0], [2], "subtract")
    assert tt.cells(t)[0] == pytest.approx(v0[0], abs=0.1)
    tt.set_value(cal, t, [0, 1], 500)                      # clamped to the axis top
    assert tt.cells(t)[:2] == [t.yaxis.hi] * 2
    tt.scale(cal, t, [2], add=-1000)
    assert tt.cells(t)[2] == t.yaxis.lo
    with pytest.raises(ValueError):
        tt.paste_special(cal, t, [0, 1], [1, 2, 3], "replace")


def test_scale_scalar_and_array(synth_lf):
    cal = CalFile.load(synth_lf)
    tt.scale(cal, cal.by_name["MPSHFT"], [0], add=1.0)
    assert round(cal.value("MPSHFT"), 1) == 14.7
    arr = cal.by_name["MAPGRD"]
    tt.scale(cal, arr, [0, 1], percent=100)                # 20 -> 40, 30 -> 60 counts, third cell untouched
    assert [d.value for d in arr.data[:3]] == [40, 60, 40]


def test_reset_from_an_unmodified_copy(synth_lf):
    cal, orig = CalFile.load(synth_lf), CalFile.load(synth_lf)
    t = cal.by_name["WOTTBL"]
    before = tt.cells(t)
    tt.scale(cal, t, [0, 1, 2], percent=20)
    tt.reset(cal, t, [0, 1], orig)
    v = tt.cells(t)
    assert v[:2] == before[:2] and v[2] != before[2]
    assert curves.slope_mismatches(t) == []


def test_clipboard_forms():
    assert tt.parse_clipboard("1\t2\n3\t4\n").values == [1, 2, 3, 4]
    c = tt.parse_clipboard("\t1000\t2000\n-5\t1\t2\n0\t3\t4")
    assert c.col_labels == ["1000", "2000"] and c.row_labels == ["-5", "0"] and c.values == [1, 2, 3, 4]
