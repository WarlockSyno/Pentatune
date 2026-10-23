"""`ThreadedExecutor`: the threaded carrier for `HardwareService` (S7 slice 2; selected by the window in slice 4a).

Plugs into `HardwareService(executor=ThreadedExecutor())`. The default window does not use it. `app/main.py` creates
one only when `TSMEC_HW_THREADED=1` is set (slice 4a, experimental; design section 8.10), and that is the only module
outside this package that names it (a test pins that).

Contract difference from `InlineExecutor`: `run()` returns True ("deferred") right away; the ticket is resolved
on the worker thread, and the executor, which lives in the GUI thread, hands it back through a queued signal so the
service delivers the callbacks and `result`/`failed` signals on the GUI thread, never inside `submit`.

The executor owns the numbering the worker needs: a new session id at every `Connect`, a new `bind_gen` at every
`Bind`; later commands carry the current ones, so a command submitted for a dead session or an old tune is dropped
by the queue rather than run.

The thread starts on the first command and then lives until `shutdown()` (the design starts a thread per
connection; one thread for the executor's life avoids a restart race and costs nothing while idle). A window that
never touches hardware never starts one.

While a service uses this executor, `service.device`, `connected` and `info()` read the session object that the
worker thread is mutating: fine for a test or a diagnostic print, not an interface (the window keeps the
`DeviceInfo` of the `Connected` result instead, slice 4a, and a test fails if it reads those three).
"""
from __future__ import annotations

import logging

from PySide6.QtCore import QEventLoop, QObject, Qt, Signal, Slot

from . import commands as C
from . import queue as Q
from .worker import HardwareWorker, refusal

log = logging.getLogger(__name__)


class ThreadedExecutor(QObject):
    link_lost = Signal(int, object, object)     # the worker's, relayed to the GUI thread
    busy_changed = Signal(bool, str, bool)
    idle = Signal()

    def __init__(self, parent=None, cap: int = Q.CAP):
        super().__init__(parent)
        self._cap = cap
        self._service = None
        self._worker: HardwareWorker | None = None
        self._session_seq = 0
        self._current_session = 0
        self._bind_gen = 0
        self._progress_generation = 0  # invalidated immediately by connect, bind and disconnect
        self._closed = False
        self._loops: list[QEventLoop] = []

    # ----- the executor interface -----
    def attach(self, service) -> None:
        self._service = service

    @property
    def worker(self) -> HardwareWorker | None:
        return self._worker

    @property
    def busy(self) -> bool:
        """An op is in flight or something waits for the worker (False before the first command). A snapshot: it can
        change the moment after it is read, so it is for a hint to the user, never a decision."""
        w = self._worker
        return w is not None and w.queue.busy

    @property
    def current_session(self) -> int:
        """The id the last `Connect` started (0: none yet). Read on the GUI thread, which is where it is set."""
        return self._current_session

    @property
    def progress_generation(self) -> int:
        """Generation of progress still relevant to the GUI; link/tune changes bump it before queueing work."""
        return self._progress_generation

    def run(self, session, ticket) -> bool:
        """Queue `ticket.cmd` for the worker. True: the ticket resolves later, through `_resolved`."""
        if self._closed:
            self._settle_closed(ticket)
            return False
        cmd = ticket.cmd
        if isinstance(cmd, (C.Connect, C.ConnectOneRom)):
            self._session_seq += 1
            self._current_session = self._session_seq
            self._progress_generation += 1
        elif isinstance(cmd, C.Bind):
            self._bind_gen += 1
            self._progress_generation += 1
        elif isinstance(cmd, C.Disconnect):
            self._progress_generation += 1
        ticket.session = self._current_session
        ticket.bind_gen = self._bind_gen
        ticket.progress_generation = self._progress_generation
        worker = self._ensure_worker(session)
        worker.submit(ticket, cmd, self._current_session, self._bind_gen)
        return True

    def wait(self, ticket) -> None:
        """Spin a local event loop until `ticket` is resolved (what `run_blocking` needs). User input is
        excluded, and the loop ends if the worker thread is gone, failing the ticket instead of hanging."""
        while not ticket.done:
            worker = self._worker
            if self._closed or worker is None or not worker.isRunning():     # closed: a stop timed out under us
                self._settle_closed(ticket)
                return
            loop = QEventLoop()
            self._loops.append(loop)
            try:
                loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            finally:
                self._loops.remove(loop)

    def abort(self) -> bool:
        return self._worker.abort() if self._worker is not None else False

    def shutdown(self, timeout_ms: int = 2000, abort: bool = False) -> bool:
        """Stop the worker and join it (see `HardwareWorker.shutdown`). Later submits fail as `Closed`; results
        still in the signal queue are not delivered to the service."""
        self._closed = True
        ok = self._worker.shutdown(timeout_ms, abort) if self._worker is not None else True
        for loop in list(self._loops):
            loop.quit()
        return ok

    # ----- internals -----
    def _ensure_worker(self, session) -> HardwareWorker:
        w = self._worker
        if w is None:
            w = HardwareWorker(session, cap=self._cap)
            q = Qt.ConnectionType.QueuedConnection
            w.result.connect(self._resolved, q)
            w.failed.connect(self._resolved, q)
            w.link_lost.connect(self.link_lost, q)
            w.busy_changed.connect(self.busy_changed, q)
            w.idle.connect(self.idle, q)
            w.progress.connect(self._progressed, q)
            self._worker = w
            w.start()
        return w

    def _settle_closed(self, ticket) -> None:
        if not ticket.done:
            ticket.failure, ticket.done = refusal(Q.CLOSED), True

    @Slot(object, int, int, str)
    def _progressed(self, ticket, done: int, total: int, text: str) -> None:
        if (not self._closed and self._service is not None
                and getattr(ticket, "progress_generation", None) == self._progress_generation
                and getattr(ticket, "session", None) == self._current_session):
            self._service.progress.emit(ticket, done, total, text)

    @Slot(object)
    def _resolved(self, ticket) -> None:
        try:
            if not self._closed and self._service is not None:
                self._service._finish(ticket)
        finally:                      # a callback that raises must not leave run_blocking spinning
            for loop in list(self._loops):
                loop.quit()
