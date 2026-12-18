"""The tune tree hides the MPTune-era calculated-tables group by default (windows-smoke-2026-12
#54): matched on the group's SOURCE PATH component (a named constant, never the English display
string), opt back in from the tree context menu, remembered app-wide; the tree search still finds
the hidden group's tables and says so. Synthetic tune, offscreen Qt, no private fixtures."""
import os

import pytest
import synth

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from tsmec.app.tunetab import CALCULATED_TABLES_PATH, TuneTab, is_calculated_group_path
from tsmec.cal.parser import CalFile


def _tables():
    out = synth.default_tables()
    out.append(synth.T("CALCT1", 3, [(1, 50)], lname="A calculated table", yaxis="Boost 0 25.5 psi",
                       group="\\Synthetic\\99_-_Calculated_Tables"))
    out.append(synth.scalar("CALCT2", 60, "Boost 0 25.5 psi", lname="Another calculated table",
                            group="Calculated_Tables\\"))
    return out


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def tune(qapp, tmp_path):
    p = synth.write_synth_mpt(tmp_path / "synth.mpt", synth.LF, tables=_tables())
    tt = TuneTab()
    tt.set_cal(CalFile.load(p))
    tt.resize(1000, 700)
    tt.show()
    qapp.processEvents()
    yield tt, qapp
    tt.hide()
    tt.deleteLater()


def _item(tt, name):
    return tt.items.get(name)


def _visible(tt, name):
    it = _item(tt, name)
    assert it is not None, name
    return not it.isHidden()


# ----- the named constant matches the source path, not the display string ---------------------

def test_constant_is_the_source_path_component():
    assert CALCULATED_TABLES_PATH == "Calculated_Tables"


def test_match_uses_source_paths_not_display_strings():
    assert is_calculated_group_path("Calculated_Tables")
    assert is_calculated_group_path("99_-_Calculated_Tables")
    assert is_calculated_group_path("99 - Calculated Tables")     # a path component with spaces
    assert not is_calculated_group_path("Fuel")
    assert not is_calculated_group_path("99 - Calculated Tables all sorts of tables")


# ----- hidden by default, opt in from the tree context menu -----------------------------------

def test_calculated_group_is_hidden_by_default(tune):
    tt, _ = tune
    assert not _visible(tt, "CALCT1") and not _visible(tt, "CALCT2")
    # the rest of the tree is untouched
    assert _visible(tt, "MPSHFT") and _visible(tt, "WSGRPM")


def test_toggle_in_the_tree_context_menu_shows_it(tune):
    tt, _ = tune
    m = tt._tree_menu_for(_item(tt, "MPSHFT"))
    acts = [a for a in m.actions() if a.text() == "Show the tune's calculated-tables group"]
    assert len(acts) == 1
    a = acts[0]
    assert a.isCheckable() and not a.isChecked()
    assert "Search" in a.toolTip()          # the tooltip states the search rule
    a.setChecked(True)
    a.toggled.emit(True)
    assert _visible(tt, "CALCT1") and _visible(tt, "CALCT2")


def test_toggle_is_remembered_across_tune_tabs(tune):
    tt, _ = tune
    tt.set_show_calculated(True)
    tt2 = TuneTab()
    tt2.set_cal(tt.cal)
    assert tt2.show_calculated
    assert not _item(tt2, "CALCT1").isHidden()
    tt2.set_show_calculated(False)
    tt3 = TuneTab()
    tt3.set_cal(tt.cal)
    assert _item(tt3, "CALCT1").isHidden()
    tt2.hide(); tt2.deleteLater()
    tt3.hide(); tt3.deleteLater()


# ----- the search reaches hidden tables, and says so ------------------------------------------

def test_search_finds_hidden_group_tables_and_says_so(tune):
    tt, qapp = tune
    assert "calculated" in tt.search.placeholderText().lower()
    tt.search.setText("CALCT1")
    qapp.processEvents()
    assert _visible(tt, "CALCT1")           # typing reveals it even while the group is hidden
    assert _visible(tt, "CALCT2") is False  # but only tables that match
    tt.search.setText("")
    qapp.processEvents()
    assert not _visible(tt, "CALCT1")       # cleared again: hidden by default


def test_toggling_off_hides_again_mid_session(tune):
    tt, _ = tune
    tt.set_show_calculated(True)
    assert _visible(tt, "CALCT1")
    tt.search.setText("CALCT")
    assert _visible(tt, "CALCT1") and _visible(tt, "CALCT2")
    tt.set_show_calculated(False)
    tt.search.setText("")
    assert not _visible(tt, "CALCT1")
