"""The hardware service (S7 slice 1): command in, result or failure out, inline, with fakes only."""
import threading

import pytest

pytest.importorskip("PySide6")

from test_onerom import FakeTool  # noqa: E402
from tsmec import ostrich as ost  # noqa: E402
from tsmec.cal.binimage import cal_bytes  # noqa: E402
from tsmec.cal.parser import CalFile  # noqa: E402
from tsmec.hw import commands as C  # noqa: E402
from tsmec.hw import imagesync  # noqa: E402
from tsmec.hw.service import HardwareService, HwError  # noqa: E402


@pytest.fixture
def svc():
    s = HardwareService()
    yield s
    s.deleteLater()


@pytest.fixture
def cal(synth_lf):
    return CalFile.load(synth_lf)


def _connected(svc, cal):
    svc.run_blocking(C.Connect("", ost.demo_image(cal)))
    svc.run_blocking(C.Bind(0))
    return svc.device.port


# ----- submit / callbacks -----
def test_inline_submit_delivers_before_it_returns_and_emits(svc):
    order = []
    svc.result.connect(lambda t: order.append(("signal", type(t.result).__name__)))
    t = svc.submit(C.Connect(), on_result=lambda r: order.append(("callback", type(r).__name__)),
                   on_failure=lambda f: order.append("wrong"))
    assert order == [("callback", "Connected"), ("signal", "Connected")]
    assert t.done and t.failure is None and t.result.info.version == "20.09" and svc.connected


def test_a_failure_goes_to_on_failure_and_the_failed_signal_only(svc):
    seen = []
    svc.failed.connect(lambda t: seen.append(t.failure.kind))
    t = svc.submit(C.Bind(0), on_result=lambda r: seen.append("wrong"), on_failure=lambda f: seen.append(f.message))
    assert seen == ["not connected", "OstrichError"] and t.done and t.result is None


def test_tickets_have_increasing_ids_and_resolve_once(svc):
    a, b = svc.submit(C.TraceStop()), svc.submit(C.TraceStop())
    assert b.id == a.id + 1 and a.done and b.done


def test_an_unknown_command_is_a_failure_not_a_crash(svc):
    t = svc.submit(object())
    assert t.failure.kind == "TypeError" and "unknown hardware command" in t.failure.message


def test_run_blocking_returns_the_result_or_raises_with_the_driver_text(svc):
    assert isinstance(svc.run_blocking(C.Connect()), C.Connected)
    svc.session.device.read_bank = lambda n: (_ for _ in ()).throw(ost.OstrichError("bank unreadable"))
    with pytest.raises(HwError, match="bank unreadable") as e:
        svc.run_blocking(C.ReadBank(1))
    assert e.value.failure.kind == "OstrichError" and str(e.value) == "bank unreadable"


def test_a_callback_may_submit_the_next_command(svc):
    got = []
    svc.submit(C.Connect(), on_result=lambda r: svc.submit(C.Disconnect(), on_result=got.append))
    assert got == [C.Disconnected("Ostrich", False, True)] and not svc.connected


# ----- HwFailure -----
@pytest.mark.parametrize("exc,kind,mixed,fatal", [
    (ost.OstrichError("no answer"), "OstrichError", False, True),
    (ost.PushError("stopped partway"), "PushError", True, True),
    (ost.RomWriteError("block 3 failed"), "RomWriteError", True, True),
    (ValueError("address out of range"), "ValueError", False, False),
    (OSError("cable pulled"), "OSError", False, True),
])
def test_hwfailure_keeps_the_exception_text_unchanged(exc, kind, mixed, fatal):
    f = C.HwFailure.from_exception(exc)
    assert (f.message, f.kind, f.mixed, f.fatal) == (str(exc), kind, mixed, fatal) and str(f) == str(exc)


def test_the_s12_partway_text_survives_the_service(svc, cal, monkeypatch):
    monkeypatch.setattr(ost, "SMALL_MAX", 4)

    class Flaky(ost.SimulatedOstrich):
        budget = None

        def write(self, data):
            if self.budget is not None:
                self.budget -= 1
                if self.budget < 0:
                    raise OSError("cable pulled")
            super().write(data)
    img = ost.demo_image(cal)
    with cal.edit("many"):
        for t in cal.tables:
            for i in range(len(t.data)):
                if t.kind.value in ("curve", "wcurve") and i in (0, len(t.data) - 1):
                    continue                             # the layout bytes are not what this test edits
                if t.data[i].size == 1 and t.data[i].value < 0xF0:
                    cal.set_raw(t, i, t.data[i].value + 5)
    a, b = Flaky(img), Flaky(img)
    svc.device = ost.Ostrich(a)
    svc.run_blocking(C.Bind(0))
    live = ost.LiveSync(ost.Ostrich(b), cal)
    a.budget = b.budget = 2                      # one 'W' and its read-back, then the cable goes
    f = svc.submit(C.Push(cal_bytes(cal), imagesync.layout_probes(cal))).failure
    with pytest.raises(ost.PushError) as direct:
        live.push()
    assert f.mixed and f.kind == "PushError" and f.message == str(direct.value) and "code 53" in f.message


# ----- DeviceInfo -----
def test_deviceinfo_is_a_frozen_copy_of_the_device(svc):
    svc.submit(C.Connect())
    info = svc.info()
    assert (info.name, info.version, info.has_banks, info.can_trace, info.uncommitted) == ("Ostrich", "20.09", True, True, False)
    svc.device.version = "99.99"
    assert info.version == "20.09" and svc.info().version == "99.99"
    with pytest.raises(AttributeError):
        info.name = "x"


def test_deviceinfo_of_a_bare_object_uses_the_ostrich_defaults():
    assert C.DeviceInfo.of(object()) == C.DeviceInfo("Ostrich", "", True, True, False)


def test_info_is_none_when_nothing_is_connected(svc):
    assert svc.info() is None and not svc.connected


def test_setting_the_device_directly_resets_the_bound_image(svc, cal):
    _connected(svc, cal)
    assert svc.session.sync is not None
    svc.device = ost.Ostrich(ost.SimulatedOstrich())
    assert svc.session.sync is None and svc.connected
    svc.device = None
    assert not svc.connected


# ----- the commands against a simulated Ostrich -----
def test_connect_bind_push_disconnect(svc, cal):
    sim = _connected(svc, cal)
    probes = imagesync.layout_probes(cal)
    assert svc.run_blocking(C.Push(cal_bytes(cal), probes)) == C.Pushed(0, bytes(sim.mem[0x8000:]))
    t = cal.by_name["MPSHFT"]
    with cal.edit("e"):
        cal.set_raw(t, 0, t.data[0].value + 1)
    p = svc.run_blocking(C.Push(cal_bytes(cal), probes))
    assert p.sent >= 1 and p.image == bytes(sim.mem[0x8000:])
    assert svc.run_blocking(C.Disconnect()) == C.Disconnected("Ostrich", False, True)
    assert svc.run_blocking(C.Disconnect()) == C.Disconnected("Ostrich", False, False) and not svc.connected


def test_push_before_bind_is_refused(svc, cal):
    svc.run_blocking(C.Connect())
    f = svc.submit(C.Push(cal_bytes(cal), ())).failure
    assert f.kind == "OstrichError" and "nothing sent" in f.message


def test_a_failed_connect_closes_the_device(svc, monkeypatch):
    closed = []
    monkeypatch.setattr(ost.Ostrich, "detect", lambda self: (_ for _ in ()).throw(ost.OstrichError("silent")))
    monkeypatch.setattr(ost.Ostrich, "close", lambda self: closed.append(1))
    f = svc.submit(C.Connect()).failure
    assert f.message == "silent" and closed == [1] and not svc.connected


def test_read_rom_selects_the_working_bank_and_refreshes_only_when_asked(svc, cal):
    sim = _connected(svc, cal)
    sim.rw = 1
    sim.banks[0][0x8100] ^= 0xFF
    r = svc.run_blocking(C.ReadRom(work_bank=0, size=ost.ROM_SIZE))
    assert sim.rw == 0 and r.image == bytes(sim.banks[0][0x8000:])
    assert bytes(svc.session.sync.image) != r.image
    svc.run_blocking(C.ReadRom(work_bank=0, refresh=True))
    assert bytes(svc.session.sync.image) == r.image


def test_read_rom_refuses_when_the_bank_will_not_select(svc, cal):
    sim = _connected(svc, cal)
    svc.device.rw_bank = lambda: 3
    f = svc.submit(C.ReadRom(work_bank=0)).failure
    assert f.message == "asked for working bank 0 but the Ostrich reports another; nothing done"
    assert sim.rw == 0


def test_write_rom_and_bank_commands(svc, cal):
    sim = _connected(svc, cal)
    img = bytearray(sim.mem[0x8000:])
    img[0x7000] ^= 0xFF
    sim.rw = 1
    svc.run_blocking(C.WriteRom(bytes(img), 0))
    assert bytes(sim.banks[0][0x8000:]) == bytes(img) and bytes(sim.banks[1][0x8000:]) == b"\xFF" * 0x8000
    assert svc.run_blocking(C.GetBanks()) == C.BankState(0, 0)
    assert svc.run_blocking(C.GetBanks(rw=False)) == C.BankState(0, None)
    svc.run_blocking(C.CopyBank(0, 1))
    assert svc.run_blocking(C.ReadBank(1)).image == svc.run_blocking(C.ReadBank(0)).image
    svc.run_blocking(C.WriteBank(2, bytes(img)))
    svc.run_blocking(C.SetEmulationBank(2))
    assert sim.emu == 2 and svc.run_blocking(C.GetBanks(rw=False)).emulation == 2


def test_check_banks_gives_a_verdict_per_bank_and_reports_read_errors_apart(svc, cal):
    sim = _connected(svc, cal)
    svc.run_blocking(C.CopyBank(0, 1))
    ref = bytes(sim.banks[0][0x8000:])
    real = svc.device.read_bank

    def read_bank(n):
        if n == 3:
            raise ost.OstrichError("flaky")
        return real(n)
    svc.device.read_bank = read_bank
    v = svc.run_blocking(C.CheckBanks((1, 2, 3), ref, len(cal_bytes(cal))))
    assert v.verdicts == {1: None, 2: "it's blank", 3: None} and v.errors == {3: "flaky"}


def test_trace_commands(svc, cal):
    sim = _connected(svc, cal)
    svc.run_blocking(C.TraceStart(0x8000, 0x80FF))
    assert sim.trace is not None
    sim.hits += [0x8010] * 16
    assert svc.run_blocking(C.TracePoll()).hits == (0x8010,) * 16
    svc.run_blocking(C.TraceStop())
    assert sim.trace is None


def test_scan_ports_passes_its_arguments(svc, monkeypatch):
    seen = []
    monkeypatch.setattr(ost, "scan_ports", lambda last, ser, skip: seen.append((last, ser, skip)) or [("/dev/ttyX", "20.09")])
    r = svc.run_blocking(C.ScanPorts("a", "b", ("c",)))
    assert seen == [("a", "b", ["c"])] and r.found == (("/dev/ttyX", "20.09"),)


def test_hardware_check_runs_on_its_own_simulated_link(svc, cal):
    seen = []
    r = svc.run_blocking(C.HardwareCheck(ost.SimulatedOstrich(ost.demo_image(cal)), cal, seen.append, "simulated"))
    assert r.report.ok and seen and not svc.connected


def test_onerom_connect_and_commit(svc, cal, monkeypatch):
    import tsmec.onerom as O
    tool = FakeTool(ost.demo_image(cal))
    monkeypatch.setattr(O, "find_tool", lambda: "onerom")
    monkeypatch.setattr(O.OneRom, "_subprocess", staticmethod(tool))
    info = svc.run_blocking(C.ConnectOneRom()).info
    assert info.name == "One ROM" and not info.has_banks and not info.can_trace and not info.uncommitted
    svc.run_blocking(C.Bind(0))
    t = cal.by_name["MPSHFT"]
    with cal.edit("e"):
        cal.set_raw(t, 0, t.data[0].value + 1)
    svc.run_blocking(C.Push(cal_bytes(cal), imagesync.layout_probes(cal)))
    assert svc.info().uncommitted
    img = svc.run_blocking(C.ReadRom()).image
    assert svc.run_blocking(C.OneRomCommit(img)) == C.Committed(True)
    assert tool.flash == bytes(tool.image) == img and not svc.info().uncommitted
    assert svc.run_blocking(C.Disconnect()).was_open


def test_for_device_wraps_an_open_device():
    dev = ost.Ostrich(ost.SimulatedOstrich())
    svc = HardwareService.for_device(dev)
    assert svc.device is dev and svc.run_blocking(C.GetBanks()) == C.BankState(0, 0)


# ----- slice 1 is inline: no threads in the service, and nothing starts one by default -----
_SLICE2_FILES = {"queue.py", "worker.py", "threaded.py"}      # the threaded machinery (S7 slice 2), wired in only behind the flag (slice 4a)


def test_the_inline_hw_modules_start_no_threads():
    import tsmec.hw
    from pathlib import Path
    for f in Path(tsmec.hw.__file__).parent.glob("*.py"):
        if f.name in _SLICE2_FILES:
            continue
        text = f.read_text(encoding="utf-8")
        assert "threading" not in text and "QThread" not in text and "QTimer" not in text, f.name
    before = threading.active_count()
    s = HardwareService()
    s.submit(C.Connect())
    assert threading.active_count() == before
    s.deleteLater()


# ----- the window and its dialogs go through the service -----
def test_gui_code_does_not_call_the_device_directly():
    import re
    from pathlib import Path

    import tsmec.app
    calls = re.compile(r"\.(read_rom|write_rom|set_rw_bank|rw_bank|read_bank|write_bank|copy_bank|emulation_bank|"
                       r"set_emulation_bank|start_trace|stop_trace|trace_hits|detect|commit)\(")
    app = Path(tsmec.app.__file__).parent
    for name in ("main.py", "panels.py", "hwdialogs.py"):
        hits = [ln for ln in (app / name).read_text(encoding="utf-8").splitlines() if calls.search(ln)]
        assert not hits, (name, hits)


def test_banks_dialog_takes_a_service_or_an_open_device(cal):
    from tsmec.app.panels import BanksDialog
    dev = ost.Ostrich(ost.SimulatedOstrich(ost.demo_image(cal)))
    by_device = BanksDialog(None, dev)
    svc = HardwareService.for_device(dev)
    by_service = BanksDialog(None, svc)
    assert by_device.state.text() == by_service.state.text() == "car runs bank 0, edits go to bank 0"
    assert by_service.hw is svc and by_device.hw.device is dev


def test_bind_selects_the_working_bank_before_reading_the_image(svc, cal, monkeypatch):
    """Review of S7 slice 1: edits always go to the working bank, so Bind must call set_rw_bank(work_bank)."""
    _connected(svc, cal)
    calls = []
    dev = svc.device
    real = dev.set_rw_bank
    monkeypatch.setattr(dev, "set_rw_bank", lambda n: (calls.append(n), real(n))[1])
    svc.run_blocking(C.Bind(1))
    assert calls == [1]
