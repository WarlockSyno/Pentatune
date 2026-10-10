"""Decode and re-encode MP Tuner curve tables.

Byte curves (types 0, 2, 12): one count byte, then per point `x, y` and, for
sloped curves, a 16-bit slope to the next point: (y2 - y1) * 256 / (x2 - x1),
see `slope()`. The last point has no slope. Type 12 curves carry no slope.

Word curves (types 1, 10: fuel pulsewidth, dwell): per point an `x` byte, a
16-bit `y` and a 16-bit slope to the next point, same formula; the list ends
with x = 0xFF. Every stored slope in the stock fuel and dwell tables matches.
"""
from __future__ import annotations

from .model import Kind, Table
from .parser import CalFile

NO_SLOPE_TYPES = {12}


def has_slope(t: Table) -> bool:
    return t.tbltype not in NO_SLOPE_TYPES


def is_word(t: Table) -> bool:
    return t.kind == Kind.WCURVE


def points(t: Table) -> list[tuple[int, int]]:
    vals = [d.value for d in t.data]
    if is_word(t):
        return [(vals[i], vals[i + 1]) for i in range(0, len(vals) - 1, 3)]
    n = vals[0]
    step = 4 if has_slope(t) else 2
    out = []
    for i in range(n):
        base = 1 + i * step
        if base + 1 >= len(vals):
            break
        out.append((vals[base], vals[base + 1]))
    return out


def _s8(v: int) -> int:
    return v - 256 if v > 127 else v


def slope(p1: tuple[int, int], p2: tuple[int, int], signed: bool = False, rounding: str = "round") -> int:
    """16-bit slope between two points. Stock cals were made by more than one
    tool, so both signed/unsigned y and round/truncate are seen in the wild."""
    x1, y1, x2, y2 = p1[0], p1[1], p2[0], p2[1]
    if signed:
        y1, y2 = _s8(y1), _s8(y2)  # byte curves only; word curves are never signed
    dx = x2 - x1
    if dx == 0:
        return 0
    exact = (y2 - y1) * 256 / dx
    v = int(exact) if rounding == "trunc" else round(exact)
    return v & 0xFFFF


CONVENTIONS = [(False, "round"), (True, "round"), (False, "trunc"), (True, "trunc")]


def convention(t: Table) -> tuple[bool, str]:
    """The slope convention that best explains the slopes stored in this table."""
    if is_word(t):
        return False, "round"
    pts, stored = points(t), stored_slopes(t)

    y = t.yaxis
    symmetric = bool(y and y.lo < 0 and abs(y.lo + y.hi) <= 0.05 * (y.hi - y.lo))

    def score(c):
        hits = sum(slope(pts[i], pts[i + 1], *c) == stored[i] for i in range(len(pts) - 1))
        return hits, c[0] == symmetric  # ties: signed for a y axis centred on zero
    return max(CONVENTIONS, key=score)


def slope_mismatches(t: Table) -> list[int]:
    """Indexes of points whose stored slope disagrees with the points (hand-edited data)."""
    if not has_slope(t):
        return []
    pts, stored, c = points(t), stored_slopes(t), convention(t)
    return [i for i in range(len(pts) - 1) if slope(pts[i], pts[i + 1], *c) != stored[i]]


def stored_slopes(t: Table) -> list[int]:
    vals = [d.value for d in t.data]
    if is_word(t):
        return [vals[i + 2] for i in range(0, len(vals) - 4, 3)]
    out = []
    for i in range(vals[0] - 1):
        base = 1 + i * 4
        out.append((vals[base + 2] << 8) | vals[base + 3])
    return out


def set_point_y(cal: CalFile, t: Table, index: int, y: int) -> None:
    """Change one point's y value and rewrite the slopes either side of it."""
    with cal.edit(f"{t.cname} point {index + 1}"):
        _set_point_y(cal, t, index, y)


def _set_point_y(cal: CalFile, t: Table, index: int, y: int, conv: tuple[bool, str] | None = None) -> None:
    """Write one point's y and its two slopes. `conv` is the table's slope convention taken before
    any point of this edit moved: an edited point no longer fits the old slopes, and with only a few
    points the scoring can flip to the wrong signedness. Callers moving several points pass it once."""
    if index in getattr(cal, "locks", {}).get(t.cname, ()):
        return      # a locked point (cal/locks.py) never moves
    if conv is None and has_slope(t) and not is_word(t):
        conv = convention(t)
    if is_word(t):
        cal.set_raw(t, index * 3 + 1, y)
        pts = points(t)
        for i in (index - 1, index):
            if 0 <= i < len(pts) - 1:
                cal.set_raw(t, i * 3 + 2, slope(pts[i], pts[i + 1]))
        return
    step = 4 if has_slope(t) else 2
    cal.set_raw(t, 1 + index * step + 1, y)
    if has_slope(t):
        pts = points(t)
        for i in (index - 1, index):
            if 0 <= i < len(pts) - 1:
                s = slope(pts[i], pts[i + 1], *conv)
                base = 1 + i * 4
                cal.set_raw(t, base + 2, s >> 8)
                cal.set_raw(t, base + 3, s & 0xFF)
