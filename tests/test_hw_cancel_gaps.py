"""Cancel-path gaps the S7 slice 3 review left open (issue #32). Fakes only: no hardware, no sleeps.

Each test names the review finding it pins. A cancel is injected from inside the fake port at a chosen
frame, on the calling thread, which is the same state a cross-thread `abort()` leaves behind (the latch set,
the blocked call interrupted).
"""
import pytest
import test_hw_worker
from hwfakes import FakePort

from tsmec import ostrich as ost

rig = test_hw_worker.rig            # the worker fixtures
cal = test_hw_worker.cal

IMG = bytes(range(256)) * 128           # 32K, eight 4K blocks


class CancelAt(FakePort):
    """A `FakePort` that calls `dev.abort()` while it receives the Nth frame whose first two bytes are `kind`."""

    def __init__(self, kind: bytes, nth: int, image=None):
        super().__init__(image)
        self.kind, self.nth, self.seen = kind, nth, 0
        self.dev = None
        self.corrupt_first_read = False

    def write(self, data: bytes) -> None:
        if data[:2] == self.kind:
            self.seen += 1
            if self.corrupt_first_read and self.seen == 1:
                self.mem[0x8000 + 5] ^= 0xFF           # block 0 reads back wrong: the verify wants a retry
            if self.seen == self.nth:
                assert self.dev.abort() is True
        super().write(data)


def _dev(kind: bytes, nth: int, corrupt=False) -> tuple[ost.Ostrich, CancelAt]:
    port = CancelAt(kind, nth)
    port.corrupt_first_read = corrupt
    dev = ost.Ostrich(port)
    port.dev = dev
    return dev, port


# ----- finding 3: a cancel in the verify reads after every block was written -----
@pytest.mark.parametrize("nth,corrupt", [(1, False), (4, False), (9, True)],
                         ids=["first-read-back", "middle-read-back", "second-check-after-a-retry"])
def test_a_cancel_while_verifying_a_finished_write_is_mixed_and_says_not_verified(nth, corrupt):
    dev, port = _dev(b"ZR", nth, corrupt)
    with pytest.raises(ost.OperationCancelled) as ei:
        dev.write_rom(IMG)
    e = ei.value
    assert e.mixed is True
    assert "not verified" in str(e) and "all 8 blocks were written" in str(e)
    assert "write the full BIN again" in str(e)
    assert sum(1 for f in port.frames if f[:2] == b"ZW") >= 8       # the write phase did finish


def test_a_cancel_during_the_write_phase_keeps_its_block_text():
    dev, _port = _dev(b"ZW", 3)
    with pytest.raises(ost.OperationCancelled) as ei:
        dev.write_rom(IMG)
    assert ei.value.mixed and "block 3 of 8" in str(ei.value) and "not verified" not in str(ei.value)


def test_a_cancel_during_a_verify_retry_write_is_still_the_block_text():
    dev, port = _dev(b"ZR", 1, corrupt=True)
    port.nth = 99
    orig = port.write

    def cancel_on_rewrite(data):
        if data[:2] == b"ZW" and sum(1 for f in port.frames if f[:2] == b"ZW") == 8:
            assert dev.abort() is True
        orig(data)
    port.write = cancel_on_rewrite
    with pytest.raises(ost.OperationCancelled) as ei:
        dev.write_rom(IMG)
    assert ei.value.mixed and "block 1 of 8" in str(ei.value) and "not verified" not in str(ei.value)


# ----- finding 4: no R/W bank restore after a cancel, and the text says so -----
def test_a_cancelled_bank_write_leaves_the_rw_bank_and_the_message_says_so():
    dev, port = _dev(b"ZW", 2)
    with pytest.raises(ost.OperationCancelled) as ei:
        dev.write_bank(3, IMG)
    e = ei.value
    assert port.rw == 3                                       # not put back to bank 0: that would be more traffic
    assert e.mixed and "block 2 of 8" in str(e)
    assert "R/W bank was not put back to bank 0" in str(e) and "reconnect" in str(e).lower()
    assert str(e).count("R/W bank was not put back") == 1     # nested bank scopes add the note once


def test_a_cancelled_copy_bank_names_the_bank_it_started_from_once():
    dev, port = _dev(b"ZW", 1)
    port.mem[:] = bytes(0x10000)
    with pytest.raises(ost.OperationCancelled) as ei:
        dev.copy_bank(0, 5)
    assert port.rw == 5 and str(ei.value).count("R/W bank was not put back") == 1
    assert "bank 0" in str(ei.value)


def test_a_failure_that_is_not_a_cancel_still_restores_the_rw_bank():
    port = CancelAt(b"never", 1)
    dev = ost.Ostrich(port)
    real = port.write

    def flaky(data):
        if data[:2] == b"ZW":
            raise OSError("cable")
        real(data)
    port.write = flaky
    with pytest.raises(ost.RomWriteError):
        dev.write_bank(3, IMG)
    assert port.rw == 0


# ----- finding 5: an abort that lands before the op scope exists is not lost -----
def _session_with(dev):
    from tsmec.hw.session import DeviceSession
    sess = DeviceSession()
    sess.device = dev
    return sess


def test_an_abort_before_the_op_scope_is_latched_and_the_op_starts_cancelled():
    from tsmec.hw import commands as C
    port = FakePort()

    class Gap(ost.Ostrich):
        def op(self):                           # the abort lands here: the command is in flight, no scope yet
            answers.append(sess.abort())
            return super().op()
    answers = []
    sess = _session_with(Gap(port))
    with pytest.raises(ost.OperationCancelled):
        sess.execute(C.ReadRom())
    assert answers[0] is True and port.frames == []       # nothing was sent: the op began cancelled
    assert sess.abort() is False                         # and the latch did not outlive the command


def test_a_latched_abort_does_not_leak_into_the_next_command():
    from tsmec.hw import commands as C
    port = FakePort()

    class Gap(ost.Ostrich):
        gap = True

        def op(self):
            if self.gap:
                sess.abort()
                self.gap = False
            return super().op()
    sess = _session_with(Gap(port))
    with pytest.raises(ost.OperationCancelled):
        sess.execute(C.ReadRom())
    assert isinstance(sess.execute(C.ReadRom(size=0x1000)), C.RomRead)      # the next one is clean


def test_the_worker_reports_true_and_ends_the_session_when_the_abort_beats_the_op_scope(rig):
    from tsmec.hw import commands as C
    rig.connect()
    dev = rig.worker.device_session.device
    real_op, answers = dev.op, []

    def gap():
        answers.append(rig.worker.abort())              # runs on the worker thread, between "in flight" and the scope
        return real_op()
    dev.op = gap
    t = rig.submit(C.ReadRom())
    rig.col.wait_kind("lost")
    assert answers[0] is True
    assert t.failure.kind == "OperationCancelled" and not t.failure.mixed
    assert rig.port.closed and rig.worker.session_id is None


# ----- finding 6: OneRom.abort() on a commit that a caller wrapped in op() -----
def _onerom(img):
    from hwfakes import FakeRunner

    from tsmec.onerom import OneRom
    runner = FakeRunner(img)
    dev = OneRom("onerom", run=runner)
    dev.detect()
    return dev, runner


def test_onerom_abort_returns_false_while_a_commit_inside_op_runs_and_the_commit_completes():
    import threading

    from hwfakes import BACKSTOP
    img = bytes(range(256)) * 128
    dev, runner = _onerom(img)
    runner.hold("program")
    done = []
    with dev.op():
        t = threading.Thread(target=lambda: done.append(dev.commit(img)), daemon=True)
        t.start()
        assert runner.reached.wait(BACKSTOP)
        assert dev.abort() is False                 # was True, and latched, with the commit running on untouched
        runner.release()
        t.join(BACKSTOP)
        assert not t.is_alive()
    assert runner.tool.flash == img and not dev.uncommitted and runner.kill_calls == 0
    assert dev.abort() is False                     # and no latch is left behind for the next command


def test_onerom_abort_before_the_commit_starts_cancels_it_before_any_flash_is_touched():
    img = bytes(range(256)) * 128
    dev, runner = _onerom(img)
    other = bytes(reversed(img))
    with dev.op():
        assert dev.abort() is True                  # an ordinary cancel of the op the commit was about to join
        with pytest.raises(ost.OperationCancelled) as ei:
            dev.commit(other)
    assert ei.value.mixed is False and runner.tool.flash == img and runner.names == ["scan"]


# ----- finding 7: pyserial's write-abort marker is not drained; the port is abandoned instead -----
def test_a_write_cancel_that_loses_the_race_leaves_pyserials_write_marker_so_an_aborted_port_is_never_reused():
    """pyserial's `cancel_write()` writes a byte to an abort pipe that only a later `write()` consumes (OBSERVED in
    serialposix.py: the select after os.write sees it and ends the loop). `Ostrich._drain` can clear the read
    marker through `read()` but has no public call for the write one, so a cancel that lands just after a write
    finished leaves it behind. This pins that: the driver leaves it, which is why `abort()` means the port is
    abandoned (the worker closes it; see the next test) and never handed to another operation."""
    class Marked(FakePort):
        write_marker = False

        def cancel_write(self):
            self.write_marker = True

        def write(self, data):
            super().write(data)                          # the write completed ...
            if data[:2] == b"ZR" and self.armed:
                self.armed = False
                assert self.dev.abort() is True          # ... and the cancel landed just after it
    port = Marked()
    port.armed = True
    dev = ost.Ostrich(port)
    port.dev = dev
    with pytest.raises(ost.OperationCancelled):
        dev.read_rom()
    assert port.write_marker is True                     # the read marker was drained, this one was not


def test_after_an_abort_the_worker_closes_the_port_and_the_next_connect_gets_a_fresh_one(rig):
    from tsmec.hw import commands as C
    first = rig.connect()
    first.cancel_write = lambda: None
    first.hold()
    t = rig.submit(C.ReadRom())
    assert first.reached.wait(test_hw_worker.WAIT)
    assert rig.worker.abort() is True
    rig.col.wait_kind("lost")
    assert t.failure.kind == "OperationCancelled" and first.closed
    assert rig.worker.device_session.device is None
    second = rig.connect(session=2, gen=2)
    assert second is not first and not second.closed
    r = rig.submit(C.ReadRom(), session=2, gen=2)
    rig.col.wait_resolved(r)
    assert r.failure is None
