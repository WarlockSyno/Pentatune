"""Ticket 05: the CLI learns the platform. Every subcommand that takes a firmware ASM resolves it
in one order — the explicit <asm> argument, then --platform, then the tune's ';mpassmfile'
declaration through the registry (`tsmec.platform`) — and a tune that names no ECU is announced,
never silently edited on raw tag scales.

Two layers:

* synthetic: a throwaway registry profile and a buildable synthetic firmware written to tmp_path,
  so the resolution logic, the disagreement warnings and the refusals run without any private
  file (build itself needs the real firmware, so only its resolution errors are synthetic);
* the real v19 fixtures for the commands whose work needs them (build, faults, footprint, emu);
  they skip without tests/fixtures/, like the rest of the fixture-backed suite.
"""
import pytest
import synth

from conftest import FIX
from tsmec import platform as P
from tsmec.cli import main

ASM = FIX / "T-SMEC_v19.asm"

# A buildable firmware for the built-in assembler AND for ASXXXX (the `.define` sits at column 0
# so `build.pipeline`'s rewrite finds it): one MPScan channel so `channels` has something to
# print, ENDITM/CHKFIX so the checksum fix has its bytes.
SYNTH_FW = """\t.title synthetic cli platform
\t.area ROM (ABS)
.define CalDataFile /placeholder.mpt/
\t.org 0x8000
ENDIT1_PNPrefix:
\t.word 0x1234
ENDITM_ECUID:
\t.byte 0x56, 0x78
RPM_HB == 0x005D;MPScan;RPM;word;rpm;0;0.00;8000.00;1000.00;250.00;1.00;0.00;8192.00;gauge-a
CHKFIX_ChecksumFixupValue:
\t.byte 0x33
start:\tnop
\tbra start
\t.include /CalDataFile/
\t.org 0xFFFE
\t.word start
"""


def _run(capsys, argv):
    rc = main([str(a) for a in argv])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


@pytest.fixture
def synth_platform():
    """A throwaway profile answering to 'synthfw.asm', registered for the test only."""
    plat = P.Platform(
        id="cli-synth",
        label="synthetic CLI platform",
        isa=P.Isa(P.IsaFamily.M68HC11, 16, 16, P.Endianness.BIG),
        scale_fixes=P.ScaleFixSet("cli-synth", "invented for a test", lambda: ((), ())),
        rules=P.RuleVocabulary("cli-synth", "invented for a test", lambda: ()),
        transport=P.TransportCapabilities((), False, False, False, False),
        asm_patterns=("synthfw.asm",),
    )
    P.register(plat)
    yield plat
    P.unregister(plat.id)


@pytest.fixture
def synth_fw(tmp_path):
    """The synthetic firmware, on disk as the profile's registered name, next to where tunes go."""
    fw = tmp_path / "synthfw.asm"
    fw.write_text(SYNTH_FW, encoding="latin-1")
    return fw


def _declared_tune(tmp_path, *, case_mismatch=False):
    """The synthetic tune declaring ';mpassmfile synthfw.asm' (optionally in a spelling that only
    the case-insensitive lookup can match, which is what a real MPTune tag looks like on Linux)."""
    value = "SYNTHFW.ASM" if case_mismatch else "synthfw.asm"
    return synth.write_synth_mpt(tmp_path / "tune.mpt", header={**synth.HEADER, "mpassmfile": value})


# --------------------------------------------------------------------- the three paths on build

def test_build_resolves_the_asm_from_the_tune_s_declaration(synth_platform, tmp_path, capsys):
    """No <asm>, no --platform: the tune's ';mpassmfile' names the profile, and its registered
    source file is found next to the tune even when the on-disk spelling differs in case."""
    tune = _declared_tune(tmp_path, case_mismatch=True)
    (tmp_path / "SYNTHFW.ASM").write_text(SYNTH_FW, encoding="latin-1")   # not the tag's spelling
    out = tmp_path / "out1"
    rc, out_text, err = _run(capsys, ["build", tune, out])
    assert rc == 0, err
    assert f"built {out}/smec.bin" in out_text and "checksum OK" in out_text
    assert err == ""                                        # declaration and file agree: no warning
    assert (out / "smec.bin").stat().st_size == 32768


def test_build_resolves_the_declared_value_as_a_path(synth_platform, tmp_path, capsys):
    """The tag may carry a path, not just a name: 'sub/synthfw.asm' relative to the tune."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "synthfw.asm").write_text(SYNTH_FW, encoding="latin-1")
    tune = synth.write_synth_mpt(tmp_path / "tune.mpt",
                                 header={**synth.HEADER, "mpassmfile": "sub/synthfw.asm"})
    rc, out_text, err = _run(capsys, ["build", tune, tmp_path / "out"])
    assert rc == 0, err
    assert "checksum OK" in out_text and err == ""


def test_build_explicit_asm_wins_and_agrees_silently(synth_platform, synth_fw, tmp_path, capsys):
    """The v19 workflow, unchanged: an explicit <asm> whose name matches the declaration warns
    nothing and builds the same image."""
    tune = _declared_tune(tmp_path)
    out_a, out_b = tmp_path / "outa", tmp_path / "outb"
    rc1, _, err1 = _run(capsys, ["build", tune, out_a])
    rc2, _, err2 = _run(capsys, ["build", synth_fw, tune, out_b])
    assert rc1 == rc2 == 0 and err1 == err2 == ""
    assert (out_a / "smec.bin").read_bytes() == (out_b / "smec.bin").read_bytes()


def test_build_explicit_asm_that_disagrees_warns_but_builds(synth_platform, synth_fw, tmp_path, capsys):
    """An <asm> whose name matches no registered platform, on a tune that declares one: a warning
    naming both sides, then the build goes ahead (a warning, never a refusal)."""
    tune = _declared_tune(tmp_path)
    other = tmp_path / "someone-elses-firmware.asm"
    other.write_text(SYNTH_FW, encoding="latin-1")
    rc, out_text, err = _run(capsys, ["build", other, tune, tmp_path / "out"])
    assert rc == 0, err
    assert "checksum OK" in out_text
    assert "WARNING  the tune declares ';mpassmfile synthfw.asm' (cli-synth)" in err
    assert f"the <asm> you passed ({other})" in err and "using it anyway" in err


def test_build_platform_flag_resolves_for_an_undeclared_tune(synth_platform, synth_fw, tmp_path, capsys):
    """--platform names the profile when the tune declares nothing: the ASM comes from its
    registered source, and the undeclared-ECU notice is still announced. The build needs --force
    because an undeclared tune is checked as v19 (rules._active_platform), and the synthetic tune
    plants two errors on purpose."""
    tune = synth.write_synth_mpt(tmp_path / "tune.mpt")     # default header: no ';mpassmfile'
    rc, out_text, err = _run(capsys, ["build", tune, tmp_path / "out", "--force",
                                      "--platform", "cli-synth"])
    assert rc == 0, err
    assert "checksum OK" in out_text
    assert "WARNING  tune.mpt declares no ';mpassmfile'" in err


def test_build_platform_flag_that_disagrees_warns(synth_platform, synth_fw, tmp_path, capsys):
    """--platform choosing one ECU for a tune that declares another: warning, then build (forced:
    the declared v19 platform's rules fire on the synthetic tune's planted faults)."""
    tune = synth.write_synth_mpt(tmp_path / "tune.mpt",
                                 header={**synth.HEADER, "mpassmfile": "T-SMEC_v19.asm"})
    rc, out_text, err = _run(capsys, ["build", tune, tmp_path / "out", "--force",
                                      "--platform", "cli-synth"])
    assert rc == 0, err
    assert "checksum OK" in out_text
    assert "the tune declares ';mpassmfile T-SMEC_v19.asm' (tsmec-v19) but --platform cli-synth" in err
    assert "using it anyway" in err


def test_build_with_an_undeclared_tune_and_no_hint_is_refused(synth_platform, tmp_path, capsys):
    """Nothing declares the ECU and nothing names it: Pentatune will not guess."""
    tune = synth.write_synth_mpt(tmp_path / "tune.mpt")
    rc, out, err = _run(capsys, ["build", tune, tmp_path / "out"])
    assert rc == 2 and out == ""
    assert "declares no ';mpassmfile'" in err and "will not guess" in err


def test_build_with_an_unknown_declaration_is_refused(tmp_path, capsys):
    """The tune declares an ECU, but no profile answers to that name: refused, and the error says
    what is registered."""
    tune = synth.write_synth_mpt(tmp_path / "tune.mpt",
                                 header={**synth.HEADER, "mpassmfile": "daytona-vnt.asm"})
    rc, out, err = _run(capsys, ["build", tune, tmp_path / "out"])
    assert rc == 2 and "no platform profile matches ';mpassmfile daytona-vnt.asm'" in err
    assert "tsmec-v19" in err                               # names what is known


def test_build_platform_flag_with_no_file_on_disk_names_what_it_looked_for(synth_platform, tmp_path, capsys,
                                                                          monkeypatch):
    """The profile is registered but its source file is nowhere: the refusal lists the names and
    the folders searched, and says what would have worked."""
    monkeypatch.chdir(tmp_path)
    tune = synth.write_synth_mpt(tmp_path / "tune.mpt")
    rc, out, err = _run(capsys, ["build", tune, tmp_path / "out", "--platform", "cli-synth"])
    assert rc == 2 and out == ""
    assert "no firmware ASM found for platform 'cli-synth'" in err
    assert "synthfw.asm" in err and "pass <asm> explicitly" in err


def test_build_rejects_an_explicit_asm_that_does_not_exist(tmp_path, capsys):
    tune = synth.write_synth_mpt(tmp_path / "tune.mpt")
    rc, out, err = _run(capsys, ["build", tmp_path / "nope.asm", tune, tmp_path / "out"])
    assert rc == 2 and "no such firmware ASM file" in err


def test_build_usage_error_when_the_positionals_cannot_fill_cal_and_out(synth_platform, synth_fw, tmp_path,
                                                                        capsys):
    """One positional cannot be told apart from an omitted <asm>: the command says its usage
    instead of guessing."""
    rc, out, err = _run(capsys, ["build", synth_fw])
    assert rc == 2 and "usage: pentatune build [ASM] CAL OUT" in err


def test_build_rejects_an_unknown_platform_id(tmp_path):
    with pytest.raises(SystemExit) as e:
        main(["build", "a", "b", "--platform", "no-such-ecu"])
    assert e.value.code == 2


# ------------------------------------------------------------------- channels / log / rbcp patch

def test_channels_resolves_the_asm_from_the_platform_flag(synth_platform, synth_fw, tmp_path, capsys,
                                                          monkeypatch):
    """channels takes no tune, so it has two resolution steps; --platform finds the firmware in
    the current directory and its channels are read from that file."""
    monkeypatch.chdir(tmp_path)
    rc, out, err = _run(capsys, ["channels", "--platform", "cli-synth"])
    assert rc == 0 and err == ""
    line = next(l for l in out.splitlines() if l.split()[:1] == ["RPM"])
    assert line.split()[1] == "0x5d" and "word" in line     # the synthetic firmware's own channel


def test_channels_with_explicit_asm_still_works(synth_platform, synth_fw, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rc, out, err = _run(capsys, ["channels", synth_fw])
    assert rc == 0 and err == "" and any(l.split()[:1] == ["RPM"] for l in out.splitlines())


def test_channels_with_neither_asm_nor_platform_is_refused(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rc, out, err = _run(capsys, ["channels"])
    assert rc == 2 and "no firmware ASM given" in err and "--platform" in err


def test_log_with_two_positionals_shifts_and_then_refuses_without_a_source(tmp_path, capsys, monkeypatch):
    """`log PORT OUT` (the <asm> left out) is read as port and output; with no way to resolve the
    firmware it is a usage error that says so, not a mis-read of the port as an ASM."""
    monkeypatch.chdir(tmp_path)
    rc, out, err = _run(capsys, ["log", "COM3", "out.csv"])
    assert rc == 2 and "no firmware ASM given" in err
    rc, out, err = _run(capsys, ["log"])
    assert rc == 2 and "usage: pentatune log [ASM] PORT OUT" in err


def test_log_resolves_the_asm_from_the_platform_flag_up_to_the_serial_open(synth_platform, synth_fw, tmp_path,
                                                                           capsys, monkeypatch):
    """With --platform the firmware is found and parsed; the run then fails only where a serial
    port would be (nothing is attached in a test), proving the ASM came from the flag."""
    monkeypatch.chdir(tmp_path)

    class Boom:
        def __init__(self, *a):
            raise OSError("no serial port in tests")

    monkeypatch.setattr("tsmec.logger.sources.SerialSource", Boom)
    rc, out, err = _run(capsys, ["log", "COM3", "out.csv", "--platform", "cli-synth"])
    # a bare OSError reads like a failed device step: exit 1 with the message (see EXIT_EPILOG),
    # which is past resolution and past load_channels
    assert rc == 1 and "no serial port in tests" in err


def test_rbcp_patch_resolves_the_asm_from_the_platform_flag(synth_platform, synth_fw, tmp_path, capsys,
                                                            monkeypatch):
    """`rbcp patch OUT.asm --platform ID`: the profile's source is found in the current directory
    and read; the synthetic firmware then fails the patch's own v19 hook check, which is as far
    as a non-v19 ASM can go and proves the file came from the registry."""
    monkeypatch.chdir(tmp_path)
    rc, out, err = _run(capsys, ["rbcp", "patch", "patched.asm", "--platform", "cli-synth"])
    assert rc == 1 and err.startswith("rbcp: ")
    synth_fw.unlink()                                       # and now there is nothing to find
    rc, out, err = _run(capsys, ["rbcp", "patch", "patched.asm", "--platform", "cli-synth"])
    assert rc == 2 and "no firmware ASM found for platform 'cli-synth'" in err


# ------------------------------------------------------------------- the notice on plain cal loads

def test_a_loaded_tune_that_declares_no_ecu_is_announced(tmp_path, capsys):
    """Owner-approved surface (ticket 05): an undeclared tune edits on raw tag scales since
    ticket 02, so every calibration load says so on stderr."""
    tune = synth.write_synth_mpt(tmp_path / "quiet.mpt")
    rc, out, err = _run(capsys, ["check", tune])
    assert rc == 1 and "WARNING  quiet.mpt declares no ';mpassmfile'" in err
    assert "names no ECU" in err
    rc, out, err = _run(capsys, ["show", tune, "MPSHFT"])
    assert rc == 0 and "declares no ';mpassmfile'" in err and out.startswith("MPSHFT")


def test_a_loaded_tune_whose_ecu_matches_no_profile_is_announced(tmp_path, capsys):
    """Declared but unknown: announced, and (ticket 04) checked with the generic rules only, so
    the check itself still exits clean."""
    tune = synth.write_synth_mpt(tmp_path / "odd.mpt",
                                 header={**synth.HEADER, "mpassmfile": "daytona-vnt.asm"})
    rc, out, err = _run(capsys, ["check", tune])
    assert rc == 0 and "no platform profile matches ';mpassmfile daytona-vnt.asm' on odd.mpt" in err


def test_a_declared_tune_loads_without_the_notice(capsys):
    """The car's tune names its firmware and the profile answers: nothing on stderr."""
    rc, out, err = _run(capsys, ["check", FIX / "car_3bar.mpt"])
    assert rc == 1 and err == ""


# ------------------------------------------------------------ the real fixtures: every wired command

@pytest.mark.needs_fixtures("car_3bar.mpt", "T-SMEC_v19.asm")
def test_build_without_asm_resolves_the_car_s_declared_firmware(tmp_path, capsys):
    """The acceptance case: `pentatune build <mpt>` with no <asm>, the tune sitting beside its
    firmware (whose on-disk name is T-SMEC_v19.asm where the tag says t-smec_v19.asm). The car's
    tune is known-bad on purpose, so the build needs --force exactly as before."""
    out = tmp_path / "out"
    rc, out_text, err = _run(capsys, ["build", FIX / "car_3bar.mpt", out, "--force"])
    assert rc == 0, err
    assert f"built {out}/smec.bin" in out_text and "checksum OK" in out_text
    assert err == ""


@pytest.mark.needs_fixtures("car_3bar.mpt", "T-SMEC_v19.asm")
def test_build_platform_flag_matches_the_declaration_silently(tmp_path, capsys):
    rc, _, err = _run(capsys, ["build", FIX / "car_3bar.mpt", tmp_path / "out", "--force",
                               "--platform", "tsmec-v19"])
    assert rc == 0 and err == ""


@pytest.mark.needs_fixtures("car_3bar.mpt", "T-SMEC_v19.asm")
def test_faults_without_asm_matches_the_explicit_form(capsys):
    rc1, out1, err1 = _run(capsys, ["faults", FIX / "car_3bar.mpt", ASM])
    rc2, out2, err2 = _run(capsys, ["faults", FIX / "car_3bar.mpt"])
    rc3, out3, err3 = _run(capsys, ["faults", FIX / "car_3bar.mpt", "--platform", "tsmec-v19"])
    assert rc1 == rc2 == rc3 == 0
    assert out2 == out1 and out3 == out1
    assert err1 == err2 == err3 == ""
    assert "ignored (FLTMSK):" in out2


@pytest.mark.needs_fixtures("car_3bar.mpt", "T-SMEC_v19.asm")
def test_footprint_without_asm_writes_the_same_report(tmp_path, capsys):
    a, b = tmp_path / "explicit.md", tmp_path / "resolved.md"
    rc1, _, _ = _run(capsys, ["footprint", ASM, FIX / "car_3bar.mpt", "--out", a])
    rc2, _, err2 = _run(capsys, ["footprint", FIX / "car_3bar.mpt", "--out", b])
    assert rc1 == rc2 == 0 and err2 == ""
    assert a.read_text() == b.read_text()                   # byte-identical report
    assert b.read_text().startswith("# T-SMEC v19 feature footprint")


@pytest.mark.needs_fixtures("car_3bar.mpt", "T-SMEC_v19.asm")
def test_emu_without_asm_runs_the_spark_check(capsys):
    rc, out, err = _run(capsys, ["emu", FIX / "car_3bar.mpt"])
    assert rc == 0 and err == ""
    assert "330 of 330 points agree" in out
