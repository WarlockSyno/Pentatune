"""Run the real firmware's routines against a tune.

The tune is assembled into the firmware with the built-in assembler, then
single routines run on the 68HC11 interpreter with chosen RAM inputs. That
answers "what does the ECU compute from these tables?" with the ECU's own code
rather than a re-implementation.

`spark_check` runs SparkAdvance over an rpm x MAP grid and compares it with
the suite's own timing model (cal/timing.py, which the Tune tab's timing view
uses), so a disagreement shows up either as a bug in the model or a table the
model doesn't know about.

This is routine level: no interrupts, timers or sensor hardware. Inputs are
RAM values you set; a full drive-cycle emulator would need the timer, A/D and
interrupt models on top.
"""
from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..build import asm6811
from ..cal import binimage, timing
from ..cal.parser import CalFile
from ..platform import TSMEC_V19
from .hc11mini import CPU

_ROM_BASE = TSMEC_V19.need_window("rom").start   # image offset 0 (ticket 03)


@dataclass
class RunResult:
    steps: int
    ram: dict[str, int]                     # requested outputs
    writes: list[tuple[str, int]]           # RAM writes, by symbol name where known


class Firmware:
    def __init__(self, asm: str | Path, cal: CalFile):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "cal.mpt"
            p.write_bytes(cal.text().encode("latin-1"))
            res = asm6811.assemble(asm, p)
        self.image = res.image
        self.code_start = _ROM_BASE + len(binimage.cal_bytes(cal))
        self.symbols = res.symbols
        self._lower = {k.lower(): v for k, v in res.symbols.items()}
        self._names = {}
        for k, v in res.symbols.items():
            if v < 0x400:
                self._names.setdefault(v, k)

    def addr(self, name: str) -> int:
        try:
            return self._lower[name.lower()]
        except KeyError:
            raise KeyError(f"no symbol {name} in the firmware") from None

    def routines(self) -> list[str]:
        """Named code labels (past the calibration, not the numbered L1234 / R1234 jump targets)."""
        return sorted(k for k, v in self.symbols.items()
                      if self.code_start <= v < 0xFFC0 and "~" not in k and not re.fullmatch(r"[LR]\d+", k))

    def run(self, routine: str, inputs: dict[str, int], outputs: list[str] = (), max_steps: int = 200_000) -> RunResult:
        cpu = CPU(self.image)
        for name, v in inputs.items():
            cpu.m[self.addr(name)] = v & 0xFF
        steps = cpu.call(self.addr(routine), max_steps)
        writes = [(self._names.get(a, f"{a:#06x}"), v) for a, v in cpu.writes if a < _ROM_BASE]
        return RunResult(steps, {o: cpu.m[self.addr(o)] for o in outputs}, writes)

    # ----- spark -----
    def spark(self, cal: CalFile, full: bool, rpm: float, map_psi: float) -> float:
        """CalculatedSparkAdvance (degrees) from SparkAdvance for a warm engine, no knock, no nitrous."""
        rpm_ax = cal.by_name["GOVNER"].xaxis
        map_ax = cal.by_name["WOTMAP"].xaxis
        flags = self.addr("b4f_OffIdle") | (self.addr("b4f_FullThrottle") if full else 0)
        r = self.run("SparkAdvance_TempAboveTMPSWP", {
            "EngineRpm_HB": rpm_ax.to_raw(min(rpm, rpm_ax.hi)),
            "MapValue": map_ax.to_raw(max(map_ax.lo, min(map_psi, map_ax.hi))),
            "BitFlags_4f": flags, "BitFlags_54": 0, "Timer_OpenLoopFraction": 0,
            "AdaptiveRetardIndex": 0, "NO2Retard": 0}, ["CalculatedSparkAdvance"])
        return r.ram["CalculatedSparkAdvance"] / 2


@dataclass
class SparkCheck:
    rpm: list[float]
    map_psi: list[float]
    firmware: list[list[float]]
    model: list[list[float]]

    @property
    def mismatches(self) -> list[tuple[float, float, float, float]]:
        return [(self.rpm[c], self.map_psi[r], self.firmware[r][c], self.model[r][c])
                for r in range(len(self.map_psi)) for c in range(len(self.rpm))
                if self.firmware[r][c] != self.model[r][c]]


def spark_check(fw: Firmware, cal: CalFile, full: bool = True, rpm_step: float = 500, rpm_max: float = 7000,
                map_lo: float = -14, map_hi: float = 28, map_step: float = 2) -> SparkCheck:
    rpm = [i * rpm_step for i in range(int(rpm_max / rpm_step) + 1)]
    psi = [map_lo + j * map_step for j in range(int((map_hi - map_lo) / map_step) + 1)]
    fwg = [[fw.spark(cal, full, r, p) for r in rpm] for p in psi]
    mdl = [[timing.total_advance(cal, full, r, p) for r in rpm] for p in psi]
    return SparkCheck(rpm, psi, fwg, mdl)
