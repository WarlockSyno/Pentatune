"""One place that starts external programs (the assembler, the onerom tool, the sleep blocker).

Every call is an argv list (never a shell). On Windows `CREATE_NO_WINDOW` stops a windowed app
flashing a console for each call; output is decoded as UTF-8 with replacement, so a tool that
prints a byte the locale code page cannot decode no longer raises UnicodeDecodeError.
"""
from __future__ import annotations

import subprocess

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # 0 off Windows


def run_tool(argv, *, cwd=None, timeout=None) -> subprocess.CompletedProcess:
    """Run `argv`, capture stdout and stderr as text. Raises OSError / TimeoutExpired as subprocess.run does."""
    return subprocess.run(list(argv), cwd=cwd, timeout=timeout, capture_output=True,
                          encoding="utf-8", errors="replace", creationflags=NO_WINDOW)


def popen_tool(argv, **kw) -> subprocess.Popen:
    """Start a long-lived helper (no output capture unless `kw` asks) without a console window."""
    kw.setdefault("creationflags", NO_WINDOW)
    return subprocess.Popen(list(argv), **kw)
