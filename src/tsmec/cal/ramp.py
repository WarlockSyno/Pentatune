"""O2 controller ramp grids (MP Tuner type 11: PRIRMP, SECRMP).

Layout, traced from DetermineRampCellFromRPMandMAP in the T-SMEC ASM:

    word 0       rpm low / high boundary  (rpm/32 each)
    word 1       MAP low / high boundary  (MAP counts each)
    words 2-10   cell 0-8 ramp, rich byte / lean byte
    word 11      idle cell ramp
    words 12-20  cell 0-8 limit, rich / lean
    word 21      idle cell limit

The cell is rpm band + 3 * MAP band, each band being below low, between, or at
or above high. Kicks are fractions of 512 (0x19 = about 5%).
"""
from __future__ import annotations

from .model import Table
from .parser import CalFile

BANDS = ("low", "mid", "high")
SECTIONS = ("ramp", "limit")


def boundaries(t: Table) -> tuple[int, int, int, int]:
    r, m = t.data[0].value, t.data[1].value
    return r >> 8, r & 0xFF, m >> 8, m & 0xFF


def set_boundaries(cal: CalFile, t: Table, rpm_lo: int, rpm_hi: int, map_lo: int, map_hi: int) -> None:
    with cal.edit(f"{t.cname} boundaries"):
        cal.set_raw(t, 0, (rpm_lo << 8) | rpm_hi)
        cal.set_raw(t, 1, (map_lo << 8) | map_hi)


def _index(section: str, cell: int) -> int:
    """cell 0-8, or 9 for the idle cell."""
    return (2 if section == "ramp" else 12) + cell


def cell(t: Table, section: str, cell: int) -> tuple[int, int]:
    v = t.data[_index(section, cell)].value
    return v >> 8, v & 0xFF


def set_cell(cal: CalFile, t: Table, section: str, c: int, rich: int, lean: int) -> None:
    with cal.edit(f"{t.cname} {section} cell {c}"):
        cal.set_raw(t, _index(section, c), (rich << 8) | lean)


def percent(kick: int) -> float:
    return kick / 512 * 100


def cell_label(t: Table, c: int) -> str:
    if c == 9:
        return "Idle"
    rlo, rhi, mlo, mhi = boundaries(t)
    rx = t.xaxis
    my = t.yaxis
    rpm = lambda v: f"{rx.to_eng(v):.0f}" if rx else str(v)
    mp = lambda v: f"{my.to_eng(v):.1f}" if my else str(v)
    rband = [f"rpm < {rpm(rlo)}", f"rpm {rpm(rlo)} to {rpm(rhi)}", f"rpm ≥ {rpm(rhi)}"][c % 3]
    mband = [f"MAP < {mp(mlo)}", f"MAP {mp(mlo)} to {mp(mhi)}", f"MAP ≥ {mp(mhi)}"][c // 3]
    return f"{rband}, {mband}"


def is_ramp(t: Table) -> bool:
    return t.tbltype == 11 and len(t.data) == 22 and all(d.size == 2 for d in t.data)
