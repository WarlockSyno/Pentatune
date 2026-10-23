"""S7 slice 4a GUI tests: the window selects the worker only behind the env flag."""
from __future__ import annotations

import os
import threading

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import test_app_smoke  # noqa: E402

window = test_app_smoke.window

from hwfakes import FakePort  # noqa: E402
from hwqt import run_zero_timers, wait_for  # noqa: E402
from tsmec import ostrich as ost  # noqa: E402
from tsmec.hw import commands as HW  # noqa: E402


@pytest.fixture
def tw(monkeypatch, synth_lf, _no_modal_boxes):
    """Construct a threaded window after setting the flag, then join it in the fixture finalizer."""
    monkeypatch.setenv("TSMEC_HW_THREADED", "1")
    from tsmec.app.main import MainWindow

    w = MainWindow()
    w.review_act.setChecked(False)
    w._load(str(synth_lf))
    try:
        yield w
    finally:
        w.tune.dirty = False
        w.close()
        assert w.hw.shutdown(5000)


def _connect(w, monkeypatch):
    made = []

    class Port(FakePort):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(self)

    monkeypatch.setattr(ost, "SimulatedOstrich", Port)
    assert w._ostrich_open("")
    wait_for((w.hw.result, w.hw.failed), lambda: w.live is not None)
    assert w._connecting is False
    return made[0]


def _edit(w, delta):
    cal = w.tune.cal
    table = cal.by_name["MPSHFT"]
    with cal.edit("threaded test"):
        cal.set_raw(table, 0, table.data[0].value + delta)
    w.tune._changed("MPSHFT")


def test_flag_off_does_not_construct_threaded_executor(monkeypatch, window):
    monkeypatch.delenv("TSMEC_HW_THREADED", raising=False)
    import tsmec.hw.threaded

    monkeypatch.setattr(tsmec.hw.threaded, "ThreadedExecutor", lambda: (_ for _ in ()).throw(AssertionError("constructed")))
    assert not window[0]._threaded


def test_connect_bind_and_device_calls_are_threaded(tw, monkeypatch):
    port = _connect(tw, monkeypatch)
    assert tw._hw_info().version == "20.09"
    assert tw.ostrich_dev is None
    assert port.thread_ids and port.thread_ids.isdisjoint({threading.get_ident()})
    assert tw.live.in_sync()


def test_connect_keeps_connecting_true_until_async_result(tw, monkeypatch):
    from tsmec import portwatch

    seen = []
    real_resolve = portwatch.resolve

    def observe(*args, **kwargs):
        seen.append(tw._connecting)
        return real_resolve(*args, **kwargs)

    monkeypatch.setattr(portwatch, "resolve", observe)
    made = []

    class Port(FakePort):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.hold()
            made.append(self)

    monkeypatch.setattr(ost, "SimulatedOstrich", Port)
    assert tw._ostrich_open("")
    tw.scan_ports(wait=True)
    assert seen == [True]
    made[0].release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None)
    assert tw._connecting is False


def test_edit_burst_coalesces_and_final_state_converges(tw, monkeypatch):
    port = _connect(tw, monkeypatch)
    # Let edit A enter the worker, then hold its read-back. B-E merge into one queued final push.
    port.hold()
    before = len(port.frames)
    _edit(tw, 1)
    assert port.reached.wait(60)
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



def test_blocked_worker_does_not_freeze_gui_and_preserves_failure_text(tw, monkeypatch, _no_modal_boxes):
    port = _connect(tw, monkeypatch)
    port.hold()
    _edit(tw, 1)
    assert port.reached.wait(60)
    assert run_zero_timers(100) == 100
    assert not _no_modal_boxes
    port.pull()
    wait_for((tw.hw.failed, tw.hw.result), lambda: _no_modal_boxes and not tw._hw_connected())
    critical = [text for kind, text in _no_modal_boxes if kind == "critical"]
    assert len(critical) == 1
    assert critical[0].endswith("Live updates are off until you reconnect.")
    assert "expected 1 bytes, got 0 (timeout)" in critical[0]


def test_tune_load_drops_stale_push_result(tw, monkeypatch, synth_lf):
    port = _connect(tw, monkeypatch)
    port.hold()
    _edit(tw, 1)
    assert port.reached.wait(60)
    monkeypatch.setattr(tw, "compare_on_connect", lambda *args, **kwargs: None)
    tw._load(str(synth_lf))
    assert tw.live is None
    port.release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None)
    assert tw._hw_connected()


def test_replaced_bind_drops_a_stale_push_result(tw, monkeypatch):
    _connect(tw, monkeypatch)
    before = bytes(tw.live.image)
    changed = bytearray(before)
    changed[0] ^= 1
    tw._pushed(False, tw._hw_gen - 1, HW.Pushed(1, bytes(changed)))
    assert bytes(tw.live.image) == before


def test_disconnect_drops_stale_push_result_without_attribute_error(tw, monkeypatch):
    port = _connect(tw, monkeypatch)
    port.hold()
    _edit(tw, 1)
    assert port.reached.wait(60)
    tw.ostrich_disconnect()
    assert tw.live is None and tw._hw_info() is None
    port.release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: not tw._hw_connected())
    assert tw.live is None
