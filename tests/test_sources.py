"""logger/sources.py: what each source yields per sample, which channels it drops,
and that closing a source ends its sample loop and shuts the port down."""
import pytest

from tsmec.logger.channels import Channel
from tsmec.logger.protocol import SimulatedEcu
from tsmec.logger.sources import SerialSource, SimulatedSource


def _ch(name, addr, lo=0.0, hi=255.0, size=1):
    return Channel(name, f"Sym_{name}", addr, "u", lo, hi, size=size)


class _FakeClock:
    """Stands in for the `time` module inside sources.py: every sleep advances the clock a fixed
    step. The real clock is too coarse on Windows (monotonic() ticks ~15 ms), so two samples
    0.5 ms apart read the same time there and the 'pull sweeps up' check failed in CI."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_simulated_source_yields_requested_names_and_honest_relations(monkeypatch):
    monkeypatch.setattr("tsmec.logger.sources.time", _FakeClock())
    chans = [_ch("RPM", 0x5D, 0.0, 8000.0, size=2), _ch("MAP", 0x0E, 0.0, 60.0),
             _ch("AFRatio", 0x90, 10.0, 20.0), _ch("NOTHING", 0x10)]
    src = SimulatedSource(chans, rate_hz=2000.0)
    it = src.samples()
    t1, v1 = next(it)
    t2, v2 = next(it)
    assert set(v1) == {"RPM", "MAP", "AFRatio", "NOTHING"}    # only what was asked for
    assert v1["NOTHING"] == 0.0                               # unknown names read as zero
    assert t2 > t1 and v2["RPM"] > v1["RPM"]                  # the fake pull sweeps up
    boost = v1["MAP"] - 14.7                                  # the AFR follows the boost
    assert v1["AFRatio"] == pytest.approx(14.7 - boost * 0.15, abs=1e-6)
    src.close()
    with pytest.raises(StopIteration):
        next(it)


def test_serial_source_drops_channels_it_cannot_read():
    src = SerialSource(SimulatedEcu(), [_ch("BADHI", 0xF2), _ch("BADLO", 0xFE), _ch("RPM", 0x40)])
    assert [c.name for c in src.channels] == ["RPM"]


def test_serial_sample_maps_ram_bytes_to_engineering_units():
    ecu = SimulatedEcu()
    ecu.ram[0x5D], ecu.ram[0x5E] = 0x1F, 0x40                 # RPM word: big-endian pair
    ecu.ram[0x40] = 0x66                                      # TPSV byte
    src = SerialSource(ecu, [_ch("RPM", 0x5D, 0.0, 8000.0, size=2), _ch("TPSV", 0x40, 0.0, 5.0)])
    src.link.settle = 0
    closed = []
    ecu.close = lambda: closed.append(1)
    it = src.samples()
    _, vals = next(it)
    assert vals["RPM"] == pytest.approx(8000.0 * 0x1F40 / 0xFFFF, abs=1e-6)
    assert vals["TPSV"] == pytest.approx(5.0 * 0x66 / 0xFF, abs=1e-9)
    src.close()
    with pytest.raises(StopIteration):
        next(it)                                              # the loop owns the link...
    assert closed == [1]                                      # ...and shuts the port on the way out


def test_string_port_opens_pyserial_low_latency_and_closes(tmp_path, monkeypatch):
    serial = pytest.importorskip("serial")
    opened, closed = [], []

    class Port(SimulatedEcu):
        def set_low_latency_mode(self, on):
            opened.append(on)

        def close(self):
            closed.append(1)

    port = Port()
    monkeypatch.setattr(serial, "Serial", lambda name, **kw: port)
    src = SerialSource("/dev/ttyFAKE", [_ch("RPM", 0x40, 0.0, 8000.0)])
    src.link.settle = 0
    assert opened == [True] and src.link.port is port
    it = src.samples()
    next(it)
    src.close()
    with pytest.raises(StopIteration):
        next(it)
    assert closed == [1]
