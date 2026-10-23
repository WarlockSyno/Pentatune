"""Fixes from the tune-scaling review (2026-10-09): curve slopes, display-unit maths, scales, locks."""
import pytest

from tsmec.cal import curves, locks, tabletools, transfer
from tsmec.cal.model import Axis
from tsmec.cal.parser import CalFile
import test_app_smoke

window = test_app_smoke.window      # the GUI fixture


@pytest.mark.synth_twin("test_synth_cal_review.py::test_point_edit_keeps_an_unsigned_rounded_slope_convention", "test_synth_cal_review.py::test_point_edit_keeps_a_signed_slope_convention_and_the_first_slope_stays_negative", "test_synth_cal_review.py::test_point_edit_keeps_a_truncating_slope_convention")
def test_point_edit_keeps_the_slope_convention(car_mpt):
    cal = CalFile.load(car_mpt)
    for name, i, y in (("SPKRET", 1, 249), ("DECEL", 1, 200), ("DAISCL", 1, 240), ("VENTRG", 1, 250)):
        t = cal.by_name[name]
        conv = curves.convention(t)
        curves.set_point_y(cal, t, i, y)
        pts = curves.points(t)
        want = [curves.slope(pts[k], pts[k + 1], *conv) for k in range(len(pts) - 1)]
        assert curves.stored_slopes(t) == want, name
        assert curves.slope_mismatches(t) == [], name


@pytest.mark.synth_twin("test_synth_cal_review.py::test_point_edit_keeps_a_signed_slope_convention_and_the_first_slope_stays_negative")
def test_spkret_first_slope_stays_signed(car_mpt):
    cal = CalFile.load(car_mpt)
    t = cal.by_name["SPKRET"]
    curves.set_point_y(cal, t, 1, 249)
    assert curves.stored_slopes(t)[0] > 0x8000    # ramps down (signed), not up from 0 to 249


@pytest.mark.synth_twin("test_synth_cal_review.py::test_multiply_works_on_the_shown_temperature")
def test_multiply_works_on_the_shown_temperature(car_mpt):
    cal = CalFile.load(car_mpt)
    t = cal.by_name["FANTMP1"]
    fwd, back = (lambda f: (f - 32) * 5 / 9), (lambda c: c * 9 / 5 + 32)
    before = fwd(tabletools.cells(t)[0])
    tabletools.apply_op(cal, t, [0], "*1.1", back, fwd)
    step = (t.yaxis.hi - t.yaxis.lo) / 255 * 5 / 9
    assert fwd(tabletools.cells(t)[0]) == pytest.approx(before * 1.1, abs=step)


@pytest.mark.synth_twin("test_synth_cal_review.py::test_rpm_and_speed_words_show_real_units")
def test_rpm_and_speed_words_show_real_units(car_mpt):
    cal = CalFile.load(car_mpt)
    for name in ("ACLRPM", "ACCRPM", "MPRPML", "MPRPMH", "RPMDLT", "PNDLT", "BRPMLO", "BRPMHI"):
        ax = cal.by_name[name].yaxis
        assert (ax.hi, ax.unit) == (8191.875, "rpm"), name
        assert ax.to_eng(48000, 0xFFFF) == pytest.approx(6000)
    for name in ("ACESPD", "LOSPCO"):
        ax = cal.by_name[name].yaxis
        assert ax.unit == "mph" and ax.to_eng(1280, 0xFFFF) == pytest.approx(20)
    assert cal.by_name["SPKRET"].xaxis.hi == 510
    assert cal.by_name["DFRPMH"].yaxis.hi == 8160
    assert cal.by_name["AISPN"].yaxis.hi == 2040
    assert cal.by_name["FWDAIS"].xaxis.hi == 2048     # left for the owner: gear-dependent scale


def test_psi_tagged_tables_that_are_not_pressure():
    from tsmec.cal import units
    assert units.quantity("psi", "COILLO") is None
    assert units.quantity("psi", "RESTBL") is None
    assert units.quantity("psi", "MPSHFT") == "pressure"


def test_halves_round_up():
    ax = Axis("x", 0.0, 255.0, "")
    assert [ax.to_raw(v) for v in (0.5, 1.5, 2.5, 3.5)] == [1, 2, 3, 4]


@pytest.mark.synth_twin("test_synth_cal_review.py::test_copy_skips_locked_tables_but_revert_does_not")
def test_copy_skips_locked_tables_but_revert_does_not(car_mpt, tmp_path):
    src, dst = CalFile.load(car_mpt), CalFile.load(car_mpt)
    t = src.by_name["SPKRET"]
    curves.set_point_y(src, t, 1, 200)
    locks.get(dst)["SPKRET"] = {1}
    before = [d.value for d in dst.by_name["SPKRET"].data]
    rep = dict(transfer.copy_tables(src, dst, ["SPKRET"]))
    assert "locked" in rep["SPKRET"] and [d.value for d in dst.by_name["SPKRET"].data] == before
    transfer.copy_tables(src, dst, ["SPKRET"], respect_locks=False)
    assert curves.points(dst.by_name["SPKRET"])[1][1] == 200


def test_view_solve_leaves_locked_points_alone(car_mpt):
    from test_viewedit import _grid, _view
    from tsmec.cal import viewedit as VE
    cal, view = CalFile.load(car_mpt), _view("timing_full")
    g = _grid(cal, view)
    col = view.x.values.index(3000.0)
    req = VE.requests_from_op(g, [(10, col)], ("add", 2))
    moved = {c.index for c in VE.solve(cal, view, req, ["GOVNER"]).changes}
    assert moved
    locks.get(cal)["GOVNER"] = set(moved)
    assert not moved & {c.index for c in VE.solve(cal, view, req, ["GOVNER"]).changes}   # others may move


@pytest.mark.synth_twin("test_synth_cli.py::test_set_refuses_a_locked_table_and_leaves_the_file")
def test_cli_set_refuses_a_locked_value(car_mpt, capsys):
    from tsmec import cli
    cal = CalFile.load(car_mpt)
    cal.locks = {"MPSHFT": {0}}
    locks.save(cal)
    assert cli.main(["set", str(car_mpt), "MPSHFT", "20"]) == 2
    assert "locked" in capsys.readouterr().err


@pytest.mark.synth_twin("test_synth_cal_review.py::test_more_firmware_scales")
def test_more_firmware_scales(car_mpt):
    cal = CalFile.load(car_mpt)
    y = {n: cal.by_name[n].yaxis for n in ("PNDLTP", "MPRMPD", "RPMDEF", "CLDPOS", "TIMED2", "FANBAT",
                                            "MPDAGL", "BOOSTP", "INCSRT", "PURMAP", "ERRMAP")}
    assert y["MPRMPD"].to_eng(0x200, 0xFFFF) == pytest.approx(64)
    assert y["RPMDEF"].to_eng(0xA0) == 160 and y["RPMDEF"].unit == "steps"
    assert y["CLDPOS"].to_eng(0x86) == 134
    assert y["TIMED2"].to_eng(13) == pytest.approx(104) and cal.by_name["TIMED2"].xaxis.unit == "sec"
    assert (y["FANBAT"].lo, y["FANBAT"].hi, y["MPDAGL"].unit) == (0, 5, "Volts")
    assert y["BOOSTP"].lo == -14.7 and (y["PURMAP"].lo, y["PURMAP"].hi) == (0, 44.1)
    assert y["INCSRT"].to_eng(7) == 7


# ----- Ostrich safety: banks the car can't run, a tune for another build, a write cut short -----

def _sim_dev():
    from conftest import FIX
    from tsmec.ostrich import Ostrich, SimulatedOstrich
    sim = SimulatedOstrich((FIX / "car_3bar.bin").read_bytes())
    dev = Ostrich(sim)
    dev.detect()
    return dev, sim


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_bank_problem():
    from conftest import FIX
    from tsmec.cal import binimage
    from tsmec.ostrich import bank_problem
    img = (FIX / "car_3bar.bin").read_bytes()
    cal_len = len(binimage.cal_bytes(CalFile.load(FIX / "car_3bar.mpt")))
    assert bank_problem(img, img, cal_len) is None
    assert "blank" in bank_problem(b"\xFF" * 0x8000)
    other = bytearray(img)
    other[cal_len + 100] ^= 0xFF
    assert "checksum" in bank_problem(bytes(other))
    from tsmec.build import checksum
    other = checksum.fix(bytes(other), checksum.MP_TUNER_FIX)
    assert "different firmware build" in bank_problem(other, img, cal_len)
    tuned = bytearray(img)
    tuned[10] ^= 1                                          # a cal change is fine
    assert bank_problem(checksum.fix(bytes(tuned), checksum.MP_TUNER_FIX), img, cal_len) is None


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_read_bank_restores_rw():
    dev, sim = _sim_dev()
    dev.copy_bank(0, 3)
    assert dev.read_bank(3) == dev.read_rom() and sim.rw == 0


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_small_writes_stay_in_range():
    dev, _ = _sim_dev()
    with pytest.raises(ValueError):
        dev.write(0xFFFF, b"\x01\x02")
    with pytest.raises(ValueError):
        dev.read(0xFFF0, 32)


def test_live_sync_refuses_a_tune_for_another_layout(car_mpt):
    from tsmec.ostrich import LiveSync, OstrichError
    dev, sim = _sim_dev()
    cal = CalFile.load(car_mpt)
    live = LiveSync(dev, cal)
    assert live.layout_mismatches() == []
    t = cal.by_name["SPKRET"]
    cal.set_raw(t, 0, t.data[0].value + 1)               # a point count the firmware doesn't have
    assert live.layout_mismatches() == ["SPKRET"]
    before = bytes(sim.mem)
    with pytest.raises(OstrichError, match="layout"):
        live.push()
    assert bytes(sim.mem) == before


def test_partial_push_says_the_checksum_is_bad(car_mpt):
    from tsmec.ostrich import LiveSync, PushError
    dev, sim = _sim_dev()
    cal = CalFile.load(car_mpt)
    live = LiveSync(dev, cal)
    cal.set_raw(cal.by_name["MPSHFT"], 0, cal.by_name["MPSHFT"].data[0].value - 1)
    cal.set_raw(cal.by_name["IDLDEF"], 0, cal.by_name["IDLDEF"].data[0].value - 1)
    real, calls = dev.write, []

    def flaky(addr, data, verify=True):
        calls.append(addr)
        if len(calls) > 1:
            raise OSError("USB gone")
        real(addr, data, verify)
    dev.write = flaky
    with pytest.raises(PushError, match="code 53"):
        live.push()


def test_logger_leaves_hi_speed_when_confirm_fails():
    from tsmec.logger.protocol import CMD_EXIT, LinkError, SmecLink

    class Port:
        baudrate = 7812

        def __init__(self):
            self.sent = []

        def write(self, b):
            self.sent += list(b)

        def read(self, n):
            return b"\x12" if self.sent[-1] == 0x12 else b""

        def reset_input_buffer(self):
            pass
    p = Port()
    with pytest.raises(LinkError):
        SmecLink(p, settle=0).connect()
    assert CMD_EXIT in p.sent


def test_panic_refuses_a_blank_safe_bank(window, car_mpt):
    w, _app = window
    dev, sim = _sim_dev()
    w._load(str(car_mpt))
    w.ostrich_dev = dev
    w._bind_ostrich(ask=False)
    safe = w._banks()[1]
    assert w._bank_bad.get(safe)                          # the simulator's other banks are blank
    w.ostrich_panic("test")
    assert sim.emu == 0 and not w.panicked
    dev.copy_bank(0, safe)
    w.ostrich_panic("test")                               # fixed since: checked again, then switched
    assert sim.emu == safe and w.panicked


@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_cal_review.py::test_an_empty_curve_has_no_weights")
def test_empty_curve_weights():
    from tsmec.cal import cursor
    from tsmec.cal.parser import CalFile as C
    from conftest import FIX
    t = C.load(FIX / "car_3bar.mpt").by_name["SPKRET"]
    t.data[0].text = "0"
    assert cursor.weights(t, 100) == {}
