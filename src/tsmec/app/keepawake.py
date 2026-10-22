"""Keep the laptop from sleeping while logging or connected to the car.

Windows: SetThreadExecutionState. Linux: a `systemd-inhibit` child process.
macOS: `caffeinate -w <our pid>`. If none is available it quietly does nothing
(`active` stays False and `how` says why).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

from .. import proc

ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002


class KeepAwake:
    def __init__(self):
        self.reasons: set[str] = set()
        self.proc = None
        self.active = False
        self.how = ""

    def hold(self, reason: str) -> None:
        self.reasons.add(reason)
        if not self.active:
            self._on()

    def release(self, reason: str) -> None:
        self.reasons.discard(reason)
        if not self.reasons and self.active:
            self._off()

    def _on(self):
        if os.environ.get("TSMEC_KEEPAWAKE") == "0":    # tests
            self.how = "turned off"
            return
        try:
            if sys.platform == "win32":
                import ctypes
                ok = ctypes.windll.kernel32.SetThreadExecutionState(
                    ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
                self.active, self.how = bool(ok), "Windows execution state"
            elif sys.platform == "darwin" and shutil.which("caffeinate"):
                self.proc = proc.popen_tool(["caffeinate", "-dis", "-w", str(os.getpid())])
                self.active, self.how = True, "caffeinate"
            elif shutil.which("systemd-inhibit"):
                self.proc = proc.popen_tool(
                    ["systemd-inhibit", "--what=idle:sleep", "--who=Pentatune", "--why=Logging the car",
                     "sleep", "infinity"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.active, self.how = True, "systemd-inhibit"
            else:
                self.how = "no sleep blocker found on this system"
        except Exception as e:   # no D-Bus, sandbox: logging still works
            self.active, self.how = False, f"couldn't block sleep: {e}"

    def _off(self):
        try:
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
            if self.proc is not None:
                self.proc.terminate()
                self.proc.wait(timeout=2)
        except Exception:       # best-effort stop of the helper process; nothing depends on it
            pass
        self.proc = None
        self.active = False


AWAKE = KeepAwake()
