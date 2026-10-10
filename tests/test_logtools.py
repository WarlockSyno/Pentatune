import math

import pytest

from tsmec.analysis import filters, logtools
from tsmec.analysis.filters import FilterError, compile_filter, math_channel, pad, times_of
from tsmec.analysis.histogram import Histogram, axis_from_table, correction_pct
from tsmec.analysis.report import load_log
from tsmec.cal import fuel, tabletools
from tsmec.cal.parser import CalFile
from tsmec.logger.logfile import LogWriter


def _rows(n=50, dt=0.1):
    """TPSV ramps 1 V/s for the first 2 s then holds; coolant warms 150 -> 199 F."""
    out = []
    for i in range(n):
        t = i * dt
        out.append({"t": t, "RPM": 1000 + 100 * i, "TPSV": min(t, 2.0) + 0.5, "COOL": 150 + i,
                    "AFRatio": 14.0 if i % 2 else 12.0, "MAP": 10 + i * 0.5})
    return out


def _log(tmp_path, rows, name="a.csv"):
    p = tmp_path / name
    names = [k for k in rows[0] if k != "t"]
    w = LogWriter(p, names)
    for r in rows:
        w.write(r["t"], r)
    w.close()
    return p


# ---------- filters ----------
def test_compare_logic_and_aliases():
    rows = _rows()
    f = compile_filter("coolant >= 170 and not (rpm > 5000) or Cool == 150")
    assert f.channels == ["COOL", "RPM"]
    m = f.mask(rows)
    assert m[0] and not m[1] and m[20] and m[40] and not m[41]


def test_unknown_channel_is_named():
    with pytest.raises(FilterError, match="BOGUS"):
        compile_filter("BOGUS > 1 and RPM > 0").mask(_rows())


def test_bad_syntax():
    for bad in ("RPM >", "avg(RPM, TPSV)", "abs(1, 2)", "RPM $ 3", ""):
        with pytest.raises(FilterError):
            compile_filter(bad)


def test_time_functions():
    rows = _rows()
    t = times_of(rows)
    slope = compile_filter("slope(TPSV, 0.3)").values(rows, t)
    assert math.isnan(slope[0])                    # window reaches before the log
    assert slope[10] == pytest.approx(1.0)
    assert slope[40] == pytest.approx(0.0)
    shift = compile_filter("shift(RPM, 0.5)").values(rows)
    assert shift[10] == pytest.approx(rows[5]["RPM"])
    ahead = compile_filter("shift(RPM, -0.25)").values(rows)
    assert ahead[10] == pytest.approx((rows[12]["RPM"] + rows[13]["RPM"]) / 2)
    assert math.isnan(ahead[-1])
    avg = compile_filter("avg(AFRatio, 0.4)").values(rows)   # 4 samples in (t-0.4, t]
    assert avg[10] == pytest.approx(13.0)
    steady = compile_filter(filters.STEADY_THROTTLE).mask(rows)
    assert not steady[10] and steady[40]


def test_presets_and_coalesce():
    rows = _rows()
    rows[5]["AFRatio"] = 25.0        # wideband pegged lean
    m = compile_filter(filters.WIDEBAND_ALIVE).mask(rows)
    assert m[4] and not m[5]
    rows[6]["WBAFR"] = 30.0          # an external wideband wins where it's logged
    assert not compile_filter(filters.WIDEBAND_ALIVE).mask(rows)[6]
    assert compile_filter(filters.WIDEBAND_ALIVE).channels == []
    for text in filters.PRESETS.values():
        compile_filter(text)
    with pytest.raises(FilterError, match="RT1"):
        compile_filter(filters.NO_KNOCK).mask(rows)


def test_pad_drops_transitions():
    times = [i * 0.1 for i in range(20)]
    mask = [True] * 20
    mask[10] = False
    out = pad(mask, times, 0.25)
    assert out[:8] == [True] * 8 and not any(out[8:13]) and all(out[13:])


def test_math_channel():
    rows = _rows()
    rows[3].pop("AFRatio")
    vals = math_channel(rows, None, "Lambda", "AFRatio / 14.7")
    assert rows[0]["Lambda"] == pytest.approx(12 / 14.7)
    assert "Lambda" not in rows[3] and math.isnan(vals[3])
    assert compile_filter("lambda < 0.9").mask(rows)[0]
    assert compile_filter("if(RPM > 2000, 1, 0) + clamp(5, 0, 2) + max(1, 3) + min(1, 3)").values(rows)[0] == 6


# ---------- histogram ----------
def test_histogram_nearest_binning_and_modes():
    rows = [{"x": x, "v": v} for x, v in [(0.9, 1), (1.4, 3), (1.6, 10), (5, 4), (-3, 2), (99, 7)]]
    h = Histogram("x", [1, 2, 3], value_channel="v")
    h.fill(rows)
    assert h.hits == [[3, 1, 2]]
    assert h.cells == [[2.0, 10, 5.5]]
    hmax = Histogram("x", [1, 2, 3], value_channel="v", mode="max", min_hits=2)
    hmax.fill(rows, mask=[True] * 5 + [False])
    assert hmax.cells == [[3, None, None]]
    hc = Histogram("x", [1, 2, 3], mode="count")
    hc.fill(rows)
    assert hc.cells == [[3.0, 1.0, 2.0]]
    assert hc.copy_text(with_axis=False) == "3\n1\n2"


def test_histogram_2d_copy_text_round_trips():
    rows = _rows()
    h = Histogram("RPM", [1000, 3000, 5000], "MAP", [10, 20, 30], value_channel="afr", mode="last")
    h.fill(rows)
    assert sum(map(sum, h.hits)) == len(rows)
    clip = tabletools.parse_clipboard(h.copy_text())
    assert clip.col_labels == ["1000", "3000", "5000"] and clip.row_labels == ["10", "20", "30"]
    assert clip.rows == [[None if v is None else float(f"{v:.6g}") for v in r] for r in h.cells]


def test_axis_and_correction_line_up_with_fuel_table(car_mpt, tmp_path):
    cal = CalFile.load(car_mpt)
    xs = axis_from_table(cal, "MAPTBL")
    assert xs == pytest.approx([x + 14.7 for x in tabletools.xs(cal.by_name["MAPTBL"])])   # gauge -> abs psi
    assert axis_from_table(cal, cal.by_name["MAPTBL"], offset=0)[0] == pytest.approx(tabletools.xs(cal.by_name["MAPTBL"])[0])
    tgt = fuel.targets(cal, "part")
    # log 10% lean of target at the 3rd point, nothing near the others
    x2 = xs[2]
    rows = [{"t": i * 0.1, "MAP": x2, "AFRatio": fuel.afr_at(tgt, x2) * 1.1} for i in range(5)]
    p = _log(tmp_path, rows)
    _, rows = load_log(p)
    h = Histogram("map", xs, value_channel="afr")
    h.fill(rows)
    corr = correction_pct(h, lambda x: fuel.afr_at(tgt, x))
    assert corr[0][2] == pytest.approx(10.0, abs=0.01)
    assert corr[0][0] is None
    text = h.copy_text(with_axis=False, values=corr, blank="0")
    vals = tabletools.parse_clipboard(text).values
    assert len(vals) == len(tabletools.cells(cal.by_name["MAPTBL"]))
    before = tabletools.cells(cal.by_name["MAPTBL"])
    tabletools.paste_special(cal, cal.by_name["MAPTBL"], list(range(len(vals))), vals, "multiply_pct")
    after = tabletools.cells(cal.by_name["MAPTBL"])
    assert after[2] == pytest.approx(before[2] * 1.1, rel=0.01)
    assert after[0] == before[0]
    with_axis = tabletools.parse_clipboard(h.copy_text())
    assert len(with_axis.row_labels) == len(xs)


def test_histogram_errors():
    with pytest.raises(ValueError):
        Histogram("x", [1], value_channel="v", mode="median")
    with pytest.raises(ValueError):
        Histogram("x", [1])
    with pytest.raises(FilterError):
        Histogram("nope", [1], value_channel="v").fill([{"x": 1, "v": 2}])


# ---------- logtools ----------
def test_markers_sidecar_and_column(tmp_path):
    rows = _rows(10)
    for i, r in enumerate(rows):
        r["MARK"] = 1.0 if 3 <= i <= 4 else (2.0 if i == 7 else 0.0)
    p = _log(tmp_path, rows)
    assert logtools.read_markers(p) == [(pytest.approx(0.3), "Marker 1"), (pytest.approx(0.7), "Marker 2")]
    logtools.add_marker(p, 0.5, "pull start")
    logtools.add_marker(p, 0.3, "named")
    assert logtools.marks_path(p).name == "a.csv.marks.json"
    assert [m[1] for m in logtools.read_markers(p)] == ["named", "pull start", "Marker 2"]
    # the CSV is untouched and still loads
    _, again = load_log(p)
    assert len(again) == 10
    mem = []
    logtools.add_marker(mem, 2.0)
    logtools.add_marker(mem, 1.0, "x")
    assert mem == [(1.0, "x"), (2.0, "Marker 1")]


def test_markers_on_plain_log(tmp_path):
    p = _log(tmp_path, _rows(5))
    assert logtools.read_markers(p) == []
    logtools.write_markers(p, [(1.0, "b"), (0.5, "a")])
    assert logtools.read_markers(p) == [(0.5, "a"), (1.0, "b")]


def _pull(t, start):
    """RPM sweep 1000 -> 6000 starting at `start` seconds."""
    return 1000 + max(0.0, min(5000.0, (t - start) * 1000)) + 300 * math.sin(t * 3)


def test_align_and_auto_offset():
    at = [i * 0.1 for i in range(200)]
    bt = [0.05 + i * 0.12 for i in range(160)]
    a = [{"RPM": _pull(t, 5.0)} for t in at]
    b = [{"RPM": _pull(t + 3.0, 5.0)} for t in bt]    # b's clock runs 3 s behind: event at 2 s in b
    off = logtools.auto_offset(a, at, b, bt, "rpm", max_offset_s=6)
    assert off == pytest.approx(3.0, abs=0.05)
    vals = logtools.align(at, b, bt, "RPM", off)
    assert max(abs(v - r["RPM"]) for v, r in zip(vals, a) if not math.isnan(v)) < 80
    assert math.isnan(vals[0])
    assert logtools.align(at, b, bt, "RPM", 0.0)[20] == pytest.approx(_pull(at[20] + 3.0, 5.0), abs=40)


def test_stats():
    rows = _rows()
    rows[12].pop("AFRatio")
    s = logtools.stats(rows, times_of(rows), 1.0, 1.5, ["afr", "RPM"])
    assert s["afr"].count == 5 and s["afr"].min == 12 and s["afr"].max == 14
    assert s["RPM"].avg == pytest.approx(1000 + 100 * 12.5) and s["RPM"].count == 6
    assert logtools.stats(rows, times_of(rows), 99, 100, ["RPM"])["RPM"].count == 0


def test_row_filter_feeds_autotune_style_callers():
    from tsmec.analysis.filters import row_filter
    rows = [{"t": i * 0.1, "TPSV": 1.0 if i < 10 else 3.0, "COOL": 190} for i in range(20)]
    ok = row_filter("TPSV < 2", [rows])
    assert [ok(r) for r in rows] == [True] * 10 + [False] * 10
    assert not ok({"TPSV": 1.0})   # rows it never saw are rejected


def test_cli_histogram_and_feature(car_mpt, tmp_path, capsys):
    from tsmec.cli import main
    log = tmp_path / "l.csv"
    log.write_text("t,RPM,MAP,AFRatio,TPSV,COOL\n" + "".join(
        f"{i * 0.05:.2f},{2000 + i * 20},{15 + i * 0.05:.2f},12.2,4.6,190\n" for i in range(200)))
    assert main(["histogram", str(log), "--cal", str(car_mpt), "--table", "WOTTBL", "--filter", "RPM > 2500"]) == 0
    out = capsys.readouterr().out
    assert "174 of 200 rows pass the filter" in out and "12.2" in out
    assert main(["feature", str(car_mpt), "launch"]) == 0
    assert "STGSPD" in capsys.readouterr().out
    assert main(["tuningmode", str(car_mpt), "on", "-o", str(tmp_path / "tm.mpt")]) == 0
    assert main(["tuningmode", str(tmp_path / "tm.mpt"), "status"]) == 0
    assert "tuning mode is on" in capsys.readouterr().out
