"""The `pentatune` subcommands that work on a calibration, driven end to end against a temp copy of the
synthetic tune (tests/synth.py). Runs without the private fixtures. The subcommands that need the
firmware ASM or a BIN (faults, channels, bin, emu) stay in tests/test_cli.py and skip without them.
"""
import json

import pytest
import synth

from tsmec.cal import curves
from tsmec.cal.parser import CalFile


def _run(capsys, argv):
    from tsmec.cli import main
    rc = main([str(a) for a in argv])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


# ---------- check ----------
def test_check_prints_every_finding_and_fails_on_errors(synth_mpt, capsys):
    rc, out, _ = _run(capsys, ["check", synth_mpt])
    assert rc == 1
    lines = out.splitlines()
    assert len(lines) == 3 and lines[-1] == "2 finding(s)"          # the two planted faults
    assert all(l.startswith("ERROR    ") for l in lines[:2])
    assert any("MPSHFT" in l for l in lines) and any("Fan below 35 mph" in l or "Fan above 45 mph" in l for l in lines)


def test_check_exits_clean_when_only_warnings_are_present(synth_lf, capsys):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["MPSHFT"], 0, 200)                        # clears the overboost error (20.0 > 18.0)
    cal.set_raw(cal.by_name["FANTMP2"], 0, 100)                       # clears the fan error
    cal.set_raw(cal.by_name["BAUDHI"], 0, 2)                          # a warning
    cal.save()
    rc, out, _ = _run(capsys, ["check", synth_lf])
    assert rc == 0 and out.startswith("WARNING  BAUDHI is 0x02") and out.endswith("1 finding(s)\n")


def test_check_on_a_clean_tune_reports_nothing(synth_lf, capsys):
    cal = CalFile.load(synth_lf)
    cal.set_raw(cal.by_name["MPSHFT"], 0, 200)
    cal.set_raw(cal.by_name["FANTMP2"], 0, 100)
    cal.save()
    assert _run(capsys, ["check", synth_lf])[:2] == (0, "0 finding(s)\n")


def test_a_file_that_is_not_a_calibration_is_reported(tmp_path, capsys):
    p = tmp_path / "plain.asm"
    p.write_text("label:\n\t.byte 1\n")
    rc, out, err = _run(capsys, ["check", p])               # one stderr line and exit 2 (was a ValueError traceback)
    assert rc == 2 and out == ""
    assert err.startswith("pentatune: error: ") and "isn't a calibration" in err and err.count("\n") == 1


# ---------- show ----------
def test_show_scalar_choice_bitfield_curve_and_word(synth_mpt, capsys):
    rc, out, _ = _run(capsys, ["show", synth_mpt, "MPSHFT", "SPKFRC", "OPTN1", "MAPTBL", "MDLCDE"])
    assert rc == 0
    lines = out.splitlines()
    assert "MPSHFT = 13.70 psi  (raw 0x89)  Overboost_fuel_cut" in lines
    assert "SPKFRC = On  (raw 0x01)  Spark_force" in lines
    assert "OPTN1 = 0x05" in lines                                      # bits 0 and 2
    assert "  bit0 ON  Rotational_Idle_Enable" in lines
    assert "  bit1 off Peak_Recorder_Enable" in lines
    assert "  bit2 ON  Spare_2" in lines
    assert any(l.startswith("MAPTBL (3 points,") for l in lines)
    assert "  " + "     2.3" + " -> " + "    0.40" in lines                                # point 1: x 20/255 * 29.4, y 400 words of 65.535 ms
    assert sum("->" in l for l in lines) == 3 + 1                         # three rows, and the header's unit arrow
    assert "MDLCDE (word) = 0x0501" in lines


def test_show_without_names_prints_every_table(synth_lf, capsys):
    cal = CalFile.load(synth_lf)
    rc, out, _ = _run(capsys, ["show", synth_lf])
    assert rc == 0
    heads = {l.split()[0] for l in out.splitlines() if l and not l.startswith(" ")}
    assert {t.cname for t in cal.tables} <= heads


# ---------- set ----------
def test_set_writes_an_engineering_value_in_place(synth_mpt, capsys):
    before = synth_mpt.read_bytes()
    rc, out, _ = _run(capsys, ["set", synth_mpt, "MPSHFT", 24.0])
    assert rc == 0 and "MPSHFT = 24.00 psi  (raw 0xF0)" in out
    after = synth_mpt.read_bytes()
    nl = b"\r\n" if b"\r\n" in before else b"\n"
    changed = [(a, b) for a, b in zip(before.split(nl), after.split(nl)) if a != b]
    assert len(changed) == 1 and changed[0][0].startswith(b"\t.byte 0x89") and changed[0][1].startswith(b"\t.byte 0xF0")


def test_set_refuses_a_locked_table_and_leaves_the_file(synth_lf, capsys):
    original = synth_lf.read_bytes()
    (synth_lf.parent / (synth_lf.name + ".locks.json")).write_text(json.dumps({"MPSHFT": [0]}))
    rc, _, err = _run(capsys, ["set", synth_lf, "MPSHFT", 24.0])
    assert rc == 2 and "locked" in err
    assert synth_lf.read_bytes() == original


def test_set_refuses_a_non_scalar_table(synth_lf, capsys):
    original = synth_lf.read_bytes()
    rc, _, err = _run(capsys, ["set", synth_lf, "MDLCDE", 10])
    assert rc == 2 and "MDLCDE is a word" in err
    rc, _, err = _run(capsys, ["set", synth_lf, "WSGRPM", 10])
    assert rc == 2 and "WSGRPM is a curve" in err
    assert synth_lf.read_bytes() == original


# ---------- info ----------
def test_info_reports_model_sensor_injectors_and_notes(synth_mpt, capsys):
    rc, out, _ = _run(capsys, ["info", synth_mpt])
    assert rc == 0
    lines = out.splitlines()
    assert lines[0] == "model: 2005 Synth, 3.0 Synth Auto"
    assert lines[1] == "MAP sensor: 2 bar   injectors: 55.0 lb/hr"
    assert lines[2] == "revision notes:"
    assert "Synthetic calibration for the test suite." in lines


# ---------- diff / history ----------
def test_diff_names_exactly_the_changed_table(synth_lf, tmp_path, capsys):
    other = tmp_path / "other.mpt"
    other.write_bytes(synth_lf.read_bytes())
    cal = CalFile.load(other)
    cal.set_raw(cal.by_name["MPSHFT"], 0, 138)
    cal.save()
    rc, out, _ = _run(capsys, ["diff", synth_lf, other])
    assert rc == 0
    rows = [l for l in out.splitlines() if "->" in l]
    assert len(rows) == 1 and rows[0].split()[0] == "MPSHFT"
    assert out.splitlines()[-1] == "1 table(s) differ"
    assert _run(capsys, ["diff", synth_lf, synth_lf])[1] == "0 table(s) differ\n"


def test_history_save_list_and_restore_round_trip(synth_lf, capsys):
    rc, out, _ = _run(capsys, ["history", synth_lf, "--save", "before touch"])
    assert rc == 0 and out.startswith("saved ")
    rc, out, _ = _run(capsys, ["history", synth_lf, "--save", "again"])
    assert rc == 0 and out.startswith("unchanged since the last snapshot") and "before touch" in out
    assert _run(capsys, ["set", synth_lf, "MPSHFT", 24.0])[0] == 0
    rc, out, _ = _run(capsys, ["history", synth_lf, "--restore", 1])
    assert rc == 0 and "restored" in out
    assert CalFile.load(synth_lf).raw("MPSHFT") == 137


# ---------- mapsensor / injectors ----------
def test_mapsensor_writes_a_converted_copy(synth_lf, tmp_path, capsys):
    out_mpt = tmp_path / "three_bar.mpt"
    original = synth_lf.read_bytes()
    rc, out, _ = _run(capsys, ["mapsensor", synth_lf, 3.0, "-o", out_mpt])
    assert rc == 0 and f"saved {out_mpt}" in out and "MAP sensor 2 to 3 bar" in out
    assert "WARNING" not in out
    conv = CalFile.load(out_mpt)
    assert conv.map_bar == 3.0 and conv.raw("LOWBST") == 67
    assert synth_lf.read_bytes() == original                           # the input stays 2-bar


def test_mapsensor_to_a_size_with_no_setting_exits_two_and_writes_nothing(synth_lf, tmp_path, capsys):
    rc, _, err = _run(capsys, ["mapsensor", synth_lf, 1.0, "-o", tmp_path / "x.mpt"])
    assert rc == 2 and "no setting for a 1-bar sensor" in err
    assert not (tmp_path / "x.mpt").exists()


def test_mapsensor_list_sensors_prints_both_presets(synth_lf, capsys):
    rc, out, _ = _run(capsys, ["mapsensor", synth_lf, 3, "--list-sensors"])
    assert rc == 0
    assert "gm-12223861" in out and "volvo-s60-3bar" in out
    assert "0x07" in out and "0x00F1" in out and "0x09" in out and "0x0700" in out
    assert "-0.48" in out and "0.11" in out          # the GM preset's errors, printed next to it


def test_mapsensor_sensor_preset_writes_the_constants_and_prints_the_diff(tmp_path, capsys):
    tables = synth.default_tables() + [
        synth.T("MAPADD", 6, [(2, 0x0500)], lname="MAP offset",
                choices="2.0_Bar 0500 3.0_Bar 0700", extra={"mpmapaxis": "w"})]
    src = synth.write_synth_mpt(tmp_path / "src.mpt", tables=tables)
    out_mpt = tmp_path / "gm.mpt"
    original = src.read_bytes()
    rc, out, err = _run(capsys, ["mapsensor", src, 3.0, "--sensor", "gm-12223861", "-o", out_mpt])
    assert rc == 0 and all(l.startswith("WARNING  ") for l in err.splitlines())   # only the undeclared-ECU notice
    assert "MAP sensor 2 to 3 bar" in out and "GM/Delphi 12223861 3-bar" in out
    assert "MAPMULT 0x00 -> 0x07" in out and "MAPADD 0x0500 -> 0x00F1" in out
    assert "worst error -0.48 psi" in out and "0.11 psi" in out
    conv = CalFile.load(out_mpt)
    assert conv.map_bar == 3.0 and conv.raw("MAPMULT") == 0x07 and conv.raw("MAPADD") == 0x00F1
    assert src.read_bytes() == original              # the input stays 2-bar


def test_mapsensor_bad_preset_exits_two_and_writes_nothing(tmp_path, synth_lf, capsys):
    out_mpt = tmp_path / "x.mpt"
    rc, _, err = _run(capsys, ["mapsensor", synth_lf, 3.0, "--sensor", "nope", "-o", out_mpt])
    assert rc == 2 and "unknown MAP sensor preset" in err and not out_mpt.exists()
    rc, _, err = _run(capsys, ["mapsensor", synth_lf, 2.0, "--sensor", "gm-12223861", "-o", out_mpt])
    assert rc == 2 and "3-bar sensor" in err and not out_mpt.exists()


def test_injectors_resize_and_bad_size(synth_lf, tmp_path, capsys):
    out_mpt = tmp_path / "bigger.mpt"
    rc, out, _ = _run(capsys, ["injectors", synth_lf, 80, "-o", out_mpt])
    assert rc == 0 and f"saved {out_mpt}" in out
    cal = CalFile.load(out_mpt)
    assert cal.header["mpinjsize"] == "80.0"
    assert [y for _, y in curves.points(cal.by_name["WOTTBL"])] == [344, 550, 825]
    rc, _, err = _run(capsys, ["injectors", synth_lf, 0])
    assert rc == 2 and err.strip()


# ---------- fuel / tuningmode ----------
def test_fuel_prints_targets_and_delivered_points(synth_lf, capsys):
    rc, out, _ = _run(capsys, ["fuel", synth_lf, "part"])
    assert rc == 0
    lines = out.splitlines()
    assert lines[0] == "   0 psi abs  " + " ".join(["14.70"] * 5)
    assert lines[4] == "  20 psi abs  " + " ".join(["13.00"] * 5)       # the 21st target is the first 13.0
    assert "Delivered now (MPTune's fuel model):" in lines
    assert sum(l.startswith("  point ") for l in lines) == 3          # one per MAPTBL point


def test_fuel_set_rescales_pulsewidth_by_the_afr_ratio(synth_lf, capsys):
    rc, out, _ = _run(capsys, ["fuel", synth_lf, "full", "--set", "12.0"])
    assert rc == 0 and f"saved {synth_lf}" in out
    cal = CalFile.load(synth_lf)
    from tsmec.cal import fuel
    assert fuel.targets(cal, "full") == [12.0] * 61
    # pulsewidth * 11.5 / 12: 500 -> 479.2, 800 -> 766.7, 1200 -> 1150
    assert [y for _, y in curves.points(cal.by_name["WOTTBL"])] == [479, 767, 1150]


def test_tuningmode_on_status_off_round_trip(synth_lf, capsys):
    original = synth_lf.read_bytes()
    rc, out, err = _run(capsys, ["tuningmode", synth_lf, "status"])
    assert rc == 0 and out == "tuning mode is off\n"
    assert all(l.startswith("WARNING  ") for l in err.splitlines())   # only the undeclared-ECU notice
    rc, out, _ = _run(capsys, ["tuningmode", synth_lf, "on"])
    assert rc == 0
    assert "  MAPLIM = 0x00: fuel adaptive cells stop learning" in out
    assert "  MPDEL1 = 0xFF: T1 wastegate adaptive stops stepping down" in out
    assert "T2MPROOF" not in out                                       # tables the tune lacks are skipped
    cal = CalFile.load(synth_lf)
    assert (cal.raw("MAPLIM"), cal.raw("ARMPIC"), cal.raw("MPROOF"), cal.raw("MPDEL1")) == (0x00, 0xFF, 0xFF, 0xFF)
    rc, out, _ = _run(capsys, ["tuningmode", synth_lf, "status"])
    assert out == "tuning mode is on: MAPLIM=0x78 saved, ARMPIC=0x1E saved, MPROOF=0x0C saved, MPDEL1=0x0A saved\n"
    rc, out, _ = _run(capsys, ["tuningmode", synth_lf, "off"])
    assert rc == 0 and "  MAPLIM back to 0x78" in out
    assert synth_lf.read_bytes() == original                          # every byte back, the tag line gone


# ---------- the surface itself ----------
def test_ngc3_does_not_exist_on_this_branch(synth_lf, capsys):
    from tsmec.cli import main
    with pytest.raises(SystemExit) as e:
        main(["ngc3", str(synth_lf)])
    assert e.value.code == 2
    assert "ngc3" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    assert "ngc3" not in capsys.readouterr().out
