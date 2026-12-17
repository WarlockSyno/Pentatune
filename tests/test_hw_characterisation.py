"""Characterisation of the GUI's Ostrich and One ROM call sites (S7 slice 1).

These pin what the window does today around every hardware call: what the status line, the boxes, the
event log and the simulated device see. They were written against the direct-call code and must keep
passing unchanged once the calls go through `HardwareService`. Fixture-free: a synthetic tune, the
`SimulatedOstrich` and the `FakeTool` stand-in for the `onerom` CLI.
"""
import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import test_app_smoke  # noqa: E402
from test_onerom import FakeTool  # noqa: E402
from tsmec import ostrich as ost  # noqa: E402
from tsmec.cal.parser import CalFile  # noqa: E402

window = test_app_smoke.window      # the GUI fixture


def _boxes(shown, kind):
    return [t for k, t in shown if k == kind]


@pytest.fixture
def sim_win(window, synth_lf, monkeypatch):
    """The window with the synthetic tune open, and a list collecting every SimulatedOstrich it makes."""
    w, _app = window
    w._load(str(synth_lf))
    sims = []

    class Rec(ost.SimulatedOstrich):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            sims.append(self)
    monkeypatch.setattr(ost, "SimulatedOstrich", Rec)
    return w, sims


@pytest.fixture
def connected(sim_win, _no_modal_boxes):
    w, sims = sim_win
    assert w._ostrich_open("")
    _no_modal_boxes.clear()
    return w, sims[0], _no_modal_boxes


def _edit(w, name="MPSHFT", delta=1):
    cal = w.tune.cal
    t = cal.by_name[name]
    with cal.edit("test"):
        cal.set_raw(t, 0, t.data[0].value + delta)
    return t


def _addr(w, t):
    return {id(d): a for a, d in ost.cal_layout(w.tune.cal)}[id(t.data[0])]


# ----- connect -----
def test_connecting_the_simulator_binds_and_checks_the_banks(sim_win, _no_modal_boxes):
    w, sims = sim_win
    assert w._ostrich_open("") is True
    assert w.ostrich_dev is not None and w._connecting is False and w._ost_port == ""
    assert w.live.firmware_ok() and w.live.in_sync() and w.live.layout_mismatches() == []
    assert "in sync" in w.ost_label.text() and "live" in w.ost_label.text()
    assert w.tune.ost_values is not None
    assert w._bank_bad == {1: "it's blank", 2: "it's blank"}
    assert len(_boxes(_no_modal_boxes, "warning")) == 1
    assert "couldn't run these banks" in _boxes(_no_modal_boxes, "warning")[0]
    assert sims[0].rw == 0


def test_a_failed_connect_closes_the_device_and_reports(sim_win, _no_modal_boxes, monkeypatch):
    w, _sims = sim_win
    closed = []

    def boom(self):
        raise ost.OstrichError("no answer")
    monkeypatch.setattr(ost.Ostrich, "detect", boom)
    monkeypatch.setattr(ost.Ostrich, "close", lambda self: closed.append(1))
    assert w._ostrich_open("", quiet=True) is False
    assert not _no_modal_boxes and closed == [1] and w.ostrich_dev is None and w._connecting is False
    assert w._ostrich_open("") is False
    assert _boxes(_no_modal_boxes, "critical") == ["Couldn't connect: no answer"]
    assert w.live is None and "not connected" in w.ost_label.text()


def test_connect_with_no_tune_open_binds_nothing(window, _no_modal_boxes):
    w, _app = window
    assert w._ostrich_open("") is True
    assert w.ostrich_dev is not None and w.live is None
    assert w.ost_label.text() == "Ostrich 20.09: connected" and not _no_modal_boxes


def test_picking_a_port_from_the_list_scans_with_the_logger_ports_skipped(sim_win, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    w, _sims = sim_win
    w.settings.setValue("log_port", "/dev/ttyLOG")
    seen = []
    monkeypatch.setattr(ost, "scan_ports", lambda last, serial, skip: seen.append((last, serial, skip)) or [("/dev/ttyX", "20.09")])
    items = []
    monkeypatch.setattr(QInputDialog, "getItem",
                        staticmethod(lambda parent, title, label, its, *a: items.extend(its) or (its[-1], True)))
    w.ostrich_connect(pick=True)
    assert seen == [("", "", ["/dev/ttyLOG"])]
    assert items[0] == "/dev/ttyX  (Ostrich 20.09)" and items[-1].startswith("Simulated")
    assert w.ostrich_dev is not None and w._ost_port == ""


# ----- live updates -----
def test_an_edit_goes_to_the_ostrich_and_undo_takes_it_back(connected):
    w, sim, shown = connected
    w.live_act.trigger()                     # arm live updates for this connection
    before = bytes(sim.mem[0x8000:])
    t = _edit(w)
    w.tune._changed("MPSHFT")
    assert sim.mem[_addr(w, t) - 0x8000 + 0x8000] == t.data[0].value
    assert "in sync" in w.ost_label.text() and "sent" not in w.ost_label.text().split(":")[0]
    assert w.live.in_sync() and bytes(w.live.image) == bytes(sim.mem[0x8000:])
    w.tune.undo()
    assert bytes(sim.mem[0x8000:]) == before and not shown


def test_with_live_updates_off_an_edit_waits_for_a_manual_push(connected):
    w, sim, _shown = connected
    w.live_act.setChecked(False)
    before = bytes(sim.mem[0x8000:])
    _edit(w)
    w.tune._changed("MPSHFT")
    assert bytes(sim.mem[0x8000:]) == before and "changes not sent" in w.ost_label.text()
    w.ostrich_push(manual=True)
    assert bytes(sim.mem[0x8000:]) != before and "sent" in w.ost_label.text()
    assert w.live.in_sync()


def test_a_failed_push_reports_the_driver_text_and_disconnects(connected):
    w, sim, shown = connected
    w.live_act.trigger()                     # arm live updates for this connection
    sim.write = lambda data: (_ for _ in ()).throw(OSError("cable pulled"))
    _edit(w)
    w.tune._changed("MPSHFT")
    crit = _boxes(shown, "critical")
    assert len(crit) == 1 and crit[0].startswith("Ostrich error: ") and "cable pulled" in crit[0]
    assert crit[0].endswith("Live updates are off until you reconnect.")
    assert w.ostrich_dev is None and w.live is None and "not connected" in w.ost_label.text()


def test_a_partway_push_keeps_the_mixed_bytes_warning(connected, monkeypatch):
    w, sim, shown = connected
    monkeypatch.setattr(ost, "SMALL_MAX", 4)             # several 'W' chunks out of one run
    cal = w.tune.cal
    with cal.edit("many"):
        for t in cal.tables:
            for i in range(len(t.data)):
                if t.kind.value in ("curve", "wcurve") and i in (0, len(t.data) - 1):
                    continue                             # the layout bytes are not what this test edits
                if t.data[i].size == 1 and t.data[i].value < 0xF0:
                    cal.set_raw(t, i, t.data[i].value + 5)
    real_write, n = sim.write, []

    def flaky(data):
        n.append(1)
        if len(n) > 2:               # the first two writes (a 'W' and its read-back) go through
            raise OSError("cable pulled")
        return real_write(data)
    w.live_act.setChecked(False)
    sim.write = flaky
    w.ostrich_push(manual=True)
    crit = _boxes(shown, "critical")
    assert len(crit) == 1 and w.ostrich_dev is None
    assert "cable pulled" in crit[0] and "the car will set code 53 at the next key-on" in crit[0]


def test_a_tune_laid_out_differently_sends_nothing_and_says_so(connected):
    w, sim, shown = connected
    before = bytes(sim.mem[0x8000:])
    t = w.tune.cal.by_name["WSGRPM"]
    with w.tune.cal.edit("points"):
        w.tune.cal.set_raw(t, 0, t.data[0].value + 1)    # a curve's point count
    w.live_act.setChecked(False)
    w.ostrich_push(manual=True)
    assert "layout doesn't match the Ostrich's (WSGRPM): nothing sent" in _boxes(shown, "critical")[0]
    assert bytes(sim.mem[0x8000:]) == before and w.ostrich_dev is None


def test_the_lights_follow_the_sync_state(connected):
    w, _sim, _shown = connected
    w.update_lights()
    assert "in sync" in w.ost_light.toolTip()
    w.live_act.setChecked(False)
    _edit(w)
    w.tune._changed("MPSHFT")
    w.update_lights()
    assert "not sent" in w.ost_light.toolTip()


# ----- banks, panic, A/B -----
def test_panic_is_refused_while_the_safe_bank_cannot_run_then_switches(connected):
    w, sim, shown = connected
    w.ostrich_panic()
    assert sim.emu == 0 and not w.panicked
    assert "PANIC not done: bank 1 can't run (it's blank)" in _boxes(shown, "critical")[0]
    w.ostrich_dev.copy_bank(0, 1)                   # fixed since the check: the re-read lets PANIC through
    w.ostrich_panic("overboost")
    assert sim.emu == 1 and w.panicked and w._bank_bad[1] is None
    assert "PANIC" in w.ost_label.text() and "overboost" in w.ost_label.text()
    w.ostrich_resume()
    assert sim.emu == 0 and not w.panicked and "back on the working bank" in w.ost_label.text()


def test_a_b_swap_checks_bank_b_and_swaps_back(connected):
    w, sim, shown = connected
    w.ostrich_ab()
    assert sim.emu == 0 and not w.on_b and "A/B swap not done: bank 2 can't run" in _boxes(shown, "critical")[0]
    w.ostrich_dev.copy_bank(0, 2)
    w.ostrich_ab()
    assert sim.emu == 2 and w.on_b and "bank B (2)" in w.ost_label.text()
    w.ostrich_ab()
    assert sim.emu == 0 and not w.on_b


def test_a_failed_bank_switch_disconnects(connected):
    w, sim, shown = connected
    w.ostrich_dev.copy_bank(0, 1)
    w._bank_bad.clear()
    sim.write = lambda data: (_ for _ in ()).throw(OSError("gone"))
    w.ostrich_panic("watchdog")
    assert w.ostrich_dev is None and "gone" in _boxes(shown, "critical")[0]


def test_copy_to_bank_b_pushes_first_and_clears_the_verdict(connected):
    w, sim, _shown = connected
    w.live_act.setChecked(False)
    _edit(w)
    w.ostrich_copy_b(confirm=False)
    assert bytes(sim.banks[2]) == bytes(sim.banks[0]) and bytes(sim.banks[0][0x8000:]) != bytes(0x8000)
    assert 2 not in w._bank_bad and w.live.in_sync()
    assert "Bank B (2) now holds this version" in w.statusBar().currentMessage()


def test_copy_to_bank_b_refuses_when_the_car_is_on_b(connected):
    w, sim, shown = connected
    w.on_b = True
    w.ostrich_copy_b(confirm=False)
    assert "The car is running bank B" in _boxes(shown, "warning")[0] and sim.banks[2] == bytearray(b"\xFF" * 0x10000)


# ----- compare, BIN write and read -----
def test_compare_reads_again_and_names_the_differing_tables(connected, monkeypatch):
    w, sim, shown = connected
    assert w.ostrich_compare() == []
    assert "matches" in _boxes(shown, "information")[0]
    t = w.tune.cal.by_name["MPSHFT"]
    sim.mem[_addr(w, t) - 0x8000 + 0x8000] ^= 0x01
    sim.rw = 1                                          # something left the R/W bank elsewhere
    seen = []
    monkeypatch.setattr(w, "compare_on_connect", lambda *a, **k: seen.append(1))
    assert w.ostrich_compare() == ["MPSHFT"] and seen == [1] and sim.rw == 0
    assert w.live.image[_addr(w, t) - 0x8000] == sim.mem[_addr(w, t)]


def test_compare_without_a_binding_says_so(window, _no_modal_boxes):
    w, _app = window
    assert w.ostrich_compare() is None
    assert "Open a tune and connect" in _boxes(_no_modal_boxes, "information")[0]


def test_write_bin_goes_to_the_working_bank_and_rebinds(connected, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog
    w, sim, shown = connected
    img = bytearray(sim.mem[0x8000:])
    img[0x7000] ^= 0xFF                                  # outside the cal; the checksum is not this test's concern
    b = tmp_path / "new.bin"
    b.write_bytes(bytes(img))
    sim.rw = 1
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(b), ""))
    pre = []
    monkeypatch.setattr(w, "preflight", lambda *a, **k: pre.append(a[0]) or True)
    w.ostrich_write_bin()
    assert pre == ["Write to Ostrich bank 0"]
    assert bytes(sim.banks[0][0x8000:]) == bytes(img) and bytes(sim.banks[1][0x8000:]) == b"\xFF" * 0x8000
    assert bytes(w.live.image) == bytes(img) and w.tune.bin_values is not None
    assert "Wrote and verified new.bin" in w.statusBar().currentMessage()


def test_write_bin_refuses_a_wrong_size_and_a_declined_preflight(connected, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog
    w, sim, shown = connected
    b = tmp_path / "short.bin"
    b.write_bytes(b"\0" * 100)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(b), ""))
    w.ostrich_write_bin()
    assert "Expected a 32K BIN, got 100 bytes" in _boxes(shown, "warning")[0]
    b.write_bytes(bytes(sim.mem[0x8000:]))
    monkeypatch.setattr(w, "preflight", lambda *a, **k: False)
    before = sim.writes
    w.ostrich_write_bin()
    assert sim.writes == before


def test_a_failed_write_bin_disconnects_with_the_driver_text(connected, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog
    w, sim, shown = connected
    b = tmp_path / "x.bin"
    b.write_bytes(bytes(sim.mem[0x8000:]))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(b), ""))
    monkeypatch.setattr(w, "preflight", lambda *a, **k: True)
    sim.write = lambda data: (_ for _ in ()).throw(OSError("link dead"))
    w.ostrich_write_bin()
    assert w.ostrich_dev is None and "link dead" in _boxes(shown, "critical")[0]


def test_read_bin_saves_the_working_bank(connected, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog
    w, sim, _shown = connected
    out = tmp_path / "ost.bin"
    sim.rw = 1                                           # left on the (blank) safe bank
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    w.ostrich_read_bin()
    assert out.read_bytes() == bytes(sim.banks[0][0x8000:])
    assert "Saved ost.bin; checksum OK" in w.statusBar().currentMessage()


def test_hardware_actions_need_a_connection(window, _no_modal_boxes):
    w, _app = window
    for act in (w.ostrich_write_bin, w.ostrich_read_bin, w.ostrich_ab, w.ostrich_banks, w.ostrich_copy_b):
        act()
    assert _boxes(_no_modal_boxes, "information") == ["Connect the Ostrich first."] * 5
    w.ostrich_panic()
    w.ostrich_resume()
    w.ostrich_panic("watchdog")
    assert len(_boxes(_no_modal_boxes, "information")) == 6


# ----- trace -----
def test_trace_starts_polls_and_stops(connected, monkeypatch):
    w, sim, _shown = connected
    marks = []
    monkeypatch.setattr(w.tune, "set_trace", lambda m: marks.append(m))
    w.trace_act.setChecked(True)
    w.ostrich_trace(True)
    assert sim.trace is not None and w.trace_timer.isActive()
    d = w.tune.cal.by_name["MPSHFT"].data[0]
    addr = {id(x): a for a, x in ost.cal_layout(w.tune.cal)}[id(d)]
    sim.hits += [addr] * 16
    w._trace_tick()
    assert marks and marks[-1]
    w._trace_tick()                                      # nothing new: no update
    n = len(marks)
    w._trace_tick()
    assert len(marks) == n
    w.ostrich_trace(False)
    assert sim.trace is None and not w.trace_timer.isActive() and marks[-1] == {}


def test_a_failing_trace_poll_disconnects(connected, monkeypatch):
    w, _sim, shown = connected
    w.trace_act.setChecked(True)
    w.ostrich_trace(True)
    monkeypatch.setattr(ost.Ostrich, "trace_hits", lambda self: (_ for _ in ()).throw(ost.OstrichError("lost")))
    w._trace_tick()
    assert not w.trace_timer.isActive() and not w.trace_act.isChecked() and w.ostrich_dev is None
    assert "lost" in _boxes(shown, "critical")[0]


def test_trace_needs_a_tune_and_a_connection(window, _no_modal_boxes):
    w, _app = window
    w.trace_act.setChecked(True)
    w.ostrich_trace(True)
    assert not w.trace_act.isChecked() and "Connect the Ostrich with a tune open" in _boxes(_no_modal_boxes, "information")[0]


# ----- disconnect -----
def test_disconnect_resets_everything(connected, monkeypatch):
    w, sim, _shown = connected
    w.panicked = True
    w.on_b = True
    closed, stopped = [], []
    monkeypatch.setattr(ost.Ostrich, "close", lambda self: closed.append(1))
    monkeypatch.setattr(ost.Ostrich, "stop_trace", lambda self: stopped.append(1))
    w.ostrich_disconnect()
    assert closed == [1] and stopped == [1]
    assert w.ostrich_dev is None and w.live is None and w._ost_port == "" and not w.panicked and not w.on_b
    assert w.tune.ost_values is None and "not connected" in w.ost_label.text()
    w.ostrich_disconnect()                               # a second one is harmless
    assert closed == [1]


def test_disconnect_survives_a_dead_port(connected, monkeypatch):
    w, _sim, _shown = connected
    monkeypatch.setattr(ost.Ostrich, "stop_trace", lambda self: (_ for _ in ()).throw(OSError("gone")))
    w.ostrich_disconnect()
    assert w.ostrich_dev is None


def test_connecting_again_drops_the_old_link_first(sim_win):
    w, sims = sim_win
    assert w._ostrich_open("")
    first = w.ostrich_dev
    assert w._ostrich_open("")
    assert w.ostrich_dev is not first and len(sims) == 2


# ----- Banks dialog -----
def test_banks_dialog_shows_state_and_copies(connected, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from tsmec.app.panels import BanksDialog
    w, sim, shown = connected
    said = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    dlg = BanksDialog(w, w.ostrich_dev)
    assert dlg.state.text() == "car runs bank 0, edits go to bank 0"
    dlg.work.setValue(0)
    dlg.safe.setValue(1)
    dlg._copy()
    assert bytes(sim.banks[1][0x8000:]) == bytes(sim.banks[0][0x8000:]) and sim.rw == 0
    sim.emu = 1
    sim.banks[1][0x8000:0x8010] = b"\x00" * 16
    dlg._copy()
    assert "running bank 1" in _boxes(shown, "warning")[-1] and sim.banks[1][0x8000:0x8010] == b"\x00" * 16
    assert not said


# ----- hardware check dialog -----
def test_hardware_check_dialog_runs_the_simulated_ostrich(sim_win):
    from tsmec.app import hwdialogs
    w, _sims = sim_win
    cal = CalFile.load(w.tune.cal.path)
    dlg = hwdialogs.HardwareCheckDialog(w, ["Simulated data"], cal)
    dlg.what.setCurrentIndex(dlg.what.findData("ostrich"))
    dlg.port.setCurrentIndex(dlg.port.findText(hwdialogs.SIM_OSTRICH))
    rep = dlg.run()
    assert rep.kind == "ostrich" and rep.ok and dlg.steps.count() >= 5
    assert "All steps passed" in dlg.result.text()


# ----- One ROM -----
@pytest.fixture
def onerom_win(sim_win, monkeypatch):
    import tsmec.onerom as O
    w, _sims = sim_win
    tool = FakeTool(ost.demo_image(w.tune.cal))
    monkeypatch.setattr(O, "find_tool", lambda: "onerom")
    monkeypatch.setattr(O.OneRom, "_subprocess", staticmethod(tool))
    return w, tool


def test_onerom_connects_pushes_and_commits(onerom_win, _no_modal_boxes, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    w, tool = onerom_win
    assert w.onerom_connect() is True
    assert w.live is not None and "One ROM" in w.ost_label.text() and "in sync" in w.ost_label.text()
    w.ostrich_panic("overboost")
    assert w.ostrich_dev is not None and not w.panicked
    assert "PANIC not done: a One ROM has no safe bank" in w.statusBar().currentMessage()
    w.trace_act.setChecked(True)
    w.ostrich_trace(True)
    assert not w.trace_act.isChecked()
    t = _edit(w)
    w.ostrich_push(manual=True)
    assert tool.image[_addr(w, t) - 0x8000] == t.data[0].value and "not saved to its flash" in w.ost_label.text()
    _no_modal_boxes.clear()
    w.onerom_commit()                                    # the question defaults to No in tests: nothing saved
    assert tool.flash != bytes(tool.image)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    w.onerom_commit()
    assert tool.flash == bytes(tool.image) and "saved to flash" in w.ost_label.text()


def test_onerom_commit_reports_a_read_back_mismatch(onerom_win, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    w, tool = onerom_win
    assert w.onerom_connect()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    real = type(tool).__call__

    def lossy(self, argv, timeout):
        rc, out = real(self, argv, timeout)
        if "program" in argv:
            self.image[0x10] ^= 0xFF
        return rc, out
    monkeypatch.setattr(type(tool), "__call__", lossy)
    shown = []
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: shown.append(a[2])))
    w.onerom_commit()
    assert shown and "differs from what was saved" in shown[0] and "read-back differs" in w.ost_label.text()


def test_onerom_connect_failure_and_unsaved_disconnect(sim_win, _no_modal_boxes, monkeypatch):
    import tsmec.onerom as O
    w, _sims = sim_win
    monkeypatch.setattr(O, "find_tool", lambda: (_ for _ in ()).throw(O.OneRomError("tool missing")))
    assert w.onerom_connect() is False
    assert "Couldn't connect: tool missing" in _boxes(_no_modal_boxes, "critical")[0] and w.ostrich_dev is None


def test_onerom_disconnect_warns_about_unsaved_live_changes(onerom_win):
    w, _tool = onerom_win
    assert w.onerom_connect()
    _edit(w)
    w.ostrich_push(manual=True)
    w.ostrich_disconnect()
    assert "live changes that aren't saved" in w.statusBar().currentMessage()
    assert w.ostrich_dev is None


def test_onerom_commit_needs_a_one_rom(connected):
    w, _sim, shown = connected
    w.onerom_commit()
    assert "Connect a One ROM first" in _boxes(shown, "information")[0]
