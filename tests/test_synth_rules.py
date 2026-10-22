"""Safety rules and their one-click fixes on the synthetic tune (tests/synth.py).

Runs without the private fixtures. tests/test_rules.py has the same rules against the owner's real
tune and the protect template as an extra check.
"""
import synth

from tsmec.cal.parser import CalFile
from tsmec.checks.fixes import fix_for
from tsmec.checks.rules import ERROR, WARNING, run_all


def rules_hit(cal, severity=ERROR):
    return {f.rule for f in run_all(cal) if f.severity == severity}


def all_rules(cal):
    return {f.rule for f in run_all(cal)}


def test_default_tune_flags_exactly_the_planted_faults(synth_mpt):
    cal = CalFile.load(synth_mpt)
    assert rules_hit(cal) == synth.DEFAULT_FAULTS
    assert not all_rules(cal) & synth.DEFAULT_QUIET


def test_errors_sort_before_warnings(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["BAUDHI"], 0, 2)           # adds a warning
    sev = [f.severity for f in run_all(cal)]
    assert WARNING in sev and sev == sorted(sev, key=lambda s: s != ERROR)


def test_raising_overboost_clears_it(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.yaxis.to_raw(24.0))
    assert "overboost_below_target" not in rules_hit(cal)


def test_overboost_equal_to_target_is_still_flagged(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["MPSHFT"], 0, 180)         # 18.0 psi: the target itself
    assert "overboost_below_target" in rules_hit(cal)
    cal.set_raw(cal.by_name["MPSHFT"], 0, 181)
    assert "overboost_below_target" not in rules_hit(cal)


def test_overboost_cut_disabled_warns(synth_lf):
    cal = CalFile.load(synth_lf)
    assert "overboost_cut_disabled" not in all_rules(cal)
    cal.set_raw(cal.by_name["MPSHFT"], 0, 0xFF)
    f = [f for f in run_all(cal) if f.rule == "overboost_cut_disabled"]
    assert f and f[0].severity == WARNING and f[0].tables == ("MPSHFT",)
    assert "overboost_below_target" not in rules_hit(cal)      # $FF is "off", reported as a warning instead


def test_fixing_fan_clears_it(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["FANTMP2"]
    cal.set_raw(t, 0, cal.raw("FANTMP1") - 3)
    assert "fan_hysteresis" not in rules_hit(cal)


def test_a_missing_table_skips_its_rule(tmp_path):
    tables = [t for t in synth.default_tables() if t.cname not in ("FANTMP1", "MPSHFT", "STGRON")]
    cal = CalFile.load(synth.write_synth_mpt(tmp_path / "x.mpt", tables=tables))
    assert not rules_hit(cal) & {"fan_hysteresis", "overboost_below_target", "launch_resume_below_cut"}


def test_launch_resume_at_or_above_cut_is_flagged(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["STGRON"], 0, cal.raw("STGROF"))
    assert "launch_resume_below_cut" in rules_hit(cal)


def test_changed_baud_is_flagged(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["BAUDHI"], 0, 0x02)
    f = [f for f in run_all(cal) if f.rule == "logger_baud_unchanged"]
    assert [x.tables for x in f] == [("BAUDHI",)] and f[0].severity == WARNING


def test_lean_limit_too_rich_or_too_lean_is_flagged(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["LNPAFR"]
    for afr in (11.0, 16.0):
        cal.set_raw(t, 0, t.yaxis.to_raw(afr))
        assert "lean_protect_sane" in all_rules(cal), afr
    cal.set_raw(t, 0, t.yaxis.to_raw(12.5))
    assert "lean_protect_sane" not in all_rules(cal)


def test_rotational_idle_with_egr_installed_is_flagged(synth_lf):
    cal = CalFile.load(synth_lf)
    assert "features_need_egr_off" not in all_rules(cal)
    cfg = cal.by_name["CONFIG"]
    cal.set_raw(cfg, 0, 1 << cfg.choices.index("EGR_Installed"))
    f = next(f for f in run_all(cal) if f.rule == "features_need_egr_off")
    assert f.severity == ERROR and f.tables == ("CONFIG", "OPTN1")


def test_hand_edited_slope_warns(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["WSGRPM"], 1 + 4 + 3, 0x00)
    f = [f for f in run_all(cal) if f.rule == "curve_slopes_consistent"]
    assert len(f) == 1 and f[0].severity == WARNING and f[0].table == "WSGRPM"
    assert "after point 2" in f[0].message


# ---------- one-click fixes ----------
def _key(f):
    return (f.rule, f.table, f.message)


def _apply_and_undo(cal, finding):
    fix = fix_for(cal, finding)
    assert fix is not None, finding
    before = {_key(f) for f in run_all(cal)}
    text = cal.text()
    depth = len(cal.undo_stack)
    fix.apply(cal)
    assert len(cal.undo_stack) == depth + 1            # one undo step
    after = {_key(f) for f in run_all(cal)}
    assert not [k for k in after if k[:2] == (finding.rule, finding.table)], fix.label
    assert after <= before                             # fixed something, broke nothing
    cal.undo()
    assert cal.text() == text and {_key(f) for f in run_all(cal)} == before
    return fix


def test_findings_name_their_table(synth_lf):
    cal = CalFile.load(synth_lf)
    for f in run_all(cal):
        assert f.table and f.table in f.tables
    assert {f.table for f in run_all(cal) if f.rule == "fan_hysteresis"} == {"FANTMP2"}


def test_fix_every_offered_finding(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["WSGRPM"], 1 + 4 + 3, 0x00)            # plant a slope fault too
    fixed = set()
    for f in run_all(cal):
        if fix_for(cal, f):
            _apply_and_undo(cal, f)
            fixed.add(f.rule)
    assert fixed == {"fan_hysteresis", "curve_slopes_consistent"}


def test_fan_fix_label_and_margin(synth_lf):
    cal = CalFile.load(synth_lf)
    f = next(f for f in run_all(cal) if f.rule == "fan_hysteresis")
    fix = fix_for(cal, f)
    assert fix.label == "Set fan off to 105°F (5° below on)"        # on = 110 F, 1 F per count, margin 5
    fix.apply(cal)
    assert cal.value("FANTMP1") - cal.value("FANTMP2") == 5


def test_no_fix_for_overboost(synth_lf):
    cal = CalFile.load(synth_lf)
    f = next(f for f in run_all(cal) if f.rule == "overboost_below_target")
    assert fix_for(cal, f) is None


def test_launch_fix(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["STGRON"], 0, cal.raw("STGROF") + 2)
    fix = _apply_and_undo(cal, next(f for f in run_all(cal) if f.rule == "launch_resume_below_cut"))
    fix.apply(cal)
    assert cal.value("STGROF") - cal.value("STGRON") >= 250      # LAUNCH_MARGIN_RPM


def test_baud_fix(synth_lf):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["BAUDHI"], 0, 0x02)
    fix = _apply_and_undo(cal, next(f for f in run_all(cal) if f.rule == "logger_baud_unchanged"))
    fix.apply(cal)
    assert cal.raw("BAUDHI") == 0x01


def test_lean_and_egr_fixes(synth_lf):
    cal = CalFile.load(synth_lf)
    t = cal.by_name["LNPAFR"]
    for afr in (11.0, 16.0):
        cal.set_raw(t, 0, t.yaxis.to_raw(afr))
        _apply_and_undo(cal, next(f for f in run_all(cal) if f.rule == "lean_protect_sane"))
    cfg = cal.by_name["CONFIG"]
    cal.set_raw(cfg, 0, 1 << cfg.choices.index("EGR_Installed"))
    fix = _apply_and_undo(cal, next(f for f in run_all(cal) if f.rule == "features_need_egr_off"))
    fix.apply(cal)
    assert cal.raw("CONFIG") == 0
