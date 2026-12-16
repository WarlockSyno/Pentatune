"""Where Pentatune keeps its per-user files: one data root with reports, logs and crashes
sub-folders, plus the one-time migration of the old home-folder locations.

Stdlib only (no Qt), so the CLI (`tsmec.hwcheck`) works without a display. Paths follow the
OS convention: `%LOCALAPPDATA%\\Pentatune` on Windows, `~/Library/Application Support/Pentatune`
on macOS, `$XDG_DATA_HOME/pentatune` (default `~/.local/share/pentatune`) on Linux. The
`$TSMEC_REPORTS` environment variable still overrides where reports go.
"""
from __future__ import annotations

import logging
import os
import shutil
import sys
from pathlib import Path

_log = logging.getLogger(__name__)

REPORTS_ENV = "TSMEC_REPORTS"
LEGACY_REPORT_FOLDERS = ("T-SMEC Suite reports", "Pentatune reports")


def data_root() -> Path:
    """The per-user Pentatune data folder (created only when a sub-folder is asked for)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "Pentatune"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Pentatune"
    base = Path(os.environ["XDG_DATA_HOME"]) if os.environ.get("XDG_DATA_HOME") \
        else Path.home() / ".local" / "share"
    return base / "pentatune"


def _sub(kind: str) -> Path:
    # Windows and macOS folders are conventionally capitalised, Linux (XDG) is not.
    return data_root() / (kind.capitalize() if sys.platform in ("win32", "darwin") else kind)


def reports_path() -> Path:
    """Where reports go, without creating anything: $TSMEC_REPORTS, else <data root>/reports."""
    env = os.environ.get(REPORTS_ENV)
    return Path(env) if env else _sub("reports")


def _prepare(kind: str) -> Path:
    env = os.environ.get(REPORTS_ENV) if kind == "reports" else None
    d = Path(env) if env else _sub(kind)
    if env is None:
        # move the old home folders in before anything is written into the new root
        # (skipped entirely when $TSMEC_REPORTS sends reports somewhere else on purpose)
        migrate_legacy_reports(_sub("reports"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def reports_dir() -> Path:
    """Hardware check reports and WOT trigger pulls (created when missing)."""
    return _prepare("reports")


def logs_dir() -> Path:
    """The event log and anything the Log tab records by default (created when missing)."""
    return _prepare("logs")


def crashes_dir() -> Path:
    """Crash reports (created when missing)."""
    return _prepare("crashes")


def migrate_legacy_reports(target: Path | None = None, home: Path | None = None) -> list[str]:
    """One-time, non-destructive move of the old home-folder report locations into `target`
    (default the reports folder): everything in `~/T-SMEC Suite reports` and
    `~/Pentatune reports` is moved in, nothing is ever deleted, and a folder a move fails on
    is kept whole. Never runs once the new folder exists, so it doesn't drag back files the
    user saved in an old folder afterwards. Returns the names that moved."""
    target = Path(target) if target is not None else reports_path()
    if target.exists():
        return []
    home = Path(home) if home is not None else Path.home()
    moved: list[str] = []
    for name in LEGACY_REPORT_FOLDERS:
        old = home / name
        if not old.is_dir():
            continue
        folder_moved: list[str] = []
        for src in sorted(old.iterdir()):
            try:
                target.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(target / src.name))
            except OSError as e:
                _log.warning("kept ~/%s: could not move %s into %s (%s)", name, src.name, target, e)
                break                  # this folder stays as it is
            folder_moved.append(src.name)
        if folder_moved:
            _log.info("migrated %s from ~/%s into %s (the old folder is left behind)",
                      ", ".join(folder_moved), name, target)
            moved += folder_moved
    return moved
