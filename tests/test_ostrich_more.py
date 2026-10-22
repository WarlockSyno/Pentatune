from conftest import FIX, skip_without_fixtures
from tsmec.cal import cursor
from tsmec.cal.parser import CalFile
from tsmec.ostrich import Ostrich, SimulatedOstrich, cal_layout

skip_without_fixtures("car_3bar.bin")      # explicit module skip, before the read
BIN = (FIX / "car_3bar.bin").read_bytes()


def test_banks_switch_what_the_ecu_sees():
    sim = SimulatedOstrich()
    dev = Ostrich(sim)
    safe = bytes(BIN)
    work = bytearray(BIN)
    work[0x100] ^= 0xFF
    dev.write_bank(1, safe)
    dev.write_bank(0, bytes(work))
    assert dev.rw_bank() == 0
    dev.set_emulation_bank(1)
    assert dev.emulation_bank() == 1
    assert bytes(sim.banks[sim.emu][0x8000:]) == safe
    dev.set_emulation_bank(0)
    assert sim.banks[sim.emu][0x8100] == work[0x100]


def test_trace_names_the_active_curve_point(car_mpt):
    cal = CalFile.load(car_mpt)
    tm = cursor.TraceMap(cal)
    t = cal.by_name["GOVNER"]
    addr = {id(d): a for a, d in cal_layout(cal)}
    # the ECU reads x of points 0..3, then point 2's y and slope: it's on segment 2-3
    reads = [addr[id(t.data[1 + 4 * i])] for i in range(4)] + [addr[id(t.data[1 + 4 * 2 + 1])], addr[id(t.data[1 + 4 * 2 + 2])]]
    sim = SimulatedOstrich(BIN)
    dev = Ostrich(sim)
    dev.start_trace(tm.lo, tm.hi, per_packet=2)
    sim.hits += reads
    hits = dev.trace_hits()
    assert hits == reads
    assert tm.active(hits) == {"GOVNER": 2}
    dev.stop_trace()
    assert dev.detect() == "20.09"          # back at the command prompt


def test_axis_value_and_bracket(car_mpt):
    cal = CalFile.load(car_mpt)
    gov = cal.by_name["GOVNER"]
    s = {"RPM": 3000, "MAP": 20.0, "BARO": 14.7, "COOL": 190}
    assert cursor.axis_value(gov, s) == 3000
    i, j = cursor.bracket(gov, 3000)
    assert j == i + 1
    assert cursor.axis_value(cal.by_name["HOTMAP"], s) == 20.0 - 14.7
