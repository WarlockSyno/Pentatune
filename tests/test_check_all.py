"""scripts/check_all.py: gate-runner logic with fake gates (no clocks, no real suite)."""
import importlib.util
import io
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_all.py"
_spec = importlib.util.spec_from_file_location("check_all", SCRIPT)
CA = importlib.util.module_from_spec(_spec)
sys.modules["check_all"] = CA
_spec.loader.exec_module(CA)

PY = sys.executable


def fake(code, lines=("ok",)):
    return lambda cmd, env: (code, list(lines))


def run(gates, runner):
    return CA.run_gates(gates, {}, runner, out=io.StringIO())


def test_all_pass_exits_zero():
    rs = run([CA.Gate("a", ["x"]), CA.Gate("b", ["y"])], fake(0))
    assert [r.status for r in rs] == ["PASS", "PASS"] and CA.exit_code(rs) == 0


def test_one_fail_exits_nonzero_and_later_gates_still_run():
    codes = iter([0, 3, 0])
    rs = run([CA.Gate("a", ["x"]), CA.Gate("b", ["y"]), CA.Gate("c", ["z"])],
             lambda cmd, env: (next(codes), ["tail"]))
    assert [r.status for r in rs] == ["PASS", "FAIL", "PASS"]
    assert "exit 3" in rs[1].detail and CA.exit_code(rs) == 1


def test_skip_is_not_run_carries_reason_and_does_not_fail():
    called = []
    rs = run([CA.Gate("a", None, "fixtures missing: x"), CA.Gate("b", ["y"])],
             lambda cmd, env: called.append(cmd) or (0, []))
    assert rs[0].status == "SKIPPED" and "fixtures missing" in rs[0].detail
    assert called == [["y"]] and CA.exit_code(rs) == 0


def test_signal_death_and_unstartable_command_are_fail():
    rs = run([CA.Gate("a", ["x"])], fake(-6, ["Fatal Python error"]))
    assert rs[0].status == "FAIL" and "signal 6" in rs[0].detail

    def boom(cmd, env):
        raise FileNotFoundError("nope")
    assert run([CA.Gate("a", ["x"])], boom)[0].status == "FAIL"


def test_pytest_detail_is_the_summary_line():
    rs = run([CA.Gate("pytest", ["x"])], fake(0, ["...", "===== 5 passed, 2 skipped in 1.0s ====="]))
    assert rs[0].detail == "5 passed, 2 skipped in 1.0s"


def test_summary_block_lists_every_gate_and_says_skips_did_not_run():
    rs = [CA.Result("pytest", "PASS", "ok"), CA.Result("ratchet", "SKIPPED", "no fixtures"),
          CA.Result("lint", "FAIL", "exit 1")]
    text = CA.format_summary(rs)
    for s in ("PASS     pytest", "SKIPPED  ratchet", "FAIL     lint",
              "1 passed, 1 failed, 1 skipped", "did NOT run", "RESULT: FAIL"):
        assert s in text


def test_real_subprocess_runner_passes_and_fails_through_exit_codes(capfd):
    assert CA.run_command([PY, "-c", "print('hi')"], {})[0] == 0
    code, tail = CA.run_command([PY, "-c", "import sys; print('bad'); sys.exit(7)"], {})
    assert code == 7 and tail == ["bad"]


def fixtures(tmp_path, names):
    for n in names:
        (tmp_path / n).write_text("x")
    return {"TSMEC_FIXTURES": str(tmp_path)}


def by_name(gates):
    return {g.name: g for g in gates}


def test_no_fixtures_skips_lint_budgets_ratchet_golden_but_not_pytest(tmp_path):
    g = by_name(CA.build_gates({"TSMEC_FIXTURES": str(tmp_path)}))
    assert g["pytest"].skip_reason is None
    for n in ("lint", "budgets", "ratchet"):
        assert "private fixtures missing" in g[n].skip_reason
    assert "T-SMEC_v19.asm" in g["lint"].skip_reason
    assert "TSMEC_GOLDEN is not set" in g["golden"].skip_reason


def test_partial_fixtures_run_lint_and_budgets_but_skip_the_ratchet(tmp_path):
    env = fixtures(tmp_path, ["T-SMEC_v19.asm", "car_3bar.mpt"])
    g = by_name(CA.build_gates(env))
    assert g["lint"].skip_reason is None and g["budgets"].skip_reason is None
    assert "car_3bar.bin" in g["ratchet"].skip_reason
    assert "fire falsely" in g["ratchet"].skip_reason


def test_all_fixtures_run_the_ratchet_and_quick_skips_it_honestly(tmp_path):
    env = fixtures(tmp_path, CA.PRIVATE_FIXTURES)
    assert "TSMEC_GOLDEN is not set" in by_name(CA.build_gates(env))["ratchet"].skip_reason
    env["TSMEC_GOLDEN"] = str(tmp_path)
    assert by_name(CA.build_gates(env))["ratchet"].skip_reason is None
    quick = by_name(CA.build_gates(env, quick=True))["ratchet"].skip_reason
    assert "--quick" in quick


def test_failure_detail_prefers_the_gate_fail_line():
    rs = run([CA.Gate("ratchet", ["x"])], fake(1, ["table", "GATE FAIL a: 1%", "GATE FAIL b: 2%", "note"]))
    assert rs[0].detail == "exit 1; GATE FAIL a: 1% (+1 more)"


def test_a_directory_named_like_a_fixture_does_not_count(tmp_path):
    (tmp_path / "car_3bar.mpt").mkdir()
    assert CA.missing_fixtures(["car_3bar.mpt"], {"TSMEC_FIXTURES": str(tmp_path)}) == ["car_3bar.mpt"]


def test_golden_runs_only_when_the_folder_exists(tmp_path):
    env = {"TSMEC_FIXTURES": str(tmp_path), "TSMEC_GOLDEN": str(tmp_path)}
    assert by_name(CA.build_gates(env))["golden"].skip_reason is None
    env["TSMEC_GOLDEN"] = str(tmp_path / "nope")
    assert "not a folder" in by_name(CA.build_gates(env))["golden"].skip_reason


def test_override_forces_a_skipped_gate_to_run(tmp_path):
    # quote the path: sys.executable on Windows usually contains spaces ("C:\Program Files\...")
    ov = CA.parse_overrides([f'ratchet="{PY}" -c pass'])
    g = by_name(CA.build_gates({"TSMEC_FIXTURES": str(tmp_path)}, overrides=ov))["ratchet"]
    assert g.skip_reason is None and g.cmd[0] == PY
    with pytest.raises(SystemExit):
        CA.parse_overrides(["bogus=x"])


def test_end_to_end_failing_override_makes_main_exit_nonzero(tmp_path, monkeypatch, capsys):
    """Every gate replaced by a trivial command, one of them failing."""
    monkeypatch.setenv("TSMEC_FIXTURES", str(tmp_path))
    monkeypatch.delenv("TSMEC_GOLDEN", raising=False)
    monkeypatch.delenv("TSMEC_ARCHIVE_FIXTURES", raising=False)
    ok, bad = f"{PY} -c pass", f"{PY} -c \"import sys; sys.exit(1)\""
    argv = ["--override", f"pytest={ok}", "--override", f"budgets={bad}"]
    assert CA.main(argv) == 1
    out = capsys.readouterr().out
    assert "FAIL     budgets" in out and "PASS     pytest" in out and "SKIPPED  ratchet" in out
    assert CA.main(["--override", f"pytest={ok}", "--override", f"budgets={ok}"]) == 0


def test_split_command_non_posix_keeps_backslashes_and_drops_quotes():
    """The Windows branch (non-POSIX shlex), exercised on any platform. Without the quote
    strip, the -c argument stays a string literal and the 'failing' command exits 0."""
    argv = CA.split_command(r'C:\py\python.exe -c "import sys; sys.exit(1)"', posix=False)
    assert argv == [r"C:\py\python.exe", "-c", "import sys; sys.exit(1)"]
    assert CA.split_command("a 'b c' d", posix=False) == ["a", "b c", "d"]
    assert CA.split_command("a 'b c' d", posix=True) == ["a", "b c", "d"]


# ---------------------------------------------------------------- per-platform golden gates (ticket 06)

PLATFORMS = ("tt3-v1", "tt3ii-v1", "tsbec-v3", "tglhs-v1")


def _archive(tmp_path, only=None):
    """Fill the archive folder with placeholder files named like the registry's (content is irrelevant here)."""
    for g in CA.golden_sets.archive_sets():
        if only and g.platform not in only:
            continue
        (tmp_path / "archive" / g.dirname).mkdir(parents=True, exist_ok=True)
        for name, _ in g.files():
            (tmp_path / "archive" / g.dirname / name).write_text("x")


def test_every_platform_gets_its_own_named_gate_right_after_the_v19_golden_gate(tmp_path):
    names = [g.name for g in CA.build_gates({"TSMEC_FIXTURES": str(tmp_path)})]
    assert names == ["ruff", "pytest", "lint", "budgets", "ratchet", "golden"] + [f"golden:{p}" for p in PLATFORMS]
    assert tuple(names) == CA.GATE_ORDER


def test_platform_gates_skip_with_the_missing_files_and_the_fetch_command(tmp_path):
    g = by_name(CA.build_gates({"TSMEC_FIXTURES": str(tmp_path)}))
    for p in PLATFORMS:
        why = g[f"golden:{p}"].skip_reason
        assert "archive fixtures missing" in why and "scripts/fetch_golden_archive.py" in why
        assert str(tmp_path / "archive") in why


def test_platform_gates_run_the_platform_flag_once_the_archive_is_extracted(tmp_path):
    _archive(tmp_path)
    g = by_name(CA.build_gates({"TSMEC_FIXTURES": str(tmp_path)}))
    for p in PLATFORMS:
        assert g[f"golden:{p}"].skip_reason is None
        assert g[f"golden:{p}"].cmd == [PY, "-m", "tsmec.build.golden", "--platform", p]


def test_one_incomplete_set_skips_only_itself(tmp_path):
    _archive(tmp_path, only=("tt3-v1", "tsbec-v3"))
    g = by_name(CA.build_gates({"TSMEC_FIXTURES": str(tmp_path)}))
    assert [p for p in PLATFORMS if g[f"golden:{p}"].skip_reason is None] == ["tt3-v1", "tsbec-v3"]
    (tmp_path / "archive" / "t-sbec_v3" / "T-SBEC_v3.asm").unlink()
    assert "T-SBEC_v3.asm" in by_name(CA.build_gates({"TSMEC_FIXTURES": str(tmp_path)}))["golden:tsbec-v3"].skip_reason


def test_archive_folder_override_wins_over_the_fixtures_folder(tmp_path):
    _archive(tmp_path / "x")
    env = {"TSMEC_FIXTURES": str(tmp_path / "empty"), "TSMEC_ARCHIVE_FIXTURES": str(tmp_path / "x" / "archive")}
    assert all(by_name(CA.build_gates(env))[f"golden:{p}"].skip_reason is None for p in PLATFORMS)
    assert CA.archive_dir({"TSMEC_FIXTURES": str(tmp_path)}) == tmp_path / "archive"


def test_the_v19_golden_gate_is_exactly_what_it_was_whatever_the_archive_holds(tmp_path):
    """The per-platform gates are additions: the v19 gate keeps its command and its own skip rule, and the
    archive being present never makes it run (or hides that it was skipped)."""
    _archive(tmp_path)
    g = by_name(CA.build_gates({"TSMEC_FIXTURES": str(tmp_path)}))["golden"]
    assert g.cmd == [PY, "-m", "tsmec.build.golden"] and "TSMEC_GOLDEN is not set" in g.skip_reason
    env = {"TSMEC_FIXTURES": str(tmp_path), "TSMEC_GOLDEN": str(tmp_path)}
    g = by_name(CA.build_gates(env))["golden"]
    assert g.skip_reason is None and g.cmd == [PY, "-m", "tsmec.build.golden"]


def test_a_failing_platform_gate_fails_the_run_and_is_named_in_the_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TSMEC_FIXTURES", str(tmp_path))
    monkeypatch.delenv("TSMEC_GOLDEN", raising=False)
    monkeypatch.delenv("TSMEC_ARCHIVE_FIXTURES", raising=False)
    ok, bad = f"{PY} -c pass", f"{PY} -c \"import sys; sys.exit(1)\""
    argv = ["--override", f"pytest={ok}", "--override", f"golden:tsbec-v3={bad}", "--override", f"golden:tt3-v1={ok}"]
    assert CA.main(argv) == 1
    out = capsys.readouterr().out
    assert "FAIL     golden:tsbec-v3" in out and "PASS     golden:tt3-v1" in out
    assert "SKIPPED  golden:tglhs-v1" in out and "SKIPPED  golden     " in out


def test_summary_columns_stay_aligned_with_the_longest_gate_name():
    rs = [CA.Result("pytest", "PASS", "ok"), CA.Result("golden:tt3ii-v1", "SKIPPED", "no archive")]
    lines = [l for l in CA.format_summary(rs).splitlines() if l.startswith(("PASS", "SKIPPED"))]
    assert len({l.index("ok") if l.startswith("PASS") else l.index("no archive") for l in lines}) == 1


def test_unknown_platform_gate_name_is_still_rejected():
    with pytest.raises(SystemExit):
        CA.parse_overrides(["golden:nope=x"])
    assert CA.parse_overrides([f"golden:tsbec-v3={PY} -c pass"])["golden:tsbec-v3"][0] == PY
