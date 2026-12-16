"""S7 slice 6: busy UI, safety gating and close policy."""
from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtGui import QCloseEvent

import test_hw_threaded_gui as G  # noqa: E402
from tsmec.hw import commands as HW  # noqa: E402


tw, ports = G.tw, G.ports
_connect = G._connect


def _applies(tw, action):
    return tw._ostrich_applicability().get(action) is None and action not in tw._ost_trace_wait


def test_busy_widget_gates_conflicting_actions_but_never_safety_actions(tw, ports):
    _connect(tw, ports)      # with a banked device the safety actions apply (without one they are disabled, ticket 15)
    tw._hw_busy_changed(True, "WriteRom", True)
    assert not tw.hw_busy.isHidden()
    assert not tw.hw_busy.abandon.isHidden()
    assert all(not action.isEnabled() for action in tw._hw_conflicting_actions)
    assert tw.panic_act.isEnabled()
    assert tw.resume_act.isEnabled()
    assert tw.ab_act.isEnabled()
    assert tw.disconnect_act.isEnabled()
    assert tw.disconnect_act.text() == "Disconnect (abandon)"

    tw._hw_idle()
    assert tw.hw_busy.isHidden()
    assert all(action.isEnabled() == _applies(tw, action) for action in tw._hw_conflicting_actions)
    assert tw.ost_banks_act.isEnabled() and tw.ost_connect_act.isEnabled()
    assert tw.disconnect_act.text() == "Disconnect"


def test_progress_is_rendered_in_the_busy_widget_on_the_gui_thread(tw, ports):
    import threading

    _connect(tw, ports)
    seen = []
    gui_thread = threading.get_ident()
    tw.hw.progress.connect(lambda _ticket, done, total, text: seen.append(
        (done, total, text, tw.hw_busy.status_label.text(), threading.get_ident())))
    ticket = tw.hw.submit(HW.ReadRom(tw._banks()[0]))
    G.wait_for((tw.hw.result, tw.hw.failed, tw.hw.progress), lambda: ticket.done and len(seen) >= 8)
    assert any(row[0:3] == (8, 8, "block 8 of 8") for row in seen)
    assert any("Reading BIN: block 8 of 8" in row[3] for row in seen)
    assert {row[4] for row in seen} == {gui_thread}


def test_hardware_service_relays_worker_busy_and_idle_signals(tw):
    got = []
    tw.hw.busy_changed.connect(lambda *args: got.append(("busy", args)))
    tw.hw.idle.connect(lambda: got.append(("idle", ())))
    tw.hw.executor.busy_changed.emit(True, "WriteRom", True)
    tw.hw.executor.idle.emit()
    assert got == [("busy", (True, "WriteRom", True)), ("idle", ())]


def test_uncancellable_commit_has_no_abandon_button_or_route(tw, ports):
    _connect(tw, ports)
    tw._hw_busy_changed(True, "OneRomCommit", False)
    assert tw.hw_busy.abandon.isHidden()
    assert not tw._hw_abandon()
    assert tw.disconnect_act.isEnabled()
    assert tw.disconnect_act.text() == "Disconnect"
    tw._hw_idle()


def test_close_held_ostrich_write_abandons_and_shows_the_s6_mixed_warning(tw, ports, monkeypatch, _no_modal_boxes):
    import tsmec.app.main as main

    _connect(tw, ports)
    port = ports.get(1)
    port.hold()
    image = bytes(tw.live.image)
    ticket = tw.hw.submit(HW.WriteRom(image, tw._banks()[0]))
    assert port.reached.wait(G.BACKSTOP)
    # Leave a bounded Qt loop after the abort request so the immediate fake
    # cancellation is observed deterministically, without a wall-clock sleep.
    monkeypatch.setattr(main, "HW_CLOSE_WAIT_MS", 100)
    tw.tune.dirty = False

    ev = QCloseEvent()
    tw.closeEvent(ev)

    assert ev.isAccepted()
    assert ticket.done
    assert any(kind == "warning" and "mix of old and new bytes" in text
               for kind, text in _no_modal_boxes)
    assert not tw.hw.executor.worker.isRunning()
    assert not tw._hw_busy


def test_failure_clears_the_busy_indicator_and_gate(tw, _no_modal_boxes):
    from tsmec.hw.commands import HwFailure

    tw._hw_busy_changed(True, "WriteRom", True)
    tw._hw_failed(tw._hw_gen, HwFailure("failed", "OstrichError"))
    assert not tw._hw_busy
    assert tw.hw_busy.isHidden()
    # the busy gate is released: what stays off is only what does not apply (no device after the failure)
    assert all(action.isEnabled() == _applies(tw, action) for action in tw._hw_conflicting_actions)
    assert tw.ost_connect_act.isEnabled()


def test_about_to_quit_joins_the_worker_without_close_event(tw, ports):
    _connect(tw, ports)
    worker = tw.hw.executor.worker
    assert worker.isRunning()
    tw._hw_about_to_quit()
    assert not worker.isRunning()


def test_empty_worker_queue_clears_a_completed_busy_view(tw, ports):
    _connect(tw, ports)
    tw._hw_busy_changed(True, "GetBanks", False)
    tw._hw_maybe_idle_after_ticket()
    assert not tw._hw_busy
    assert tw.hw_busy.isHidden()


def test_stale_result_does_not_clear_busy_gate_for_inflight_next_ticket(tw, ports):
    _connect(tw, ports)
    stale = tw.hw.submit(HW.GetBanks(rw=False))
    G.wait_for((tw.hw.result, tw.hw.failed), lambda: stale.done)

    port = ports.get(1)
    port.hold()
    current = tw.hw.submit(HW.ReadRom(tw._banks()[0]))
    assert port.reached.wait(G.BACKSTOP)
    G.wait_for((tw.hw.busy_changed,), lambda: tw._hw_busy)

    # This answer belongs to the completed operation, not the read now in flight.
    tw._hw_ticket_result(stale)
    assert tw._hw_busy
    assert all(not action.isEnabled() for action in tw._hw_conflicting_actions)

    port.release()
    G.wait_for((tw.hw.result, tw.hw.failed), lambda: current.done and not tw._hw_busy)


def test_close_stays_ignored_until_a_delayed_abort_settles(tw, ports, monkeypatch):
    import tsmec.app.main as main
    from PySide6.QtGui import QCloseEvent

    _connect(tw, ports)
    port = ports.get(1)
    port.hold()
    ticket = tw.hw.submit(HW.ReadRom(tw._banks()[0]))
    assert port.reached.wait(G.BACKSTOP)

    # The cancellation request is accepted, but this fake models a delayed Windows
    # cancellation by leaving the read held until the test releases it.
    real_cancel = port.cancel_read
    monkeypatch.setattr(port, "cancel_read", lambda: None)
    monkeypatch.setattr(main, "HW_CLOSE_WAIT_MS", 0)
    tw.tune.dirty = False
    ev = QCloseEvent()
    tw.closeEvent(ev)

    assert not ev.isAccepted()
    assert tw.hw.executor.worker.isRunning()
    assert tw._hw_busy
    assert "still busy" in tw.statusBar().currentMessage()

    # Keep the abandoned-result path quiet while the worker settles; a real
    # close retry will join it after this bounded wait.
    tw._close_abandoning = True
    monkeypatch.setattr(port, "cancel_read", real_cancel)
    real_cancel()
    G.wait_for((tw.hw.result, tw.hw.failed, tw.hw.idle), lambda: ticket.done and not tw.hw.executor.busy)
    tw._close_abandoning = False
    ev = QCloseEvent()
    tw.closeEvent(ev)
    assert ev.isAccepted()
    assert not tw.hw.executor.worker.isRunning()
