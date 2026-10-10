"""Timing pull suggestions from knock in a log.

The ECU reports knock retard per cylinder (RT1-RT4, degrees). Each sample with
knock is binned to the nearest MAP point of the spark table in use: WOTMAP at
full throttle, HOTMAP below it (part throttle timing is the lower of the two,
so HOTMAP is the one to pull there). A point is flagged when knock shows up in
at least `min_events` samples; the suggestion is the worst retard seen plus
`margin`, capped at `max_step` degrees a pass.

Spark values are signed, 0.5 degree a count. Nothing is written until
`apply()`, in one undo step.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import curves
from .parser import CalFile

ATMOSPHERIC = 14.7
KNOCK = ("RT1", "RT2", "RT3", "RT4")


def _s8(v: int) -> int:
    return v - 256 if v > 127 else v


@dataclass
class KnockPoint:
    table: str
    point: int
    map_psi: float
    advance: float
    events: int = 0
    worst: float = 0.0
    rpm_at_worst: float = 0.0

    def __post_init__(self):
        self.retard = 0.0


def knock_of(r: dict) -> float:
    return max((r[k] for k in KNOCK if k in r), default=0.0)


class KnockAdvisor:
    def __init__(self, cal: CalFile, min_knock: float = 1.0, min_events: int = 2, margin: float = 1.0,
                 max_step: float = 2.0, wot_tps: float = 4.0):
        self.cal = cal
        self.min_knock, self.min_events, self.margin = min_knock, min_events, margin
        self.max_step, self.wot_tps = max_step, wot_tps
        self.points: dict[str, list[KnockPoint]] = {}
        self.edges: dict[str, list[float]] = {}
        for name in ("WOTMAP", "HOTMAP"):
            t = cal.by_name[name]
            pts = curves.points(t)
            self.points[name] = [KnockPoint(name, i, t.xaxis.to_eng(x), _s8(y) / 2) for i, (x, y) in enumerate(pts)]
            xs = [p.map_psi for p in self.points[name]]
            self.edges[name] = [(xs[i] + xs[i + 1]) / 2 for i in range(len(xs) - 1)]
        self.seen = self.knocks = 0

    def feed(self, r: dict) -> bool:
        self.seen += 1
        k = knock_of(r)
        if k < self.min_knock or "MAP" not in r:
            return False
        name = "WOTMAP" if r.get("TPSV", 0) >= self.wot_tps else "HOTMAP"
        boost = r["MAP"] - r.get("BARO", ATMOSPHERIC)
        p = self.points[name][sum(1 for e in self.edges[name] if boost >= e)]
        p.events += 1
        if k > p.worst:
            p.worst, p.rpm_at_worst = k, r.get("RPM", 0.0)
        self.knocks += 1
        return True

    def suggestions(self) -> list[KnockPoint]:
        out = []
        for pts in self.points.values():
            for p in pts:
                if p.events >= self.min_events:
                    p.retard = min(self.max_step, p.worst + self.margin)
                    out.append(p)
        return sorted(out, key=lambda p: -p.worst)

    def apply(self) -> int:
        """Pull the suggested timing (one undo step). Returns the number of points changed."""
        sugg = self.suggestions()
        if not sugg:
            return 0
        convs = {n: curves.convention(self.cal.by_name[n]) for n in {p.table for p in sugg}
                 if curves.has_slope(self.cal.by_name[n])}
        with self.cal.edit("Timing pulled for knock"):
            for p in sugg:
                t = self.cal.by_name[p.table]
                raw = max(-128, round((p.advance - p.retard) * 2))
                curves._set_point_y(self.cal, t, p.point, raw & 0xFF, convs.get(p.table))
        self.__init__(self.cal, self.min_knock, self.min_events, self.margin, self.max_step, self.wot_tps)
        return len(sugg)
