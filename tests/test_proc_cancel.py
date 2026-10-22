"""`proc.run_tool(cancel=...)`: another thread can kill the child (S7 slice 3, design 2.7 point 3).

Real child processes (`sys.executable`) that block on an Event nobody sets, so only a kill can end them. No
sleeps and no timing assertions: the caller waits on `token.attached` (the child exists) and joins with a long
failure backstop. Windows-safe: `terminate()` and `kill()` only, no signals.
"""
import subprocess
import sys
import threading

import pytest

from tsmec import proc

BACKSTOP = 60
BLOCKED_CHILD = [sys.executable, "-c", "import threading; threading.Event().wait()"]


def _in_thread(fn):
    out = []

    def run():
        try:
            out.append(fn())
        except BaseException as e:
            out.append(e)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, out


# ------------------------------------------------------------------ run_tool with a cancel token
def test_cancel_kills_a_blocked_child_unblocks_the_caller_and_leaves_no_zombie(monkeypatch):
    token = proc.CancelToken()
    terminated = threading.Event()
    real_terminate = proc._terminate
    monkeypatch.setattr(proc, "_terminate", lambda p: (terminated.set(), real_terminate(p))[1])
    t, out = _in_thread(lambda: proc.run_tool(BLOCKED_CHILD, cancel=token))
    assert token.attached.wait(BACKSTOP)
    token.cancel()
    assert terminated.wait(BACKSTOP)              # direct cancel, not just the later kill escalation
    t.join(BACKSTOP)
    alive = t.is_alive()
    if alive:
        token.process.kill()
        t.join(BACKSTOP)
    assert not alive and not t.is_alive() and isinstance(out[0], subprocess.CompletedProcess)
    assert out[0].returncode != 0 and token.cancelled
    assert token.process.returncode is not None         # reaped by run_tool itself


def test_cancelling_before_the_child_exists_still_kills_it_once_started(monkeypatch):
    token = proc.CancelToken()
    terminated = threading.Event()
    real_terminate = proc._terminate
    monkeypatch.setattr(proc, "_terminate", lambda p: (terminated.set(), real_terminate(p))[1])
    token.cancel()
    t, out = _in_thread(lambda: proc.run_tool(BLOCKED_CHILD, cancel=token, kill_grace=60.0))
    assert token.attached.wait(BACKSTOP)
    assert terminated.wait(BACKSTOP)              # the late attach consumes the pre-start cancel
    t.join(BACKSTOP)
    alive = t.is_alive()
    if alive:
        token.process.kill()
        t.join(BACKSTOP)
    assert not alive and not t.is_alive() and out[0].returncode != 0


def test_a_plain_threading_event_is_also_a_cancel_seam(monkeypatch):
    cancel = threading.Event()
    started = threading.Event()
    child = []
    real_popen = subprocess.Popen

    def popen(*a, **kw):
        p = real_popen(*a, **kw)
        child.append(p)
        started.set()
        return p

    monkeypatch.setattr(subprocess, "Popen", popen)
    t, out = _in_thread(lambda: proc.run_tool(BLOCKED_CHILD, cancel=cancel))
    assert started.wait(BACKSTOP)
    cancel.set()
    t.join(BACKSTOP)
    alive = t.is_alive()
    if alive:
        child[0].kill()
        t.join(BACKSTOP)
    assert not alive and not t.is_alive() and out[0].returncode != 0


def test_a_child_that_survives_terminate_is_killed_after_the_grace(monkeypatch):
    monkeypatch.setattr(subprocess.Popen, "terminate", lambda self: None)     # a child that ignores SIGTERM
    token = proc.CancelToken()
    t, out = _in_thread(lambda: proc.run_tool(BLOCKED_CHILD, cancel=token, kill_grace=0.0))
    assert token.attached.wait(BACKSTOP)
    token.cancel()
    t.join(BACKSTOP)
    alive = t.is_alive()
    if alive:
        token.process.kill()
        t.join(BACKSTOP)
    assert not alive and not t.is_alive() and out[0].returncode != 0 and token.process.returncode is not None


def test_a_token_changes_nothing_for_a_child_that_finishes_by_itself():
    argv = [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"]
    plain = proc.run_tool(argv)
    tok = proc.CancelToken()
    withtok = proc.run_tool(argv, cancel=tok)
    assert (plain.returncode, plain.stdout, plain.stderr) == (withtok.returncode, withtok.stdout, withtok.stderr)
    assert withtok.returncode == 3 and not tok.cancelled
    tok.cancel()                                        # after the child is gone: harmless


def test_the_timeout_still_applies_with_a_token_and_the_child_is_reaped():
    tok = proc.CancelToken()
    with pytest.raises(subprocess.TimeoutExpired):
        proc.run_tool(BLOCKED_CHILD, timeout=0.3, cancel=tok)
    assert tok.process.returncode is not None


# ------------------------------------------------------------------ a grandchild that keeps the pipes open
GRANDCHILD_HOLDS_PIPES = [sys.executable, "-c",
                          "import subprocess, sys, threading; "
                          "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)']); "
                          "threading.Event().wait()"]


@pytest.mark.skipif(sys.platform == "win32", reason="on Windows subprocess.run itself waits for a grandchild that "
                    "holds the pipes after a kill (it calls communicate()), so there is nothing to match; "
                    "measured on windows-latest CI: 8 s")
def test_a_timeout_does_not_wait_for_a_grandchild_that_holds_the_pipes_open():
    """Review of S7 slice 3: subprocess.run does not block on such a grandchild after a kill; neither may we.
    The 8 s grandchild is a failure backstop only: the fixed path returns after about a second."""
    import time
    t0 = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        proc.run_tool(GRANDCHILD_HOLDS_PIPES, timeout=0.5, cancel=proc.CancelToken())
    assert time.monotonic() - t0 < 6.0


@pytest.mark.skipif(sys.platform == "win32", reason="on Windows subprocess.run itself waits for a grandchild that "
                    "holds the pipes after a kill (it calls communicate()), so there is nothing to match; "
                    "measured on windows-latest CI: 8 s")
def test_a_cancel_does_not_wait_for_a_grandchild_that_holds_the_pipes_open():
    import time
    token = proc.CancelToken()
    t, out = _in_thread(lambda: proc.run_tool(GRANDCHILD_HOLDS_PIPES, cancel=token, kill_grace=0.2))
    assert token.attached.wait(BACKSTOP)
    t0 = time.monotonic()
    token.cancel()
    t.join(BACKSTOP)
    assert not t.is_alive() and isinstance(out[0], subprocess.CompletedProcess)
    assert time.monotonic() - t0 < 6.0
