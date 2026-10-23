"""The CI skip budget (tests/conftest.py): with CI=true a run fails when more tests skip than agreed, so a
fixture-dependent test cannot quietly become a skip, and skips cannot grow unnoticed.

Also checks that a missing private fixture is only ever a *declared* skip: a FileNotFoundError that
escapes a test is a failure (it used to be rewritten into a skip)."""
from pathlib import Path

import pytest

import conftest
from conftest import CI_SKIP_BUDGET, skip_budget_verdict

pytest_plugins = ["pytester"]


def test_the_budget_is_a_positive_number():
    assert isinstance(CI_SKIP_BUDGET, int) and CI_SKIP_BUDGET > 0


def test_off_in_a_local_run():
    assert skip_budget_verdict(10_000, {}) is None
    assert skip_budget_verdict(10_000, {"CI": "false"}) is None
    assert skip_budget_verdict(10_000, {"CI": ""}) is None


@pytest.mark.parametrize("ci", ["true", "True", "1"])
def test_ci_at_or_below_the_budget_passes(ci):
    assert skip_budget_verdict(CI_SKIP_BUDGET, {"CI": ci}) is None
    assert skip_budget_verdict(0, {"CI": ci}) is None


def test_ci_over_the_budget_fails_with_the_numbers_and_how_to_fix():
    msg = skip_budget_verdict(CI_SKIP_BUDGET + 1, {"CI": "true"})
    assert msg and str(CI_SKIP_BUDGET + 1) in msg and str(CI_SKIP_BUDGET) in msg
    assert "CI_SKIP_BUDGET" in msg


def test_the_budget_can_be_overridden_from_the_environment():
    env = {"CI": "true", "TSMEC_SKIP_BUDGET": "5"}
    assert skip_budget_verdict(5, env) is None
    assert skip_budget_verdict(6, env)
    junk = {"CI": "true", "TSMEC_SKIP_BUDGET": "junk"}                      # unreadable: keep the default
    assert skip_budget_verdict(CI_SKIP_BUDGET, junk) is None and skip_budget_verdict(CI_SKIP_BUDGET + 1, junk)


def test_session_finish_turns_a_green_run_red_over_budget(monkeypatch):
    class Reporter:
        stats = {"skipped": [object()] * (CI_SKIP_BUDGET + 3)}

    class Session:
        exitstatus = 0

        class config:
            class pluginmanager:
                get_plugin = staticmethod(lambda name: Reporter)

    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("TSMEC_SKIP_BUDGET", raising=False)
    s = Session()
    conftest.enforce_skip_budget(s)
    assert s.exitstatus == pytest.ExitCode.TESTS_FAILED


def test_a_missing_fixture_error_is_not_turned_into_a_skip(pytester, tmp_path):
    """The old behaviour: any FileNotFoundError naming a private fixture became a skip. Runs this repo's own
    conftest over a test that reads a missing private fixture and expects it to be reported as failed."""
    pytester.makeconftest(Path(conftest.__file__).read_text(encoding="utf-8"))
    pytester.makepyfile(f"""
        from pathlib import Path

        def test_reads_a_fixture_that_is_not_there():
            Path({str(tmp_path / "car_3bar.mpt")!r}).read_bytes()
    """)
    # --basetemp keeps the repo conftest from re-pointing tempfile.tempdir inside this process
    result = pytester.runpytest("--basetemp", str(tmp_path / "inner"), "-p", "no:cacheprovider")
    result.assert_outcomes(failed=1, skipped=0)
    result.stdout.fnmatch_lines(["*FileNotFoundError*car_3bar.mpt*"])


def test_skip_without_fixtures_names_what_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(conftest, "FIX", tmp_path)
    assert conftest.missing_fixtures("a.mpt", "b.bin") == ["a.mpt", "b.bin"]
    (tmp_path / "a.mpt").write_text("x")
    assert conftest.missing_fixtures("a.mpt", "b.bin") == ["b.bin"]
    with pytest.raises(pytest.skip.Exception, match="b.bin"):
        conftest.skip_without_fixtures("a.mpt", "b.bin")
    (tmp_path / "b.bin").write_text("x")
    conftest.skip_without_fixtures("a.mpt", "b.bin")          # nothing to skip


# --- synthetic twins: fixture-backed tests deselected (not skipped) when their twin runs ----------------

def _twin_markers():
    """(test file, test name, twin spec) for every @pytest.mark.synth_twin(...) under tests/, read from the source."""
    import ast
    out = []
    for path in sorted(Path(__file__).parent.glob("test_*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef):
                for dec in node.decorator_list:
                    if isinstance(dec, ast.Call) and getattr(dec.func, "attr", "") == "synth_twin":
                        out += [(path.name, node.name, a.value) for a in dec.args]
    return out


def test_every_named_twin_exists_and_needs_no_private_fixture():
    import ast
    markers = _twin_markers()
    assert markers
    here = Path(__file__).parent
    for src, name, spec in markers:
        fname, _, twin = spec.partition("::")
        assert fname.startswith("test_synth_") and twin, f"{src}::{name}: twin {spec!r} must be test_synth_*.py::test"
        tree = ast.parse((here / fname).read_text(encoding="utf-8"))
        fn = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == twin]
        assert fn, f"{src}::{name}: twin {spec} does not exist"
        used = {a.arg for a in fn[0].args.args}
        text = ast.unparse(fn[0])
        assert "car_mpt" not in used and "needs_fixtures" not in text and "FIX" not in text, f"{spec} needs a fixture"
        assert twin != name or fname != src, f"{src}::{name} names itself as its twin"


def test_a_twinned_test_is_deselected_and_an_untwinned_one_still_skips(pytester, tmp_path, monkeypatch):
    monkeypatch.setenv("TSMEC_FIXTURES", str(tmp_path / "no-fixtures-here"))      # even where the real ones exist
    pytester.makeconftest(Path(conftest.__file__).read_text(encoding="utf-8"))
    pytester.makepyfile("""
        import pytest

        @pytest.mark.synth_twin("test_synth_x.py::test_t")
        @pytest.mark.needs_fixtures("car_3bar.mpt")
        def test_twinned():
            raise AssertionError("must not run")

        @pytest.mark.synth_twin("test_synth_x.py::test_t")
        def test_twinned_by_fixture(car_mpt):
            raise AssertionError("must not run")

        @pytest.mark.needs_fixtures("car_3bar.mpt")
        def test_untwinned():
            raise AssertionError("must not run")

        def test_plain():
            pass
    """)
    result = pytester.runpytest("--basetemp", str(tmp_path / "inner"), "-p", "no:cacheprovider", "-rs")
    result.assert_outcomes(passed=1, skipped=1, deselected=2)
    result.stdout.fnmatch_lines(["*2 fixture-backed tests not run*synthetic twin*"])


def test_the_named_twins_really_pass_without_private_fixtures():
    """The static guard above cannot see a twin that skips, xfails or reaches a private fixture through an alias:
    run every twin on its own with no fixtures and no CI budget, and require that none of them skipped."""
    import os
    import subprocess
    import sys

    here = Path(__file__).parent
    ids = sorted({f"tests/{spec.partition('::')[0]}::{spec.partition('::')[2]}" for _, _, spec in _twin_markers()})
    assert ids
    env = {k: v for k, v in os.environ.items() if k not in ("TSMEC_T6811", "CI", "TSMEC_SKIP_BUDGET")}
    env["TSMEC_FIXTURES"] = str(here / "no-such-fixtures-dir")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rs", *ids],
                       cwd=str(here.parent), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    summary = (r.stdout.strip().splitlines() or [""])[-1]
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-1000:]
    assert "skipped" not in summary and "xfailed" not in summary and "deselected" not in summary, summary


def test_with_the_fixtures_present_nothing_is_deselected(pytester, tmp_path, monkeypatch):
    """Both the original and its twin run when the private fixtures exist (only the missing case deselects)."""
    fixtures = tmp_path / "fx"
    fixtures.mkdir()
    (fixtures / "car_3bar.mpt").write_text("x", encoding="utf-8")
    monkeypatch.setenv("TSMEC_FIXTURES", str(fixtures))
    pytester.makeconftest(Path(conftest.__file__).read_text(encoding="utf-8"))
    pytester.makepyfile("""
        import pytest

        @pytest.mark.synth_twin("test_synth_x.py::test_t")
        @pytest.mark.needs_fixtures("car_3bar.mpt")
        def test_twinned():
            pass

        def test_plain():
            pass
    """)
    result = pytester.runpytest("--basetemp", str(tmp_path / "inner"), "-p", "no:cacheprovider")
    result.assert_outcomes(passed=2)
