"""Ticket 02 (ECU-agnostic Phase 0): the display-scale corrections in cal/parser.py are T-SMEC v19
facts, traced in T-SMEC_v19.asm. `CalFile.load` resolves the platform from `;mpassmfile` and applies
only that platform's set - none for an unknown or undeclared one - so a same-named table on another
ECU is no longer silently re-scaled.

Runs without the private fixtures: the tunes here are built *from the parser's own rows* (one table per
row, tagged exactly the way MPTune tags it), so every row is exercised, not a sample. The last two tests
are the same check on the car's tune, with this file's synthetic twin standing in on CI.
"""
import ast
from pathlib import Path

import pytest
import synth

import conftest
from tsmec import platform as P
from tsmec.cal import parser
from tsmec.cal.parser import CalFile

SBEC_ASM = "T-SBEC_v3.asm"    # a real firmware family the suite has no profile for (yet)
OTHER_ASM = "t-other_v1.asm"  # claimed by the invented profile registered in `other_platform`
SRC_PKG = Path(P.__file__).parent

AXIS_TAG = {"x": "mpxaxis", "y": "mpyaxis"}


def _rows():
    """Every correction the v19 platform owns, as (kind, row) - read through the profile."""
    scale, ranges = P.TSMEC_V19.scale_fixes.entries()
    return [("scale", r) for r in scale] + [("range", r) for r in ranges]


def _tag(lo: float, hi: float, unit: str = "raw") -> str:
    return f"Tagged {lo!r} {hi!r} {unit}"


def _tables_tagged_as_the_corrections_expect() -> list[synth.T]:
    """One scalar per corrected table name, each axis tagged with the range its row says MPTune wrote.
    A scale row names only the tagged top (the bottom is 0); a range row names both ends."""
    axes: dict[str, dict[str, tuple[float, float]]] = {}
    for kind, row in _rows():
        cname, which, tagged = row[0], row[1], row[2]
        lo_hi = (0.0, tagged) if kind == "scale" else tagged
        mine = axes.setdefault(cname, {})
        assert which not in mine or mine[which] == lo_hi, f"{cname}: two rows tag its {which} axis differently"
        mine[which] = lo_hi
    return [synth.scalar(cname, 0, _tag(*a.get("y", (0.0, 255.0))),
                         **({"xaxis": _tag(*a["x"])} if "x" in a else {}))
            for cname, a in axes.items()]


def _load(tmp_path, assmfile: str | None, name: str = "x.mpt") -> CalFile:
    header = synth.HEADER if assmfile is None else {**synth.HEADER, P.ASSMFILE_TAG: assmfile}
    return CalFile.load(synth.write_synth_mpt(tmp_path / name, tables=_tables_tagged_as_the_corrections_expect(),
                                              header=header))


def _tagged(t, which):
    return parser._axis(t.tags[AXIS_TAG[which]])


def _assert_every_row_fired(cal: CalFile) -> int:
    """Each row's table was tagged the way the row expects (so it *could* fire) and now displays the real
    scale, with the row's reason on the table. The expectations come from the row, not from a run."""
    n = 0
    for kind, row in _rows():
        t = cal.by_name[row[0]]
        before, shown = _tagged(t, row[1]), (t.xaxis if row[1] == "x" else t.yaxis)
        if kind == "scale":
            cname, which, tagged, real, why, *named = row
            assert before.hi == tagged and shown.hi == real, (cname, which)
            if named:
                assert (shown.unit, shown.name) == tuple(named), cname
        else:
            cname, which, tagged, real, unit, name, why = row
            assert (before.lo, before.hi) == tagged, (cname, which)
            assert ((shown.lo, shown.hi), shown.unit, shown.name) == (real, unit, name), (cname, which)
        assert why in t.desc, f"{cname}: the row's reason is not on the table"
        n += 1
    return n


def _assert_no_row_fired(cal: CalFile) -> int:
    """Every table displays exactly what its tags say, and carries no correction's reason."""
    n = 0
    for kind, row in _rows():
        t = cal.by_name[row[0]]
        before, shown = _tagged(t, row[1]), (t.xaxis if row[1] == "x" else t.yaxis)
        assert (shown.lo, shown.hi, shown.unit, shown.name) == (before.lo, before.hi, before.unit, before.name), row[0]
        assert row[-1] not in t.desc, f"{row[0]}: another firmware's reason leaked onto it"
        n += 1
    return n


# ----------------------------------------------------------------------------- the gate

@pytest.mark.parametrize("assmfile", ["T-SMEC_v19.asm", "t-smec_v19.asm", "T-SMEC_v19_protect.asm",
                                      "C:\\MPTune\\Asm\\T-SMEC_v19.asm"])
def test_every_v19_correction_fires_on_a_tune_that_declares_v19(tmp_path, assmfile):
    cal = _load(tmp_path, assmfile)
    assert cal.platform is P.TSMEC_V19
    assert _assert_every_row_fired(cal) == len(P.TSMEC_V19.scale_fixes.entries()[0]) + len(
        P.TSMEC_V19.scale_fixes.entries()[1]) > 0


@pytest.mark.parametrize("assmfile", [SBEC_ASM, "T-SMEC_v20.asm", "something-else.asm"])
def test_a_firmware_with_no_profile_gets_no_corrections(tmp_path, assmfile):
    """The negative case from the ticket, over *every* v19 row, not a sample: same table names, same
    tagged ranges, different firmware - nothing is re-scaled."""
    cal = _load(tmp_path, assmfile)
    assert cal.platform is None
    assert _assert_no_row_fired(cal) == len(_rows())


def test_a_tune_that_declares_no_platform_gets_no_corrections(tmp_path):
    cal = _load(tmp_path, None)
    assert P.ASSMFILE_TAG not in cal.header and cal.platform is None
    assert _assert_no_row_fired(cal) == len(_rows())


def test_an_aispn_table_under_a_non_v19_platform_is_not_given_the_v19_fix(tmp_path):
    """The ticket's example, spelled out: AISPN is tagged 0-2048 and v19's firmware reads it at 8 rpm per
    count (-> 2040). Another ECU's AISPN is not v19's."""
    def aispn(assmfile):
        header = {**synth.HEADER, P.ASSMFILE_TAG: assmfile}
        p = synth.write_synth_mpt(tmp_path / f"{assmfile}.mpt", header=header, tables=[
            synth.scalar("AISPN", 125, "Idle_rpm 0 2048 rpm"), synth.scalar("IDLDEF", 125, "Idle_rpm 0 8160 rpm")])
        return CalFile.load(p)

    v19 = aispn("T-SMEC_v19.asm")
    assert v19.by_name["AISPN"].yaxis.hi == 2040.0 and v19.by_name["IDLDEF"].yaxis.hi == 2040.0
    other = aispn(SBEC_ASM)
    assert other.by_name["AISPN"].yaxis.hi == 2048.0 and other.by_name["IDLDEF"].yaxis.hi == 8160.0
    assert not other.by_name["AISPN"].desc.startswith("8 rpm per count")
    assert other.by_name["AISPN"].yaxis.to_eng(125) == pytest.approx(125 * 2048 / 255)   # the tag's own scale


@pytest.fixture
def other_platform():
    """A registered, non-v19 platform that owns one correction of its own."""
    rows = ([("AISPN", "y", 2048.0, 1536.0, "Invented: this ECU's AISPN is 6 rpm per count.")], [])
    plat = P.Platform(
        id="test-other", label="invented for a test",
        isa=P.Isa(P.IsaFamily.M68HC11, 16, 16, P.Endianness.BIG),
        scale_fixes=P.ScaleFixSet("test-other", "invented for a test", lambda: rows),
        rules=P.RuleVocabulary("test-other", "invented for a test", lambda: ()),
        transport=P.TransportCapabilities((), False, False, False, False),
        asm_patterns=(OTHER_ASM,),
    )
    P.register(plat)
    try:
        yield plat
    finally:
        P.unregister(plat.id)


def test_a_registered_platform_gets_its_own_corrections_and_not_v19_s(tmp_path, other_platform):
    tables = [synth.scalar("AISPN", 125, "Idle_rpm 0 2048 rpm"), synth.scalar("IDLDEF", 125, "Idle_rpm 0 8160 rpm")]
    p = synth.write_synth_mpt(tmp_path / "o.mpt", tables=tables, header={**synth.HEADER, P.ASSMFILE_TAG: OTHER_ASM})
    cal = CalFile.load(p)
    assert cal.platform is other_platform
    assert cal.by_name["AISPN"].yaxis.hi == 1536.0                      # its row
    assert cal.by_name["AISPN"].desc.startswith("Invented: this ECU's")
    assert cal.by_name["IDLDEF"].yaxis.hi == 8160.0                     # v19's row did not reach it


# ------------------------------------------------- the header is the source of truth, after load too

@pytest.mark.parametrize("which, expected_v19, expected_other", [("IDLDEF", 2040.0, 8160.0), ("AISPN", 2040.0, 2048.0)])
def test_editing_a_table_axis_tag_reapplies_the_platform_s_corrections(tmp_path, which, expected_v19, expected_other):
    """`set_tag` / undo re-derive a table from its tags; they must use the calibration's platform, not
    every row, and not none."""
    for assmfile, expected in (("T-SMEC_v19.asm", expected_v19), (SBEC_ASM, expected_other)):
        tagged = "Idle_rpm 0 8160 rpm" if which == "IDLDEF" else "Idle_rpm 0 2048 rpm"
        p = synth.write_synth_mpt(tmp_path / f"{which}-{assmfile}.mpt", header={**synth.HEADER, P.ASSMFILE_TAG: assmfile},
                                  tables=[synth.scalar(which, 125, tagged)])
        cal = CalFile.load(p)
        t = cal.by_name[which]
        cal.set_tag(t, "mpyaxis", tagged.replace(" rpm", " RPM"))     # a unit-only edit: the range is unchanged
        assert t.yaxis.unit == "RPM" and t.yaxis.hi == expected, assmfile


def test_changing_the_declared_platform_swaps_the_corrections_and_undo_brings_them_back(tmp_path):
    p = synth.write_synth_mpt(tmp_path / "s.mpt", header=synth.V19_HEADER,
                              tables=[synth.scalar("IDLDEF", 125, "Idle_rpm 0 8160 rpm"),
                                      synth.scalar("MAPLIM", 120, "MAP 0 29.4 psi")])
    cal = CalFile.load(p)
    idl = cal.by_name["IDLDEF"]
    kind = idl.kind
    assert cal.platform is P.TSMEC_V19 and idl.yaxis.hi == 2040.0

    cal.set_tag(None, P.ASSMFILE_TAG, SBEC_ASM)
    assert cal.platform is None
    assert idl.yaxis.hi == 8160.0 and not idl.desc.startswith("Shown at") and idl.kind == kind
    assert cal.by_name["MAPLIM"].yaxis.hi == 29.4                       # untouched tables stay untouched

    assert cal.undo() is not None
    assert cal.platform is P.TSMEC_V19 and idl.yaxis.hi == 2040.0 and idl.desc.startswith("Shown at 8 rpm per count")
    assert cal.text().encode("latin-1") == p.read_bytes()              # and the file is byte for byte as loaded


def test_a_header_edit_that_is_rolled_back_by_a_failed_transaction_restores_the_corrections(tmp_path):
    p = synth.write_synth_mpt(tmp_path / "t.mpt", header=synth.V19_HEADER,
                              tables=[synth.scalar("IDLDEF", 125, "Idle_rpm 0 8160 rpm")])
    cal = CalFile.load(p)
    with pytest.raises(RuntimeError):
        with cal.transaction("switch firmware, then fail"):
            cal.set_tag(None, P.ASSMFILE_TAG, SBEC_ASM)
            assert cal.by_name["IDLDEF"].yaxis.hi == 8160.0
            raise RuntimeError("boom")
    assert cal.platform is P.TSMEC_V19 and cal.by_name["IDLDEF"].yaxis.hi == 2040.0


# ------------------------------------------------------------------------- nothing bypasses the gate

def test_no_code_outside_the_platform_profile_reads_the_v19_rows():
    """The rows are reachable only through `Platform.scale_fixes`. A module that read them by name would
    be the old unconditional behaviour back, so this fails on any load of either list outside platform.py
    (their definition in cal/parser.py only appends to them, which is a store)."""
    names = {"SCALE_FIXES", "RANGE_FIXES"}
    hits = []
    for path in sorted(SRC_PKG.rglob("*.py")):
        if path == Path(P.__file__):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Name) and node.id in names and isinstance(node.ctx, ast.Load)) \
                    or (isinstance(node, ast.Attribute) and node.attr in names) \
                    or (isinstance(node, ast.ImportFrom) and any(a.name in names for a in node.names)):
                hits.append(f"{path.name}:{node.lineno}")
    assert hits == []


def test_a_platform_with_no_fixes_is_not_a_platform_with_every_fix():
    assert P.NO_SCALE_FIXES.entries() == ((), ())
    assert P.TSMEC_V19.scale_fixes.entries() != ((), ())


# -------------------------------------------------------------------------- the car's real tune

@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_scalefix_gate.py::test_every_v19_correction_fires_on_a_tune_that_declares_v19")
def test_the_car_s_tune_still_gets_every_v19_correction():
    """Regression for the gate: the owner's tune declares v19, and every row still fires on it - the
    tags it carries are the ones the rows were written against."""
    cal = CalFile.load(conftest.FIX / "car_3bar.mpt")
    assert cal.platform is P.TSMEC_V19
    assert _assert_every_row_fired(cal) == len(_rows())


@pytest.mark.needs_fixtures("protect.tpl")
@pytest.mark.synth_twin("test_synth_scalefix_gate.py::test_every_v19_correction_fires_on_a_tune_that_declares_v19")
def test_the_protect_template_is_corrected_as_v19_too():
    cal = CalFile.load(conftest.FIX / "protect.tpl")
    assert cal.platform is P.TSMEC_V19
    shown = cal.by_name["IDLDEF"]
    assert shown.yaxis.hi == 2040.0 and shown.desc.startswith("Shown at 8 rpm per count")
