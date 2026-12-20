"""Moates Ostrich 2.0 EPROM emulator: read/write the ROM and live-update a tune.

Protocol (Moates hardware protocols v19, and MPTune's own Ostrich routines):

- 921600 baud, 8-N-1. Every request ends in CS = sum of the request bytes & 0xFF.
- 'V''V' -> major, minor, 'O'. MPTune takes major >= 20 with 'O' as an Ostrich.
- 'Z''R' n MMSB MSB CS          -> n*256 bytes + CS     bulk read from MMSB:MSB:00
- 'Z''W' n MMSB MSB data CS     -> 'O'                  bulk write, n*256 bytes
- 'R' n MSB LSB CS              -> n bytes + CS         small read (n = 0 means 256)
- 'W' n MSB LSB data CS         -> 'O'                  small write
- Anything other than 'O' (usually '?') is a failure: bad checksum or command.

The 32K T-SMEC ROM sits at the top of the Ostrich's 64K window, so file
offset 0 of the BIN is emulator address 0x8000, the same as the ECU sees it.
MPTune reads and writes 4K blocks from page (65536 - size) / 256.

Live update works like MPTune's "auto update the Ostrich": after each edit,
only the changed bytes go over (one 'W' per run of changes), followed by the
checksum fix-up byte (0xFF50, where MPTune puts it), so the image stays valid for fault 53 at the next key-on.
Each write is read back and compared.
"""
from __future__ import annotations

import functools
import logging
import sys
import threading
import time
from contextlib import contextmanager

from .build import checksum
from .cal.parser import CalFile
from .platform import TSMEC_V19

log = logging.getLogger(__name__)

BAUD = 921600
ROM_SIZE = TSMEC_V19.need_window("rom").size   # the image the Ostrich serves is the ROM window (ticket 03)
ROM_BASE = 0x10000 - ROM_SIZE                  # the device's 64K window, ROM at the top, as MPTune pages it
BLOCK = 0x1000          # bulk transfer size, as MPTune uses
SMALL_MAX = 255         # largest 'W' / 'R' payload we send in one command
OK = ord("O")


class OstrichError(RuntimeError):
    pass


class VerifyError(OstrichError):
    """Read-back differs after one retry of the bad blocks. `mismatches` is [(address, wrote, read)],
    the first few; `blocks` the 4K block addresses that still differ."""

    def __init__(self, blocks: list[int], mismatches: list[tuple[int, int, int]], total: int):
        self.blocks, self.mismatches, self.total = blocks, mismatches, total
        first = ", ".join(f"{a:#06x} wrote {w:02X} read {r:02X}" for a, w, r in mismatches[:4])
        super().__init__(f"verify failed: {total} byte(s) differ in block(s) "
                         f"{', '.join(f'{b:#06x}' for b in blocks)} after a retry ({first})")


class PushError(OstrichError):
    """A live update stopped partway: the Ostrich may hold half the change and a bad checksum."""


_MIXED_NOTE = ("The Ostrich may hold a mix of old and new bytes and its checksum is probably bad: the car would "
               "set code 53 or run mixed code. Reconnect and write the full BIN again before key-on.")
_FIRST_BLOCK_NOTE = ("The first block failed, so the ROM may be untouched, but if any byte went out it is mixed. "
                     "Write the full BIN again before key-on to be sure.")
WRITE_TIMEOUT_MIN = 3.0       # seconds; a 4K block is ~45 ms at 921600 baud, so this only trips on a stuck port
RETRY_PAUSE = 0.7             # seconds to let a half-received frame time out before a block is resent;
                              # the real Ostrich drops a partial and answers '?' after ~0.55 s (measured
                              # 2026-10-31, bench-validation 13), so the old 50 ms guess was far too short


class RomWriteError(PushError):
    """A full ROM write stopped partway: the Ostrich may hold a mix of old and new bytes."""


class OperationCancelled(BaseException):
    """Another thread called `abort()` on a driver and the operation in flight gave up (S7 slice 3).

    A BaseException on purpose: the retry blocks (`_write_block_once_more`) and the best-effort cleanups
    catch `Exception`, and a cancel must never be retried or swallowed. `mixed` is True when a write was
    already underway, so the device may hold a mix of old and new bytes; the message then carries the same
    S6 text a `PushError` would.
    """

    def __init__(self, message: str = "The operation was cancelled.", mixed: bool = False):
        super().__init__(message)
        self.mixed = mixed


class OpGuard:
    """Which operation a driver is in, and the one place another thread may cancel it (S7 slice 3).

    The operation thread brackets an operation with `enter`/`leave` (they nest) and a blocking call with
    `begin_io`/`end_io`. `cancel` (any thread) does nothing when no operation is in flight, so a stray cancel
    can never be left behind to poison the next one. Otherwise it latches `cancelled` until the outermost
    operation ends, and, if a blocking call is in progress, passes it to `interrupt` while holding the lock
    (so the call cannot finish and be followed by a stale interrupt in between). The operation thread
    checks the latch at every blocking call and raises `OperationCancelled`.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._depth = 0
        self._io: tuple | None = None
        self._sent = False
        self._protected = 0
        self.cancelled = False

    @contextmanager
    def uncancellable(self):
        """A stretch inside an operation that must not be cancelled (the One ROM flash commit). `cancel` answers
        False and does nothing while one is open, so a caller that wrapped it in an op is not told that a cancel
        took. A cancel that came BEFORE it is honoured first: `OperationCancelled` is raised before it begins."""
        with self._lock:
            if self.cancelled:
                raise OperationCancelled()
            self._protected += 1
        try:
            yield
        finally:
            with self._lock:
                self._protected -= 1

    def enter(self) -> None:
        with self._lock:
            self._depth += 1

    def leave(self) -> bool:
        """End one level. At the outermost level the latch is cleared; returns True when an interrupt was
        sent to a blocking call during the operation (the caller may have to drain what it left behind)."""
        with self._lock:
            self._depth = max(0, self._depth - 1)
            if self._depth:
                return False
            sent, self._sent, self.cancelled, self._io = self._sent, False, False, None
            return sent

    def begin_io(self, kind: str, obj=None) -> None:
        with self._lock:
            if self.cancelled:
                raise OperationCancelled()
            self._io = (kind, obj)

    def end_io(self) -> None:
        with self._lock:
            self._io = None

    def check(self) -> None:
        if self.cancelled:
            raise OperationCancelled()

    def cancel(self, interrupt) -> bool:
        """True when an operation was in flight and is now cancelled; False (and nothing done) when idle or when
        the operation is inside `uncancellable`."""
        with self._lock:
            if not self._depth or self._protected:
                return False
            self.cancelled = True
            if self._io is not None:
                try:
                    if interrupt(*self._io):
                        self._sent = True
                except Exception:       # a port that cannot be interrupted: the latch still ends the op
                    log.warning("could not interrupt the blocked call", exc_info=True)
            return True


class ExecLatch:
    """Closes the gap between "a command is in flight" and "its driver op scope exists" (used by `DeviceSession`).

    A driver's `abort()` does nothing when no operation is in flight, so an abort that lands in that gap would be
    lost. `begin` marks the command executing; `abort_early` (any thread) records an abort that arrives before
    `scope_entered`, which the executing thread then reports (True) and applies to the driver as its scope opens.
    `end` clears everything, so a latched abort never outlives its command.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._executing = self._in_scope = self._pending = False

    def begin(self) -> None:
        with self._lock:
            self._executing, self._in_scope, self._pending = True, False, False

    def abort_early(self) -> bool:
        """True when the abort was latched (a command is executing and its scope is not entered yet)."""
        with self._lock:
            if self._executing and not self._in_scope:
                self._pending = True
                return True
            return False

    def scope_entered(self) -> bool:
        """True when an abort was latched before now and must be applied to the driver."""
        with self._lock:
            self._in_scope = True
            late, self._pending = self._pending, False
            return late

    def end(self) -> None:
        with self._lock:
            self._executing = self._in_scope = self._pending = False


def _cs(data: bytes | bytearray) -> int:
    return sum(data) & 0xFF


def _check_range(addr: int, n: int) -> None:
    """Small reads and writes stay inside the 64K address space (a 16-bit address would wrap)."""
    if addr < 0 or addr + n > 0x10000:
        raise ValueError(f"{n} byte(s) at {addr:#06x} run past the end of the Ostrich's address space")


def _op(fn):
    """Run a public driver call as one cancellable operation (see `Ostrich.op`)."""
    @functools.wraps(fn)
    def run(self, *a, **k):
        with self.op():
            return fn(self, *a, **k)
    return run


def _untraced(fn):
    """While a trace streams, the Ostrich only listens for 't': pause it around any other command
    and start it again afterwards (only if the command worked)."""
    @functools.wraps(fn)
    def run(self, *a, **k):
        if not getattr(self, "tracing", False):
            return fn(self, *a, **k)
        args = self._trace_args
        self.stop_trace()
        out = fn(self, *a, **k)
        self.start_trace(*args)
        return out
    return run


class Ostrich:
    """One Ostrich on a serial port (or anything with write/read/reset_input_buffer)."""
    name = "Ostrich"
    has_banks = True
    can_trace = True
    uncommitted = False      # an Ostrich keeps what it's sent (it's battery/flash backed)

    def __init__(self, port, timeout: float = 1.0):
        if isinstance(port, str):
            import serial
            port = serial.Serial(port, BAUD, timeout=timeout, write_timeout=max(timeout, WRITE_TIMEOUT_MIN))
        self.port = port
        self.version = ""
        self.chunk_acked = False    # set by write() once a 'W' chunk was ACKed, even if its verify then fails
        self._guard = OpGuard()

    # ----- cancel seam (S7 slice 3) -----
    def abort(self) -> bool:
        """Cancel the operation in flight; callable from any thread. True when there was one.

        The blocked port call (if any) is interrupted with the port's `cancel_read` / `cancel_write` and the
        operation raises `OperationCancelled` at its next port call, never retrying. Idle (or closed) it does
        nothing at all. It never closes the port: the thread that owns the driver does that. After a cancel the
        device and the port are in an unknown state; reconnect. The port is not reused either: `_drain` clears
        pyserial's read-abort marker, but its write-abort marker has no public call to clear it, so a cancel that
        lands just after a write finished leaves one behind (a test pins this). The owner closes the port and
        connects on a fresh one.
        """
        return self._guard.cancel(self._interrupt)

    @contextmanager
    def op(self):
        """Mark a stretch of work as one operation, so `abort()` has something to cancel throughout (the
        worker wraps each command, which may call the driver several times, in one)."""
        g = self._guard
        g.enter()
        try:
            yield
        finally:
            if g.leave():
                self._drain()

    def _interrupt(self, kind: str, _obj) -> bool:
        fn = getattr(self.port, "cancel_read" if kind == "read" else "cancel_write", None)
        if fn is None:
            return False
        fn()
        return True

    def _drain(self) -> None:
        """pyserial's POSIX `cancel_read` leaves a byte in an abort pipe if the read had already returned, and
        the next read then returns short at once. Only a read drains it, so do one with no timeout, then flush
        (the cancel killed the framing anyway). Runs on the operation's own thread, after the operation."""
        p = self.port
        try:
            if hasattr(p, "timeout"):
                old, p.timeout = p.timeout, 0
                try:
                    p.read(1)
                finally:
                    p.timeout = old
            else:
                p.read(1)
            p.reset_input_buffer()
        except Exception:       # a closed or dead port has nothing left to drain
            pass

    def _pread(self, n: int) -> bytes:
        g = self._guard
        g.begin_io("read")
        try:
            r = self.port.read(n)
        finally:
            g.end_io()
        g.check()
        return r

    def _pwrite(self, data) -> None:
        g = self._guard
        g.begin_io("write")
        try:
            self.port.write(data)
        finally:
            g.end_io()
        g.check()

    def close(self):
        try:
            self.port.close()
        except Exception:       # closing a port that may already be dead: nothing left to do
            pass

    def _read(self, n: int, what: str) -> bytes:
        r = self._pread(n)
        if len(r) != n:
            try:
                self.port.reset_input_buffer()   # a late reply must not be taken as the next command's answer
            except Exception:       # best-effort flush; the short reply is reported by the caller
                pass
            raise OstrichError(f"{what}: expected {n} bytes, got {len(r)} (timeout)")
        return r

    def _ack(self, what: str):
        r = self._read(1, what)
        if r[0] != OK:
            raise OstrichError(f"{what}: Ostrich answered {r!r} instead of 'O' (checksum or command rejected)")

    @_op
    def detect(self) -> str:
        self.port.reset_input_buffer()
        self._pwrite(b"VV")
        r = self._read(3, "version")
        if r[2] != OK or r[0] < 20:
            raise OstrichError(f"not an Ostrich 2.0 (version reply {r.hex(' ')})")
        self.version = f"{r[0]}.{r[1]:02d}"
        return self.version

    # ----- bulk -----
    @_op
    @_untraced
    def read_rom(self, size: int = ROM_SIZE, progress=None) -> bytes:
        out = bytearray()
        total = size // BLOCK
        for i, addr in enumerate(range(0x10000 - size, 0x10000, BLOCK), 1):
            req = bytes([ord("Z"), ord("R"), BLOCK >> 8, addr >> 16, (addr >> 8) & 0xFF])
            self._pwrite(req + bytes([_cs(req)]))
            data = self._read(BLOCK + 1, f"read {addr:#06x}")
            if _cs(data[:-1]) != data[-1]:
                raise OstrichError(f"read {addr:#06x}: checksum mismatch")
            out += data[:-1]
            if progress:
                progress(i, total, f"block {i} of {total}")
        return bytes(out)

    @_op
    @_untraced
    def write_rom(self, image: bytes, verify: bool = True, progress=None) -> None:
        size = len(image)
        if size % BLOCK or size > 0x10000:
            raise OstrichError(f"image size {size} is not a whole number of 4K blocks")
        base = 0x10000 - size
        total = size // BLOCK
        started = 0
        try:
            for i, off in enumerate(range(0, size, BLOCK), 1):
                started = i
                self._write_block_once_more(base + off, image[off:off + BLOCK], i, total)
                if progress:
                    progress(i, total, f"block {i} of {total}")
        except Exception:
            raise
        except OperationCancelled as e:     # abort(): never retried; say what the Ostrich may hold now
            raise self._cancelled_partway(e, started, total, base + (started - 1) * BLOCK) from e
        except BaseException:               # Ctrl-C: no RomWriteError, but still say it
            if started:
                sys.stderr.write((_FIRST_BLOCK_NOTE if started == 1 else _MIXED_NOTE) + "\n")
            raise
        if not verify:
            return
        try:
            bad = self._bad_blocks(image)
            for addr in bad:                # one retry of just the blocks that came back wrong
                off = addr - base
                try:
                    self._write_block_once_more(addr, image[off:off + BLOCK], off // BLOCK + 1, total)
                except OperationCancelled as e:
                    raise self._cancelled_partway(e, off // BLOCK + 1, total, addr) from e
            if bad and (still := self._bad_blocks(image, only=bad)):
                got = {a: self._read_block(a) for a in still}
                mism = [(a + i, image[a - base + i], got[a][i]) for a in still for i in range(BLOCK)
                        if got[a][i] != image[a - base + i]]
                raise VerifyError(still, mism[:16], len(mism))
        except OperationCancelled as e:
            if e.mixed:                     # a retry write was cut short: already worded by `_cancelled_partway`
                raise
            raise self._cancelled_unverified(e, total) from e

    @staticmethod
    def _cancelled_partway(e: OperationCancelled, number: int, total: int, addr: int) -> OperationCancelled:
        """A cancel during a block write: the same S6 text a failed retry gets, `mixed` set."""
        tail = _FIRST_BLOCK_NOTE if number == 1 else _MIXED_NOTE
        what = str(e).rstrip(".")
        return OperationCancelled(f"{what} (block {number} of {total}, {addr:#06x}). "
                                  f"The ROM write stopped partway. {tail}", mixed=True)

    @staticmethod
    def _cancelled_unverified(e: OperationCancelled, total: int) -> OperationCancelled:
        """A cancel during the read-back check, after every block was written. The ROM was fully rewritten but
        never verified: a block that did not take would only have shown in the check that was cut short. Reported
        as mixed (may be mixed) rather than clean, the safe side for a ROM that runs an engine."""
        what = str(e).rstrip(".")
        return OperationCancelled(f"{what} (verifying, all {total} blocks were written). The ROM write finished "
                                  f"but was not verified. {_MIXED_NOTE}", mixed=True)

    def _resync(self) -> None:
        """Clear a desynced serial state with the version handshake.

        Hardware-proved (bench-validation 13): after a partial frame is consumed as the completion of a
        stale one, unknown residual bytes sit in the device's input buffer and every command answers '?';
        host-side buffer flushes cannot clear them, but the device drops its buffer on an invalid command,
        so an unanswered or '?'-answered 'VV' resyncs it. Three tries, then give up and let the caller
        raise."""
        for _ in range(3):
            for name in ("reset_input_buffer", "reset_output_buffer"):
                try:
                    getattr(self.port, name)()
                except Exception:
                    pass
            self._pwrite(b"VV")
            r = self._read(3, "resync")
            if r[2] == OK:
                return
        raise OstrichError("could not resync the Ostrich after a failed frame (3 tries)")

    def _write_block_once_more(self, addr: int, data: bytes, number: int, total: int):
        """Send one 4K block; if it isn't acknowledged, clear both serial buffers, pause the measured drop
        window, and send it once more. If that still fails with a nak, resync the device with the version
        handshake, re-select the bank the write belongs to, and send one final time. A final failure may
        leave the Ostrich holding a mix of old and new bytes: say so.

        Hardware-proved on the real unit (bench-validation 13/03, key off, sacrificial bank): a partial
        frame gets a proactive '?' after ~0.55 s; a frame sent sooner is consumed as the COMPLETION of the
        stale partial and its un-consumed tail keeps every command answering '?' until a 'VV' resync. And a
        desync can shift the device page (a bank-1 retry was observed landing in bank 0's last block), so
        the nak path re-selects the bank the caller wrote to — tracked when the caller set it, so the
        ordinary retry path gains no device traffic."""
        page = getattr(self, "_rw_page", None)
        try:
            self._write_block(addr, data)
            return
        except Exception as first:
            for name in ("reset_input_buffer", "reset_output_buffer"):
                try:                            # a late reply or a half-sent frame must not pass for the retry
                    getattr(self.port, name)()
                except Exception:       # best-effort flush before the retry; the retry's own result is checked
                    pass
            time.sleep(RETRY_PAUSE)
            if page is not None and "b'?'" in str(first):
                try:                        # a nak says the page may have shifted: re-select before resending
                    self.set_rw_bank(page)
                except Exception:
                    pass
        try:
            self._write_block(addr, data)
        except Exception as e:
            if "b'?'" in str(e):            # a stale-frame nak: the device may hold residual bytes, so
                try:                        # resync it for real before the one bounded final send
                    self._resync()
                except Exception:
                    pass
                time.sleep(RETRY_PAUSE)
                if page is not None:
                    try:
                        self.set_rw_bank(page)
                    except Exception:
                        pass
                try:
                    self._write_block(addr, data)
                    return
                except Exception as late:
                    e = late
            where = f"block {number} of {total}, {addr:#06x}, failed after a retry"
            if number == 1:
                tail = _FIRST_BLOCK_NOTE
            else:
                tail = _MIXED_NOTE
            raise RomWriteError(f"{e} ({where}). The ROM write stopped partway. {tail}") from e

    def _write_block(self, addr: int, data: bytes):
        req = bytes([ord("Z"), ord("W"), BLOCK >> 8, addr >> 16, (addr >> 8) & 0xFF]) + bytes(data)
        self._pwrite(req + bytes([_cs(req)]))
        self._ack(f"write {addr:#06x}")

    def _read_block(self, addr: int) -> bytes:
        req = bytes([ord("Z"), ord("R"), BLOCK >> 8, addr >> 16, (addr >> 8) & 0xFF])
        self._pwrite(req + bytes([_cs(req)]))
        data = self._read(BLOCK + 1, f"read {addr:#06x}")
        if _cs(data[:-1]) != data[-1]:
            raise OstrichError(f"read {addr:#06x}: checksum mismatch")
        return data[:-1]

    def _bad_blocks(self, image: bytes, only: list[int] | None = None) -> list[int]:
        base = 0x10000 - len(image)
        addrs = only if only is not None else range(base, 0x10000, BLOCK)
        return [a for a in addrs if self._read_block(a) != bytes(image[a - base:a - base + BLOCK])]

    # ----- small -----
    @_op
    @_untraced
    def read(self, addr: int, n: int) -> bytes:
        if not 1 <= n <= 256:
            raise ValueError("read 1 to 256 bytes at a time")
        _check_range(addr, n)
        req = bytes([ord("R"), n & 0xFF, addr >> 8, addr & 0xFF])
        self._pwrite(req + bytes([_cs(req)]))
        data = self._read(n + 1, f"read {addr:#06x}")
        if _cs(data[:-1]) != data[-1]:
            raise OstrichError(f"read {addr:#06x}: checksum mismatch")
        return data[:-1]

    @_op
    @_untraced
    def write(self, addr: int, data: bytes, verify: bool = True) -> None:
        _check_range(addr, len(data))
        self.chunk_acked = False
        sent_unacked = False
        try:
            for i in range(0, len(data), SMALL_MAX):
                chunk = data[i:i + SMALL_MAX]
                a = addr + i
                req = bytes([ord("W"), len(chunk), a >> 8, a & 0xFF]) + chunk
                self._pwrite(req + bytes([_cs(req)]))
                sent_unacked = True             # the chunk is out; a cancel before its ACK may still have landed
                self._ack(f"write {a:#06x}")
                sent_unacked = False
                self.chunk_acked = True         # the bytes are in the ROM now, whatever the read-back says
                if verify and self.read(a, len(chunk)) != chunk:
                    raise OstrichError(f"verify failed at {a:#06x}")
        except OperationCancelled as e:
            if self.chunk_acked or sent_unacked:   # a chunk is (or may be) in the ROM: `push_runs` says what that means
                e.mixed = True
            raise

    # ----- banks (Ostrich 2.0 holds eight 64K banks, 0-7) -----
    def _bank_cmd(self, *body: int) -> None:
        req = bytes([ord("B"), *body])
        self._pwrite(req + bytes([_cs(req)]))

    @_op
    @_untraced
    def set_rw_bank(self, n: int) -> None:
        """Bank that reads and writes go to (volatile, resets to 0 at power-up)."""
        self._check_bank(n)
        self._bank_cmd(ord("R"), n)
        self._ack(f"select R/W bank {n}")
        self._rw_page = n                   # the retry path re-selects this without probing the device

    @_op
    @_untraced
    def set_emulation_bank(self, n: int) -> None:
        """Bank the ECU sees, switched instantly (volatile)."""
        self._check_bank(n)
        self._bank_cmd(ord("E"), n)
        self._ack(f"emulate bank {n}")

    @_op
    @_untraced
    def rw_bank(self) -> int:
        self._bank_cmd(ord("R"), ord("R"))
        return self._read(1, "read R/W bank")[0]

    @_op
    @_untraced
    def emulation_bank(self) -> int:
        self._bank_cmd(ord("E"), ord("R"))
        return self._read(1, "read emulation bank")[0]

    @staticmethod
    def _check_bank(n: int) -> None:
        if not 0 <= n <= 7:
            raise ValueError("Ostrich banks are 0 to 7")

    @_op
    @_untraced
    def write_bank(self, n: int, image: bytes, verify: bool = True, progress=None) -> None:
        """Write a whole BIN into bank n, leaving the R/W bank where it was."""
        before = self.rw_bank()
        with self._on_bank(before):
            self.set_rw_bank(n)
            if self.rw_bank() != n:       # never write into a bank we didn't mean to
                raise OstrichError(f"asked for bank {n} but the Ostrich reports bank {self.rw_bank()}; nothing written")
            self.write_rom(image, verify, progress=progress) if progress is not None else self.write_rom(image, verify)

    @_op
    @_untraced
    def copy_bank(self, src: int, dst: int, verify: bool = True, progress=None) -> None:
        """Copy one bank's 32K image to another, leaving the R/W bank where it was."""
        before = self.rw_bank()
        with self._on_bank(before):
            self.set_rw_bank(src)
            img = self.read_rom(progress=progress) if progress is not None else self.read_rom()
        self.write_bank(dst, img, verify, progress=progress) if progress is not None else self.write_bank(dst, img, verify)

    @_op
    @_untraced
    def read_bank(self, n: int, progress=None) -> bytes:
        """Read bank n's 32K image, leaving the R/W bank where it was."""
        before = self.rw_bank()
        with self._on_bank(before):
            self.set_rw_bank(n)
            return self.read_rom(progress=progress) if progress is not None else self.read_rom()

    @contextmanager
    def _on_bank(self, before: int):
        """Put the R/W bank back to `before` afterwards, even if selecting the other bank failed halfway.
        If both the work and the restore fail, the work's error is the one raised: it says what went
        wrong first."""
        try:
            yield
        except BaseException as exc:
            if isinstance(exc, OperationCancelled) or self._guard.cancelled:
                if isinstance(exc, OperationCancelled) and not getattr(exc, "bank_noted", False):
                    # cancel means abandon: no more port traffic, the owner closes the port. Say what that leaves.
                    exc.args = (f"{exc} The Ostrich's R/W bank was not put back to bank {before} after the cancel, "
                                "so it may still be on another bank until you reconnect (connecting selects the "
                                "working bank again; the emulation bank was not touched).",)
                    exc.bank_noted = True
                raise
            try:
                self._restore_rw(before)
            except Exception as e2:     # already unwinding from the work's error, which is re-raised below
                log.warning("could not put the Ostrich R/W bank back to %s: %r", before, e2)
            raise
        self._restore_rw(before)

    def _restore_rw(self, bank: int) -> None:
        """Put the R/W bank back; one retry, since leaving it on another bank sends later writes there."""
        try:
            self.set_rw_bank(bank)
        except OstrichError:
            self.set_rw_bank(bank)

    # ----- trace: which ROM addresses the ECU is reading right now -----
    @_op
    def start_trace(self, start: int, end: int, per_packet: int = 16,
                    packets: int = 255, streaming: bool = True) -> None:
        """Stream address hits inside [start, end] (chip-relative offsets, 3-byte each).

        Per the Moates Hardware Protocols sheet ("Ostrich 2.0 + Trace") and measured
        live on firmware 20.09 at KOEO (bench-validation 03, 2026-11-01): x1 = 0x12
        arms streaming + windowed-only + report-all + relative addressing, and the
        device streams continuous 3-byte chip-offset hits at ~6 kB/s (the serial
        link, not the bus, is the limit — most target accesses are missed by
        design). The window is in chip offsets (0x0000-0x7FFF for a 32K image):
        an absolute window matches nothing on this unit. Streaming delivers raw
        3-byte groups (no packet framing); nonstreaming (streaming=False, x1
        0x23-style single-response) frames each report as 'O'+hits+'O'. The
        nonredundant bit suppresses the target's looping addresses, so a live
        view must report all; the device's seen-set survives trace sessions and
        only a power cycle clears it. y2 = 0 was the reason the first hardware
        attempt delivered one packet and went silent."""
        x1 = 0x12 if streaming else 0x23
        req = bytes([ord("T"), x1, 0, 0, per_packet, packets,
                     start >> 16, (start >> 8) & 0xFF, start & 0xFF, end >> 16, (end >> 8) & 0xFF, end & 0xFF])
        self.port.reset_input_buffer()
        self._pwrite(req + bytes([_cs(req)]))
        self._ack("start trace")
        self._trace_buf = bytearray()
        self._trace_args = (start, end, per_packet, streaming)
        self.tracing = True

    def trace_hits(self, max_bytes: int = 3 * 256) -> list[int]:
        """Addresses reported since the last call (may be empty).

        Streaming arms deliver continuous raw 3-byte chip offsets; nonstreaming
        arms frame each packet as 'O' + y1 hits + 'O'. Parse to match the arm."""
        waiting = getattr(self.port, "in_waiting", max_bytes)
        if waiting:
            self._trace_buf += self.port.read(min(waiting, max_bytes))
        streaming = self._trace_args[3] if self._trace_args else True
        per = self._trace_args[2] if self._trace_args else 16
        hits: list[int] = []
        if streaming:
            n = len(self._trace_buf) // 3 * 3
            hits = [(self._trace_buf[i] << 16) | (self._trace_buf[i + 1] << 8) | self._trace_buf[i + 2]
                    for i in range(0, n, 3)]
            del self._trace_buf[:n]
            return hits
        frame = 2 + 3 * per                    # 'O' + hits + 'O'
        i = 0
        while True:
            start = self._trace_buf.find(OK, i)
            if start < 0 or start + frame > len(self._trace_buf):
                break
            body = self._trace_buf[start + 1:start + 1 + 3 * per]
            if self._trace_buf[start + 1 + 3 * per] != OK:
                i = start + 1                  # not a well-formed packet; resync at the next 'O'
                continue
            for j in range(0, 3 * per, 3):
                hits.append((body[j] << 16) | (body[j + 1] << 8) | body[j + 2])
            i = start + frame
        del self._trace_buf[:i]
        return hits

    @_op
    def stop_trace(self) -> None:
        """Soft stop: the packet in progress finishes, then 'O'."""
        if not getattr(self, "tracing", False):
            return
        self._pwrite(b"t")
        self.tracing = False
        for _ in range(4096):  # drain hits until the ack lands on a tuple boundary
            b = self._pread(1)
            if not b:
                break
            if b[0] == OK and len(self._trace_buf) % 3 == 0:
                break
            self._trace_buf += b
        self._trace_buf = bytearray()


FTDI = (0x0403, 0x6001)    # the Ostrich 2.0's USB serial chip


def port_score(p, last: str = "", last_serial: str = "") -> int:
    """How likely a list_ports entry is the Ostrich: remembered port and serial number first, then an
    FTDI chip, then a Moates/Ostrich name. Ports without USB ids (built-in COM ports) score below zero."""
    vid, pid = getattr(p, "vid", None), getattr(p, "pid", None)
    from .portwatch import USB_SERIAL_VIDS
    score = 50 if vid in USB_SERIAL_VIDS else -1000      # never modems, Arduinos or built-in COM ports
    if last and p.device == last:
        score += 1000
    if last_serial and getattr(p, "serial_number", None) == last_serial:
        score += 800
    if (vid, pid) == FTDI:
        score += 300
    text = f"{getattr(p, 'description', '')} {getattr(p, 'manufacturer', '') or ''}".lower()
    if "ostrich" in text or "moates" in text:
        score += 100
    return score


def rank_ports(ports, last: str = "", last_serial: str = "", skip=()) -> list:
    """USB ports worth probing, most likely first; `skip` (the logger and wideband ports) never are."""
    scored = [(port_score(p, last, last_serial), i, p) for i, p in enumerate(ports) if p.device not in set(skip)]
    return [p for s, _i, p in sorted(scored, key=lambda t: (-t[0], t[1])) if s >= 0]


def scan_ports(last: str = "", last_serial: str = "", skip=(), first_only: bool = False) -> list[tuple[str, str]]:
    """(port, version) for every likely port that answers like an Ostrich, best guess first.
    Only USB ports are opened, and never the ones in `skip`."""
    try:
        import serial
        from serial.tools import list_ports
    except ImportError:
        return []
    found = []
    for p in rank_ports(list_ports.comports(), last, last_serial, skip):
        if first_only and found:
            break
        try:
            s = serial.Serial(p.device, BAUD, timeout=0.3)
        except Exception:
            continue
        try:
            found.append((p.device, Ostrich(s).detect()))
        except Exception:       # not an Ostrich (or not answering) on this port: leave it out of the scan results
            pass
        finally:
            s.close()
    return found


class SimulatedOstrich:
    """The Ostrich's side of the protocol over a 64K memory, for tests and demos."""

    def __init__(self, image: bytes | None = None, version: tuple[int, int] = (20, 9)):
        self.banks = [bytearray(b"\xFF" * 0x10000) for _ in range(8)]
        self.rw = self.emu = 0
        if image:
            self.mem[0x10000 - len(image):] = image
        self.trace: tuple[int, int, int, bool] | None = None   # (start, end, per_packet, streaming) while tracing
        self.hits: list[int] = []                        # addresses the "ECU" reads next
        self.version = version
        self.out = bytearray()
        self.inp = bytearray()
        self.writes = 0
        self.baudrate = BAUD

    @property
    def mem(self) -> bytearray:
        """The bank selected for reads and writes."""
        return self.banks[self.rw]

    @property
    def in_waiting(self) -> int:
        self._pump_trace()
        return len(self.out)

    def _pump_trace(self):
        if not self.trace:
            return
        start, end, per, streaming = self.trace
        inside = [a for a in self.hits if start <= a <= end]
        self.hits.clear()
        if streaming:                        # streaming arms deliver raw 3-byte groups, no framing
            for a in inside[:len(inside) - len(inside) % 1]:
                self.out += bytes([a >> 16, (a >> 8) & 0xFF, a & 0xFF])
            return
        for i in range(0, len(inside) - len(inside) % per, per):
            self.out += b"O"                 # the spec's packet framing: O + hits + O
            for a in inside[i:i + per]:
                self.out += bytes([a >> 16, (a >> 8) & 0xFF, a & 0xFF])
            self.out += b"O"

    def reset_input_buffer(self):
        self.out.clear()

    def close(self):
        pass

    def read(self, n: int) -> bytes:
        r, self.out = bytes(self.out[:n]), self.out[n:]
        return r

    def write(self, data: bytes):
        self.inp += data
        self._run()

    def _reply(self, b: bytes):
        self.out += b

    def _run(self):
        b = self.inp
        while b:
            c = b[0]
            if self.trace:
                if c == ord("t"):
                    self._pump_trace()
                    self.trace = None
                    self._reply(b"O")
                del b[:1]
                continue
            if c == ord("T"):
                if len(b) < 13:
                    return
                if _cs(b[:12]) != b[12]:
                    self._reply(b"?")
                else:
                    streaming = not (b[1] & 0x01)     # x1 bit B0: 0=streaming, 1=single response
                    self.trace = ((b[6] << 16) | (b[7] << 8) | b[8], (b[9] << 16) | (b[10] << 8) | b[11],
                                  b[4] or 1, streaming)
                    self._reply(b"O")
                del b[:13]
                continue
            if c == ord("B"):
                if len(b) < 4:
                    return
                if _cs(b[:3]) != b[3]:
                    self._reply(b"?")
                elif b[2] in (ord("R"), ord("E"), ord("S")) and b[1] in (ord("R"), ord("E")):
                    self._reply(bytes([self.rw if b[1] == ord("R") else self.emu]))
                elif b[1] in (ord("R"), ord("E")) and b[2] <= 7:
                    if b[1] == ord("R"):
                        self.rw = b[2]
                    else:
                        self.emu = b[2]
                    self._reply(b"O")
                else:
                    self._reply(b"?")
                del b[:4]
                continue
            if c == ord("V"):
                if len(b) < 2:
                    return
                self._reply(bytes([*self.version, OK]))
                del b[:2]
            elif c == ord("Z"):
                if len(b) < 6:
                    return
                n = b[2] * 256
                addr = (b[3] << 16) | (b[4] << 8)
                if b[1] == ord("R"):
                    if _cs(b[:5]) != b[5]:
                        self._reply(b"?")
                    else:
                        data = bytes(self.mem[addr:addr + n])
                        self._reply(data + bytes([_cs(data)]))
                    del b[:6]
                else:
                    if len(b) < 6 + n:
                        return
                    if _cs(b[:5 + n]) != b[5 + n]:
                        self._reply(b"?")
                    else:
                        self.mem[addr:addr + n] = b[5:5 + n]
                        self.writes += 1
                        self._reply(b"O")
                    del b[:6 + n]
            elif c in (ord("R"), ord("W")):
                if len(b) < 5:
                    return
                n = b[1] or 256
                addr = (b[2] << 8) | b[3]
                if c == ord("R"):
                    if _cs(b[:4]) != b[4]:
                        self._reply(b"?")
                    else:
                        data = bytes(self.mem[addr:addr + n])
                        self._reply(data + bytes([_cs(data)]))
                    del b[:5]
                else:
                    if len(b) < 5 + n:
                        return
                    if _cs(b[:4 + n]) != b[4 + n]:
                        self._reply(b"?")
                    else:
                        self.mem[addr:addr + n] = b[4:4 + n]
                        self.writes += 1
                        self._reply(b"O")
                    del b[:5 + n]
            else:
                self._reply(b"?")
                del b[:1]


# ---------------------------------------------------------------- live update

def demo_image(cal: CalFile) -> bytes:
    """A stand-in ROM for the simulated Ostrich: this cal, no program, valid checksum."""
    img = bytearray(ROM_SIZE)
    for addr, d in cal_layout(cal):
        off = addr - checksum.ROM_BASE
        img[off:off + d.size] = d.value.to_bytes(d.size, "big")
    img[-2:] = b"\x80\x00"  # a reset vector, so it doesn't look blank
    return checksum.fix(bytes(img), checksum.MPTUNE_FIX)


def cal_layout(cal: CalFile) -> list[tuple[int, object]]:
    """(ROM address, Datum) for every cal byte, in ROM order from 0x8000."""
    out, addr = [], checksum.ROM_BASE
    for d in sorted(cal._all_data(), key=lambda d: (d.line, d.col)):
        out.append((addr, d))
        addr += d.size
    return out


def _runs(a: bytes, b: bytes, gap: int = 4) -> list[tuple[int, int]]:
    """(start, end) offsets where a and b differ; runs closer than `gap` merge."""
    runs: list[list[int]] = []
    for i in range(len(a)):
        if a[i] != b[i]:
            if runs and i - runs[-1][1] <= gap:
                runs[-1][1] = i + 1
            else:
                runs.append([i, i + 1])
    return [(s, e) for s, e in runs]


def bank_problem(img: bytes, ref: bytes | None = None, cal_len: int = 0) -> str | None:
    """Why the car shouldn't be switched to a bank holding `img`, or None when it can run it.
    With `ref` (the working bank) and the cal's length, the program after the cal has to be the
    same build: switching a running ECU onto different code mid-instruction crashes it."""
    if len(img) < ROM_SIZE or img[-2:] == b"\xFF\xFF":
        return "it's blank"
    if not checksum.is_valid(img):
        return "its checksum is bad"
    if not checksum.reset_ok(img):
        return "its reset vector doesn't point into the program"
    if ref is not None and cal_len:
        skip = {checksum.MPTUNE_FIX - checksum.ROM_BASE, *range(*checksum.EEPROM)}
        if any(a != b for i, (a, b) in enumerate(zip(img[cal_len:], ref[cal_len:]), cal_len) if i not in skip):
            return "it holds a different firmware build than the working bank"
    return None


class LiveSync:
    """Keeps an Ostrich's ROM in step with a CalFile being edited.

    A compatibility wrapper (the CLI and many tests use it with a plain CalFile, synchronously). The work is
    done by `hw.imagesync`: pure functions of `(image, cal_bytes)` for what the Ostrich should hold, and
    `push_runs` for the I/O. The GUI uses `ImageView` and `ImageSync` from there directly."""

    def __init__(self, dev: Ostrich, cal: CalFile):
        self.dev, self.cal = dev, cal
        self.layout = cal_layout(cal)
        self.chkfix = checksum.MPTUNE_FIX     # MPTune's correction byte, free in every T-SMEC build
        self.image = bytearray(dev.read_rom(ROM_SIZE))   # what the Ostrich holds now
        self.bytes_sent = 0

    def _wanted(self) -> bytes:
        from .cal.binimage import cal_bytes
        from .hw import imagesync
        return imagesync.wanted_image(self.image, cal_bytes(self.cal), self.chkfix)

    def firmware_ok(self) -> bool:
        """False when the Ostrich holds no usable program (blank, or checksum bad)."""
        from .hw import imagesync
        return imagesync.firmware_ok(self.image)

    def pending(self) -> list[tuple[int, int]]:
        return _runs(bytes(self.image), self._wanted())

    def in_sync(self) -> bool:
        return not self.pending()

    def layout_mismatches(self) -> list[str]:
        """Tables whose layout bytes on the Ostrich (a curve's point count, a word curve's 0xFF end) differ
        from the tune: a tune for another build. Sending it would put every byte after the first
        such table at the wrong address, and the checksum fix-up would hide that from the ECU."""
        from .cal.binimage import cal_bytes
        from .hw import imagesync
        return imagesync.layout_mismatches(self.image, cal_bytes(self.cal), imagesync.layout_probes(self.cal))

    def _count(self, n: int):
        self.bytes_sent += n

    def push(self) -> int:
        """Send every changed byte. Returns how many bytes went over. The tune's layout has to match
        what the Ostrich holds (`layout_mismatches`); a write that fails after any chunk was ACKed (including
        a single chunk that was ACKed and then failed its read-back) raises PushError, one that failed before
        anything was ACKed raises the plain error."""
        from .hw import imagesync
        bad = self.layout_mismatches()
        if bad:
            raise imagesync.mismatch_error(bad)
        return imagesync.push_runs(self.dev, self.image, self._wanted(), self._count)
