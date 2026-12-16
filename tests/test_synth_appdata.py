"""Where Pentatune keeps its reports, logs and crash reports: the per-user data root,
the $TSMEC_REPORTS override, and the one-time migration of the old home folders (ticket 31)."""
import logging
import sys
from pathlib import Path

import pytest

from tsmec import appdata


@pytest.fixture(autouse=True)
def _fake_home(monkeypatch, tmp_path):
    """A fake home and a clean env for every test: nothing is ever written to the real one."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for var in ("TSMEC_REPORTS", "XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path


def test_linux_default_is_the_xdg_data_root(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert appdata.data_root() == tmp_path / "xdg" / "pentatune"
    assert appdata.reports_dir() == tmp_path / "xdg" / "pentatune" / "reports"
    assert appdata.reports_dir().is_dir()


def test_linux_default_without_xdg(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert appdata.data_root() == tmp_path / ".local" / "share" / "pentatune"
    assert appdata.logs_dir() == tmp_path / ".local" / "share" / "pentatune" / "logs"
    assert appdata.crashes_dir() == tmp_path / ".local" / "share" / "pentatune" / "crashes"


def test_windows_default_is_localappdata(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    assert appdata.data_root() == tmp_path / "appdata" / "Pentatune"
    assert appdata.reports_dir() == tmp_path / "appdata" / "Pentatune" / "Reports"
    assert appdata.logs_dir() == tmp_path / "appdata" / "Pentatune" / "Logs"
    assert appdata.crashes_dir() == tmp_path / "appdata" / "Pentatune" / "Crashes"


def test_macos_default_is_application_support(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert appdata.data_root() == tmp_path / "Library" / "Application Support" / "Pentatune"
    assert appdata.reports_dir() == tmp_path / "Library" / "Application Support" / "Pentatune" / "Reports"


def test_tsme_reports_env_override_wins_and_moves_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("TSMEC_REPORTS", str(tmp_path / "elsewhere"))
    old = tmp_path / "T-SMEC Suite reports"
    old.mkdir()
    (old / "logger-check.txt").write_text("r", encoding="utf-8")
    assert appdata.reports_dir() == tmp_path / "elsewhere"
    assert appdata.reports_dir().is_dir()
    assert (old / "logger-check.txt").exists()      # untouched: the override migrates nothing


def test_migration_moves_both_old_folders_and_leaves_nothing_behind(tmp_path, caplog):
    legacy = tmp_path / "T-SMEC Suite reports"
    legacy.mkdir()
    (legacy / "logger-check.txt").write_text("a", encoding="utf-8")
    other = tmp_path / "Pentatune reports"
    other.mkdir()
    (other / "crash-1.txt").write_text("b", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="tsmec.appdata"):
        d = appdata.reports_dir()
    assert (d / "logger-check.txt").read_text(encoding="utf-8") == "a"
    assert (d / "crash-1.txt").read_text(encoding="utf-8") == "b"
    assert not any(legacy.iterdir()) and not any(other.iterdir())    # moved, not copied
    assert any("T-SMEC Suite reports" in r.getMessage() for r in caplog.records)
    assert any("Pentatune reports" in r.getMessage() for r in caplog.records)   # one line per folder


def test_migration_is_not_repeated(tmp_path):
    legacy = tmp_path / "Pentatune reports"
    legacy.mkdir()
    (legacy / "old.txt").write_text("a", encoding="utf-8")
    d = appdata.reports_dir()
    assert (d / "old.txt").exists()
    (legacy / "new.txt").write_text("b", encoding="utf-8")           # saved there after the move
    d2 = appdata.reports_dir()
    assert d2 == d
    assert (legacy / "new.txt").exists() and not (d2 / "new.txt").exists()


def test_failed_move_keeps_the_old_folder(tmp_path, monkeypatch, caplog):
    legacy = tmp_path / "T-SMEC Suite reports"
    legacy.mkdir()
    (legacy / "aaa-gone.txt").write_text("x", encoding="utf-8")
    (legacy / "zzz-keep.txt").write_text("y", encoding="utf-8")
    real_move = appdata.shutil.move

    def boom(src, dst):
        if src.endswith("aaa-gone.txt"):
            raise OSError("disk on fire")
        return real_move(src, dst)

    monkeypatch.setattr(appdata.shutil, "move", boom)
    with caplog.at_level(logging.WARNING, logger="tsmec.appdata"):
        d = appdata.reports_dir()
    assert (legacy / "aaa-gone.txt").exists()        # the failing file stayed put
    assert (legacy / "zzz-keep.txt").exists()        # and nothing after it was moved either
    assert not (d / "aaa-gone.txt").exists()
    assert any("could not move" in r.getMessage() for r in caplog.records)


def test_event_log_goes_to_the_logs_folder():
    from tsmec.app import eventlog
    assert eventlog.EventLog().folder() == appdata.logs_dir()


def test_crash_reports_go_to_the_crashes_folder():
    from tsmec.app import crash
    try:
        raise ValueError("boom")
    except ValueError:
        p = crash.write_report(*sys.exc_info())
    assert p.parent == appdata.crashes_dir()
    assert p.name.startswith("crash-") and p.exists()
