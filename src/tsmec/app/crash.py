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
    from .. import appdata
    folder = folder or appdata.crashes_dir()
    p = folder / f"crash-{datetime.now():%Y%m%d-%H%M%S}.txt"
    p.write_text(report_text(exc_type, exc, tb), encoding="utf-8")
    if not p.is_file() or p.stat().st_size == 0:
        # The dialog only ever claims a save after this function returns, so "returned" must mean
        # the report is really on disk (windows-smoke #60: a VM with a half-provisioned profile
        # showed the saved-path dialog while nothing was there). Raise instead of lying.
        raise OSError(f"the crash report did not land at {p}")
    return p


def install(parent_getter=lambda: None) -> None:
    """Route uncaught exceptions (including ones in Qt slots) to a report and a message."""
    def dialog(text: str) -> None:
        try:
            from PySide6.QtWidgets import QMessageBox
            box = QMessageBox(QMessageBox.Warning, "Something went wrong", text,
                              QMessageBox.Ok, parent_getter())
            box.open()          # not exec(): never block inside the failing slot
        except Exception:       # the crash dialog must never raise inside the excepthook
            pass

    def hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        try:
            path = write_report(exc_type, exc, tb)
        except Exception as e:  # no report on disk: say so plainly, never claim it was saved (#60)
            sys.__excepthook__(exc_type, exc, tb)
            dialog(f"{exc_type.__name__}: {exc}\n\nThe app should keep working, but save your tune. "
                   f"The report could NOT be saved ({e}).\n\nPlease describe what you were doing "
                   f"when this happened and send it to get it fixed.")
            return
        sys.__excepthook__(exc_type, exc, tb)
        dialog(f"{exc_type.__name__}: {exc}\n\nThe app should keep working, but save your tune. "
               f"A report was saved to:\n{path}\n\nSend that file to get it fixed.")
    sys.excepthook = hook
