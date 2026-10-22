"""Fakes for the hardware worker tests (S7 slice 2, design section 3.1). No hardware, no sleeps.

- `FakePort`: the simulated Ostrich with gates and fault injection. A test makes the next read block
  (`hold`), waits on `reached` until the worker is inside it, does what it wants, then `release()`s it, or
  `pull()`s the cable, or lets the worker call `cancel_read()`. Every call records the calling thread.
- `FakeRunner`: a One ROM runner (`OneRom(tool, run=...)`) that wraps `test_onerom.FakeTool`, can hold a
  command until released, and can be killed.

Every wait on a gate has a backstop (`BACKSTOP` seconds): a test that forgets to release it fails with short
reads instead of hanging the suite. Nothing here asserts on elapsed time.
"""
from __future__ import annotations

import threading

import serial

from tsmec.ostrich import SimulatedOstrich

BACKSTOP = 60.0


class FakePort(SimulatedOstrich):
    """A `SimulatedOstrich` whose reads can be held, cancelled and cut off, and whose calls are recorded."""

    def __init__(self, image: bytes | None = None, version: tuple[int, int] = (20, 9)):
        super().__init__(image, version)
        self.gate_read = threading.Event()
        self.gate_read.set()                    # open: reads do not block
        self.reached = threading.Event()        # set when a read enters a held gate
        self._holding = False
        self._skip = 0
        self._cancel_pending = False            # like pyserial's abort pipe: a stray cancel makes the next read short
        self._fail_after: int | None = None
        self.pulled = False
        self.closed = False
        self.cancel_calls = 0
        self.frames: list[bytes] = []
        self.reads = 0
        self.thread_ids: set[int] = set()

    # ----- test controls -----
    def hold(self, after_reads: int = 0) -> None:
        """The next read (after letting `after_reads` more through) blocks until `release`, `cancel_read` or `pull`."""
        self.reached.clear()
        self._skip = after_reads
        self._holding = True
        self.gate_read.clear()

    def release(self) -> None:
        self.gate_read.set()

    def pull(self) -> None:
        """The cable goes: a blocked read returns short, later reads are short and writes raise."""
        self.pulled = True
        self.gate_read.set()

    def fail_writes_after(self, n: int) -> None:
        """Let `n` more writes through, then every write raises `SerialException` (the cable went mid-op)."""
        self._fail_after = n

    # ----- the port interface the driver uses -----
    def _touch(self) -> None:
        self.thread_ids.add(threading.get_ident())

    def read(self, n: int) -> bytes:
        self._touch()
        self.reads += 1
        if self._cancel_pending:                # a cancel with nobody reading: the next read is short
            self._cancel_pending = False
            return b""
        if self._holding:
            if self._skip > 0:
                self._skip -= 1
            else:
                self._holding = False
                self.reached.set()
                self.gate_read.wait(BACKSTOP)
                if self._cancel_pending:
                    self._cancel_pending = False
                    return b""
        if self.pulled:
            return b""
        return super().read(n)

    def write(self, data: bytes) -> None:
        self._touch()
        if self.pulled:
            raise serial.SerialException("device disconnected (fake)")
        if self._fail_after is not None:
            if self._fail_after <= 0:
                raise serial.SerialException("write failed (fake)")
            self._fail_after -= 1
        self.frames.append(bytes(data))
        super().write(data)

    def reset_input_buffer(self) -> None:
        self._touch()
        super().reset_input_buffer()

    def cancel_read(self) -> None:
        """Called from another thread, like pyserial's. Ends a held read short; with no read waiting it is
        remembered and the next read is short (design trap (a), modelled here, measured on `loop://`)."""
        self.cancel_calls += 1
        self._cancel_pending = True
        self.gate_read.set()

    def close(self) -> None:
        self._touch()
        self.closed = True


class FakeRunner:
    """The `run` argument of `OneRom`: answers like `test_onerom.FakeTool`, records argv and threads, and can
    hold one command (`hold("peek")`) until `release()`. `kill()` ends a held command the way a killed child
    process ends: non-zero exit."""

    COMMANDS = ("scan", "peek", "poke", "program")

    def __init__(self, image: bytes, **kw):
        from test_onerom import FakeTool
        self.tool = FakeTool(image, **kw)
        self.gate = threading.Event()
        self.gate.set()
        self.reached = threading.Event()
        self._hold_cmd: str | None = None
        self.killed = False
        self.kill_calls = 0
        self.argv_log: list[list[str]] = []
        self.thread_ids: set[int] = set()

    @property
    def names(self) -> list[str]:
        """The onerom commands run so far, in order (`scan`, `peek`, ...), without the global options."""
        return [c[0] for c in self.tool.calls]

    def hold(self, command: str) -> None:
        self.reached.clear()
        self._hold_cmd = command
        self.gate.clear()

    def release(self) -> None:
        self.gate.set()

    def kill(self) -> None:
        self.kill_calls += 1
        self.killed = True
        self.gate.set()

    def __call__(self, argv, timeout):
        self.thread_ids.add(threading.get_ident())
        self.argv_log.append(list(argv))
        name = next((a for a in argv[1:] if a in self.COMMANDS), None)
        if self._hold_cmd is not None and name == self._hold_cmd:
            self._hold_cmd = None
            self.reached.set()
            self.gate.wait(BACKSTOP)
            if self.killed:
                self.killed = False
                return -9, "killed"
        return self.tool(argv, timeout)
