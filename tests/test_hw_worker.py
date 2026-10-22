"""The hardware worker (S7 slice 2): one thread owns the device, runs the queue, reports by signals.

Fakes only (tests/hwfakes.py): no serial device, no `onerom` process, no private fixtures. Nothing sleeps and
nothing asserts on elapsed time; every wait is an Event or a signal with a long failure backstop.
"""
import itertools
import threading

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402

from hwfakes import FakePort, FakeRunner  # noqa: E402
from hwqt import Collector, run_zero_timers  # noqa: E402

from tsmec import onerom as O  # noqa: E402
from tsmec import ostrich as ost  # noqa: E402
from tsmec.cal.binimage import cal_bytes  # noqa: E402
from tsmec.cal.parser import CalFile  # noqa: E402
from tsmec.hw import commands as C  # noqa: E402
from tsmec.hw import imagesync  # noqa: E402
from tsmec.hw import queue as Q  # noqa: E402
from tsmec.hw import worker as W  # noqa: E402
from tsmec.hw.service import Ticket  # noqa: E402
from tsmec.hw.session import DeviceSession  # noqa: E402
from tsmec.hw.worker import HardwareWorker  # noqa: E402

WAIT = 60       # seconds, failure backstop for Event waits


@pytest.fixture
def cal(synth_lf):
    return CalFile.load(synth_lf)


class Rig:
    """A started worker, a collector on this (GUI) thread, and a simulated Ostrich behind a `FakePort`."""

    def __init__(self, cal, monkeypatch):
        self.cal = cal
        self.image = ost.demo_image(cal)
        self.probes = imagesync.layout_probes(cal)
        self.ports: list[FakePort] = []
        monkeypatch.setattr(ost, "SimulatedOstrich", self._make_port)
        monkeypatch.setattr(ost, "RETRY_PAUSE", 0.0)
        self.worker = HardwareWorker()
        self.col = Collector(self.worker)
        self._ids = itertools.count(1)
        self.worker.start()

    def _make_port(self, image=None, version=(20, 9)):
        p = FakePort(image, version)
        self.ports.append(p)
        return p

    @property
    def port(self) -> FakePort:
        return self.ports[-1]

    def submit(self, cmd, session=1, gen=1) -> Ticket:
        t = Ticket(next(self._ids), cmd)
        self.worker.submit(t, cmd, session, gen)
        return t

    def connect(self, session=1, gen=1) -> FakePort:
        """Connect to the simulator and bind; returns once both have been reported."""
        a = self.submit(C.Connect("", self.image), session, gen)
        b = self.submit(C.Bind(0), session, gen)
        self.col.wait_resolved(a, b)
        assert a.failure is None and b.failure is None, (a.failure, b.failure)
        return self.port

    def push_cmd(self, snapshot: bytes | None = None, manual=False) -> C.Push:
        return C.Push(snapshot if snapshot is not None else cal_bytes(self.cal), self.probes, manual)

    def free_offsets(self, n: int) -> list[int]:
        """`n` offsets into the cal that are not layout probes, so editing them is a legal tune change."""
        covered = {p.offset + i for p in self.probes for i in range(p.size)}
        return [o for o in range(0, len(cal_bytes(self.cal)), 17) if o not in covered][:n]

    def snapshot(self, offset: int) -> bytes:
        s = bytearray(cal_bytes(self.cal))
        s[offset] ^= 0xFF
        return bytes(s)

    def close(self):
        for p in self.ports:
            p.release()
        ok = self.worker.shutdown(30_000)
        assert ok and not self.worker.isRunning(), "the worker did not stop"
        assert W.reap_orphans() == 0


@pytest.fixture
def rig(cal, monkeypatch):
    r = Rig(cal, monkeypatch)
    yield r
    r.close()


# ----- ordering, results, threads -----
def test_commands_run_in_order_on_the_worker_thread_and_results_arrive_on_the_gui_thread(rig):
    me = threading.get_ident()
    ts = [rig.submit(C.Connect("", rig.image), gen=1), rig.submit(C.Bind(0)),
          rig.submit(rig.push_cmd(rig.snapshot(rig.free_offsets(1)[0]))), rig.submit(C.GetBanks())]
    rig.col.wait_resolved(*ts)
    assert [t.id for t in rig.col.resolved()] == [t.id for t in ts]            # strictly FIFO
    assert [t.failure for t in ts] == [None] * 4
    assert [type(t.result) for t in ts] == [C.Connected, C.Bound, C.Pushed, C.BankState]
    assert ts[2].result.sent >= 1 and ts[2].result.image == bytes(rig.port.mem[0x8000:])
    assert all(t.done and t.failure is None for t in ts)
    # every device call was on the worker thread, none on this one; every slot ran on this one
    assert rig.port.thread_ids == {rig.worker.thread_ident} and me not in rig.port.thread_ids
    assert rig.col.threads == {me}


def test_busy_and_idle_are_reported_around_each_command(rig):
    t = rig.submit(C.Connect("", rig.image))
    rig.col.wait_kind("idle")
    assert rig.col.kinds("busy") == [("busy", True, "Connect", True), ("busy", False, "", False)]
    assert t.done and rig.col.events[-1] == ("idle",)


# ----- coalescing end to end -----
def test_five_queued_pushes_become_one_push_of_the_last_snapshot_and_every_ticket_gets_its_result(rig):
    port = rig.connect()
    offs = rig.free_offsets(5)
    rig.port.hold()
    gate = rig.submit(C.GetBanks(rw=False))             # one read: the worker is inside it
    assert port.reached.wait(WAIT)
    before = len(port.frames)
    pushes = [rig.submit(rig.push_cmd(rig.snapshot(o))) for o in offs]
    assert len(rig.worker.queue) == 1                   # coalesced while the worker was busy
    port.release()
    rig.col.wait_resolved(gate, *pushes)
    # the device saw exactly what a single push of snapshot 5 sends, and none of snapshots 1 to 4
    ref = FakePort(rig.image)
    sync = imagesync.ImageSync(ost.Ostrich(ref))
    n = len(ref.frames)
    sync.push(rig.snapshot(offs[4]), rig.probes)
    assert port.frames[before:] == ref.frames[n:] and len(port.frames) > before
    for o in offs[:4]:
        assert port.mem[0x8000 + o] == rig.image[o]
    assert port.mem[0x8000 + offs[4]] == rig.image[offs[4]] ^ 0xFF
    assert all(t.failure is None and t.result is pushes[0].result for t in pushes)
    assert pushes[0].result.sent >= 1


def test_a_push_submitted_while_a_push_runs_queues_behind_it_and_both_report(rig):
    port = rig.connect()
    offs = rig.free_offsets(2)
    port.hold()
    first = rig.submit(rig.push_cmd(rig.snapshot(offs[0])))
    assert port.reached.wait(WAIT)                      # inside the first push (its ack read)
    second = rig.submit(rig.push_cmd(rig.snapshot(offs[1])))
    assert len(rig.worker.queue) == 1 and rig.worker.inflight() is first.cmd
    port.release()
    rig.col.wait_resolved(first, second)
    assert first.result is not second.result and second.failure is None


# ----- errors and the S6 / S12 text -----
def test_a_failed_full_write_reaches_the_gui_with_the_drivers_exact_text(rig):
    port = rig.connect()
    img = bytearray(rig.image)
    img[0x7000] ^= 0xFF
    expected = FakePort(rig.image)
    sess = DeviceSession()
    sess.device = ost.Ostrich(expected)
    expected.fail_writes_after(3)               # bank select (2 writes), block 1; then the cable goes
    with pytest.raises(ost.RomWriteError) as direct:
        sess.execute(C.WriteRom(bytes(img), 0))
    port.fail_writes_after(3)
    t = rig.submit(C.WriteRom(bytes(img), 0))
    rig.col.wait_kind("lost")
    f = t.failure
    assert f.message == str(direct.value)
    assert (f.kind, f.mixed, f.fatal) == ("RomWriteError", True, True) and "code 53" in f.message
    assert [e[0] for e in rig.col.events if e[0] in ("fail", "lost")] == ["fail", "lost"]
    lost = rig.col.kinds("lost")[0]
    assert lost[1] == 1 and lost[2] == f
    assert port.closed and not rig.worker.device_session.device     # closed by the worker before it reported


def test_a_failed_push_is_never_healed_by_later_work(rig, cal, monkeypatch):
    monkeypatch.setattr(ost, "SMALL_MAX", 4)
    port = rig.connect()
    with cal.edit("many"):
        for t in cal.tables:
            for i in range(len(t.data)):
                if t.kind.value in ("curve", "wcurve") and i in (0, len(t.data) - 1):
                    continue
                if t.data[i].size == 1 and t.data[i].value < 0xF0:
                    cal.set_raw(t, i, t.data[i].value + 5)
    queue_len_when_reported = {}
    rig.worker.failed.connect(lambda t: queue_len_when_reported.setdefault(t.id, len(rig.worker.queue)),
                              Qt.ConnectionType.DirectConnection)     # runs on the worker thread, at emit time
    port.hold()
    gate = rig.submit(C.GetBanks(rw=False))
    assert port.reached.wait(WAIT)
    bad = rig.submit(rig.push_cmd())
    later_read = rig.submit(C.ReadRom())                # a barrier, so the next push cannot merge into `bad`
    later_push = rig.submit(rig.push_cmd(rig.snapshot(rig.free_offsets(1)[0])))
    assert len(rig.worker.queue) == 3
    port.fail_writes_after(2)                           # one 'W' and its read-back, then the cable goes
    port.release()
    rig.col.wait_kind("lost")
    rig.col.wait_resolved(gate, bad, later_read, later_push)
    assert gate.failure is None
    assert (bad.failure.kind, bad.failure.mixed) == ("PushError", True) and "code 53" in bad.failure.message
    for t in (later_read, later_push):
        assert (t.failure.kind, t.failure.fatal) == ("Cancelled", False) and t.result is None
    writes_at_failure = len(port.frames)
    rig.col.wait_until(lambda ev: ev[-1] == ("idle",))
    assert len(port.frames) == writes_at_failure                # nothing ran after the failure
    assert [t.id for t in rig.col.resolved()][-3:] == [bad.id, later_read.id, later_push.id]
    assert queue_len_when_reported[bad.id] == 0         # emptied before the failure was announced


def test_an_argument_error_fails_that_command_only_and_the_session_goes_on(rig):
    port = rig.connect()
    bad = rig.submit(C.ReadBank(99))
    good = rig.submit(C.GetBanks())
    rig.col.wait_resolved(bad, good)
    assert (bad.failure.kind, bad.failure.fatal) == ("ValueError", False) and good.failure is None
    assert not rig.col.kinds("lost") and not port.closed and rig.worker.session_id == 1


def test_an_unknown_command_fails_without_ending_the_session(rig):
    rig.connect()
    t = rig.submit(object())
    rig.col.wait_resolved(t)
    assert t.failure.kind == "TypeError" and not t.failure.fatal
    assert not rig.col.kinds("lost") and rig.worker.session_id == 1


def test_a_bug_in_the_loop_fails_the_ticket_instead_of_hanging_it(rig, monkeypatch):
    real = rig.worker.execute
    calls = []

    def boom(entry):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("bug")
        return real(entry)
    monkeypatch.setattr(rig.worker, "execute", boom)
    a = rig.submit(C.Connect("", rig.image))
    b = rig.submit(C.GetBanks())
    rig.col.wait_resolved(a, b)
    assert a.failure.kind == "InternalError" and b.failure is not None and calls == [1, 1]
    c = rig.submit(C.Connect("", rig.image))
    rig.col.wait_resolved(c)
    assert c.failure is None                            # the loop survived


# ----- a pulled cable does not block the GUI -----
def test_the_gui_loop_runs_while_the_worker_is_stuck_and_the_pull_ends_the_session(rig):
    port = rig.connect()
    port.hold()
    t = rig.submit(C.ReadRom())
    assert port.reached.wait(WAIT)
    assert run_zero_timers(2000) == 2000                # the GUI thread kept going with the worker blocked
    assert not t.done and not rig.col.kinds("lost") and rig.worker.inflight() is t.cmd
    assert rig.col.kinds("busy")[-1] == ("busy", True, "ReadRom", True)
    port.pull()
    rig.col.wait_until(lambda ev: any(e[0] == "lost" for e in ev) and ev[-1] == ("idle",))
    assert t.failure.kind == "OstrichError" and "timeout" in t.failure.message
    assert port.closed and rig.col.kinds("busy")[-1] == ("busy", False, "", False)
    assert rig.col.events[-1] == ("idle",)


def test_a_pull_drops_work_queued_for_that_session_but_a_newer_connect_survives(rig):
    port = rig.connect()
    port.hold()
    t = rig.submit(C.ReadRom())
    assert port.reached.wait(WAIT)
    queued = rig.submit(C.WriteRom(rig.image, 0))
    again = rig.submit(C.Connect("", rig.image), session=2)
    port.pull()
    rig.col.wait_resolved(t, queued, again)
    assert t.failure.fatal and queued.failure.kind == "Cancelled" and again.failure is None
    assert rig.worker.session_id == 2 and len(rig.ports) == 2


# ----- abort (the hook is optional: S7 slice 3 adds Ostrich.abort) -----
def test_abort_calls_the_devices_hook_and_the_op_ends_by_failing(rig):
    port = rig.connect()
    rig.worker.device_session.device.abort = port.cancel_read
    port.hold()
    t = rig.submit(C.ReadRom())
    assert port.reached.wait(WAIT)
    assert rig.worker.abort() is True
    rig.col.wait_kind("lost")
    assert port.cancel_calls == 1 and t.failure.kind == "OstrichError" and "timeout" in t.failure.message
    assert port.closed and rig.col.kinds("lost")[0][1] == 1


def test_abort_that_did_not_stop_the_op_still_abandons_the_session(rig):
    port = rig.connect()
    calls = []
    rig.worker.device_session.device.abort = lambda: calls.append(1)        # a hook that cancels nothing
    port.hold()
    t = rig.submit(C.ReadRom())
    assert port.reached.wait(WAIT)
    assert rig.worker.abort() is True
    port.release()
    rig.col.wait_kind("lost")
    assert t.failure is None and calls == [1]           # the read finished and its result is delivered
    lost = rig.col.kinds("lost")[0]
    assert lost[2].kind == "OperationCancelled" and port.closed and rig.worker.session_id is None


def test_abort_does_nothing_when_idle_without_a_hook_or_during_an_uncancellable_op(rig):
    port = rig.connect()
    calls = []
    assert rig.worker.abort() is False                  # idle: a stray cancel would poison the next read
    rig.worker.device_session.device.abort = None       # a fake with no abort() (the real drivers have one since slice 3)
    port.hold()
    t = rig.submit(C.GetBanks(rw=False))
    assert port.reached.wait(WAIT)
    assert rig.worker.abort() is False                  # in flight, but the device has no abort()
    port.release()
    rig.col.wait_resolved(t)
    rig.worker.device_session.device.abort = lambda: calls.append(1)
    assert rig.worker.abort() is False                  # idle again
    port.hold()
    p = rig.submit(rig.push_cmd(rig.snapshot(rig.free_offsets(1)[0])))
    assert port.reached.wait(WAIT)
    assert rig.worker.abort() is False                  # a live push is an atomic unit
    port.release()
    rig.col.wait_resolved(p)
    assert calls == [] and p.failure is None and rig.worker.session_id == 1 and not port.closed


# ----- abort through the real drivers (S7 slice 3: Ostrich.abort / OneRom.abort, no hand-attached hook) -----
def test_abort_stops_a_rom_write_for_good_and_the_failure_says_mixed(rig):
    port = rig.connect()
    port.hold(after_reads=2)                # the bank switch ack and check, then the first block's ack
    t = rig.submit(C.WriteRom(rig.image, 0))
    assert port.reached.wait(WAIT)
    sent = len(port.frames)
    assert rig.worker.abort() is True
    rig.col.wait_kind("lost")
    f = t.failure
    assert f.kind == "OperationCancelled" and f.mixed and f.fatal and "stopped partway" in f.message
    lost = rig.col.kinds("lost")[0]
    assert lost[2].mixed and lost[2].kind == "OperationCancelled"       # the session's end carries it too
    assert len(port.frames) == sent and port.cancel_calls == 1 and port.closed


def test_abort_of_a_read_is_not_mixed_and_nothing_is_retried(rig):
    port = rig.connect()
    port.hold()
    t = rig.submit(C.ReadRom())
    assert port.reached.wait(WAIT)
    assert rig.worker.abort() is True
    rig.col.wait_kind("lost")
    assert t.failure.kind == "OperationCancelled" and not t.failure.mixed and port.closed


def test_abort_returns_false_when_the_driver_had_nothing_to_cancel(rig):
    rig.connect()
    rig.worker.device_session.device.abort = lambda: False      # the driver's answer when its op is not cancellable
    rig.port.hold()
    t = rig.submit(C.GetBanks(rw=False))
    assert rig.port.reached.wait(WAIT)
    assert rig.worker.abort() is False
    rig.port.release()
    rig.col.wait_resolved(t)
    assert t.failure is None and rig.worker.session_id == 1 and not rig.port.closed      # the session was not abandoned


def test_abort_kills_a_onerom_command_through_the_real_driver_hook(onerom_rig):
    rig, runner = onerom_rig                # FakeRunner has no cancel argument: the op ends when released
    runner.hold("peek")
    t = rig.submit(C.ReadRom())
    assert runner.reached.wait(WAIT)
    assert rig.worker.abort() is True
    runner.release()
    rig.col.wait_kind("lost")
    assert t.failure.kind == "OperationCancelled" and not t.failure.mixed and rig.worker.session_id is None


def test_the_real_onerom_driver_also_refuses_to_cancel_the_flash_commit(onerom_rig):
    rig, runner = onerom_rig
    dev = rig.worker.device_session.device          # no hand-attached abort: the real OneRom.abort
    img = rig.image
    runner.hold("program")
    t = rig.submit(C.OneRomCommit(img))
    assert runner.reached.wait(WAIT)
    assert rig.worker.abort() is False and dev.abort() is False and runner.kill_calls == 0
    runner.release()
    rig.col.wait_resolved(t)
    assert t.result == C.Committed(True) and not rig.col.kinds("lost")


# ----- priority -----
def test_an_emulation_bank_switch_jumps_ahead_of_queued_bulk_work_but_not_the_op_in_flight(rig):
    port = rig.connect()
    port.hold()
    inflight = rig.submit(C.GetBanks(rw=False))
    assert port.reached.wait(WAIT)
    bulk = rig.submit(C.WriteBank(2, rig.image))
    panic = rig.submit(C.SetEmulationBank(1))
    port.release()
    rig.col.wait_resolved(inflight, bulk, panic)
    assert [t.id for t in rig.col.resolved()][-3:] == [inflight.id, panic.id, bulk.id]
    assert port.emu == 1


# ----- One ROM -----
@pytest.fixture
def onerom_rig(rig, cal, monkeypatch):
    runner = FakeRunner(rig.image)
    real = O.OneRom
    monkeypatch.setattr(O, "OneRom", lambda: real("onerom", run=runner))
    a = rig.submit(C.ConnectOneRom())
    b = rig.submit(C.Bind(0))
    rig.col.wait_resolved(a, b)
    assert a.failure is None and b.failure is None
    return rig, runner


def test_a_killed_onerom_command_ends_the_session_and_removes_the_temp_dir(onerom_rig):
    rig, runner = onerom_rig
    dev = rig.worker.device_session.device
    dev.abort = runner.kill
    tmp = dev._tmp
    runner.hold("peek")
    t = rig.submit(C.ReadRom())
    assert runner.reached.wait(WAIT)
    assert rig.worker.abort() is True
    rig.col.wait_kind("lost")
    assert runner.kill_calls == 1 and t.failure.kind == "OneRomError" and not tmp.exists()


def test_the_onerom_flash_commit_ignores_abort_and_completes(onerom_rig):
    rig, runner = onerom_rig
    dev = rig.worker.device_session.device
    dev.abort = runner.kill
    img = rig.image
    runner.hold("program")
    t = rig.submit(C.OneRomCommit(img))
    assert runner.reached.wait(WAIT)
    assert rig.worker.abort() is False and runner.kill_calls == 0
    runner.release()
    rig.col.wait_resolved(t)
    assert t.result == C.Committed(True) and runner.tool.flash == img and not rig.col.kinds("lost")


def test_uncommitted_travels_on_disconnected(onerom_rig):
    rig, runner = onerom_rig
    p = rig.submit(rig.push_cmd(rig.snapshot(rig.free_offsets(1)[0])))
    rig.col.wait_resolved(p)                 # a Disconnect submitted now would supersede the queued push
    d = rig.submit(C.Disconnect())
    rig.col.wait_resolved(d)
    assert p.failure is None and d.result == C.Disconnected("One ROM", True, True)
    assert rig.worker.session_id is None


# ----- sessions -----
def test_a_second_connect_releases_the_first_link_and_old_session_commands_are_refused(rig):
    first = rig.connect()
    again = rig.submit(C.Connect("", rig.image), session=2)
    rig.col.wait_resolved(again)
    assert first.closed and again.failure is None and rig.worker.session_id == 2
    late = rig.submit(C.GetBanks(), session=1)               # a handler of the dead session answering late
    assert late.done and late.failure.kind == "Superseded"
    assert rig.col.kinds("fail")[-1][1] is late


def test_a_failed_connect_ends_nothing_that_was_live_and_sends_no_link_lost(rig, monkeypatch):
    monkeypatch.setattr(ost.Ostrich, "detect", lambda self: (_ for _ in ()).throw(ost.OstrichError("silent")))
    t = rig.submit(C.Connect("", rig.image))
    rig.col.wait_resolved(t)
    assert t.failure.message == "silent" and not rig.col.kinds("lost") and rig.worker.session_id is None
    assert rig.port.closed                                    # the driver closes its own device on a failed detect


# ----- refusals -----
def test_a_refused_command_fails_its_ticket_at_once_with_the_reason():
    w = HardwareWorker(cap=1)               # never started: nothing takes from the queue
    col = Collector(w)
    a, b = Ticket(1, C.ReadRom()), Ticket(2, C.ReadRom())
    assert w.submit(a, a.cmd, 1).accepted
    sub = w.submit(b, b.cmd, 1)
    assert (sub.accepted, sub.reason) == (False, Q.FULL)
    assert b.done and (b.failure.kind, b.failure.fatal) == ("Busy", False) and not a.done
    assert col.resolved() == [b]
    assert w.shutdown(1000) is True
    assert a.failure.kind == "Cancelled" and col.resolved() == [b, a]


# ----- shutdown -----
def test_shutdown_lets_the_op_in_flight_finish_cancels_the_rest_and_closes_the_device(rig):
    port = rig.connect()
    port.hold()
    running = rig.submit(C.ReadRom())
    assert port.reached.wait(WAIT)
    queued = rig.submit(C.WriteRom(rig.image, 0))
    writes_before = len(port.frames)
    closed = threading.Event()
    real_close = rig.worker.queue.close

    def close_then_signal():
        real_close()
        closed.set()
    rig.worker.queue.close = close_then_signal
    # the read may only end after shutdown has closed the queue, or the queued write could start first
    threading.Thread(target=lambda: (closed.wait(WAIT), port.release()), daemon=True).start()
    assert rig.worker.shutdown(30_000) is True
    assert not rig.worker.isRunning() and port.closed and W._ORPHANS == []
    assert running.failure is None and queued.failure.kind == "Cancelled"
    assert len(port.frames) <= writes_before + 8            # the rest of the read; the queued write never ran
    assert not any(w[:2] == b"ZW" for w in port.frames)
    late = rig.submit(C.GetBanks())
    assert late.failure.kind == "Closed"


def test_a_shutdown_that_times_out_parks_the_worker_and_it_is_joined_once_released(rig):
    port = rig.connect()
    port.hold()
    t = rig.submit(C.ReadRom())
    assert port.reached.wait(WAIT)
    assert rig.worker.shutdown(0) is False              # the op cannot finish: the join gives up
    assert rig.worker in W._ORPHANS and W.reap_orphans() == 1 and rig.worker.isRunning()
    port.release()
    assert rig.worker.wait(30_000)
    assert W.reap_orphans() == 0 and port.closed
    rig.col.wait_resolved(t)
    assert t.failure is None


def test_shutdown_of_an_idle_or_never_started_worker_is_immediate_and_closes_the_device(rig):
    rig.connect()
    assert rig.worker.shutdown(30_000) is True and rig.port.closed
    w = HardwareWorker()
    w.device_session.device = ost.Ostrich(FakePort(rig.image))
    dev = w.device_session.device
    closed = []
    dev.close = lambda: closed.append(1)
    assert w.shutdown(1000) is True and closed == [1]


def test_shutdown_from_the_worker_thread_is_refused(rig):
    rig.connect()
    errors, seen = [], threading.Event()
    real = rig.worker.execute

    def inside(entry):
        try:
            rig.worker.shutdown(10)
        except RuntimeError as e:
            errors.append(str(e))
        seen.set()
        real(entry)
    rig.worker.execute = inside
    try:
        t = rig.submit(C.GetBanks())
        assert seen.wait(WAIT)
        rig.col.wait_resolved(t)
    finally:
        rig.worker.execute = real
    assert "wait for itself" in errors[0] and t.failure is None
