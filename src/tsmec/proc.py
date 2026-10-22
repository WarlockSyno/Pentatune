"""One place that starts external programs (the assembler, the onerom tool, the sleep blocker).

Every call is an argv list (never a shell). On Windows `CREATE_NO_WINDOW` stops a windowed app
flashing a console for each call; output is decoded as UTF-8 with replacement, so a tool that
prints a byte the locale code page cannot decode no longer raises UnicodeDecodeError.
"""
from __future__ import annotations

import subprocess
import threading
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # 0 off Windows


class CancelToken:
    """Lets another thread kill the child a `run_tool(..., cancel=token)` call started (S7 slice 3).

    `cancel()` is safe from any thread, before or after the child exists, and after it has exited. It
    terminates the child at once; `run_tool` escalates to `kill()` if the child is still there `kill_grace`
    seconds later, and reaps it, so no zombie is left and the blocked `communicate` returns. `process` is the
    child once started (for the caller's own bookkeeping), `attached` is set when it exists.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.process: subprocess.Popen | None = None
        self.cancelled = False
        self.attached = threading.Event()
        self.event = threading.Event()     # set by `cancel()`, for a caller that wants to wait on it

    def cancel(self) -> None:
        with self._lock:
            self.cancelled = True
            p = self.process
        self.event.set()
        if p is not None:
            _terminate(p)

    # Event-compatible spelling: callers that do not need the process handle can use `set()`/`is_set()`.
    set = cancel

    def is_set(self) -> bool:
        with self._lock:
            return self.cancelled

    def wait(self, timeout=None) -> bool:
        return self.event.wait(timeout)

    def _attach(self, p: subprocess.Popen) -> None:
        with self._lock:
            self.process = p
            late = self.cancelled
        self.attached.set()
        if late:                        # cancelled before the child existed
            _terminate(p)


def _terminate(p: subprocess.Popen) -> None:
    try:
        p.terminate()
    except OSError:                     # already gone
        pass


def run_tool(argv, *, cwd=None, timeout=None, cancel: CancelToken | threading.Event | None = None,
             kill_grace: float = 2.0) -> subprocess.CompletedProcess:
    """Run `argv`, capture stdout and stderr as text. Raises OSError / TimeoutExpired as subprocess.run does.

    With `cancel`, another thread can end the child early through the token. The call then returns the
    killed child's result as usual (a non-zero code); the caller looks at `cancel.cancelled`. Without it
    this is exactly `subprocess.run`. Only callers whose child may be killed safely pass a token.
    """
    if cancel is None:
        return subprocess.run(list(argv), cwd=cwd, timeout=timeout, capture_output=True,
                              encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    p = subprocess.Popen(list(argv), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    attach = getattr(cancel, "_attach", None)
    if attach is not None:
        attach(p)
    elif cancel.is_set():                 # support a plain threading.Event as the public cancel seam
        _terminate(p)
    start = time.monotonic()
    cancelled_at = None
    try:
        while True:
            try:
                out, err = p.communicate(timeout=_SLICE)
                break
            except subprocess.TimeoutExpired:
                now = time.monotonic()
                if cancel.is_set():
                    if cancelled_at is None:
                        cancelled_at = now
                        if attach is None:          # a plain Event cannot terminate the child itself: do it here,
                            _terminate(p)           # first, so the kill below is only the escalation
                    if p.poll() is not None:        # the child is gone but a grandchild may hold the pipes
                        out, err = _reap(p)
                        break
                    if now - cancelled_at >= kill_grace:
                        p.kill()
                        out, err = _reap(p)
                        break
                if timeout is not None and now - start >= timeout:
                    p.kill()
                    out, err = _reap(p)             # like subprocess.run, the exception carries what was captured
                    raise subprocess.TimeoutExpired(list(argv), timeout, output=out, stderr=err) from None
    except BaseException:
        p.kill()
        p.wait()
        raise
    return subprocess.CompletedProcess(list(argv), p.returncode, out, err)


def _reap(p, grace: float = 1.0):
    """Wait for the killed child and collect its output, but never wait on a grandchild that kept the pipes
    open (`subprocess.run` does not block on those after a kill either): close them and move on."""
    p.wait()
    try:
        return p.communicate(timeout=grace)
    except subprocess.TimeoutExpired:
        for stream in (p.stdout, p.stderr):
            try:
                stream.close()
            except OSError:
                pass
        return "", ""


_SLICE = 0.1        # seconds between looks at the token while a cancellable child runs


def popen_tool(argv, **kw) -> subprocess.Popen:
    """Start a long-lived helper (no output capture unless `kw` asks) without a console window."""
    kw.setdefault("creationflags", NO_WINDOW)
    return subprocess.Popen(list(argv), **kw)
