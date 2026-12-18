"""Ticket 45: the Event log is a checkable toggle, hidden by default on a fresh profile.

One QAction drives both the View menu entry and the Log tab button so they cannot disagree; the
button's checked state follows the dock's visibilityChanged signal (closing the dock with its own
X unchecks both); events keep being written whether the panel is visible or not.
"""
from __future__ import annotations

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def window(tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "settings"))
    app = QApplication.instance() or QApplication([])
    from tsmec.app.main import MainWindow
    w = MainWindow()
    w.review_act.setChecked(False)     # the review dialog is modal; tested on its own
    w.show()
    app.processEvents()
    yield w, app
    w.tune.dirty = False
    w.close()


def _log_tab_button(w):
    from PySide6.QtWidgets import QToolButton
    btns = [b for b in w.log.findChildren(QToolButton) if b.text() == "Event log"]
    assert len(btns) == 1, "the Log tab controls row must have exactly one Event log toggle button"
    return btns[0]


def _second_session(app, tmp_path):
    from tsmec.app.main import MainWindow
    w = MainWindow()
    w.review_act.setChecked(False)
    w.show()
    app.processEvents()
    return w


def test_fresh_profile_starts_hidden_with_the_button_unchecked(window):
    w, app = window
    assert not w.event_dock.isVisible()
    assert not w.event_log_act.isChecked()
    assert not _log_tab_button(w).isChecked()


def test_one_action_drives_the_menu_and_the_log_tab_button(window):
    w, app = window
    view = next(a for a in w.menuBar().actions() if a.text().replace("&", "") == "View")
    assert w.event_log_act in view.menu().actions()
    assert w.event_log_act.isCheckable()
    btn = _log_tab_button(w)
    assert btn.defaultAction() is w.event_log_act
    assert btn.isCheckable()


def test_toggling_shows_and_hides_the_dock(window):
    w, app = window
    btn = _log_tab_button(w)
    btn.click()
    app.processEvents()
    assert w.event_dock.isVisible()
    assert w.event_log_act.isChecked()
    btn.click()
    app.processEvents()
    assert not w.event_dock.isVisible()
    assert not w.event_log_act.isChecked()
    assert not btn.isChecked()


def test_closing_the_dock_unchecks_the_button_and_menu_action(window):
    w, app = window
    w.event_log_act.setChecked(True)
    app.processEvents()
    assert w.event_dock.isVisible()
    w.event_dock.close()               # the dock's own X
    app.processEvents()
    assert not w.event_dock.isVisible()
    assert not w.event_log_act.isChecked()
    assert not _log_tab_button(w).isChecked()


def test_events_are_still_written_while_the_panel_is_hidden(window, tmp_path):
    w, app = window
    from tsmec.app.eventlog import EventLog
    before = w.events.list.count()
    w.events.log.add("info", "written while the panel is hidden")
    app.processEvents()
    assert w.events.list.count() == before + 1
    assert "written while the panel is hidden" in w.events.list.item(w.events.list.count() - 1).text()
    log = EventLog(folder=tmp_path)
    log.add("alarm", "alarm while hidden")
    p = log.path()
    assert p is not None and p.exists() and "alarm while hidden" in p.read_text(encoding="utf-8")


def test_visibility_round_trips_through_saved_state(window):
    w, app = window
    w.event_log_act.setChecked(True)
    app.processEvents()
    assert w.event_dock.isVisible()
    w.tune.dirty = False
    w.close()
    w2 = _second_session(app, None)
    assert w2.event_dock.isVisible()          # the saved layout had it open, so it comes back open
    assert w2.event_log_act.isChecked()
    w2.tune.dirty = False
    w2.close()


def test_stays_hidden_after_saving_a_session_that_never_opened_it(window):
    w, app = window              # the dock is never shown
    w.tune.dirty = False
    w.close()
    w2 = _second_session(app, None)
    assert not w2.event_dock.isVisible()
    assert not w2.event_log_act.isChecked()
    assert not _log_tab_button(w2).isChecked()
    w2.tune.dirty = False
    w2.close()
