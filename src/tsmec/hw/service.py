"""`HardwareService`: the one door the GUI uses to reach the Ostrich and One ROM (S7 slice 1).

The window submits a command and handles the outcome; it never calls the device. In this slice the executor is
inline: `submit` runs the command on the calling thread, delivers the result or failure to the callbacks before it
returns, and emits `result` or `failed`. So a call site behaves exactly as the direct call did. A later slice puts
a worker thread behind the same interface (docs/design/s7-hardware-worker.md); nothing here starts a thread.
"""
from __future__ import annotations

import itertools
import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal

from .commands import DeviceInfo, HwFailure
from .session import DeviceSession

log = logging.getLogger(__name__)


class HwError(Exception):
    """Raised by `run_blocking` when the command failed. `failure` has the details; `str()` is the driver's text."""

    def __init__(self, failure: HwFailure):
        super().__init__(failure.message)
        self.failure = failure


class Ticket:
    """One submitted command and its outcome. Resolved exactly once."""

    def __init__(self, ident: int, cmd):
        self.id, self.cmd = ident, cmd
        self.done, self.result, self.failure = False, None, None
        self.on_result = self.on_failure = None     # set by `submit`; run once the ticket is resolved


class InlineExecutor:
    """Runs each command on the calling thread and reports the outcome.

    The executor interface: `run(session, ticket)` resolves the ticket before it returns (and returns a falsy
    value), or arranges for it to be resolved later and returns True ("deferred"); a deferred executor then calls
    `service._finish(ticket)` on the GUI thread. An executor may also have `attach(service)`, called once, and
    `wait(ticket)`, which `run_blocking` uses for a deferred ticket (`hw/threaded.py`, S7 slice 2).
    """

    def run(self, session: DeviceSession, ticket: Ticket) -> None:
        try:
            ticket.result = session.execute(ticket.cmd)
        except Exception as e:
            log.debug("hardware command %s failed", type(ticket.cmd).__name__, exc_info=True)
            ticket.failure = HwFailure.from_exception(e)
        ticket.done = True


class HardwareService(QObject):
    result = Signal(object)         # the resolved Ticket, on success
    failed = Signal(object)         # the resolved Ticket, on failure
    progress = Signal(object, int, int, str)  # ticket, completed, total, human label
    busy_changed = Signal(bool, str, bool)    # busy, command label, cancellable
    idle = Signal()

    def __init__(self, parent=None, executor=None):
        super().__init__(parent)
        self.session = DeviceSession()
        self.executor = executor or InlineExecutor()
        self._ids = itertools.count(1)
        attach = getattr(self.executor, "attach", None)
        if attach is not None:
            attach(self)
        executor_busy = getattr(self.executor, "busy_changed", None)
        if executor_busy is not None:
            executor_busy.connect(self.busy_changed)
        executor_idle = getattr(self.executor, "idle", None)
        if executor_idle is not None:
            executor_idle.connect(self.idle)

    @classmethod
    def for_device(cls, dev, parent=None) -> HardwareService:
        """A service around a device that is already open (a dialog handed one, a test built one)."""
        svc = cls(parent)
        svc.device = dev
        return svc

    # ----- the device, as far as the GUI may know it -----
    @property
    def device(self):
        return self.session.device

    @device.setter
    def device(self, dev):
        self.session.device, self.session.sync = dev, None

    @property
    def connected(self) -> bool:
        return self.session.device is not None

    def info(self) -> DeviceInfo | None:
        """A copy of the device's name, version and capabilities now; None when nothing is connected."""
        dev = self.session.device
        return None if dev is None else DeviceInfo.of(dev)

    # ----- commands -----
    def submit(self, cmd, on_result: Callable | None = None, on_failure: Callable | None = None) -> Ticket:
        """Run `cmd`. `on_result(result)` or `on_failure(HwFailure)` is called before this returns (inline), or
        later on the GUI thread when the executor defers the ticket."""
        ticket = Ticket(next(self._ids), cmd)
        ticket.on_result, ticket.on_failure = on_result, on_failure
        if not self.executor.run(self.session, ticket):
            self._finish(ticket)
        return ticket

    def _finish(self, ticket: Ticket) -> None:
        """Deliver a resolved ticket: its callback, then the `result` or `failed` signal."""
        if ticket.failure is None:
            if ticket.on_result:
                ticket.on_result(ticket.result)
            self.result.emit(ticket)
        else:
            if ticket.on_failure:
                ticket.on_failure(ticket.failure)
            self.failed.emit(ticket)

    def run_blocking(self, cmd):
        """Run `cmd` and return its result, or raise `HwError`. For flows that need the answer before they go on
        (a modal dialog, a BIN write); a threaded executor will spin a local event loop here instead."""
        ticket = self.submit(cmd)
        if not ticket.done:                 # a deferred executor: spin a local event loop until it resolves
            self.executor.wait(ticket)
        if ticket.failure is not None:
            raise HwError(ticket.failure)
        return ticket.result

    def shutdown(self, timeout_ms: int = 2000) -> bool:
        """Stop the executor's thread, if it has one. True when nothing is left running."""
        stop = getattr(self.executor, "shutdown", None)
        return True if stop is None else stop(timeout_ms)
