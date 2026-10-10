"""Whole-tune conversions: MAP sensor change and injector resize.

MAP sensor change. A MAP count is absolute pressure, so going from a B1-bar to
a B2-bar sensor multiplies every MAP-valued byte by B1/B2. Each table says
which of its values are MAP-valued with `;mpmapaxis`:

    x    x values are MAP                  y    y values are MAP
    -y   y is "per MAP count" (x B2/B1)    x-y  x is MAP, y is per MAP count
    b, w MAPMULT / MAPADD sensor constants, picked from the table's own choices

Curves get their slopes recomputed. The rule set was checked against the 2-bar
protect template and the car's 3-bar tune, which MP Tuner converted.

Injector resize. Tables tagged `;mpinjscale` hold pulsewidth-like values:
`scale` and `word` values scale by old/new flow, `sqrt` by its square root.
"""
from __future__ import annotations

import math

from . import curves
from .model import Kind, Table
from .parser import CalFile


def _round(v: float) -> int:
    return int(math.floor(v + 0.5))  # half up, as MP Tuner does on the stock data


def _fmt(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".")


def _rescale_axis(cal: CalFile, t: Table, key: str, factor: float) -> None:
    """Stretch an axis tag's top end: lo stays, span * factor."""
    parts = t.tags[key].split()
    lo, hi = float(parts[1]), float(parts[2])
    parts[2] = _fmt(lo + (hi - lo) * factor)
    cal.set_tag(t, key, " ".join(parts))


def _scale_curve(cal: CalFile, t: Table, fx: float, fy: float, warn: list[str]) -> None:
    word = t.kind == Kind.WCURVE
    ymax = 0xFFFF if word else 0xFF
    pts = curves.points(t)
    conv = curves.convention(t)
    new = []
    for x, y in pts:
        nx = _round(x * fx) if fx != 1 else x
        if fy != 1:
            sy = y - 256 if conv[0] and y > 127 and not word else y
            ny = _round(sy * fy)
            ny = ny & 0xFF if ny < 0 and not word else ny
        else:
            ny = y
        if nx > 0xFF or ny > ymax:
            warn.append(f"{t.cname}: a point ran past the top of the new scale and was clipped")
        new.append((min(nx, 0xFF), min(ny, ymax)))
    step = 3 if word else (4 if curves.has_slope(t) else 2)
    for i, (x, y) in enumerate(new):
        base = i * 3 if word else 1 + i * step
        cal.set_raw(t, base, x)
        cal.set_raw(t, base + 1, y)
    if word:
        for i in range(len(new) - 1):
            cal.set_raw(t, i * 3 + 2, curves.slope(new[i], new[i + 1]))
        # the last slope extrapolates past the final point (e.g. fuel above the
        # table's top MAP), so keep it physically the same
        last = (len(new) - 1) * 3 + 2
        cal.set_raw(t, last, min(0xFFFF, _round(t.data[last].value * fy / fx)))
    elif curves.has_slope(t):
        for i in range(len(new) - 1):
            s = curves.slope(new[i], new[i + 1], *conv)
            cal.set_raw(t, 1 + i * 4 + 2, s >> 8)
            cal.set_raw(t, 1 + i * 4 + 3, s & 0xFF)


def _pick_choice(cal: CalFile, t: Table, bar: float) -> None:
    want = f"{bar:.1f} Bar"
    for label, raw in t.choice_options():
        if label == want:
            cal.set_raw(t, 0, raw)
            return
    raise ValueError(f"{t.cname} has no setting for a {bar:g}-bar sensor")


def change_map_sensor(cal: CalFile, new_bar: float) -> list[str]:
    """Rescale every MAP-valued number for a new sensor. Returns warnings."""
    old_bar = cal.map_bar
    if new_bar == old_bar:
        return []
    f = old_bar / new_bar
    warn: list[str] = []
    with cal.edit(f"MAP sensor {old_bar:g} to {new_bar:g} bar"):
        for t in cal.tables:
            mode = t.mapaxis
            if not mode:
                continue
            if mode in ("b", "w"):
                _pick_choice(cal, t, new_bar)
                continue
            fx = f if mode in ("x", "x-y") else 1.0
            fy = {"y": f, "-y": 1 / f, "x-y": 1 / f}.get(mode, 1.0)
            if t.kind in (Kind.CURVE, Kind.WCURVE):
                _scale_curve(cal, t, fx, fy, warn)
            elif t.tbltype == 11:
                # ramp grid: word 0 = rpm boundaries, word 1 = MAP boundaries (two bytes)
                d = t.data[1].value
                hi, lo = _round((d >> 8) * f), _round((d & 0xFF) * f)
                cal.set_raw(t, 1, min(hi, 0xFF) << 8 | min(lo, 0xFF))
            else:
                for i, d in enumerate(t.data):
                    lim = 0xFF if d.size == 1 else 0xFFFF
                    v = _round(d.value * fy)
                    if v > lim:
                        warn.append(f"{t.cname} clipped at the top of the new scale")
                    cal.set_raw(t, i, min(v, lim))
            if fx != 1 and "mpxaxis" in t.tags:
                _rescale_axis(cal, t, "mpxaxis", 1 / f)
            if mode in ("y", "x-y") and "mpyaxis" in t.tags:
                _rescale_axis(cal, t, "mpyaxis", 1 / f)
        cal.set_tag(None, "mpbar", f"{new_bar:.1f}")
    return warn


def resize_injectors(cal: CalFile, new_size: float) -> list[str]:
    """Rescale fuel tables for new injectors (same fuel pressure). Returns warnings."""
    old = float(cal.header.get("mpinjsize", "0") or 0)
    if not old or new_size <= 0:
        raise ValueError("calibration has no injector size (;mpinjsize)")
    ratio = old / new_size
    warn: list[str] = []
    with cal.edit(f"Injectors {old:g} to {new_size:g} lb/hr"):
        for t in cal.tables:
            mode = t.tags.get("mpinjscale")
            if not mode:
                continue
            k = math.sqrt(ratio) if mode == "sqrt" else ratio
            if t.kind in (Kind.CURVE, Kind.WCURVE):
                _scale_curve(cal, t, 1.0, k, warn)
            else:
                for i, d in enumerate(t.data):
                    lim = 0xFF if d.size == 1 else 0xFFFF
                    v = _round(d.value * k)
                    if v > lim:
                        warn.append(f"{t.cname} clipped at its maximum")
                    cal.set_raw(t, i, min(v, lim))
        cal.set_tag(None, "mpinjsize", f"{new_size:.1f}")
        parms = cal.header.get("mpfuelparms")
        if parms:
            p = parms.split(",")
            if len(p) > 2:
                p[2] = f"{new_size:g}"
                cal.set_tag(None, "mpfuelparms", ",".join(p))
    return warn
