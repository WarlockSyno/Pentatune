"""One-click fixes for safety findings.

Only findings with one obvious, safe answer get a fix: hysteresis margins,
slopes recomputed from their points, a bit cleared, a value clamped or put
back to stock. Anything that would change boost, fuel or spark in a way the
tuner should decide (e.g. overboost cut below target) gets None.

`fix_for(cal, finding)` returns a Fix; `Fix.apply(cal)` makes the change as
one undo step.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from ..cal import curves
from ..cal.model import Kind, Table
from ..cal.parser import CalFile
from .rules import Finding

FAN_MARGIN_F = 5.0       # fan turns off this far below turn-on
LAUNCH_MARGIN_RPM = 250  # launch resumes this far below the cut
LEAN_RANGE = (11.5, 14.0)
STOCK_BAUD = {"BAUDLO": 0x22, "BAUDHI": 0x01}


@dataclass
class Fix:
    label: str                         # button text
    rule: str
    tables: tuple[str, ...]            # tables the fix changes
    do: Callable[[CalFile], None]

    def apply(self, cal: CalFile) -> None:
        with cal.edit(self.label):
            self.do(cal)


def _counts(t: Table, eng: float) -> int:
    """Raw counts covering at least `eng` engineering units (at least 1)."""
    step = (t.yaxis.hi - t.yaxis.lo) / 255
    return max(1, round(eng / step)) if step else 1


def _fan(cal: CalFile, f: Finding) -> Fix | None:
    if len(f.tables) != 2:
        return None
    on, off = (cal.by_name.get(n) for n in f.tables)
    if not on or not off or not on.yaxis or on.yaxis.signed:
        return None
    raw = on.data[0].value - _counts(on, FAN_MARGIN_F)
    if raw < 0:
        return None
    t_on, t_off = on.yaxis.to_eng(on.data[0].value), off.yaxis.to_eng(raw)
    return Fix(f"Set fan off to {t_off:.0f}°F ({t_on - t_off:.0f}° below on)", f.rule, (off.cname,),
               lambda c: c.set_raw(off, 0, raw))


def _launch(cal: CalFile, f: Finding) -> Fix | None:
    resume, cut = cal.by_name.get("STGRON"), cal.by_name.get("STGROF")
    if not resume or not cut or not cut.yaxis or cut.yaxis.signed:
        return None
    raw = cut.data[0].value - _counts(cut, LAUNCH_MARGIN_RPM)
    if raw < 0:
        return None
    rpm = resume.yaxis.to_eng(raw)
    return Fix(f"Set launch resume to {rpm:.0f} rpm ({cut.yaxis.to_eng(cut.data[0].value) - rpm:.0f} below cut)",
               f.rule, ("STGRON",), lambda c: c.set_raw(resume, 0, raw))


def _rewrite_slopes(cal: CalFile, t: Table) -> None:
    """Recompute every stored slope from the points, in the table's own convention."""
    conv = curves.convention(t)
    pts = curves.points(t)
    for i in range(len(pts) - 1):
        s = curves.slope(pts[i], pts[i + 1], *conv)
        if curves.is_word(t):
            cal.set_raw(t, i * 3 + 2, s)
        else:
            base = 1 + i * 4
            cal.set_raw(t, base + 2, s >> 8)
            cal.set_raw(t, base + 3, s & 0xFF)


def _slopes(cal: CalFile, f: Finding) -> Fix | None:
    t = cal.by_name.get(f.table or "")
    if not t or t.kind not in (Kind.CURVE, Kind.WCURVE) or not curves.slope_mismatches(t):
        return None
    return Fix(f"Recompute {t.cname} slopes from its points", f.rule, (t.cname,),
               lambda c: _rewrite_slopes(c, t))


def _egr(cal: CalFile, f: Finding) -> Fix | None:
    t = cal.by_name.get("CONFIG")
    if not t or t.kind != Kind.BITFIELD or "EGR_Installed" not in t.choices:
        return None
    raw = t.data[0].value & ~(1 << t.choices.index("EGR_Installed")) & 0xFF
    return Fix("Turn off EGR_Installed in CONFIG", f.rule, ("CONFIG",), lambda c: c.set_raw(t, 0, raw))


def _lean(cal: CalFile, f: Finding) -> Fix | None:
    t = cal.by_name.get("LNPAFR")
    if not t or not t.yaxis:
        return None
    lo, hi = LEAN_RANGE
    want = min(max(cal.value("LNPAFR"), lo), hi)
    raw = t.yaxis.to_raw(want)
    # rounding may land a hair outside the range: step back inside
    while t.yaxis.to_eng(raw) < lo and raw < 255:
        raw += 1
    while t.yaxis.to_eng(raw) > hi and raw > 0:
        raw -= 1
    return Fix(f"Set lean limit to {t.yaxis.to_eng(raw):.1f}:1", f.rule, ("LNPAFR",),
               lambda c: c.set_raw(t, 0, raw))


def _baud(cal: CalFile, f: Finding) -> Fix | None:
    t = cal.by_name.get(f.table or "")
    if not t or t.cname not in STOCK_BAUD:
        return None
    raw = STOCK_BAUD[t.cname]
    return Fix(f"Restore stock {t.cname} ({raw:#04x})", f.rule, (t.cname,), lambda c: c.set_raw(t, 0, raw))


FIXERS: dict[str, Callable[[CalFile, Finding], Fix | None]] = {
    "fan_hysteresis": _fan,
    "launch_resume_below_cut": _launch,
    "curve_slopes_consistent": _slopes,
    "features_need_egr_off": _egr,
    "lean_protect_sane": _lean,
    "logger_baud_unchanged": _baud,
}


def fix_for(cal: CalFile, finding: Finding) -> Fix | None:
    """The one-click fix for a finding, or None when the answer isn't obvious."""
    fixer = FIXERS.get(finding.rule)
    return fixer(cal, finding) if fixer else None
