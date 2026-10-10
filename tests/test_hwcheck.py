import json

from tsmec import hwcheck
from tsmec.analysis import pullpack
from tsmec.cal import knowngood, tabletools
from tsmec.cal.parser import CalFile
from tsmec.logger.protocol import SimulatedEcu
from tsmec.ostrich import SimulatedOstrich, demo_image


class DeadPort:
    baudrate = 0

    def reset_input_buffer(self):
        pass

    def write(self, data):
        return len(data)

    def read(self, n=1):
        return b""


class NoConfirm(SimulatedEcu):
    """Echoes 0x12 but never answers at 62500 (an adapter that can't do the rate)."""

    def write(self, data):
        if self.baudrate == 62500:
            return len(data)
        return super().write(data)


def test_logger_check_passes_on_simulated_ecu(tmp_path, monkeypatch):
    monkeypatch.setenv("TSMEC_REPORTS", str(tmp_path))
    rep = hwcheck.logger_check(SimulatedEcu(bytearray(range(256))), n_rate=20)
    assert rep.ok and [s.ok for s in rep.steps] == [True] * 7
    p = hwcheck.save(rep)
    assert "RESULT: all steps passed" in p.read_text()
    assert json.loads(p.with_suffix(".json").read_text())["kind"] == "logger"


def test_logger_check_stops_at_the_failing_step():
    rep = hwcheck.logger_check(DeadPort())
    assert rep.failed.name.startswith("ECU echoes 0x12")
    assert [s.ok for s in rep.steps][:3] == [True, False, None]
    assert "Try:" in rep.text()
    rep = hwcheck.logger_check(NoConfirm())
    assert rep.failed.name.startswith("ECU confirms") and "62500" in rep.failed.hint


def test_logger_check_values_with_channels():
    from tsmec.logger.channels import Channel
    ram = bytearray(256)
    ram[0x40] = 100        # MAP at 0..30 psi -> 11.8
    ram[0x41] = 2          # BATV at 0..25.5 V -> 0.2 V: implausible
    chans = [Channel("MAP", "MapValue", 0x40, "psi", 0, 30), Channel("BATV", "BatVolt", 0x41, "V", 0, 25.5)]
    rep = hwcheck.logger_check(SimulatedEcu(ram), chans, n_rate=5)
    assert rep.failed.name == "Key-on values look sane" and "BATV 0.2" in rep.failed.detail
    ram[0x41] = 125
    assert hwcheck.logger_check(SimulatedEcu(ram), chans, n_rate=5).ok


def test_ostrich_check(car_mpt):
    cal = CalFile.load(car_mpt)
    sim = SimulatedOstrich(demo_image(cal))
    rep = hwcheck.ostrich_check(sim, cal)
    assert rep.ok and rep.extra["cal_values_differing_from_open_tune"] == 0
    assert sim.writes >= 1
    tabletools.nudge(cal, cal.by_name["WOTTBL"], [2], 4)
    rep = hwcheck.ostrich_check(SimulatedOstrich(demo_image(CalFile.load(car_mpt))), cal)
    assert rep.ok and rep.extra["cal_values_differing_from_open_tune"] > 0
    rep = hwcheck.ostrich_check(SimulatedOstrich(None), cal)      # blank Ostrich: bad checksum / reset vector
    assert rep.failed.name == "ROM checksum and reset vector"


def test_known_good_and_pull_pack(car_mpt, tmp_path):
    cal = CalFile.load(car_mpt)
    assert knowngood.load(car_mpt) is None
    knowngood.mark(cal, "3 pulls, no knock")
    kg, info = knowngood.load(car_mpt)
    assert info["note"] == "3 pulls, no knock" and kg.text() == cal.text()
    log = tmp_path / "pull.csv"
    log.write_text("t,RPM\n0,1000\n")
    pullpack.write(log, cal, {"WOTTBL": "lean"}, known_good=True)
    pc, data = pullpack.load(log)
    assert pc.text() == cal.text() and data["notes"] == {"WOTTBL": "lean"} and data["known_good"]
    assert pullpack.load(tmp_path / "other.csv") is None
    knowngood.clear(car_mpt)
    assert knowngood.load(car_mpt) is None


def test_crash_report(tmp_path):
    from tsmec.app import crash
    crash.crumb("menu: Build BIN")
    try:
        raise ValueError("boom")
    except ValueError as e:
        p = crash.write_report(type(e), e, e.__traceback__, tmp_path)
    text = p.read_text()
    assert "ValueError: boom" in text and "menu: Build BIN" in text and "Pentatune" in text
