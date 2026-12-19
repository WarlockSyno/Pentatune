"""Crash reports must tell the truth (windows-smoke-2026-12 #60): the "Something went wrong"
dialog may only say "A report was saved to:" after write_report has put a non-empty file at
exactly that path on disk, and when the write fails the dialog must say it failed instead of the
old silent swallow (the hook used to return without telling anyone). Offscreen Qt, tmp dirs only."""
import os
import sys

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tsmec.app import crash


@pytest.fixture
def crashes(tmp_path, monkeypatch):
    """Point appdata's crashes folder at a tmp dir (TSMEC_REPORTS covers reports, not crashes)."""
    d = tmp_path / "crashes"
    d.mkdir(parents=True)                  # what appdata._prepare would do
    monkeypatch.setattr("tsmec.appdata.crashes_dir", lambda: d)
    return d


@pytest.fixture
def boxes(monkeypatch):
    """Replace QMessageBox with a recorder: the hook builds and open()s its dialogs offscreen."""
    from PySide6 import QtWidgets
    shown = []

    class FakeBox:
        Warning = 2
        Ok = 1

        def __init__(self, icon, title, text, *buttons, **kw):
            shown.append((title, text))

        def open(self):
            pass

    monkeypatch.setattr(QtWidgets, "QMessageBox", FakeBox)
    return shown


@pytest.fixture
def hooked(boxes):
    crash.install(lambda: None)
    yield
    sys.excepthook = sys.__excepthook__


def test_write_report_lands_a_non_empty_file(crashes):
    p = crash.write_report(KeyError, KeyError("views:parent"), None)
    assert p.is_file() and p.stat().st_size > 0
    assert p.parent == crashes
    assert "KeyError: 'views:parent'" in p.read_text(encoding="utf-8")


def test_hook_names_a_report_that_really_exists(crashes, hooked, boxes):
    sys.excepthook(ValueError, ValueError("boom"), None)
    assert len(boxes) == 1
    title, text = boxes[0]
    assert title == "Something went wrong"
    assert "A report was saved to:" in text
    claimed = text.split("A report was saved to:\n", 1)[1].split("\n", 1)[0]
    assert os.path.isfile(claimed) and os.path.getsize(claimed) > 0   # the named path is real


def test_hook_says_failed_when_the_report_cannot_be_written(crashes, hooked, boxes, monkeypatch):
    def broken(*a, **k):
        raise OSError("disk on fire")

    monkeypatch.setattr(crash, "write_report", broken)
    sys.excepthook(ValueError, ValueError("boom"), None)
    assert len(boxes) == 1                          # the failure is announced, not swallowed
    _, text = boxes[0]
    assert "could NOT be saved" in text
    assert "A report was saved to:" not in text     # never claims a save it cannot back up


def test_write_report_raises_when_the_file_does_not_materialize(crashes, monkeypatch):
    # the windows-smoke #60 shape: the write call returns but no file is there - refuse to report
    # success (write_report raising is what routes the hook to the honest failure dialog)
    monkeypatch.setattr("pathlib.Path.write_text", lambda self, *a, **k: None)
    with pytest.raises(OSError):
        crash.write_report(KeyError, KeyError("x"), None)
    assert not crashes.exists() or not any(crashes.iterdir())
