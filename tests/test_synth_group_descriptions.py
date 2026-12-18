"""Group-description overrides (windows-smoke-2026-12 #47): a group card carries an Edit
affordance whose text is stored OUTSIDE the tune (<name>.descriptions.yaml next to it, plus a
per-user fallback file), never in the .mpt - the tune file bytes are asserted unchanged. The
tune;s own ;mpgroup comment stays the default, a reset brings it back, and the editor shows a
live character counter against the 200-character cap. Synthetic tune, offscreen Qt, no private
fixtures."""
import hashlib
import os
from pathlib import Path

import pytest
import synth

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from tsmec.cal import descstore, meta
from tsmec.cal.parser import CalFile
from tsmec.app.tunetab import DESC_CAP, GroupDescriptionDialog, TuneTab

TABLES = [
    synth.T("TBLA", 4, [(1, 10)], lname="Table A", group="\\Synthetic\\Fuel\\A_-_Starting"),
    synth.T("TBLB", 4, [(1, 20)], lname="Table B", group="\\Synthetic\\Fuel\\A_-_Starting"),
]
GROUP_KEY = "Synthetic\\Fuel\\A_-_Starting\\"
TUNE_TEXT = "Starting fuel from the tune. ATOFF*4))*4"
OVERRIDE_TEXT = "Wakeup fuel: looked up from ATOFF, written clean."


def _mpt_with_group(path: Path) -> Path:
    text = synth.synth_text(synth.LF, tables=TABLES)
    text += f";mpgroupstart {GROUP_KEY}\n;{TUNE_TEXT}\n;mpgroupend\n"
    path.write_bytes(text.encode("latin-1"))
    return path


# ----- pure storage helper ---------------------------------------------------------------------

def test_save_and_load_round_trip(tmp_path):
    p = _mpt_with_group(tmp_path / "t.mpt")
    raw = ("He said \"start: ATOFF*4))*4 #fuel \\ok \\u00e9\\u2014\\u00fc. " * 8)[:255].rstrip()
    cleaned = descstore.save_override(p, GROUP_KEY, raw)
    assert 200 <= len(cleaned) <= 255
    assert descstore.load_overrides(p) == {GROUP_KEY: cleaned}       # byte-exact round trip
    assert descstore.override_for(p, GROUP_KEY) == cleaned


def test_yaml_file_sits_next_to_the_tune(tmp_path):
    p = _mpt_with_group(tmp_path / "t.mpt")
    descstore.save_override(p, GROUP_KEY, "clean")
    f = tmp_path / "t.mpt.descriptions.yaml"
    assert f.exists() and GROUP_KEY in f.read_text(encoding="utf-8")


def test_clean_collapses_newlines_and_tabs_to_one_line():
    assert descstore.clean(" line1 \n\n line2\ttab \r\n end ") == "line1 line2 tab end"


def test_reset_removes_from_both_stores(tmp_path):
    p = _mpt_with_group(tmp_path / "t.mpt")
    user = tmp_path / "user-descriptions.yaml"
    import yaml
    descstore.save_override(p, GROUP_KEY, "next to the tune")
    user.write_text(yaml.safe_dump({GROUP_KEY: "user file"}), encoding="utf-8")
    assert descstore.override_for(p, GROUP_KEY) == "next to the tune"   # tune-adjacent wins
    assert descstore.load_overrides(p, user_file=user)[GROUP_KEY] == "next to the tune"
    descstore.reset_override(p, GROUP_KEY, user_file=user)
    assert descstore.load_overrides(p, user_file=user) == {}
    assert descstore.override_for(p, GROUP_KEY) is None


def test_reset_is_quiet_when_nothing_stored(tmp_path):
    p = _mpt_with_group(tmp_path / "t.mpt")
    descstore.reset_override(p, GROUP_KEY)                              # no file, no crash
    assert descstore.load_overrides(p) == {}


def test_never_writes_the_tune(tmp_path):
    p = _mpt_with_group(tmp_path / "t.mpt")
    before = hashlib.sha256(p.read_bytes()).hexdigest()
    descstore.save_override(p, GROUP_KEY, "clean")
    descstore.reset_override(p, GROUP_KEY)
    assert hashlib.sha256(p.read_bytes()).hexdigest() == before


def test_explicit_blank_override_wins_over_tune_garbage(tmp_path):
    p = _mpt_with_group(tmp_path / "t.mpt")
    descstore.save_override(p, GROUP_KEY, "   ")
    assert descstore.override_for(p, GROUP_KEY) == ""


# ----- meta fallback helper --------------------------------------------------------------------

def test_fallback_ordering_override_beats_tune():
    descs = {GROUP_KEY: TUNE_TEXT}
    assert meta.effective_group_description(GROUP_KEY, descs, {GROUP_KEY: OVERRIDE_TEXT}) == OVERRIDE_TEXT
    assert meta.effective_group_description(GROUP_KEY, descs, {}) == TUNE_TEXT
    assert meta.effective_group_description(GROUP_KEY, descs, {GROUP_KEY: ""}) == ""
    assert meta.effective_group_description(GROUP_KEY, descs, None) == TUNE_TEXT


def test_tune_key_spelled_with_spaces_is_found():
    descs = {GROUP_KEY.replace("_", " "): TUNE_TEXT}
    assert meta.effective_group_description(GROUP_KEY, descs) == TUNE_TEXT


# ----- the group card and the editor -----------------------------------------------------------

@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def tab(qapp, tmp_path):
    p = _mpt_with_group(tmp_path / "synth.mpt")
    tt = TuneTab()
    tt.set_cal(CalFile.load(p))
    tt.show()
    qapp.processEvents()
    yield tt, qapp, p
    tt.hide()
    tt.deleteLater()


def _group_item(tt):
    def walk(it):
        for i in range(it.childCount()):
            c = it.child(i)
            if c.data(0, Qt.UserRole + 2) == GROUP_KEY:
                return c
            hit = walk(c)
            if hit:
                return hit
        return None
    return walk(tt.tree.invisibleRootItem())


def _card_text(tt):
    w = tt.editor.widget()
    for lab in w.findChildren(QLabel):
        if TUNE_TEXT.split(".")[0] in lab.text() or "group" in lab.text():
            return lab.text()
    return ""


def test_card_shows_the_tune_text_by_default(tab):
    tt, qapp, _ = tab
    it = _group_item(tt)
    assert it is not None
    tt.tree.setCurrentItem(it)
    qapp.processEvents()
    assert TUNE_TEXT in _card_text(tt)


def test_edit_button_on_the_card(tab):
    tt, qapp, _ = tab
    tt.tree.setCurrentItem(_group_item(tt))
    qapp.processEvents()
    buttons = [b for b in tt.editor.widget().findChildren(QPushButton)
               if b.text().startswith("Edit description")]
    assert buttons, "the group card has no Edit description affordance"


def test_apply_override_updates_card_and_never_touches_the_tune(tab):
    tt, qapp, p = tab
    before = hashlib.sha256(p.read_bytes()).hexdigest()
    it = _group_item(tt)
    tt.tree.setCurrentItem(it)
    qapp.processEvents()
    tt._apply_group_description(it, OVERRIDE_TEXT)
    qapp.processEvents()
    assert hashlib.sha256(p.read_bytes()).hexdigest() == before          # the .mpt is untouched
    assert OVERRIDE_TEXT in _card_text(tt)
    assert not (Path(str(p) + ".descriptions.yaml").exists() is False)   # override stored beside it


def test_reset_button_appears_and_restores_the_tune_text(tab):
    tt, qapp, p = tab
    it = _group_item(tt)
    tt.tree.setCurrentItem(it)
    qapp.processEvents()
    resets = lambda: [b for b in tt.editor.widget().findChildren(QPushButton)
                      if "Reset" in b.text() and b.isVisibleTo(tt.editor.widget())]
    assert not resets()                                     # no override yet: nothing to reset
    tt._apply_group_description(it, OVERRIDE_TEXT)
    qapp.processEvents()
    assert resets() and resets()[0].isVisibleTo(tt.editor.widget())
    tt._reset_group_description(it)
    qapp.processEvents()
    assert TUNE_TEXT in _card_text(tt)
    assert descstore.load_overrides(p) == {}


def test_override_survives_reload(tab):
    tt, qapp, p = tab
    tt._apply_group_description(_group_item(tt), OVERRIDE_TEXT)
    tt2 = TuneTab()
    tt2.set_cal(CalFile.load(p))
    it = _group_item(tt2)
    assert it.data(0, Qt.UserRole + 1) == OVERRIDE_TEXT
    assert OVERRIDE_TEXT in it.toolTip(0)
    tt2.deleteLater()


def test_editor_counter_and_cap(qapp):
    dlg = GroupDescriptionDialog(None, "short", GROUP_KEY)
    assert dlg.text() == "short"
    assert str(DESC_CAP) in dlg.counter.text() and "5" in dlg.counter.text()
    dlg.edit.setPlainText("x" * (DESC_CAP + 60))
    assert not dlg.save_btn.isEnabled()                       # over the cap: save disabled
    assert f"{DESC_CAP + 60} / {DESC_CAP}" in dlg.counter.text()
    dlg.edit.setPlainText("x" * DESC_CAP)
    assert dlg.save_btn.isEnabled()
    dlg.deleteLater()


def test_empty_group_still_editable(qapp, tmp_path):
    """A group with no ;mpgroup text at all is not a dead end: edit and store an override."""
    p = _mpt_with_group(tmp_path / "plain.mpt")
    p.write_bytes(p.read_bytes().replace(b";" + TUNE_TEXT.encode("latin-1") + b"\n", b""))
    tt = TuneTab()
    tt.set_cal(CalFile.load(p))
    it = _group_item(tt)
    tt._apply_group_description(it, OVERRIDE_TEXT)
    assert it.data(0, Qt.UserRole + 1) == OVERRIDE_TEXT
    assert descstore.override_for(p, GROUP_KEY) == OVERRIDE_TEXT
    tt.deleteLater()
