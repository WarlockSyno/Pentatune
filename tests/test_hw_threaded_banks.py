"""S7 slice 4b GUI tests: the trace and the bank switches (PANIC, back to the working bank, A/B) on the hardware
worker, behind TSMEC_HW_THREADED=1. Synthetic tune, `FakePort`, no hardware, no private fixtures.

Waiting is on signals and Events with a bounded failure backstop, never on a clock. A test reads what the worker
produced (a fake port's frames, its bank) only after the GUI thread has received a result that was sent after it.
The window, `ports` and `events` fixtures and the helpers are the slice 4a file's.
"""
from __future__ import annotations

import os
import threading

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import test_hw_threaded_gui as G  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402
from hwfakes import BACKSTOP  # noqa: E402
from hwqt import run_zero_timers, wait_for  # noqa: E402
from tsmec import ostrich as ost  # noqa: E402
from tsmec.build import checksum  # noqa: E402
from tsmec.cal.binimage import cal_bytes  # noqa: E402
from tsmec.hw import commands as HW  # noqa: E402

tw, ports, events, window = G.tw, G.ports, G.events, G.window          # the fixtures, by name


@pytest.fixture
def flag_off_window(monkeypatch, tmp_path):
    """Construct the shared smoke window with the explicit synchronous opt-out."""
    monkeypatch.setenv("TSMEC_HW_THREADED", "0")
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "settings"))
    app = QApplication.instance() or QApplication([])
    from tsmec.app.main import MainWindow
    w = MainWindow()
    w.review_act.setChecked(False)
    try:
        yield (w, app)
    finally:
        w.tune.dirty = False
        w.close()


_connect, _edit, _drain, Resolved, _critical = G._connect, G._edit, G._drain, G.Resolved, G._critical

SAFE, WORK, B = 1, 0, 2         # the default banks (settings ost_safe, ost_work, ost_b)

# the refusal of a PANIC onto the blank safe bank, as the threaded window words it (Banks is off in that mode, F5)
REFUSED_BOX = ("PANIC not done: bank 1 can't run (it's blank). Banks is switched off with TSMEC_HW_THREADED: restart "
               "Pentatune without it, then copy the working bank into it (Ostrich > Banks).")
REFUSED_STATUS = ("PANIC not done: bank 1 it's blank. Banks is off with TSMEC_HW_THREADED: restart Pentatune without it, "
                  "then fix it in Ostrich > Banks.")


@pytest.fixture
def sent(tw, monkeypatch):
    """Every (command, ticket) the window submits to the service, in order."""
    log = []
    real = tw.hw.submit

    def spy(cmd, *args, **kwargs):
        ticket = real(cmd, *args, **kwargs)
        log.append((cmd, ticket))
        return ticket
    monkeypatch.setattr(tw.hw, "submit", spy)
    return log


def _switch_frames(port, bank):
    """Indices of the frames that switched the car to `bank` ('B', 'E', bank, checksum)."""
    return [i for i, f in enumerate(port.frames) if f[:2] == b"BE" and f[2] == bank]


def _switch_order(port, start=0):
    """The banks the car was switched to, in order, from frame `start` on."""
    return [f[2] for f in port.frames[start:] if f[:2] == b"BE" and f[2] in (WORK, SAFE, B)]


def _alarms(events):
    return [t for kind, t in events if kind == "alarm"]


def _hold_a_push(tw, port, delta=1):
    """A live push in flight, blocked in its first read. The window and the worker stay free to be asked things."""
    port.hold()
    _edit(tw, delta)
    assert port.reached.wait(BACKSTOP)


def _let_go(tw, port, pred):
    port.release()
    wait_for((tw.hw.result, tw.hw.failed, tw.hw.executor.link_lost), pred)


def _until(pred):
    """Run the GUI event loop until `pred()` holds, for a condition that no signal announces (the worker entered a
    stub). A zero-interval timer only gives the loop something to wake for; the wait ends at `wait_for`'s backstop."""
    tick = QTimer()
    tick.setInterval(0)
    tick.start()
    try:
        wait_for((tick.timeout,), pred)
    finally:
        tick.stop()


def _action(tw, text):
    (a,) = [a for a in tw.ostrich_menu.actions() if a.text().startswith(text)]
    return a


# ======================================================================== PANIC, back to the working bank, A/B
def test_panic_waits_for_the_op_in_flight_then_switches_and_lands_on_the_gui_thread(tw, ports, events, monkeypatch):
    port = _connect(tw, ports)
    where = []
    real = tw._panicked
    monkeypatch.setattr(tw, "_panicked", lambda *a: where.append(threading.get_ident()) or real(*a))
    _hold_a_push(tw, port)
    start = len(port.frames)
    tw.ostrich_panic("overboost")
    assert run_zero_timers(50) == 50            # the window is free while the worker is stuck ...
    assert port.emu == WORK and not tw.panicked and not _switch_frames(port, SAFE)    # ... and PANIC has not preempted the op
    _let_go(tw, port, lambda: tw.panicked)
    assert port.emu == SAFE and where == [threading.get_ident()]
    sw = _switch_frames(port, SAFE)
    assert len(sw) == 1 and sw[0] > start - 1 and sw[0] == len(port.frames) - 1       # after every frame of the push
    assert all(f[:1] in (b"W", b"R", b"B") for f in port.frames[start:])
    assert port.thread_ids.isdisjoint({threading.get_ident()})
    assert "PANIC, car on safe bank 1; edits go to bank 0" in tw.ost_label.text() and "overboost" in tw.ost_label.text()
    assert tw.statusBar().currentMessage() == "PANIC: the car is running safe bank 1 (overboost)"
    assert "PANIC: car switched to safe bank 1 (overboost)" in _alarms(events)


def test_back_to_the_working_bank_and_a_b_run_on_the_worker_too(tw, ports, events):
    port = _connect(tw, ports)
    tw.ostrich_panic("knock")
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked)
    tw.ostrich_resume()
    wait_for((tw.hw.result, tw.hw.failed), lambda: not tw.panicked)
    assert port.emu == WORK and "back on the working bank" in tw.ost_label.text()
    assert ("ostrich", "Car back on the working bank") in events
    tw.ostrich_ab()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.on_b)
    assert port.emu == B and "car on bank B (2): F9 swaps back" in tw.ost_label.text()
    assert ("ostrich", "A/B: car on bank B (2)") in events
    tw.ostrich_ab()
    wait_for((tw.hw.result, tw.hw.failed), lambda: not tw.on_b)
    assert port.emu == WORK and "car on the working bank (A)" in tw.ost_label.text()
    assert port.thread_ids.isdisjoint({threading.get_ident()})


def test_a_b_waits_in_the_queue_like_panic_and_runs_once_the_op_in_flight_is_done(tw, ports):
    port = _connect(tw, ports)
    _hold_a_push(tw, port)
    tw.ostrich_ab()
    assert run_zero_timers(20) == 20 and port.emu == WORK and not tw.on_b
    _let_go(tw, port, lambda: tw.on_b)
    assert port.emu == B


# ----- the precondition is decided on the worker -----
def _blank_banks_connect(tw, ports):
    ports.good_banks = False
    return _connect(tw, ports)


def test_the_bank_check_after_a_bind_runs_on_the_worker_and_warns_with_the_inline_wording(tw, ports, _no_modal_boxes, events):
    port = _blank_banks_connect(tw, ports)
    assert tw._bank_bad == {SAFE: "it's blank", B: "it's blank"}
    (box,) = [t for k, t in _no_modal_boxes if k == "warning"]
    assert "The car couldn't run these banks, so PANIC / F9 won't switch to them until they're fixed" in box
    assert "bank 1 (safe): it's blank" in box and "bank 2 (B): it's blank" in box
    assert ("fault", "Bank check: bank 1 (safe): it's blank; bank 2 (B): it's blank") in events
    assert port.thread_ids.isdisjoint({threading.get_ident()})


def test_a_runnable_safe_bank_needs_no_read_before_the_switch(tw, ports):
    port = _connect(tw, ports)
    assert tw._bank_bad == {SAFE: None, B: None}
    before = len(port.frames)
    tw.ostrich_panic()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked)
    assert [f[:2] for f in port.frames[before:]] == [b"BE"]       # the switch frame and nothing else: no bank read


def test_panic_is_refused_on_the_worker_when_the_safe_bank_cannot_run_and_the_device_is_left_alone(tw, ports, _no_modal_boxes, events):
    port = _blank_banks_connect(tw, ports)
    _no_modal_boxes.clear()
    tw.ostrich_panic()
    wait_for((tw.hw.result, tw.hw.failed), lambda: bool(_critical(_no_modal_boxes)))
    assert _critical(_no_modal_boxes) == [REFUSED_BOX]
    assert tw.statusBar().currentMessage() == REFUSED_STATUS
    assert "PANIC NOT done: bank 1 can't run (it's blank)" in _alarms(events)
    assert port.emu == WORK and not tw.panicked and not _switch_frames(port, SAFE)
    assert tw._hw_connected() and tw._bank_bad[SAFE] == "it's blank"       # a refusal is not a fault: the link stays up
    assert tw._hw_switching == 0


def test_the_warning_after_a_bind_does_not_send_the_user_to_a_menu_that_is_switched_off(tw, ports, _no_modal_boxes):
    """Review finding F5: Banks is off with the flag on, so 'Copy the working bank into them (Ostrich > Banks)' is a dead end."""
    _blank_banks_connect(tw, ports)
    (box,) = [t for k, t in _no_modal_boxes if k == "warning"]
    assert "bank 1 (safe): it's blank" in box and "bank 2 (B): it's blank" in box
    assert box.endswith("Banks is switched off with TSMEC_HW_THREADED: restart Pentatune without it, then copy the working "
                        "bank into them (Ostrich > Banks).")
    assert "Fix it" not in box and not box.endswith("(Ostrich > Banks).\n")


def test_the_refusal_texts_of_the_flag_off_window_are_the_old_ones(flag_off_window, _no_modal_boxes, events):
    w = flag_off_window[0]
    assert not w._threaded
    w._bank_refusal(1, "PANIC", "it's blank", False)
    assert _critical(_no_modal_boxes) == ["PANIC not done: bank 1 can't run (it's blank). Copy the working bank into it "
                                          "(Ostrich > Banks) first."]
    assert w.statusBar().currentMessage() == "PANIC not done: bank 1 it's blank. Fix it in Ostrich > Banks."
    _no_modal_boxes.clear()
    w._bank_bad = {}
    w._apply_bank_verdicts(HW.BankVerdicts({1: "it's blank", 2: None}, {}), (1, 2), 1)
    (box,) = [t for k, t in _no_modal_boxes if k == "warning"]
    assert box.endswith("\n\nCopy the working bank into them (Ostrich > Banks).")


def test_the_watchdog_refusal_is_quiet_but_logged(tw, ports, _no_modal_boxes, events):
    port = _blank_banks_connect(tw, ports)
    _no_modal_boxes.clear()
    tw.log.watchdog.panic.emit("Knock 6 degrees")
    wait_for((tw.hw.result, tw.hw.failed), lambda: "PANIC NOT done: bank 1 can't run (it's blank)" in _alarms(events))
    assert _critical(_no_modal_boxes) == [] and port.emu == WORK
    assert tw.statusBar().currentMessage().startswith("PANIC not done: bank 1 it's blank")


def test_a_b_to_a_bad_bank_b_is_refused_with_its_own_wording_and_stays_on_a(tw, ports, _no_modal_boxes):
    port = _blank_banks_connect(tw, ports)
    _no_modal_boxes.clear()
    tw.ostrich_ab()
    wait_for((tw.hw.result, tw.hw.failed), lambda: bool(_critical(_no_modal_boxes)))
    assert _critical(_no_modal_boxes)[0].startswith("A/B swap not done: bank 2 can't run (it's blank)")
    assert port.emu == WORK and not tw.on_b and not _switch_frames(port, B)


def test_the_safe_bank_is_read_again_on_the_worker_when_the_switch_runs_not_when_it_is_asked_for(tw, ports, monkeypatch):
    """The window's verdict says 'blank'. While the worker is busy somebody fixes the bank. The switch must go through:
    the worker reads the bank when it gets to the command. A check on the GUI thread (`run_blocking`) would have
    judged the bank before the fix, and would wait for the busy worker in a nested loop; the stub fails that at once."""
    port = _blank_banks_connect(tw, ports)
    monkeypatch.setattr(tw.hw, "run_blocking", lambda cmd: pytest.fail("PANIC nested an event loop on the GUI thread"))
    good = bytes(port.banks[WORK])                      # the push in flight is half written (its checksum goes last)
    _hold_a_push(tw, port)
    tw.ostrich_panic("overboost")
    assert tw._bank_bad[SAFE] == "it's blank" and port.emu == WORK
    port.banks[SAFE][:] = good                          # fixed (the worker is blocked in an unrelated read)
    _let_go(tw, port, lambda: tw.panicked)
    assert port.emu == SAFE and tw._bank_bad[SAFE] is None
    sw = _switch_frames(port, SAFE)
    assert len(sw) == 1 and any(f[:2] == b"ZR" for f in port.frames[sw[0] - 12:sw[0]])      # the bank was read just before


def test_bank_b_is_read_again_on_the_worker_for_an_a_b_swap_too(tw, ports, monkeypatch):
    port = _blank_banks_connect(tw, ports)
    monkeypatch.setattr(tw.hw, "run_blocking", lambda cmd: pytest.fail("A/B nested an event loop on the GUI thread"))
    good = bytes(port.banks[WORK])
    _hold_a_push(tw, port)
    tw.ostrich_ab()
    assert tw._bank_bad[B] == "it's blank" and port.emu == WORK
    port.banks[B][:] = good                             # fixed while the worker is busy
    _let_go(tw, port, lambda: tw.on_b)
    assert port.emu == B and tw._bank_bad[B] is None


def test_the_reason_shown_is_the_one_the_worker_found_not_the_one_the_window_remembered(tw, ports, _no_modal_boxes):
    port = _blank_banks_connect(tw, ports)
    _no_modal_boxes.clear()
    tw._bank_bad[SAFE] = "its checksum is bad"          # an out of date verdict that still says 'bad'
    tw.ostrich_panic()
    wait_for((tw.hw.result, tw.hw.failed), lambda: bool(_critical(_no_modal_boxes)))
    assert "can't run (it's blank)" in _critical(_no_modal_boxes)[0] and "checksum" not in _critical(_no_modal_boxes)[0]
    assert tw._bank_bad[SAFE] == "it's blank" and port.emu == WORK


def test_the_window_refuses_a_different_firmware_bank_against_the_working_bank(tw, ports, _no_modal_boxes):
    """Mutation M37: a window-level BankCheck built without its reference image would let a valid-checksum bank from
    another firmware build through. The worker must compare the target bank past the calibration against `live.image`."""
    port = _connect(tw, ports)
    different = bytearray(port.banks[WORK][0x8000:])
    off = len(cal_bytes(tw.tune.cal)) + 10
    different[off] ^= 0x55
    port.banks[SAFE][0x8000:] = checksum.fix(bytes(different), checksum.MP_TUNER_FIX)
    tw._bank_bad[SAFE] = "its checksum is bad"                  # make the switch carry the worker-side re-check
    _no_modal_boxes.clear()
    tw.ostrich_panic()
    wait_for((tw.hw.result, tw.hw.failed), lambda: bool(_critical(_no_modal_boxes)))
    assert "different firmware build" in _critical(_no_modal_boxes)[0]
    assert port.emu == WORK and not tw.panicked and not _switch_frames(port, SAFE)
    assert tw._bank_bad[SAFE] == "it holds a different firmware build than the working bank"


def test_a_bank_that_is_still_bad_when_the_worker_gets_to_it_is_refused_after_the_wait(tw, ports, _no_modal_boxes, monkeypatch):
    port = _blank_banks_connect(tw, ports)
    _no_modal_boxes.clear()
    _hold_a_push(tw, port)
    tw.ostrich_panic()
    _let_go(tw, port, lambda: bool(_critical(_no_modal_boxes)))
    assert port.emu == WORK and not tw.panicked and "can't run (it's blank)" in _critical(_no_modal_boxes)[0]


# ----- first in the queue, never dropped or merged away while the session lives -----
def test_panic_jumps_the_queue_ahead_of_bulk_work_that_is_waiting_but_not_the_op_in_flight(tw, ports):
    port = _connect(tw, ports)
    done = Resolved(tw.hw)
    _hold_a_push(tw, port)
    start = len(port.frames)
    tw.hw.submit(HW.ReadRom())                                  # bulk work, queued behind the push (slice 5's commands)
    tw.hw.submit(HW.CheckBanks((SAFE,), None, 0))
    _edit(tw, 2)                                                # and a second push
    tw.ostrich_panic("overboost")
    queue = tw.hw.executor.worker.queue
    assert [type(e.cmd).__name__ for e in queue.queued()][0] == "SetEmulationBank"          # first of what waits
    port.release()
    done.wait(5)
    order = [type(t.cmd).__name__ for t in done.tickets]
    assert order == ["Push", "SetEmulationBank", "ReadRom", "CheckBanks", "Push"], order
    frames = port.frames[start:]
    first_other = next(i for i, f in enumerate(frames) if f[:2] == b"ZR")                 # the bulk read starts ...
    assert frames.index(next(f for f in frames if f[:2] == b"BE" and f[2] == SAFE)) < first_other     # ... after the switch
    assert tw.panicked


def test_two_panics_while_one_waits_are_one_switch_and_both_are_logged(tw, ports, events):
    port = _connect(tw, ports)
    _hold_a_push(tw, port)
    tw.log.watchdog.panic.emit("Overboost 23.1 psi")
    tw.log.watchdog.panic.emit("Lean 16.2 AFR")
    (entry,) = [e for e in tw.hw.executor.worker.queue.queued() if isinstance(e.cmd, HW.SetEmulationBank)]
    assert len(entry.tickets) == 2                              # merged: a waiter each, nothing lost
    _let_go(tw, port, lambda: tw._hw_switching == 0)
    assert len(_switch_frames(port, SAFE)) == 1
    alarms = _alarms(events)
    assert "PANIC: car switched to safe bank 1 (Overboost 23.1 psi)" in alarms
    assert "PANIC: car switched to safe bank 1 (Lean 16.2 AFR)" in alarms


def test_a_panic_that_has_to_wait_for_the_running_operation_says_so_at_once(tw, ports, events):
    """Review finding F6: PANIC queues behind the op in flight (a push, a bind, a bank check). Nothing said so, and a
    driver looking at the window could not tell a waiting PANIC from a dead button."""
    port = _connect(tw, ports)
    _hold_a_push(tw, port)
    tw.statusBar().clearMessage()
    tw.ostrich_panic("overboost")
    assert tw.statusBar().currentMessage() == "PANIC queued, waiting for the running operation"
    _let_go(tw, port, lambda: tw.panicked)
    assert tw.statusBar().currentMessage() == "PANIC: the car is running safe bank 1 (overboost)"      # and then it says so


def test_a_panic_asked_of_an_idle_worker_shows_no_waiting_line(tw, ports):
    port = _connect(tw, ports)
    wait_for((tw.hw.executor.idle, tw.hw.result, tw.hw.failed), lambda: not tw.hw.executor.busy)
    tw.statusBar().clearMessage()
    seen = []
    tw.statusBar().messageChanged.connect(seen.append)
    tw.ostrich_panic()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked)
    assert port.emu == SAFE and not [m for m in seen if "queued" in m]


def test_a_second_switch_while_one_is_waiting_cannot_replace_it(tw, ports, events):
    """The queue lets a newer switch to another bank replace a queued one. So the actions that would do it are switched
    off until the answer is in, and their handlers (palette, script) refuse. PANIC itself is never switched off."""
    port = _connect(tw, ports)
    _hold_a_push(tw, port)
    tw.ostrich_panic("overboost")
    panic, resume, ab = _action(tw, "PANIC"), _action(tw, "Back to the working"), _action(tw, "A/B")
    assert panic.isEnabled() and not resume.isEnabled() and not ab.isEnabled()
    tw.statusBar().clearMessage()
    tw.ostrich_resume()
    assert tw.statusBar().currentMessage() == "Back to the working bank not done: a bank switch is still waiting for the Ostrich"
    tw.ostrich_ab()
    assert tw.statusBar().currentMessage() == "A/B swap not done: a bank switch is still waiting for the Ostrich"
    assert ("ostrich", "A/B swap not done: a bank switch is still waiting for the Ostrich") in events
    switches = [e for e in tw.hw.executor.worker.queue.queued() if isinstance(e.cmd, HW.SetEmulationBank)]
    assert [e.cmd.bank for e in switches] == [SAFE]             # the PANIC is still the only switch, and still queued
    _let_go(tw, port, lambda: tw.panicked)
    assert port.emu == SAFE and resume.isEnabled() and ab.isEnabled() and panic.isEnabled()
    assert not tw.on_b


def test_a_panic_asked_for_while_an_a_b_waits_replaces_it_and_the_car_ends_on_the_safe_bank(tw, ports, events):
    """PANIC is never switched off, so it can arrive while a menu switch waits. The queue keeps the newer intent: the
    A/B is dropped without a word (it never ran), the PANIC runs, and the car never visits bank B."""
    port = _connect(tw, ports)
    _hold_a_push(tw, port)
    tw.ostrich_ab()
    tw.log.watchdog.panic.emit("Knock 6 degrees")
    assert [e.cmd.bank for e in tw.hw.executor.worker.queue.queued() if isinstance(e.cmd, HW.SetEmulationBank)] == [SAFE]
    _let_go(tw, port, lambda: tw.panicked and tw._hw_switching == 0)
    assert port.emu == SAFE and not tw.on_b and _switch_frames(port, B) == []
    assert _action(tw, "A/B").isEnabled()
    assert not [t for t in _alarms(events) if "A/B" in t]


def test_a_resume_that_gets_past_the_windows_guard_is_ordered_after_the_panic_and_never_replaces_it(tw, ports, events, monkeypatch):
    """The window refuses a Resume while a switch waits (`_hw_switch_busy`), but that is a counter in GUI-thread state.
    The queue itself keeps the PANIC: a Resume asked for after it runs after it, so the safety switch happens and the car
    ends where the later request said (review finding F1: the Resume used to replace the PANIC, the car stayed on bank 0)."""
    port = _connect(tw, ports)
    before = len(port.frames)
    _hold_a_push(tw, port)
    tw.log.watchdog.panic.emit("Knock 6 degrees")
    monkeypatch.setattr(tw, "_hw_switch_busy", lambda what: False)      # as if the counter had missed the PANIC
    tw.ostrich_resume()
    queued = [e.cmd for e in tw.hw.executor.worker.queue.queued() if isinstance(e.cmd, HW.SetEmulationBank)]
    assert [(c.bank, c.panic) for c in queued] == [(SAFE, True), (WORK, False)]       # both, the PANIC first
    _let_go(tw, port, lambda: tw._hw_switching == 0)
    assert _switch_order(port, before) == [SAFE, WORK]                  # the car visited the safe bank
    assert port.emu == WORK and not tw.panicked
    assert "PANIC: car switched to safe bank 1 (Knock 6 degrees)" in _alarms(events)
    assert ("ostrich", "Car back on the working bank") in events


def test_a_raw_switch_to_the_working_bank_queued_after_a_window_panic_does_not_replace_it(tw, ports, events):
    """The probe of the review: not through the window's guard at all, straight at the service."""
    port = _connect(tw, ports)
    before = len(port.frames)
    _hold_a_push(tw, port)
    tw.ostrich_panic("overboost")
    tw.hw.submit(HW.SetEmulationBank(WORK))
    _let_go(tw, port, lambda: tw.panicked)
    _drain(tw)
    assert _switch_order(port, before) == [SAFE, WORK]
    assert port.emu == WORK
    assert "PANIC: car switched to safe bank 1 (overboost)" in _alarms(events)


def test_the_a_b_before_a_panic_is_dropped_and_plain_switches_behind_it_replace_each_other(tw, ports):
    port = _connect(tw, ports)
    before = len(port.frames)
    _hold_a_push(tw, port)
    tw.ostrich_ab()
    tw.ostrich_panic("overboost")
    tw.hw.submit(HW.SetEmulationBank(WORK))
    tw.hw.submit(HW.SetEmulationBank(B))                                # the last plain switch wins among the plain ones
    _let_go(tw, port, lambda: tw.panicked)
    _drain(tw)
    assert _switch_order(port, before) == [SAFE, B]


def test_going_back_is_never_held_up_by_an_old_verdict_about_the_working_bank(tw, ports):
    """Only the bank the car is about to be switched ONTO is checked, and only PANIC and A/B-to-B go onto a bank."""
    port = _connect(tw, ports)
    tw.ostrich_panic()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked)
    tw._bank_bad[WORK] = "its checksum is bad"
    before = len(port.frames)
    tw.ostrich_resume()
    wait_for((tw.hw.result, tw.hw.failed), lambda: not tw.panicked)
    assert port.emu == WORK and [f[:2] for f in port.frames[before:]] == [b"BE"]            # no bank read first
    tw.ostrich_ab()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.on_b)
    tw._bank_bad[WORK] = "its checksum is bad"
    before = len(port.frames)
    tw.ostrich_ab()                                             # back to A
    wait_for((tw.hw.result, tw.hw.failed), lambda: not tw.on_b)
    assert port.emu == WORK and [f[:2] for f in port.frames[before:]] == [b"BE"]


def test_switching_without_a_connection_asks_for_one_or_says_nothing(tw, sent, _no_modal_boxes):
    tw.ostrich_resume()
    tw.ostrich_ab()
    tw.ostrich_panic()
    assert _no_modal_boxes == [("information", "Connect the Ostrich first.")] * 2        # A/B and a manual PANIC; resume is silent
    assert sent == [] and tw._hw_switching == 0


def _ask(tw, session=None, what="PANIC", quiet=False, panic=True, bank=SAFE, reason=""):
    """A bank switch the window is waiting for, registered the way `_switch_async` does (for calling the handlers)."""
    from tsmec.app.main import _SwitchAsk

    ask = _SwitchAsk(bank, what, quiet, panic, tw._hw_session + 1 if session is None else session, reason)
    tw._hw_asks.append(ask)
    return ask


def test_the_answers_of_a_switch_that_is_not_a_panic_for_another_link_change_nothing(tw, ports, _no_modal_boxes, events):
    """`_switched` and `_switch_failed` called directly, each with the session of a link that is gone (the end to end
    tests reach these guards together with others). A switch that is not a PANIC says nothing about a gone link."""
    _connect(tw, ports)
    tw._bank_bad[SAFE] = "it's blank"
    tw._switch_failed(_ask(tw, what="A/B swap", panic=False), HW.HwFailure("cable out", "SerialException"))
    tw._switch_failed(_ask(tw, what="A/B swap", panic=False), HW.HwFailure("its checksum is bad", "BankRefused", fatal=False))
    tw._switch_failed(_ask(tw, what="A/B swap", panic=False), HW.HwFailure("replaced", "Superseded", fatal=False))
    tw._switched(_ask(tw, what="A/B swap", panic=False), True, lambda _r: pytest.fail("applied the answer of another link"), HW.Done())
    assert _no_modal_boxes == [] and tw._hw_connected() and tw._bank_bad[SAFE] == "it's blank"
    assert tw._hw_switching == 0                        # but each one was an answer, so each one was counted
    assert _alarms(events) == []


def test_every_answer_to_a_panic_for_another_link_is_reported_and_none_is_applied(tw, ports, _no_modal_boxes, events):
    """Review finding F2. A PANIC that did not happen (or happened on a link the window has dropped) is never silent:
    an alarm line and a status line saying so, and for the watchdog's one critical box per connection."""
    _connect(tw, ports)
    tw._bank_bad[SAFE] = "it's blank"
    old = tw._hw_session + 1
    cases = [("SerialException", "cable out"), ("BankRefused", "its checksum is bad"), ("Superseded", "replaced")]
    for kind, text in cases:
        tw.statusBar().clearMessage()
        before = len(_alarms(events))
        tw._switch_failed(_ask(tw, old, quiet=False), HW.HwFailure(text, kind, fatal=kind == "SerialException"))
        new = _alarms(events)[before:]
        assert len(new) == 1 and new[0].startswith("PANIC NOT done: "), (kind, new)
        assert tw.statusBar().currentMessage() == new[0]
    tw.statusBar().clearMessage()
    tw._switched(_ask(tw, old, quiet=False, reason="overboost"), True, lambda _r: pytest.fail("applied the answer of another link"), HW.Done())
    assert _alarms(events)[-1].startswith("PANIC: the car WAS switched to safe bank 1 (overboost)")
    assert tw.statusBar().currentMessage() == _alarms(events)[-1]
    assert _no_modal_boxes == [] and tw._hw_connected() and tw._bank_bad[SAFE] == "it's blank" and not tw.panicked
    assert tw._hw_switching == 0                        # each one was an answer, so each one was counted


def test_the_watchdogs_panic_that_did_not_happen_gets_one_critical_box_per_connection(tw, ports, _no_modal_boxes, monkeypatch):
    _connect(tw, ports)
    old = tw._hw_session + 1
    boxes = G._record_boxes(monkeypatch, lambda: [tw._switch_failed(_ask(tw, old, quiet=True, reason="Knock 6"),
                                                                    HW.HwFailure("replaced", "Superseded", fatal=False))
                                                 for _ in range(3)])     # more of them arrive while the box is open
    tw._switch_failed(_ask(tw, old, quiet=True, reason="Overboost"), HW.HwFailure("replaced", "Superseded", fatal=False))
    assert len(boxes) == 1 and boxes[0].startswith("PANIC was NOT done.") and "Overboost" in boxes[0]
    tw._switch_failed(_ask(tw, old + 1, quiet=True), HW.HwFailure("replaced", "Superseded", fatal=False))
    assert len(boxes) == 2                              # another connection: another box
    tw._switch_failed(_ask(tw, old + 2, quiet=False), HW.HwFailure("replaced", "Superseded", fatal=False))
    assert len(boxes) == 2                              # a PANIC the user asked for is not boxed (they are looking)


def test_the_switch_actions_are_enabled_again_after_a_failed_switch(tw, ports, _no_modal_boxes):
    port = _connect(tw, ports)
    port.hold()
    tw.ostrich_ab()
    assert port.reached.wait(BACKSTOP)
    assert not _action(tw, "A/B").isEnabled()
    port.pull()
    wait_for((tw.hw.result, tw.hw.failed, tw.hw.executor.link_lost), lambda: not tw._hw_connected() and tw._hw_switching == 0)
    # the switch gate is released; what is left is "no device", shown as disabled with the reason
    assert tw._hw_switching == 0
    for text in ("A/B", "Back to the working"):
        assert not _action(tw, text).isEnabled() and "Connect an Ostrich" in _action(tw, text).toolTip()
    assert len(_critical(_no_modal_boxes)) == 1


def test_panic_survives_a_tune_load_that_drops_the_pushes_around_it(tw, ports, synth_lf, events, monkeypatch):
    """A bind makes older binds and pushes stale (bind generation). The car's bank belongs to the link, not the tune:
    the PANIC still runs, and its answer is still applied."""
    port = _connect(tw, ports)
    _hold_a_push(tw, port)
    tw.ostrich_panic("overboost")
    monkeypatch.setattr(tw, "compare_on_connect", lambda *args, **kwargs: None)
    gen = tw._hw_gen
    tw._load(str(synth_lf))
    assert tw._hw_gen != gen and tw.live is None
    _let_go(tw, port, lambda: tw.panicked)
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None)
    assert port.emu == SAFE and "PANIC, car on safe bank 1" in tw.ost_label.text()
    assert "PANIC: car switched to safe bank 1 (overboost)" in _alarms(events)


@pytest.mark.parametrize("reason", ["overboost", ""])
def test_a_disconnect_that_drops_a_queued_panic_says_so_loudly(tw, ports, events, _no_modal_boxes, reason):
    """Review finding F2: the PANIC was asked for and never ran. The watchdog's gets a critical box, the user's an alarm
    line and a status line; both say it did not run and why."""
    port = _connect(tw, ports)
    _hold_a_push(tw, port)
    tw.ostrich_panic(reason)
    tw.ostrich_disconnect()
    assert tw._hw_session == 0
    port.release()
    _drain(tw)
    assert port.emu == WORK and not tw.panicked and not _switch_frames(port, SAFE)
    (line,) = [t for t in _alarms(events) if "NOT done" in t]
    assert line.startswith("PANIC NOT done: ") and "closed" in line
    assert tw.statusBar().currentMessage() == line
    boxes = _critical(_no_modal_boxes)
    assert len(boxes) == (1 if reason else 0)
    assert all(b.startswith("PANIC was NOT done.") and reason in b for b in boxes)
    assert tw._hw_switching == 0


def test_an_a_b_dropped_by_a_disconnect_stays_silent(tw, ports, events, _no_modal_boxes):
    port = _connect(tw, ports)
    _hold_a_push(tw, port)
    tw.ostrich_ab()
    tw.ostrich_disconnect()
    port.release()
    _drain(tw)
    assert [t for t in _alarms(events) if "NOT done" in t] == [] and _no_modal_boxes == [] and tw._hw_switching == 0


def test_a_panic_replaced_by_a_later_panic_is_not_a_panic_that_did_not_happen(tw, ports, events, _no_modal_boxes):
    """Two PANICs that differ (the second carries a re-check) are two queue entries: the later replaces the earlier. The
    car goes to the safe bank, so the earlier one is covered and says nothing."""
    port = _connect(tw, ports)
    _hold_a_push(tw, port)
    tw.log.watchdog.panic.emit("Knock 6 degrees")
    tw._bank_bad[SAFE] = "its checksum is bad"                  # the next PANIC carries a re-check: another command
    tw.log.watchdog.panic.emit("Overboost")
    _let_go(tw, port, lambda: tw.panicked and tw._hw_switching == 0)
    assert port.emu == SAFE and len(_switch_frames(port, SAFE)) == 1
    assert [t for t in _alarms(events) if "NOT done" in t] == [] and _critical(_no_modal_boxes) == []
    assert "PANIC: car switched to safe bank 1 (Overboost)" in _alarms(events)


def test_a_panic_that_failed_after_the_window_dropped_the_link_is_reported(tw, ports, events, _no_modal_boxes):
    port = _connect(tw, ports)
    port.hold()
    tw.ostrich_panic("overboost")
    assert port.reached.wait(BACKSTOP)                          # the switch frame is out, the ack is awaited
    tw.ostrich_disconnect()
    port.pull()                                                 # the cable goes: the switch fails on a link nobody watches
    _drain(tw)
    (line,) = [t for t in _alarms(events) if "NOT done" in t]
    assert line.startswith("PANIC NOT done: ") and "emulate bank 1" in line
    assert len(_critical(_no_modal_boxes)) == 1 and _critical(_no_modal_boxes)[0].startswith("PANIC was NOT done.")


def test_the_answer_to_a_panic_that_a_disconnect_overtook_is_reported_but_not_applied(tw, ports, events, _no_modal_boxes):
    """The switch itself was sent (the device is on the safe bank); the window has dropped that link. Nothing it shows
    or remembers may say the car is on the safe bank of a connection that is gone, but the user is told the PANIC ran
    (review finding F2: it used to be reported nowhere)."""
    port = _connect(tw, ports)
    port.hold()
    tw.ostrich_panic("overboost")
    assert port.reached.wait(BACKSTOP)                          # the switch frame is out, the ack is awaited
    tw.ostrich_disconnect()
    tw.statusBar().clearMessage()
    port.release()
    _drain(tw)
    assert port.emu == SAFE                                     # the device did switch ...
    assert not tw.panicked and "PANIC" not in tw.ost_label.text()       # ... the window does not show that link as panicked ...
    (line,) = [t for t in _alarms(events) if t.startswith("PANIC")]
    assert line.startswith("PANIC: the car WAS switched to safe bank 1 (overboost)") and "closed" in line    # ... but says so
    assert tw.statusBar().currentMessage() == line and _no_modal_boxes == []


def test_a_panic_that_never_ran_because_the_link_was_lost_is_logged_as_not_done(tw, ports, events, _no_modal_boxes):
    port = _connect(tw, ports)
    _hold_a_push(tw, port)
    tw.ostrich_panic("overboost")
    port.pull()                                                 # the push fails, the session ends, the PANIC is cancelled
    wait_for((tw.hw.result, tw.hw.failed, tw.hw.executor.link_lost),
             lambda: "PANIC NOT done: the link to the Ostrich was lost before it could be sent" in _alarms(events))
    assert len(_critical(_no_modal_boxes)) == 1                 # one box, for the loss; the PANIC adds a log line and a status
    assert not tw._hw_connected() and not tw.panicked and tw._hw_switching == 0
    assert tw.statusBar().currentMessage() == "PANIC NOT done: the link to the Ostrich was lost before it could be sent"


def test_a_panic_that_fails_on_the_device_shows_the_driver_text_once_and_drops_the_link(tw, ports, _no_modal_boxes):
    port = _connect(tw, ports)
    port.hold()
    tw.ostrich_panic("overboost")
    assert port.reached.wait(BACKSTOP)
    port.pull()
    wait_for((tw.hw.result, tw.hw.failed, tw.hw.executor.link_lost), lambda: not tw._hw_connected())
    (box,) = _critical(_no_modal_boxes)
    assert box.startswith("Ostrich error: emulate bank 1: expected 1 bytes, got 0 (timeout)")
    assert box.endswith("Live updates are off until you reconnect.") and not tw.panicked


# ----- the watchdog, F12, F9 and the toolbar button end to end -----
def test_the_watchdog_panic_signal_switches_the_car_end_to_end(tw, ports, events, _no_modal_boxes):
    port = _connect(tw, ports)
    tw.log.watchdog.panic.emit("Overboost 23.1 psi")
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked)
    assert port.emu == SAFE and _no_modal_boxes == []           # automatic: no modal box in the driver's face
    assert tw.statusBar().currentMessage() == "PANIC: the car is running safe bank 1 (Overboost 23.1 psi)"
    assert "PANIC: car switched to safe bank 1 (Overboost 23.1 psi)" in _alarms(events)
    assert "PANIC" in tw.ost_label.text() and tw.ost_label.styleSheet() == "color:#d64545;font-weight:bold"


def test_f12_f9_and_the_toolbar_button_are_live_and_do_the_work(tw, ports):
    port = _connect(tw, ports)
    panic, ab = _action(tw, "PANIC"), _action(tw, "A/B")
    assert panic.shortcut().toString() == "F12" and ab.shortcut().toString() == "F9"
    button = tw.toolbar.widgetForAction(panic)
    assert panic.isEnabled() and button is not None and button.isEnabled()
    assert ab.isEnabled() and _action(tw, "Back to the working").isEnabled()
    panic.trigger()                                             # what F12 and the button do
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked)
    assert port.emu == SAFE
    _action(tw, "Back to the working").trigger()
    wait_for((tw.hw.result, tw.hw.failed), lambda: not tw.panicked)
    ab.trigger()                                                # F9
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.on_b)
    assert port.emu == B


# ----- a PANIC asked while a connect is in flight (review finding F10) -----
def _connect_in_flight(tw, ports):
    ports.hold_new = True
    assert tw._ostrich_open("")
    port = ports.get(1)
    assert port.reached.wait(BACKSTOP)                          # the worker is blocked in the connect's first read
    assert not tw._hw_connected() and tw._connects_pending == 1
    return port


def test_a_watchdog_panic_while_a_connect_is_in_flight_is_logged_shown_and_boxed_once(tw, ports, events, _no_modal_boxes):
    """The watchdog's PANIC has nothing to switch yet: it used to vanish without a trace (a drive that trips the watchdog
    during a reconnect heard nothing). Now the log, the status line and one box per connect say it was NOT done."""
    port = _connect_in_flight(tw, ports)
    _no_modal_boxes.clear()
    tw.statusBar().clearMessage()
    tw.log.watchdog.panic.emit("Overboost 23.1 psi")
    line = "PANIC NOT done: the Ostrich is still connecting, so nothing could be sent"
    assert _alarms(events) == [line] and tw.statusBar().currentMessage() == line
    (box,) = _critical(_no_modal_boxes)
    assert box.startswith("PANIC was NOT done.") and "Overboost 23.1 psi" in box and "still connecting" in box
    tw.log.watchdog.panic.emit("Lean 16.2 AFR")                 # every request is noted, the box is once per connect
    assert _alarms(events) == [line, line] and len(_critical(_no_modal_boxes)) == 1
    assert port.emu == WORK and not _switch_frames(port, SAFE)
    port.release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None)
    tw.log.watchdog.panic.emit("Knock 6 degrees")               # and once connected it is the normal PANIC
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked)
    assert port.emu == SAFE and len(_critical(_no_modal_boxes)) == 1


def test_a_manual_panic_while_a_connect_is_in_flight_says_so_in_a_box_and_the_log(tw, ports, events, _no_modal_boxes):
    port = _connect_in_flight(tw, ports)
    _no_modal_boxes.clear()
    tw.ostrich_panic()
    assert _no_modal_boxes == [("information", "PANIC was not done: the Ostrich is still connecting.\n\nTry again when it "
                                               "is connected.")]
    assert _alarms(events) == ["PANIC NOT done: the Ostrich is still connecting, so nothing could be sent"]
    assert tw.statusBar().currentMessage() == _alarms(events)[0]
    port.release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None)


def test_a_watchdog_panic_after_the_connect_was_cancelled_or_with_nothing_connected_stays_quiet(tw, ports, events, _no_modal_boxes):
    port = _connect_in_flight(tw, ports)
    tw.ostrich_disconnect()                                     # the connect is abandoned: nothing is coming
    _no_modal_boxes.clear()
    tw.log.watchdog.panic.emit("Knock")
    assert _alarms(events) == [] and _no_modal_boxes == []
    port.release()
    _drain(tw)
    tw.log.watchdog.panic.emit("Knock")
    assert _alarms(events) == [] and _no_modal_boxes == []


def test_panic_with_nothing_connected_is_quiet_for_the_watchdog_and_asks_for_a_connection_otherwise(tw, _no_modal_boxes):
    tw.log.watchdog.panic.emit("Knock")
    assert _no_modal_boxes == []
    tw.ostrich_panic()
    assert _no_modal_boxes == [("information", "Connect the Ostrich first.")]


def test_slice5_bulk_actions_are_no_longer_switched_off(tw, ports):
    _connect(tw, ports)
    assert not hasattr(tw, "hw_banner")
    # connected to a (simulated) Ostrich: the One ROM commit is One ROM only, so it is shown but disabled with a
    # reason (ticket 15); the other six are live.
    prefixes = ("Connect a One ROM", "Compare with", "Banks", "Copy the working", "Write BIN", "Read BIN")
    assert all(a.isEnabled() for a in tw.ostrich_menu.actions() if a.text().startswith(prefixes))
    (commit,) = [a for a in tw.ostrich_menu.actions() if a.text().startswith("One ROM: save")]
    assert commit.isVisible() and not commit.isEnabled() and "One ROM" in commit.toolTip()


# ----- a bank nobody has checked yet (review finding F3) -----
@pytest.fixture
def check_held(monkeypatch):
    """The worker's bank check after a bind blocks until `go` is set: for as long as it does, the window has no verdict."""
    from tsmec.hw import session

    entered, go = threading.Event(), threading.Event()
    real = session._HANDLERS[HW.CheckBanks]

    def slow(self, cmd):
        entered.set()
        assert go.wait(BACKSTOP)
        return real(self, cmd)
    monkeypatch.setitem(session._HANDLERS, HW.CheckBanks, slow)
    yield entered, go
    go.set()


def test_a_panic_asked_before_the_bank_check_has_answered_is_checked_on_the_worker(tw, ports, check_held, _no_modal_boxes, events):
    """Inline mode has the verdict when it binds. Threaded, the verdict arrives later; a PANIC in between must not go onto a
    bank nobody has looked at: the switch carries the check, and the worker refuses a blank safe bank with the inline text."""
    entered, go = check_held
    ports.good_banks = False                                    # blank banks 1 and 2
    assert tw._ostrich_open("")
    _until(lambda: entered.is_set() and tw.live is not None)                                      # bound; the check is in flight, so there is no verdict
    port = ports.get(1)
    assert tw._bank_bad == {}
    _no_modal_boxes.clear()
    tw.ostrich_panic()
    go.set()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked or bool(_critical(_no_modal_boxes)))
    (box,) = _critical(_no_modal_boxes)
    assert box.startswith("PANIC not done: bank 1 can't run (it's blank).")
    assert tw.statusBar().currentMessage().startswith("PANIC not done: bank 1 it's blank.")
    assert "PANIC NOT done: bank 1 can't run (it's blank)" in _alarms(events)
    assert port.emu == WORK and not tw.panicked and not _switch_frames(port, SAFE)
    assert tw._hw_connected()                                   # a refusal is not a fault


def test_an_a_b_swap_asked_before_the_bank_check_has_answered_checks_bank_b_too(tw, ports, check_held, _no_modal_boxes):
    entered, go = check_held
    ports.good_banks = False
    assert tw._ostrich_open("")
    _until(lambda: entered.is_set() and tw.live is not None)
    port = ports.get(1)
    _no_modal_boxes.clear()
    tw.ostrich_ab()
    go.set()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.on_b or bool(_critical(_no_modal_boxes)))
    assert _critical(_no_modal_boxes)[0].startswith("A/B swap not done: bank 2 can't run (it's blank)")
    assert port.emu == WORK and not tw.on_b and not _switch_frames(port, B)


def test_a_panic_before_the_verdict_onto_a_runnable_bank_reads_it_then_switches(tw, ports, check_held, _no_modal_boxes):
    entered, go = check_held
    assert tw._ostrich_open("")                                 # good banks (the fixture's default)
    _until(lambda: entered.is_set() and tw.live is not None)
    port = ports.get(1)
    before = len(port.frames)
    tw.ostrich_panic()
    go.set()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked)
    kinds = [f[:2] for f in port.frames[before:] if f[:2] in (b"ZR", b"BE") and (f[:2] == b"ZR" or f[2] == SAFE)]
    assert kinds[-1] == b"BE" and b"ZR" in kinds                # the bank was read before the switch, in the same command
    assert port.emu == SAFE and _critical(_no_modal_boxes) == []


def test_the_window_has_no_verdict_from_a_bind_until_its_bank_check_answers_and_after_a_disconnect(tw, ports, check_held):
    entered, go = check_held
    assert tw._ostrich_open("")
    _until(lambda: entered.is_set() and tw.live is not None)
    assert not tw._bank_checked and tw._bank_check(SAFE) is not None and tw._bank_check(B) is not None
    assert tw._bank_check(SAFE).why == ""                       # no earlier verdict to fall back on
    go.set()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw._bank_checked)
    assert tw._bank_check(SAFE) is None                         # a good verdict: no read
    tw._bank_bad[SAFE] = "its checksum is bad"
    assert tw._bank_check(SAFE).why == "its checksum is bad"    # a bad one: read again, the verdict stands if unreadable
    tw._bind_async(False)                                       # a new bind: the old verdicts are not the new ones
    assert not tw._bank_checked and tw._bank_check(SAFE) is None  # the new bind has no image yet
    tw.ostrich_disconnect()
    assert not tw._bank_checked and tw._bank_bad == {}


# ----- the check cannot be built (review finding F4) -----
def _cal_bytes_raises(monkeypatch):
    from tsmec.cal import binimage

    def broken(cal):
        raise RuntimeError("cal_bytes broke")
    monkeypatch.setattr(binimage, "cal_bytes", broken)


def test_a_panic_refuses_with_the_verdict_it_holds_when_the_check_cannot_be_built(tw, ports, _no_modal_boxes, events, sent, monkeypatch):
    """Inline `_bank_refused` catches whatever goes wrong while it prepares the re-check, keeps the earlier verdict and
    refuses with the usual text. Threaded `ostrich_panic` raised instead (a traceback on stderr, nothing sent, no
    message). A refusal is the answer that cannot put the car on a bank known bad."""
    port = _blank_banks_connect(tw, ports)
    _no_modal_boxes.clear()
    sent.clear()
    _cal_bytes_raises(monkeypatch)
    tw.ostrich_panic()                                          # must not raise
    wait_for((tw.hw.result, tw.hw.failed), lambda: bool(_critical(_no_modal_boxes)))
    assert _critical(_no_modal_boxes) == [REFUSED_BOX]
    assert tw.statusBar().currentMessage() == REFUSED_STATUS
    assert "PANIC NOT done: bank 1 can't run (it's blank)" in _alarms(events)
    assert [type(cmd).__name__ for cmd, _ticket in sent] == ["SetEmulationBank"] and tw._hw_switching == 0 and tw._hw_connected()
    assert sent[0][0].check.ref is None and sent[0][0].check.cal_len == 0  # the worker got the reference-less fallback
    assert port.emu == WORK and not tw.panicked and tw._bank_bad[SAFE] == "it's blank"


def test_the_watchdog_and_a_b_refuse_the_same_way_when_the_check_cannot_be_built(tw, ports, _no_modal_boxes, events, sent, monkeypatch):
    _blank_banks_connect(tw, ports)
    _no_modal_boxes.clear()
    sent.clear()
    _cal_bytes_raises(monkeypatch)
    tw.log.watchdog.panic.emit("Knock 6 degrees")               # the watchdog: the log and the status line, no box
    wait_for((tw.hw.result, tw.hw.failed), lambda: "PANIC NOT done: bank 1 can't run (it's blank)" in _alarms(events))
    assert _critical(_no_modal_boxes) == []
    tw.ostrich_ab()
    wait_for((tw.hw.result, tw.hw.failed), lambda: bool(_critical(_no_modal_boxes)))
    assert _critical(_no_modal_boxes)[0].startswith("A/B swap not done: bank 2 can't run (it's blank)")
    assert [type(cmd).__name__ for cmd, _ticket in sent] == ["SetEmulationBank", "SetEmulationBank"] and tw._hw_switching == 0 and not tw.on_b


def test_without_a_verdict_and_without_a_reference_the_worker_still_checks_the_bank(tw, ports, check_held, _no_modal_boxes, monkeypatch):
    """Nothing is held to refuse with, so the switch carries the check it can build (no reference image, so no comparison
    of the firmware build): a blank bank is still caught on the worker."""
    entered, go = check_held
    ports.good_banks = False
    assert tw._ostrich_open("")
    _until(lambda: entered.is_set() and tw.live is not None)
    port = ports.get(1)
    _no_modal_boxes.clear()
    _cal_bytes_raises(monkeypatch)
    tw.ostrich_panic()
    go.set()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked or bool(_critical(_no_modal_boxes)))
    assert _critical(_no_modal_boxes)[0].startswith("PANIC not done: bank 1 can't run (it's blank)")
    assert port.emu == WORK and not tw.panicked


# ----- waiters of one queue entry hear one failure: report it once (review finding F9) -----
def _two_merged_panics_refused(tw, ports, monkeypatch, first, second):
    """Blank banks, a push in flight, two PANICs that merge into one queued switch; the box stub runs the event loop while
    it is open, so a second box that only appears because the other waiter is delivered inside it is seen."""
    port = _blank_banks_connect(tw, ports)
    boxes = G._record_boxes(monkeypatch, lambda: wait_for((tw.hw.failed,), lambda: tw._hw_switching == 0))
    _hold_a_push(tw, port)
    tw.ostrich_panic(first)
    tw.ostrich_panic(second)
    (entry,) = [e for e in tw.hw.executor.worker.queue.queued() if isinstance(e.cmd, HW.SetEmulationBank)]
    assert len(entry.tickets) == 2                              # merged: one entry, two waiters
    port.release()
    wait_for((tw.hw.result, tw.hw.failed, tw.hw.executor.link_lost), lambda: tw._hw_switching == 0)
    assert port.emu == WORK
    return boxes


def test_two_f12_presses_that_merge_and_are_refused_give_one_box_and_one_alarm(tw, ports, events, monkeypatch):
    boxes = _two_merged_panics_refused(tw, ports, monkeypatch, "", "")
    assert len(boxes) == 1 and boxes[0].startswith("PANIC not done: bank 1 can't run (it's blank)")
    assert _alarms(events).count("PANIC NOT done: bank 1 can't run (it's blank)") == 1


def test_two_watchdog_alarms_that_merge_and_are_refused_give_one_alarm_and_no_box(tw, ports, events, monkeypatch):
    boxes = _two_merged_panics_refused(tw, ports, monkeypatch, "Knock 6 degrees", "Lean 16.2 AFR")
    assert boxes == [] and _alarms(events).count("PANIC NOT done: bank 1 can't run (it's blank)") == 1


@pytest.mark.parametrize("first, second", [("Knock 6 degrees", ""), ("", "Knock 6 degrees")])
def test_a_person_and_the_watchdog_merged_into_one_refused_panic_give_the_person_one_box(tw, ports, events, monkeypatch, first, second):
    boxes = _two_merged_panics_refused(tw, ports, monkeypatch, first, second)
    assert len(boxes) == 1 and _alarms(events).count("PANIC NOT done: bank 1 can't run (it's blank)") == 1


def test_a_refusal_after_the_first_one_was_told_is_told_again_it_is_a_new_request(tw, ports, events, monkeypatch):
    port = _blank_banks_connect(tw, ports)
    boxes = G._record_boxes(monkeypatch)
    for _ in range(2):
        tw.ostrich_panic()
        wait_for((tw.hw.result, tw.hw.failed), lambda: tw._hw_switching == 0)
    assert len(boxes) == 2 and _alarms(events).count("PANIC NOT done: bank 1 can't run (it's blank)") == 2
    assert port.emu == WORK


def test_merged_panics_dropped_by_a_disconnect_are_one_report_not_one_per_waiter(tw, ports, events, monkeypatch):
    port = _connect(tw, ports)
    boxes = G._record_boxes(monkeypatch)
    _hold_a_push(tw, port)
    tw.log.watchdog.panic.emit("Knock 6 degrees")
    tw.log.watchdog.panic.emit("Lean 16.2 AFR")
    tw.ostrich_disconnect()
    port.release()
    _drain(tw)
    assert len([t for t in _alarms(events) if "PANIC NOT done" in t]) == 1 and len(boxes) == 1


def test_the_same_failure_heard_twice_is_told_once_whether_the_link_is_current_or_gone(tw, ports, events, _no_modal_boxes):
    """Direct calls with ONE failure object, which is what the waiters of one queue entry are given."""
    _connect(tw, ports)
    refused = HW.HwFailure("it's blank", "BankRefused", fatal=False)
    tw._switch_failed(_ask(tw, tw._hw_session, quiet=False), refused)
    tw._switch_failed(_ask(tw, tw._hw_session, quiet=False), refused)
    assert len(_critical(_no_modal_boxes)) == 1 and _alarms(events).count("PANIC NOT done: bank 1 can't run (it's blank)") == 1
    gone = HW.HwFailure("cable out", "SerialException")
    tw._switch_failed(_ask(tw, tw._hw_session + 1, quiet=False), gone)
    tw._switch_failed(_ask(tw, tw._hw_session + 1, quiet=False), gone)
    assert len([t for t in _alarms(events) if "cable out" in t]) == 1
    tw._switch_failed(_ask(tw, tw._hw_session, quiet=False), HW.HwFailure("it's blank", "BankRefused", fatal=False))
    assert len(_critical(_no_modal_boxes)) == 2                 # another failure object is another entry: told again


# ======================================================================== the bank check after a bind: stale results
def test_a_bank_check_that_a_disconnect_overtook_is_not_applied(tw, ports, _no_modal_boxes, monkeypatch):
    from tsmec.hw import session

    entered, go = threading.Event(), threading.Event()
    real = session._HANDLERS[HW.CheckBanks]

    def slow(self, cmd):                                        # on the worker: hold the check until the GUI says so
        entered.set()
        assert go.wait(BACKSTOP)
        return real(self, cmd)
    monkeypatch.setitem(session._HANDLERS, HW.CheckBanks, slow)
    ports.good_banks = False                                    # so that applying it would show a box
    try:
        assert tw._ostrich_open("")
        _until(lambda: entered.is_set() and tw.live is not None)                                  # the bind's answer has to be delivered first
        _no_modal_boxes.clear()
        tw.ostrich_disconnect()
        go.set()
        _drain(tw)
    finally:
        go.set()
    assert [k for k, _ in _no_modal_boxes] == [] and tw._bank_bad == {}


def test_banks_checked_ignores_an_older_generation_and_replaces_the_verdicts_for_the_current_one(tw, ports):
    _connect(tw, ports)
    res = HW.BankVerdicts({SAFE: "its checksum is bad", B: None}, {})
    tw._banks_checked(tw._hw_gen - 1, (SAFE, B), SAFE, res)
    assert tw._bank_bad == {SAFE: None, B: None}
    tw._banks_checked(tw._hw_gen, (SAFE, B), SAFE, res)
    assert tw._bank_bad == {SAFE: "its checksum is bad", B: None}


def test_no_bank_check_without_banks_and_the_old_verdicts_do_not_outlive_the_link(tw, ports):
    _connect(tw, ports)
    tw._bank_bad = {SAFE: "it's blank"}
    tw.ostrich_disconnect()
    assert tw._bank_bad == {}
    _connect(tw, ports, 2)
    assert tw._bank_bad == {SAFE: None, B: None}
    import dataclasses
    tw._hw_info_now = dataclasses.replace(tw._hw_info_now, has_banks=False)
    tw._check_banks_async()
    assert tw._bank_bad == {}


# ======================================================================== the trace
def _addr_of(tw, name="MPSHFT"):
    d = tw.tune.cal.by_name[name].data[0]
    return {id(x): a for a, x in ost.cal_layout(tw.tune.cal)}[id(d)]


@pytest.fixture
def marks(tw, monkeypatch):
    """What the window paints as 'the ECU is reading here': every `set_trace` call, with the thread it ran on."""
    got = []
    monkeypatch.setattr(tw.tune, "set_trace", lambda m: got.append((dict(m), threading.get_ident())))
    return got


def _trace_on(tw, quiet_timer=True):
    tw.trace_act.setChecked(True)
    tw.ostrich_trace(True)
    assert not tw.trace_act.isEnabled()                         # off until the Ostrich has answered
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.trace_timer.isActive())
    assert tw.trace_act.isEnabled()
    if quiet_timer:
        tw.trace_timer.setInterval(3_600_000)                   # the test ticks by hand: no poll behind its back


def test_trace_starts_polls_and_stops_on_the_worker(tw, ports, marks):
    port = _connect(tw, ports)
    marks.clear()
    port.hits += [_addr_of(tw)] * 16                            # the worker is idle and no trace runs: nothing reads this yet
    tw.trace_act.setChecked(True)
    tw.ostrich_trace(True)
    wait_for((tw.hw.result, tw.hw.failed), lambda: bool(marks))        # the 200 ms timer polls by itself
    assert port.trace is not None
    (active, thread) = marks[0]
    assert active and thread == threading.get_ident()           # painted on the GUI thread
    assert port.thread_ids.isdisjoint({threading.get_ident()})
    tw.ostrich_trace(False)
    assert not tw.trace_timer.isActive() and not tw.trace_act.isEnabled()
    wait_for((tw.hw.result, tw.hw.failed), lambda: marks[-1][0] == {})
    assert port.trace is None and tw.trace_act.isEnabled()


def test_trace_needs_an_ostrich_with_a_trace_and_a_tune(tw, ports, _no_modal_boxes):
    import dataclasses
    tw.trace_act.setChecked(True)
    tw.ostrich_trace(True)                                      # nothing connected
    assert not tw.trace_act.isChecked() and _no_modal_boxes[-1] == ("information", "Connect the Ostrich with a tune open first.")
    _connect(tw, ports)
    tw._hw_info_now = dataclasses.replace(tw._hw_info_now, name="One ROM", can_trace=False)
    tw.trace_act.setChecked(True)
    tw.ostrich_trace(True)
    assert not tw.trace_act.isChecked() and _no_modal_boxes[-1][1].startswith("A One ROM can't show where the ECU is reading")


def test_the_trace_menu_item_waits_for_the_answer_so_a_start_cannot_pile_up_behind_a_start(tw, ports, sent):
    port = _connect(tw, ports)
    sent.clear()
    port.hold()
    tw.trace_act.setChecked(True)
    tw.ostrich_trace(True)
    assert port.reached.wait(BACKSTOP) and not tw.trace_act.isEnabled()
    tw.trace_act.trigger()                                      # a disabled action does nothing: no second command
    assert [type(c).__name__ for c, _t in sent] == ["TraceStart"]
    port.release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.trace_timer.isActive())
    assert tw.trace_act.isEnabled() and tw.trace_act.isChecked()


def test_switching_the_trace_off_before_the_start_is_answered_never_starts_the_polls(tw, ports, marks):
    port = _connect(tw, ports)
    port.hold()
    tw.trace_act.setChecked(True)
    tw.ostrich_trace(True)
    assert port.reached.wait(BACKSTOP)
    tw.trace_act.setChecked(False)                              # the menu item is off for clicks, but a script can do this
    port.release()
    _drain(tw)
    assert not tw.trace_timer.isActive()


def test_a_start_that_a_disconnect_overtook_does_not_start_the_polls(tw, ports):
    port = _connect(tw, ports)
    port.hold()
    tw.trace_act.setChecked(True)
    tw.ostrich_trace(True)
    assert port.reached.wait(BACKSTOP)
    tw.ostrich_disconnect()
    port.release()
    _drain(tw)
    assert not tw.trace_timer.isActive() and not tw.trace_act.isChecked()
    assert tw.trace_act not in tw._ost_trace_wait and not tw.trace_act.isEnabled()   # no longer waiting; no device


def test_trace_handlers_drop_what_belongs_to_another_link_or_state(tw, ports, marks):
    """Each guard on its own, called directly (the end to end tests above reach most of them through two at once)."""
    _connect(tw, ports)
    _trace_on(tw)
    marks.clear()
    hits = HW.TraceHits((_addr_of(tw),) * 4)
    tw._trace_polled(tw._hw_gen - 1, hits)                      # a poll of an older link or tune
    assert marks == []
    tw.trace_timer.stop()
    tw._trace_polled(tw._hw_gen, hits)                          # a poll that arrives after the trace was switched off
    assert marks == []
    tw.trace_timer.start(3_600_000)
    tw._trace_polled(tw._hw_gen, hits)
    tw._trace_polled(tw._hw_gen, hits)                          # the same answer again (a merged waiter): once
    assert len(marks) == 1
    tw.trace_timer.stop()
    tw.trace_act.setChecked(True)
    tw.trace_act.setEnabled(False)
    tw._trace_started(tw._hw_session + 1, HW.Done())            # a start answered for another link
    assert not tw.trace_timer.isActive() and tw.trace_act.isEnabled()
    tw.trace_act.setChecked(False)
    tw._trace_started(tw._hw_session, HW.Done())                # a start answered after the item was switched off
    assert not tw.trace_timer.isActive()
    tw._trace_stopped(tw._hw_session + 1, HW.Done())
    assert len(marks) == 1                                      # a stop answered for another link clears nothing
    tw._trace_stopped(tw._hw_session, HW.Done())
    assert marks[-1][0] == {}


def test_a_stale_trace_failure_shows_nothing(tw, ports, _no_modal_boxes):
    _connect(tw, ports)
    bad = HW.HwFailure("device said no", "OstrichError")
    tw._trace_poll_failed(tw._hw_gen - 1, bad)
    tw._trace_cmd_failed(tw._hw_session + 1, bad)
    assert _no_modal_boxes == [] and tw._hw_connected()
    tw.trace_act.setChecked(True)
    tw.trace_act.setEnabled(False)
    tw._trace_cmd_failed(tw._hw_session, HW.HwFailure("Hardware busy: nothing was sent.", "Busy", fatal=False))
    assert not tw.trace_act.isChecked() and tw.trace_act.isEnabled() and _no_modal_boxes == []     # not asked: say so
    assert tw.statusBar().currentMessage() == "Hardware busy: nothing was sent."
    tw.trace_act.setChecked(True)
    tw._trace_cmd_failed(tw._hw_session, HW.HwFailure("A newer command replaced this one.", "Superseded", fatal=False))
    assert tw.trace_act.isChecked() and _no_modal_boxes == []        # a command that never ran is not a fault
    tw.trace_act.setChecked(False)
    for kind in ("Dropped", "Superseded", "Cancelled", "Closed", "Busy"):      # a poll that never ran is not a fault
        tw._trace_poll_failed(tw._hw_gen, HW.HwFailure("never sent", kind, fatal=False))
    assert _no_modal_boxes == [] and tw._hw_connected()


def test_a_failing_poll_ends_the_trace_and_the_link_with_one_box(tw, ports, _no_modal_boxes, monkeypatch):
    _connect(tw, ports)
    _trace_on(tw)
    monkeypatch.setattr(ost.Ostrich, "trace_hits", lambda self, *a: (_ for _ in ()).throw(ost.OstrichError("lost")))
    tw._trace_tick()
    wait_for((tw.hw.result, tw.hw.failed, tw.hw.executor.link_lost), lambda: not tw._hw_connected())
    assert not tw.trace_timer.isActive() and not tw.trace_act.isChecked()
    (box,) = _critical(_no_modal_boxes)
    assert box == "Ostrich error: lost\n\nLive updates are off until you reconnect."


def test_a_failing_start_ends_the_link_and_gives_the_menu_item_back(tw, ports, _no_modal_boxes):
    port = _connect(tw, ports)
    port.hold()
    tw.trace_act.setChecked(True)
    tw.ostrich_trace(True)
    assert port.reached.wait(BACKSTOP)
    port.pull()
    wait_for((tw.hw.result, tw.hw.failed, tw.hw.executor.link_lost), lambda: not tw._hw_connected())
    assert not tw.trace_act.isChecked() and not tw.trace_timer.isActive()
    assert tw.trace_act not in tw._ost_trace_wait and not tw.trace_act.isEnabled()   # given back: only "connect first" is left
    assert len(_critical(_no_modal_boxes)) == 1


def test_ticks_that_pile_up_behind_a_busy_worker_submit_one_poll_and_get_one_answer(tw, ports, marks, monkeypatch, sent):
    """Review finding F7: a tick used to submit a poll whether or not the last one had come back, so 300 ticks of a
    blocked worker became one queued poll holding 300 tickets (merged by the queue). The window now skips a tick
    while its poll is outstanding."""
    port = _connect(tw, ports)
    _trace_on(tw)
    marks.clear()
    sent.clear()
    polled = []
    addr = _addr_of(tw)
    monkeypatch.setattr(ost.Ostrich, "trace_hits", lambda self, *a: polled.append(threading.get_ident()) or [addr] * 4)
    _hold_a_push(tw, port)
    for _ in range(300):
        tw._trace_tick()
    assert [type(c).__name__ for c, _t in sent].count("TracePoll") == 1          # one poll asked for, not 300
    (entry,) = [e for e in tw.hw.executor.worker.queue.queued() if isinstance(e.cmd, HW.TracePoll)]
    assert len(entry.tickets) == 1
    _let_go(tw, port, lambda: bool(marks))
    _drain(tw)
    assert len(polled) == 1 and len(marks) == 1                 # the device was asked once, the window painted once
    assert polled[0] == tw.hw.executor.worker.thread_ident
    n = len(sent)
    tw._trace_tick()                                            # the answer is in: the next tick polls again
    assert [type(c).__name__ for c, _t in sent[n:]] == ["TracePoll"]
    _drain(tw)


def test_a_tick_while_a_poll_is_in_flight_asks_for_nothing_and_the_next_one_after_the_answer_does(tw, ports, marks, monkeypatch, sent):
    _connect(tw, ports)
    _trace_on(tw)
    sent.clear()
    polled, inside, gate = [], threading.Event(), threading.Event()

    def held(self, *a):
        polled.append(1)
        if len(polled) == 1:
            inside.set()
            assert gate.wait(BACKSTOP)
        return []
    monkeypatch.setattr(ost.Ostrich, "trace_hits", held)
    tw._trace_tick()
    assert inside.wait(BACKSTOP)                                # the first poll is in flight, blocked inside the device call
    for _ in range(5):
        tw._trace_tick()
    assert tw.hw.executor.worker.queue.queued() == []           # nothing queued behind it
    assert [type(c).__name__ for c, _t in sent] == ["TracePoll"]
    gate.set()
    wait_for((tw.hw.result, tw.hw.failed), lambda: bool(sent) and sent[0][1].done and tw._poll_out is None)
    tw._trace_tick()
    wait_for((tw.hw.result, tw.hw.failed), lambda: len(polled) == 2)      # (a sentinel would replace a queued poll: not before)
    _drain(tw)
    assert len(polled) == 2


def test_the_outstanding_poll_is_forgotten_when_it_fails_to_run_or_belongs_to_an_older_bind(tw, ports, marks):
    _connect(tw, ports)
    _trace_on(tw)
    gen = tw._hw_gen
    for kind in ("Dropped", "Superseded", "Cancelled", "Closed", "Busy"):
        tw._poll_out = gen
        tw._trace_poll_failed(gen, HW.HwFailure("never sent", kind, fatal=False))
        assert tw._poll_out is None, kind                       # a poll that never ran must not block the next tick
    tw._poll_out = gen
    tw._trace_polled(gen, HW.TraceHits(()))
    assert tw._poll_out is None
    tw._poll_out = gen - 1                                      # a poll of an older link or tune is still out: no block
    sent_before = []
    tw.hw.submit = lambda cmd, **kw: sent_before.append(cmd)    # (the instance attribute goes with the window)
    tw._trace_tick()
    assert [type(c).__name__ for c in sent_before] == ["TracePoll"] and tw._poll_out == gen
    tw._trace_polled(gen - 1, HW.TraceHits(()))                 # and the old one's answer does not clear the new one's mark
    tw._trace_poll_failed(gen - 1, HW.HwFailure("never sent", "Dropped", fatal=False))
    assert tw._poll_out == gen
    del tw.hw.submit


def test_a_poll_is_dropped_quietly_while_other_work_waits(tw, ports, marks, monkeypatch):
    port = _connect(tw, ports)
    _trace_on(tw)
    marks.clear()
    called = []
    monkeypatch.setattr(ost.Ostrich, "trace_hits", lambda self, *a: called.append(1) or [])
    done = Resolved(tw.hw)
    _hold_a_push(tw, port)
    _edit(tw, 2)                                                # a second push waits behind the first
    tw.statusBar().clearMessage()
    tw._trace_tick()
    done.wait(1)                                                # the poll is refused at once: 'Dropped'
    (poll,) = [t for t in done.tickets if isinstance(t.cmd, HW.TracePoll)]
    assert poll.failure.kind == "Dropped"
    assert tw.statusBar().currentMessage() == "" and tw._hw_connected() and marks == []
    _let_go(tw, port, lambda: tw.live.in_sync())
    _drain(tw)
    assert called == []


def test_a_poll_in_flight_when_the_trace_is_switched_off_paints_nothing(tw, ports, marks, monkeypatch):
    port = _connect(tw, ports)
    _trace_on(tw)
    marks.clear()
    addr = _addr_of(tw)
    inside, gate = threading.Event(), threading.Event()

    def held(self, *a):
        inside.set()
        assert gate.wait(BACKSTOP)
        return [addr] * 4
    monkeypatch.setattr(ost.Ostrich, "trace_hits", held)
    tw._trace_tick()
    assert inside.wait(BACKSTOP)
    tw.ostrich_trace(False)                                     # off: the timer stops now, the stop waits behind the poll
    gate.set()
    wait_for((tw.hw.result, tw.hw.failed), lambda: bool(marks) and tw.trace_act.isEnabled())
    assert [m for m, _t in marks] == [{}]                       # only the clearing, never the late hits
    assert port.trace is None


def test_a_poll_answer_that_a_disconnect_overtook_is_not_painted(tw, ports, marks, monkeypatch):
    port = _connect(tw, ports)
    _trace_on(tw)
    addr = _addr_of(tw)
    inside, gate = threading.Event(), threading.Event()

    def held(self, *a):
        inside.set()
        assert gate.wait(BACKSTOP)
        return [addr] * 4
    monkeypatch.setattr(ost.Ostrich, "trace_hits", held)
    tw._trace_tick()
    assert inside.wait(BACKSTOP)
    tw.ostrich_disconnect()
    n = len(marks)                                              # the disconnect itself cleared the marks
    gate.set()
    _drain(tw)
    assert len(marks) == n and marks[-1][0] == {} and not tw.trace_timer.isActive()
    assert port.trace is None and port.closed                   # and the worker stopped the trace and closed the port


def test_disconnecting_with_a_trace_running_stops_it_on_the_device_and_clears_the_marks(tw, ports, marks):
    port = _connect(tw, ports)
    _trace_on(tw)
    tw.ostrich_disconnect()
    assert not tw.trace_timer.isActive() and not tw.trace_act.isChecked() and marks[-1][0] == {}
    _drain(tw)
    assert port.trace is None and port.closed and b"t" in port.frames       # the soft stop went out before the close
    assert tw.hw.executor.worker.queue.queued() == []


def test_panic_while_the_trace_runs_pauses_and_restarts_the_trace_around_the_switch(tw, ports, marks):
    """The driver pauses a streaming trace around any other command (`_untraced`); the PANIC must still get through."""
    port = _connect(tw, ports)
    _trace_on(tw)
    tw.ostrich_panic("overboost")
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.panicked)
    assert port.emu == SAFE and port.trace is not None and tw.trace_timer.isActive()


# ======================================================================== flag off
def test_flag_off_never_enters_the_threaded_paths(flag_off_window, synth_lf, monkeypatch, _no_modal_boxes):
    """The slice 4b methods are the only way the threaded paths are entered; with the flag off none of them runs. (The
    inline executor would make most of them behave alike, which is why the characterisation tests cannot see a flag-off
    path that was switched to the threaded one.)"""
    from tsmec.app.main import MainWindow

    w = flag_off_window[0]
    assert not w._threaded
    w._load(str(synth_lf))                                      # a tune, so that a connect binds and a trace can start
    entered = []
    names = ("_switch_async", "_hw_switch_busy", "_hw_sync_switch_actions", "_trace_async", "_check_banks_async",
             "_banks_checked", "_trace_polled", "_trace_poll_failed", "_trace_started", "_trace_stopped",
             "_trace_cmd_failed", "_switched", "_switch_failed")
    assert all(hasattr(MainWindow, n) for n in names)           # a rename must not turn this into a vacuous test
    for name in names:
        monkeypatch.setattr(w, name, lambda *a, _n=name, **k: entered.append(_n))
    assert w._ostrich_open("")
    w.ostrich_panic("overboost")
    w.ostrich_resume()
    w.ostrich_ab()
    w.ostrich_ab()
    assert w.live is not None and w._bank_bad                   # the bind ran and the (inline) bank check found the blank banks
    w.trace_act.setChecked(True)
    w.ostrich_trace(True)
    assert w.trace_timer.isActive()
    w._trace_tick()
    w.ostrich_trace(False)
    assert not w.trace_timer.isActive()
    w.ostrich_disconnect()
    assert entered == []


def test_flag_off_window_has_no_switch_state_in_use_and_keeps_its_actions(flag_off_window, _no_modal_boxes):
    w = flag_off_window[0]
    assert not w._threaded and w._hw_switching == 0
    assert w._ostrich_open("")
    w.ostrich_panic("overboost")
    w.ostrich_ab()
    w.ostrich_resume()
    w.trace_act.setChecked(True)
    w.ostrich_trace(True)
    assert w._hw_switching == 0 and w.resume_act.isEnabled() and w.ab_act.isEnabled()
    assert not w.trace_act.isEnabled() and w.trace_act.toolTip() == "Open a tune first" and w.trace_act.isVisible()
    w.ostrich_trace(False)
    w.ostrich_disconnect()
