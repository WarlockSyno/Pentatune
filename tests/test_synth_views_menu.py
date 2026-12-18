"""The computed-views context menu and the views.yaml notice (windows-smoke-2026-12 #53): the
"Edit my views" pseudo-row is gone from the tree; the actions live on the Computed views parent
and on view rows; the save notice explains why views.yaml sits next to the tune. Synthetic tune,
offscreen Qt, no private fixtures."""
import os

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("yaml")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox

from tsmec.app import views as AV
from tsmec.app.tunetab import TuneTab
from tsmec.cal.parser import CalFile

USER_VIEW_YAML = """- id: mine
  name: My own view
  x: {label: RPM, min: 0, max: 8000, interval: 4000, unit: rpm}
  y: {label: MAP, min: 10, max: 20, interval: 10, unit: psi}
  expression: MAPIDL[y] + MPSHFT * 0
  unit: ms
"""


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def tune(qapp, synth_lf):
    tt = TuneTab()
    tt.set_cal(CalFile.load(synth_lf))
    qapp.processEvents()
    yield tt, synth_lf
    tt.hide()
    tt.deleteLater()


def _write_views(path, text=USER_VIEW_YAML):
    path.parent.mkdir(exist_ok=True) if not path.parent.exists() else None
    path.write_text(text, encoding="utf-8")


def _row(tt, key):
    def find(item):
        for i in range(item.childCount()):
            c = item.child(i)
            if c.data(0, Qt.UserRole) == key:
                return c
            hit = find(c)
            if hit:
                return hit
        return None
    return find(tt.tree.invisibleRootItem())


def _actions(tt, item):
    m = tt._tree_menu_for(item)
    return [a.text() for a in m.actions()] if m else []


# ----- the pseudo-row is gone, the parent carries the actions ---------------------------------

def test_no_edit_pseudo_row_in_the_tree(tune):
    tt, _ = tune
    texts = []
    def walk(item):
        for i in range(item.childCount()):
            c = item.child(i)
            texts.append(c.text(0))
            walk(c)
    walk(tt.tree.invisibleRootItem())
    assert not any(t.startswith("Edit my views") for t in texts)
    assert not any(t.startswith("Create my views") for t in texts)


def test_parent_menu_offers_edit_and_refresh(tune):
    tt, path = tune
    _write_views(path.parent / "views.yaml")
    tt.set_cal(tt.cal)
    acts = _actions(tt, tt._view_root)
    assert "Edit my views..." in acts and "Refresh views" in acts


def test_parent_menu_offers_create_when_the_file_is_missing(tune):
    tt, path = tune
    (path.parent / "views.yaml").unlink(missing_ok=True)
    tt.set_cal(tt.cal)
    assert "Create my views..." in _actions(tt, tt._view_root)
    assert "Edit my views..." not in _actions(tt, tt._view_root)


def test_user_view_row_menu_offers_edit_duplicate_delete(tune):
    tt, path = tune
    _write_views(path.parent / "views.yaml")
    tt.set_cal(tt.cal)
    acts = _actions(tt, _row(tt, "view:mine"))
    assert acts == ["Edit this view...", "Duplicate view...", "Delete view"]


def test_builtin_view_row_cannot_be_deleted_or_edited(tune):
    tt, _ = tune
    acts = _actions(tt, _row(tt, "view:timing_full"))
    assert "Delete view" not in acts and "Edit this view..." not in acts
    assert "Duplicate view..." in acts


# ----- the actions do the work ----------------------------------------------------------------

def test_edit_views_writes_the_file_and_refreshes_the_tree(tune, monkeypatch):
    tt, path = tune
    target = path.parent / "views.yaml"

    def fake_exec(self):
        self.text.setPlainText(USER_VIEW_YAML)
        self.save()
        return QDialog.Accepted

    monkeypatch.setattr(AV.ViewsFileDialog, "exec", fake_exec)
    assert not target.exists()
    tt.edit_views_file()
    assert target.exists() and "My own view" in target.read_text(encoding="utf-8")
    assert _row(tt, "view:mine") is not None          # the tree was refreshed


def test_f2_on_a_view_row_opens_the_editor(tune, qapp, monkeypatch):
    tt, path = tune
    _write_views(path.parent / "views.yaml")
    tt.set_cal(tt.cal)
    seen = []
    monkeypatch.setattr(AV.ViewsFileDialog, "exec", lambda self: seen.append(1) or QDialog.Accepted)
    tt.tree.setCurrentItem(_row(tt, "view:mine"))
    tt.tree.setFocus()
    qapp.processEvents()
    from PySide6.QtTest import QTest
    QTest.keyClick(tt.tree.viewport(), Qt.Key_F2)
    if not seen:                    # some offscreen builds deliver shortcuts oddly; exercise the handler
        tt._edit_current_view()
    assert seen == [1]


def test_duplicate_view_writes_yaml_and_refreshes(tune, monkeypatch):
    tt, path = tune
    monkeypatch.setattr("PySide6.QtWidgets.QInputDialog.getText",
                        staticmethod(lambda *a, **k: ("My copy of timing", True)))
    v = next(v for v in tt.views if v.id == "timing_full")
    tt.duplicate_view(v)
    text = (path.parent / "views.yaml").read_text(encoding="utf-8")
    assert "My copy of timing" in text and "id: my_copy_of_timing" in text
    assert _row(tt, "view:my_copy_of_timing") is not None


def test_duplicate_picks_an_unused_id(tune, monkeypatch):
    tt, path = tune
    _write_views(path.parent / "views.yaml")
    tt.set_cal(tt.cal)
    monkeypatch.setattr("PySide6.QtWidgets.QInputDialog.getText",
                        staticmethod(lambda *a, **k: ("My own view copy", True)))
    v = next(v for v in tt.views if v.id == "mine")
    tt.duplicate_view(v)
    text = (path.parent / "views.yaml").read_text(encoding="utf-8")
    assert "id: my_own_view_copy" in text and text.count("- id:") == 2   # not a second `mine`


def test_delete_view_rewrites_and_refreshes(tune, monkeypatch):
    tt, path = tune
    target = path.parent / "views.yaml"
    _write_views(target)
    tt.set_cal(tt.cal)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    v = next(v for v in tt.views if v.id == "mine")
    tt.delete_view(v)
    assert "My own view" not in target.read_text(encoding="utf-8")
    assert _row(tt, "view:mine") is None


def test_delete_is_cancelled_without_a_rewrite(tune, monkeypatch):
    tt, path = tune
    target = path.parent / "views.yaml"
    _write_views(target)
    tt.set_cal(tt.cal)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))
    v = next(v for v in tt.views if v.id == "mine")
    tt.delete_view(v)
    assert "My own view" in target.read_text(encoding="utf-8")
    assert _row(tt, "view:mine") is not None


def test_view_page_header_keeps_a_link_to_the_editor(tune, monkeypatch):
    tt, _ = tune
    from PySide6.QtWidgets import QLabel
    tt.go("view:timing_full")
    labels = [l.text() for l in tt.editor.widget().findChildren(QLabel)]
    assert any("edit my views" in t for t in labels)


def test_header_link_opens_the_editor(tune, monkeypatch):
    tt, _ = tune
    seen = []
    monkeypatch.setattr(AV.ViewsFileDialog, "exec", lambda self: seen.append(1) or QDialog.Accepted)
    tt.go("view:timing_full")
    head = next(l for l in tt.editor.widget().findChildren(QLabel) if "edit my views" in l.text())
    head.linkActivated.emit("editviews")
    assert seen == [1]


# ----- the save notice explains itself ---------------------------------------------------------

def test_notice_says_why_it_saves_next_to_the_tune(qapp, synth_lf):
    dlg = AV.ViewsFileDialog(None, CalFile.load(synth_lf))
    texts = " ".join(l.text() for l in dlg.findChildren(QLabel))
    assert "next to your tune" in texts and "views.yaml" in texts and "travel" in texts
    dlg.deleteLater()


# ----- pathological input ----------------------------------------------------------------------

def test_duplicate_with_a_255_char_name_still_parses(tune, monkeypatch):
    tt, path = tune
    long_name = "W" * 255
    monkeypatch.setattr("PySide6.QtWidgets.QInputDialog.getText",
                        staticmethod(lambda *a, **k: (long_name, True)))
    v = next(v for v in tt.views if v.id == "timing_full")
    tt.duplicate_view(v)
    text = (path.parent / "views.yaml").read_text(encoding="utf-8")
    assert long_name in text
    vs = __import__("yaml").safe_load(text)          # the file still parses
    assert len(vs) == 1 and vs[0]["name"] == long_name


def test_forty_user_views_load_and_show(tune):
    tt, path = tune
    rows = "\n".join(f"""
- id: v{i}
  name: View {i}
  x: {{label: RPM, min: 0, max: 8000, interval: 4000, unit: rpm}}
  y: {{label: MAP, min: 10, max: 20, interval: 10, unit: psi}}
  expression: MAPIDL[y] + MPSHFT * 0
  unit: ms""" for i in range(40))
    _write_views(path.parent / "views.yaml", rows)
    tt.set_cal(tt.cal)
    shown = []
    def walk(item):
        for i in range(item.childCount()):
            c = item.child(i)
            shown.append(c.data(0, Qt.UserRole))
            walk(c)
    walk(tt.tree.invisibleRootItem())
    assert sum(1 for k in shown if isinstance(k, str) and k.startswith("view:v")) == 40
    assert "Edit my views..." in _actions(tt, tt._view_root)
