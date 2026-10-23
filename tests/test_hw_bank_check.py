"""`SetEmulationBank(check=BankCheck(...))` (S7 slice 4b): the worker re-reads the target bank and decides, in the
same command as the switch. Synthetic tune, `SimulatedOstrich` and `FakePort`; nothing sleeps.
"""
import pytest

pytest.importorskip("PySide6")

from test_hw_worker import Rig  # noqa: E402
from tsmec import ostrich as ost  # noqa: E402
from tsmec.build import checksum  # noqa: E402
from tsmec.cal.binimage import cal_bytes  # noqa: E402
from tsmec.cal.parser import CalFile  # noqa: E402
from tsmec.hw import commands as C  # noqa: E402
from tsmec.hw.service import HardwareService, HwError  # noqa: E402
from tsmec.hw.session import BankRefused  # noqa: E402


@pytest.fixture
def cal(synth_lf):
    return CalFile.load(synth_lf)


@pytest.fixture
def svc():
    s = HardwareService()
    yield s
    s.deleteLater()


def _connected(svc, cal):
    """An inline service on the simulator; returns its port. Bank 0 holds the tune, banks 1 and 2 are blank."""
    svc.run_blocking(C.Connect("", ost.demo_image(cal)))
    svc.run_blocking(C.Bind(0))
    return svc.device.port


def _check(sim, cal, why="it's blank"):
    return C.BankCheck(bytes(sim.banks[0][0x8000:]), len(cal_bytes(cal)), why)


def test_a_check_on_a_blank_bank_refuses_the_switch_and_touches_nothing(svc, cal):
    sim = _connected(svc, cal)
    with pytest.raises(HwError) as e:
        svc.run_blocking(C.SetEmulationBank(1, _check(sim, cal)))
    f = e.value.failure
    assert (f.kind, f.message, f.fatal, f.mixed) == ("BankRefused", "it's blank", False, False)
    assert sim.emu == 0 and sim.rw == 0                      # not switched; the bank read left the R/W bank where it was
    assert svc.connected and svc.run_blocking(C.GetBanks()).emulation == 0     # and the session goes on


def test_a_check_on_a_runnable_bank_reads_it_then_switches(svc, cal):
    sim = _connected(svc, cal)
    svc.run_blocking(C.CopyBank(0, 1))
    assert svc.run_blocking(C.SetEmulationBank(1, _check(sim, cal))) == C.Done()
    assert sim.emu == 1 and sim.rw == 0


def test_the_check_and_the_switch_are_one_command_in_that_order(cal, monkeypatch):
    """The driver calls, in order: read the bank, then switch. A GUI-side check would be two commands."""
    calls = []
    s = HardwareService()
    try:
        sim = _connected(s, cal)
        s.run_blocking(C.CopyBank(0, 1))
        dev = s.device
        for name in ("read_bank", "set_emulation_bank"):
            real = getattr(dev, name)
            monkeypatch.setattr(dev, name, lambda *a, _n=name, _r=real: calls.append(_n) or _r(*a))
        s.run_blocking(C.SetEmulationBank(1, _check(sim, cal)))
        assert calls == ["read_bank", "set_emulation_bank"]
    finally:
        s.deleteLater()


def test_without_a_check_the_switch_reads_nothing(svc, cal, monkeypatch):
    """The happy PANIC path does no read (design 2.6): only a suspect bank is re-read."""
    _connected(svc, cal)
    monkeypatch.setattr(svc.device, "read_bank", lambda n: pytest.fail("the bank was read without a check"))
    svc.run_blocking(C.SetEmulationBank(1))
    assert svc.run_blocking(C.GetBanks(rw=False)).emulation == 1


def test_a_bank_that_cannot_be_read_keeps_the_earlier_verdict(svc, cal, monkeypatch):
    sim = _connected(svc, cal)
    svc.run_blocking(C.CopyBank(0, 1))                       # a good bank: only the failing read decides
    monkeypatch.setattr(svc.device, "read_bank", lambda n: (_ for _ in ()).throw(ost.OstrichError("flaky")))
    with pytest.raises(HwError) as e:
        svc.run_blocking(C.SetEmulationBank(1, _check(sim, cal, "its checksum is bad")))
    assert e.value.failure.message == "its checksum is bad" and sim.emu == 0
    svc.run_blocking(C.SetEmulationBank(1, _check(sim, cal, "")))      # no earlier verdict: an unread bank is allowed
    assert sim.emu == 1


def test_a_bank_with_other_firmware_is_refused_against_the_working_bank(svc, cal):
    sim = _connected(svc, cal)
    svc.run_blocking(C.CopyBank(0, 1))
    sim.banks[1][0x8000 + len(cal_bytes(cal)) + 10] ^= 0x55         # past the cal, then a valid checksum again
    sim.banks[1][0x8000:] = checksum.fix(bytes(sim.banks[1][0x8000:]), checksum.MP_TUNER_FIX)
    with pytest.raises(HwError) as e:
        svc.run_blocking(C.SetEmulationBank(1, _check(sim, cal)))
    assert "different firmware build" in e.value.failure.message and sim.emu == 0


def test_bank_refused_is_a_value_error_with_the_reason_as_its_text():
    e = BankRefused(1, "it's blank")
    assert isinstance(e, ValueError) and str(e) == "it's blank" and (e.bank, e.why) == (1, "it's blank")
    assert C.HwFailure.from_exception(e).fatal is False


# ----- on the worker thread -----
@pytest.fixture
def rig(cal, monkeypatch):
    r = Rig(cal, monkeypatch)
    yield r
    r.close()


def test_the_worker_refuses_a_bad_bank_without_ending_the_session(rig, cal):
    port = rig.connect()
    check = C.BankCheck(bytes(port.mem[0x8000:]), len(cal_bytes(cal)), "it's blank")
    refused = rig.submit(C.SetEmulationBank(1, check))
    rig.col.wait_resolved(refused)
    assert refused.failure.kind == "BankRefused" and refused.failure.fatal is False
    assert port.emu == 0 and not rig.col.kinds("lost")
    again = rig.submit(C.GetBanks())                          # the session is alive
    rig.col.wait_resolved(again)
    assert again.failure is None and again.result.emulation == 0


def test_the_worker_does_check_and_switch_with_nothing_in_between(rig, cal):
    """A held op, then a competing bulk command and the checked switch: the switch jumps the queue and its bank
    read and its switch frame are adjacent in what the port saw."""
    port = rig.connect()
    rig.col.wait_resolved(rig.submit(C.CopyBank(0, 1)))
    port.hold()
    inflight = rig.submit(C.GetBanks(rw=False))
    assert port.reached.wait(60)
    bulk = rig.submit(C.WriteBank(2, rig.image))
    switch = rig.submit(C.SetEmulationBank(1, C.BankCheck(rig.image, len(cal_bytes(cal)), "it's blank")))
    start = len(port.frames)
    port.release()
    rig.col.wait_resolved(inflight, bulk, switch)
    assert [t.id for t in rig.col.resolved()][-3:] == [inflight.id, switch.id, bulk.id]
    assert switch.failure is None and port.emu == 1
    frames = port.frames[start:]
    i = next(n for n, f in enumerate(frames) if f[:2] == b"BE")          # the switch frame: "B", "E", bank, checksum
    assert frames[i][2] == 1
    assert any(f[:2] == b"ZR" for f in frames[:i])                       # the bank was read first ...
    assert not any(f[:2] == b"ZW" for f in frames[:i])                   # ... with no bulk write in between
    assert any(f[:2] == b"ZW" for f in frames[i:])                       # and the bulk write ran after the switch
    assert port.thread_ids == {rig.worker.thread_ident}
