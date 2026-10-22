"""#25: a failed restore point must be reported, and destructive actions must not go on silently."""
from pathlib import Path
from types import SimpleNamespace as P

import pytest


@pytest.fixture
def win(_session_qapp, monkeypatch, tmp_path):
    from tsmec.app import main
    w = main.MainWindow()
    w.tune.cal = P(path=Path(tmp_path / "t.mpt"))
    yield w
    w.tune.cal = None
    w.close()


def _unwritable(monkeypatch):
    from tsmec.cal import history

    def boom(*a, **k):
        raise PermissionError(13, "Permission denied", "/ro/t.history")
    monkeypatch.setattr(history, "save", boom)


def _asked(monkeypatch, answer):
    from PySide6.QtWidgets import QMessageBox
    calls = []

    def q(*a, **k):
        calls.append(a)
        return answer
    monkeypatch.setattr(QMessageBox, "question", q)
    return calls


def test_failure_reaches_the_status_bar_without_a_prompt(win, monkeypatch):
    _unwritable(monkeypatch)
    asked = _asked(monkeypatch, None)
    assert win._restore_point("Built x.bin") is False
    msg = win.statusBar().currentMessage()
    assert "No restore point" in msg and "Permission denied" in msg
    assert asked == []


def test_destructive_caller_declined_stops(win, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    _unwritable(monkeypatch)
    asked = _asked(monkeypatch, QMessageBox.No)
    assert win._restore_point("Before auto tune", confirm=True) is False
    assert len(asked) == 1


def test_destructive_caller_accepted_continues(win, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    _unwritable(monkeypatch)
    _asked(monkeypatch, QMessageBox.Yes)
    assert win._restore_point("Before auto tune", confirm=True) is True


def test_success_and_no_tune_are_quiet_true(win, monkeypatch):
    from tsmec.cal import history
    asked = _asked(monkeypatch, None)
    monkeypatch.setattr(history, "save", lambda cal, note="": None)
    assert win._restore_point("x", confirm=True) is True
    win.tune.cal = None
    assert win._restore_point("x", confirm=True) is True
    assert asked == []


def test_autotune_apply_does_not_run_when_the_restore_point_is_refused(_session_qapp):
    from tsmec.app.main import AutoTunePanel
    ran = []
    panel = AutoTunePanel()
    panel.at = P(ready=lambda: True, apply=lambda: ran.append(1) or 3)
    panel.refresh = lambda: None
    panel.before_apply = lambda: False
    panel.apply()
    assert ran == []
    panel.before_apply = lambda: True
    panel.apply()
    assert ran == [1]


def test_taking_tables_from_the_ostrich_stops_when_the_restore_point_is_refused(win, monkeypatch):
    from tsmec.cal import editstate
    taken = []
    win.live = P(image=b"")
    monkeypatch.setattr(win.tune, "refresh_all", lambda: None)
    monkeypatch.setattr(editstate, "image_values", lambda cal, img: {})
    monkeypatch.setattr(editstate, "differing", lambda cal, v: ["A"])
    monkeypatch.setattr(editstate, "take", lambda *a: taken.append(a))
    seen = []
    monkeypatch.setattr(win, "_restore_point", lambda note, confirm=False: seen.append((note, confirm)) or False)
    assert win.compare_on_connect({"A": "take"}) is None
    assert taken == [] and seen == [("Before taking tables from the Ostrich", True)]
