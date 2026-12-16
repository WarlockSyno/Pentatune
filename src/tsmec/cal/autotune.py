"""Auto tune: correct the fuel tables from wideband AFR, live or from a log.

Each sample is binned to a fuel table by throttle (closed / part / full, as in
`fuel`) and to the nearest point of that table by MAP. A bin's correction is
mean measured AFR / target AFR, so a point running lean (measured above
target) gets more fuel.

Samples are only used when they say something about the base fuel table:

- the engine is warm (coolant at or above `min_coolant`), so warm-up
  enrichment isn't in the reading;
- the throttle has been steady for `settle` samples, so accel enrichment and
  wideband lag aren't either;
- the AFR is plausible (inside `afr_range`; decel fuel cut reads off the
  scale) and rpm is above cranking.

Guards borrowed from TunerStudio's VE Analyze and HP Tuners' filters:

- `lag` (seconds): a wideband reads exhaust that left the cylinder a moment
  ago, so each sample's MAP / throttle / rpm is paired with the AFR logged
  `lag` seconds later. Uses the log's `t` column, or `rate` samples a second.
- `accept`: an extra filter, `row -> bool` (e.g. a compiled filter
  expression); rows it rejects are skipped as "filtered out".
- `max_spread`: a point whose AFR readings scatter more than this (standard
  deviation, AFR) isn't corrected; it needs steadier data.
- `min_samples` and `limit` (the authority per pass) as before.

Nothing is written until `apply()`, which changes all three tables in one undo
step and caps each point at +/- `limit` per pass. Run, apply, run again.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from . import curves, fuel
from .parser import CalFile


@dataclass
class Cell:
    which: str
    point: int
    map_abs: float
    target: float
    afrs: list[float] = field(default_factory=list)
    targets: list[float] = field(default_factory=list)   # the target at each sample's own MAP

    @property
    def samples(self) -> int:
        return len(self.afrs)

    @property
    def measured(self) -> float | None:
        return sum(self.afrs) / len(self.afrs) if self.afrs else None

    @property
    def spread(self) -> float:
        """Standard deviation of the AFR readings."""
        n = len(self.afrs)
        if n < 2:
            return 0.0
        m = sum(self.afrs) / n
        return math.sqrt(sum((a - m) ** 2 for a in self.afrs) / (n - 1))

    @property
    def factor(self) -> float | None:
        m = self.measured
        if m is None:
            return None
        # compare with the target where each sample was taken, not at the cell's centre: the target
        # can ramp across a bin (12.8 at 3 psi to 11.5 at 6 psi)
        t = sum(self.targets) / len(self.targets) if len(self.targets) == len(self.afrs) else self.target
        return m / t


class AutoTune:
    def __init__(self, cal: CalFile, min_samples: int = 10, min_coolant: float = 160.0, settle: int = 5,
                 tps_step: float = 0.08, afr_range: tuple[float, float] = (9.0, 18.0), min_rpm: float = 500,
                 idle_tps: float = 0.9, wot_tps: float = 4.0, limit: float = 0.15, lag: float = 0.0,
                 rate: float = 20.0, max_spread: float = 1.0, accept: Callable[[dict], bool] | None = None):
        self._args = dict(min_samples=min_samples, min_coolant=min_coolant, settle=settle, tps_step=tps_step,
                          afr_range=afr_range, min_rpm=min_rpm, idle_tps=idle_tps, wot_tps=wot_tps, limit=limit,
                          lag=lag, rate=rate, max_spread=max_spread, accept=accept)
        self.cal = cal
        self.min_samples, self.min_coolant, self.settle = min_samples, min_coolant, settle
        self.tps_step, self.afr_range, self.min_rpm = tps_step, afr_range, min_rpm
        self.idle_tps, self.wot_tps, self.limit = idle_tps, wot_tps, limit
        self.lag, self.rate, self.max_spread, self.accept = lag, rate, max_spread, accept
        self._pending: deque = deque()
        self.cells: dict[tuple[str, int], Cell] = {}
        self.edges: dict[str, list[float]] = {}
        self._tgt = {}
        for which, name in fuel.TABLES.items():
            t = cal.by_name[name]
            tgt = self._tgt[which] = fuel.targets(cal, which)
            xs = [fuel.point_map_abs(t, x) for x, _ in curves.points(t)]
            self.edges[which] = [(xs[i] + xs[i + 1]) / 2 for i in range(len(xs) - 1)]
            for i, m in enumerate(xs):
                self.cells[(which, i)] = Cell(which, i, m, fuel.afr_at(tgt, m))
        self.seen = self.used = 0
        self.skipped: dict[str, int] = {}
        self._last_tps: float | None = None
        self._steady = 0

    def _skip(self, why: str) -> bool:
        self.skipped[why] = self.skipped.get(why, 0) + 1
        return False

    def feed(self, r: dict) -> bool:
        """Take one sample. Returns True if a sample was used (with `lag`, an earlier one)."""
        self.seen += 1
        tps = r.get("TPSV")
        if tps is not None:
            if self._last_tps is not None and abs(tps - self._last_tps) > self.tps_step:
                self._steady = 0
            else:
                self._steady += 1
            self._last_tps = tps
        afr = r.get("WBAFR", r.get("AFRatio"))   # a serial wideband wins over the ECU's reading
        if self.lag <= 0:
            return self._use(r, self._steady, afr)
        t = r.get("t", self.seen / self.rate)
        self._pending.append((t, r, self._steady))
        used = False
        while self._pending and self._pending[0][0] <= t - self.lag + 1e-9:
            _t, old, steady = self._pending.popleft()
            used = self._use(old, steady, afr) or used
        return used

    def _use(self, r: dict, steady: int, afr: float | None) -> bool:
        tps = r.get("TPSV")
        if "MAP" not in r or afr is None or tps is None:
            if "MAP" not in r and "MAPV" in r:
                return self._skip("missing MAP (this log has MAPV volts; log MAP too)")
            return self._skip("missing MAP, AFR or TPSV")
        if r.get("COOL", self.min_coolant) < self.min_coolant:
            return self._skip("engine cold")
        if r.get("RPM", self.min_rpm) < self.min_rpm:
            return self._skip("not running")
        if steady < self.settle:
            return self._skip("throttle moving")
        if not self.afr_range[0] <= afr <= self.afr_range[1]:
            return self._skip("AFR out of range")
        if self.accept is not None and not self.accept(r):
            return self._skip("filtered out")
        which = "none" if tps < self.idle_tps else "full" if tps >= self.wot_tps else "part"
        m = r["MAP"]
        point = sum(1 for e in self.edges[which] if m >= e)
        cell = self.cells[(which, point)]
        cell.afrs.append(afr)
        cell.targets.append(fuel.afr_at(self._tgt[which], m))
        self.used += 1
        return True

    def noisy(self) -> list[Cell]:
        """Cells with enough samples whose readings scatter too much to trust."""
        return [c for c in self.cells.values() if c.samples >= self.min_samples and c.spread > self.max_spread]

    def ready(self) -> list[Cell]:
        """Cells with enough samples to correct, worst first."""
        out = [c for c in self.cells.values() if c.samples >= self.min_samples and c.spread <= self.max_spread]
        return sorted(out, key=lambda c: -abs(c.factor - 1))

    def apply(self) -> int:
        """Write the corrections (one undo step). Returns the number of points changed."""
        ready = self.ready()
        if not ready:
            return 0
        with self.cal.edit("Auto tune"):
            for which in fuel.TABLES:
                sugg = [fuel.Suggestion(c.point, c.map_abs, c.samples, c.measured, c.target)
                        for c in ready if c.which == which]
                if sugg:
                    fuel.apply_suggestions(self.cal, which, sugg, self.limit)
        self.reset()
        return len(ready)

    def reset(self):
        """Forget collected samples (targets are re-read: they may have changed)."""
        self.__init__(self.cal, **self._args)
