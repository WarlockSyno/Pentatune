"""The Windows console CLI exe (#15): parses of the packaging files, none of them is run here."""
import importlib.util
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def _launch():
    spec = importlib.util.spec_from_file_location("pentatune_launch", ROOT / "packaging" / "launch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # defines functions only; the entry code is under `if __name__ == "__main__"`
    return mod


# ---------- the entry point decides GUI or CLI ----------

def test_launch_gui_for_the_windowed_exe_with_no_arguments():
    assert _launch().cli_args(["pentatune.exe"], r"C:\Pentatune\pentatune.exe") is None


def test_launch_keeps_the_cli_subcommand_on_the_main_exe():
    assert _launch().cli_args(["pentatune", "cli", "check", "a.mpt"], "/opt/pentatune/pentatune") == ["check", "a.mpt"]


def test_console_exe_always_runs_the_cli_with_every_argument():
    cli_args = _launch().cli_args
    assert cli_args(["pentatune-cli.exe", "check", "a.mpt"], r"C:\Pentatune\pentatune-cli.exe") == ["check", "a.mpt"]
    assert cli_args(["pentatune-cli"], "/opt/pentatune/pentatune-cli") == []
    assert cli_args(["x", "--help"], r"C:\P\PENTATUNE-CLI.EXE") == ["--help"]


def test_console_exe_does_not_start_the_gui_on_a_bare_launch():
    # a bare `pentatune-cli` prints the usage error of the CLI; it must never fall through to the GUI
    assert _launch().cli_args(["pentatune-cli.exe"], r"C:\P\pentatune-cli.exe") == []


def test_a_renamed_copy_of_the_console_exe_is_still_the_cli():
    # a browser names a second download "pentatune-cli (1).exe"; it must not open the GUI (#38)
    cli_args = _launch().cli_args
    assert cli_args(["x", "check", "a.mpt"], r"C:\Users\me\Downloads\pentatune-cli (1).exe") == ["check", "a.mpt"]
    assert cli_args(["x"], "/tmp/Pentatune-CLI (2)") == []
    assert cli_args(["x"], "/tmp/Pentatune-CLI-old") is None      # only the exact name and a browser copy number


def test_a_renamed_copy_of_the_windowed_exe_is_still_the_gui():
    cli_args = _launch().cli_args
    assert cli_args(["x"], r"C:\Users\me\Downloads\pentatune (1).exe") is None
    assert cli_args(["x"], "/opt/pentatune/pentatune.bak") is None


# ---------- spec: two exes from one analysis, one folder ----------

def test_spec_builds_a_windowed_gui_exe_and_a_console_cli_exe_from_one_analysis():
    spec = _text("packaging/tsmec.spec")
    assert spec.count("Analysis(") == 1
    gui = re.search(r'EXE\([^)]*name="pentatune"[^)]*\)', spec, re.S)
    cli = re.search(r'EXE\([^)]*name="pentatune-cli"[^)]*\)', spec, re.S)
    assert gui and "console=False" in gui.group(0)
    assert cli and "console=True" in cli.group(0)
    assert "icon=" in cli.group(0)
    collect = re.search(r"COLLECT\(([^)]*)\)", spec, re.S).group(1)
    assert "exe" in collect and "cli_exe" in collect


# ---------- installer: both exes ship, shortcuts stay on the GUI ----------

def test_installer_ships_the_whole_folder_and_keeps_shortcuts_on_the_gui_exe():
    iss = _text("packaging/windows/pentatune.iss")
    assert r"dist\pentatune\*" in iss  # one folder, so pentatune-cli.exe rides along
    icons = iss.split("[Icons]", 1)[1].split("[Run]", 1)[0]
    assert "pentatune.exe" in icons and "pentatune-cli" not in icons
    run = iss.split("[Run]", 1)[1]
    assert "pentatune-cli" not in run
    assert "pentatune-cli.exe" in iss  # the file is mentioned (comment) so the layout is documented


# ---------- release smoke test checks the printed usage ----------

def _run_text(job):
    wf = yaml.safe_load(_text(".github/workflows/release.yml"))
    steps = wf["jobs"][job]["steps"]
    return {s.get("name", ""): str(s.get("run", "")) for s in steps}


def test_release_windows_smoke_tests_read_the_usage_text_from_the_console_exe():
    steps = _run_text("windows")
    for name in ("Smoke test the portable build", "Smoke test the installer (silent install, start, uninstall)"):
        body = steps[name]
        assert "pentatune-cli.exe" in body, name
        assert "--help" in body and "usage:" in body, name
        assert "Out-String" in body or "$out" in body, name
        # the windowed exe is only started as a GUI now, never asked to print
        assert not re.search(r'pentatune\.exe"?\s+-ArgumentList\s+"cli"', body), name


def test_ci_checks_the_console_exe_prints_usage_and_a_check_report():
    wf = yaml.safe_load(_text(".github/workflows/ci.yml"))
    runs = [str(s.get("run", "")) for job in wf["jobs"].values() for s in job.get("steps", [])]
    joined = "\n".join(runs)
    assert "dist/pentatune/pentatune-cli" in joined and "usage:" in joined


def test_release_pwsh_smoke_steps_reset_lastexitcode_after_the_expected_exit_1():
    """`check` on the synthetic tune exits 1 (findings). The pwsh step wrapper ends with `exit $LASTEXITCODE`,
    so without the reset the step fails even though the script tolerated the 1 (reasoned, not run on a runner)."""
    text = _text(".github/workflows/release.yml")
    for needle in ('throw "cli check exited', 'throw "installed cli check exited'):
        i = text.index(needle)
        assert "$global:LASTEXITCODE = 0" in text[i:i + 400], needle


def test_only_the_exact_console_exe_names_run_the_cli():
    launch = _launch()
    for name in ("pentatune-cli.exe", "pentatune-cli (1).exe", "PENTATUNE-CLI.EXE", "pentatune-cli"):
        assert launch.cli_args([name, "check", "x.mpt"], r"C:\\P\\" + name) == ["check", "x.mpt"], name
    for name in ("pentatune-client.exe", "pentatune-cli-helper.exe", "pentatune.exe"):
        assert launch.cli_args([name], r"C:\\P\\" + name) is None, name
