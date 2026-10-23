"""The hardware worker: one thread that owns the device and runs the command queue (S7 slice 2).

The window reaches this module only through `ThreadedExecutor` (`hw/threaded.py`), which `app/main.py` creates when
`TSMEC_HW_THREADED=1` is set (S7 slice 4a, experimental); `HardwareService` keeps its inline executor as the default.
Nothing in `tsmec.app` imports this module (design: docs/design/s7-hardware-worker.md, sections 2.1 to 2.11, 4 and
8.10).

`HardwareWorker(QThread)`: `run()` is a loop that takes one `Entry` at a time from its `CommandQueue`, runs the
command on its `DeviceSession`, resolves every ticket waiting on that entry, and reports through signals. The
signals are emitted on the worker thread; a receiver that is a bound method of a QObject living in the GUI thread
gets them queued, on the GUI thread. The worker never uses a blocking connection.

Ownership: from the first command to `shutdown`, the worker thread alone touches the device, its port or temp
dir, and the session's belief of what the device holds. The GUI thread touches only `submit`, `abort` and
`shutdown` (and reads the signals' payloads: frozen values and tickets).

Failure model (design 2.4, 2.8, 2.11):

- A failure that is not `fatal` (`HwFailure.fatal` False: a `ValueError` argument check, an unknown command) fails
  that entry's tickets and the session goes on.
- A fatal failure (anything else a device call raised) ends the session: the worker closes the device FIRST
  (so the COM port is free by the time the GUI hears about it), resolves the failing tickets, drops what was
  queued for that session (tickets get the `cancelled` failure), then emits `link_lost`. Nothing reconnects by
  itself, and nothing retries.
- A cancelled op (see `abort`) ends the session the same way, even when the op managed to succeed.
- Exceptions never cross the thread boundary: the traceback goes to `logging`, the GUI gets an `HwFailure`.

`abort()` and the driver: it calls `device.abort()` (`Ostrich.abort`, `OneRom.abort`, S7 slice 3), which makes the
blocked serial read or the `onerom` child end at once and the op raise `OperationCancelled`; that failure carries
`mixed=True` when a write was already underway. `DeviceSession.abort()` looks up the hook with `getattr` so fakes without one still work. A driver that answers False had nothing to cancel (its op had not started, or it is the One ROM flash
commit): the worker then does not abandon the session.

Shutdown (design 2.10): `shutdown(timeout_ms)` closes the queue (new submits refused, queued tickets cancelled),
lets the in-flight op finish (or `abort=True` first), has the worker close the device on its way out of `run()`,
and joins. If the join times out the worker is parked in `_ORPHANS` so its Python wrapper cannot be collected
while the thread still runs (Qt aborts with "QThread: Destroyed while thread is still running").
"""
from __future__ import annotations

import dataclasses
import logging
import threading

from PySide6.QtCore import QThread, Signal

from . import commands as C
from . import queue as Q
from .commands import HwFailure
from .session import _HANDLERS, DeviceSession

log = logging.getLogger(__name__)

# Workers whose join timed out, kept alive on purpose until their thread has ended (see `shutdown`).
_ORPHANS: list[HardwareWorker] = []

_REFUSALS = {
    Q.SUPERSEDED: ("Superseded", "A newer command replaced this one before it ran; nothing was sent."),
    Q.CANCELLED: ("Cancelled", "The hardware session ended before this command ran; nothing was sent."),
    Q.CLOSED: ("Closed", "The hardware worker is shutting down; nothing was sent."),
    Q.FULL: ("Busy", "Hardware busy: too many commands are waiting; nothing was sent."),
    Q.DROPPED: ("Dropped", "Dropped: other work is waiting."),
}


def refusal(reason: str) -> HwFailure:
    """The failure a ticket gets when its command never ran. Never fatal: it says nothing about the device."""
    kind, message = _REFUSALS[reason]
    return HwFailure(message=message, kind=kind, mixed=False, fatal=False)


def reap_orphans() -> int:
    """Forget parked workers whose thread has ended. Returns how many are still running."""
    _ORPHANS[:] = [w for w in _ORPHANS if not w.isFinished()]
    return len(_ORPHANS)


def _settle(ticket, result, failure) -> bool:
    """Resolve a ticket exactly once. A second resolution is a bug: logged, ignored."""
    if ticket.done:
        log.error("hardware ticket %s resolved twice", getattr(ticket, "id", "?"))
        return False
    ticket.result, ticket.failure = result, failure
    ticket.done = True
    return True


class HardwareWorker(QThread):
    result = Signal(object)                 # a resolved Ticket, success
    failed = Signal(object)                 # a resolved Ticket, failure (also for commands that never ran)
    link_lost = Signal(int, object, object)  # session id, the HwFailure, the Disconnected facts (or None)
    busy_changed = Signal(bool, str, bool)  # busy, label (the command's class name), cancellable
    idle = Signal()                         # the queue ran dry
    progress = Signal(object, int, int, str)  # ticket, completed, total, human label

    def __init__(self, session: DeviceSession | None = None, parent=None, cap: int = Q.CAP):
        super().__init__(parent)
        self.device_session = session if session is not None else DeviceSession()
        self.queue = Q.CommandQueue(on_dropped=self._dropped, cap=cap)
        self.session_id: int | None = None      # the live session, None when not connected
        self.thread_ident: int | None = None    # set when run() starts, for tests and diagnostics
        self._lock = threading.Lock()
        self._inflight: Q.Entry | None = None
        self._aborted = False

    # ----- GUI side -----
    def submit(self, ticket, cmd, session: int, bind_gen: int = 0) -> Q.Submission:
        """Queue `cmd`. A refused command resolves its ticket at once (failed signal) with the reason."""
        sub = self.queue.submit(ticket, cmd, session, bind_gen)
        if not sub.accepted:
            self._dropped(ticket, sub.reason)
        return sub

    def inflight(self):
        """The command being run now, or None."""
        with self._lock:
            return None if self._inflight is None else self._inflight.cmd

    def inflight_tickets(self) -> tuple:
        """Tickets for the entry being run now, or an empty tuple when it is idle."""
        with self._lock:
            return () if self._inflight is None else tuple(self._inflight.tickets)

    def abort(self) -> bool:
        """Ask the driver to give up the op in flight (from any thread). True when the driver hook was called.

        Only a cancellable op is touched (a push, a trace op, a bank switch and the One ROM commit are not: design
        2.3), only while it is in flight (a cancel with nothing to cancel would poison the next read), and only if
        the device has an `abort()` method that does not answer False (S7 slice 3). The op then ends by itself; the session is abandoned
        afterwards whatever the outcome (design 2.7).
        """
        with self._lock:
            entry = self._inflight
            if entry is None or not Q.is_cancellable(entry.cmd):
                return False
            hook = getattr(self.device_session, "abort", None)
            if hook is None:
                return False
            self._aborted = True
            try:
                took = hook()
            except Exception:
                log.exception("device abort() failed")
                took = None
            if took is False:                   # the driver had nothing in flight to cancel
                self._aborted = False
                return False
            return True

    def shutdown(self, timeout_ms: int = 2000, abort: bool = False) -> bool:
        """Stop and join. True when the thread has ended; False when the join timed out and the worker was parked.

        Order: close the queue (queued tickets are cancelled, later submits refused), optionally `abort()`, let
        the in-flight op end, the worker closes the device on its way out, then `wait(timeout_ms)`.
        """
        if QThread.currentThread() is self:
            raise RuntimeError("shutdown() from the worker thread would wait for itself")
        self.queue.close()
        if abort:
            self.abort()
        if not self.isRunning():
            self._close_device()                # never started, or already gone: nothing else will close it
            return True
        if self.wait(timeout_ms):
            reap_orphans()
            return True
        log.warning("hardware worker still running after %s ms: parked in _ORPHANS", timeout_ms)
        if self not in _ORPHANS:
            _ORPHANS.append(self)
        return False

    # ----- worker thread -----
    def run(self) -> None:
        self.thread_ident = threading.get_ident()
        try:
            run_loop(self)
        finally:
            self.queue.close()                  # a late submit is refused instead of waiting for a dead thread
            self._close_device()

    def execute(self, entry: Q.Entry) -> None:
        cmd, sid = entry.cmd, entry.session
        starts = isinstance(cmd, (C.Connect, C.ConnectOneRom))
        with self._lock:
            self._inflight, self._aborted = entry, False
        self.busy_changed.emit(True, type(cmd).__name__, Q.is_cancellable(cmd))
        result = failure = None
        try:
            if starts and self.device_session.device is not None:
                self._close_device()            # a connect over an open link: release the old one first
                self.session_id = None
            result = self.device_session.execute(
                cmd, progress=lambda done, total, text: self._progress(entry, done, total, text))
        except BaseException as e:              # BaseException: slice 3's OperationCancelled is one
            log.debug("hardware command %s failed", type(cmd).__name__, exc_info=True)
            failure = HwFailure.from_exception(e)
            if type(cmd) not in _HANDLERS:      # a programming error, not a dead device
                failure = dataclasses.replace(failure, fatal=False)
        try:
            with self._lock:
                aborted, self._inflight = self._aborted, None
            ok = failure is None
            if ok and starts:
                self.queue.set_session(sid)
                self.session_id = sid
            elif ok and isinstance(cmd, C.Disconnect):
                self.session_id = None
            ends = aborted or (not ok and failure.fatal)
            lost, cancelled = None, []
            if ends:
                had_session = self.session_id is not None
                lost = self._close_device()     # close, and empty the queue, before anyone is told: a handler
                self.session_id = None          # that reacts to the failure must not race the clearing
                cancelled = self.queue.remove(session=sid)
            for t in entry.tickets:
                if _settle(t, result, failure):
                    (self.result if ok else self.failed).emit(t)
            for e in cancelled:
                for t in e.tickets:
                    self._dropped(t, Q.CANCELLED)
            if ends:
                if had_session:
                    gone = failure or HwFailure("The operation was abandoned.", "OperationCancelled", fatal=True)
                    self.link_lost.emit(sid, gone, lost)
        finally:
            self.queue.done(entry)
            self.busy_changed.emit(False, "", False)
            if not self.queue.busy:
                self.idle.emit()

    def _progress(self, entry: Q.Entry, done: float, total: int, text: str) -> None:
        for ticket in entry.tickets:
            self.progress.emit(ticket, int(done), int(total), text)

    def crashed(self, entry: Q.Entry) -> None:
        """The loop itself failed on `entry` (a bug here, not a device error): do not leave its tickets pending."""
        failure = HwFailure("Internal error in the hardware worker.", "InternalError", fatal=True)
        for t in entry.tickets:
            if _settle(t, None, failure):
                self.failed.emit(t)
        with self._lock:
            self._inflight = None
        try:
            self.queue.done(entry)
        except RuntimeError:
            pass

    def _dropped(self, ticket, reason: str) -> None:
        if _settle(ticket, None, refusal(reason)):
            self.failed.emit(ticket)

    def _close_device(self):
        """Close the device if there is one. Returns the `Disconnected` facts, None when nothing was open."""
        sess = self.device_session
        if sess.device is None:
            return None
        try:
            return sess.disconnect(C.Disconnect())
        except Exception:
            log.exception("closing the device failed")
            sess.device, sess.sync = None, None
            return None


def run_loop(worker: HardwareWorker) -> None:
    """The worker's loop as a plain function of the worker, so it runs under any carrier (QThread.run, or a
    daemon `threading.Thread` should the exit experiment of design D2 ever call for one)."""
    while True:
        entry = worker.queue.take()
        if entry is None:
            return
        try:
            worker.execute(entry)
        except Exception:
            log.exception("hardware worker failed on %s", type(entry.cmd).__name__)
            worker.crashed(entry)
