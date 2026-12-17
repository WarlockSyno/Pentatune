"""RED tests for S7 slice 5 verticals, synthetic and worker-backed."""
from __future__ import annotations

import threading

import pytest

pytest.importorskip("PySide6")

import test_hw_threaded_gui as G  # noqa: E402
from hwqt import wait_for  # noqa: E402
from tsmec import ostrich as ost  # noqa: E402
from tsmec.hw import commands as HW  # noqa: E402


tw, ports = G.tw, G.ports
_connect = G._connect
_drain = G._drain


def test_slice5_bulk_actions_are_live_on_threaded_window(tw, ports):
    """The seven actions refused by slice 4b become worker-backed in slice 5 (with a tune and an Ostrich, the
    six that apply to that device; the commit needs a One ROM)."""
    _connect(tw, ports)
    names = ("Connect a One ROM", "Compare with", "Banks", "Copy the working",
             "Write BIN", "Read BIN", "One ROM: save")
    for prefix in names:
        action = next(a for a in tw.ostrich_menu.actions() if a.text().startswith(prefix))
        assert action.isVisible(), prefix
        assert action.isEnabled() == (prefix != "One ROM: save"), prefix


def test_threaded_bulk_read_reports_progress_on_gui_thread(tw, ports):
    port = _connect(tw, ports)
    got = []
    gui_thread = threading.get_ident()
    tw.hw.progress.connect(lambda ticket, done, total, text: got.append((ticket, done, total, text, threading.get_ident())))
    ticket = tw.hw.submit(HW.ReadRom(tw._banks()[0], ost.ROM_SIZE))
    wait_for((tw.hw.result, tw.hw.failed, tw.hw.progress), lambda: ticket.done and len(got) >= 8)
    assert ticket.failure is None
    assert got and got[-1][1:4] == (8, 8, "block 8 of 8")
    assert {row[4] for row in got} == {gui_thread}
    assert tw._last_hw_progress[1:4] == (8, 8, "block 8 of 8")
    assert tw._last_hw_progress[4] == gui_thread
    assert port.thread_ids.isdisjoint({gui_thread})


def test_threaded_one_rom_commit_is_not_reported_unavailable(tw):
    """The One ROM action is no longer a slice-4 refusal (the actual fake flow follows)."""
    action = next(a for a in tw.ostrich_menu.actions() if a.text().startswith("One ROM: save"))
    assert action.isVisible() and not tw._hw_unsupported(action.text())
    assert "One ROM" in action.toolTip()                 # disabled only because no One ROM is connected



def test_threaded_read_and_write_keep_device_traffic_on_worker_and_progress(tw, ports):
    port = _connect(tw, ports)
    before = len(port.frames)
    image = tw.hw.run_blocking(HW.ReadRom(tw._banks()[0], ost.ROM_SIZE)).image
    assert len(image) == ost.ROM_SIZE
    # A read selects R/W, confirms it, then emits eight bulk reads. The GUI never calls the fake port.
    frames = port.frames[before:]
    assert frames[0][:3] == bytes((ord("B"), ord("R"), tw._banks()[0]))
    assert frames[1][:3] == bytes((ord("B"), ord("R"), ord("R")))
    assert sum(f[:2] == b"ZR" for f in frames) == 8
    assert port.thread_ids.isdisjoint({threading.get_ident()})


def test_banks_dialog_rechecks_running_bank_on_worker_after_gui_check(tw, ports, monkeypatch, _no_modal_boxes):
    from PySide6.QtWidgets import QMessageBox
    from tsmec.app.panels import BanksDialog

    port = _connect(tw, ports)
    dlg = BanksDialog(tw, tw.hw)
    try:
        # TOCTOU: the car changes to the destination after the GUI's friendly check.
        real_check = dlg._running_check
        def check_then_change(dst):
            ok = real_check(dst)
            port.emu = dst
            return ok
        dlg._running_check = check_then_change
        before = len(port.frames)
        monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
        dlg._copy()
        assert not any(frame[:2] in (b"ZW", b"W") for frame in port.frames[before:])
        assert any(kind == "warning" and "running bank" in text for kind, text in _no_modal_boxes)
    finally:
        dlg.close()


def test_banks_dialog_drops_stale_write_success_after_disconnect(tw, ports, monkeypatch, _no_modal_boxes):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QMessageBox
    from tsmec.app.panels import BanksDialog

    port = _connect(tw, ports)
    dlg = BanksDialog(tw, tw.hw)
    try:
        def disconnect_when_write_reaches_verify():
            if not port.reached.is_set():
                QTimer.singleShot(0, disconnect_when_write_reaches_verify)
                return
            tw.ostrich_disconnect()
            port.release()

        def yes_and_hold(*_args, **_kwargs):
            port.hold(after_reads=2)
            QTimer.singleShot(0, disconnect_when_write_reaches_verify)
            return QMessageBox.Yes

        monkeypatch.setattr(QMessageBox, "question", staticmethod(yes_and_hold))
        dlg._copy()
        assert not any(kind == "information" and "copied" in text.lower() for kind, text in _no_modal_boxes)
    finally:
        dlg.close()


def test_one_rom_commit_is_uncancellable_while_program_is_in_flight(qapp=None):
    from PySide6.QtCore import QEventLoop, QTimer
    from tsmec.hw.service import HardwareService
    from tsmec.hw.threaded import ThreadedExecutor
    from tsmec.onerom import OneRom
    from hwfakes import FakeRunner

    runner = FakeRunner(bytes(0x8000))
    dev = OneRom("onerom", run=runner)
    dev.detect()
    svc = HardwareService(executor=ThreadedExecutor())
    svc.session.device = dev
    image = bytes((i * 7) & 0xFF for i in range(0x8000))
    runner.hold("program")
    ticket = svc.submit(HW.OneRomCommit(image))
    try:
        assert runner.reached.wait(60)
        from tsmec.hw import queue as HWQ
        assert not HWQ.is_cancellable(HW.OneRomCommit(image))
        assert svc.executor.abort() is False
        runner.release()
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        svc.result.connect(lambda _ticket: loop.quit())
        svc.failed.connect(lambda _ticket: loop.quit())
        timer.start(60000)
        if not ticket.done:
            loop.exec()
        assert ticket.done and ticket.failure is None and ticket.result.ok
        assert runner.names == ["scan", "program", "scan", "peek"]
    finally:
        runner.release()
        assert svc.shutdown(5000)



def test_main_threaded_one_rom_commit_runs_read_question_commit_and_redetect(tw, monkeypatch, _no_modal_boxes):
    from PySide6.QtWidgets import QMessageBox
    import tsmec.onerom as O
    from tsmec.onerom import OneRom
    from hwfakes import FakeRunner

    runner = FakeRunner(ost.demo_image(tw.tune.cal), restarts=True)
    monkeypatch.setattr(O, "OneRom", lambda: OneRom("onerom", run=runner))
    tw.onerom_connect()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None and not tw._hw_info().has_banks)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    tw.onerom_commit()
    assert runner.names == ["scan", "peek", "peek", "program", "scan", "peek"]
    assert runner.thread_ids.isdisjoint({threading.get_ident()})
    assert runner.tool.flash == bytes(runner.tool.image)



def test_main_one_rom_live_push_and_commit_refresh_uncommitted(tw, monkeypatch, _no_modal_boxes):
    from PySide6.QtWidgets import QMessageBox
    import tsmec.onerom as O
    from tsmec.onerom import OneRom
    from hwfakes import FakeRunner

    runner = FakeRunner(ost.demo_image(tw.tune.cal), restarts=True)
    monkeypatch.setattr(O, "OneRom", lambda: OneRom("onerom", run=runner))
    tw.onerom_connect()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None and not tw._hw_info().has_banks)
    tw.live_act.trigger()                     # ticket 37: arm live updates for this connection

    G._edit(tw, 1)
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None and tw.live.in_sync())
    assert tw._hw_info().uncommitted
    assert "live only, not saved" in tw.ost_label.text()

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    tw.onerom_commit()
    assert not tw._hw_info().uncommitted
    assert "live only, not saved" not in tw.ost_label.text()


def test_main_one_rom_user_decline_does_not_commit(tw, monkeypatch, _no_modal_boxes):
    from PySide6.QtWidgets import QMessageBox
    import tsmec.onerom as O
    from tsmec.onerom import OneRom
    from hwfakes import FakeRunner

    runner = FakeRunner(ost.demo_image(tw.tune.cal))
    monkeypatch.setattr(O, "OneRom", lambda: OneRom("onerom", run=runner))
    tw.onerom_connect()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None and not tw._hw_info().has_banks)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))

    tw.onerom_commit()
    assert "program" not in runner.names


def test_main_one_rom_stale_proposal_after_disconnect_does_not_commit(tw, monkeypatch, _no_modal_boxes):
    from PySide6.QtWidgets import QMessageBox
    import tsmec.onerom as O
    from tsmec.onerom import OneRom
    from hwfakes import FakeRunner

    runner = FakeRunner(ost.demo_image(tw.tune.cal))
    monkeypatch.setattr(O, "OneRom", lambda: OneRom("onerom", run=runner))
    tw.onerom_connect()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None and not tw._hw_info().has_banks)

    def stale_question(*_args, **_kwargs):
        tw._hw_gen += 1
        return QMessageBox.Yes
    monkeypatch.setattr(QMessageBox, "question", staticmethod(stale_question))
    tw.onerom_commit()
    assert "program" not in runner.names



def test_copy_to_b_drops_stale_success_after_disconnect(tw, ports, monkeypatch, _no_modal_boxes):
    from PySide6.QtCore import QTimer

    port = _connect(tw, ports)
    tw.live = None
    port.hold()
    restored = []
    monkeypatch.setattr(tw, "_restore_point", lambda *a, **k: restored.append(a))

    def disconnect_when_copy_starts():
        if not port.reached.is_set():
            QTimer.singleShot(0, disconnect_when_copy_starts)
            return
        tw.ostrich_disconnect()
        port.release()

    QTimer.singleShot(0, disconnect_when_copy_starts)
    tw.ostrich_copy_b(confirm=False)
    _drain(tw)
    assert restored == []
    assert "Bank B" not in tw.statusBar().currentMessage()


def test_progress_after_disconnect_is_dropped(tw, ports):
    _connect(tw, ports)
    port = ports.get(1)
    port.hold()
    ticket = tw.hw.submit(HW.ReadRom(tw._banks()[0], ost.ROM_SIZE))
    assert port.reached.wait(G.BACKSTOP)
    sentinel = (object(), 0, 0, "before", threading.get_ident())
    tw._last_hw_progress = sentinel
    tw.ostrich_disconnect()
    port.release()
    wait_for((tw.hw.result, tw.hw.failed), lambda: ticket.done)
    _drain(tw)
    assert tw._last_hw_progress is sentinel


def test_close_during_one_rom_commit_is_refused_then_retried(tw, monkeypatch, _no_modal_boxes):
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtWidgets import QMessageBox
    import tsmec.onerom as O
    from tsmec.onerom import OneRom
    from hwfakes import FakeRunner

    runner = FakeRunner(ost.demo_image(tw.tune.cal), restarts=True)
    monkeypatch.setattr(O, "OneRom", lambda: OneRom("onerom", run=runner))
    tw.onerom_connect()
    wait_for((tw.hw.result, tw.hw.failed), lambda: tw.live is not None and not tw._hw_info().has_banks)
    runner.hold("program")
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    stops = []
    monkeypatch.setattr(tw, "_hw_stop", lambda: stops.append("stop") or True)
    blocked = []
    tw.tune.dirty = False

    def close_when_commit_starts():
        if not runner.reached.is_set():
            QTimer.singleShot(0, close_when_commit_starts)
            return
        ev = QCloseEvent()
        tw.closeEvent(ev)
        blocked.append(not ev.isAccepted())
        runner.release()

    QTimer.singleShot(0, close_when_commit_starts)
    tw.onerom_commit()
    assert blocked == [True]
    wait_for((tw.hw.result, tw.hw.failed), lambda: stops == ["stop"])
    assert any(kind == "warning" and "saving to its flash" in text for kind, text in _no_modal_boxes)


def test_copy_bank_worker_precondition_refuses_a_newly_running_destination(tw, ports):
    from tsmec.hw.service import HwError

    port = _connect(tw, ports)
    port.emu = 1
    before = len(port.frames)
    with pytest.raises(HwError) as exc:
        tw.hw.run_blocking(HW.CopyBank(0, 1, forbid_running_bank=True))
    assert exc.value.failure.kind == "BankRefused"
    assert not any(frame[:2] == b"ZW" for frame in port.frames[before:])



def test_main_copy_to_b_carries_worker_guard(tw, ports, _no_modal_boxes):
    port = _connect(tw, ports)
    tw.live = None
    port.emu = tw._bank_b()
    before = len(port.frames)
    tw.ostrich_copy_b(confirm=False)
    assert not any(frame[:2] == b"ZW" for frame in port.frames[before:])



def test_bind_forwards_block_progress_into_the_worker_callback(ports, synth_lf):
    from tsmec.ostrich import Ostrich
    from tsmec.hw.session import DeviceSession
    from hwfakes import FakePort

    port = FakePort(bytes(0x8000))
    sess = DeviceSession()
    sess.device = Ostrich(port)
    got = []
    result = sess.execute(HW.Bind(0), progress=lambda done, total, text: got.append((done, total, text)))
    assert result.image and got[-1] == (8, 8, "block 8 of 8")



def test_one_rom_read_forwards_its_optional_progress_callback():
    from tsmec.onerom import OneRom
    from hwfakes import FakeRunner

    runner = FakeRunner(bytes(0x8000))
    dev = OneRom("onerom", run=runner)
    dev.detect()
    got = []
    assert len(dev.read_rom(progress=lambda done, total, text: got.append((done, total, text)))) == 0x8000
    assert got == [(1, 1, "block 1 of 1")]
