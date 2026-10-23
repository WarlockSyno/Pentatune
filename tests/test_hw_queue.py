"""The hardware command queue (S7 slice 2): priority, coalescing, supersession, staleness, cap. Pure Python,
no Qt, no real waiting (blocking `take` is only used with a releasing partner and a join backstop)."""
import random
import threading

import pytest

from tsmec.hw import commands as C
from tsmec.hw import queue as Q
from tsmec.hw.queue import CommandQueue, Priority


class Rec:
    """Collects every `on_dropped` call: (ticket, reason)."""

    def __init__(self):
        self.calls = []

    def __call__(self, ticket, reason):
        self.calls.append((ticket, reason))

    def reasons(self):
        return {t: r for t, r in self.calls}


def make(**kw):
    rec = Rec()
    return CommandQueue(on_dropped=rec, **kw), rec


def push(n, manual=False):
    return C.Push(bytes([n]), (), manual)


def drain(q):
    """Take everything that is queued, in service order. Returns the entries."""
    out = []
    while (e := q.take(0)) is not None:
        out.append(e)
        q.done(e)
    return out


# ----- priority and order -----
def test_fifo_inside_a_class_and_urgent_normal_low_across_classes():
    q, _ = make()
    q.submit("w1", C.WriteRom(b"1", 0), 1)
    q.submit("r1", C.ReadRom(), 1)
    q.submit("w2", C.WriteRom(b"2", 0), 1)
    q.submit("panic", C.SetEmulationBank(0), 1)
    assert [e.tickets for e in drain(q)] == [["panic"], ["w1"], ["r1"], ["w2"]]


def test_low_class_is_served_last_and_alone():
    q, _ = make()
    assert q.submit("poll", C.TracePoll(), 1).accepted
    assert [e.tickets for e in drain(q)] == [["poll"]]


def test_a_poll_is_refused_while_other_work_waits():
    q, rec = make()
    q.submit("w", C.WriteRom(b"1", 0), 1)
    s = q.submit("poll", C.TracePoll(), 1)
    assert (s.accepted, s.reason) == (False, Q.DROPPED) and len(q) == 1 and rec.calls == []


def test_a_queued_poll_is_dropped_when_other_work_arrives_and_polls_merge():
    q, rec = make()
    q.submit("p1", C.TracePoll(), 1)
    assert q.submit("p2", C.TracePoll(), 1).merged and len(q) == 1
    q.submit("w", C.WriteRom(b"1", 0), 1)
    assert rec.calls == [("p1", Q.SUPERSEDED), ("p2", Q.SUPERSEDED)] and len(q) == 1


def test_only_one_op_is_in_flight():
    q, _ = make()
    q.submit("a", C.ReadRom(), 1)
    q.submit("b", C.ReadRom(), 1)
    e = q.take(0)
    with pytest.raises(RuntimeError, match="in flight"):
        q.take(0)
    with pytest.raises(RuntimeError):
        q.done(Q.Entry(C.ReadRom(), Priority.NORMAL, 1, 0, []))
    q.done(e)
    assert q.take(0).tickets == ["b"]


def test_take_with_nothing_queued_returns_none_without_waiting():
    q, _ = make()
    assert q.take(0) is None and not q.busy


# ----- coalescing of live pushes -----
def test_queued_pushes_become_one_entry_with_the_last_snapshot_and_every_ticket():
    q, rec = make()
    q.submit("hold", C.ReadRom(), 1)
    first = q.take(0)                                  # the op in flight; the pushes queue behind it
    subs = [q.submit(f"p{i}", push(i), 1, bind_gen=1) for i in range(5)]
    assert [s.merged for s in subs] == [False, True, True, True, True] and len(q) == 1
    q.done(first)
    (e,) = drain(q)
    assert e.cmd.cal == bytes([4]) and e.tickets == [f"p{i}" for i in range(5)] and rec.calls == []


def test_a_merged_push_keeps_the_queue_position_of_the_first():
    q, _ = make()
    q.submit("p0", push(0), 1)
    q.submit("w", C.WriteRom(b"1", 0), 1)
    q.submit("p1", push(1), 1)                         # a barrier (the write) sits between: no hop
    assert [(e.cmd.__class__.__name__, e.tickets) for e in q.queued()] == \
        [("Push", ["p0"]), ("WriteRom", ["w"]), ("Push", ["p1"])]


def test_a_manual_push_makes_the_survivor_manual_in_either_order():
    q, _ = make()
    q.submit("a", push(1), 1)
    q.submit("b", push(2, manual=True), 1)
    q.submit("c", push(3), 1)
    (e,) = drain(q)
    assert e.cmd.manual is True and e.cmd.cal == bytes([3])
    q.submit("d", push(4), 1)
    assert drain(q)[0].cmd.manual is False


def test_a_newer_bind_generation_drops_the_older_push():
    q, rec = make()
    q.submit("a", push(1), 1, bind_gen=1)
    assert not q.submit("b", push(2), 1, bind_gen=2).merged       # newer bind: the older push goes
    assert rec.reasons() == {"a": Q.SUPERSEDED}
    q.set_session(2)
    assert rec.reasons() == {"a": Q.SUPERSEDED, "b": Q.SUPERSEDED}
    q.submit("c", push(3), 2, bind_gen=2)
    q.submit("d", push(4), 2, bind_gen=2)
    assert [e.tickets for e in q.queued()] == [["c", "d"]]


@pytest.mark.parametrize("cmd", [
    C.WriteRom(b"1", 0), C.WriteBank(1, b"1"), C.CopyBank(0, 1), C.ReadRom(), C.ReadRom(work_bank=0),
    C.ReadBank(1), C.CheckBanks((1, 2)), C.OneRomCommit(b"1"), C.Connect(), C.ConnectOneRom(),
    C.ScanPorts(), C.HardwareCheck(None),
], ids=lambda c: type(c).__name__)
def test_these_are_never_merged(cmd):
    q, rec = make()
    assert not q.submit("a", cmd, 1).merged and not q.submit("b", cmd, 1).merged
    assert [e.tickets for e in drain(q)] == [["a"], ["b"]] and rec.calls == []


def test_a_push_between_two_writes_stays_between_them():
    q, _ = make()
    q.submit("w1", C.WriteRom(b"1", 0), 1)
    q.submit("p", push(1), 1)
    q.submit("w2", C.WriteRom(b"2", 0), 1)
    assert [e.tickets for e in drain(q)] == [["w1"], ["p"], ["w2"]]


def test_equal_get_banks_merge_but_not_across_a_barrier():
    q, _ = make()
    q.submit("g1", C.GetBanks(), 1)
    assert q.submit("g2", C.GetBanks(), 1).merged
    assert not q.submit("g3", C.GetBanks(rw=False), 1).merged
    q.submit("r", C.ReadRom(work_bank=0), 1)
    assert not q.submit("g4", C.GetBanks(rw=False), 1).merged
    assert [e.tickets for e in drain(q)] == [["g1", "g2"], ["g3"], ["r"], ["g4"]]


# ----- supersession -----
def test_bind_drops_queued_pushes_but_not_writes_and_replaces_an_older_bind():
    q, rec = make()
    q.submit("p", push(1), 1, bind_gen=1)
    q.submit("w", C.WriteRom(b"1", 0), 1)
    q.submit("b1", C.Bind(0), 1, bind_gen=1)
    assert rec.reasons() == {"p": Q.SUPERSEDED}                         # same generation: the Bind itself drops it
    q.submit("b2", C.Bind(0), 1, bind_gen=2)
    q.submit("b3", C.Bind(0), 1, bind_gen=2)
    assert rec.reasons() == {"p": Q.SUPERSEDED, "b1": Q.SUPERSEDED}     # an older tune's bind is not answered
    assert [e.tickets for e in drain(q)] == [["w"], ["b2", "b3"]]       # a re-bind of the same tune is shared


def test_a_push_queued_after_a_bind_survives_it():
    q, rec = make()
    q.submit("b", C.Bind(0), 1, bind_gen=1)
    q.submit("p", push(1), 1, bind_gen=1)
    assert rec.calls == [] and [e.tickets for e in drain(q)] == [["b"], ["p"]]


def test_disconnect_drops_everything_queued_for_its_session():
    q, rec = make()
    q.submit("w", C.WriteRom(b"1", 0), 1)
    q.submit("c", C.OneRomCommit(b"1"), 1)
    q.submit("panic", C.SetEmulationBank(0), 1)
    q.submit("d", C.Disconnect(), 1)
    assert rec.reasons() == {"w": Q.SUPERSEDED, "c": Q.SUPERSEDED, "panic": Q.SUPERSEDED}
    assert [e.tickets for e in drain(q)] == [["d"]]


def test_disconnect_leaves_a_newer_sessions_connect_alone():
    q, rec = make()
    q.submit("conn2", C.Connect(), 2)
    q.submit("d1", C.Disconnect(), 1)
    assert rec.calls == [] and [e.tickets for e in drain(q)] == [["conn2"], ["d1"]]


def test_a_newer_emulation_bank_replaces_an_older_one_and_the_older_ticket_is_told():
    q, rec = make()
    q.submit("panic", C.SetEmulationBank(0), 1)
    q.submit("ab", C.SetEmulationBank(1), 1)
    assert rec.calls == [("panic", Q.SUPERSEDED)]
    assert [(e.cmd.bank, e.tickets) for e in drain(q)] == [(1, ["ab"])]


def test_the_same_emulation_bank_twice_is_one_switch_with_two_waiters():
    q, rec = make()
    q.submit("a", C.SetEmulationBank(0), 1)
    assert q.submit("b", C.SetEmulationBank(0), 1).merged
    assert rec.calls == [] and [e.tickets for e in drain(q)] == [["a", "b"]]


# ----- a PANIC is never replaced, dropped or overtaken by a switch that is not one (review finding F1) -----
def panic(bank=1, check=None):
    return C.SetEmulationBank(bank, check, panic=True)


def test_a_switch_that_is_not_a_panic_cannot_replace_a_queued_panic_and_runs_after_it():
    q, rec = make()
    q.submit("panic", panic(1), 1)
    s = q.submit("resume", C.SetEmulationBank(0), 1)
    assert s.accepted and not s.merged
    assert rec.calls == []                                           # the PANIC was not dropped, nor was the Resume
    assert [(e.cmd.bank, e.tickets) for e in drain(q)] == [(1, ["panic"]), (0, ["resume"])]       # in order


def test_a_switch_to_the_same_bank_that_is_not_a_panic_is_not_merged_into_a_panic():
    q, rec = make()
    q.submit("panic", panic(1), 1)
    assert not q.submit("plain", C.SetEmulationBank(1), 1).merged
    assert [(e.cmd.panic, e.tickets) for e in drain(q)] == [(True, ["panic"]), (False, ["plain"])]
    q.submit("plain", C.SetEmulationBank(1), 1)
    assert not q.submit("panic", panic(1), 1).merged                 # and the other way round: the plain one goes
    assert rec.calls == [("plain", Q.SUPERSEDED)] and [e.tickets for e in drain(q)] == [["panic"]]


def test_a_panic_replaces_every_queued_switch_that_is_not_one():
    q, rec = make()
    q.submit("ab", C.SetEmulationBank(2), 1)
    q.submit("panic", panic(1), 1)
    assert rec.calls == [("ab", Q.SUPERSEDED)]                       # the older intent is told, the car never visits B
    assert [e.tickets for e in drain(q)] == [["panic"]]


def test_a_panic_asked_again_after_a_resume_drops_the_resume_even_when_it_merges_into_the_first_panic():
    q, rec = make()
    q.submit("p1", panic(1), 1)
    q.submit("resume", C.SetEmulationBank(0), 1)
    s = q.submit("p2", panic(1), 1)                                  # the newest intent is a PANIC, so the car must end on it
    assert s.merged and rec.calls == [("resume", Q.SUPERSEDED)]
    assert [(e.cmd.bank, e.tickets) for e in drain(q)] == [(1, ["p1", "p2"])]


def test_the_same_panic_twice_is_one_switch_with_two_waiters():
    q, rec = make()
    q.submit("a", panic(1), 1)
    assert q.submit("b", panic(1), 1).merged
    assert rec.calls == [] and [e.tickets for e in drain(q)] == [["a", "b"]]


def test_a_later_panic_with_other_information_replaces_the_earlier_panic():
    q, rec = make()
    q.submit("old", panic(1), 1)
    q.submit("new", panic(1, C.BankCheck(b"image", 4, "it's blank")), 1)
    assert rec.calls == [("old", Q.SUPERSEDED)]
    assert [(e.cmd.check is not None, e.tickets) for e in drain(q)] == [(True, ["new"])]


def test_switches_that_are_not_panics_still_replace_each_other_behind_a_panic():
    q, rec = make()
    q.submit("panic", panic(1), 1)
    q.submit("ab", C.SetEmulationBank(2), 1)
    q.submit("resume", C.SetEmulationBank(0), 1)
    assert rec.calls == [("ab", Q.SUPERSEDED)]
    assert [(e.cmd.bank, e.tickets) for e in drain(q)] == [(1, ["panic"]), (0, ["resume"])]


@pytest.mark.parametrize("seed", range(25))
def test_no_panic_is_ever_superseded_except_by_a_later_panic(seed):
    """Random switches, takes and session changes. After every submit the switches of the session hold at most one
    PANIC and it is first (a plain switch is only ever queued behind it); a PANIC that the queue drops as superseded
    has a PANIC submitted after it, in its session."""
    rng = random.Random(seed)
    q, rec = make()
    session, ident = 1, 0
    kind = {}                                                             # ticket -> (is a PANIC, session)
    for _ in range(200):
        roll = rng.random()
        if roll < 0.7:
            ident += 1
            is_panic = rng.random() < 0.4
            cmd = panic(rng.choice([1, 1, 3]), rng.choice([None, C.BankCheck(b"x", 1, "")])) if is_panic \
                else C.SetEmulationBank(rng.choice([0, 2]))
            kind[ident] = (is_panic, session)
            q.submit(ident, cmd, session)
            flags = [e.cmd.panic for e in q.queued() if isinstance(e.cmd, C.SetEmulationBank) and e.session == session]
            assert flags == sorted(flags, reverse=True) and flags.count(True) <= 1, flags
        elif roll < 0.9:
            e = q.take(0)
            if e is not None:
                q.done(e)
        else:
            session += 1
            q.set_session(session)
    for t, reason in rec.calls:
        is_panic, sess = kind[t]
        if is_panic and reason == Q.SUPERSEDED and sess == session:      # (older sessions go stale: not the queue's choice)
            assert any(kind[u][0] and kind[u][1] == sess and u > t for u in kind), f"PANIC {t} dropped by a non-PANIC"



def test_a_poll_is_refused_while_a_switch_is_queued():
    """Mutation M08: if the URGENT list is omitted from the poll guard, a LOW poll queues behind a PANIC."""
    q, rec = make()
    q.submit("panic", panic(1), 1)
    s = q.submit("poll", C.TracePoll(), 1)
    assert (s.accepted, s.reason) == (False, Q.DROPPED) and len(q) == 1 and rec.calls == []
    assert [e.tickets for e in drain(q)] == [["panic"]]


def test_trace_start_and_stop_cancel_each_other_while_queued():
    q, rec = make()
    q.submit("start", C.TraceStart(0x8000, 0x80FF), 1)
    q.submit("stop", C.TraceStop(), 1)
    assert rec.calls == [("start", Q.SUPERSEDED)]
    q.submit("start2", C.TraceStart(0x8000, 0x80FF), 1)
    assert rec.calls[-1] == ("stop", Q.SUPERSEDED) and [e.tickets for e in drain(q)] == [["start2"]]


# ----- staleness -----
def test_set_session_drops_commands_of_older_sessions_but_keeps_connects():
    q, rec = make()
    q.submit("old", C.WriteRom(b"1", 0), 1)
    q.submit("conn", C.Connect(), 1)
    q.submit("new", C.ReadRom(), 2)
    q.set_session(2)
    assert rec.calls == [("old", Q.SUPERSEDED)] and q.session == 2
    assert [e.tickets for e in drain(q)] == [["conn"], ["new"]]


def test_a_command_for_an_older_session_is_refused_at_submit_and_never_taken():
    q, rec = make()
    q.set_session(3)
    s = q.submit("late", C.ReadRom(), 2)
    assert (s.accepted, s.reason) == (False, Q.SUPERSEDED) and len(q) == 0
    assert q.submit("conn", C.Connect(), 2).accepted         # a connect always starts its own session


def test_a_bind_or_push_with_an_older_bind_generation_is_stale():
    q, rec = make()
    q.submit("p", push(1), 1, bind_gen=1)
    q.submit("b", C.Bind(0), 1, bind_gen=2)
    assert rec.reasons() == {"p": Q.SUPERSEDED}
    s = q.submit("p2", push(2), 1, bind_gen=1)
    assert (s.accepted, s.reason) == (False, Q.SUPERSEDED)
    assert q.bind_gen == 2 and q.submit("p3", push(3), 1, bind_gen=2).accepted


def test_an_entry_that_went_stale_while_queued_is_dropped_by_take_not_run():
    q, rec = make()
    q.submit("w", C.WriteRom(b"1", 0), 1)
    q.session = 2                                       # the session moved on without going through set_session
    assert q.take(0) is None and rec.calls == [("w", Q.SUPERSEDED)]


def test_a_push_that_went_stale_by_bind_generation_while_queued_is_dropped_by_take_not_run():
    q, rec = make()
    q.submit("p", push(1), 1, bind_gen=1)
    q.submit("w", C.WriteRom(b"1", 0), 1)
    q.bind_gen = 2                                      # the generation moved on without going through submit
    e = q.take(0)
    assert rec.calls == [("p", Q.SUPERSEDED)] and e.tickets == ["w"]


# ----- the cap -----
def test_the_seventeenth_normal_command_is_refused_and_merges_do_not_count():
    q, rec = make()
    for i in range(Q.CAP):
        assert q.submit(f"w{i}", C.WriteRom(bytes([i]), 0), 1).accepted
    s = q.submit("one too many", C.ReadRom(), 1)
    assert (s.accepted, s.reason) == (False, Q.FULL) and len(q) == Q.CAP and rec.calls == []
    assert q.submit("panic", C.SetEmulationBank(0), 1).accepted          # urgent is exempt
    for cmd in (C.Disconnect(), C.Bind(0)):                              # so is the way to reset the link
        assert q.submit("ctl", cmd, 1, bind_gen=1).accepted


def test_a_push_may_join_a_full_queue_when_it_merges():
    q, _ = make(cap=2)
    q.submit("w", C.WriteRom(b"1", 0), 1)
    q.submit("p1", push(1), 1)
    assert q.submit("p2", push(2), 1).merged
    assert not q.submit("p3", C.ReadRom(), 1).accepted


def test_a_burst_of_pushes_never_grows_the_queue():
    q, _ = make()
    q.submit("hold", C.WriteRom(b"1", 0), 1)
    for i in range(200):
        assert q.submit(i, push(i % 256), 1).accepted
    assert len(q) == 2


# ----- clear / close -----
def test_clear_drops_one_session_with_the_reason_and_counts_tickets():
    q, rec = make()
    q.submit("a", C.WriteRom(b"1", 0), 1)
    q.submit("b", push(1), 1)
    q.submit("c", push(2), 1)
    q.submit("conn", C.Connect(), 2)
    assert q.clear(session=1) == 3
    assert rec.reasons() == {"a": Q.CANCELLED, "b": Q.CANCELLED, "c": Q.CANCELLED} and len(q) == 1


def test_remove_takes_entries_out_without_reporting_them():
    q, rec = make()
    q.submit("a", C.WriteRom(b"1", 0), 1)
    q.submit("b", push(1), 1)
    q.submit("conn", C.Connect(), 2)
    gone = q.remove(session=1)
    assert [e.tickets for e in gone] == [["a"], ["b"]] and rec.calls == [] and len(q) == 1


def test_close_cancels_everything_refuses_new_work_and_wakes_take():
    q, rec = make()
    q.submit("w", C.WriteRom(b"1", 0), 1)
    q.close()
    assert rec.calls == [("w", Q.CANCELLED)] and q.closed
    s = q.submit("x", C.ReadRom(), 1)
    assert (s.accepted, s.reason) == (False, Q.CLOSED) and q.take() is None


def test_a_blocked_take_wakes_on_submit_and_on_close():
    q, _ = make()
    got = []
    t = threading.Thread(target=lambda: got.append(q.take()), daemon=True)
    t.start()
    q.submit("w", C.ReadRom(), 1)
    t.join(30)
    assert not t.is_alive() and got[0].tickets == ["w"]
    q.done(got[0])
    t = threading.Thread(target=lambda: got.append(q.take()), daemon=True)
    t.start()
    q.close()
    t.join(30)
    assert not t.is_alive() and got[1] is None


# ----- classification -----
def test_priority_and_cancellability_tables():
    assert Q.priority_of(C.SetEmulationBank(0)) is Priority.URGENT
    assert Q.priority_of(C.TracePoll()) is Priority.LOW
    assert Q.priority_of(C.WriteRom(b"", 0)) is Priority.NORMAL
    assert Q.priority_of(object()) is Priority.NORMAL
    for c in (push(1), C.OneRomCommit(b""), C.SetEmulationBank(0), C.TraceStart(0, 1), C.TracePoll(), C.Disconnect()):
        assert not Q.is_cancellable(c), c
    for c in (C.Connect(), C.Bind(0), C.ReadRom(), C.WriteRom(b"", 0), C.CopyBank(0, 1), C.CheckBanks((1,))):
        assert Q.is_cancellable(c), c


# ----- the invariant: every ticket is resolved exactly once -----
_MAKERS = [
    lambda r, i: C.WriteRom(bytes([i % 256]), 0), lambda r, i: C.ReadRom(), lambda r, i: C.ReadBank(i % 8),
    lambda r, i: C.Push(bytes([i % 256]), (), bool(i % 2)), lambda r, i: C.Push(b"x", (), False),
    lambda r, i: C.Bind(0), lambda r, i: C.Disconnect(), lambda r, i: C.SetEmulationBank(i % 3),
    lambda r, i: C.TraceStart(0, 1), lambda r, i: C.TraceStop(), lambda r, i: C.TracePoll(),
    lambda r, i: C.GetBanks(bool(i % 2)), lambda r, i: C.Connect(), lambda r, i: C.OneRomCommit(b"1"),
]


@pytest.mark.parametrize("seed", range(25))
def test_no_ticket_is_lost_or_resolved_twice(seed):
    rng = random.Random(seed)
    q, rec = make(cap=rng.choice([2, 5, Q.CAP]))
    refused, taken = [], []
    ident = 0
    session, gen = 1, 1
    for _ in range(300):
        roll = rng.random()
        if roll < 0.6:
            ident += 1
            cmd = rng.choice(_MAKERS)(rng, ident)
            if isinstance(cmd, C.Bind):
                gen += rng.choice([0, 1])
            s = q.submit(ident, cmd, session + rng.choice([-1, 0, 0, 0, 1]), gen + rng.choice([-1, 0, 0]))
            if not s.accepted:
                refused.append(ident)
        elif roll < 0.8:
            e = q.take(0)
            if e is not None:
                taken += e.tickets
                q.done(e)
        elif roll < 0.85:
            session += 1
            q.set_session(session)
        elif roll < 0.9:
            q.clear(session=rng.choice([None, session]))
        elif roll < 0.92:
            q.close()
    q.close()
    while (e := q.take(0)) is not None:       # closed: nothing left, take returns None
        taken += e.tickets
        q.done(e)
    dropped = [t for t, _ in rec.calls]
    everything = refused + dropped + taken
    assert sorted(everything) == list(range(1, ident + 1)), "a ticket was lost or resolved twice"
