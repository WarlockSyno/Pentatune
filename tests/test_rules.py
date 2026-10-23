import pytest

from tsmec.cal.parser import CalFile
from tsmec.checks.rules import ERROR, run_all


def rules_hit(cal):
    return {f.rule for f in run_all(cal) if f.severity == ERROR}


@pytest.mark.synth_twin("test_synth_rules.py::test_default_tune_flags_exactly_the_planted_faults")
def test_current_car_tune_flags_known_issues(car_mpt):
    hit = rules_hit(CalFile.load(car_mpt))
    assert "overboost_below_target" in hit
    assert "fan_hysteresis" in hit


@pytest.mark.synth_twin("test_synth_rules.py::test_raising_overboost_clears_it")
def test_raising_overboost_clears_it(car_mpt):
    cal = CalFile.load(car_mpt)
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.yaxis.to_raw(24.0))
    assert "overboost_below_target" not in rules_hit(cal)


@pytest.mark.synth_twin("test_synth_rules.py::test_fixing_fan_clears_it")
def test_fixing_fan_clears_it(car_mpt):
    cal = CalFile.load(car_mpt)
    for on, off in (("FANTMP1", "FANTMP2"), ("FANTMP3", "FANTMP4")):
        t = cal.by_name[off]
        cal.set_raw(t, 0, cal.by_name[on].data[0].value - 3)
    assert "fan_hysteresis" not in rules_hit(cal)


@pytest.mark.needs_fixtures("protect.tpl")
@pytest.mark.synth_twin("test_synth_rules.py::test_default_tune_flags_exactly_the_planted_faults")
def test_protect_template_lean_and_arming_rules_are_quiet_on_defaults():
    from conftest import FIX
    cal = CalFile.load(FIX / "protect.tpl")
    names = {f.rule for f in run_all(cal)}
    assert "lean_protect_sane" not in names       # 12.5:1 default
    assert "logger_baud_unchanged" not in names


@pytest.mark.synth_twin("test_synth_rules.py::test_changed_baud_is_flagged")
def test_changed_baud_is_flagged(car_mpt):
    cal = CalFile.load(car_mpt)
    cal.set_raw(cal.by_name["BAUDHI"], 0, 0x02)
    assert "logger_baud_unchanged" in {f.rule for f in run_all(cal)}


@pytest.mark.needs_fixtures("protect.tpl")
@pytest.mark.synth_twin("test_synth_rules.py::test_lean_limit_too_rich_or_too_lean_is_flagged")
def test_lean_limit_too_rich_is_flagged():
    from conftest import FIX
    cal = CalFile.load(FIX / "protect.tpl")
    t = cal.by_name["LNPAFR"]
    cal.set_raw(t, 0, t.yaxis.to_raw(11.0))
    assert "lean_protect_sane" in {f.rule for f in run_all(cal)}


@pytest.mark.synth_twin("test_synth_rules.py::test_overboost_cut_disabled_warns")
def test_overboost_cut_disabled_warns(car_mpt):
    from tsmec.cal.parser import CalFile
    from tsmec.checks.rules import WARNING, run_all
    cal = CalFile.load(car_mpt)
    assert not [f for f in run_all(cal) if f.rule == "overboost_cut_disabled"]
    cal.set_raw(cal.by_name["MPSHFT"], 0, 0xFF)
    f = [f for f in run_all(cal) if f.rule == "overboost_cut_disabled"]
    assert f and f[0].severity == WARNING and f[0].tables == ("MPSHFT",)


# ---------- one-click fixes ----------

def _key(f):
    return (f.rule, f.table, f.message)


def _apply_and_undo(cal, finding):
    from tsmec.checks.fixes import fix_for
    fix = fix_for(cal, finding)
    assert fix is not None, finding
    before = {_key(f) for f in run_all(cal)}
    depth = len(cal.undo_stack)
    fix.apply(cal)
    assert len(cal.undo_stack) == depth + 1          # one undo step
    after = {_key(f) for f in run_all(cal)}
    assert not [k for k in after if k[:2] == (finding.rule, finding.table)], fix.label
    assert after <= before                           # fixed something, broke nothing
    cal.undo()
    assert {_key(f) for f in run_all(cal)} == before
    return fix


@pytest.mark.synth_twin("test_synth_rules.py::test_findings_name_their_table")
def test_findings_name_their_table(car_mpt):
    for f in run_all(CalFile.load(car_mpt)):
        assert f.table and f.table in f.tables
    fan = [f for f in run_all(CalFile.load(car_mpt)) if f.rule == "fan_hysteresis"]
    assert {f.table for f in fan} == {"FANTMP2", "FANTMP4"}


@pytest.mark.synth_twin("test_synth_rules.py::test_fix_every_offered_finding")
def test_fix_every_offered_finding_on_car_tune(car_mpt):
    from tsmec.checks.fixes import fix_for
    cal = CalFile.load(car_mpt)
    fixed = set()
    for f in run_all(cal):
        if fix_for(cal, f):
            _apply_and_undo(cal, f)
            fixed.add(f.rule)
    assert {"fan_hysteresis", "curve_slopes_consistent"} <= fixed


@pytest.mark.synth_twin("test_synth_rules.py::test_fan_fix_label_and_margin")
def test_fan_fix_label_and_margin(car_mpt):
    from tsmec.checks.fixes import fix_for
    cal = CalFile.load(car_mpt)
    f = next(f for f in run_all(cal) if f.rule == "fan_hysteresis")
    fix = fix_for(cal, f)
    assert fix.label.startswith("Set fan off to ") and "below on" in fix.label
    fix.apply(cal)
    on, off = f.tables
    assert 3 <= cal.value(on) - cal.value(off) <= 8


@pytest.mark.synth_twin("test_synth_rules.py::test_no_fix_for_overboost")
def test_no_fix_for_overboost(car_mpt):
    from tsmec.checks.fixes import fix_for
    cal = CalFile.load(car_mpt)
    f = next(f for f in run_all(cal) if f.rule == "overboost_below_target")
    assert fix_for(cal, f) is None


@pytest.mark.synth_twin("test_synth_rules.py::test_launch_fix")
def test_launch_fix(car_mpt):
    cal = CalFile.load(car_mpt)
    cal.set_raw(cal.by_name["STGRON"], 0, cal.raw("STGROF") + 2)
    _apply_and_undo(cal, next(f for f in run_all(cal) if f.rule == "launch_resume_below_cut"))


@pytest.mark.synth_twin("test_synth_rules.py::test_baud_fix")
def test_baud_fix(car_mpt):
    cal = CalFile.load(car_mpt)
    cal.set_raw(cal.by_name["BAUDHI"], 0, 0x02)
    fix = _apply_and_undo(cal, next(f for f in run_all(cal) if f.rule == "logger_baud_unchanged"))
    fix.apply(cal)
    assert cal.raw("BAUDHI") == 0x01


@pytest.mark.needs_fixtures("protect.tpl")
@pytest.mark.synth_twin("test_synth_rules.py::test_lean_and_egr_fixes")
def test_lean_and_egr_fixes():
    from conftest import FIX
    cal = CalFile.load(FIX / "protect.tpl")
    t = cal.by_name["LNPAFR"]
    cal.set_raw(t, 0, t.yaxis.to_raw(11.0))
    _apply_and_undo(cal, next(f for f in run_all(cal) if f.rule == "lean_protect_sane"))
    cal.set_raw(t, 0, t.yaxis.to_raw(16.0))
    _apply_and_undo(cal, next(f for f in run_all(cal) if f.rule == "lean_protect_sane"))

    for name, bit in (("CONFIG", "EGR_Installed"), ("OPTN1", "Rotational_Idle_Enable")):
        b = cal.by_name[name]
        cal.set_raw(b, 0, b.data[0].value | 1 << b.choices.index(bit))
    _apply_and_undo(cal, next(f for f in run_all(cal) if f.rule == "features_need_egr_off"))
