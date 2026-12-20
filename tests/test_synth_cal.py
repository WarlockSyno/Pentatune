"""Parser round-trip, edits and undo on the synthetic tune (tests/synth.py).

These run without the private fixtures, so CI covers them. tests/test_cal.py holds the same checks
against the owner's real tune as an extra. Expected numbers are worked out by hand from the values
written in synth.py, not read back from the library.
"""
import re

import pytest
import synth

from tsmec.cal import curves
from tsmec.cal.model import Kind
from tsmec.cal.parser import CalFile


def test_round_trip_is_byte_exact(synth_mpt):
    cal = CalFile.load(synth_mpt)
    assert cal.text().encode("latin-1") == synth_mpt.read_bytes()


def test_newline_style_is_kept_on_save(synth_mpt, tmp_path):
    raw = synth_mpt.read_bytes()
    out = tmp_path / "out.mpt"
    CalFile.load(synth_mpt).save(out)
    assert out.read_bytes() == raw
    assert (b"\r\n" in raw) == (b"\r\n" in out.read_bytes())


def test_every_tagged_table_is_found(synth_mpt):
    text = synth_mpt.read_text(encoding="latin-1")
    cal = CalFile.load(synth_mpt)
    assert len(cal.tables) == len(re.findall(r"(?m)^\s*;mptblcname", text)) == len(synth.default_tables())


def test_known_values_and_kinds(synth_mpt):
    cal = CalFile.load(synth_mpt)
    assert cal.map_bar == 2.0
    assert round(cal.value("MPSHFT"), 1) == 13.7       # raw 137 on a 0..25.5 psi axis
    assert round(cal.value("STGROF")) == 3200           # raw 100 on 0..8160 rpm
    assert round(cal.value("FANTMP1")) == 110           # raw 150 on -40..215 F
    kinds = {t.cname: t.kind for t in cal.tables}
    assert kinds["MPSHFT"] == kinds["LOWBST"] == Kind.SCALAR
    assert kinds["WSGRPM"] == Kind.CURVE and kinds["MAPTBL"] == Kind.WCURVE
    assert kinds["OPTN1"] == Kind.BITFIELD and kinds["SPKFRC"] == Kind.CHOICE and kinds["MAPGRD"] == Kind.ARRAY and kinds["MDLCDE"] == Kind.WORD
    assert cal.by_name["SPKFRC"].choice_options() == [("Off", 0), ("On", 1), ("Auto", 2)]


@pytest.mark.parametrize("newline", [synth.CRLF, synth.LF], ids=["crlf", "lf"])
def test_scale_fix_overrides_the_tagged_axis(tmp_path, newline):
    # corrections belong to a platform (ticket 02): this tune has to say it is a v19 one
    p = synth.write_synth_mpt(tmp_path / "v19.mpt", newline, header=synth.V19_HEADER)
    t = CalFile.load(p).by_name["IDLDEF"]
    assert t.tags["mpyaxis"] == "Idle_rpm 0 8160 rpm"      # the tag as written is left alone
    assert t.yaxis.hi == 2040.0                             # the display scale is corrected
    assert t.desc.startswith("Shown at 8 rpm per count")
    assert t.yaxis.to_eng(125) == pytest.approx(1000.0)     # 125 counts * 8 rpm


def test_scale_fix_needs_the_matching_tagged_range(tmp_path):
    """A SCALE_FIXES entry only applies when the tag still says the old range."""
    other = [t for t in synth.default_tables() if t.cname != "IDLDEF"]
    other.append(synth.scalar("IDLDEF", 125, "Idle_rpm 0 2040 rpm"))
    p = synth.write_synth_mpt(tmp_path / "x.mpt", tables=other, header=synth.V19_HEADER)
    t = CalFile.load(p).by_name["IDLDEF"]
    assert t.yaxis.hi == 2040.0 and not t.desc.startswith("Shown at")


def test_a_file_without_tables_is_rejected(tmp_path):
    p = tmp_path / "plain.asm"
    p.write_text("label:\n\t.byte 1\n")
    with pytest.raises(ValueError, match="isn't a calibration"):
        CalFile.load(p)


def test_edit_changes_only_that_token(synth_mpt):
    cal = CalFile.load(synth_mpt)
    before = cal.lines[:]
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.yaxis.to_raw(24.0))             # 24.0 psi = raw 240
    cal.save()
    after = CalFile.load(synth_mpt)
    assert after.raw("MPSHFT") == 240 and round(after.value("MPSHFT"), 1) == 24.0
    assert [i for i, (a, b) in enumerate(zip(before, after.lines)) if a != b] == [t.data[0].line]
    assert len(after.lines) == len(before)
    assert after.lines[t.data[0].line].startswith("\t.byte 0xF0\t")   # width and spacing kept


def test_set_raw_rejects_values_that_do_not_fit(synth_mpt):
    cal = CalFile.load(synth_mpt)
    with pytest.raises(ValueError):
        cal.set_raw(cal.by_name["MPSHFT"], 0, 256)
    with pytest.raises(ValueError):
        cal.set_raw(cal.by_name["MAPTBL"], 1, 0x10000)
    assert cal.undo_stack == []


def test_word_edit_keeps_word_width(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["MAPTBL"]
    cal.set_raw(t, 1, 0x0ABC)
    assert cal.lines[t.data[1].line].startswith("\t.word 0x0ABC\t")


def test_undo_and_redo_restore_the_text(synth_mpt):
    cal = CalFile.load(synth_mpt)
    original = cal.text()
    with cal.edit("two cells"):
        cal.set_raw(cal.by_name["MPSHFT"], 0, 200)
        cal.set_raw(cal.by_name["LOWBST"], 0, 90)
    edited = cal.text()
    assert edited != original and len(cal.undo_stack) == 1       # one step for the group
    assert cal.undo() == ["LOWBST", "MPSHFT"]
    assert cal.text() == original
    assert cal.redo() == ["LOWBST", "MPSHFT"]
    assert cal.text() == edited
    assert cal.undo() and cal.undo() is None and cal.text() == original


def test_a_new_edit_clears_redo(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["MPSHFT"], 0, 1)
    cal.undo()
    assert cal.redo_stack
    cal.set_raw(cal.by_name["MPSHFT"], 0, 2)
    assert cal.redo_stack == [] and cal.redo() is None


def test_setting_the_same_value_is_not_an_undo_step(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["MPSHFT"], 0, cal.raw("MPSHFT"))
    assert cal.undo_stack == []


def test_tag_edit_is_undoable_and_refreshes_the_axis(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["MPSHFT"]
    original = cal.text()
    cal.set_tag(t, "mpyaxis", "Overboost 0 51 psi")
    assert t.yaxis.hi == 51.0 and t.tags["mpyaxis"] == "Overboost 0 51 psi"
    cal.undo()
    assert cal.text() == original and t.yaxis.hi == 25.5


def test_header_tag_edit(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_tag(None, "mpbar", "3.0")
    assert cal.map_bar == 3.0 and ";mpbar 3.0" in cal.text()
    cal.undo()
    assert cal.map_bar == 2.0


# ---------- curves ----------
def test_stored_slopes_match_the_points(synth_lf):
    cal = CalFile.load(synth_lf)
    for name in ("WSGRPM", "MAPTBL", "WOTTBL"):
        assert curves.slope_mismatches(cal.by_name[name]) == [], name
    assert curves.points(cal.by_name["WSGRPM"]) == [(20, 60), (60, 120), (100, 180), (140, 170)]
    assert curves.stored_slopes(cal.by_name["WSGRPM"])[0] == synth.slope16((20, 60), (60, 120)) == 384


def test_a_hand_edited_slope_is_detected(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["WSGRPM"]
    cal.set_raw(t, 1 + 4 + 3, 0x00)        # second point's slope, low byte
    assert curves.slope_mismatches(t) == [1]


def test_curve_edit_rewrites_neighbour_slopes(synth_mpt):
    cal = CalFile.load(synth_mpt)
    t = cal.by_name["WSGRPM"]
    curves.set_point_y(cal, t, 1, 100)
    assert curves.points(t)[1] == (60, 100)
    assert curves.slope_mismatches(t) == []
    s = curves.stored_slopes(t)
    assert s[0] == synth.slope16((20, 60), (60, 100)) and s[1] == synth.slope16((60, 100), (100, 180))
    assert s[2] == synth.slope16((100, 180), (140, 170)) & 0xFFFF   # untouched, negative slope kept
    assert len(cal.undo_stack) == 1
    cal.undo()
    assert curves.points(t)[1] == (60, 120)


def test_word_curve_edit_rewrites_slopes(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["MAPTBL"]
    curves.set_point_y(cal, t, 1, 900)
    assert curves.points(t) == [(20, 400), (60, 900), (100, 1000)]
    assert curves.stored_slopes(t) == [synth.slope16((20, 400), (60, 900)), synth.slope16((60, 900), (100, 1000))]


def test_locked_point_does_not_move(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["WSGRPM"]
    cal.locks = {"WSGRPM": {1}}
    curves.set_point_y(cal, t, 1, 100)
    assert curves.points(t)[1] == (60, 120) and cal.undo_stack == []
