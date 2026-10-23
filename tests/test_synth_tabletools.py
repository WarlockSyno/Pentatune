"""Table tools (smooth, interpolate, paste special, cell maths, reset) on the synthetic tune
(tests/synth.py). Runs without the private fixtures; tests/test_tabletools.py has the real-tune versions.
Expectations are computed by hand from the values in synth.py (raw counts, so no unit confusion)."""
import pytest
import synth

from tsmec.cal import curves, tabletools as tt, transfer
from tsmec.cal.convert import change_map_sensor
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


def test_cell_maths_parse_and_apply(synth_lf):
    assert tt.parse_op("*1.05") == ("mul", 1.05)
    assert tt.parse_op("/2") == ("mul", 0.5)
    assert tt.parse_op("+10") == ("add", 10) and tt.parse_op("-3") == ("add", -3)
    assert tt.parse_op("+5%") == ("pct", 5) and tt.parse_op("-2 %") == ("pct", -2)
    assert tt.parse_op("=12.5") == ("set", 12.5) and tt.parse_op("12.5") == ("set", 12.5)
    for bad in ("", "abc", "*x", "/0", "=5%", "*5%"):
        assert tt.parse_op(bad) is None
    cal = CalFile.load(synth_lf)
    t = cal.by_name["WOTTBL"]                                  # raw y 500, 800, 1200; 0.001 ms per count
    tt.apply_op(cal, t, [1, 2], "*1.1")
    got = ys(cal, "WOTTBL")
    assert got[0] == 500 and abs(got[1] - 880) <= 1 and abs(got[2] - 1320) <= 1
    assert len(cal.undo_stack) == 1
    tt.apply_op(cal, t, [0], "=0.9")                           # 0.9 ms = 900 counts
    assert abs(ys(cal, "WOTTBL")[0] - 900) <= 1
    with pytest.raises(ValueError):
        tt.apply_op(cal, t, [0], "hello")


def _grouped_tables():
    """The default tune with two tables in their own group ("2 - Boost / A - Target"), written the way
    MP Tuner tags it (underscores for spaces, trailing backslash)."""
    tables = synth.default_tables()
    for t in tables:
        if t.cname in ("WSGRPM", "MAPGRD"):
            t.group = "\\2_-_Boost\\A_-_Target\\"
    return tables


def test_copy_tables_between_tunes(tmp_path):
    src = CalFile.load(synth.write_synth_mpt(tmp_path / "src.mpt", tables=_grouped_tables()))
    dst = CalFile.load(synth.write_synth_mpt(tmp_path / "dst.mpt", tables=_grouped_tables()))
    for n in ("WSGRPM", "MAPTBL"):
        t = dst.by_name[n]
        tt.scale(dst, t, list(range(len(tt.cells(t)))), percent=-10)
    steps = len(dst.undo_stack)
    names = transfer.names_in_group(dst, "2 - Boost/A - Target") + ["MAPTBL"]
    assert names == ["WSGRPM", "MAPGRD", "MAPTBL"]                       # the group's two tables, then the extra
    rep = dict(transfer.copy_tables(src, dst, names))
    assert rep == {"WSGRPM": "copied", "MAPGRD": "same", "MAPTBL": "copied"}
    assert len(dst.undo_stack) == steps + 1                              # one undo step for all three
    assert dst.text() == src.text()                                      # byte for byte, slopes included
    dst.undo()
    assert dst.text() != src.text()
    assert transfer.names_in_group(dst, "2_-_Boost\\A_-_Target\\") == transfer.names_in_group(dst, "2 - boost/a - target")
    assert transfer.names_in_group(dst, "2 - Boost") == ["WSGRPM", "MAPGRD"]          # a parent group takes its subgroups
    assert len(transfer.all_names(dst)) == len(dst.tables)


def test_copy_refuses_incompatible(synth_lf):
    src, dst = CalFile.load(synth_lf), CalFile.load(synth_lf)
    assert "type" in transfer.compatible(src.by_name["WSGRPM"], dst.by_name["MAPGRD"])
    assert transfer.compatible(src.by_name["WSGRPM"], dst.by_name["WSGRPM"]) is None
    change_map_sensor(dst, 3.0)                                          # the MAP axes now differ
    before = dst.text()
    rep = dict(transfer.copy_tables(src, dst, ["WSGRPM", "NOSUCH"]))
    assert "axis differs" in rep["WSGRPM"]
    assert rep["NOSUCH"].startswith("not in")
    assert dst.text() == before
    with pytest.raises(ValueError):
        tt.reset(dst, dst.by_name["WSGRPM"], [0], src)


def test_copy_refuses_a_different_size(tmp_path):
    longer = synth.default_tables()
    wg = next(t for t in longer if t.cname == "WSGRPM")
    longer[longer.index(wg)] = synth.byte_curve("WSGRPM", [(20, 60), (60, 120), (100, 180)], lname=wg.lname,
                                                xaxis=wg.xaxis, yaxis=wg.yaxis, desc=wg.desc, extra=wg.extra)
    src = CalFile.load(synth.write_synth_mpt(tmp_path / "a.mpt"))
    dst = CalFile.load(synth.write_synth_mpt(tmp_path / "b.mpt", tables=longer))
    why = transfer.compatible(src.by_name["WSGRPM"], dst.by_name["WSGRPM"])
    assert why and "size" in why
    before = dst.text()
    assert "size" in dict(transfer.copy_tables(src, dst, ["WSGRPM"]))["WSGRPM"] and dst.text() == before
