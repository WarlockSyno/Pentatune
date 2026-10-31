"""Round 13: ideas and fixes taken from Warlock's Pentatune project."""
from types import SimpleNamespace

import pytest

from tsmec.logger import drb
from tsmec.logger.protocol import LinkError, SimulatedEcu
from tsmec.ostrich import FTDI, Ostrich, OstrichError, SimulatedOstrich, VerifyError, rank_ports


def _p(dev, vid=None, pid=None, sn=None, desc=""):
    return SimpleNamespace(device=dev, vid=vid, pid=pid, serial_number=sn, description=desc, manufacturer="")


def test_rank_ports_prefers_remembered_and_ftdi_and_skips_logger():
    ports = [_p("COM1"), _p("COM3", 0x1A86, 0x7523, desc="USB-SERIAL CH340"),
             _p("COM5", *FTDI, sn="A1"), _p("COM7", *FTDI, sn="B2", desc="Moates Ostrich")]
    assert [p.device for p in rank_ports(ports)] == ["COM7", "COM5", "COM3"]       # COM1 has no USB ids
    assert [p.device for p in rank_ports(ports, last_serial="A1")][0] == "COM5"   # same adapter, maybe new name
    assert [p.device for p in rank_ports(ports, last="COM3")][0] == "COM3"
    assert "COM7" not in [p.device for p in rank_ports(ports, skip=["COM7"])]


class Flaky(SimulatedOstrich):
    """Corrupts the first `n` bulk writes to one block."""

    def __init__(self, img, bad_block, n):
        super().__init__(img)
        self.bad_block, self.n = bad_block, n

    def write(self, data):
        if data[:2] == b"ZW" and (data[3] << 16 | data[4] << 8) == self.bad_block and self.n > 0:
            self.n -= 1
            data = bytearray(data)
            data[5 + 10] ^= 0xFF
            data[-1] = sum(data[:-1]) & 0xFF
            data = bytes(data)
        return super().write(data)


def test_write_rom_retries_bad_block_once_then_reports_addresses():
    img = bytes(range(256)) * 128
    dev = Ostrich(Flaky(bytes(0x8000), 0x9000, 1))
    dev.write_rom(img)                                  # one bad write: fixed by the retry
    assert dev.read_rom() == img
    dev = Ostrich(Flaky(bytes(0x8000), 0x9000, 5))
    with pytest.raises(VerifyError) as e:
        dev.write_rom(img)
    assert e.value.blocks == [0x9000] and e.value.mismatches[0][0] == 0x900A and e.value.total == 1


def test_write_bank_refuses_when_bank_does_not_stick():
    dev = Ostrich(SimulatedOstrich(bytes(0x8000)))
    dev.set_rw_bank = lambda n: None                   # the Ostrich ignores the bank change
    with pytest.raises(OstrichError, match="nothing written"):
        dev.write_bank(3, bytes(0x8000))


def test_drb_actuator_and_clear_codes():
    ecu = SimulatedEcu()
    ecu.ram[0x24:0x26] = bytes([8, 2])
    link = drb.Drb(ecu, settle=0)
    assert link.actuator(0x08) and ecu.atm == 0x08
    link.stop()
    assert ecu.atm == 0
    assert not link.actuator(0x02)                    # unused sub-test: refused
    seen = []
    link.clear_codes(seen.append)
    assert seen[-1] == 25 and bytes(ecu.ram[0x1E:0x26]) == bytes(8)
    ecu.engine_running = True
    assert not link.actuator(0x08)
    with pytest.raises(LinkError, match="engine must be stopped"):
        link.clear_codes()


class _RacyRepeatEcu(SimulatedEcu):
    """The real ECU repeats its answer byte every ~11 ms loop (and the idle
    0x00 for a while after a stop), so a repeat is already in flight when the
    host's flush lands: the first read after a command returns the repeat
    instead of the echo. Seen on the car 2026-10-30 (the 0x11 start failed
    with 'echo of 0x13 came back as 0x00'). This port injects exactly that
    in-flight repeat, after every flush."""

    def __init__(self):
        super().__init__()
        self.repeat = 0x00              # the idle answer byte, in flight

    def write(self, data: bytes):
        if self.repeat is not None:     # it lands after the flushes, before the echo
            self._out.append(self.repeat)
            self.repeat = None
        return super().write(data)


def test_drb_actuator_survives_a_stale_answer_repeat():
    ecu = _RacyRepeatEcu()
    link = drb.Drb(ecu, settle=0)
    assert link.actuator(0x08) is True          # attempt 2 absorbs the in-flight repeat
    assert ecu.atm == 0x08
    link.stop()
    assert ecu.atm == 0


def test_fault_37_text_and_lmpshf_rule(car_mpt):
    from pathlib import Path
    from tsmec.cal.faults import fault_map
    from tsmec.cal.parser import CalFile
    from tsmec.checks.rules import overboost_cut_disabled
    asm = Path("/mnt/project-files/Current Tunes/T-SMEC_v19.asm")
    if asm.exists():
        f = {x.code: x for x in fault_map(asm)}[37]
        assert f.description.startswith("Part throttle unlock")
    cal = CalFile.load(car_mpt)
    assert "LMPSHF" in cal.by_name
    assert not any("LMPSHF" in x.tables for x in overboost_cut_disabled(cal))
    cal.set_raw(cal.by_name["LMPSHF"], 0, 0xFF)
    assert any("LMPSHF" in x.tables for x in overboost_cut_disabled(cal))


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_actuator_dialog_simulated(qapp):
    from tsmec.app.actuators import SIM_ECU, ActuatorDialog
    d = ActuatorDialog(None, [])
    d.port.setCurrentText(SIM_ECU)
    d.list.setCurrentRow(0)                 # ignition coil: needs the box ticked
    d.start()
    assert d.running == 0 and "Tick the box" in d.status.text()
    d.list.setCurrentRow(4)                 # fan relay
    d.start()
    assert d.running == 0x08 and d.stop_btn.isEnabled()
    d.clear_codes()
    assert d.running == 0 and "cleared" in d.status.text()
    d.done(0)
    busy = ActuatorDialog(None, [], busy="Stop logging first")
    assert not busy.start_btn.isEnabled()


def test_dashboard_low_alarm_stale_and_peaks(qapp):
    from tsmec.app.dashboard import STALE_S, Dashboard
    d = Dashboard()
    d.set_channels([("RPM", "rpm", 0, 8000), ("BATV", "V", 8, 16), ("AFRatio", "AFR", 10, 18)])
    d.restore([{"channel": "RPM", "lo": 0, "hi": 8000}, {"channel": "BATV", "lo": 8, "hi": 16},
               {"channel": "AFRatio", "lo": 10, "hi": 18}])
    rpm, bat, afr = d.gauges
    d.set_values({"RPM": 900, "BATV": 11.5, "AFRatio": 14.7}, now=0)
    assert bat.warn_lo == 12.0 and bat.hot() and not rpm.hot()
    d.set_values({"RPM": 3000, "BATV": 13.8}, now=STALE_S + 1)     # the wideband went quiet
    assert afr.value == 14.7 and afr.stale >= STALE_S and rpm.stale == 0
    assert (rpm.valley, rpm.peak) == (900, 3000)
    d.set_warn_lo(0, 500)
    assert d.gauges[0].warn_lo == 500 and d.layout_state()[0]["warn_lo"] == 500
    d.reset_peaks()
    assert d.gauges[0].peak is None
    d.clear_values()
    assert d.gauges[0].value is None
