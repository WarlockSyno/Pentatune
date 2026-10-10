"""Wastegate duty auto tune: nudge the WOT duty table until boost meets target.

At wide-open throttle the ECU looks up wastegate duty from the boost target
(DCWOT for turbo 1, T2DCWOT for turbo 2, x = TargetBoost psi). So each logged
sample is binned to the DCWOT point nearest its target (BSTT), and the bin's
error is mean(target - actual boost). A point that undershoots gets more
"boost" duty, one that overshoots gets less.

Which way is "more boost" depends on how the solenoid is plumbed, so it is read
from the table itself: if duty rises with target (DCWOT in the car's tune),
more duty means more boost; if it falls (T2DCWOT), less does. That is inferred
from the tables, not documented.

Samples count only at WOT, above `min_rpm` (spooled), and after `settle`
samples at WOT, so spool-up and the first overshoot don't drive the table.
`gain` is percent duty per psi of error, capped at `max_step` percent a pass.
Nothing is written until `apply()`, in one undo step. Run, apply, run again.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import curves
from .parser import CalFile

ATMOSPHERIC = 14.7
TABLES = {"t1": "DCWOT", "t2": "T2DCWOT"}


@dataclass
class DutyPoint:
    point: int
    target_psi: float
    duty: float
    errors: list[float] = field(default_factory=list)

    @property
    def samples(self) -> int:
        return len(self.errors)

    @property
    def error(self) -> float | None:
        """Mean target - actual, psi: positive means short of target."""
        return sum(self.errors) / len(self.errors) if self.errors else None


class WastegateTune:
    def __init__(self, cal: CalFile, table: str = "DCWOT", gain: float = 1.5, max_step: float = 5.0,
                 min_samples: int = 10, min_rpm: float = 3000, wot_tps: float = 4.0, settle: int = 5,
                 deadband: float = 0.3):
        self.cal, self.table = cal, table
        self.gain, self.max_step, self.min_samples = gain, max_step, min_samples
        self.min_rpm, self.wot_tps, self.settle, self.deadband = min_rpm, wot_tps, settle, deadband
        t = cal.by_name[table]
        pts = curves.points(t)
        self.points = [DutyPoint(i, t.xaxis.to_eng(x), t.yaxis.to_eng(y)) for i, (x, y) in enumerate(pts)]
        xs = [p.target_psi for p in self.points]
        self.edges = [(xs[i] + xs[i + 1]) / 2 for i in range(len(xs) - 1)]
        self.direction = 1 if pts[-1][1] >= pts[0][1] else -1
        self.seen = self.used = 0
        self.skipped: dict[str, int] = {}
        self._wot = 0

    def _skip(self, why: str) -> bool:
        self.skipped[why] = self.skipped.get(why, 0) + 1
        return False

    def feed(self, r: dict) -> bool:
        self.seen += 1
        tps = r.get("TPSV")
        self._wot = self._wot + 1 if tps is not None and tps >= self.wot_tps else 0
        if "MAP" not in r or "BSTT" not in r or tps is None:
            return self._skip("missing MAP, BSTT or TPSV")
        if self._wot == 0:
            return self._skip("not at full throttle")
        if r.get("RPM", 0) < self.min_rpm:
            return self._skip("below spool rpm")
        if self._wot <= self.settle:
            return self._skip("throttle just opened")
        target = r["BSTT"]
        boost = r["MAP"] - r.get("BARO", ATMOSPHERIC)
        i = sum(1 for e in self.edges if target >= e)
        self.points[i].errors.append(target - boost)
        self.used += 1
        return True

    def change(self, p: DutyPoint) -> float:
        """Percent duty to add to a point (0 inside the deadband)."""
        e = p.error
        if e is None or p.samples < self.min_samples or abs(e) < self.deadband:
            return 0.0
        return max(-self.max_step, min(self.max_step, self.direction * self.gain * e))

    def ready(self) -> list[DutyPoint]:
        return [p for p in self.points if self.change(p)]

    def apply(self) -> int:
        """Write the changes in one undo step. Returns the number of points changed."""
        t = self.cal.by_name[self.table]
        todo = [(p.point, p.duty + self.change(p)) for p in self.ready()]
        if not todo:
            return 0
        conv = curves.convention(t) if curves.has_slope(t) else None
        with self.cal.edit(f"{self.table} wastegate auto tune"):
            for i, duty in todo:
                curves._set_point_y(self.cal, t, i, t.yaxis.to_raw(duty), conv)
        self.__init__(self.cal, self.table, self.gain, self.max_step, self.min_samples, self.min_rpm,
                      self.wot_tps, self.settle, self.deadband)
        return len(todo)
