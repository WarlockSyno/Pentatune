"""The `tsmec` subcommand surface: exit codes and output content, driven end to end
against temp copies of the car's tune. Rules that need the fixtures skip without them."""
import json

import pytest

from conftest import FIX

ASM = FIX / "T-SMEC_v19.asm"


def _run(capsys, argv):
    from tsmec.cli import main
    rc = main([str(a) for a in argv])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


# ---------- check ----------
@pytest.mark.synth_twin("test_synth_cli.py::test_check_prints_every_finding_and_fails_on_errors")
def test_check_prints_every_finding_and_fails_on_errors(car_mpt, capsys):
    from tsmec.cal.parser import CalFile
    from tsmec.checks.rules import ERROR, run_all
    findings = run_all(CalFile.load(car_mpt))
    assert findings and any(f.severity == ERROR for f in findings)   # the car's tune is known-bad
    rc, out, _ = _run(capsys, ["check", car_mpt])
    assert rc == 1
    for f in findings:
        assert f"{f.severity.upper():8} {f.message}" in out
    assert out.splitlines()[-1] == f"{len(findings)} finding(s)"


@pytest.mark.synth_twin("test_synth_cli.py::test_check_exits_clean_when_only_warnings_are_present")
def test_check_exits_clean_when_no_errors_are_present(car_mpt, capsys, monkeypatch):
    from tsmec.checks.rules import Finding
    monkeypatch.setattr("tsmec.cli.run_all", lambda cal: [Finding("x", "warning", "only a warning", ())])
    rc, out, _ = _run(capsys, ["check", car_mpt])
    assert rc == 0 and out == "WARNING  only a warning\n1 finding(s)\n"


# ---------- show ----------
@pytest.mark.synth_twin("test_synth_cli.py::test_show_scalar_choice_bitfield_curve_and_word")
def test_show_scalar_curve_choice_bitfield_and_generic(car_mpt, capsys):
    from tsmec.cal import curves
    from tsmec.cal.parser import CalFile
    cal = CalFile.load(car_mpt)
    rc, out, _ = _run(capsys, ["show", car_mpt, "MPSHFT", "SPKFRC", "OPTN1", "MAPTBL", "MDLCDE"])
    assert rc == 0
    lines = out.splitlines()

    t = cal.by_name["MPSHFT"]
    assert f"MPSHFT = {cal.value('MPSHFT'):.2f} psi  (raw {t.data[0].text})  {t.lname}" in lines

    t = cal.by_name["SPKFRC"]                      # CHOICE: the label, not just the raw
    raw = t.data[0].value
    label = next(l for l, v in t.choice_options() if v == raw)
    assert f"SPKFRC = {label}  (raw {t.data[0].text})  {t.lname}" in lines

    t = cal.by_name["OPTN1"]                       # BITFIELD: one line per named bit
    v = t.data[0].value
    assert f"OPTN1 = {t.data[0].text}" in lines
    for i, c in enumerate(t.choices):
        assert f"  bit{i} {'ON ' if v >> i & 1 else 'off'} {c}" in lines

    t = cal.by_name["MAPTBL"]                      # WCURVE: one "x -> y" row per point
    pts = curves.points(t)
    assert any(l.startswith(f"MAPTBL ({len(pts)} points,") for l in lines)
    assert sum(1 for l in lines if "->" in l) >= len(pts)

    t = cal.by_name["MDLCDE"]                      # generic fallback: name, kind, raw words
    assert f"MDLCDE ({t.kind.value}) = " + " ".join(d.text for d in t.data) in lines


def test_show_prints_the_firmware_computed_timing_and_ramp_views(car_mpt, capsys):
    """Not portable: PTTIME and the O2 ramp grid are computed views of the real tune's firmware tables."""
    from tsmec.cal import ramp
    from tsmec.cal.parser import CalFile
    cal = CalFile.load(car_mpt)
    rc, out, _ = _run(capsys, ["show", car_mpt, "PTTIME", "PRIRMP"])
    lines = out.splitlines()
    assert rc == 0
    assert any(l == "PTTIME total timing, degrees (computed view)" for l in lines)
    assert any("O2 ramp grid, rich/lean kicks" in l for l in lines)
    assert ramp.is_ramp(cal.by_name["PRIRMP"])


@pytest.mark.synth_twin("test_synth_cli.py::test_show_without_names_prints_every_table")
def test_show_without_names_prints_every_table(car_mpt, capsys):
    from tsmec.cal.parser import CalFile
    cal = CalFile.load(car_mpt)
    rc, out, _ = _run(capsys, ["show", car_mpt])
    assert rc == 0
    heads = {l.split()[0] for l in out.splitlines() if l and not l.startswith(" ")}
    assert {t.cname for t in cal.tables} <= heads


# ---------- set ----------
@pytest.mark.synth_twin("test_synth_cli.py::test_set_writes_an_engineering_value_in_place")
def test_set_writes_an_engineering_value_in_place(car_mpt, capsys):
    from tsmec.cal.parser import CalFile
    before = CalFile.load(car_mpt)
    before.by_name["MPSHFT"]
    rc, out, _ = _run(capsys, ["set", car_mpt, "MPSHFT", 24.0])
    assert rc == 0
    after = CalFile.load(car_mpt)
    got = after.value("MPSHFT")
    assert abs(got - 24.0) <= (after.by_name["MPSHFT"].yaxis.hi - after.by_name["MPSHFT"].yaxis.lo) / 255
    assert f"MPSHFT = {got:.2f} psi" in out
    assert before.value("MPSHFT") == pytest.approx(13.662, abs=1e-3)   # untouched reference


@pytest.mark.synth_twin("test_synth_cli.py::test_set_refuses_a_locked_table_and_leaves_the_file")
def test_set_refuses_a_locked_table_and_leaves_the_file(car_mpt, capsys):
    from tsmec.cal.parser import CalFile
    original = car_mpt.read_bytes()
    (car_mpt.parent / (car_mpt.name + ".locks.json")).write_text(json.dumps({"MPSHFT": [0]}))
    rc, _, err = _run(capsys, ["set", car_mpt, "MPSHFT", 24.0])
    assert rc == 2 and "locked" in err
    assert car_mpt.read_bytes() == original
    assert CalFile.load(car_mpt).value("MPSHFT") == pytest.approx(13.662, abs=1e-3)


@pytest.mark.synth_twin("test_synth_cli.py::test_set_refuses_a_non_scalar_table")
def test_set_refuses_a_non_scalar_table(car_mpt, capsys):
    original = car_mpt.read_bytes()
    rc, _, err = _run(capsys, ["set", car_mpt, "MDLCDE", 10])
    assert rc == 2 and "MDLCDE is a word" in err
    assert car_mpt.read_bytes() == original


# ---------- info / faults / channels / bin ----------
@pytest.mark.synth_twin("test_synth_cli.py::test_info_reports_model_sensor_injectors_and_notes")
def test_info_reports_model_sensor_injectors_and_notes(car_mpt, capsys):
    rc, out, _ = _run(capsys, ["info", car_mpt])
    assert rc == 0
    assert "model: 1989, 2.5 T1" in out
    assert "MAP sensor: 3 bar   injectors: 55.0 lb/hr" in out
    assert "revision notes:" in out
    assert "T-SMEC_22_ATX_A124_Masi.tpl" in out          # first body line of this tune's notes


def test_faults_lists_masks_from_the_asm(car_mpt, capsys):
    from tsmec.cal.parser import CalFile
    from tsmec.cal import faults
    cal = CalFile.load(car_mpt)
    masked = faults.masked_faults(cal, ASM)
    rc, out, _ = _run(capsys, ["faults", car_mpt, ASM])
    assert rc == 0
    assert "ignored (FLTMSK): " + (", ".join(f"{f.code:02d} {f.description}" for f in masked) or "none") in out
    for m in faults.masks(cal, ASM):
        if m.is_set:
            assert f"  {m.table} bit {m.bit} ({m.label}) on: {m.effect}" in out


def test_channels_lists_every_tagged_channel_and_honours_bar(car_mpt, capsys):
    from tsmec.logger.channels import load_channels
    chans = load_channels(ASM, 2.0)
    rc, out, _ = _run(capsys, ["channels", ASM])
    assert rc == 0 and out.count("\n") == len(chans)
    c = next(x for x in chans if x.name == "RPM")
    assert f"{c.name:14} {c.address:#04x} {'word' if c.size == 2 else 'byte'}  {c.lo:g}..{c.hi:g} {c.unit}  {c.symbol}" in out

    rc, out3, _ = _run(capsys, ["channels", ASM, "--bar", 3.0])
    assert rc == 0
    map2 = next(l for l in out.splitlines() if l.split()[:1] == ["MAP"])
    map3 = next(l for l in out3.splitlines() if l.split()[:1] == ["MAP"])
    assert map2 != map3      # a 3-bar sensor changes MAP's scaling


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_bin_verifies_checksum_reset_and_signatures(capsys):
    rc, out, _ = _run(capsys, ["bin", FIX / "car_3bar.bin"])
    assert rc == 0
    assert "checksum: OK" in out
    assert "reset vector:" in out and "NOT IN ROM" not in out
    from tsmec.build.signatures import scan
    for sig, state in scan((FIX / "car_3bar.bin").read_bytes()):
        assert f"{sig.id}: {state}  ({sig.meaning})" in out


# ---------- diff / history ----------
@pytest.mark.synth_twin("test_synth_cli.py::test_diff_names_exactly_the_changed_table")
def test_diff_names_exactly_the_changed_table(car_mpt, tmp_path, capsys):
    from tsmec.cal.parser import CalFile
    other = tmp_path / "other.mpt"
    other.write_bytes(car_mpt.read_bytes())
    cal = CalFile.load(other)
    t = cal.by_name["MPSHFT"]
    cal.set_raw(t, 0, t.data[0].value + 1)
    cal.save()
    rc, out, _ = _run(capsys, ["diff", car_mpt, other])
    assert rc == 0
    rows = [l for l in out.splitlines() if "->" in l]
    assert len(rows) == 1 and rows[0].split()[0] == "MPSHFT"
    assert out.splitlines()[-1] == "1 table(s) differ"


@pytest.mark.synth_twin("test_synth_cli.py::test_history_save_list_and_restore_round_trip")
def test_history_save_list_and_restore_round_trip(car_mpt, capsys):
    from tsmec.cal.parser import CalFile
    original = CalFile.load(car_mpt).value("MPSHFT")
    rc, out, _ = _run(capsys, ["history", car_mpt, "--save", "before touch"])
    assert rc == 0 and out.startswith("saved ")
    rc, out, _ = _run(capsys, ["history", car_mpt, "--save", "again"])
    assert rc == 0 and out.startswith("unchanged since the last snapshot")
    assert "before touch" in out

    assert _run(capsys, ["set", car_mpt, "MPSHFT", 24.0])[0] == 0
    rc, out, _ = _run(capsys, ["history", car_mpt, "--restore", 1])
    assert rc == 0 and "restored" in out
    assert CalFile.load(car_mpt).value("MPSHFT") == pytest.approx(original)


# ---------- mapsensor / injectors / fuel / tuningmode ----------
@pytest.mark.synth_twin("test_synth_cli.py::test_mapsensor_writes_a_converted_copy")
def test_mapsensor_writes_a_converted_copy(car_mpt, tmp_path, capsys):
    from tsmec.cal import convert
    from tsmec.cal.parser import CalFile
    warn = convert.change_map_sensor(CalFile.load(car_mpt), 2.0)
    out_mpt = tmp_path / "two_bar.mpt"
    rc, out, _ = _run(capsys, ["mapsensor", car_mpt, 2.0, "-o", out_mpt])
    assert rc == 0
    for w in dict.fromkeys(warn):
        assert f"WARNING  {w}" in out
    assert f"saved {out_mpt}" in out
    assert CalFile.load(out_mpt).map_bar == 2.0
    assert CalFile.load(car_mpt).map_bar == 3.0      # the input stays 3-bar


@pytest.mark.synth_twin("test_synth_cli.py::test_injectors_resize_and_bad_size")
def test_injectors_bad_size_exits_two(car_mpt, capsys):
    rc, _, err = _run(capsys, ["injectors", car_mpt, 0])
    assert rc == 2 and err.strip()


@pytest.mark.synth_twin("test_synth_cli.py::test_fuel_prints_targets_and_delivered_points")
def test_fuel_prints_targets_and_delivered_points(car_mpt, capsys):
    from tsmec.cal import fuel
    from tsmec.cal.parser import CalFile
    tgt = fuel.targets(CalFile.load(car_mpt), "part")
    rc, out, _ = _run(capsys, ["fuel", car_mpt, "part"])
    assert rc == 0
    assert "  0 psi abs  " + " ".join(f"{v:5.2f}" for v in tgt[0:5]) in out


@pytest.mark.synth_twin("test_synth_cli.py::test_tuningmode_on_status_off_round_trip")
def test_tuningmode_status_reads_the_tune(car_mpt, capsys):
    from tsmec.cal import tuningmode
    from tsmec.cal.parser import CalFile
    cal = CalFile.load(car_mpt)
    rc, out, _ = _run(capsys, ["tuningmode", car_mpt, "status"])
    assert rc == 0
    if tuningmode.is_enabled(cal):
        assert out.startswith("tuning mode is on: ")
    else:
        assert out == "tuning mode is off\n"


# ---------- the surface itself ----------
@pytest.mark.synth_twin("test_synth_cli.py::test_ngc3_does_not_exist_on_this_branch")
def test_ngc3_does_not_exist_on_this_branch(car_mpt, capsys):
    from tsmec.cli import main
    with pytest.raises(SystemExit) as e:
        main(["ngc3", str(car_mpt)])
    assert e.value.code == 2
    assert "ngc3" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    assert "ngc3" not in capsys.readouterr().out
