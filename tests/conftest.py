import os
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


def pytest_configure(config):
    global _RUN_TMP
    config.addinivalue_line("markers", "slow: takes minutes; skipped unless --full / TSMEC_FULL=1")
    if config.option.basetemp is None:
        root = Path(os.environ.get("TSMEC_TEST_TMP") or Path.home() / ".cache" / "pentatune" / "pytest")
        root.mkdir(parents=True, exist_ok=True)
        _RUN_TMP = Path(tempfile.mkdtemp(prefix="run-", dir=root))
        config.option.basetemp = _RUN_TMP
        # code under test (onerom, firmware, golden) calls tempfile.mkdtemp() directly; keep that
        # and child processes off /tmp too
        # (a sibling, not inside basetemp: pytest wipes basetemp when it starts using it)
        global _SYS_TMP
        scratch = _SYS_TMP = root / (_RUN_TMP.name + "-sys")
        scratch.mkdir()
        os.environ["TMPDIR"] = str(scratch)
        tempfile.tempdir = str(scratch)


def pytest_sessionfinish(session, exitstatus):
    # keep the tree when something failed so the files can be inspected
    if _RUN_TMP is not None and exitstatus == 0:
        shutil.rmtree(_RUN_TMP, ignore_errors=True)
        shutil.rmtree(_SYS_TMP, ignore_errors=True)


def pytest_collection_modifyitems(config, items):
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


def _missing_fixture(exc: BaseException) -> str | None:
    name = getattr(exc, "filename", None)
    if isinstance(exc, FileNotFoundError) and name and Path(name).name in PRIVATE:
        return Path(name).name
    return None


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_setup(item):
    outcome = yield
    _skip_if_missing(outcome)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    outcome = yield
    _skip_if_missing(outcome)


def _skip_if_missing(outcome):
    if outcome.excinfo and (name := _missing_fixture(outcome.excinfo[1])):
        outcome.force_exception(pytest.skip.Exception(f"{name} not in {FIX} (see tests/conftest.py)"))


@pytest.fixture
def car_mpt(tmp_path):
    """A writable copy of the car's current 3-bar calibration."""
    p = tmp_path / "car.mpt"
    p.write_bytes((FIX / "car_3bar.mpt").read_bytes())
    return p


@pytest.fixture(params=["crlf", "lf"])
def synth_mpt(tmp_path, request):
    """A writable synthetic .mpt (tests/synth.py): invented data, needs no private fixture.
    Runs once with CRLF line ends (as MP Tuner writes them) and once with LF."""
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


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    """A test module that reads a private fixture at import time is skipped, not an error."""
    outcome = yield
    rep = outcome.get_result()
    text = str(rep.longrepr) if rep.failed else ""
    if "FileNotFoundError" in text and (name := next((n for n in PRIVATE if n in text), None)):
        rep.outcome = "skipped"
        rep.longrepr = (str(collector.path), 0, f"Skipped: {name} not in {FIX} (see tests/conftest.py)")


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
