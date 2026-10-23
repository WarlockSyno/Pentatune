"""`ThreadedExecutor` behind `HardwareService` (S7 slice 2): the threaded carrier works, and only the flagged window selects it."""
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from hwfakes import FakePort  # noqa: E402
from hwqt import Collector, run_zero_timers  # noqa: E402

from tsmec import ostrich as ost  # noqa: E402
from tsmec.cal.binimage import cal_bytes  # noqa: E402
from tsmec.cal.parser import CalFile  # noqa: E402
from tsmec.hw import commands as C  # noqa: E402
from tsmec.hw import imagesync  # noqa: E402
from tsmec.hw.service import HardwareService, HwError, InlineExecutor  # noqa: E402
from tsmec.hw.threaded import ThreadedExecutor  # noqa: E402

WAIT = 60


@pytest.fixture
def cal(synth_lf):
    return CalFile.load(synth_lf)


class Rig:
    def __init__(self, cal, monkeypatch):
        self.cal, self.image = cal, ost.demo_image(cal)
        self.probes = imagesync.layout_probes(cal)
        self.ports = []
        monkeypatch.setattr(ost, "SimulatedOstrich", self._port)
        monkeypatch.setattr(ost, "RETRY_PAUSE", 0.0)
        self.ex = ThreadedExecutor()
        self.svc = HardwareService(executor=self.ex)
        self.col = Collector(SimpleNamespace(result=self.svc.result, failed=self.svc.failed, link_lost=self.ex.link_lost,
                                             busy_changed=self.ex.busy_changed, idle=self.ex.idle))

    def _port(self, image=None, version=(20, 9)):
        p = FakePort(image, version)
        self.ports.append(p)
        return p

    @property
    def port(self):
        return self.ports[-1]

    def connect(self):
        self.svc.run_blocking(C.Connect("", self.image))
        self.svc.run_blocking(C.Bind(0))
        return self.port

    def push(self, offset=None):
        snap = bytearray(cal_bytes(self.cal))
        if offset is not None:
            snap[offset] ^= 0xFF
        return C.Push(bytes(snap), self.probes)

    def free_offsets(self, n):
        covered = {p.offset + i for p in self.probes for i in range(p.size)}
        return [o for o in range(0, len(cal_bytes(self.cal)), 17) if o not in covered][:n]

    def close(self):
        for p in self.ports:
            p.release()
        assert self.svc.shutdown(30_000)


@pytest.fixture
def rig(cal, monkeypatch):
    r = Rig(cal, monkeypatch)
    yield r
    r.close()
    r.svc.deleteLater()
    r.ex.deleteLater()


# ----- only the flagged window selects it (S7 slice 4a) -----
def test_the_default_executor_is_inline_and_no_thread_exists_until_a_command_is_submitted():
    before = threading.active_count()
    svc = HardwareService()
    assert isinstance(svc.executor, InlineExecutor) and svc.shutdown() is True
    ex = ThreadedExecutor()
    s2 = HardwareService(executor=ex)
    assert ex.worker is None and threading.active_count() == before
    s2.deleteLater()
    ex.deleteLater()
    svc.deleteLater()


def test_only_main_selects_threaded_machinery_behind_the_flag():
    import tsmec
    root = Path(tsmec.__file__).parent
    main_py = root / "app" / "main.py"
    main = main_py.read_text(encoding="utf-8")
    assert "ThreadedExecutor" in main and "TSMEC_HW_THREADED" in main
    banned = ("ThreadedExecutor", "HardwareWorker", "hw.threaded", "hw.worker", "hw.queue", "TSMEC_HW")
    only_slice_4a_needs = ("ThreadedExecutor", "hw.threaded", "TSMEC_HW")      # all of it, in main.py only
    for f in root.rglob("*.py"):
        if "hw" in f.relative_to(root).parts[:1]:
            continue
        text = f.read_text(encoding="utf-8")
        for word in banned:
            if f == main_py and word in only_slice_4a_needs:
                continue
            assert word not in text, (f.relative_to(root), word)


# ----- through the service -----
def test_submit_returns_before_the_callback_and_the_callback_runs_on_the_gui_thread(rig):
    seen = []
    t = rig.svc.submit(C.Connect("", rig.image), on_result=lambda r: seen.append((type(r), threading.get_ident())))
    assert seen == [] and t.id == 1
    rig.col.wait_resolved(t)
    assert seen == [(C.Connected, threading.get_ident())] and rig.col.threads == {threading.get_ident()}
    assert rig.col.kinds("ok") == [("ok", t)]


def test_a_failure_goes_to_on_failure_and_the_failed_signal(rig):
    seen = []
    t = rig.svc.submit(C.Bind(0), on_result=lambda r: seen.append("wrong"), on_failure=lambda f: seen.append(f.message))
    rig.col.wait_resolved(t)
    assert seen == ["not connected"] and rig.col.kinds("fail") == [("fail", t)]


def test_run_blocking_waits_for_the_worker_and_raises_with_the_drivers_text(rig):
    assert isinstance(rig.svc.run_blocking(C.Connect("", rig.image)), C.Connected)
    rig.svc.run_blocking(C.Bind(0))
    rig.svc.session.device.read_bank = lambda n: (_ for _ in ()).throw(ost.OstrichError("bank unreadable"))
    with pytest.raises(HwError, match="bank unreadable") as e:
        rig.svc.run_blocking(C.ReadBank(1))
    assert e.value.failure.kind == "OstrichError"


def test_a_callback_may_submit_the_next_command(rig):
    got = []
    rig.svc.submit(C.Connect("", rig.image), on_result=lambda r: rig.svc.submit(C.GetBanks(), on_result=got.append))
    rig.col.wait_until(lambda ev: len(got) == 1 or any(e[0] == "fail" for e in ev))
    assert got == [C.BankState(0, 0)]


def test_a_burst_of_edits_while_the_worker_is_busy_sends_one_push_and_resolves_every_ticket(rig):
    port = rig.connect()
    offs = rig.free_offsets(50)
    port.hold()
    gate = rig.svc.submit(C.GetBanks(rw=False))
    assert port.reached.wait(WAIT)
    n = len(port.frames)
    pushes = [rig.svc.submit(rig.push(o)) for o in offs]
    assert len(rig.ex.worker.queue) == 1
    port.release()
    rig.col.wait_resolved(gate, *pushes)
    assert all(t.failure is None and t.result is pushes[0].result for t in pushes)
    assert [p for p in rig.col.resolved() if p in pushes] == pushes          # every waiter reported, in order
    assert port.mem[0x8000 + offs[-1]] == rig.image[offs[-1]] ^ 0xFF
    assert all(port.mem[0x8000 + o] == rig.image[o] for o in offs[:-1])
    assert len(port.frames) > n


def test_a_tune_load_supersedes_a_push_queued_for_the_old_tune(rig):
    port = rig.connect()
    port.hold()
    gate = rig.svc.submit(C.GetBanks(rw=False))
    assert port.reached.wait(WAIT)
    stale = rig.svc.submit(rig.push(rig.free_offsets(1)[0]))
    rebind = rig.svc.submit(C.Bind(0))
    port.release()
    rig.col.wait_resolved(gate, stale, rebind)
    assert stale.failure.kind == "Superseded" and rebind.failure is None and isinstance(rebind.result, C.Bound)


def test_a_new_connect_starts_a_new_session_and_a_bind_a_new_generation(rig):
    rig.connect()
    assert (rig.ex._current_session, rig.ex._bind_gen) == (1, 1)
    rig.svc.run_blocking(C.Connect("", rig.image))
    rig.svc.run_blocking(C.Bind(0))
    assert (rig.ex._current_session, rig.ex._bind_gen) == (2, 2) and rig.ports[0].closed


def test_link_lost_is_relayed_to_the_gui_thread(rig):
    port = rig.connect()
    port.hold()
    t = rig.svc.submit(C.ReadRom())
    assert port.reached.wait(WAIT)
    port.pull()
    rig.col.wait_kind("lost")
    rig.col.wait_resolved(t)
    lost = rig.col.kinds("lost")[0]
    assert lost[1] == 1 and lost[2] is t.failure and port.closed and rig.col.threads == {threading.get_ident()}


def test_after_shutdown_new_commands_fail_as_closed_without_a_thread(rig):
    rig.connect()
    assert rig.svc.shutdown(30_000) is True
    seen = []
    t = rig.svc.submit(C.GetBanks(), on_failure=lambda f: seen.append(f.kind))
    assert t.done and seen == ["Closed"] and not rig.ex.worker.isRunning()
    with pytest.raises(HwError, match="shutting down"):
        rig.svc.run_blocking(C.GetBanks())


def test_shutdown_does_not_deliver_results_still_in_flight_to_the_service(rig):
    port = rig.connect()
    port.hold()
    delivered = []
    t = rig.svc.submit(C.ReadRom(), on_result=delivered.append)
    assert port.reached.wait(WAIT)
    threading.Thread(target=port.release, daemon=True).start()
    assert rig.svc.shutdown(30_000) is True
    run_zero_timers(200)                            # let any queued signal arrive
    assert t.done and t.failure is None             # the worker finished the op
    assert delivered == [] and t not in rig.col.resolved()   # but the service was told nothing


def test_wait_gives_up_as_closed_once_a_stop_timed_out_under_it(rig):
    """A nested run_blocking that outlives a timed-out stop must fail as Closed, not spin until the op ends."""
    from tsmec.hw.service import Ticket
    port = rig.connect()
    port.hold()
    rig.svc.submit(C.ReadRom())
    assert port.reached.wait(WAIT)
    backstop = threading.Timer(5.0, port.release)   # only if the fix regresses: lets the read end, the assert fails
    backstop.daemon = True
    backstop.start()
    rig.ex._closed = True                           # what the stop sets before it joins
    t = Ticket(999, C.GetBanks())
    rig.ex.wait(t)                                  # the worker is still blocked in the read
    assert t.done and t.failure is not None and t.failure.kind == "Closed"
    backstop.cancel()
    port.release()


def test_a_callback_that_raises_does_not_leave_a_nested_loop_spinning(rig):
    rig.connect()
    seen = []
    real = rig.svc._finish

    def boom(ticket):
        seen.append(len(rig.ex._loops))
        raise RuntimeError("callback bug")

    rig.svc._finish = boom
    try:
        t = rig.svc.submit(C.GetBanks())
        rig.ex.wait(t)                              # returns once _resolved quit the loop, though _finish raised
    finally:
        rig.svc._finish = real
    assert seen
