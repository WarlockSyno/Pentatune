"""Crash reports: an unexpected error is saved to a file (traceback, versions, the last
few things you did) instead of the app just closing, and you're told where it is."""
from __future__ import annotations

import platform
import sys
import traceback
from collections import deque
from datetime import datetime
from pathlib import Path

from .. import APP_NAME, __version__

CRUMBS: deque[str] = deque(maxlen=40)    # last actions, newest last


def crumb(text: str) -> None:
    CRUMBS.append(f"{datetime.now():%H:%M:%S}  {text}")


def report_text(exc_type, exc, tb) -> str:
    try:
        import PySide6
        qt = PySide6.__version__
    except Exception:
        qt = "?"
    lines = [f"{APP_NAME} {__version__} crash report, {datetime.now():%Y-%m-%d %H:%M:%S}",
             f"{platform.platform()}  ·  Python {platform.python_version()}  ·  PySide6 {qt}"
             + ("  ·  frozen build" if getattr(sys, "frozen", False) else ""),
             "", "What happened:", "".join(traceback.format_exception(exc_type, exc, tb)).rstrip(),
             "", "Last actions (oldest first):"]
    lines += [f"  {c}" for c in CRUMBS] or ["  (none recorded)"]
    return "\n".join(lines) + "\n"


def write_report(exc_type, exc, tb, folder: Path | None = None) -> Path:
    from ..hwcheck import reports_dir
    folder = folder or reports_dir()
    p = folder / f"crash-{datetime.now():%Y%m%d-%H%M%S}.txt"
    p.write_text(report_text(exc_type, exc, tb), encoding="utf-8")
    return p


def install(parent_getter=lambda: None) -> None:
    """Route uncaught exceptions (including ones in Qt slots) to a report and a message."""
    def hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        try:
            path = write_report(exc_type, exc, tb)
        except Exception:
            sys.__excepthook__(exc_type, exc, tb)
            return
        sys.__excepthook__(exc_type, exc, tb)
        try:
            from PySide6.QtWidgets import QMessageBox
            box = QMessageBox(QMessageBox.Warning, "Something went wrong",
                              f"{exc_type.__name__}: {exc}\n\nThe app should keep working, but save your tune. "
                              f"A report was saved to:\n{path}\n\nSend that file to get it fixed.",
                              QMessageBox.Ok, parent_getter())
            box.open()          # not exec(): never block inside the failing slot
        except Exception:       # the crash dialog must never raise inside the excepthook; the report file and stderr trace already exist
            pass
    sys.excepthook = hook
