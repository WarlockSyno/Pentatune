"""Protect the user's tune (issue #16): no silent overwrite, no lost edits, atomic writes, no 10x paste.

Fixture-free: every tune here is a tiny synthetic `.mpt` built in code. The GUI checks need PySide6 only.
"""
import json
import math
import os
from pathlib import Path

import pytest

from tsmec.cal import binimage, editstate, history, knowngood, locks, tablenotes, tabletools
from tsmec.cal.parser import CalFile

TUNE = (";mptitle Synthetic test tune\n"
        ";mpbar 3.0\n"
        "FOO_label:\n"
        ";mpgrp Test\n"
        ";mptblcname FOO\n"
        ";mptbllname Foo\n"
        ";mptbltype 3\n"
        ";mpyaxis Foo 0 255 raw\n"
        " .byte 10\n"
        "BAR_label:\n"
        ";mpgrp Test\n"
        ";mptblcname BAR\n"
        ";mptbllname Bar\n"
        ";mptbltype 3\n"
        ";mpyaxis Bar 0 255 raw\n"
        " .byte 20\n")


def make_tune(folder: Path, name: str = "t.mpt") -> Path:
    p = folder / name
    p.write_bytes(TUNE.encode("latin-1"))
    return p


# ---------------------------------------------------------------- S1: Open BIN path
def test_derived_tune_path_never_equals_the_template(tmp_path):
    tmpl = make_tune(tmp_path, "mycar.mpt")
    got = binimage.derive_tune_path(tmpl, tmp_path / "mycar.bin")
    assert got != tmpl and not got.exists()
    assert got.name == "mycar-from-bin.mpt" and got.parent == tmp_path


def test_derived_tune_path_skips_existing_files(tmp_path):
    tmpl = make_tune(tmp_path, "other.mpt")
    make_tune(tmp_path, "mycar.mpt")
    got = binimage.derive_tune_path(tmpl, tmp_path / "mycar.bin")
    assert not got.exists() and got.name == "mycar-from-bin.mpt"
    make_tune(tmp_path, "mycar-from-bin.mpt")
    again = binimage.derive_tune_path(tmpl, tmp_path / "mycar.bin")
    assert not again.exists() and again.name == "mycar-from-bin-2.mpt"


def test_derived_tune_path_keeps_the_plain_name_when_free(tmp_path):
    tmpl = make_tune(tmp_path, "base.mpt")
    assert binimage.derive_tune_path(tmpl, tmp_path / "new.bin").name == "new.mpt"


@pytest.mark.needs_fixtures("car_3bar.mpt")
def test_open_bin_with_shared_base_name_does_not_point_at_the_template(tmp_path):
    from conftest import FIX
    tmpl, img = tmp_path / "mycar.mpt", tmp_path / "mycar.bin"
    tmpl.write_bytes((FIX / "car_3bar.mpt").read_bytes())
    img.write_bytes((FIX / "car_3bar.bin").read_bytes())
    cal, _ = binimage.load(tmpl, img)
    assert cal.path != tmpl and cal.path.name == "mycar-from-bin.mpt"


# ---------------------------------------------------------------- S2: snapshot the on-disk bytes first
def test_snapshot_of_disk_bytes_kept_before_the_first_overwrite(tmp_path):
    p = make_tune(tmp_path)
    original = p.read_bytes()
    cal = CalFile.load(p)
    cal.set_raw(cal.by_name["FOO"], 0, 99)
    snap = history.save_disk(p, "before save")
    assert snap is not None and snap.path.read_bytes() == original
    assert history.save_disk(p) is None          # same bytes as the newest snapshot: no duplicate
    cal.save()
    history.save(cal)
    datas = [s.path.read_bytes() for s in history.snapshots(p)]
    assert original in datas and cal.text().encode("latin-1") in datas


def test_save_disk_without_a_file_is_a_no_op(tmp_path):
    assert history.save_disk(tmp_path / "missing.mpt") is None


# ---------------------------------------------------------------- S9: junk is not a tune
@pytest.mark.parametrize("data", [b"", b"\x00\x01\xfe\xff" * 64, b"hello world\nthis is not a tune\n"])
def test_load_refuses_files_with_no_tables(tmp_path, data):
    p = tmp_path / "junk.mpt"
    p.write_bytes(data)
    with pytest.raises(ValueError, match="Open BIN"):
        CalFile.load(p)


def test_load_still_round_trips_a_synthetic_tune(tmp_path):
    p = make_tune(tmp_path)
    cal = CalFile.load(p)
    assert len(cal.tables) == 2 and cal.text().encode("latin-1") == p.read_bytes()


# ---------------------------------------------------------------- S4: number parsing
@pytest.mark.parametrize("text,want", [
    ("1,5", 1.5), ("2,25", 2.25), ("-0,5", -0.5), ("1.5", 1.5), ("12", 12.0), ("1,234,567", 1234567.0),
    ("1.234,5", 1234.5), ("1,234.5", 1234.5), (" 3 ", 3.0)])
def test_parse_number_accepts(text, want):
    assert tabletools.parse_number(text) == want


@pytest.mark.parametrize("text", ["1,234", "1,5,5", "1,2345", "1,,5", "inf", "nan", "-inf", "1e999", "1.2.3,4"])
def test_parse_number_refuses_ambiguous_or_non_finite(text):
    with pytest.raises(ValueError):
        tabletools.parse_number(text)


def test_parse_number_refusal_has_a_message():
    with pytest.raises(tabletools.NumberRefused, match="1,234"):
        tabletools.parse_number("1,234")


def test_clipboard_comma_decimals_are_not_ten_times_too_big():
    assert tabletools.parse_clipboard("1,5\t2,5").values == [1.5, 2.5]
    assert tabletools.parse_clipboard("1.5\t2.5\n3\t4").values == [1.5, 2.5, 3, 4]


def test_clipboard_refuses_ambiguous_and_non_finite_cells():
    with pytest.raises(tabletools.NumberRefused):
        tabletools.parse_clipboard("1,234\t2")
    with pytest.raises(tabletools.NumberRefused):
        tabletools.parse_clipboard("1\t2\nnan\t4")


def test_num_never_returns_a_non_finite_value():
    for s in ("inf", "nan", "-Infinity"):
        try:
            v = tabletools._num(s)
        except ValueError:
            continue
        assert v is None or math.isfinite(v)


def test_cell_maths_understands_a_decimal_comma():
    assert tabletools.parse_op("*1,05") == ("mul", 1.05)


# ---------------------------------------------------------------- S10: atomic writes
def test_atomic_write_replaces_and_leaves_no_temp_files(tmp_path):
    from tsmec.fsutil import atomic_write
    p = tmp_path / "f.bin"
    atomic_write(p, b"one")
    atomic_write(p, b"two\r\n\xe9")
    assert p.read_bytes() == b"two\r\n\xe9"
    atomic_write(p, "text \u00e9", encoding="utf-8")
    assert p.read_bytes() == "text \u00e9".encode()
    assert [x.name for x in tmp_path.iterdir()] == ["f.bin"]


def test_atomic_write_flushes_and_fsyncs_before_replacing(tmp_path, monkeypatch):
    from tsmec.fsutil import atomic_write
    order = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (order.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))[1])
    atomic_write(tmp_path / "x", b"data")
    assert order[:2] == ["fsync", "replace"]          # file first, then the folder fsync (POSIX)
    assert order[2:] == (["fsync"] if os.name == "posix" else [])


def test_failed_write_keeps_the_old_file_and_cleans_up(tmp_path, monkeypatch):
    from tsmec.fsutil import atomic_write
    p = tmp_path / "keep.mpt"
    p.write_bytes(b"precious")

    def boom(a, b):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write(p, b"half")
    assert p.read_bytes() == b"precious" and [x.name for x in tmp_path.iterdir()] == ["keep.mpt"]


def test_atomic_write_creates_the_file_with_normal_permissions(tmp_path):
    from tsmec.fsutil import atomic_write
    p = tmp_path / "perm.txt"
    plain = tmp_path / "plain.txt"
    plain.write_bytes(b"")
    atomic_write(p, b"x")
    assert (p.stat().st_mode & 0o777) == (plain.stat().st_mode & 0o777) or os.name == "nt"


def _spy_replace(monkeypatch):
    seen = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (seen.append(Path(b).name), real(a, b))[1])
    return seen


def test_tune_save_is_atomic_and_byte_exact(tmp_path, monkeypatch):
    p = make_tune(tmp_path)
    cal = CalFile.load(p)
    seen = _spy_replace(monkeypatch)
    cal.save()
    assert seen == ["t.mpt"] and p.read_bytes() == TUNE.encode("latin-1")
    crlf = tmp_path / "crlf.mpt"
    crlf.write_bytes(TUNE.replace("\n", "\r\n").encode("latin-1"))
    c2 = CalFile.load(crlf)
    c2.save(tmp_path / "copy.mpt")
    assert (tmp_path / "copy.mpt").read_bytes() == crlf.read_bytes()


def test_a_failed_tune_save_leaves_the_original(tmp_path, monkeypatch):
    p = make_tune(tmp_path)
    cal = CalFile.load(p)
    cal.set_raw(cal.by_name["FOO"], 0, 77)

    def boom(a, b):
        raise OSError("no space")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        cal.save()
    assert p.read_bytes() == TUNE.encode("latin-1")


def test_side_files_and_history_use_atomic_replace(tmp_path, monkeypatch):
    p = make_tune(tmp_path)
    cal = CalFile.load(p)
    seen = _spy_replace(monkeypatch)
    history.save(cal, "n")
    assert "index.json" in seen and any(n.endswith(".mpt") and n != "t.mpt" for n in seen)
    seen.clear()
    knowngood.mark(cal, "ok")
    assert sorted(seen) == ["t.mpt.knowngood.json", "t.mpt.knowngood.mpt"]
    seen.clear()
    locks.toggle(cal, "FOO", [0])
    locks.save(cal)
    assert set(seen) == {locks.path_for(p).name}
    seen.clear()
    tablenotes.save(p, {"FOO": "a note"})
    assert seen == [tablenotes.path_for(p).name]
    seen.clear()
    editstate.record_bin(cal, {"FOO": [10]}, "built")
    assert seen == [editstate.lastbin_path(p).name]


def test_a_corrupt_history_index_is_kept_not_silently_dropped(tmp_path):
    p = make_tune(tmp_path)
    cal = CalFile.load(p)
    history.save(cal, "first")
    idx = history.folder(p) / "index.json"
    idx.write_text("{ not json", encoding="utf-8")
    cal.set_raw(cal.by_name["FOO"], 0, 5)
    history.save(cal, "second")
    assert (history.folder(p) / "index.json.bad").read_text(encoding="utf-8") == "{ not json"
    assert isinstance(json.loads(idx.read_text(encoding="utf-8")), dict)
    assert len(history.snapshots(p)) == 2


def test_a_second_corrupt_index_does_not_overwrite_the_first_bad_copy(tmp_path):
    p = make_tune(tmp_path)
    cal = CalFile.load(p)
    history.save(cal, "first")
    idx = history.folder(p) / "index.json"
    idx.write_text("{ first", encoding="utf-8")
    cal.set_raw(cal.by_name["FOO"], 0, 5)
    history.save(cal, "second")
    idx.write_text("{ second", encoding="utf-8")
    cal.set_raw(cal.by_name["FOO"], 0, 6)
    history.save(cal, "third")
    kept = sorted((history.folder(p)).glob("index.json.bad*"))
    assert sorted(f.read_text(encoding="utf-8") for f in kept) == ["{ first", "{ second"]


def test_text_cells_with_a_comma_are_labels_not_refused_numbers():
    assert tabletools._num("Load, kPa") is None
    assert tabletools._num("Idle, warm") is None
    clip = tabletools.parse_clipboard("Load, kPa\tRPM\nIdle, warm\t5\n")
    assert clip.col_labels == ["RPM"] and clip.row_labels == ["Idle, warm"] and clip.rows == [[5.0]]
    for bad in ("1,234", "inf", "nan", "-inf"):
        with pytest.raises(tabletools.NumberRefused):
            tabletools._num(bad)


# ---------------------------------------------------------------- GUI: S2, S3, S9 through the window
qt = pytest.importorskip("PySide6")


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


def _dirty(w):
    cal = w.tune.cal
    cal.set_raw(cal.by_name["FOO"], 0, 99)
    w.tune.dirty = True


def test_window_first_save_keeps_the_original_in_history(window, tmp_path):
    w, _ = window
    p = make_tune(tmp_path)
    w._load(str(p))
    _dirty(w)
    assert w.save() is True
    datas = [s.path.read_bytes() for s in history.snapshots(p)]
    assert TUNE.encode("latin-1") in datas and p.read_bytes() in datas and not w.tune.dirty


def test_save_returns_false_when_the_review_is_cancelled(window, tmp_path):
    w, _ = window
    p = make_tune(tmp_path)
    w._load(str(p))
    _dirty(w)
    w.review_before_save = lambda: False
    assert w.save() is False
    assert w.tune.dirty and p.read_bytes() == TUNE.encode("latin-1")


def test_save_reports_a_write_failure_instead_of_raising(window, tmp_path, monkeypatch, _no_modal_boxes):
    w, _ = window
    p = make_tune(tmp_path)
    w._load(str(p))
    _dirty(w)

    def boom(self, path=None):
        raise PermissionError("read-only folder")
    monkeypatch.setattr(CalFile, "save", boom)
    assert w.save() is False
    assert w.tune.dirty
    assert any("read-only folder" in str(m[1]) for m in _no_modal_boxes)


def _script_prompt(monkeypatch, actions, captures):
    """Drive the rich unsaved-changes prompt (#55) without showing it: `actions` is the list of
    button clicks the stubbed exec() performs; every instance lands in `captures`."""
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


def test_maybe_save_and_close_keep_the_edits_when_the_save_fails(window, tmp_path, monkeypatch):
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtWidgets import QMessageBox
    w, _ = window
    p = make_tune(tmp_path)
    w._load(str(p))
    _dirty(w)
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: None))
    w.save = lambda: False
    captures: list = []
    _script_prompt(monkeypatch, ["save", "cancel", "cancel"], captures)  # the last one: closeEvent asks again
    assert w._maybe_save() is False
    assert captures and captures[0].error_label.isVisibleTo(captures[0])
    assert captures[0].save_as_btn.isVisibleTo(captures[0])   # the honest failure affordance
    ev = QCloseEvent()
    w.closeEvent(ev)
    assert not ev.isAccepted() and w.tune.dirty


def test_maybe_save_discard_and_clean_still_proceed(window, tmp_path, monkeypatch):
    w, _ = window
    w._load(str(make_tune(tmp_path)))
    captures: list = []
    assert w._maybe_save() is True          # clean: no prompt at all
    assert captures == []
    _dirty(w)
    _script_prompt(monkeypatch, ["discard"], captures)
    assert w._maybe_save() is True


def test_build_does_not_start_from_an_unsaved_tune(window, tmp_path, monkeypatch):
    import threading
    w, _ = window
    w._load(str(make_tune(tmp_path)))
    asm = tmp_path / "x.asm"
    asm.write_text("", encoding="latin-1")
    w.settings.setValue("asm", str(asm))
    w.preflight = lambda *a, **k: True
    _dirty(w)
    w.save = lambda: False
    started = []
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(1))
    w.build()
    assert not started


def test_junk_file_is_refused_and_not_remembered(window, tmp_path, _no_modal_boxes):
    w, _ = window
    junk = tmp_path / "junk.mpt"
    junk.write_bytes(b"\x00\x01\x02 not a tune")
    w.settings.setValue("last_cal", "")
    w._load(str(junk))
    assert w.tune.cal is None
    assert not w.settings.value("last_cal")
    assert any(m[0] == "critical" for m in _no_modal_boxes)


def test_a_stale_last_cal_is_cleared_when_it_will_not_load(window, tmp_path):
    w, _ = window
    junk = tmp_path / "junk.mpt"
    junk.write_bytes(b"")
    w.settings.setValue("last_cal", str(junk))
    w._load(str(junk))
    assert not w.settings.value("last_cal")


def test_typed_cell_value_accepts_a_decimal_comma_and_refuses_the_rest(window, tmp_path, _no_modal_boxes):
    from tsmec.app.widgets import TableEditor
    w, _ = window
    cal = CalFile.load(make_tune(tmp_path))
    ed = TableEditor(cal, cal.by_name["FOO"])
    assert ed._typed("1,5") == 1.5 and ed._typed("abc") is None and not _no_modal_boxes
    assert ed._typed("nan") is None and ed._typed("1,234") is None
    assert len([m for m in _no_modal_boxes if m[0] == "warning"]) == 2
