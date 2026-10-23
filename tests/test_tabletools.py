import pytest

from tsmec.cal import curves, ramp, tabletools as tt, transfer
from tsmec.cal.convert import change_map_sensor
from tsmec.cal.parser import CalFile


def _slopes_ok(t):
    assert curves.slope_mismatches(t) == []


@pytest.mark.synth_twin("test_synth_tabletools.py::test_cells_match_editor_values")
def test_cells_match_editor_values(car_mpt):
    cal = CalFile.load(car_mpt)
    wot = cal.by_name["WOTMAP"]
    pts = curves.points(wot)
    assert tt.cells(wot) == [wot.yaxis.to_eng(y) for _, y in pts]
    assert tt.xs(wot) == [wot.xaxis.to_eng(x) for x, _ in pts]
    assert len(tt.cells(cal.by_name["MPSHFT"])) == 1
    assert tt.cells(cal.by_name["LNCBDT"]) == [3, 3, 5, 5, 7, 7, 7, 7]
    pr = cal.by_name["PRIRMP"]
    assert tt.editable(pr) and len(tt.cells(pr)) == 40
    assert tt.cells(pr)[:2] == list(map(float, ramp.cell(pr, "ramp", 0)))


@pytest.mark.synth_twin("test_synth_tabletools.py::test_smooth_is_one_undo_step_and_keeps_the_ends")
def test_smooth_wotmap_one_undo_step(car_mpt):
    cal = CalFile.load(car_mpt)
    t = cal.by_name["WOTMAP"]
    before, steps = tt.cells(t), len(cal.undo_stack)
    sel = list(range(len(before)))
    tt.smooth(cal, t, sel)
    after = tt.cells(t)
    assert after[0] == before[0] and after[-1] == before[-1]
    assert after != before
    assert len(cal.undo_stack) == steps + 1
    _slopes_ok(t)
    # rougher in, smoother out: the sum of second differences shrinks
    rough = lambda v: sum(abs(v[i - 1] - 2 * v[i] + v[i + 1]) for i in range(1, len(v) - 1))
    assert rough(after) < rough(before)
    cal.undo()
    assert tt.cells(t) == before


@pytest.mark.synth_twin("test_synth_tabletools.py::test_interpolate_is_a_straight_line_by_x")
def test_interpolate_by_x(car_mpt):
    cal = CalFile.load(car_mpt)
    t = cal.by_name["HOTMAP"]
    x = tt.xs(t)
    tt.interpolate(cal, t, [0, 1, 2, 3])
    v = tt.cells(t)
    step = abs(t.yaxis.hi - t.yaxis.lo) / 255
    for i in (1, 2):
        line = v[0] + (v[3] - v[0]) * (x[i] - x[0]) / (x[3] - x[0])
        assert abs(v[i] - line) <= step / 2 + 1e-9
    _slopes_ok(t)


@pytest.mark.synth_twin("test_synth_tabletools.py::test_paste_special_multiply_and_undo")
def test_paste_special_multiply_fuel_and_undo(car_mpt):
    cal = CalFile.load(car_mpt)
    t = cal.by_name["MAPTBL"]
    before = tt.cells(t)
    sel = [3, 4, 5]
    clip = tt.parse_clipboard(tt.copy_text(t, sel, with_axis=True))
    assert len(clip.row_labels) == 3 and clip.col_labels == ["Pulsewidth (uSec)"]
    tt.paste_special(cal, t, sel, [10, 10, 10], "multiply_pct")
    after = tt.cells(t)
    for i in sel:
        assert after[i] == pytest.approx(before[i] * 1.1, abs=1.0)
    assert [after[i] for i in range(len(after)) if i not in sel] == [before[i] for i in range(len(before)) if i not in sel]
    _slopes_ok(t)
    tt.paste_special(cal, t, sel, [10], "multiply_pct_half")
    assert tt.cells(t)[3] == pytest.approx(after[3] * 1.05, abs=1.0)
    cal.undo()
    cal.undo()
    assert tt.cells(t) == before
    assert cal.text().encode("latin-1") == car_mpt.read_bytes()


@pytest.mark.synth_twin("test_synth_tabletools.py::test_paste_modes_and_clamp")
def test_paste_modes_and_clamp(car_mpt):
    cal = CalFile.load(car_mpt)
    t = cal.by_name["WOTMAP"]
    v0 = tt.cells(t)
    tt.paste_special(cal, t, [0], [2], "add")
    assert tt.cells(t)[0] == pytest.approx(v0[0] + 2)
    tt.paste_special(cal, t, [0], [2], "subtract")
    assert tt.cells(t)[0] == pytest.approx(v0[0])
    tt.paste_special(cal, t, [0], [v0[0] + 4], "average")
    assert tt.cells(t)[0] == pytest.approx(v0[0] + 2)
    tt.set_value(cal, t, [0, 1], 500)        # clamped to the axis top
    assert tt.cells(t)[:2] == [t.yaxis.hi] * 2
    tt.scale(cal, t, [2], add=-1000)
    assert tt.cells(t)[2] == t.yaxis.lo
    with pytest.raises(ValueError):
        tt.paste_special(cal, t, [0, 1], [1, 2, 3], "replace")


def test_scale_scalar_array_and_ramp(car_mpt):
    cal = CalFile.load(car_mpt)
    tt.scale(cal, cal.by_name["MPSHFT"], [0], add=1.0)
    assert round(cal.value("MPSHFT"), 1) == 14.7
    arr = cal.by_name["LNCBDT"]
    tt.scale(cal, arr, [0, 1], percent=100)
    assert tt.cells(arr)[:3] == [6, 6, 5]
    pr = cal.by_name["PRIRMP"]
    rich, lean = ramp.cell(pr, "limit", 2)
    tt.set_value(cal, pr, [2 * 4 + 2], 40)
    assert ramp.cell(pr, "limit", 2) == (40, lean)
    text = tt.copy_text(pr, [0, 1, 4, 5], with_axis=True)
    clip = tt.parse_clipboard(text)
    assert clip.col_labels == ["Ramp rich", "Ramp lean"] and len(clip.rows) == 2
    assert clip.values == [tt.cells(pr)[i] for i in (0, 1, 4, 5)]


def test_parse_clipboard_forms():
    assert tt.parse_clipboard("1\t2\n3\t4\n").values == [1, 2, 3, 4]
    c = tt.parse_clipboard("\t1000\t2000\n-5\t1\t2\n0\t3\t4")
    assert c.col_labels == ["1000", "2000"] and c.row_labels == ["-5", "0"] and c.values == [1, 2, 3, 4]
    assert tt.parse_clipboard("x\ty\na\t5\nb\t\t6").rows == [[5], [None, 6]]


@pytest.mark.synth_twin("test_synth_tabletools.py::test_reset_from_an_unmodified_copy")
def test_reset_from_unmodified_copy(car_mpt):
    cal, orig = CalFile.load(car_mpt), CalFile.load(car_mpt)
    t = cal.by_name["WOTTBL"]
    before = tt.cells(t)
    tt.scale(cal, t, [1, 2, 3], percent=20)
    tt.reset(cal, t, [1, 2], orig)
    v = tt.cells(t)
    assert v[1:3] == before[1:3] and v[3] != before[3]
    _slopes_ok(t)


@pytest.mark.synth_twin("test_synth_tabletools.py::test_copy_tables_between_tunes")
def test_copy_tables_between_tunes(car_mpt, tmp_path):
    src = CalFile.load(car_mpt)
    dst = CalFile.load(car_mpt)
    for n in ("WOTMAP", "MAPTBL"):
        t = dst.by_name[n]
        tt.scale(dst, t, list(range(len(tt.cells(t)))), percent=-10)
    steps = len(dst.undo_stack)
    names = transfer.names_in_group(dst, "2 - Spark/A - Normal Advance") + ["MAPTBL"]
    assert "WOTMAP" in names and "HOTMAP" in names
    rep = dict(transfer.copy_tables(src, dst, names))
    assert rep["WOTMAP"] == "copied" and rep["MAPTBL"] == "copied" and rep["HOTMAP"] == "same"
    assert len(dst.undo_stack) == steps + 1
    assert dst.text() == src.text()
    dst.undo()
    assert dst.text() != src.text()
    assert transfer.names_in_group(dst, "1_-_Fuel\\B_-_Running\\") == transfer.names_in_group(dst, "1 - fuel/b - running")
    assert len(transfer.all_names(dst)) == len(dst.tables)


@pytest.mark.synth_twin("test_synth_tabletools.py::test_copy_refuses_incompatible", "test_synth_tabletools.py::test_copy_refuses_a_different_size")
def test_copy_refuses_incompatible(car_mpt):
    src, dst = CalFile.load(car_mpt), CalFile.load(car_mpt)
    assert "size" in transfer.compatible(src.by_name["WOTMAP"], dst.by_name["HOTMAP"])
    assert "type" in transfer.compatible(src.by_name["WOTMAP"], dst.by_name["WOTTBL"])
    change_map_sensor(dst, 2.0)          # MAP axes now differ
    before = dst.text()
    rep = dict(transfer.copy_tables(src, dst, ["WOTMAP", "NOSUCH"]))
    assert "axis differs" in rep["WOTMAP"]
    assert rep["NOSUCH"].startswith("not in")
    assert dst.text() == before
    with pytest.raises(ValueError):
        tt.reset(dst, dst.by_name["WOTMAP"], [0], src)


@pytest.mark.synth_twin("test_synth_tabletools.py::test_cell_maths_parse_and_apply")
def test_cell_maths_parse_and_apply(car_mpt):
    from tsmec.cal.parser import CalFile
    from tsmec.cal import tabletools as tt
    assert tt.parse_op("*1.05") == ("mul", 1.05)
    assert tt.parse_op("/2") == ("mul", 0.5)
    assert tt.parse_op("+10") == ("add", 10) and tt.parse_op("-3") == ("add", -3)
    assert tt.parse_op("+5%") == ("pct", 5) and tt.parse_op("-2 %") == ("pct", -2)
    assert tt.parse_op("=12.5") == ("set", 12.5) and tt.parse_op("12.5") == ("set", 12.5)
    for bad in ("", "abc", "*x", "/0", "=5%", "*5%"):
        assert tt.parse_op(bad) is None
    cal = CalFile.load(car_mpt)
    t = cal.by_name["WOTTBL"]
    before = tt.cells(t)
    tt.apply_op(cal, t, [2, 3], "*1.1")
    after = tt.cells(t)
    assert after[1] == before[1] and all(abs(a - b * 1.1) < 2 for a, b in zip(after[2:], before[2:]))
    assert len(cal.undo_stack) == 1
    tt.apply_op(cal, t, [2], "=3000")
    assert abs(tt.cells(t)[2] - 3000) < 1
    try:
        tt.apply_op(cal, t, [2], "hello")
        raise AssertionError("expected ValueError")
    except ValueError:
        pass
