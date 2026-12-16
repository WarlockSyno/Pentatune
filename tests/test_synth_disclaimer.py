"""Synthetic tests for the liability disclaimer (tickets 14 and 16): one constant, no drift,
one Help menu item, one first-run dialog remembered by the hash of the text."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """A private QSettings store via the TSMEC_SETTINGS mechanism the app already honours."""
    ini = tmp_path / "settings.ini"
    monkeypatch.setenv("TSMEC_SETTINGS", str(ini))
    from PySide6.QtCore import QSettings
    s = QSettings(str(ini), QSettings.IniFormat)
    yield s
    s.sync()


@pytest.fixture
def window(tmp_path, monkeypatch):
    """MainWindow as in test_synth_polish.py, with the disclaimer dialog replaced by a stub."""
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "settings"))
    monkeypatch.setenv("TSMEC_SETTINGS", str(tmp_path / "settings" / "pentatune.ini"))
    app = QApplication.instance() or QApplication([])
    from tsmec.app import helpdocs
    shown = []

    class _StubDisclaimer:
        def __init__(self, parent=None):
            shown.append(self)

        def exec(self):
            return 1

    monkeypatch.setattr(helpdocs, "DisclaimerDialog", _StubDisclaimer)
    from tsmec.app.main import MainWindow
    w = MainWindow()
    w.review_act.setChecked(False)
    yield w, app, shown
    w.tune.dirty = False
    w.close()


def _paragraphs():
    from tsmec.disclaimer import DISCLAIMER_TEXT
    paras = DISCLAIMER_TEXT.split("\n\n")
    assert len(paras) == 2   # the approved wording is exactly two plain paragraphs, no markdown
    return paras


def test_constant_matches_notice_and_readme():
    """Drift guard: NOTICE and README.md must carry the approved wording verbatim."""
    paras = _paragraphs()
    assert paras[0].startswith("Use at your own risk. ")
    assert "**" not in paras[0] and "**" not in paras[1]

    notice = (REPO / "NOTICE").read_text(encoding="utf-8")
    assert "No warranty, no liability" in notice
    for p in paras:
        assert p in notice

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "## Use at your own risk" in readme
    for p in paras:
        assert p in readme
    # the old two-sentence section body is gone
    assert "Keep a backup of your original tune and BIN, and check your work" \
        " before it goes near an engine." not in readme


def test_user_guide_points_at_help_disclaimer():
    ug = (REPO / "docs" / "user-guide.md").read_text(encoding="utf-8")
    assert "Help > Disclaimer" in ug


def test_disclaimer_dialog_shows_full_text(_session_qapp):
    from tsmec.app import helpdocs
    from tsmec.disclaimer import DISCLAIMER_TEXT, DISCLAIMER_TITLE

    dlg = helpdocs.DisclaimerDialog(None)
    assert DISCLAIMER_TITLE in dlg.windowTitle()
    assert DISCLAIMER_TEXT in dlg.plain_text()
    dlg.close()


def test_help_menu_disclaimer_after_about_and_opens(window):
    w, _app, shown = window
    assert shown == []          # building the window never opens the disclaimer on its own
    help_menu = next(a.menu() for a in w.menuBar().actions() if a.text().replace("&", "") == "Help")
    texts = [a.text() for a in help_menu.actions() if not a.isSeparator()]
    assert "Disclaimer..." in texts
    assert texts.index(next(t for t in texts if t.startswith("About"))) < texts.index("Disclaimer...")
    act = next(a for a in help_menu.actions() if a.text() == "Disclaimer...")
    act.trigger()
    assert len(shown) == 1


def test_about_dialog_has_labelled_disclaimer_section(_session_qapp, monkeypatch):
    from PySide6.QtWidgets import QLabel, QPushButton
    from tsmec.app import helpdocs
    shown = []

    class _Stub:
        def __init__(self, parent=None):
            shown.append(self)

        def exec(self):
            return 1

    monkeypatch.setattr(helpdocs, "DisclaimerDialog", _Stub)
    ab = helpdocs.AboutDialog(None, open_guide=lambda: None)
    labels = [l.text() for l in ab.findChildren(QLabel)]
    assert any("Disclaimer" in t for t in labels)
    btns = [b for b in ab.findChildren(QPushButton) if "disclaimer" in b.text().lower()]
    assert btns
    btns[0].click()
    assert len(shown) == 1
    ab.close()


def test_first_run_disclaimer_shown_once_then_remembered(window):
    from tsmec import disclaimer
    from tsmec.app.settings import _settings

    w, _app, shown = window
    s = _settings()
    assert shown == []
    assert disclaimer.disclaimer_needed(s)          # fresh store: never seen
    w.show_first_run_disclaimer()
    assert len(shown) == 1
    assert not disclaimer.disclaimer_needed(s)      # remembered after OK
    w.show_first_run_disclaimer()
    assert len(shown) == 1                          # not shown twice in one session
    # an edited text (different hash) makes it appear again
    s.setValue(disclaimer.DISCLAIMER_SEEN_KEY, "stale-hash-from-an-older-wording")
    assert disclaimer.disclaimer_needed(s)
    w.show_first_run_disclaimer()
    assert len(shown) == 2
    assert not disclaimer.disclaimer_needed(s)


def test_seen_key_holds_the_text_hash(settings):
    from tsmec.disclaimer import DISCLAIMER_HASH, DISCLAIMER_SEEN_KEY, mark_disclaimer_seen

    mark_disclaimer_seen(settings)
    settings.sync()
    assert settings.value(DISCLAIMER_SEEN_KEY) == DISCLAIMER_HASH
    assert len(DISCLAIMER_HASH) == 16
