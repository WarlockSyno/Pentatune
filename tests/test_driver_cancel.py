"""Driver cancel seams (S7 slice 3): `Ostrich.abort()`, `OneRom.abort()`, `OperationCancelled`, the cancellable
`proc.run_tool`, and the rule that the One ROM flash commit is never cancellable.

No hardware, no real serial device, no `onerom` binary, no private fixtures. pyserial's software `loop://` port
stands in for a real one (what it does is OBSERVED here; what `serialposix` and `serialwin32` do is read from
their source and INFERRED, see docs/design/s7-hardware-worker.md section 8.7). Nothing sleeps and nothing asserts
on elapsed time: every wait is an Event with a long failure backstop. Child processes are `sys.executable`
programs that block on an Event nobody sets, so only a kill can end them.
"""
import subprocess
import sys
import threading

import pytest
from hwfakes import FakePort
from serial.urlhandler import protocol_loop

from tsmec import onerom as O
from tsmec import ostrich as ost
from tsmec import proc
from tsmec.hw import commands as C
from tsmec.hw import imagesync
from tsmec.hw.session import DeviceSession

BACKSTOP = 60
BLOCKED_CHILD = [sys.executable, "-c", "import threading; threading.Event().wait()"]
IMAGE = bytes(range(256)) * 128         # 32K, synthetic


def _in_thread(fn):
    """Run `fn` on a daemon thread; returns (thread, out) where out collects the result or the BaseException."""
    out = []

    def run():
        try:
            out.append(fn())
        except BaseException as e:      # the point is to see OperationCancelled
            out.append(e)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, out


# ------------------------------------------------------------------ the exception
def test_operation_cancelled_is_not_an_exception_so_retry_blocks_cannot_catch_it():
    e = ost.OperationCancelled("x", mixed=True)
    assert isinstance(e, BaseException) and not isinstance(e, Exception) and e.mixed and str(e) == "x"
    assert ost.OperationCancelled().mixed is False


def test_hwfailure_carries_mixed_from_a_cancel_that_followed_a_write():
    plain = C.HwFailure.from_exception(ost.OperationCancelled())
    mixed = C.HwFailure.from_exception(ost.OperationCancelled("m", mixed=True))
    assert (plain.kind, plain.mixed, plain.fatal) == ("OperationCancelled", False, True)
    assert (mixed.kind, mixed.mixed, mixed.fatal) == ("OperationCancelled", True, True)


# ------------------------------------------------------------------ Ostrich.abort on pyserial's loop://
class SpyLoop(protocol_loop.Serial):
    """`loop://` that says when a read is about to block and can run a hook after a read returned."""

    def __init__(self):
        super().__init__("loop://", timeout=None)       # no timeout: only a cancel ends a blocked read
        self.entering = threading.Event()
        self.after_read = None

    def read(self, size=1):
        self.entering.set()
        data = super().read(size)
        if self.after_read:
            self.after_read()
        return data


def test_abort_from_another_thread_ends_a_blocked_read_without_closing_the_port():
    ser = SpyLoop()
    dev = ost.Ostrich(ser)
    t, out = _in_thread(dev.detect)         # 'VV' echoes back, the third byte never comes: blocked in read(3)
    assert ser.entering.wait(BACKSTOP)
    assert dev.abort() is True
    t.join(BACKSTOP)
    alive = t.is_alive()
    if alive:                               # failure path: do not leave a thread blocked forever
        ser.write(b"x")
        t.join(BACKSTOP)
    assert not alive and isinstance(out[0], ost.OperationCancelled)
    assert ser.is_open                      # the aborting thread never closes the port; the owner does
    ser.close()


def test_a_cancel_that_arrives_after_the_read_returned_is_drained_so_the_next_read_is_not_short():
    ser = SpyLoop()
    dev = ost.Ostrich(ser)
    ser.after_read = dev.abort              # the read already has its byte when the cancel lands: a stray marker
    with pytest.raises(ost.OperationCancelled):
        dev.rw_bank()
    ser.after_read = None
    assert ser.in_waiting == 0              # drained: no leftover echo and no leftover cancel marker
    ser.write(b"ab")
    assert ser.read(2) == b"ab"             # not b"" (trap (a) of the design, section 2.7)
    ser.close()


def test_without_a_cancel_nothing_is_drained_and_the_port_is_left_alone():
    ser = SpyLoop()
    dev = ost.Ostrich(ser)
    ser.write(b"zz")                        # data the operation must not eat or flush on a normal exit
    assert dev.rw_bank() == ord("z")        # the 'B' request echoed behind 'zz': the first byte read is 'z'
    assert ser.in_waiting == 5              # 'z' + the 4 echoed request bytes minus the one read = 5 left
    ser.close()


def test_abort_when_idle_is_a_no_op_and_leaves_no_marker_behind():
    ser = SpyLoop()
    dev = ost.Ostrich(ser)
    assert dev.abort() is False
    ser.write(b"ab")
    assert ser.read(2) == b"ab"             # a stray cancel_read would have made this b""
    ser.close()


def test_abort_on_a_closed_port_is_a_safe_no_op():
    ser = SpyLoop()
    dev = ost.Ostrich(ser)
    dev.close()
    assert dev.abort() is False
    assert not ser.is_open


def test_abort_inside_an_operation_with_no_call_in_progress_latches_and_the_next_call_raises():
    ser = SpyLoop()
    dev = ost.Ostrich(ser)
    with dev.op():
        assert dev.abort() is True          # between two driver calls: nothing to interrupt, the latch holds
        with pytest.raises(ost.OperationCancelled):
            dev.rw_bank()
    ser.write(b"ab")
    assert ser.read(2) == b"ab"             # no cancel_read was sent: nothing left behind
    assert dev.rw_bank() == ord("B")        # the latch ended with the operation
    ser.close()


# ------------------------------------------------------------------ Ostrich cancel semantics on a fake port
class AbortingPort(FakePort):
    """A `FakePort` that aborts its Ostrich from inside the Nth `write` (after the frame was sent)."""

    def __init__(self, image=None, abort_at=None):
        super().__init__(image)
        self.dev = None
        self.abort_at = abort_at
        self.resets = 0

    def write(self, data):
        super().write(data)
        if self.abort_at is not None and len(self.frames) == self.abort_at:
            self.dev.abort()

    def reset_input_buffer(self):
        self.resets += 1
        super().reset_input_buffer()


def _dev(abort_at=None, image=IMAGE):
    port = AbortingPort(image, abort_at)
    dev = ost.Ostrich(port)
    port.dev = dev
    return dev, port


@pytest.mark.parametrize("at, note", [(1, ost._FIRST_BLOCK_NOTE), (3, ost._MIXED_NOTE)])
def test_a_cancel_during_a_rom_write_is_not_retried_and_says_the_ostrich_may_be_mixed(at, note):
    dev, port = _dev(abort_at=at)
    with pytest.raises(ost.OperationCancelled) as ei:
        dev.write_rom(IMAGE)
    e = ei.value
    assert e.mixed and note in str(e) and f"block {at} of 8" in str(e) and "stopped partway" in str(e)
    assert len(port.frames) == at           # the retry (a second frame for the same block) did not happen
    assert port.resets == 0                 # and the retry's buffer flush did not run


def test_the_message_after_a_cancelled_write_is_the_s6_text_of_a_failed_retry():
    dev, _ = _dev(abort_at=2)
    with pytest.raises(ost.OperationCancelled) as ei:
        dev.write_rom(IMAGE)
    assert ost._MIXED_NOTE in str(ei.value)             # the same sentence RomWriteError ends with


def test_a_cancel_while_waiting_for_the_ack_of_a_block_stops_the_write_and_nothing_follows():
    port = FakePort(IMAGE)
    dev = ost.Ostrich(port)
    port.hold()                             # the first read, the first block's ack, blocks
    t, out = _in_thread(lambda: dev.write_rom(IMAGE))
    assert port.reached.wait(BACKSTOP)
    sent = len(port.frames)
    assert dev.abort() is True
    t.join(BACKSTOP)
    port.release()
    assert not t.is_alive() and isinstance(out[0], ost.OperationCancelled) and out[0].mixed
    assert port.cancel_calls == 1 and len(port.frames) == sent == 1
    assert port._cancel_pending is False    # the stray marker a fake port keeps was drained too


def test_a_cancel_after_a_small_chunk_ack_is_mixed_when_verify_is_interrupted():
    dev, port = _dev()
    original = dev._ack

    def ack_then_cancel(what):
        original(what)
        dev.abort()                         # the bytes were ACKed; the following verify is abandoned

    dev._ack = ack_then_cancel
    with pytest.raises(ost.OperationCancelled) as ei:
        dev.write(0x8000, b"x", verify=True)
    assert ei.value.mixed


def test_an_ordinary_short_read_still_retries_the_block_once(monkeypatch):
    class DropFirstAck(ost.SimulatedOstrich):
        dropped = False

        def read(self, n):
            if n == 1 and not self.dropped:
                self.dropped = True
                return b""                  # a timeout on the first ack
            return super().read(n)

    monkeypatch.setattr(ost, "RETRY_PAUSE", 0.0)
    port = DropFirstAck(IMAGE)
    dev = ost.Ostrich(port)
    dev.write_rom(IMAGE, verify=False)
    assert port.writes == 9                 # 8 blocks plus the one resent


def test_a_cancelled_bank_write_does_not_try_to_restore_the_rw_bank():
    dev, port = _dev()
    port.abort_at = None
    port.hold(after_reads=3)                # rw_bank, the bank switch ack, the bank check, then the first block's ack
    t, out = _in_thread(lambda: dev.write_bank(2, IMAGE))
    assert port.reached.wait(BACKSTOP)
    sent = len(port.frames)
    assert dev.abort() is True
    t.join(BACKSTOP)
    port.release()
    assert not t.is_alive() and isinstance(out[0], ost.OperationCancelled)
    assert out[0].mixed and "stopped partway" in str(out[0])
    assert len(port.frames) == sent         # no `B R <old bank>` put-back after the cancel


def test_a_cancelled_push_after_a_chunk_is_acked_says_mixed_and_counts_what_went_out():
    image = bytearray(b"\xAA" * 0x8000)
    want = bytearray(image)
    want[0] ^= 0xFF
    want[0x4000] ^= 0xFF                    # two runs, two chunks
    dev, port = _dev(abort_at=3, image=bytes(image))    # frames: W chunk 1, its read-back, W chunk 2
    counted = []
    with pytest.raises(ost.OperationCancelled) as ei:
        imagesync.push_runs(dev, image, bytes(want), counted.append)
    assert ei.value.mixed and "checksum is probably bad" in str(ei.value) and counted == [1]
    assert image[0] == want[0] and image[0x4000] != want[0x4000]    # the belief is only updated for what was ACKed
    assert len(port.frames) == 3
    assert C.HwFailure.from_exception(ei.value).mixed


def test_a_cancel_before_any_chunk_was_acked_is_a_plain_cancel_not_mixed():
    image = bytearray(b"\xAA" * 0x8000)
    want = bytearray(image)
    want[0] ^= 0xFF
    dev, _ = _dev(abort_at=1, image=bytes(image))
    with pytest.raises(ost.OperationCancelled) as ei:
        imagesync.push_runs(dev, image, bytes(want), lambda n: None)
    assert not ei.value.mixed


def test_a_cancel_while_verifying_a_finished_write_is_mixed_and_says_not_verified():
    # Issue #32 changed this: it used to pin `not mixed`. Every block was written but the read-back that would
    # show a block that did not take was cut short, so the ROM is unverified: reported as may-be-mixed.
    dev, port = _dev(abort_at=9, image=IMAGE)           # 8 block frames, the 9th is the first read-back request
    with pytest.raises(ost.OperationCancelled) as ei:
        dev.write_rom(IMAGE)
    assert ei.value.mixed and "stopped partway" not in str(ei.value)
    assert "was not verified" in str(ei.value) and "all 8 blocks were written" in str(ei.value)
    assert C.HwFailure.from_exception(ei.value).mixed


# ------------------------------------------------------------------ DeviceSession scopes each command
class ScopeSpy:
    def __init__(self):
        self.log = []
        self.has_banks = True

    def op(self):
        spy = self

        class Scope:
            def __enter__(self):
                spy.log.append("enter")

            def __exit__(self, *a):
                spy.log.append("exit")
        return Scope()

    def emulation_bank(self):
        self.log.append("call")
        return 3

    def stop_trace(self):
        self.log.append("stop_trace")

    def close(self):
        self.log.append("close")


def test_each_cancellable_command_runs_inside_one_operation_scope_of_the_device():
    s = DeviceSession()
    s.device = ScopeSpy()
    assert s.execute(C.GetBanks(rw=False)).emulation == 3
    assert s.device.log == ["enter", "call", "exit"]


def test_a_device_with_no_scope_still_works_and_link_control_never_gets_one():
    s = DeviceSession()
    s.device = object()
    with pytest.raises(AttributeError):
        s.execute(C.GetBanks(rw=False))                 # reached the handler (no op() to call is fine)
    spy = ScopeSpy()
    s.device = spy
    s.execute(C.Disconnect())                           # link control: no scope
    assert spy.log == ["stop_trace", "close"]


# ------------------------------------------------------------------ OneRom
class CancelAwareRunner:
    """A One ROM runner that takes the `cancel` token like the default one: a held cancellable command ends
    when the token is cancelled (as a killed child does), a held `program` only when the test releases it."""

    def __init__(self, image=IMAGE):
        from test_onerom import FakeTool
        self.tool = FakeTool(image)
        self.calls = []                     # (command, token or None)
        self.reached = threading.Event()
        self.gate = threading.Event()
        self.hold_cmd = None

    def hold(self, name):
        self.reached.clear()
        self.gate.clear()
        self.hold_cmd = name

    def __call__(self, argv, timeout, cancel=None):
        name = next(a for a in argv[1:] if a in ("scan", "peek", "poke", "program"))
        self.calls.append((name, cancel))
        if name == self.hold_cmd:
            self.hold_cmd = None
            self.reached.set()
            if cancel is not None:
                cancel.event.wait(BACKSTOP)
                if cancel.cancelled:
                    return -15, "terminated"
            else:
                self.gate.wait(BACKSTOP)
        return self.tool(argv, timeout)


@pytest.fixture
def onerom():
    r = CancelAwareRunner()
    dev = O.OneRom("onerom", run=r)
    dev.detect()
    yield dev, r
    dev.close()


def test_abort_kills_a_peek_and_the_op_raises_cancelled_not_mixed(onerom):
    dev, r = onerom
    r.hold("peek")
    t, out = _in_thread(lambda: dev.read(0x8000, 16))
    assert r.reached.wait(BACKSTOP)
    assert dev.abort() is True
    t.join(BACKSTOP)
    assert not t.is_alive() and isinstance(out[0], ost.OperationCancelled) and not out[0].mixed
    assert r.calls[-1][1].cancelled


def test_abort_during_a_poke_says_the_live_image_may_be_mixed(onerom):
    dev, r = onerom
    r.hold("poke")
    t, out = _in_thread(lambda: dev.write(0x8000, b"\x01\x02"))
    assert r.reached.wait(BACKSTOP)
    assert dev.abort() is True
    t.join(BACKSTOP)
    assert isinstance(out[0], ost.OperationCancelled) and out[0].mixed
    assert "mix of old and new bytes" in str(out[0])
    assert C.HwFailure.from_exception(out[0]).mixed


def test_the_flash_commit_cannot_be_aborted_and_never_gets_a_token(onerom):
    dev, r = onerom
    r.hold("program")
    t, out = _in_thread(lambda: dev.commit(IMAGE))
    assert r.reached.wait(BACKSTOP)
    assert dev.abort() is False             # nothing cancellable is running
    r.gate.set()
    t.join(BACKSTOP)
    assert out == [None] and dev.uncommitted is False and r.tool.flash == IMAGE
    program = [tok for name, tok in r.calls if name == "program"]
    assert program == [None]                # the commit's child was started with no way to kill it
    assert all(tok is not None for name, tok in r.calls if name != "program")


def test_an_abort_scope_around_a_commit_still_cannot_kill_the_flash_command(onerom):
    dev, r = onerom
    r.hold("program")
    with dev.op():                          # even an enclosing operation: the program command has no token
        t, out = _in_thread(lambda: dev.commit(IMAGE))
        assert r.reached.wait(BACKSTOP)
        dev.abort()
        r.gate.set()
        t.join(BACKSTOP)
    assert out == [None] and r.tool.flash == IMAGE


def test_the_program_command_is_always_in_the_uncancellable_set():
    assert "program" in O._FLASH_COMMANDS


def test_the_default_runner_gives_the_commit_no_token_and_the_others_one(monkeypatch):
    from test_onerom import SCAN
    seen = []

    def fake_run(argv, **kw):
        seen.append((argv[1:], kw.get("cancel")))
        return subprocess.CompletedProcess(argv, 0, SCAN if "scan" in argv else "ok", "")

    monkeypatch.setattr(proc, "run_tool", fake_run)
    dev = O.OneRom("onerom")                # no injected runner: the real `_subprocess`
    dev.detect()
    dev.commit(IMAGE)
    dev.close()
    assert [type(c).__name__ for a, c in seen if "scan" in a] == ["CancelToken"]
    assert [c for a, c in seen if "program" in a] == [None]


def test_the_default_runner_really_kills_the_child_on_abort(monkeypatch):
    real = proc.run_tool
    tokens = []
    got = threading.Event()

    def blocked(argv, **kw):
        tokens.append(kw["cancel"])
        got.set()
        return real(BLOCKED_CHILD, **kw)    # the real Popen path, with a child only a kill can end

    monkeypatch.setattr(proc, "run_tool", blocked)
    dev = O.OneRom("onerom")
    t, out = _in_thread(dev.detect)
    assert got.wait(BACKSTOP) and tokens[0].attached.wait(BACKSTOP)
    assert dev.abort() is True
    t.join(BACKSTOP)
    if t.is_alive():
        tokens[0].process.kill()
        t.join(BACKSTOP)
    assert not t.is_alive() and isinstance(out[0], ost.OperationCancelled)
    assert tokens[0].process.returncode is not None
    dev.close()


def test_abort_when_idle_is_a_no_op_and_the_next_command_runs(onerom):
    dev, r = onerom
    assert dev.abort() is False
    assert dev.read(0x8000, 4) == IMAGE[:4]


def test_abort_between_two_commands_stops_the_next_one_before_it_starts(onerom):
    dev, r = onerom
    n = len(r.calls)
    with dev.op():
        assert dev.abort() is True
        with pytest.raises(ost.OperationCancelled):
            dev.read(0x8000, 4)
    assert len(r.calls) == n                # the child was never started
    assert dev.read(0x8000, 4) == IMAGE[:4]


def test_a_runner_without_a_cancel_argument_is_called_the_old_way():
    from test_onerom import FakeTool
    tool = FakeTool(IMAGE)
    dev = O.OneRom("onerom", run=tool)      # two-argument callable, as every existing test uses
    dev.detect()
    assert dev.read(0x8000, 4) == IMAGE[:4]
    dev.close()


def test_a_cancel_after_a_small_chunk_went_out_but_before_its_ack_is_mixed():
    """Review of S7 slice 3: the chunk is on the wire and may already be applied, so the cancel must say mixed."""
    port = FakePort(IMAGE)
    dev = ost.Ostrich(port)
    port.hold()                             # the first read is the chunk's ACK
    t, out = _in_thread(lambda: dev.write(0x8000, b"x", verify=True))
    assert port.reached.wait(BACKSTOP)
    assert len(port.frames) == 1            # the request was sent
    assert dev.abort() is True
    t.join(BACKSTOP)
    port.release()
    assert not t.is_alive() and isinstance(out[0], ost.OperationCancelled) and out[0].mixed
