"""MAP sensor and injector conversions on the synthetic tune (tests/synth.py).

Runs without the private fixtures. Expected numbers are worked out by hand (each is noted), not read
back from the library. tests/test_convert.py compares against the 2-bar template and the owner's
3-bar tune, which MP Tuner converted, as an extra check.
"""
import pytest
import synth

from tsmec.cal import curves, convert
from tsmec.cal.convert import change_map_sensor, resize_injectors
from tsmec.cal.parser import CalFile


def raws(cal, name):
    return [d.value for d in cal.by_name[name].data]


def test_two_to_three_bar_scales_map_valued_tables(synth_mpt):
    cal = CalFile.load(synth_mpt)
    assert change_map_sensor(cal, 3.0) == []
    assert cal.map_bar == 3.0 and ";mpbar 3.0" in cal.text()
    # every MAP count is multiplied by 2/3, half rounded up
    assert raws(cal, "LOWBST") == [67]                                   # 100 * 2/3 = 66.7
    assert raws(cal, "MAPGRD") == [13, 20, 27, 33, 40, 47]               # 13.3 20 26.7 33.3 40 46.7
    # y-mapped byte curve: y scaled, x kept, slopes rewritten from the new points
    pts = [(20, 40), (60, 80), (100, 120), (140, 113)]                   # 60 120 180 170 * 2/3
    assert curves.points(cal.by_name["WSGRPM"]) == pts
    assert curves.stored_slopes(cal.by_name["WSGRPM"]) == [synth.slope16(a, b) for a, b in zip(pts, pts[1:])]
    # x-mapped word curve: x scaled, y kept; last slope extrapolation scaled by 1/(2/3)
    assert curves.points(cal.by_name["MAPTBL"]) == [(13, 400), (40, 700), (67, 1000)]
    assert curves.points(cal.by_name["MAPIDL"]) == [(7, 200), (33, 350), (60, 500)]                 # 6.7 33.3 60
    assert curves.points(cal.by_name["WOTTBL"]) == [(27, 500), (53, 800), (80, 1200)]
    assert curves.stored_slopes(cal.by_name["MAPTBL"])[:2] == [synth.slope16((13, 400), (40, 700)),
                                                               synth.slope16((40, 700), (67, 1000))]
    assert raws(cal, "MAPTBL")[-2] == 0x0480                              # 0x0300 * 1.5
    assert curves.slope_mismatches(cal.by_name["MAPTBL"]) == []
    assert cal.by_name["MAPMULT"].data[0].value == 1                      # the "3.0 Bar" choice


def test_map_change_rescales_the_axis_tags(synth_lf):
    cal = CalFile.load(synth_lf)
    change_map_sensor(cal, 3.0)
    assert cal.by_name["WSGRPM"].tags["mpyaxis"] == "Boost 0 38.25 psi"     # 25.5 * 1.5
    assert cal.by_name["MAPTBL"].tags["mpxaxis"] == "MAP 0 44.1 psi"       # 29.4 * 1.5
    assert cal.by_name["MAPTBL"].tags["mpyaxis"] == "Pulsewidth 0 65.535 ms"   # y is not MAP-valued: kept


def test_tables_without_a_map_axis_are_untouched(synth_lf):
    cal = CalFile.load(synth_lf)
    other = ("MPSHFT", "MPROOF", "MDLCDE", "FANTMP1", "STGROF", "BAUDHI", "OPTN1", "SPKFRC", "INJOFS", "INJSQ")
    before = {n: raws(cal, n) for n in other}
    change_map_sensor(cal, 3.0)
    assert {n: raws(cal, n) for n in other} == before


def test_map_change_is_one_undo_step(synth_mpt):
    cal = CalFile.load(synth_mpt)
    before = cal.text()
    change_map_sensor(cal, 3.0)
    assert len(cal.undo_stack) == 1
    cal.undo()
    assert cal.text() == before and cal.map_bar == 2.0
    assert curves.points(cal.by_name["MAPTBL"])[0] == (20, 400)


def test_same_sensor_is_a_no_op(synth_lf):
    cal = CalFile.load(synth_lf)
    before = cal.text()
    assert change_map_sensor(cal, 2.0) == [] and cal.text() == before and cal.undo_stack == []


def test_values_past_the_new_scale_are_clipped_and_reported(tmp_path):
    tables = [t for t in synth.default_tables() if t.cname != "MAPMULT"]      # 1-bar has no choice to pick
    cal = CalFile.load(synth.write_synth_mpt(tmp_path / "x.mpt", tables=tables))
    warn = change_map_sensor(cal, 1.0)                                         # x2: 180 and 140 would pass 255
    assert any(w.startswith("WSGRPM") for w in warn), warn
    assert max(y for _, y in curves.points(cal.by_name["WSGRPM"])) == 255
    assert raws(cal, "LOWBST") == [200]


def test_a_sensor_with_no_matching_choice_is_an_error_and_is_atomic(synth_lf):
    cal = CalFile.load(synth_lf)
    before = cal.text()
    before_header = dict(cal.header)
    before_tables = {name: raws(cal, name) for name in ("WSGRPM", "LOWBST", "MAPMULT")}
    before_undo = list(cal.undo_stack)
    before_redo = list(cal.redo_stack)
    with pytest.raises(ValueError, match="no setting for a 1-bar sensor"):
        change_map_sensor(cal, 1.0)
    assert cal.text() == before
    assert cal.header == before_header and cal.map_bar == 2.0
    assert {name: raws(cal, name) for name in before_tables} == before_tables
    assert cal.undo_stack == before_undo and cal.redo_stack == before_redo


def test_injector_resize_scales_fuel(synth_mpt):
    cal = CalFile.load(synth_mpt)
    assert resize_injectors(cal, 80.0) == []
    # pulsewidth * 55/80 = 0.6875, half rounded up
    assert [y for _, y in curves.points(cal.by_name["MAPTBL"])] == [275, 481, 688]      # 275 481.25 687.5
    assert [y for _, y in curves.points(cal.by_name["WOTTBL"])] == [344, 550, 825]      # 343.75 550 825
    assert [x for x, _ in curves.points(cal.by_name["MAPTBL"])] == [20, 60, 100]
    assert raws(cal, "INJOFS") == [34]                                                   # 34.4
    assert raws(cal, "INJSQ") == [83]                                                    # 100 * sqrt(0.6875) = 82.9
    assert raws(cal, "MAPTBL")[-2] == 528 and raws(cal, "WOTTBL")[-2] == 704             # last slopes * 0.6875
    assert curves.slope_mismatches(cal.by_name["MAPTBL"]) == []
    assert cal.header["mpinjsize"] == "80.0"
    assert cal.header["mpfuelparms"] == synth.HEADER["mpfuelparms"]                       # fuel pressure metadata is unchanged
    assert cal.header["mpfuelparms"].split(",")[2] == "55"                               # field [2] is fuel pressure, not injector size
    assert raws(cal, "LOWBST") == [100]                                                  # not an injector table


def test_injector_resize_is_one_undo_step(synth_lf):
    cal = CalFile.load(synth_lf)
    before = cal.text()
    resize_injectors(cal, 80.0)
    assert len(cal.undo_stack) == 1
    cal.undo()
    assert cal.text() == before


def test_injector_resize_needs_a_size_and_a_valid_target(tmp_path, synth_lf):
    for bad in (0, -5, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="greater than 0"):
            resize_injectors(CalFile.load(synth_lf), bad)
    p = synth.write_synth_mpt(tmp_path / "nosize.mpt", header={"mpbar": "2.0"})
    with pytest.raises(ValueError, match="no injector size"):
        resize_injectors(CalFile.load(p), 80.0)


# ---------- named 3-bar MAP sensor presets (ticket 24) ----------
# The GM/Delphi 12223861 datasheet curve, kPa = slope*V + offset. The pinned fit results were
# derived independently of the library (converter form byte = (counts*(256+MULT)+ADD)//256,
# counts = round(V/5*255), byte 255 = 3 bar = 43.5 psi, 1 psi = 6.895 kPa, range 0.5-4.9 V).
GM_SLOPE, GM_OFFSET = 61.639, 1.106


def test_gm_12223861_fit_hits_the_pinned_constants():
    mult, add, rms, worst = convert.fit_map_constants(GM_SLOPE, GM_OFFSET, 0.5, 4.9, 3.0)
    assert mult == 0x07 and add == 0x00F1
    assert round(rms, 2) == 0.11 and round(worst, 2) == -0.48        # psi; worst is the top-end saturation


def test_the_old_s60_constants_read_about_a_psi_high_on_the_gm_curve():
    worst, rms = convert.map_converter_errors(0x09, 0x0700, GM_SLOPE, GM_OFFSET, 0.5, 4.9, 3.0)
    assert 1.0 < rms < 1.2 and worst > 0.8                           # everything reads high, ~+1.1 psi rms


def test_fit_refuses_a_curve_that_needs_a_negative_offset():
    with pytest.raises(ValueError, match="negative MAPADD"):
        convert.fit_map_constants(61.639, -40.0, 0.5, 4.9, 3.0)


def test_preset_table_has_the_pinned_constants_and_a_source_each():
    assert len(convert.MAP_SENSOR_PRESETS) == 2
    gm = convert.MAP_SENSOR_PRESETS["gm-12223861"]
    fit = convert.fit_map_constants(GM_SLOPE, GM_OFFSET, 0.5, 4.9, 3.0)
    assert (gm.mult, gm.add, gm.rms_psi, gm.worst_psi) == fit
    assert gm.source and gm.curve
    s60 = convert.MAP_SENSOR_PRESETS["volvo-s60-3bar"]
    assert (s60.mult, s60.add) == (0x09, 0x0700) and s60.source      # the tune's own 3.0 Bar constants


def _tune_with_mapadd(tmp_path, name="with_mapadd.mpt"):
    tables = synth.default_tables() + [
        synth.T("MAPADD", 6, [(2, 0x0500)], lname="MAP offset",
                choices="2.0_Bar 0500 3.0_Bar 0700", extra={"mpmapaxis": "w"})]
    return synth.write_synth_mpt(tmp_path / name, tables=tables)


def test_gm_preset_writes_the_fitted_constants_in_one_undo_step(tmp_path):
    cal = CalFile.load(_tune_with_mapadd(tmp_path))
    before = cal.text()
    assert change_map_sensor(cal, 3.0, "gm-12223861") == []
    assert cal.map_bar == 3.0
    assert raws(cal, "MAPMULT") == [0x07] and raws(cal, "MAPADD") == [0x00F1]
    assert len(cal.undo_stack) == 1 and "GM/Delphi 12223861 3-bar" in cal.undo_stack[-1][0]
    cal.undo()
    assert cal.text() == before and cal.map_bar == 2.0


def test_s60_preset_writes_the_real_s60_constants_not_the_synth_choice(synth_mpt):
    plain = CalFile.load(synth_mpt)
    change_map_sensor(plain, 3.0)                                    # the tune's "3.0 Bar" choice
    choice = plain.raw("MAPMULT")
    preset = CalFile.load(synth_mpt)
    change_map_sensor(preset, 3.0, "volvo-s60-3bar")
    assert preset.raw("MAPMULT") == 0x09 and choice == 1             # the preset's own constants win


def test_preset_at_the_current_bar_refits_the_constants_without_a_second_rescale(tmp_path):
    cal = CalFile.load(_tune_with_mapadd(tmp_path))
    change_map_sensor(cal, 3.0)                                      # plain 3-bar first
    points = curves.points(cal.by_name["MAPTBL"])
    assert change_map_sensor(cal, 3.0, "gm-12223861") == []          # same bar, different constants
    assert raws(cal, "MAPMULT") == [0x07] and raws(cal, "MAPADD") == [0x00F1]
    assert curves.points(cal.by_name["MAPTBL"]) == points            # MAP values are not rescaled twice
    assert len(cal.undo_stack) == 2


def test_preset_errors_leave_the_tune_alone(tmp_path):
    cal = CalFile.load(_tune_with_mapadd(tmp_path))
    with pytest.raises(ValueError, match="unknown MAP sensor preset"):
        change_map_sensor(cal, 3.0, "aem-3point5bar")
    with pytest.raises(ValueError, match="3-bar sensor"):
        change_map_sensor(cal, 2.0, "gm-12223861")
    assert cal.map_bar == 2.0 and not cal.undo_stack
