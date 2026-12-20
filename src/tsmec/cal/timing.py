"""Calculated total spark timing (MPTune type 16: PTTIME, FTTIME).

These "tables" hold no data of their own beyond a grid size. The view is
computed from the spark tables the same way the firmware does it, traced from
SparkAdvance in the T-SMEC v19 ASM, for a warm engine with no knock
(adaptive) retard, no nitrous retard and no closed-loop timer advance:

    map  = HOTMAP(MAP) (part) or WOTMAP(MAP) (full)
    if map < 0:  map = -(|map| * MAPMUL(rpm) / 64)
    part = min(part, WOTMAP result)           (part throttle only)
    map  = min(map, RPMLMT(rpm))
    tot  = GOVNER(rpm) + map, floored at 0
    tot  = min(tot, SPKLMT(rpm))

All spark values are 0.5 degree per count. Lookups use the stored slopes, as
the ECU does (Lookup4ByteTable), so a bad slope shows up here too.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..platform import TSMEC_V19
from .model import Table
from .parser import CalFile

SIGN_BIT = TSMEC_V19.isa.sign_bit   # the native word's top bit, from the profile (ticket 03): asld saturates when it comes up


def lookup(t: Table, a: int) -> int:
    """The ECU's Lookup4ByteTable: byte result, interpolated with stored slopes."""
    v = [d.value for d in t.data]
    n = v[0]
    base = 1
    if a <= v[base]:
        return v[base + 1]
    for _ in range(n - 1):
        if a < v[base + 4]:
            dx = a - v[base]
            hi, lo = v[base + 2], v[base + 3]
            prod = dx * lo
            b = (dx * hi + (prod >> 8) + (prod >> 7 & 1)) & 0xFF
            return (b + v[base + 1]) & 0xFF
        base += 4
    return v[base + 1]


def _s8(v: int) -> int:
    return v - 256 if v > 127 else v


def _with_mult(cal: CalFile, adv: int, rpm_raw: int) -> int:
    """IncludeMAPAdvMultiplier: negative MAP advance is scaled by MAPMUL/64."""
    if adv >= 0:
        return adv
    m = lookup(cal.by_name["MAPMUL"], rpm_raw)
    d = (-adv) * m
    for _ in range(2):  # asld twice, saturating at 0x81 if the sign bit comes up
        d = (d << 1) & 0xFFFF
        if d & SIGN_BIT:
            return -127
    a = d >> 8
    if d & 0x80:
        a += 1
        if a & 0x80:
            return -127
    return -a


@dataclass
class TimingGrid:
    rpm: list[float]          # column headings
    map_psi: list[float]      # row headings (gauge psi, low to high)
    deg: list[list[float]]    # deg[row][col]


def total_advance(cal: CalFile, full: bool, rpm: float, map_psi: float) -> float:
    rpm_ax = cal.by_name["GOVNER"].xaxis
    tbl = cal.by_name["WOTMAP" if full else "HOTMAP"]
    r = rpm_ax.to_raw(min(rpm, rpm_ax.hi))
    m = tbl.xaxis.to_raw(max(tbl.xaxis.lo, min(map_psi, tbl.xaxis.hi)))
    wot = _with_mult(cal, _s8(lookup(cal.by_name["WOTMAP"], m)), r)
    adv = wot
    if not full:
        part = _with_mult(cal, _s8(lookup(cal.by_name["HOTMAP"], m)), r)
        adv = min(part, wot)
    adv = min(adv, _s8(lookup(cal.by_name["RPMLMT"], r)))
    tot = max(0, lookup(cal.by_name["GOVNER"], r) + adv)
    tot = min(tot, lookup(cal.by_name["SPKLMT"], r))
    return tot / 2


def grid(cal: CalFile, t: Table) -> TimingGrid:
    rows, cols = t.data[0].value, t.data[1].value
    full = t.tags.get("mp3dytable", "").strip() == "WOTMAP"
    rstep = float(t.tags.get("mpxintv", "500"))
    mstep = float(t.tags.get("mpyintv", "1"))
    mlo = t.yaxis.lo if t.yaxis else -15
    rpm = [i * rstep for i in range(cols)]
    psi = [mlo + j * mstep for j in range(rows)]
    deg = [[total_advance(cal, full, r, p) for r in rpm] for p in psi]
    return TimingGrid(rpm, psi, deg)
