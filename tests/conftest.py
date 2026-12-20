import os
import sys
import shutil
import tempfile
from pathlib import Path

import pytest

# --- stable temp root ---------------------------------------------------------------------
# pytest keeps its tmp_path tree under the system temp dir (/tmp/pytest-of-<user>). On the
# desktop test host /tmp was found root-owned mode 755 (not the sticky 1777) with that tree gone
# mid-run, which turned 341 tests into FileNotFoundError errors. Runs now use a private per-run
# base under TSMEC_TEST_TMP (default ~/.cache/pentatune/pytest), unless --basetemp is given.
_RUN_TMP: Path | None = None
_SYS_TMP: Path | None = None


def pytest_addoption(parser):
    parser.addoption("--full", action="store_true", default=bool(os.environ.get("TSMEC_FULL")),
                     help="also run tests marked slow (or set TSMEC_FULL=1)")


@pytest.fixture(autouse=True)
def _force_legacy_inline_hardware_mode(monkeypatch):
    """Keep pre-S7 GUI characterisation tests synchronous; threaded tests opt in explicitly."""
    monkeypatch.setenv("TSMEC_HW_THREADED", "0")


def pytest_configure(config):
    global _RUN_TMP, _SYS_TMP
    config.addinivalue_line("markers", "slow: takes minutes; skipped unless --full / TSMEC_FULL=1")
    config.addinivalue_line("markers", "synth_twin(*nodes): this fixture-backed test is covered by the named tests on the \
synthetic tune (file::test under tests/); deselected, not skipped, when the private fixtures are missing")
    config.addinivalue_line("markers", "needs_fixtures(*names): skipped, with the reason, unless the named private "
                                       "fixtures (all of them when none are named) are present; see tests/conftest.py")
    if config.option.basetemp is None:
        root = Path(os.environ.get("TSMEC_TEST_TMP") or Path.home() / ".cache" / "pentatune" / "pytest")
        root.mkdir(parents=True, exist_ok=True)
        _RUN_TMP = Path(tempfile.mkdtemp(prefix="run-", dir=root))
        config.option.basetemp = _RUN_TMP
        # code under test (onerom, firmware, golden) calls tempfile.mkdtemp() directly; keep that
        # and child processes off /tmp too
        # (a sibling, not inside basetemp: pytest wipes basetemp when it starts using it)
        scratch = _SYS_TMP = root / (_RUN_TMP.name + "-sys")
        scratch.mkdir()
        os.environ["TMPDIR"] = str(scratch)
        tempfile.tempdir = str(scratch)
    elif getattr(config, "workerinput", None) is not None:
        # a pytest-xdist worker: pytest already gave it a per-worker basetemp (basetemp/popen-gwN),
        # but the controller's TMPDIR redirect above never ran there — give the worker its own
        # scratch sibling so code under test that calls tempfile.mkdtemp() directly stays off /tmp too
        root = Path(os.environ.get("TSMEC_TEST_TMP") or Path.home() / ".cache" / "pentatune" / "pytest")
        scratch = _SYS_TMP = root / f"{config.workerinput['workerid']}-sys"
        scratch.mkdir(parents=True, exist_ok=True)
        os.environ["TMPDIR"] = str(scratch)
        tempfile.tempdir = str(scratch)


# --- CI skip budget -------------------------------------------------------------------------
# CI never has the private fixtures (by decision), so a green CI run skips every fixture-backed test. That
# is fine as long as the number only goes down: with CI=true the run FAILS when more tests skip than this.
# 288 is what the full suite skips with no fixtures at the commit that introduced the guard (measured:
# `TSMEC_FIXTURES=/nonexistent pytest -rs`), so a new fixture-dependent test, or a test that starts
# skipping for another reason, fails CI until its author either ports it to tests/synth.py or raises
# the number here on purpose, in the same change. Lower it whenever tests are ported off the fixtures.
# TSMEC_SKIP_BUDGET overrides it for one run. It is a ceiling, not a target: fewer skips always pass.
# 288 = skips with ASxxxx installed (fixtures absent); +2 for the two test_asxxxx_warnings tests that skip when
# as6811/aslink are not on PATH, which is the case on the CI runners (measured: 290 on ubuntu-22.04).
# Windows measured 291 (one more: the POSIX-only directory fsync test in test_review_leftovers), +2 for the two
# grandchild-holds-the-pipes tests in test_proc_cancel, which skip there (subprocess.run itself waits).
# A test marked synth_twin is deselected, not skipped, without fixtures (see pytest_collection_modifyitems), so
# it no longer counts here: porting a test means writing its twin on tests/synth.py and marking the original.
# Budget history (measured no-fixtures skips on the dev box with ASxxxx; Linux CI = measured + 2, Windows = measured + 5):
#   274 measured: tests/test_rules.py (14) now deselected, their synth twins run (290 / 293 before).
#   260 measured: tests/test_cli.py (15 of its 18; faults, channels, bin need the ASM/BIN, the PTTIME/ramp view split into its own fixture-only test) deselected, twins in test_synth_cli.py run.
#   241 measured: test_cal (6 of 7), test_convert (4 of 5), test_tabletools (9 of 10) deselected; new twins in test_synth_tabletools.py (cell maths, copy tables) and test_synth_fuel.py.
#   222 measured: test_dialogs (11) and 8 of test_cal_review deselected; twins in test_synth_dialogs.py and test_synth_cal_review.py (the Ostrich simulator tests there need the car BIN).
#   210 measured: + test_features5 watchdog and snapshots (6), test_units pressure/step (2), test_parity lookup/model code/notes/group notes (4); twins in test_synth_features/units/meta.py.
#   203 measured: + 7 test_app_smoke GUI tests (3 twinned with test_synth_app.py, 4 with new test_synth_app_tools.py).
#   193 measured: + 10 test_round15 tests (locks, ramp/weighted nudge, hits, partial restore, rounding, live keys, correction view, log hits, WOT trigger); twins in test_synth_round15.py.
#   210 measured: + tests/test_tgtidl_channel.py TgtIdl pin (1 fixture-backed skip; ticket 09).
#   211 measured: + tests/test_injpw_channel.py InjPW scale (1 fixture-backed skip; ticket 11; the override
#     mechanism test in that file needs no fixtures).
#   213 measured: + tests/test_replay_check.py (2 fixture-backed skips: the emulator replay check against the real
#     firmware, ticket 29; the harness logic is covered by test_synth_replay_check.py with an injected emulator run).
#   214 measured: + tests/test_log_presets.py Idle-preset-vs-real-channel-table (1 fixture-backed skip; ticket 09;
#     every other test in that file runs on in-code channels, no fixtures).
#   215 measured: + test_hw_threaded_exit "quit-busy" marked slow (ticket 56; the only newly-slow test that still
#     runs without fixtures - the other five #56 slow marks skip or deselect without fixtures anyway, so the
#     count is unchanged for them).
#   219 / 222: + the four archive-backed tests in tests/test_golden_platforms.py (ticket 06): the T3 / T3 II
#     released-BIN rebuild, the planted-change + tampered-BIN pin check, the T-SBEC / T-GLHS consistency sets and the
#     ASxxxx parity over all 15 archive images. They need the extracted turbonator-wiki archive
#     (scripts/fetch_golden_archive.py), which CI cannot have; measured: 4 skips with TSMEC_FIXTURES=/nonexistent.
#     Everything else in that ticket (registry, harness, fetch script, check_all gates) runs on invented data.
CI_SKIP_BUDGET = 222 if sys.platform == "win32" else 219


def skip_budget_verdict(skipped: int, env=os.environ) -> str | None:
    """The failure message when a CI run skipped more tests than the budget; None otherwise."""
    if str(env.get("CI", "")).lower() not in ("true", "1"):
        return None
    try:
        budget = int(env.get("TSMEC_SKIP_BUDGET", CI_SKIP_BUDGET))
    except ValueError:
        budget = CI_SKIP_BUDGET
    if skipped <= budget:
        return None
    return (f"{skipped} tests skipped, more than the CI skip budget of {budget} (CI_SKIP_BUDGET in tests/conftest.py). "
            f"Port the new skip to tests/synth.py, or raise the budget in the same change if it is deliberate "
            f"(pytest -rs lists every skip).")


def enforce_skip_budget(session) -> None:
    if getattr(session.config, "workerinput", None) is not None:
        return  # a pytest-xdist worker only saw its own subset; the controller counts every worker's skips
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    msg = skip_budget_verdict(len(getattr(reporter, "stats", {}).get("skipped", [])))
    if msg:
        print(f"\nERROR: {msg}")
        if session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter):
    """The twinned-deselected count. Prints in serial runs; under pytest-xdist it stays silent (each
    worker deselects the whole suite's twins itself, so a per-worker count would repeat and never
    total honestly) - the same summary gap the suite had before it supported xdist."""
    if getattr(terminalreporter.config, "workerinput", None) is not None:
        return
    if _TWINNED:
        terminalreporter.write_line(f"{len(_TWINNED)} fixture-backed tests not run (private fixtures missing); each has a "
                                    f"synthetic twin that runs in a full run (marker synth_twin; a -k or node-id selection may skip it)")


def pytest_sessionfinish(session, exitstatus):
    enforce_skip_budget(session)
    exitstatus = session.exitstatus
    # keep the trees when something failed so the files can be inspected
    if exitstatus == 0:
        if _RUN_TMP is not None:
            shutil.rmtree(_RUN_TMP, ignore_errors=True)
        if _SYS_TMP is not None:
            shutil.rmtree(_SYS_TMP, ignore_errors=True)


# Fixture-backed tests that have a synthetic twin (marker synth_twin("test_synth_x.py::test_name", ...)) are
# deselected, not skipped, when the private fixtures are missing: the twin runs the same behaviour on the
# invented tune, and with the fixtures both run. The count is printed in the terminal summary, and
# tests/test_ci_skip_guard.py checks that every named twin exists and needs no private fixture.
_TWINNED: list = []


def fixture_names_needed(item) -> tuple | None:
    """The private fixtures a test needs (all of PRIVATE for an unnamed needs_fixtures), None when it needs none."""
    m = item.get_closest_marker("needs_fixtures")
    if m:
        return tuple(m.args)
    if "car_mpt" in getattr(item, "fixturenames", ()):
        return ("car_3bar.mpt",)
    return None


def pytest_collection_modifyitems(config, items):
    kept = []
    _TWINNED.clear()
    for item in items:
        names = fixture_names_needed(item)
        missing = missing_fixtures(*names) if names is not None else []
        if missing and item.get_closest_marker("synth_twin"):
            _TWINNED.append(item)
            continue
        kept.append(item)
        if missing and item.get_closest_marker("needs_fixtures"):
            item.add_marker(pytest.mark.skip(reason=_missing_reason(missing)))
    if _TWINNED:
        config.hook.pytest_deselected(items=list(_TWINNED))
        items[:] = kept
    if config.option.full:
        return
    skip = pytest.mark.skip(reason="slow test: run with --full (or TSMEC_FULL=1)")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip)

# The T-SMEC firmware source, stock templates and the car's tune/BIN that many tests run against
# are not ours to publish, so they are kept out of the repository (.gitignore). Put copies in
# tests/fixtures/ or point TSMEC_FIXTURES at a folder holding them; without them, the tests that
# need them are skipped.
FIX = Path(os.environ.get("TSMEC_FIXTURES") or Path(__file__).parent / "fixtures")
PRIVATE = ("T-SMEC_v19.asm", "car_3bar.mpt", "car_3bar.bin", "protect.tpl", "protect_ram.asm")


def missing_fixtures(*names: str) -> list[str]:
    """The named private fixtures (all of PRIVATE when none are named) that are not in FIX."""
    return [n for n in (names or PRIVATE) if not (FIX / n).exists()]


def _missing_reason(missing: list[str]) -> str:
    return f"needs private fixture(s) {', '.join(missing)} (not in {FIX}; see tests/conftest.py)"


def skip_without_fixtures(*names: str) -> None:
    """Explicit skip for a test, fixture or module that needs private fixtures. Call it before reading one;
    a read that fails after this check is a real failure, never a skip."""
    if missing := missing_fixtures(*names):
        pytest.skip(_missing_reason(missing), allow_module_level=True)


@pytest.fixture
def car_mpt(tmp_path):
    """A writable copy of the car's current 3-bar calibration. Skips up front when it is not there."""
    skip_without_fixtures("car_3bar.mpt")
    p = tmp_path / "car.mpt"
    p.write_bytes((FIX / "car_3bar.mpt").read_bytes())
    return p


@pytest.fixture(params=["crlf", "lf"])
def synth_mpt(tmp_path, request):
    """A writable synthetic .mpt (tests/synth.py): invented data, needs no private fixture.
    Runs once with CRLF line ends (as MPTune writes them) and once with LF."""
    import synth
    return synth.write_synth_mpt(tmp_path / "synth.mpt", synth.CRLF if request.param == "crlf" else synth.LF)


@pytest.fixture
def synth_lf(tmp_path):
    """The synthetic .mpt with LF line ends only, for tests that do not care about the newline."""
    import synth
    return synth.write_synth_mpt(tmp_path / "synth.mpt", synth.LF)


@pytest.fixture(autouse=True)
def _private_settings(tmp_path, monkeypatch):
    """Keep the app's QSettings out of the real registry / ~/.config."""
    monkeypatch.setenv("TSMEC_SETTINGS", str(tmp_path / "tsmec-settings.ini"))
    monkeypatch.setenv("TSMEC_REPORTS", str(tmp_path / "reports"))   # event log, crash reports
    monkeypatch.setenv("TSMEC_KEEPAWAKE", "0")
    monkeypatch.setenv("TSMEC_PORTWATCH", "0")    # no real serial ports scanned


@pytest.fixture(autouse=True)
def _no_modal_boxes(monkeypatch):
    """A message box nobody patched would block the test run forever (offscreen, nobody to click).
    Record it instead and answer No / OK. Tests that care patch QMessageBox themselves."""
    try:
        from PySide6.QtWidgets import QMessageBox
    except ImportError:
        yield []
        return
    shown = []
    for name, answer in (("information", QMessageBox.Ok), ("warning", QMessageBox.Ok),
                         ("critical", QMessageBox.Ok), ("question", QMessageBox.No)):
        monkeypatch.setattr(QMessageBox, name,
                            staticmethod(lambda *a, _n=name, _r=answer, **k: shown.append((_n, a[2] if len(a) > 2 else "")) or _r))
    yield shown


# --- one QApplication for the whole session, torn down in a defined order ------------------
# Each GUI test file used to build its own QApplication inside a function-scoped fixture and let
# Python drop it. Widgets that outlived that wrapper were then destroyed a second time by PySide's
# atexit hook (PySide::destroyQCoreApplication -> Shiboken visitAllPyObjects -> ~QObject), which
# died with SIGBUS (exit 135) after the summary, or mid-run with phantom errors (ticket 11).
# Holding the app here and clearing widgets before it goes keeps the atexit hook with nothing
# dangling to visit. Test files keep their own qapp fixtures; they find this instance.
@pytest.fixture(scope="session", autouse=True)
def _session_qapp():
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        yield None
        return
    app = QApplication.instance() or QApplication([])
    yield app
    import gc
    from PySide6.QtCore import QCoreApplication, QEvent
    for w in QApplication.topLevelWidgets():
        w.close()
        w.deleteLater()
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    gc.collect()
