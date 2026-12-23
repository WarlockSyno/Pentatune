"""File > Close calibration: back to the start page, session keys gone, next launch opens nothing.

Offscreen, simulator only: no serial port and no real Ostrich is ever opened (the guard tests use
the simulator device, ``_ostrich_open("")``). Synthetic tune only, so this file adds no CI skip.
Ticket: .scratch/close-calibration/issues/01-close-calibration.md.
"""
from __future__ import annotations

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SESSION_KEYS = ["last_cal", "ui/last_cal_path", "ui/pinned", "ui/last_table"]


class _FakeBtn:
    def __init__(self, label):
        self.label = label


class FakeBox:
    """Stands in for the tune-swap guard's QMessageBox: records text and buttons, picks a canned
    answer (FakeBox.pick) and counts how many times a dialog was shown at all (FakeBox.calls)."""

    Question = "question"
    AcceptRole = "accept"
    RejectRole = "reject"
    calls = 0
    pick = "cancel"
    last = None
    titles: list = []

    def __init__(self, icon, title, text, parent=None):
        self.title = title
        self.text = text
        self.buttons = []
        FakeBox.calls += 1
        FakeBox.titles.append(title)
        FakeBox.last = self

    def addButton(self, label, role):
        b = _FakeBtn(label)
        self.buttons.append(b)
        return b

    def setDefaultButton(self, b):
        pass

    def exec(self):
        pass

    def clickedButton(self):
        return self.buttons[0] if FakeBox.pick == "proceed" else self.buttons[-1]


@pytest.fixture
def window():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from tsmec.app.main import MainWindow
    w = MainWindow()
    w.settings.remove("last_cal")
    assert w.tune.cal is None
    yield w, app
    w.tune.dirty = False
    w.close()


def _tune_action(w, text):
    acts = [a for a in w._tune_actions if a.text() == text]
    assert len(acts) == 1, [a.text() for a in w._tune_actions]
    return acts[0]


def _live_session_keys(w):
    return [k for k in SESSION_KEYS if w.settings.contains(k)]


# ----- the contract: start page now, nothing at the next launch -----
def test_close_returns_to_start_page_and_clears_session_keys(window, synth_lf):
    from tsmec.app.settings import str_list
    w, _app = window
    w._load(str(synth_lf))
    assert w.tune.cal is not None
    assert "last_cal" in _live_session_keys(w)          # the load wrote what close must clear
    name = w.tune.cal.path.name
    first_table = next(iter(w.tune.items))
    w.tune.pin(first_table)
    assert w.tune.pinned.count() == 1
    close = _tune_action(w, "Close calibration")
    assert close.isEnabled()

    w.close_cal()

    assert w.tune.cal is None
    assert w.tune.editor.widget() is w.start_page       # the start page, with the tune still listed
    assert str(synth_lf) in str_list(w.settings.value("recent_cals"))
    assert w.tune.pinned.count() == 0 and w.tune.tree.topLevelItemCount() == 0
    assert w.tune.follow == "off"
    assert not close.isEnabled() and not [a for a in w._tune_actions if a.isEnabled()]
    assert name not in w.windowTitle()
    assert w.statusBar().currentMessage() == "No calibration open"
    assert _live_session_keys(w) == []                  # the only disk writes close makes are removals


def test_next_launch_opens_nothing_after_close(window, synth_lf):
    w, _app = window
    w._load(str(synth_lf))
    w.close_cal()
    w.settings.sync()
    from tsmec.app.main import MainWindow
    w2 = MainWindow()
    try:
        assert w2.tune.cal is None                      # no last_cal: startup has nothing to reopen
        assert w2.tune.editor.widget() is w2.start_page
    finally:
        w2.tune.dirty = False
        w2.close()


# ----- the dirty prompt and the clean-slate rule -----
def test_dirty_close_cancel_keeps_the_tune(window, synth_lf, monkeypatch):
    w, _app = window
    w._load(str(synth_lf))
    w.tune.dirty = True
    monkeypatch.setattr(type(w), "_maybe_save", lambda self: False)     # Cancel
    w.close_cal()
    assert w.tune.cal is not None and w.tune.dirty
    monkeypatch.setattr(type(w), "_maybe_save", lambda self: True)      # Save / Discard
    w.close_cal()
    assert w.tune.cal is None


def test_dirty_prompt_runs_before_the_device_guard(window, synth_lf, monkeypatch):
    """Dirty AND connected: the save question comes first; a Cancel there never reaches the
    device dialog (protect the data before the bench state)."""
    from tsmec.app import document
    w, _app = window
    w._load(str(synth_lf))
    assert w._ostrich_open("")
    monkeypatch.setattr(document, "QMessageBox", FakeBox)
    monkeypatch.setattr(type(w), "_maybe_save", lambda self: False)
    FakeBox.calls = 0
    w.close_cal()
    assert FakeBox.calls == 0 and w.tune.cal is not None


# ----- the device-still-connected guard -----
def test_close_warns_while_connected_and_can_abort(window, synth_lf, monkeypatch):
    from tsmec.app import document
    w, _app = window
    w._load(str(synth_lf))
    assert w._ostrich_open("")
    monkeypatch.setattr(document, "QMessageBox", FakeBox)
    FakeBox.pick = "cancel"
    w.close_cal()
    assert w.tune.cal is not None                       # warned, then kept
    assert "still connected" in FakeBox.last.text
    labels = [b.label for b in FakeBox.last.buttons]
    assert "Close anyway" in labels and "Cancel" in labels
    assert len(labels) == 2                             # two buttons, no "disconnect for me" shortcut
    FakeBox.pick = "proceed"
    w.close_cal()
    assert w.tune.cal is None
    assert w._hw_info() is not None                     # close never disconnects the device
    assert _live_session_keys(w) == []


def test_open_calibration_guard_matrix(window, synth_lf, tmp_path, monkeypatch):
    from tsmec.app import document
    GUARD = "Device still connected"
    w, _app = window
    other = tmp_path / "other.mpt"
    other.write_bytes(synth_lf.read_bytes())            # a second synthetic tune
    monkeypatch.setattr(document.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (str(other), "")))
    # connected but no tune open: nothing is being abandoned, so no warning
    assert w._ostrich_open("")
    monkeypatch.setattr(document, "QMessageBox", FakeBox)
    FakeBox.titles = []
    w.open_cal()
    assert [t for t in FakeBox.titles if t == GUARD] == [], FakeBox.titles
    assert str(w.tune.cal.path) == str(other)
    # connected with a tune open: warn; Cancel aborts the swap
    FakeBox.pick = "cancel"
    w.open_cal()
    guards = [t for t in FakeBox.titles if t == GUARD]
    assert len(guards) == 1, FakeBox.titles
    assert str(w.tune.cal.path) == str(other)
    assert "still connected" in FakeBox.last.text
    assert "Open anyway" in [b.label for b in FakeBox.last.buttons]
    # proceed: the swap happens and the device stays connected
    FakeBox.pick = "proceed"
    w.open_cal()
    assert str(w.tune.cal.path) == str(other) and w._hw_info() is not None
    assert sum(1 for t in FakeBox.titles if t == GUARD) == 2
    # no device: straight through, no dialog at all
    w.ostrich_disconnect()
    guards_before = sum(1 for t in FakeBox.titles if t == GUARD)
    w.open_cal()
    assert sum(1 for t in FakeBox.titles if t == GUARD) == guards_before
    assert str(w.tune.cal.path) == str(other)


def test_open_bin_guard_aborts_before_reading(window, synth_lf, monkeypatch):
    from tsmec.app import document
    w, _app = window
    w._load(str(synth_lf))
    assert w._ostrich_open("")
    monkeypatch.setattr(document.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: ("/nonexistent/image.bin", "")))
    monkeypatch.setattr(document, "QMessageBox", FakeBox)
    FakeBox.pick = "cancel"
    w.open_bin()                                        # aborts at the guard: the BIN is never read
    assert str(w.tune.cal.path) == str(synth_lf)
    assert "Open anyway" in [b.label for b in FakeBox.last.buttons]


# ----- discoverability -----
def test_menu_placement_shortcut_and_disabled_state(window):
    w, _app = window
    file_menu = [a.menu() for a in w.menuBar().actions() if a.text().replace("&", "") == "File"][0]
    texts = [a.text() for a in file_menu.actions() if not a.isSeparator()]
    assert "Close calibration" in texts
    assert texts.index("Close calibration") == texts.index("Save as...") + 1
    close = _tune_action(w, "Close calibration")
    assert close.shortcut().toString() == "Ctrl+W"
    assert close.isVisible() and not close.isEnabled()  # greyed, never hidden, without a tune
