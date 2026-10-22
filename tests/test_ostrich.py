import pytest

from conftest import FIX, skip_without_fixtures
from tsmec.build import checksum
from tsmec.cal import ramp
from tsmec.cal.parser import CalFile
from tsmec.ostrich import LiveSync, Ostrich, OstrichError, SimulatedOstrich

skip_without_fixtures("car_3bar.bin")      # explicit module skip, before the read
BIN = (FIX / "car_3bar.bin").read_bytes()


def test_detect_and_round_trip_rom():
    sim = SimulatedOstrich()
    dev = Ostrich(sim)
    assert dev.detect() == "20.09"
    dev.write_rom(BIN)
    assert bytes(sim.mem[0x8000:]) == BIN          # 32K BIN sits at 0x8000-0xFFFF
    assert dev.read_rom() == BIN


def test_small_read_write_and_bad_checksum():
    sim = SimulatedOstrich(BIN)
    dev = Ostrich(sim)
    dev.write(0x8100, bytes(range(10)))
    assert dev.read(0x8100, 10) == bytes(range(10))
    sim.write(b"W\x01\x81\x00\x55\x00")             # wrong CS
    assert sim.read(1) == b"?"
    assert sim.mem[0x8100] == 0


def test_not_an_ostrich():
    sim = SimulatedOstrich(version=(10, 12))
    with pytest.raises(OstrichError):
        Ostrich(sim).detect()


def test_live_sync_sends_only_changes_and_keeps_checksum(car_mpt):
    cal = CalFile.load(car_mpt)
    sim = SimulatedOstrich(BIN)
    live = LiveSync(Ostrich(sim), cal)
    assert live.firmware_ok()
    assert live.in_sync()                           # car tune == car BIN
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.yaxis.to_raw(24.0))
    ramp.set_cell(cal, cal.by_name["PRIRMP"], "ramp", 4, 0x30, 0x20)
    sent = live.push()
    assert sent <= 6                                # the two edits plus CHKFIX
    img = bytes(sim.mem[0x8000:])
    assert checksum.is_valid(img)
    assert live.in_sync()
    # the ROM now matches the cal byte for byte, at the addresses MP Tuner uses
    assert img[int(t.tags["mptbladdr"], 16) - 0x8000] == t.data[0].value
    cal.undo()
    cal.undo()
    live.push()
    assert bytes(sim.mem[0x8000:]) == BIN


def test_blank_ostrich_is_flagged(car_mpt):
    live = LiveSync(Ostrich(SimulatedOstrich()), CalFile.load(car_mpt))
    assert not live.firmware_ok()


def test_demo_image_is_a_valid_in_sync_rom(car_mpt):
    from tsmec.ostrich import demo_image
    cal = CalFile.load(car_mpt)
    live = LiveSync(Ostrich(SimulatedOstrich(demo_image(cal))), cal)
    assert live.firmware_ok() and live.in_sync()
