"""The threaded window leaves the process in a state that exits cleanly (S7 slice 4a; design 8.5, 8.7, 8.10).

A worker QThread still running when the interpreter exits aborts the process ("QThread: Destroyed while thread is
still running", SIGABRT, 134 on Linux). Each case runs `tests/hw_gui_exit_case.py` in a child process: the real
window, threaded, connected to the simulator, then one way of leaving. Windows and macOS were not run.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

CASE = Path(__file__).with_name("hw_gui_exit_case.py")
BACKSTOP_S = 120        # a hung child fails the test instead of the run; never reached when it passes


def _run(case: str, tmp_path):
    env = dict(os.environ, TSMEC_SETTINGS=str(tmp_path / "settings.ini"), TSMEC_REPORTS=str(tmp_path / "reports"))
    return subprocess.run([sys.executable, str(CASE), case], env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=BACKSTOP_S)


@pytest.mark.parametrize("case", ["close", "close-raises", "quit",
                                  pytest.param("quit-busy", marks=pytest.mark.slow),   # waits out a real
                                                                                       # busy-loop timeout, ~15 s (#56)
                                  "quit-commit", "delete", "end", "panic", "panic-end"])
def test_the_process_exits_cleanly(case, tmp_path):
    p = _run(case, tmp_path)
    assert "connected" in p.stdout and "script end" in p.stdout, (p.stdout, p.stderr[-800:])
    assert p.returncode == 0, (case, p.returncode, p.stderr[-800:])
    if case == "close-raises":      # the failure path really ran: the exception came out of closeEvent
        assert "injected: _save_window failed" in p.stdout, (p.stdout, p.stderr[-800:])
    if case.startswith("panic"):    # the bank switch really ran on the worker before the way out
        assert "panicked" in p.stdout, (p.stdout, p.stderr[-800:])
