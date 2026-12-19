"""Clicking the "Computed views" ROOT row used to crash the app (windows-smoke-2026-12 #60): the
root carries the sentinel key "views:parent" in UserRole, which had no branch in TuneTab._select,
so selection fell through into _open_editor -> cal.by_name["views:parent"] -> KeyError. The fix
makes a "views:" key that names no view a no-op, while plain container rows (no UserRole key)
keep their overview-card behaviour. Synthetic tune, offscreen Qt, no private fixtures."""
import os

import pytest
import synth

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from tsmec.app.tunetab import TuneTab
from tsmec.cal.parser import CalFile


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def tune(qapp, tmp_path):
    p = synth.write_synth_mpt(tmp_path / "synth.mpt", synth.LF)
    tt = TuneTab()
    tt.set_cal(CalFile.load(p))
    tt.resize(1000, 700)
    tt.show()
    qapp.processEvents()
    yield tt, qapp
    tt.hide()
    tt.deleteLater()


def _view_root(tt):
    root = tt.tree.topLevelItem(0)
    assert root is not None and root.text(0) == "Computed views"
    return root


def test_the_root_carries_the_views_parent_sentinel(tune):
    tt, _ = tune
    assert _view_root(tt).data(0, Qt.UserRole) == "views:parent"


def test_selecting_the_root_does_not_raise_and_opens_nothing(tune):
    tt, qapp = tune
    ed_before = tt.ed
    widget_before = tt.editor.widget()
    tt.tree.setCurrentItem(_view_root(tt))             # fires currentItemChanged -> _select
    qapp.processEvents()
    assert tt.ed is ed_before                          # no editor opened, none replaced
    assert tt.editor.widget() is widget_before         # and the pane shows the same table


def test_selecting_a_view_group_row_still_opens_the_group_card(tune):
    # plain container rows (no UserRole key) keep their existing behaviour: the overview card
    tt, qapp = tune
    root = _view_root(tt)
    assert root.childCount() > 0                       # built-in views ship Spark/Boost groups
    grp = root.child(0)
    assert grp.data(0, Qt.UserRole) is None
    tt.tree.setCurrentItem(grp)
    qapp.processEvents()
    assert tt.ed is None                               # a card, never a TableEditor


def test_selecting_a_view_row_still_opens_the_view_editor(tune):
    tt, qapp = tune
    grp = _view_root(tt).child(0)
    assert grp.childCount() > 0
    it = grp.child(0)
    assert str(it.data(0, Qt.UserRole)).startswith("view:")
    tt.tree.setCurrentItem(it)
    qapp.processEvents()
    assert tt.ed is None                               # views never set .ed ...
    assert tt.editor.widget() is not None              # ... but the ViewEditor is shown
