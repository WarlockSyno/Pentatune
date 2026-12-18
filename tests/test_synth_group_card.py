"""Clicking a tree GROUP node is a folder overview, not a dead end (windows-smoke-2026-12 #43
follow-up): the card lists the group's child tables as links that open them exactly like the
tree does, says so when the group has no tables of its own, and survives pathological input.
Synthetic tune, offscreen Qt."""
import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QLabel  # noqa: E402


@pytest.fixture
def window(tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "settings"))
    app = QApplication.instance() or QApplication([])
    from tsmec.app.main import MainWindow

    w = MainWindow()
    w.review_act.setChecked(False)
    yield w, app
    w.tune.dirty = False
    w.close()


def _groups(tab):
    """Every tree item that is a group node (no table cname in UserRole)."""

    def walk(item):
        out = []
        for i in range(item.childCount()):
            c = item.child(i)
            if c.data(0, Qt.UserRole) is None:
                out.append(c)
            out += walk(c)
        return out

    return walk(tab.tree.invisibleRootItem())


def _pick(tab, text):
    hit = [g for g in _groups(tab) if g.text(0) == text]
    assert hit, f"no group node named {text!r}"
    return hit[0]


def test_group_card_lists_child_tables_as_links(window, synth_lf):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel

    w, _ = window
    w._load(str(synth_lf))
    tab = w.tune
    grp = _pick(tab, "Tables")
    kids = [grp.child(i).data(0, Qt.UserRole) for i in range(grp.childCount())]
    assert kids
    shown = []
    tab.table_shown.connect(shown.append)
    tab.tree.setCurrentItem(grp)               # fires _select
    card = tab.editor.widget()

    card = card.findChild(QLabel)

    assert card is not None and tab.ed is None      # the card is the destination
    assert "Tables" in card.text()
    for cname in kids:
        assert f'href="{cname}"' in card.text()
    card.linkActivated.emit(kids[0])           # click a link
    assert tab.current() == kids[0]
    assert tab.ed is not None and tab.ed.t.cname == kids[0]
    assert shown == [kids[0]]                  # help pane followed, same as a tree click


def test_group_without_own_tables_says_so_and_names_subgroups(window, synth_lf):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel

    w, _ = window
    w._load(str(synth_lf))
    tab = w.tune
    grp = _pick(tab, "Synthetic")              # all its children are sub-groups
    assert all(grp.child(i).data(0, Qt.UserRole) is None for i in range(grp.childCount()))
    tab.tree.setCurrentItem(grp)
    card = tab.editor.widget()

    card = card.findChild(QLabel)

    assert card is not None
    assert "no tables" in card.text().lower()
    assert "Tables" in card.text()             # the sub-group is named


def test_group_card_quality_bar(window, synth_lf):
    w, _ = window
    w._load(str(synth_lf))
    tab = w.tune
    tab.tree.setCurrentItem(_pick(tab, "Tables"))
    card = tab.editor.widget()
    card = card.findChild(QLabel)
    assert card is not None
    assert card.wordWrap()
    assert card.maximumWidth() < 16777215      # capped, not unbounded
    assert card.toolTip()                      # full description in the tooltip


def test_group_card_survives_255_char_names_and_html_ish_descriptions(window, tmp_path):
    from PySide6.QtWidgets import QLabel

    import synth

    w, _ = window
    long_name = "G" * 255
    desc = "<b>not markup</b> " + "d" * 237    # 255 chars, opens with fake HTML
    assert len(desc) == 255
    tables = [synth.scalar("LONGT", 100, "Boost 0 25.5 psi", lname="Long group table",
                           group=f"\\Synthetic\\{long_name}\\")]
    text = synth.synth_text(synth.LF, tables=tables)
    text += f";mpgroupstart Synthetic\\{long_name}\\\n;{desc}\n;mpgroupend\n"
    p = tmp_path / "long.mpt"
    p.write_bytes(text.encode("latin-1"))
    w._load(str(p))
    tab = w.tune
    grp = _pick(tab, long_name)
    tab.tree.setCurrentItem(grp)
    card = tab.editor.widget()

    card = card.findChild(QLabel)

    assert card is not None
    assert "not markup" in card.text() and "<b>not markup</b>" not in card.text()  # escaped
    assert desc in card.toolTip()
    assert 'href="LONGT"' in card.text()
    card.linkActivated.emit("LONGT")
    assert tab.current() == "LONGT" and tab.ed is not None
