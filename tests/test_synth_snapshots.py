"""Tickets 52 + 55 on the synthetic tune (tests/synth.py): the History browser describes every
snapshot row (stored note, or a change summary synthesized vs the previous snapshot) and the
unsaved-changes prompt names the tune, lists what changed since the last save, and owns the
failure path. Pure synthetic/offscreen tests: no private fixtures.
"""
import os
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import synth  # noqa: E402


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
    yield w, app
    w.tune.dirty = False
    w.close()


def _edit(w, name, mask=0x11):
    """Flip bits of a scalar's raw value the way the grid would, and mark the tune edited."""
    t = w.tune.cal.by_name[name]
    w.tune.cal.set_raw(t, 0, t.data[0].value ^ mask)
    w.tune._changed(name)


def _script_prompt(monkeypatch, actions, captures):
    """Drive the rich unsaved-changes prompt without showing it: `actions` is a list of button
    clicks the stubbed exec() performs ("save"/"save_as"/"discard"/"cancel"); every instance the
    window builds is appended to `captures`."""
    from tsmec.app import document
    acts = iter(actions)

    class Scripted(document.UnsavedChangesDialog):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            captures.append(self)

        def exec(self):
            btn = {"save": self.save_btn, "save_as": self.save_as_btn, "discard": self.discard_btn,
                   "cancel": self.cancel_btn}[next(acts)]
            btn.click()
            return self.result()

    monkeypatch.setattr(document, "UnsavedChangesDialog", Scripted)


# ---------------------------------------------------------------- ticket 52: the History browser

def test_save_without_note_gets_a_synthesized_row_description(window, synth_lf):
    from tsmec.app.panels import HistoryDialog
    w, _ = window
    w._load(str(synth_lf))
    _edit(w, "MPSHFT")
    w.save()                      # snapshot with an empty note (as every plain save is)
    _edit(w, "LOWBST")
    _edit(w, "FANTMP1")
    w.save()
    dlg = HistoryDialog(w, w.tune.cal)
    assert dlg.list.count() == 3  # the two saves plus the "before save" copy of the file
    assert "2 tables changed" in dlg.detail.text(), dlg.detail.text()
    assert "LOWBST 1 cell" in dlg.detail.toolTip() and "FANTMP1 1 cell" in dlg.detail.toolTip()
    # the label elides by pixel width and Windows fonts run wider than the Linux CI's, so the
    # full summary is asserted on the tooltip (the elision contract), the prefix on the label
    assert "save" in dlg.detail.text()
    assert len(dlg.detail.toolTip()) >= len(dlg.detail.text())
    assert "2 tables changed" in dlg.list.item(0).text()      # the row itself carries it too
    dlg.close()


def test_a_noted_snapshot_shows_its_note_in_the_details_line(window, synth_lf):
    from tsmec.app.panels import HistoryDialog
    from tsmec.cal import history
    w, _ = window
    w._load(str(synth_lf))
    _edit(w, "MPSHFT")
    history.save(w.tune.cal, "Before boost auto tune")
    dlg = HistoryDialog(w, w.tune.cal)
    dlg.list.setCurrentRow(0)
    assert dlg.detail.text() == "Before boost auto tune"
    assert "Note" in dlg.detail_caption.text()
    assert dlg.detail.toolTip() == "Before boost auto tune"
    dlg.close()


def test_a_long_note_is_elided_with_the_full_text_in_its_tooltip(window, synth_lf):
    from tsmec.app.panels import HistoryDialog
    from tsmec.cal import history
    w, _ = window
    w._load(str(synth_lf))
    _edit(w, "MPSHFT")
    note = "long note " * 20
    history.save(w.tune.cal, note.strip())
    dlg = HistoryDialog(w, w.tune.cal)
    assert "…" in dlg.detail.text()
    assert dlg.detail.toolTip() == note.strip()
    dlg.close()


def test_the_two_diffs_are_labelled_distinctly(window, synth_lf):
    from tsmec.app.panels import HistoryDialog
    w, _ = window
    w._load(str(synth_lf))
    _edit(w, "MPSHFT")
    w.save()
    dlg = HistoryDialog(w, w.tune.cal)
    assert "open tune" in dlg.tables_head.text()
    assert "previous snapshot" not in dlg.tables_head.text()
    dlg.list.setCurrentRow(0)
    assert "previous snapshot" in dlg.detail_caption.text()
    dlg.close()


def test_the_first_snapshot_describes_itself_honestly(window, synth_lf):
    from tsmec.app.panels import HistoryDialog
    w, _ = window
    w._load(str(synth_lf))
    _edit(w, "MPSHFT")
    w.save()
    dlg = HistoryDialog(w, w.tune.cal)
    texts = [dlg.list.item(i).text() for i in range(dlg.list.count())]
    assert any("first snapshot" in t for t in texts), texts
    dlg.close()


def test_snapshot_now_says_the_note_shows_in_history(window, synth_lf, monkeypatch):
    from PySide6.QtWidgets import QInputDialog, QMessageBox
    from tsmec.app.panels import HistoryDialog
    w, _ = window
    w._load(str(synth_lf))
    _edit(w, "MPSHFT")
    seen = {}

    def fake_get_text(*a, **k):
        seen["prompt"] = a[2]
        return ("my note", True)

    monkeypatch.setattr(QInputDialog, "getText", staticmethod(fake_get_text))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    dlg = HistoryDialog(w, w.tune.cal)
    dlg._snap()
    assert "History" in seen["prompt"], seen["prompt"]
    dlg.close()


# ---------------------------------------------------------------- ticket 55: the unsaved prompt

def test_prompt_names_the_file_and_lists_changed_tables(window, synth_lf):
    from tsmec.app.document import UnsavedChangesDialog
    w, _ = window
    w._load(str(synth_lf))
    _edit(w, "MPSHFT")
    dlg = UnsavedChangesDialog(w)
    texts = [l.text() for l in dlg.title_labels]
    assert "Save changes to" in " ".join(texts) and "before closing?" in " ".join(texts)
    assert synth_lf.name in dlg.name_label.text()
    assert dlg.name_label.toolTip() == synth_lf.name
    assert len(dlg.rows) == 1
    assert "MPSHFT" in dlg.rows[0].text()                     # the table name survives every elision
    assert "→" in dlg.rows[0].toolTip()                     # full row text in the tooltip
    assert "13.7" in dlg.rows[0].toolTip()                   # the grid's engineering value
    assert len(dlg.rows[0].toolTip()) >= len(dlg.rows[0].text())
    assert "History" in dlg.snapshot_line.text()
    assert dlg.save_btn.text() == "Save"
    assert not dlg.save_as_btn.isVisibleTo(dlg)
    dlg.close()


def test_rows_collapse_past_four_with_a_more_expander(window, synth_lf):
    from tsmec.app.document import UnsavedChangesDialog
    w, _ = window
    w._load(str(synth_lf))
    for name in ("MPSHFT", "LOWBST", "FANTMP1", "FANTMP2", "STGROF", "STGRON"):
        _edit(w, name)
    dlg = UnsavedChangesDialog(w)
    assert len(dlg.rows) == 6
    shown = [r for r in dlg.rows if r.isVisibleTo(dlg)]
    assert len(shown) == 4
    assert "+ 2 more" in dlg.expander.text()
    dlg.expander.click()
    assert all(r.isVisibleTo(dlg) for r in dlg.rows)
    dlg.close()


def test_other_settings_row_when_no_tables_differ(window, synth_lf):
    from tsmec.app.document import UnsavedChangesDialog
    w, _ = window
    w._load(str(synth_lf))
    with w.tune.cal.edit("test"):
        w.tune.cal.set_tag(None, "mpbar", "3.0")   # a header tag, not a table
    w.tune.sync_dirty()
    assert w.tune.dirty
    dlg = UnsavedChangesDialog(w)
    assert dlg.rows == []
    assert dlg.other_label.isVisibleTo(dlg) and "settings changed" in dlg.other_label.text()
    dlg.close()


def test_failed_save_keeps_the_prompt_open_with_an_error_and_save_as(window, synth_lf, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    w, _ = window
    w._load(str(synth_lf))
    _edit(w, "MPSHFT")
    captures: list = []
    _script_prompt(monkeypatch, ["save", "cancel"], captures)
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(w, "_write_tune", lambda path=None: False)
    assert w._maybe_save() is False
    dlg = captures[0]
    assert "Save as" in dlg.error_label.text()
    assert dlg.error_label.isVisibleTo(dlg) and dlg.save_as_btn.isVisibleTo(dlg)
    assert w.tune.dirty


def test_untitled_tune_offers_save_as(window, synth_lf):
    from pathlib import Path
    from tsmec.app.document import UnsavedChangesDialog
    w, _ = window
    w._load(str(synth_lf))
    w.tune.cal.path = Path("")
    w.tune.saved = None
    _edit(w, "MPSHFT")
    dlg = UnsavedChangesDialog(w)
    assert dlg.save_btn.text() == "Save as..."
    dlg.close()


def test_open_cal_uses_the_same_prompt(window, synth_lf, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    w, _ = window
    w._load(str(synth_lf))
    _edit(w, "MPSHFT")
    captures: list = []
    _script_prompt(monkeypatch, ["discard"], captures)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", None)))
    w.open_cal()
    assert len(captures) == 1          # the rich prompt, not a bare QMessageBox


def test_prompt_shows_a_generic_row_when_nothing_was_saved_yet(window, synth_lf):
    from tsmec.app.document import UnsavedChangesDialog
    w, _ = window
    w._load(str(synth_lf))
    w.tune.saved = None
    _edit(w, "MPSHFT")
    dlg = UnsavedChangesDialog(w)
    assert dlg.rows == []
    assert dlg.other_label.isVisibleTo(dlg)
    dlg.close()


# ---------------------------------------------------------------- pathological input

def _long_tune(tmp_path, name: str):
    xtra = [synth.scalar(f"XTRA{i:02d}", 50, "RPM 0 8160 rpm",
                         lname=("X" * 100 if i == 0 else f"Extra table {i}"))
            for i in range(13)]
    tables = synth.default_tables() + xtra
    out = tmp_path / name
    if os.name == "nt" and len(str(out)) >= 240:
        out = Path("\\\\?\\" + str(out))   # extended-length prefix: a 255-char name beats MAX_PATH
    return synth.write_synth_mpt(out, synth.LF, tables=tables)


def _edit_40(w):
    """Edit 40 tables, skipping the one whose first byte is the curve's point count."""
    names = [t.cname for t in w.tune.cal.tables if t.cname != "WSGRPM"]
    assert len(names) == 40
    for name in names:
        _edit(w, name)


def test_pathological_input_stays_within_the_width_cap_with_tooltips(window, tmp_path):
    from tsmec.app.document import PROMPT_MAX_WIDTH, UnsavedChangesDialog
    w, app = window
    name = "n" * 251 + ".mpt"           # a 255-character file name
    p = _long_tune(tmp_path, name)
    w._load(str(p))
    _edit_40(w)
    dlg = UnsavedChangesDialog(w)
    dlg.show()
    app.processEvents()
    assert dlg.width() <= PROMPT_MAX_WIDTH <= 910     # ~2/3 of a 1366 px screen
    assert "…" in dlg.name_label.text()               # the name elides, middle, .mpt tail kept
    assert dlg.name_label.text().endswith(".mpt")
    assert dlg.name_label.toolTip() == name           # full name in the tooltip
    assert len(dlg.rows) == 40
    assert "+ 36 more" in dlg.expander.text()
    xtra_row = next(r for r in dlg.rows if r.toolTip().startswith("XTRA00"))
    assert "XXXX" in xtra_row.toolTip()               # the 100-char display name is in the tooltip
    assert len(xtra_row.toolTip()) > 100
    dlg.expander.click()
    app.processEvents()
    assert dlg.height() <= 720                        # expanded, but capped, not unbounded
    dlg.close()
