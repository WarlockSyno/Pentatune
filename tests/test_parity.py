"""MP Tuner parity: timing views, ramp grids, model code, notes, BIN import."""
import pytest

from conftest import FIX
from tsmec.build import checksum
from tsmec.cal import binimage, curves, meta, ramp, timing
from tsmec.cal.parser import CalFile


@pytest.fixture
def cal():
    return CalFile.load(FIX / "car_3bar.mpt")


@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_meta.py::test_lookup_hits_every_point_and_interpolates_between")
def test_lookup_hits_every_point(cal):
    for name in ("GOVNER", "HOTMAP", "WOTMAP", "MAPMUL", "RPMLMT"):
        t = cal.by_name[name]
        for x, y in curves.points(t):
            assert timing.lookup(t, x) == y, name


@pytest.mark.needs_fixtures("car_3bar.mpt")
def test_total_timing_grid(cal):
    g = timing.grid(cal, cal.by_name["FTTIME"])
    assert (len(g.map_psi), len(g.rpm)) == (0x2D, 0x11)
    spk = timing.lookup(cal.by_name["SPKLMT"], 0) / 2
    assert all(0 <= v <= spk for row in g.deg for v in row)
    # more boost never adds timing at a given rpm on this tune
    for c in range(len(g.rpm)):
        col = [row[c] for row in g.deg]
        assert col == sorted(col, reverse=True)
    # vacuum, high rpm: GOVNER + positive MAP advance, capped by RPMLMT
    hi = g.deg[0][-1]
    gov = timing.lookup(cal.by_name["GOVNER"], 0xFA) / 2
    assert hi > gov


@pytest.mark.needs_fixtures("car_3bar.mpt")
def test_part_throttle_never_above_full(cal):
    pt, ft = timing.grid(cal, cal.by_name["PTTIME"]), timing.grid(cal, cal.by_name["FTTIME"])
    for r in range(len(pt.map_psi)):
        for c in range(len(pt.rpm)):
            assert pt.deg[r][c] <= ft.deg[r][c]


@pytest.mark.needs_fixtures("car_3bar.mpt")
def test_ramp_grid_read_edit_undo(cal):
    t = cal.by_name["PRIRMP"]
    assert ramp.is_ramp(t)
    assert ramp.boundaries(t) == (0x29, 0x3F, 0x22, 0x3F)
    assert ramp.cell(t, "ramp", 4) == (0x21, 0x21)
    assert ramp.cell(t, "limit", 9) == (0x0C, 0x0C)
    assert ramp.cell_label(t, 9) == "Idle"
    before = cal.text()
    ramp.set_cell(cal, t, "ramp", 4, 0x30, 0x20)
    assert t.data[6].value == 0x3020
    ramp.set_boundaries(cal, t, 0x20, 0x40, 0x22, 0x3F)
    cal.undo()
    cal.undo()
    assert cal.text() == before


@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_meta.py::test_model_code")
def test_model_code(cal):
    assert meta.model_code(cal) == (0x99, 0x01)
    assert meta.describe_model(cal) == "1989, 2.5 T1"
    meta.set_model_code(cal, year=0x01, engine=0x11)
    assert cal.by_name["MDLCDE"].data[0].value == 0x0111
    assert meta.describe_model(cal) == "1991, 2.5 Turbo"


@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_meta.py::test_revision_notes_edit_keeps_data_lines")
def test_revision_notes_edit_keeps_data_lines(cal):
    before = cal.text()
    notes = meta.revision_notes(cal)
    assert "Launch Control" in notes
    meta.set_revision_notes(cal, notes + "\n10/08/2026 - converted with the suite\nsecond line")
    assert meta.revision_notes(cal).endswith("second line")
    # data after the notes moved two lines down and still writes in the right place
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, 0x55)
    assert "0x55" in cal.lines[t.data[0].line]
    cal.undo()
    cal.undo()
    assert cal.text() == before


@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_meta.py::test_group_descriptions")
def test_group_descriptions(cal):
    g = meta.group_descriptions(cal)
    assert g["1_-_Fuel\\E_-_O2_Controller\\"].startswith("O2 Controller")


def test_bin_with_template_round_trips(car_mpt, tmp_path):
    cal, notes = binimage.load(car_mpt, FIX / "car_3bar.bin")
    assert "Checksum OK" in notes
    assert cal.text() == car_mpt.read_bytes().decode("latin-1")
    assert binimage.cal_bytes(cal) == (FIX / "car_3bar.bin").read_bytes()[:len(binimage.cal_bytes(cal))]


def test_bin_values_land_in_the_right_tables(car_mpt, tmp_path):
    tmpl = CalFile.load(car_mpt)
    img = bytearray((FIX / "car_3bar.bin").read_bytes())
    t = tmpl.by_name["MPSHFT"]
    off = sum(d.size for u in tmpl.tables for d in u.data if d.line < t.data[0].line)
    img[off] = (img[off] + 3) & 0xFF
    chk = int(tmpl.by_name["CHKFIX"].tags["mptbladdr"], 16) if "CHKFIX" in tmpl.by_name else None
    if chk:
        img = bytearray(checksum.fix(bytes(img), chk))
    p = tmp_path / "edited.bin"
    p.write_bytes(bytes(img))
    cal, notes = binimage.load(car_mpt, p)
    assert cal.by_name["MPSHFT"].data[0].value == (t.data[0].value + 3) & 0xFF
    assert "2 table(s) differ from the template" in notes  # MPSHFT and its checksum fix-up byte
    assert cal.path.name == "edited.mpt"


@pytest.mark.needs_fixtures("protect.tpl")
def test_bin_with_wrong_template_is_refused():
    with pytest.raises(ValueError, match="layout"):
        binimage.load(FIX / "protect.tpl", FIX / "car_3bar.bin")
