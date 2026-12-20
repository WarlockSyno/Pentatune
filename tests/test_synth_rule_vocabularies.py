"""Ticket 04 (ECU-agnostic Phase 0): which rules run is the calibration's platform's business.

The synthetic tune stands in for a v19 calibration, so this file needs no fixtures. A
tune that DECLARES some other ECU in `;mpassmfile` must not be checked with the v19
vocabulary — not even when v19 table names are present, which is the whole point: the
engine's graceful skip-missing-table semantics would happily run v19's rules over
somebody else's tables and call the result a pass. The generic rules still run
everywhere, and a tune with no declaration at all keeps the v19 set it has always had.
"""
import synth
from tsmec import platform as P
from tsmec.cal.parser import CalFile
from tsmec.checks.rules import ERROR, GENERIC_RULES, RULES, run_all

FOREIGN = "daytona-vnt.asm"   # the T-SBEC file the spec measured; no profile registers it
SCOPED_NAMES = {getattr(fn, "__name__", repr(fn)) for fn in RULES}
GENERIC_NAMES = {getattr(fn, "__name__", repr(fn)) for fn in GENERIC_RULES}


def _load(tmp_path, name, **kw) -> CalFile:
    return CalFile.load(synth.write_synth_mpt(tmp_path / name, synth.LF, **kw))


def _errors(cal):
    return {f.rule for f in run_all(cal) if f.severity == ERROR}


def test_the_v19_vocabulary_is_the_scoped_registry_and_never_the_generic_rules():
    assert set(P.TSMEC_V19.rules.names()) == SCOPED_NAMES
    assert GENERIC_NAMES and SCOPED_NAMES
    assert GENERIC_NAMES.isdisjoint(P.TSMEC_V19.rules.names())
    assert "curve_slopes_consistent" in GENERIC_NAMES          # the one cal.tables rule today


def test_a_foreign_declaration_mutes_the_v19_rules_even_with_the_tables_present(tmp_path):
    # The default synthetic tables are full of v19 names and the tune plants v19 faults;
    # graceful-skip semantics would run the v19 rules and flag them. It must not.
    cal = _load(tmp_path, "foreign.mpt", header={**synth.HEADER, P.ASSMFILE_TAG: FOREIGN})
    control = _load(tmp_path, "plain.mpt")                     # same tables, no declaration
    assert synth.DEFAULT_FAULTS <= _errors(control)            # the faults are really there
    fired = {f.rule for f in run_all(cal)}                     # ...and must not fire here
    assert fired <= GENERIC_NAMES
    assert fired.isdisjoint(synth.DEFAULT_FAULTS)
    assert fired.isdisjoint(P.TSMEC_V19.rules.names())


def test_a_declared_foreign_platform_still_gets_the_generic_rules(tmp_path):
    # No v19 table name anywhere: one invented curve with a hand-zeroed stored slope. The
    # generic rule must still fire (the run is narrowed, not disabled), and no crash comes
    # out of a declaration the registry cannot resolve.
    curve = synth.byte_curve("MAPSWP", [(10, 50), (20, 80), (40, 120)])
    assert (curve.data[3][0], curve.data[4][0]) == (1, 1)      # the slope after point 1: two bytes
    curve.data[3] = curve.data[4] = (1, 0x00)                  # stored 0x0000, computed 768
    cal = _load(tmp_path, "foreign-curve.mpt",
                header={**synth.HEADER, P.ASSMFILE_TAG: FOREIGN}, tables=[curve])
    findings = run_all(cal)
    fired = {f.rule for f in findings}
    assert fired == {"curve_slopes_consistent"}
    assert fired.isdisjoint(P.TSMEC_V19.rules.names())
    f = findings[0]
    assert f.severity == "warning" and f.table == "MAPSWP" and "after point 1" in f.message


def test_an_untagged_tune_is_still_checked_as_the_v19_file_it_always_was(tmp_path):
    # Until ticket 05 makes the CLI resolve the header, a calibration without the
    # declaration keeps exactly the findings it has always had: the v19 set plus generic.
    plain = _load(tmp_path, "plain.mpt")
    tagged = _load(tmp_path, "tagged.mpt", header={**synth.HEADER, P.ASSMFILE_TAG: "t-smec_v19.asm"})
    assert synth.DEFAULT_FAULTS <= _errors(plain)
    assert {f.rule for f in run_all(plain)} == {f.rule for f in run_all(tagged)}
    # ...and the generic rules ride along on both, rather than instead: a hand-edited
    # slope warns on the v19-declared tune and on the untagged one alike.
    plain.set_raw(plain.by_name["WSGRPM"], 1 + 4 + 3, 0x00)
    tagged.set_raw(tagged.by_name["WSGRPM"], 1 + 4 + 3, 0x00)
    assert "curve_slopes_consistent" in {f.rule for f in run_all(plain)}
    assert "curve_slopes_consistent" in {f.rule for f in run_all(tagged)}
