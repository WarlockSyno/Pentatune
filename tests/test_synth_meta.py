"""Timing lookup, model code and revision / group notes on the synthetic tune (tests/synth.py). Runs without the
private fixtures; tests/test_parity.py has them on the car's tune, plus the timing grids, the O2 ramp grid and
the BIN import round trip, which need the real firmware tables or the car's BIN.
Expectations are computed by hand from the values in synth.py."""
import synth

from tsmec.cal import curves, meta, timing
from tsmec.cal.parser import CalFile


def test_lookup_hits_every_point_and_interpolates_between(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["WSGRPM"]                                    # raw y 60, 120, 180, 170 at x 20, 60, 100, 140
    for x, y in curves.points(t):
        assert timing.lookup(t, x) == y
    assert timing.lookup(t, 0) == 60 and timing.lookup(t, 255) == 170          # clamped to the end points
    # x = 40 is half way from (20, 60) to (60, 120): slope 60 * 256 / 40 = 384 = 0x0180; 20 * 1.5 = 30; 60 + 30
    assert timing.lookup(t, 40) == 90
    # x = 27: 60 + 7 * 1.5 = 70.5, rounded half up by the ECU's lookup (bit 7 of the low product) to 71
    assert timing.lookup(t, 27) == 71
    # falling segment (100, 180) -> (140, 170): slope -10 * 256 / 40 = -64; at x = 120 the line is at 175
    assert timing.lookup(t, 120) == 175


def test_model_code(synth_lf):
    cal = CalFile.load(synth_lf)
    assert meta.model_code(cal) == (0x05, 0x01)
    assert meta.describe_model(cal) == "2005 Synth, 3.0 Synth Auto"
    meta.set_model_code(cal, year=0x04, engine=0x02)
    assert cal.by_name["MDLCDE"].data[0].value == 0x0402
    assert meta.describe_model(cal) == "2004 Synth, 3.0 Synth Manual"
    meta.set_model_code(cal, year=0x09)
    assert meta.describe_model(cal) == "unknown year 09, 3.0 Synth Manual"
    assert len(cal.undo_stack) == 2


def test_revision_notes_edit_keeps_data_lines(synth_mpt):
    cal = CalFile.load(synth_mpt)
    before = cal.text()
    notes = meta.revision_notes(cal)
    assert notes == "Synthetic calibration for the test suite.\nInvented numbers; not a real tune."
    meta.set_revision_notes(cal, notes + "\n10/08/2026 - edited by a test\nsecond line")
    assert meta.revision_notes(cal).endswith("second line")
    # the data after the notes moved two lines down and still writes in the right place
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, 0x55)
    assert "0x55" in cal.lines[t.data[0].line]
    cal.undo()
    cal.undo()
    assert cal.text() == before


def test_group_descriptions(tmp_path):
    text = synth.synth_text(synth.LF).replace(
        ";mprevisionend\n", ";mprevisionend\n;mpgroupstart \\Synthetic\\Tables\\\n;Invented group note,\n;second line.\n;mpgroupend\n", 1)
    p = tmp_path / "g.mpt"
    p.write_bytes(text.encode("latin-1"))
    g = meta.group_descriptions(CalFile.load(p))
    assert g == {"\\Synthetic\\Tables\\": "Invented group note, second line."}
    assert meta.group_descriptions(CalFile.load(synth.write_synth_mpt(tmp_path / "n.mpt"))) == {}
