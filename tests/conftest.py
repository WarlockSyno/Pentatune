import os
from pathlib import Path

import pytest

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
