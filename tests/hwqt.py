"""Qt helpers for the hardware worker tests (S7 slice 2): receive signals on the GUI thread, wait without sleeping.

`Collector` is a QObject living in the test (GUI) thread whose bound-method slots receive a worker's or an
executor's signals, so delivery is queued and the slot runs on the GUI thread. `wait_until` runs a local event
loop until a predicate on the collected events holds; a single-shot timer is only the failure backstop.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QEventLoop, QObject, QTimer, Slot

BACKSTOP_MS = 60_000


class Collector(QObject):
    def __init__(self, source):
        super().__init__()
        self.events: list[tuple] = []
        self.threads: set[int] = set()          # threads the slots ran on (must be just the GUI thread)
        self._loop: QEventLoop | None = None
        self._pred = None
        source.result.connect(self._ok)
        source.failed.connect(self._fail)
        source.link_lost.connect(self._lost)
        source.busy_changed.connect(self._busy)
        source.idle.connect(self._idle)

    def _add(self, ev: tuple) -> None:
        self.threads.add(threading.get_ident())
        self.events.append(ev)
        if self._loop is not None and self._pred(self.events):
            self._loop.quit()

    @Slot(object)
    def _ok(self, ticket):
        self._add(("ok", ticket))

    @Slot(object)
    def _fail(self, ticket):
        self._add(("fail", ticket))

    @Slot(int, object, object)
    def _lost(self, session, failure, disconnected):
        self._add(("lost", session, failure, disconnected))

    @Slot(bool, str, bool)
    def _busy(self, busy, label, cancellable):
        self._add(("busy", busy, label, cancellable))

    @Slot()
    def _idle(self):
        self._add(("idle",))

    # ----- reading -----
    def kinds(self, kind: str) -> list[tuple]:
        return [e for e in self.events if e[0] == kind]

    def resolved(self) -> list:
        """Tickets in the order their ok/fail signal reached the GUI thread."""
        return [e[1] for e in self.events if e[0] in ("ok", "fail")]

    def wait_until(self, pred, backstop_ms: int = BACKSTOP_MS) -> None:
        if pred(self.events):
            return
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        self._loop, self._pred = loop, pred
        timer.start(backstop_ms)
        try:
            loop.exec()
        finally:
            timer.stop()
            self._loop = self._pred = None
        assert pred(self.events), f"timed out waiting; events so far: {self.events!r}"

    def wait_resolved(self, *tickets) -> None:
        """Until every ticket's ok/fail signal has arrived on this thread."""
        self.wait_until(lambda ev: all(any(e[0] in ("ok", "fail") and e[1] is t for e in ev) for t in tickets))

    def wait_kind(self, kind: str, count: int = 1) -> None:
        self.wait_until(lambda ev: sum(1 for e in ev if e[0] == kind) >= count)


def run_zero_timers(n: int) -> int:
    """Run the GUI event loop through `n` self-reposting zero-delay timer events; returns how many ran. Proves
    the loop is not blocked, without looking at a clock."""
    loop = QEventLoop()
    count = 0

    def tick():
        nonlocal count
        count += 1
        if count >= n:
            loop.quit()
        else:
            QTimer.singleShot(0, tick)
    QTimer.singleShot(0, tick)
    loop.exec()
    return count


def wait_for(signals, pred, backstop_ms: int = BACKSTOP_MS) -> None:
    """Run a local event loop until `pred()` holds, re-checking it after each of `signals` (bound to GUI-thread
    emitters, so the checks run on this thread); a single-shot timer is only the failure backstop."""
    if pred():
        return
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)

    def check(*_args):
        if pred():
            loop.quit()
    for sg in signals:
        sg.connect(check)
    timer.start(backstop_ms)
    try:
        loop.exec()
    finally:
        timer.stop()
        for sg in signals:
            sg.disconnect(check)
    assert pred(), "timed out waiting for the condition"
