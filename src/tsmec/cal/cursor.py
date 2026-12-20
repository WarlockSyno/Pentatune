"""Where in a table the ECU is working right now.

Two sources:

- Logged values. A curve's x axis is named in its tag (RPM, MAP, Temp, TPS,
  Speed, ...); `axis_value` maps that name to a logged channel, so the editor
  can mark the current x on the curve.
- Ostrich trace. The Ostrich reports which ROM addresses the ECU reads. The
  lookup routine reads a curve's x bytes until it brackets the input, then the
  slope (and y) of the segment it uses, so a slope or y read names the active
  point exactly. `TraceMap` turns an address into (table, point).
"""
from __future__ import annotations

from ..platform import TSMEC_V19
from .curves import has_slope
from .model import Kind, Table
from .parser import CalFile

# Where the view defaults to when nothing is selected yet: the start of the calibration.
_ROM_BASE = TSMEC_V19.need_window("rom").start

ATMOSPHERIC = 14.7

# axis name (lower case, as tagged) -> how to get it from a logged sample
_AXES = {
    "rpm": lambda s: s.get("RPM"),
    "map": lambda s: _gauge(s),
    "boost": lambda s: _gauge(s),
    "targetboost": lambda s: s.get("BSTT"),
    "temp": lambda s: s.get("COOL"),
    "coolant temp": lambda s: s.get("COOL"),
    "coolant temperature": lambda s: s.get("COOL"),
    "tps": lambda s: s.get("TPSV"),
    "speed": lambda s: s.get("VEHSPD"),
    "batv": lambda s: s.get("BATV"),
    "battery": lambda s: s.get("BATV"),
    "baro": lambda s: s.get("BARO"),
}


def _gauge(s: dict) -> float | None:
    if "MAP" not in s:
        return None
    return s["MAP"] - s.get("BARO", ATMOSPHERIC)


def axis_value(t: Table, sample: dict) -> float | None:
    """The engineering x value this curve is being looked up at, from a logged sample."""
    if not t.xaxis:
        return None
    get = _AXES.get(t.xaxis.name.lower())
    return get(sample) if get else None


def bracket(t: Table, x_eng: float) -> tuple[int, int]:
    """Indices of the two points around x (equal at the ends)."""
    from .curves import points
    xs = [t.xaxis.to_eng(x) for x, _ in points(t)]
    if not xs:
        raise ValueError(f"{t.cname} has no points")
    if x_eng <= xs[0]:
        return 0, 0
    for i in range(len(xs) - 1):
        if x_eng < xs[i + 1]:
            return i, i + 1
    return len(xs) - 1, len(xs) - 1


def point_of(t: Table, index: int) -> tuple[int, str] | None:
    """(point, part) for a data index of a curve; part is 'count', 'x', 'y' or 'slope'."""
    if t.kind == Kind.WCURVE:
        return index // 3, ("x", "y", "slope")[index % 3]
    if t.kind == Kind.CURVE:
        if index == 0:
            return None
        step = 4 if has_slope(t) else 2
        i, part = divmod(index - 1, step)
        return i, ("x", "y", "slope", "slope")[part]
    return None


class TraceMap:
    """ROM address -> (table name, data index), for the cal area of a tune."""

    def __init__(self, cal: CalFile):
        from ..ostrich import cal_layout
        by_datum = {id(d): (t.cname, i) for t in cal.tables for i, d in enumerate(t.data)}
        self.at: dict[int, tuple[str, int]] = {}
        for addr, d in cal_layout(cal):
            hit = by_datum.get(id(d))
            if hit:
                for k in range(d.size):
                    self.at[addr + k] = hit
        self.cal = cal
        self.lo = min(self.at) if self.at else _ROM_BASE
        self.hi = max(self.at) if self.at else _ROM_BASE

    def active(self, hits: list[int]) -> dict[str, int]:
        """Table -> active point, from a batch of trace hits (the last slope or y read wins)."""
        out: dict[str, int] = {}
        for a in hits:
            hit = self.at.get(a)
            if not hit:
                continue
            name, idx = hit
            t = self.cal.by_name[name]
            p = point_of(t, idx)
            if p and p[1] in ("slope", "y"):
                out[name] = p[0]
            elif t.kind not in (Kind.CURVE, Kind.WCURVE):
                out[name] = idx
        return out


# Which table the ECU is reading right now, for "follow mode". Throttle bands are the ones
# auto tune uses (closed below 0.9 V TPS, full at 4.0 V and up); the firmware's own throttle
# state can switch at slightly different points.
FOLLOW = {
    "fuel": {"none": "MAPIDL", "part": "MAPTBL", "full": "WOTTBL"},
    "spark": {"none": "HOTMAP", "part": "HOTMAP", "full": "WOTMAP"},
}


def throttle_band(sample: dict, idle_tps: float = 0.9, wot_tps: float = 4.0) -> str | None:
    tps = sample.get("TPSV")
    if tps is None:
        return None
    return "none" if tps < idle_tps else "full" if tps >= wot_tps else "part"


def follow_table(cal, sample: dict | None, kind: str) -> str | None:
    """The fuel or spark table the ECU is using for this sample, if the tune has it."""
    if not sample or kind not in FOLLOW:
        return None
    band = throttle_band(sample)
    name = FOLLOW[kind].get(band) if band else None
    return name if name and name in cal.by_name else None


def weights(t: Table, x_eng: float) -> dict[int, float]:
    """How much the ECU's interpolation uses each point at x: {point: weight}, weights add to 1."""
    from .curves import points
    if not points(t):
        return {}            # an empty curve: nothing is read
    i, j = bracket(t, x_eng)
    if i == j:
        return {i: 1.0}
    xs = [t.xaxis.to_eng(x) for x, _ in points(t)]
    f = (x_eng - xs[i]) / ((xs[j] - xs[i]) or 1)
    f = max(0.0, min(1.0, f))
    return {i: 1 - f, j: f}


def interp(pts: list[tuple[float, float]], x: float) -> float | None:
    """y on the straight line between the points around x (flat past the ends), as the ECU looks it up."""
    if not pts:
        return None
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x < x1:
            return y0 + (y1 - y0) * (x - x0) / ((x1 - x0) or 1)
    return pts[-1][1]


def point_hits(t: Table, rows: list[dict], point: int) -> list[int]:
    """Indexes of logged rows where the ECU leaned on `point` of this curve the most (the point
    nearest the logged x). For the fuel and spark tables picked by throttle (see FOLLOW), only rows
    in that table's throttle band count."""
    bands = {b for names in FOLLOW.values() for b, n in names.items() if n == t.cname}
    out = []
    for n, r in enumerate(rows):
        x = axis_value(t, r)
        if x is None:
            continue
        if bands and throttle_band(r) not in bands:
            continue
        w = weights(t, x)
        if w and max(w, key=w.get) == point:
            out.append(n)
    return out
