"""Fixes from the tune-scaling review on the synthetic tune (tests/synth.py): curve slope conventions, display-unit
maths, firmware axis corrections, locks. Runs without the private fixtures; tests/test_cal_review.py has the
same behaviour on the car's tune. The Ostrich simulator tests there need the car's BIN and stay fixture-only.
The numbers are invented; expectations are computed by hand (comments show the arithmetic)."""
import pytest
import synth

from tsmec.cal import curves, cursor, locks, tabletools, transfer
from tsmec.cal.parser import CalFile

AX = dict(xaxis="X 0 255 raw", yaxis="Y 0 255 raw")


def _load(tmp_path, tables, header=None):
    return CalFile.load(synth.write_synth_mpt(tmp_path / "x.mpt", tables=tables, header=header))


def _load_v19(tmp_path, tables):
    """The firmware corrections apply to the platform that owns them (ticket 02): declare v19."""
    return _load(tmp_path, tables, synth.V19_HEADER)


# ---- a point edit keeps the convention the curve's slopes were written in (4 conventions in the wild) ----
# x = 20, 60, 100 (40 apart, so one y count is 256 / 40 = 6.4 slope counts)
def test_point_edit_keeps_an_unsigned_rounded_slope_convention(tmp_path):
    cal = _load(tmp_path, [synth.byte_curve("CRV", [(20, 10), (60, 200), (100, 250)], **AX)])
    curves.set_point_y(cal, cal.by_name["CRV"], 1, 240)
    # (240 - 10) * 6.4 = 1472, (250 - 240) * 6.4 = 64
    assert curves.stored_slopes(cal.by_name["CRV"]) == [1472, 64]
    assert curves.slope_mismatches(cal.by_name["CRV"]) == []


def test_point_edit_keeps_a_signed_slope_convention_and_the_first_slope_stays_negative(tmp_path):
    cal = _load(tmp_path, [synth.byte_curve("CRV", [(20, 10), (60, 200), (100, 250)], signed=True, **AX)])
    t = cal.by_name["CRV"]
    assert curves.stored_slopes(t)[0] > 0x8000                 # 200 reads as -56: the curve ramps down
    curves.set_point_y(cal, t, 1, 240)
    # y reads 10, -16, -6: (-16 - 10) * 6.4 = -166.4 -> -166 = 0xFF5A; (-6 + 16) * 6.4 = 64
    assert curves.stored_slopes(t) == [0xFF5A, 64]
    assert curves.slope_mismatches(t) == []


def test_point_edit_keeps_a_truncating_slope_convention(tmp_path):
    cal = _load(tmp_path, [synth.byte_curve("CRV", [(20, 100), (60, 105), (100, 107)], trunc=True, **AX)])
    t = cal.by_name["CRV"]
    assert curves.stored_slopes(t) == [32, 12]                 # 12.8 truncated, not rounded to 13
    curves.set_point_y(cal, t, 1, 104)
    # (104 - 100) * 6.4 = 25.6 -> 25 (rounding would write 26); (107 - 104) * 6.4 = 19.2 -> 19
    assert curves.stored_slopes(t) == [25, 19]
    assert curves.slope_mismatches(t) == []


def test_multiply_works_on_the_shown_temperature(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["FANTMP1"]                                  # raw 150 on -40..215 F: 110 F
    fwd, back = (lambda f: (f - 32) * 5 / 9), (lambda c: c * 9 / 5 + 32)
    assert fwd(tabletools.cells(t)[0]) == pytest.approx(43.333, abs=1e-3)
    tabletools.apply_op(cal, t, [0], "*1.1", back, fwd)
    step = (t.yaxis.hi - t.yaxis.lo) / 255 * 5 / 9              # one count in degrees C
    assert fwd(tabletools.cells(t)[0]) == pytest.approx(43.333 * 1.1, abs=step)     # x1.1 of the shown 43.3 C, not of 110 F


def test_copy_skips_locked_tables_but_revert_does_not(synth_lf, tmp_path):
    src, dst = CalFile.load(synth_lf), CalFile.load(synth_lf)
    curves.set_point_y(src, src.by_name["WSGRPM"], 1, 200)
    locks.get(dst)["WSGRPM"] = {1}
    before = [d.value for d in dst.by_name["WSGRPM"].data]
    rep = dict(transfer.copy_tables(src, dst, ["WSGRPM"]))
    assert "locked" in rep["WSGRPM"] and [d.value for d in dst.by_name["WSGRPM"].data] == before
    transfer.copy_tables(src, dst, ["WSGRPM"], respect_locks=False)
    assert curves.points(dst.by_name["WSGRPM"])[1][1] == 200


def test_an_empty_curve_has_no_weights(synth_lf):
    t = CalFile.load(synth_lf).by_name["WSGRPM"]
    assert cursor.weights(t, 100) != {}
    t.data[0].text = "0"                                        # zero points
    assert cursor.weights(t, 100) == {}


# ---- display axes the firmware needs corrected (SCALE_FIXES / RANGE_FIXES in cal/parser.py) ----
def _scalar_tables():
    """Scalars tagged the way MPTune tags them, under the names the corrections are keyed on."""
    def s(name, y, **kw):
        return synth.scalar(name, 0, y, **kw)
    return [s(n, "RPM 0 255 raw") for n in ("ACLRPM", "ACCRPM", "MPRPML", "MPRPMH", "RPMDLT", "PNDLT", "PNDLTP", "MPRMPD")] + \
        [s(n, "Speed 0 255 raw") for n in ("ACESPD", "LOSPCO")] + \
        [s(n, "RPM 0 8160 rpm") for n in ("BRPMLO", "BRPMHI", "RPMDEF")] + \
        [s("DFRPMH", "RPM 0 8192 rpm"), s("AISPN", "RPM 0 2048 rpm"), s("CLDPOS", "Pos 0 2048 raw"),
         s("TIMED2", "Time 0 720 rpm", xaxis="Run 0 255 sec"), s("FANBAT", "Temp -200 260 F"),
         s("MPDAGL", "MAP -14.7 29.4 psi"), s("BOOSTP", "MAP 0 29.4 psi"), s("PURMAP", "MAP -14.7 29.4 psi"),
         s("INCSRT", "Mask 0 127.5 raw"), s("SPKRET", "Retard 0 25.5 deg", xaxis="Delta 0 512 rpm")]


def test_rpm_and_speed_words_show_real_units(tmp_path):
    cal = _load_v19(tmp_path, _scalar_tables())
    for name in ("ACLRPM", "ACCRPM", "MPRPML", "MPRPMH", "RPMDLT", "PNDLT", "BRPMLO", "BRPMHI"):
        ax = cal.by_name[name].yaxis
        assert (ax.hi, ax.unit) == (8191.875, "rpm"), name         # 65535 counts / 8 counts per rpm
        if name not in ("BRPMLO", "BRPMHI"):
            assert ax.to_eng(48000, 0xFFFF) == pytest.approx(6000)  # 48000 / 8
    for name in ("ACESPD", "LOSPCO"):
        ax = cal.by_name[name].yaxis
        assert ax.unit == "mph" and ax.to_eng(1280, 0xFFFF) == pytest.approx(20)       # 1280 / 64
    assert cal.by_name["SPKRET"].xaxis.hi == 510
    assert cal.by_name["DFRPMH"].yaxis.hi == 8160
    assert cal.by_name["AISPN"].yaxis.hi == 2040


def test_a_correction_only_applies_to_the_range_it_was_written_for(tmp_path):
    cal = _load_v19(tmp_path, [synth.scalar("ACLRPM", 0, "RPM 0 300 raw"), synth.scalar("AISPN", 0, "RPM 0 2048 rpm")])
    assert cal.by_name["ACLRPM"].yaxis.hi == 300                   # not the tag the fix expects: left alone
    assert cal.by_name["AISPN"].yaxis.hi == 2040


def test_more_firmware_scales(tmp_path):
    cal = _load_v19(tmp_path, _scalar_tables())
    y = {n: cal.by_name[n].yaxis for n in ("PNDLTP", "MPRMPD", "RPMDEF", "CLDPOS", "TIMED2", "FANBAT", "MPDAGL",
                                           "BOOSTP", "INCSRT", "PURMAP")}
    assert y["MPRMPD"].to_eng(0x200, 0xFFFF) == pytest.approx(64)      # 512 counts / 8
    assert y["RPMDEF"].to_eng(0xA0) == 160 and y["RPMDEF"].unit == "steps"
    assert y["CLDPOS"].to_eng(0x86) == 134
    assert y["TIMED2"].to_eng(13) == pytest.approx(104) and cal.by_name["TIMED2"].xaxis.unit == "sec"   # 13 * 8
    assert (y["FANBAT"].lo, y["FANBAT"].hi, y["MPDAGL"].unit) == (0, 5, "Volts")
    assert y["BOOSTP"].lo == -14.7 and (y["PURMAP"].lo, y["PURMAP"].hi) == (0, 44.1)
    assert y["INCSRT"].to_eng(7) == 7
