"""Characterisation tests for the behaviours the S7 slice 1 and 2 mutation runs left uncovered (issue #33).

Synthetic tune (`tests/synth.py` through the `synth_lf` fixture), `SimulatedOstrich`, and the fakes in
`tests/hwfakes.py` / `tests/test_onerom.py`. No hardware, no private fixtures, no sleeps; the two tests that wait on
an event loop carry a loose failure backstop that only fires if the code under test regresses.
No source change: each test names the mutant it was written to kill.
"""
import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import test_hw_characterisation as HC  # noqa: E402
import test_hw_threaded as HT  # noqa: E402
from hwfakes import FakeRunner  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402
from test_hw_queue import drain, make, push  # noqa: E402

from tsmec import ostrich as ost  # noqa: E402
from tsmec.build import checksum  # noqa: E402
from tsmec.cal.binimage import cal_bytes  # noqa: E402
from tsmec.hw import commands as C  # noqa: E402
from tsmec.hw.service import Ticket  # noqa: E402
from tsmec.hw.session import DeviceSession  # noqa: E402
from tsmec.hw.threaded import ThreadedExecutor  # noqa: E402
from tsmec.onerom import OneRom  # noqa: E402

window, sim_win, connected = HC.window, HC.sim_win, HC.connected      # the GUI fixtures
rig, cal = HT.rig, HT.cal                                              # the threaded-executor fixtures

IMG = bytes(range(256)) * 128
WAIT = 60


@pytest.fixture
def elog(monkeypatch):
    """The event log entries made from now on, as (kind, text). Nothing is written to the reports folder."""
    from tsmec.app import eventlog
    log = []
    monkeypatch.setattr(eventlog, "add", lambda kind, text: log.append((kind, text)))
    return log


def _onerom_session(img, **kw):
    runner = FakeRunner(img, **kw)
    dev = OneRom("onerom", run=runner)
    dev.detect()
    sess = DeviceSession()
    sess.device = dev
    return sess, dev, runner


# ----- _select_working_bank: a One ROM skips the R/W bank select -----
def test_a_one_rom_write_and_read_skip_the_rw_bank_select():
    """Mutant: drop the `has_banks` early return. A One ROM's `rw_bank()` is always 0, so asking for working
    bank 3 would then fail with "reports another"; nothing may be selected on a board that has no banks."""
    sess, dev, runner = _onerom_session(bytes(0x8000))
    assert isinstance(sess.execute(C.WriteRom(IMG[:0x8000], 3)), C.Done)
    assert bytes(runner.tool.image) == IMG[:0x8000]
    assert sess.execute(C.ReadRom(work_bank=3)).image == IMG[:0x8000]


# ----- onerom_commit: the re-detect after the commit -----
def test_the_one_rom_commit_scans_again_before_reading_back_and_reports_the_new_firmware():
    """Mutant: drop `dev.detect()` after the commit. The fake board restarts after `program` and answers `peek`
    only after a new `scan`, so the read-back fails without it; `version` also shows the re-detect happened."""
    sess, dev, runner = _onerom_session(bytes(0x8000), restarts=True)
    assert dev.version.endswith("v0.8.0")
    out = sess.execute(C.OneRomCommit(IMG[:0x8000]))
    assert out == C.Committed(True)
    assert dev.version.endswith("v0.9.0")
    assert runner.names == ["scan", "program", "scan", "peek"]
    assert runner.tool.flash == IMG[:0x8000] and not dev.uncommitted


def test_the_one_rom_commit_reports_a_failed_read_back_not_a_clean_commit(monkeypatch):
    """Mutant: `Committed(...)` always True. The board comes back serving different bytes than were saved."""
    sess, dev, runner = _onerom_session(bytes(0x8000), restarts=True)
    real = type(runner.tool).__call__

    def lossy(self, argv, timeout):
        rc, out = real(self, argv, timeout)
        if "program" in argv:
            self.image[0x10] ^= 0xFF
        return rc, out
    monkeypatch.setattr(type(runner.tool), "__call__", lossy)
    assert sess.execute(C.OneRomCommit(IMG[:0x8000])) == C.Committed(False)


# ----- check_banks / _bank_refused -----
def _firmware_differs(w, sim, bank):
    """Make `bank` a valid-checksum image of a different firmware build than the working bank."""
    w.ostrich_dev.copy_bank(0, bank)
    cal_len = len(cal_bytes(w.tune.cal))
    other = bytearray(sim.banks[bank][0x8000:])
    other[cal_len + 100] ^= 0xFF
    sim.banks[bank][0x8000:] = checksum.fix(bytes(other), checksum.MPTUNE_FIX)


def test_check_banks_judges_each_bank_against_the_working_banks_firmware(elog, connected):
    """Mutant: `ref` (or the cal length) not passed to `CheckBanks`. The verdict then cannot see a different build."""
    w, sim, _shown = connected
    _firmware_differs(w, sim, 1)
    bad = w.check_banks()
    assert bad[1] is not None and "different firmware build" in bad[1]
    assert bad[2] == "it's blank"


def test_a_bank_refusal_rechecks_against_the_working_banks_firmware(elog, connected):
    """Mutant: `_bank_refused` re-checks without `ref`. Bank 2 was blank at connect; it is then rewritten with
    another build: the A/B swap must still be refused, and say why."""
    w, sim, shown = connected
    assert w._bank_bad[2] == "it's blank"
    _firmware_differs(w, sim, 2)
    w.ostrich_ab()
    assert sim.emu == 0 and not w.on_b
    assert "different firmware build" in w._bank_bad[2]
    assert any(k == "alarm" and "A/B swap NOT done: bank 2 can't run" in t for k, t in elog)
    assert any("different firmware build" in x for x in HC._boxes(shown, "critical"))


def test_a_bank_that_cannot_be_read_is_logged_as_a_fault_and_does_not_block_switching(elog, connected, monkeypatch):
    """Mutant: the fault line for a bank read error removed, or the verdict set to a problem. Unknown (None) keeps
    switching allowed; the log says the bank could not be read."""
    w, _sim, _shown = connected
    real = ost.Ostrich.read_bank

    def read_bank(self, n):
        if n == 1:
            raise ost.OstrichError("no reply")
        return real(self, n)
    monkeypatch.setattr(ost.Ostrich, "read_bank", read_bank)
    bad = w.check_banks()
    assert bad[1] is None and bad[2] == "it's blank"
    assert ("fault", "Couldn't read Ostrich bank 1 to check it: no reply") in elog


def test_a_failed_recheck_keeps_the_earlier_verdict_and_the_swap_stays_refused(elog, connected, monkeypatch):
    """Mutant: a read error in `_bank_refused` overwrites the verdict with None. Bank 2 was blank; if it cannot be
    re-read the car must not be switched onto it."""
    w, sim, _shown = connected
    assert w._bank_bad[2] == "it's blank"

    def read_bank(self, n):
        raise ost.OstrichError("no reply")
    monkeypatch.setattr(ost.Ostrich, "read_bank", read_bank)
    w.ostrich_ab()
    assert sim.emu == 0 and not w.on_b and w._bank_bad[2] == "it's blank"
    assert any(k == "alarm" and "A/B swap NOT done: bank 2 can't run (it's blank)" in t for k, t in elog)


def test_a_recheck_that_raises_keeps_the_earlier_verdict_too(elog, connected, monkeypatch):
    """Mutant: the `except Exception` around the re-check removed (the error would escape the menu action)."""
    w, sim, _shown = connected

    real = w.hw.run_blocking

    def boom(cmd, *a, **k):
        if isinstance(cmd, C.CheckBanks):
            raise RuntimeError("worker gone")
        return real(cmd, *a, **k)
    monkeypatch.setattr(w.hw, "run_blocking", boom)
    w.ostrich_ab()
    assert sim.emu == 0 and not w.on_b and w._bank_bad[2] == "it's blank"


# ----- _ostrich_failed, disconnect, _trace_failed -----
def test_a_failed_call_logs_a_fault_and_a_disconnect_and_releases_the_sleep_blocker(elog, connected):
    """Mutants: the 'fault' entry, the 'disconnected' entry, `AWAKE.release("ostrich")` removed."""
    from tsmec.app.keepawake import AWAKE
    w, sim, _shown = connected
    assert "ostrich" in AWAKE.reasons
    w.live_act.trigger()                     # ticket 37: arm live updates for this connection
    sim.write = lambda data: (_ for _ in ()).throw(OSError("cable pulled"))
    HC._edit(w)
    w.tune._changed("MPSHFT")
    assert w.ostrich_dev is None
    assert any(k == "fault" and t.startswith("Ostrich error: ") and "cable pulled" in t for k, t in elog)
    assert ("connect", "Ostrich disconnected") in elog
    assert "ostrich" not in AWAKE.reasons


def test_a_plain_disconnect_logs_it_and_releases_the_sleep_blocker(elog, connected):
    from tsmec.app.keepawake import AWAKE
    w, _sim, _shown = connected
    assert "ostrich" in AWAKE.reasons
    elog.clear()
    w.ostrich_disconnect()
    assert elog == [("connect", "Ostrich disconnected")]
    assert "ostrich" not in AWAKE.reasons


def test_a_trace_failure_stops_the_poll_timer_itself_before_disconnecting(elog, connected, monkeypatch):
    """Mutant: `_trace_failed` without its own `trace_timer.stop()`. `ostrich_disconnect` also stops the timer, so
    with the disconnect in place nothing shows it; this isolates `_trace_failed` from it."""
    w, _sim, _shown = connected
    w.trace_act.setChecked(True)
    w.ostrich_trace(True)
    assert w.trace_timer.isActive()
    seen = []
    monkeypatch.setattr(w, "_ostrich_failed", lambda f: seen.append(f))
    w._trace_failed("lost")
    assert seen == ["lost"] and not w.trace_timer.isActive() and not w.trace_act.isChecked()


# ----- CommandQueue: pushes and bank reads of different sessions never merge -----
def test_pushes_of_different_sessions_are_not_merged():
    """Mutant (`q-merge-ignores-session`): the session check dropped from the merge target."""
    q, _ = make()
    q.submit("a", push(1), 1, 1)
    sub = q.submit("b", push(2), 2, 1)
    assert not sub.merged
    assert [(e.session, e.tickets) for e in drain(q)] == [(1, ["a"]), (2, ["b"])]


def test_get_banks_of_different_sessions_are_not_merged():
    q, _ = make()
    q.submit("a", C.GetBanks(), 1)
    assert not q.submit("b", C.GetBanks(), 2).merged
    assert [e.tickets for e in drain(q)] == [["a"], ["b"]]


# ----- ThreadedExecutor.wait and shutdown -----
def _backstop(ex, ticket, fired, ms=30_000):
    """Loose failure backstop (only fires if the code under test regresses): ends the wait and marks the ticket,
    so a regression fails an assertion instead of hanging the suite."""
    def fire():
        fired.append(1)
        ticket.done = True
        for loop in list(ex._loops):
            loop.quit()
    t = QTimer()
    t.setSingleShot(True)
    t.timeout.connect(fire)
    t.start(ms)
    return t


def test_wait_fails_the_ticket_as_closed_when_the_worker_thread_is_gone(rig):
    """Mutant: the worker-gone half of the guard in `ThreadedExecutor.wait` removed. The worker is stopped
    directly, not through the executor, so `_closed` is still False."""
    rig.connect()
    assert rig.ex.worker.shutdown(30_000) is True and not rig.ex.worker.isRunning()
    assert rig.ex._closed is False
    t, fired = Ticket(997, C.GetBanks()), []
    guard = _backstop(rig.ex, t, fired)
    rig.ex.wait(t)
    guard.stop()
    assert not fired and t.failure is not None and t.failure.kind == "Closed"


def test_wait_fails_the_ticket_as_closed_when_no_worker_was_ever_started():
    ex = ThreadedExecutor()
    t = Ticket(996, C.GetBanks())
    ex.wait(t)
    assert t.failure is not None and t.failure.kind == "Closed"
    ex.deleteLater()


def test_shutdown_quits_a_nested_wait_loop(rig):
    """Mutant: `shutdown()` without the `loop.quit()` loop. A nested wait is spinning (the worker is stuck in a
    held read); a shutdown from inside it, which times out, must end the wait rather than leave it spinning."""
    from tsmec.hw import worker as W
    port = rig.connect()
    port.hold()
    rig.svc.submit(C.ReadRom())
    assert port.reached.wait(WAIT)
    t, fired = Ticket(995, C.GetBanks()), []
    guard = _backstop(rig.ex, t, fired)
    results = []
    QTimer.singleShot(0, lambda: results.append(rig.ex.shutdown(0)))      # runs inside the nested loop
    rig.ex.wait(t)
    guard.stop()
    assert results == [False]                                               # the join timed out: worker parked
    assert not fired and t.failure is not None and t.failure.kind == "Closed"
    port.release()
    rig.ex.worker.wait(WAIT * 1000)
    assert W.reap_orphans() == 0
