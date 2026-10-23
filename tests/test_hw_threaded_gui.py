"""S7 slice 4a GUI tests: the window selects the worker only behind the env flag."""
from __future__ import annotations

import os
import threading

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import test_app_smoke  # noqa: E402

window = test_app_smoke.window

from hwfakes import BACKSTOP, FakePort  # noqa: E402
from hwqt import run_zero_timers, wait_for  # noqa: E402
from tsmec import ostrich as ost  # noqa: E402
from tsmec.hw import commands as HW  # noqa: E402

JOIN_MS = 5000


class Ports:
    """Every `FakePort` the worker thread builds for the window, in order.

    The worker builds a port some time after the GUI thread submitted the Connect, so a test must not touch `made`
    before `get(n)` has seen the n-th constructor finish (a bounded wait on a Condition, no sleeping). `hold_new`
    makes each port built from now on block its first read (the connect stays in flight until `release()`);
    `fail_new` makes it a pulled cable (the connect fails). `close()` releases every port, built or still to be
    built, so no test can leave the worker blocked in a read: a worker still running at exit aborts the process."""

    def __init__(self):
        self.made: list[FakePort] = []
        self.hold_new = False
        self.fail_new = False
        self._closing = False
        self._cond = threading.Condition()

    def port_class(self):
        tracker = self

        class Port(FakePort):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                with tracker._cond:
                    if tracker.fail_new:
                        self.pull()
                    if tracker.hold_new and not tracker._closing:
                        self.hold()
                    tracker.made.append(self)
                    tracker._cond.notify_all()
        return Port

    def get(self, n: int = 1) -> FakePort:
        """The n-th port the worker built, waiting (bounded) for its constructor to finish."""
        with self._cond:
            assert self._cond.wait_for(lambda: len(self.made) >= n, BACKSTOP), f"the worker never built port {n}"
            return self.made[n - 1]

    def close(self) -> None:
        with self._cond:
            self._closing = True
            self.hold_new = False
            for p in self.made:
                p.release()


class Resolved:
    """The tickets the service resolved, in the order their callbacks ran (the service emits after the callback)."""

    def __init__(self, hw):
        self.hw = hw
        self.tickets: list = []
        hw.result.connect(self._add)
        hw.failed.connect(self._add)

    def _add(self, ticket):
        self.tickets.append(ticket)

    def wait(self, n: int) -> None:
        wait_for((self.hw.result, self.hw.failed), lambda: len(self.tickets) >= n)


@pytest.fixture
def ports(monkeypatch):
    tracker = Ports()
    monkeypatch.setattr(ost, "SimulatedOstrich", tracker.port_class())
    yield tracker
    tracker.close()


@pytest.fixture
def tw(monkeypatch, synth_lf, _no_modal_boxes, ports):
    """A threaded window with a tune open. The finaliser lets go of every held port first and only then closes
    the window and joins the worker, so a failed test cannot leave a worker blocked in a read."""
    monkeypatch.setenv("TSMEC_HW_THREADED", "1")
    from tsmec.app.main import MainWindow

    w = MainWindow()
    try:
        w.review_act.setChecked(False)
        w._load(str(synth_lf))
        yield w
    finally:
        w.tune.dirty = False
        ports.close()
        try:
            w.close()
        finally:
            ports.close()
            joined = w.hw.shutdown(JOIN_MS)
        assert joined


def _connect(w, ports, n: int = 1):
    """Connect to the simulator and wait for the bind; returns the n-th port the worker built."""
    assert w._ostrich_open("")
    wait_for((w.hw.result, w.hw.failed), lambda: w.live is not None)
    assert w._connecting is False
    return ports.get(n)


def _edit(w, delta):
    cal = w.tune.cal
    table = cal.by_name["MPSHFT"]
    with cal.edit("threaded test"):
        cal.set_raw(table, 0, table.data[0].value + delta)
    w.tune._changed("MPSHFT")


@pytest.fixture
def events():
    """Every event-log entry added while the test runs, as (kind, text)."""
    from tsmec.app import eventlog

    got = []

    def add(ev):
        got.append(ev[1:])
    eventlog.LOG.added.connect(add)
    yield got
    eventlog.LOG.added.disconnect(add)


def _drain(w):
    """Wait until every ticket submitted so far, and every ticket a handler submits in answer, has been delivered to
    the GUI thread. The worker is FIFO and delivery keeps its order, so a sentinel that comes back means the ones
    before it did; it repeats until a sentinel is the very next ticket after the previous one (nothing else was
    submitted while it waited). A sentinel on a closed link just fails, harmlessly."""
    last = None
    while True:
        back = []
        ticket = w.hw.submit(HW.GetBanks(rw=False), on_result=back.append, on_failure=back.append)
        wait_for((w.hw.result, w.hw.failed), lambda: bool(back))
        if last is not None and ticket.id == last + 1:
            return
        last = ticket.id


@pytest.mark.parametrize("flag, builds", [("1", 1), (None, 0), ("0", 0), ("", 0), ("true", 0), ("yes", 0)])
def test_only_flag_1_constructs_the_threaded_executor(flag, builds, monkeypatch, synth_lf):
    """The executor class is patched BEFORE the window is built: patching afterwards proves nothing."""
    import tsmec.hw.threaded
    from tsmec.app.main import MainWindow
    from tsmec.hw.service import InlineExecutor

    made = []
    real = tsmec.hw.threaded.ThreadedExecutor

    class Spy(real):
        def __init__(self, *args, **kwargs):
            made.append(self)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(tsmec.hw.threaded, "ThreadedExecutor", Spy)
    if flag is None:
        monkeypatch.delenv("TSMEC_HW_THREADED", raising=False)
    else:
        monkeypatch.setenv("TSMEC_HW_THREADED", flag)
    w = MainWindow()
    try:
        assert len(made) == builds
        assert w._threaded is bool(builds)
        assert isinstance(w.hw.executor, Spy if builds else InlineExecutor)
    finally:
        w.tune.dirty = False
        w.close()
        assert w.hw.shutdown(JOIN_MS)


def test_connect_bind_and_device_calls_are_threaded(tw, ports):
    port = _connect(tw, ports)
    assert tw._hw_info().version == "20.09"
    assert tw.ostrich_dev is None
    assert port.thread_ids and port.thread_ids.isdisjoint({threading.get_ident()})
    assert tw.live.in_sync()


def test_connect_keeps_connecting_true_until_async_result(tw, ports, monkeypatch):
    from tsmec import portwatch

    seen, probes, probed = [], [], []

    def observe(found, roles, probe, busy, tried):
        seen.append(tw._connecting)
        probes.append(probe("COM-NOT-REAL") if probe else "no probe")     # what the 5 s scan would try
        return None

    monkeypatch.setattr(portwatch, "resolve", observe)
    monkeypatch.setattr(portwatch, "probe_ostrich", lambda dev: probed.append(dev))     # never open a real port
    ports.hold_new = True
    assert tw._ostrich_open("")
    port = ports.get(1)                         # waits for the worker's constructor, not a bare index
    assert port.reached.wait(BACKSTOP)          # and for the connect to be blocked in its first read
    tw.scan_ports(wait=True)
    assert seen == [True] and probes == [None] and probed == []
    port.release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None)
    assert tw._connecting is False


def test_edit_burst_coalesces_and_final_state_converges(tw, ports, events):
    port = _connect(tw, ports)
    events.clear()
    # Let edit A enter the worker, then hold its read-back. B-E merge into one queued final push.
    port.hold()
    before = len(port.frames)
    _edit(tw, 1)
    assert port.reached.wait(BACKSTOP)
    for n in range(2, 6):
        _edit(tw, n)
    port.release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None and tw.live.in_sync())
    assert len(port.frames) > before
    # There was one in-flight push and one queued survivor, not one write per edit.
    assert tw._hw_info() is not None
    assert tw.live.in_sync()
    # One in-flight push plus one coalesced final push, not five edit pushes.
    assert len(port.frames) - before < 10
    # and the four edits that shared the queued push hear one result: two log lines, not five (`_last_pushed`)
    lines = [text for kind, text in events if kind == "write"]
    assert len(lines) == 2 and all(t.endswith("of calibration to the Ostrich (live update)") for t in lines), lines


def test_blocked_worker_does_not_freeze_gui_and_preserves_failure_text(tw, ports, _no_modal_boxes):
    port = _connect(tw, ports)
    port.hold()
    _edit(tw, 1)
    assert port.reached.wait(BACKSTOP)
    assert run_zero_timers(100) == 100
    assert not _no_modal_boxes
    port.pull()
    wait_for((tw.hw.failed, tw.hw.result), lambda: _no_modal_boxes and not tw._hw_connected())
    critical = [text for kind, text in _no_modal_boxes if kind == "critical"]
    assert len(critical) == 1
    assert critical[0].endswith("Live updates are off until you reconnect.")
    assert "expected 1 bytes, got 0 (timeout)" in critical[0]


def test_tune_load_drops_stale_push_result(tw, ports, monkeypatch, synth_lf, events):
    port = _connect(tw, ports)
    events.clear()
    port.hold()
    _edit(tw, 1)
    assert port.reached.wait(BACKSTOP)
    monkeypatch.setattr(tw, "compare_on_connect", lambda *args, **kwargs: None)
    tw._load(str(synth_lf))
    assert tw.live is None
    port.release()
    # the stale push result is delivered before the new bind's, so the live image only returns after both
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None)
    assert tw._hw_connected()
    assert [kind for kind, _ in events].count("write") == 0      # the stale push result was not applied


def test_replaced_bind_drops_a_stale_push_result(tw, ports):
    _connect(tw, ports)
    before = bytes(tw.live.image)
    changed = bytearray(before)
    changed[0] ^= 1
    tw._pushed(False, tw._hw_gen - 1, HW.Pushed(1, bytes(changed)))
    assert bytes(tw.live.image) == before


def test_disconnect_drops_stale_push_result_without_attribute_error(tw, ports, _no_modal_boxes):
    port = _connect(tw, ports)
    done = Resolved(tw.hw)
    port.hold()
    _edit(tw, 1)
    assert port.reached.wait(BACKSTOP)
    tw.ostrich_disconnect()
    assert tw.live is None and tw._hw_info() is None
    port.release()
    done.wait(2)                    # the stale push result and the disconnect result have both been delivered
    assert tw.live is None and not tw._hw_connected()
    assert not _no_modal_boxes


def _record_boxes(monkeypatch, run_while_open=None):
    """Replace the critical box with one that records its text and keeps the GUI event loop running while it is
    'open', as a real modal box does. The suite's `_no_modal_boxes` returns at once, so a second box that only
    appears because events were delivered inside the first one's modal loop can never show up with it."""
    from PySide6.QtWidgets import QMessageBox

    boxes = []

    def critical(*args, **kwargs):
        boxes.append(args[2])
        if run_while_open is not None and len(boxes) == 1:      # a second box (a bug) must not wait for the first
            run_while_open()
        return QMessageBox.Ok
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(critical))
    return boxes


def test_cable_pull_mid_push_shows_one_error_box_even_while_the_box_is_open(tw, ports, monkeypatch):
    """The failed push and the worker's link_lost relay are one event: one box, not two. The relay arrives while
    the first box is open (it is modal; here the stub runs the event loop until the relay has been delivered)."""
    port = _connect(tw, ports)
    relayed = []
    tw.hw.executor.link_lost.connect(lambda *args: relayed.append(args))     # after the window's own slot
    boxes = _record_boxes(monkeypatch, lambda: wait_for((tw.hw.executor.link_lost,), lambda: bool(relayed)))
    port.hold()
    _edit(tw, 1)
    assert port.reached.wait(BACKSTOP)
    port.pull()
    wait_for((tw.hw.executor.link_lost, tw.hw.failed), lambda: bool(relayed) and not tw._hw_connected())
    assert len(boxes) == 1 and "expected 1 bytes, got 0 (timeout)" in boxes[0]
    assert relayed, "the worker's link_lost relay never arrived: the test did not exercise the race"
    assert not tw._hw_connected() and tw.live is None


def test_waiters_of_one_failure_that_arrive_while_its_box_is_open_are_stale(tw, ports, monkeypatch):
    """Coalesced pushes all hear the same failure; they are delivered one after the other, the later ones while the
    first one's box is open. Only the first may open a box."""
    _connect(tw, ports)
    failure = HW.HwFailure("write failed (fake)", "SerialException", fatal=True)
    gen = tw._hw_gen
    boxes = _record_boxes(monkeypatch, lambda: [tw._hw_failed(gen, failure) for _ in range(3)])
    tw._hw_failed(gen, failure)
    assert len(boxes) == 1
    assert not tw._hw_connected()


def test_link_lost_is_wired_and_acts_only_for_the_current_session(tw, ports, _no_modal_boxes):
    _connect(tw, ports)
    first = tw.hw.executor.current_session
    tw.ostrich_disconnect()
    _connect(tw, ports, 2)
    second = tw.hw.executor.current_session
    assert second != first
    gone = HW.HwFailure("cable out", "SerialException", fatal=True)
    tw.hw.executor.link_lost.emit(first, gone, None)         # the first link's late relay: not this connection
    assert tw._hw_connected() and tw.live is not None and not _no_modal_boxes
    tw.hw.executor.link_lost.emit(second, gone, None)        # through the real signal: the window's slot is wired
    assert _no_modal_boxes == [("critical", "Ostrich error: cable out\n\nLive updates are off until you reconnect.")]
    assert not tw._hw_connected() and tw.live is None
    tw.hw.executor.link_lost.emit(second, gone, None)        # the window already gave that link up: nothing more
    assert len(_no_modal_boxes) == 1


BANNER = "Threaded hardware mode (experimental): PANIC and bank switching are unavailable"


def _critical(boxes):
    return [text for kind, text in boxes if kind == "critical"]


def test_threaded_window_keeps_a_visible_warning_for_as_long_as_a_device_is_connected(tw, ports):
    assert tw.hw_banner.isHidden()                      # nothing connected: nothing to warn about
    _connect(tw, ports)
    assert not tw.hw_banner.isHidden() and tw.hw_banner.text() == BANNER
    assert tw.hw_banner.parent() is tw.statusBar()      # a permanent status-bar widget: the 15 s messages cannot cover it
    tw.ostrich_disconnect()
    assert tw.hw_banner.isHidden()
    _connect(tw, ports, 2)
    assert not tw.hw_banner.isHidden()


def test_the_warning_is_hidden_again_when_the_link_is_lost(tw, ports):
    _connect(tw, ports)
    assert not tw.hw_banner.isHidden()
    tw.hw.executor.link_lost.emit(tw.hw.executor.current_session, HW.HwFailure("cable out", "SerialException"), None)
    assert tw.hw_banner.isHidden()


def test_flag_off_window_has_no_threaded_warning(window):
    from PySide6.QtWidgets import QLabel

    w = window[0]
    assert not w._threaded and not hasattr(w, "hw_banner")
    assert [lab.text() for lab in w.statusBar().findChildren(QLabel) if "Threaded hardware" in lab.text()] == []


def test_watchdog_panic_cannot_be_done_threaded_and_says_so_in_a_box_once_per_connection(tw, ports, _no_modal_boxes):
    from tsmec.app import eventlog

    port = _connect(tw, ports)
    sent = len(port.frames)

    def alarms():
        return [t for _when, kind, t in eventlog.LOG.events if kind == "alarm" and "PANIC" in t]
    before = len(alarms())
    tw.log.watchdog.panic.emit("Overboost 23.1 psi")
    tw.log.watchdog.panic.emit("Lean 16.2 AFR with 12 psi of boost")        # the second one: no second box
    boxes = _critical(_no_modal_boxes)
    assert len(boxes) == 1
    assert "PANIC was NOT done" in boxes[0] and "Overboost 23.1 psi" in boxes[0]
    assert "TSMEC_HW_THREADED" in boxes[0]
    assert len(alarms()) - before == 2                  # every request is still logged, and the status line says it
    assert "not available" in tw.statusBar().currentMessage()
    assert len(port.frames) == sent and tw._hw_connected()      # nothing was sent, the link stays up
    tw.ostrich_disconnect()
    _connect(tw, ports, 2)
    tw.log.watchdog.panic.emit("Knock 6 degrees")
    assert len(_critical(_no_modal_boxes)) == 2         # a new connection hears about it once more


def test_watchdog_panic_with_nothing_connected_stays_quiet_threaded(tw, _no_modal_boxes):
    tw.log.watchdog.panic.emit("Overboost 23.1 psi")
    assert _critical(_no_modal_boxes) == []


# ----- closing the window joins the worker (an unjoined QThread aborts the process at exit) -----
def test_closing_through_close_event_alone_joins_the_worker(tw, ports):
    """Nothing else shuts the worker down in this test (the fixture only does so after the body): closeEvent must."""
    _connect(tw, ports)
    worker = tw.hw.executor.worker
    assert worker.isRunning()
    tw.tune.dirty = False
    tw.close()
    assert not worker.isRunning()


def test_close_event_still_joins_the_worker_when_closing_fails_earlier(tw, ports, monkeypatch):
    from PySide6.QtGui import QCloseEvent

    _connect(tw, ports)
    worker = tw.hw.executor.worker
    tw.tune.dirty = False

    def boom():
        raise RuntimeError("injected: _save_window failed")
    with monkeypatch.context() as m:        # scoped: the fixture closes the window again afterwards
        m.setattr(tw, "_save_window", boom)
        with pytest.raises(RuntimeError, match="injected"):
            tw.closeEvent(QCloseEvent())
    assert not worker.isRunning()


def test_close_event_that_is_refused_leaves_the_worker_running(tw, ports, monkeypatch):
    """Cancel on the save question: the window stays open and so does the link."""
    from PySide6.QtGui import QCloseEvent

    _connect(tw, ports)
    ev = QCloseEvent()
    with monkeypatch.context() as m:
        m.setattr(tw, "_maybe_save", lambda: False)
        tw.closeEvent(ev)
    assert not ev.isAccepted()
    assert tw.hw.executor.worker.isRunning() and tw._hw_connected()


# ----- the 5 s port scan stays out of the way of the pick-port scan on the worker -----
@pytest.mark.parametrize("route", ["pick", "quiet connect fails"])
def test_portwatch_does_not_probe_while_the_pick_port_scan_runs_on_the_worker(route, tw, ports, monkeypatch):
    """`ostrich_connect(pick=True)`, and a quiet connect that fails, run ScanPorts on the worker inside a nested event
    loop with no connect pending (`_connecting` is False). The 5 s timer can fire in that loop; its probe must still
    be refused."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QInputDialog
    from tsmec import portwatch

    probes, probed, waited = [], [], []
    scan_entered, scan_may_end, scan_ended = threading.Event(), threading.Event(), threading.Event()

    def observe(found, roles, probe, busy, tried):
        probes.append(probe("COM-NOT-REAL") if probe else "no probe")
        return None

    def worker_scan(last, serial, skip):            # runs on the worker thread: the scan lasts until the GUI says so
        scan_entered.set()
        waited.append(scan_may_end.wait(BACKSTOP))
        return []

    def timer_fires_in_the_nested_loop():           # polls until the worker is inside its scan, then acts as the 5 s timer
        if not scan_entered.is_set():
            QTimer.singleShot(0, timer_fires_in_the_nested_loop)
            return
        tw.scan_ports(wait=True)
        scan_may_end.set()
        scan_ended.set()

    monkeypatch.setattr(portwatch, "resolve", observe)
    monkeypatch.setattr(portwatch, "probe_ostrich", lambda dev: probed.append(dev))     # never open a real port
    monkeypatch.setattr(ost, "scan_ports", worker_scan)
    monkeypatch.setattr(QInputDialog, "getItem", staticmethod(lambda *args, **kwargs: ("", False)))    # cancel the list
    assert tw._connecting is False
    QTimer.singleShot(0, timer_fires_in_the_nested_loop)
    if route == "pick":
        tw.ostrich_connect(pick=True)
    else:
        ports.fail_new = True
        assert tw._ostrich_open("", quiet=True)
        wait_for((tw.hw.result, tw.hw.failed), scan_ended.is_set)
    assert scan_ended.is_set() and waited == [True], "the timer never fired inside the nested loop"
    assert probes == [None] and probed == []
    assert tw._hw_scans == 0 and tw._connecting is False
    tw.scan_ports(wait=True)                        # and afterwards it probes again
    assert probes[-1] is None and probed == ["COM-NOT-REAL"]


def test_threaded_guards_do_not_swallow_the_docstrings_of_the_one_rom_methods():
    """A guard statement placed before the docstring turns it into a dead string literal and `__doc__` into None."""
    import ast
    import inspect
    import textwrap

    from tsmec.app.main import MainWindow

    for name in ("onerom_connect", "onerom_commit"):
        doc = getattr(MainWindow, name).__doc__
        assert doc and doc.startswith(("Connect a One ROM", "Save what the One ROM")), (name, doc)
    # and nowhere else in the window: no method has a long string literal as anything but its first statement
    tree = ast.parse(textwrap.dedent(inspect.getsource(MainWindow)))
    stray = [f"{fn.name}:{stmt.lineno}" for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
             for stmt in fn.body[1:]
             if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)
             and len(stmt.value.value) > 40]
    assert stray == []


# ----- the command palette lists the switched-off actions: running one must say why -----
def _switched_off(w):
    from tsmec.app.main import _THREADED_OFF

    return [a for a in w.ostrich_menu.actions() if a.text().startswith(_THREADED_OFF)]


def test_palette_entries_of_the_switched_off_actions_say_why_instead_of_doing_nothing(tw):
    off = _switched_off(tw)
    assert len(off) == 11 and not any(a.isEnabled() for a in off)
    commands = tw.commands()
    for a in off:
        text = a.text().replace("&", "")
        (cmd,) = [c for c in commands if c.title.startswith(f"Ostrich > {text}")]
        tw.statusBar().clearMessage()
        cmd.run()
        shown = tw.statusBar().currentMessage()
        assert text in shown and "not available with the threaded hardware worker" in shown, (text, shown)


def test_palette_runs_the_refusal_through_the_real_box(tw):
    from PySide6.QtCore import Qt

    tw.statusBar().clearMessage()
    tw.command_palette()
    tw.palette_box.edit.setText("Ostrich Banks")
    rows = [tw.palette_box.list.item(i).data(Qt.UserRole).title for i in range(tw.palette_box.list.count())]
    tw.palette_box.list.setCurrentRow(next(i for i, t in enumerate(rows) if t.startswith("Ostrich > Banks")))
    tw.palette_box.run_current()
    assert "not available with the threaded hardware worker" in tw.statusBar().currentMessage()
    assert tw.palette_box.isHidden()


def test_palette_still_runs_the_actions_that_stay_enabled_threaded(tw, ports):
    cmd = next(c for c in tw.commands() if c.title == "Ostrich > Disconnect")
    _connect(tw, ports)
    cmd.run()
    assert not tw._hw_connected()


def test_flag_off_palette_is_untouched(window):
    w = window[0]
    assert not w._threaded
    for c in w.commands():
        assert type(c.run).__name__ != "partial", c.title        # no refusal wrapper anywhere


def test_closing_forgets_the_connects_whose_results_will_never_be_delivered(tw, ports):
    ports.hold_new = True
    assert tw._ostrich_open("")
    port = ports.get(1)
    assert port.reached.wait(BACKSTOP)                  # the worker is inside the connect
    assert tw._connects_pending == 1 and tw._connecting is True
    ports.close()                                       # let it finish: its result will meet a closed executor
    tw.tune.dirty = False
    tw.close()
    assert not tw.hw.executor.worker.isRunning()
    assert tw._connects_pending == 0 and tw._connecting is False


# ----- the stale-result guards: each test below fails when its guard is taken out (see the mutation table in the
# ----- commit message of the change that added them) -----
def test_a_connect_result_that_a_disconnect_overtook_is_dropped(tw, ports, _no_modal_boxes):
    """`_connected`'s generation guard. Without it the stale Connected marks the window connected and binds, and the
    bind fails on the worker's already closed link: a 'not connected' box for a link the user closed."""
    ports.hold_new = True
    assert tw._ostrich_open("")
    port = ports.get(1)
    assert port.reached.wait(BACKSTOP)                  # the connect is in flight, blocked in its first read
    tw.ostrich_disconnect()
    port.release()
    _drain(tw)
    assert not tw._hw_connected() and tw.live is None and tw.ost_label.text() == "Ostrich: not connected"
    assert _no_modal_boxes == []
    assert tw._connects_pending == 0 and tw._connecting is False


def test_a_connect_failure_that_a_disconnect_overtook_shows_no_box(tw, ports, _no_modal_boxes):
    """`_connect_failed`'s generation guard: 'Couldn't connect' for a connect the user already cancelled."""
    ports.hold_new = True
    assert tw._ostrich_open("")
    port = ports.get(1)
    assert port.reached.wait(BACKSTOP)
    tw.ostrich_disconnect()
    port.pull()                                         # the held read now comes back short: the connect fails
    _drain(tw)
    assert _no_modal_boxes == []
    assert tw._connects_pending == 0 and tw._connecting is False


def test_a_failed_connect_shows_one_box_and_leaves_connecting_false(tw, ports, _no_modal_boxes):
    ports.fail_new = True
    done = Resolved(tw.hw)
    assert tw._ostrich_open("")
    assert tw._connecting is True and tw._connects_pending == 1
    done.wait(1)
    assert [kind for kind, _text in _no_modal_boxes] == ["critical"]
    assert _no_modal_boxes[0][1].startswith("Couldn't connect: ")
    assert tw._connecting is False and tw._connects_pending == 0 and not tw._hw_connected()


def test_two_connects_in_a_row_keep_connecting_true_until_the_last_one_settles(tw, ports, monkeypatch):
    seen = []
    real = tw._connect_settled

    def settled():
        real()
        seen.append((tw._connects_pending, tw._connecting))
    monkeypatch.setattr(tw, "_connect_settled", settled)
    ports.hold_new = True
    assert tw._ostrich_open("")
    first = ports.get(1)
    assert first.reached.wait(BACKSTOP)
    assert tw._ostrich_open("")                         # a newer connect while the first is still in the worker
    assert tw._connects_pending == 2
    first.release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: bool(seen))
    second = ports.get(2)
    assert second.reached.wait(BACKSTOP)
    assert seen == [(1, True)]                          # the first settled; the second is still being opened
    second.release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None)
    assert seen == [(1, True), (0, False)] and tw._connecting is False


def test_a_quiet_connect_that_fails_falls_back_to_the_port_list_without_a_box(tw, ports, monkeypatch, _no_modal_boxes):
    picks = []
    monkeypatch.setattr(tw, "_ostrich_pick_port", lambda: picks.append(tw._connecting))
    ports.fail_new = True
    done = Resolved(tw.hw)
    assert tw._ostrich_open("", quiet=True)
    done.wait(1)
    assert picks == [False] and _no_modal_boxes == []   # one fall back, after the connect has settled
    assert tw._connecting is False


def test_ostrich_connect_tries_the_found_port_quietly_and_then_offers_the_list(tw, ports, monkeypatch, _no_modal_boxes):
    from types import SimpleNamespace

    from tsmec import portwatch

    opened, picks = [], []
    monkeypatch.setattr(portwatch, "load", lambda settings: {"ost": SimpleNamespace(port="COM-FAKE")})
    monkeypatch.setattr(portwatch, "comports", lambda: [SimpleNamespace(device="COM-FAKE")])

    def no_such_port(port, *args, **kwargs):            # nothing on the host is opened
        opened.append(port)
        raise ost.OstrichError(f"no Ostrich answered on {port}")
    monkeypatch.setattr(ost, "Ostrich", no_such_port)
    monkeypatch.setattr(tw, "_ostrich_pick_port", lambda: picks.append(1))
    done = Resolved(tw.hw)
    tw.ostrich_connect()
    assert tw._connecting is True and picks == []       # asynchronous: the answer has not come yet
    done.wait(1)
    assert opened == ["COM-FAKE"] and picks == [1] and _no_modal_boxes == []
    assert tw._connecting is False


def test_a_bind_that_a_newer_bind_overtook_is_dropped(tw, ports, monkeypatch):
    """`_bound`'s generation guard: a stale Bound must not run the warnings and the compare a second time."""
    port = _connect(tw, ports)
    after = []
    real = tw._after_bind
    monkeypatch.setattr(tw, "_after_bind", lambda ask: after.append(ask) or real(ask))
    port.hold()
    tw._bind_ostrich()                                  # bind 1, in flight and held in its first read
    assert port.reached.wait(BACKSTOP)
    tw._bind_ostrich()                                  # bind 2 queues behind it: bind 1's result is stale now
    port.release()
    _drain(tw)
    assert after == [True]
    assert tw.live is not None and tw.live.in_sync()


def test_pushed_drops_a_result_for_a_closed_tune_or_link_and_a_repeated_one(tw, ports, events):
    _connect(tw, ports)
    sent = HW.Pushed(1, bytes(tw.live.image))
    events.clear()
    tw._pushed(False, tw._hw_gen, sent)
    tw._pushed(False, tw._hw_gen, sent)                 # a coalesced waiter hears the same result object again
    assert [kind for kind, _ in events].count("write") == 1
    other = HW.Pushed(1, bytes(tw.live.image))
    tw.live = None                                      # no tune bound (a bind is under way)
    tw._pushed(False, tw._hw_gen, other)                # must not touch live
    assert [kind for kind, _ in events].count("write") == 1


@pytest.mark.parametrize("kind", ["Superseded", "Cancelled", "Closed"])
def test_hw_failed_ignores_a_command_that_never_ran(kind, tw, ports, _no_modal_boxes):
    _connect(tw, ports)
    tw._hw_failed(tw._hw_gen, HW.HwFailure("never sent", kind, fatal=False))
    assert _no_modal_boxes == [] and tw._hw_connected()


@pytest.mark.parametrize("kind", ["Busy", "Dropped"])
def test_hw_failed_reports_a_busy_worker_in_the_status_bar_and_stays_connected(kind, tw, ports, _no_modal_boxes):
    _connect(tw, ports)
    tw.statusBar().clearMessage()
    tw._hw_failed(tw._hw_gen, HW.HwFailure("Hardware busy: nothing was sent.", kind, fatal=False))
    assert _no_modal_boxes == [] and tw._hw_connected()
    assert tw.statusBar().currentMessage() == "Hardware busy: nothing was sent."


def test_hw_failed_drops_a_failure_of_an_older_link_or_tune_and_fails_a_current_one(tw, ports, _no_modal_boxes):
    _connect(tw, ports)
    real = HW.HwFailure("device said no", "OstrichError")
    tw._hw_failed(tw._hw_gen - 1, real)
    assert _no_modal_boxes == [] and tw._hw_connected()
    tw._hw_failed(tw._hw_gen, real)
    assert [t for _k, t in _no_modal_boxes] == ["Ostrich error: device said no\n\nLive updates are off until you reconnect."]
    assert not tw._hw_connected()


def test_disconnected_logs_only_a_link_that_was_open(tw, events):
    tw._disconnected(HW.Disconnected("Ostrich", False, False))      # the worker had already closed it (link lost)
    assert events == []
    tw._disconnected(HW.Disconnected("Ostrich", False, True))
    assert events == [("connect", "Ostrich disconnected")]
    events.clear()
    tw._disconnected(HW.Disconnected("One ROM", True, True))
    assert [kind for kind, _ in events] == ["connect", "alarm"]
    assert "live changes that aren't saved to its flash" in tw.statusBar().currentMessage()


# ----- every switched-off action refuses, and the window never reads the worker's device -----
@pytest.fixture
def no_dialogs(monkeypatch):
    """Anything that would open a file dialog or the Banks dialog is recorded and answered 'cancel', so a handler
    that wrongly goes on cannot hang the run (it fails the assertions instead)."""
    from PySide6.QtWidgets import QDialog, QFileDialog
    from tsmec.app import main

    opened = []
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: opened.append("open") or ("", "")))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: opened.append("save") or ("", "")))

    class Banks:
        def __init__(self, *args, **kwargs):
            opened.append("banks")

        def exec(self):
            return QDialog.Rejected
    monkeypatch.setattr(main, "BanksDialog", Banks)
    return opened


def test_every_switched_off_action_is_disabled_and_its_handler_refuses(tw, ports, monkeypatch, no_dialogs):
    port = _connect(tw, ports)
    submitted = []
    real_submit, real_blocking = tw.hw.submit, tw.hw.run_blocking
    monkeypatch.setattr(tw.hw, "submit", lambda cmd, *a, **k: submitted.append(cmd) or real_submit(cmd, *a, **k))
    monkeypatch.setattr(tw.hw, "run_blocking", lambda cmd: submitted.append(cmd) or real_blocking(cmd))
    handlers = {
        "Connect a One ROM": tw.onerom_connect,
        "Compare with": tw.ostrich_compare,
        "Show where the ECU": lambda: tw.ostrich_trace(True),
        "Banks": tw.ostrich_banks,
        "PANIC": tw.ostrich_panic,
        "Back to the working": tw.ostrich_resume,
        "A/B": tw.ostrich_ab,
        "Copy the working": tw.ostrich_copy_b,
        "Write BIN": tw.ostrich_write_bin,
        "Read BIN": tw.ostrich_read_bin,
        "One ROM: save": tw.onerom_commit,
    }
    off = _switched_off(tw)
    assert len(off) == len(handlers)
    frames = len(port.frames)
    for action in off:
        key = next(k for k in handlers if action.text().startswith(k))
        # the menu item (and with it its shortcut: F12, F9) and the toolbar button are disabled
        assert not action.isEnabled(), action.text()
        widget = tw.toolbar.widgetForAction(action)
        assert widget is None or not widget.isEnabled(), action.text()
        # and calling the handler anyway (the palette, a script, an old shortcut) does nothing but say so
        tw.statusBar().clearMessage()
        handlers[key]()
        assert "not available with the threaded hardware worker" in tw.statusBar().currentMessage(), action.text()
    assert submitted == [] and no_dialogs == [] and len(port.frames) == frames
    assert tw._hw_connected() and tw.live is not None
    assert {a.text().split(":")[0] for a in off if a.shortcut().toString()} >= {"PANIC", "A/B"}      # F12, F9
    assert tw.trace_act.isChecked() is False


def test_the_toolbar_panic_button_is_disabled(tw):
    (panic,) = [a for a in _switched_off(tw) if a.text().startswith("PANIC")]
    button = tw.toolbar.widgetForAction(panic)
    assert button is not None and not button.isEnabled() and panic.shortcut().toString() == "F12"


def test_the_window_never_reads_the_device_through_the_service_when_threaded(tw, ports, monkeypatch):
    """`hw.connected`, `hw.info()` and `hw.device` read the session object the worker thread is mutating. The window
    (the GUI thread, and the port scan's thread through `_hw_connected`) must read its own copy only."""
    from tsmec import portwatch
    from tsmec.hw.service import HardwareService

    reads = []

    def watch(name, value):                             # other windows may be alive: only this one's service counts
        def read(service):
            if service is tw.hw:
                reads.append(name)
            return value
        return read
    monkeypatch.setattr(HardwareService, "connected", property(watch("connected", False)))
    monkeypatch.setattr(HardwareService, "info", watch("info", None))
    monkeypatch.setattr(HardwareService, "device", property(watch("device", None)))
    scans = []

    def resolve(found, roles, probe, busy, tried):
        scans.append(probe is None)
        if probe is not None:
            probe("COM-NOT-REAL")                       # the scan thread asks `_hw_connected()` here
        return None
    monkeypatch.setattr(portwatch, "resolve", resolve)
    monkeypatch.setattr(portwatch, "probe_ostrich", lambda dev: None)

    def scan_on_its_thread(n):                          # like the 5 s timer
        tw.scan_ports()
        wait_for((tw._port_pump.done,), lambda: len(scans) >= n and not tw._port_busy)

    port = _connect(tw, ports)
    _edit(tw, 1)
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live.in_sync())
    scan_on_its_thread(1)                               # connected: no probe at all
    tw.update_lights()
    tw.command_palette()
    tw.ostrich_disconnect()
    scan_on_its_thread(2)                               # not connected: the probe runs on the scan thread
    _drain(tw)
    assert scans == [True, False]
    assert reads == []
    assert port.frames
