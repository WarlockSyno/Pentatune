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


class InlineExecutor:
    """Runs each command on the calling thread and reports the outcome."""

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

    def __init__(self, parent=None, executor=None):
        super().__init__(parent)
        self.session = DeviceSession()
        self.executor = executor or InlineExecutor()
        self._ids = itertools.count(1)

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
        """Run `cmd`. `on_result(result)` or `on_failure(HwFailure)` is called before this returns (inline)."""
        ticket = Ticket(next(self._ids), cmd)
        self.executor.run(self.session, ticket)
        if ticket.failure is None:
            if on_result:
                on_result(ticket.result)
            self.result.emit(ticket)
        else:
            if on_failure:
                on_failure(ticket.failure)
            self.failed.emit(ticket)
        return ticket

    def run_blocking(self, cmd):
        """Run `cmd` and return its result, or raise `HwError`. For flows that need the answer before they go on
        (a modal dialog, a BIN write); a threaded executor will spin a local event loop here instead."""
        ticket = self.submit(cmd)
        if ticket.failure is not None:
            raise HwError(ticket.failure)
        return ticket.result
