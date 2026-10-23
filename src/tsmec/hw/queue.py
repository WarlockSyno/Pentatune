"""The hardware command queue (S7 slice 2): pure Python, one lock, no Qt.

Design: docs/design/s7-hardware-worker.md, sections 2.3 to 2.5. One worker takes entries one at a time, so there
is exactly one op in flight. Three classes are served URGENT, then NORMAL, then LOW, FIFO inside a class.

What the queue decides, so the worker does not have to:

- **Coalescing of live pushes.** A `Push` merges into a queued `Push` of the same session and `bind_gen` when
  nothing but pushes was queued after it (a write or a bank op in between is a barrier: a push must not hop over
  it). The surviving entry keeps its queue position, takes the newer snapshot, becomes manual if either was, and
  keeps every merged ticket as a waiter: all of them receive the survivor's one result. An in-flight push is never
  touched (it is no longer in the queue), a new push queues behind it.
- **Never merged:** full writes, bank ops, reads other than `GetBanks`, `OneRomCommit`, `Connect`, `Disconnect`, and anything not named
  in this module. Two `WriteRom` are two entries.
- **Supersession.** `Bind` drops queued pushes and replaces an older queued `Bind` of the same bind generation
  (those tickets become waiters of the new one; a `Bind` of an older generation is a different tune and is
  dropped as superseded). `Disconnect` drops everything queued for its session. A newer `SetEmulationBank` for a
  different bank drops the older one (last intent wins; the older ticket is told it was superseded, it is NOT
  given the newer bank's success), with one exception: a PANIC (`SetEmulationBank.panic`) is never replaced by a
  switch that is not one, which is queued behind it and runs after it; a PANIC drops the queued switches that are
  not PANICs (`_submit_switch`). A `TraceStart` drops a queued `TraceStop` and vice versa. A `TracePoll` (LOW)
  is refused while anything else is queued and dropped when anything else arrives.
- **Staleness.** Every command carries a `session` id and `Bind`/`Push` a `bind_gen`. Once the queue has seen
  session N, commands for an older session are stale; once it has seen bind_gen G, binds and pushes with a lower
  one are stale. Stale entries are dropped with reason `superseded`, never executed.
- **Cap.** At most `CAP` NORMAL entries. The 17th is refused (`full`). URGENT and LOW are exempt (PANIC must get
  in; LOW holds at most one), and so are the link-control commands `Connect`, `ConnectOneRom`, `Disconnect` and
  `Bind` (a full queue must not lock out the way to reset it). Merging never grows the queue.

Tickets are opaque to the queue. Every ticket handed to `submit` ends in exactly one of: refused by `submit`
(`Submission.accepted` False), reported once through `on_dropped(ticket, reason)`, or returned inside an `Entry`
from `take` (the caller then resolves it). `on_dropped` is called outside the lock, from whichever thread caused
the drop.
"""
from __future__ import annotations

import dataclasses
import enum
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from . import commands as C

CAP = 16

SUPERSEDED = "superseded"       # replaced, or made stale by a newer session / bind
CANCELLED = "cancelled"         # removed because the session ended or the queue closed
CLOSED = "closed"               # refused: the queue is closed
FULL = "full"                   # refused: hardware busy (cap)
DROPPED = "dropped"             # refused: a low-priority poll while other work is waiting


class Priority(enum.IntEnum):
    URGENT = 0
    NORMAL = 1
    LOW = 2


_LINK_CONTROL = (C.Connect, C.ConnectOneRom, C.Disconnect, C.Bind)
_SNAPSHOT = (C.Bind, C.Push)
_UNCANCELLABLE = (C.Push, C.TraceStart, C.TraceStop, C.TracePoll, C.SetEmulationBank, C.OneRomCommit, C.Disconnect)


def priority_of(cmd) -> Priority:
    if isinstance(cmd, C.SetEmulationBank):
        return Priority.URGENT
    if isinstance(cmd, C.TracePoll):
        return Priority.LOW
    return Priority.NORMAL


def is_cancellable(cmd) -> bool:
    """Whether `HardwareWorker.abort()` may interrupt this command (design table 2.3). A live push is an atomic
    unit, and a One ROM flash commit must never be killed."""
    return not isinstance(cmd, _UNCANCELLABLE)


@dataclass
class Entry:
    """One queued command and everyone waiting for its result."""
    cmd: Any
    priority: Priority
    session: int
    bind_gen: int
    tickets: list = field(default_factory=list)


class Submission(NamedTuple):
    accepted: bool
    reason: str | None = None       # why it was refused
    merged: bool = False            # joined an entry that was already queued


class CommandQueue:
    def __init__(self, on_dropped: Callable[[Any, str], None] | None = None, cap: int = CAP):
        self._cv = threading.Condition(threading.Lock())
        self._lists: dict[Priority, list[Entry]] = {p: [] for p in Priority}
        self._on_dropped = on_dropped
        self._cap = cap
        self._inflight: Entry | None = None
        self._closed = False
        self.session = 0            # highest session id started
        self.bind_gen = 0           # highest bind generation seen

    # ----- inspection -----
    def __len__(self) -> int:
        with self._cv:
            return sum(len(v) for v in self._lists.values())

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def busy(self) -> bool:
        """An op is in flight or something is waiting."""
        with self._cv:
            return self._inflight is not None or any(self._lists.values())

    def queued(self) -> list[Entry]:
        """The waiting entries in the order `take` serves them (copies of the lists, same Entry objects)."""
        with self._cv:
            return [e for p in Priority for e in self._lists[p]]

    # ----- submit -----
    def submit(self, ticket, cmd, session: int, bind_gen: int = 0) -> Submission:
        drops: list[tuple[Entry, str]] = []
        with self._cv:
            sub = self._submit(ticket, cmd, session, bind_gen, drops)
            if sub.accepted:
                self._cv.notify_all()
        self._report(drops)
        return sub

    def _submit(self, ticket, cmd, session, bind_gen, drops) -> Submission:
        if self._closed:
            return Submission(False, CLOSED)
        prio = priority_of(cmd)
        starts_session = isinstance(cmd, (C.Connect, C.ConnectOneRom))
        if session < self.session and not starts_session:
            return Submission(False, SUPERSEDED)
        if isinstance(cmd, _SNAPSHOT):
            if bind_gen < self.bind_gen:
                return Submission(False, SUPERSEDED)
        normal = self._lists[Priority.NORMAL]

        # a poll never waits behind other work
        if prio is Priority.LOW:
            if self._lists[Priority.URGENT] or normal:
                return Submission(False, DROPPED)
            low = self._lists[Priority.LOW]
            if low and low[-1].session == session:
                low[-1].tickets.append(ticket)
                return Submission(True, merged=True)
            low.append(Entry(cmd, prio, session, bind_gen, [ticket]))
            return Submission(True)

        if isinstance(cmd, C.SetEmulationBank):
            return self._submit_switch(ticket, cmd, session, bind_gen, drops)

        # merges: no mutation of anything else, no cap
        target = self._merge_target(cmd, session, bind_gen)
        if target is not None:
            if isinstance(cmd, C.Push):
                cmd = dataclasses.replace(cmd, manual=cmd.manual or target.cmd.manual)
            target.cmd = cmd
            target.tickets.append(ticket)
            return Submission(True, merged=True)

        if prio is Priority.NORMAL and not isinstance(cmd, _LINK_CONTROL) and len(normal) >= self._cap:
            return Submission(False, FULL)

        # from here the command is queued as its own entry; drop what it supersedes
        if self._lists[Priority.LOW]:
            self._drop(self._lists[Priority.LOW], lambda e: True, SUPERSEDED, drops)
        if isinstance(cmd, _SNAPSHOT) and bind_gen > self.bind_gen:
            self.bind_gen = bind_gen
            for lst in self._lists.values():
                self._drop(lst, lambda e: isinstance(e.cmd, _SNAPSHOT) and e.bind_gen < bind_gen, SUPERSEDED, drops)
        waiters = [ticket]
        if isinstance(cmd, C.Bind):
            self._drop(normal, lambda e: isinstance(e.cmd, C.Push) and e.session == session, SUPERSEDED, drops)
            older = [e for e in normal if isinstance(e.cmd, C.Bind) and e.session == session]
            for e in older:
                normal.remove(e)
                waiters = e.tickets + waiters           # the replaced Bind's tickets get the new Bind's result
        elif isinstance(cmd, C.Disconnect):
            for lst in self._lists.values():
                self._drop(lst, lambda e: e.session == session, SUPERSEDED, drops)
        elif isinstance(cmd, (C.TraceStart, C.TraceStop)):
            opposite = C.TraceStop if isinstance(cmd, C.TraceStart) else C.TraceStart
            self._drop(normal, lambda e: isinstance(e.cmd, opposite) and e.session == session, SUPERSEDED, drops)
        self._lists[prio].append(Entry(cmd, prio, session, bind_gen, waiters))
        return Submission(True)

    def _submit_switch(self, ticket, cmd: C.SetEmulationBank, session, bind_gen, drops) -> Submission:
        """Queue a bank switch. The rule (design 8.11.2): a PANIC is never replaced, dropped or overtaken by a switch
        that is not one.

        - A PANIC drops every queued switch of its session that is not a PANIC (the newest intent is the safety
          action: an A/B or a Back to the working bank asked for before it never runs), and joins an equal queued
          PANIC as another waiter. A queued PANIC that differs (another bank, or another `check`) is older
          information and is replaced: some PANIC still runs, with the newer check.
        - A switch that is not a PANIC replaces the queued switches of its session that are not PANICs (last intent
          wins) and joins an equal one. It never touches a PANIC and is queued behind it, so a Back to the working
          bank asked for after a PANIC runs after it, in order.
        """
        urgent = self._lists[Priority.URGENT]

        def mine(e: Entry) -> bool:
            return isinstance(e.cmd, C.SetEmulationBank) and e.session == session
        if cmd.panic:
            self._drop(urgent, lambda e: mine(e) and not e.cmd.panic, SUPERSEDED, drops)
        twin = next((e for e in urgent if mine(e) and e.cmd == cmd), None)
        if twin is not None:
            twin.tickets.append(ticket)
            return Submission(True, merged=True)
        if cmd.panic:
            self._drop(urgent, lambda e: mine(e) and e.cmd.panic, SUPERSEDED, drops)
        else:
            self._drop(urgent, lambda e: mine(e) and not e.cmd.panic, SUPERSEDED, drops)
        if self._lists[Priority.LOW]:
            self._drop(self._lists[Priority.LOW], lambda e: True, SUPERSEDED, drops)
        urgent.append(Entry(cmd, Priority.URGENT, session, bind_gen, [ticket]))
        return Submission(True)

    def _merge_target(self, cmd, session, bind_gen) -> Entry | None:
        if not isinstance(cmd, (C.Push, C.GetBanks)):
            return None
        normal = self._lists[Priority.NORMAL]
        if not normal:
            return None
        last = normal[-1]                           # anything else queued after a match is a barrier
        if type(last.cmd) is not type(cmd) or last.session != session:
            return None
        if isinstance(cmd, C.Push):
            return last if last.bind_gen == bind_gen else None
        return last if last.cmd == cmd else None

    @staticmethod
    def _drop(lst: list[Entry], pred: Callable[[Entry], bool], reason: str, out: list) -> None:
        for e in [e for e in lst if pred(e)]:
            lst.remove(e)
            out.append((e, reason))

    def _report(self, drops) -> None:
        if self._on_dropped is None:
            return
        for entry, reason in drops:
            for t in entry.tickets:
                self._on_dropped(t, reason)

    # ----- take / done -----
    def _stale(self, e: Entry) -> bool:
        if e.session < self.session and not isinstance(e.cmd, (C.Connect, C.ConnectOneRom)):
            return True
        return isinstance(e.cmd, _SNAPSHOT) and e.bind_gen < self.bind_gen

    def take(self, timeout: float | None = None) -> Entry | None:
        """The next entry, blocking until there is one. None when the queue is closed, or when `timeout` seconds
        pass (use 0 to poll). The entry stays in flight until `done(entry)`; only one may be."""
        while True:
            drops: list[tuple[Entry, str]] = []
            with self._cv:
                if self._closed:
                    return None
                if self._inflight is not None:
                    raise RuntimeError("take() while an entry is in flight: one op at a time")
                got = None
                for p in Priority:
                    lst = self._lists[p]
                    while lst:
                        e = lst.pop(0)
                        if self._stale(e):
                            drops.append((e, SUPERSEDED))
                            continue
                        got = e
                        break
                    if got is not None:
                        break
                if got is not None:
                    self._inflight = got
                elif not drops:
                    if timeout is not None and timeout <= 0:
                        return None
                    if not self._cv.wait(timeout) and timeout is not None:
                        return None
            self._report(drops)
            if got is not None:
                return got

    def done(self, entry: Entry) -> None:
        with self._cv:
            if self._inflight is not entry:
                raise RuntimeError("done() for an entry that is not in flight")
            self._inflight = None
            self._cv.notify_all()

    # ----- session control -----
    def set_session(self, session: int) -> None:
        """A `Connect` succeeded: commands queued for older sessions are stale and go now."""
        drops: list[tuple[Entry, str]] = []
        with self._cv:
            self.session = max(self.session, session)
            for lst in self._lists.values():
                self._drop(lst, lambda e: self._stale(e), SUPERSEDED, drops)
        self._report(drops)

    def clear(self, session: int | None = None, reason: str = CANCELLED) -> int:
        """Drop every queued entry (of one session, or all). Returns how many tickets were dropped."""
        drops: list[tuple[Entry, str]] = []
        with self._cv:
            for lst in self._lists.values():
                self._drop(lst, lambda e: session is None or e.session == session, reason, drops)
        self._report(drops)
        return sum(len(e.tickets) for e, _ in drops)

    def remove(self, session: int | None = None) -> list[Entry]:
        """Take every queued entry (of one session, or all) out WITHOUT reporting it; the caller reports the
        tickets (`on_dropped` is not called). For a failure path that must empty the queue before it tells anyone."""
        drops: list[tuple[Entry, str]] = []
        with self._cv:
            for lst in self._lists.values():
                self._drop(lst, lambda e: session is None or e.session == session, CANCELLED, drops)
        return [e for e, _ in drops]

    def close(self) -> None:
        """Refuse new submits, drop everything queued (`cancelled`) and wake a blocked `take` (it returns None)."""
        drops: list[tuple[Entry, str]] = []
        with self._cv:
            self._closed = True
            for lst in self._lists.values():
                self._drop(lst, lambda e: True, CANCELLED, drops)
            self._cv.notify_all()
        self._report(drops)
