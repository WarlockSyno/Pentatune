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
