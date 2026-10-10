"""Compare two calibrations table by table, in engineering units."""
from __future__ import annotations

from dataclasses import dataclass

from . import curves
from .model import Kind, Table
from .parser import CalFile


@dataclass
class TableDiff:
    cname: str
    lname: str
    group: str
    a: str          # value in the first file, formatted
    b: str          # value in the second file, formatted
    status: str     # "changed", "only in this", "only in other", "layout"


def describe(cal: CalFile, t: Table) -> str:
    """One-line human value of a table, used by diffs and the tree view."""
    k = t.kind
    if t.tbltype == 16:
        return f"calculated view, {t.data[0].value} x {t.data[1].value}" if len(t.data) > 1 else "calculated view"
    from . import ramp
    if ramp.is_ramp(t):
        kicks = [ramp.cell(t, "ramp", c) for c in range(10)]
        return "O2 ramps " + " ".join(f"{r}/{l}" for r, l in kicks)
    if k == Kind.SCALAR and t.yaxis:
        return f"{t.yaxis.to_eng(t.data[0].value):.2f} {t.yaxis.unit}".strip()
    if k == Kind.CHOICE:
        raw = t.data[0].value
        label = next((l for l, v in t.choice_options() if v == raw), None)
        return f"{label} ({t.data[0].text})" if label else t.data[0].text
    if k == Kind.BITFIELD:
        v = t.data[0].value
        on = [t.choices[i].replace("_", " ") for i in range(min(8, len(t.choices))) if v >> i & 1]
        return f"{t.data[0].text}: " + (", ".join(on) if on else "none set")
    if k in (Kind.CURVE, Kind.WCURVE):
        ys = [y for _, y in curves.points(t)]
        if t.yaxis:
            raw_max = 0xFFFF if k == Kind.WCURVE else 0xFF
            ys = [round(t.yaxis.to_eng(y, raw_max), 2) for y in ys]
        return f"{len(ys)} points: " + ", ".join(f"{y:g}" for y in ys)
    return " ".join(d.text for d in t.data)


def diff(a: CalFile, b: CalFile) -> list[TableDiff]:
    out = []
    for t in a.tables:
        u = b.by_name.get(t.cname)
        if u is None:
            out.append(TableDiff(t.cname, t.lname, t.group, describe(a, t), "", "only in this"))
            continue
        va, vb = [d.value for d in t.data], [d.value for d in u.data]
        if va == vb:
            continue
        status = "changed" if len(va) == len(vb) else "layout"
        out.append(TableDiff(t.cname, t.lname, t.group, describe(a, t), describe(b, u), status))
    for u in b.tables:
        if u.cname not in a.by_name:
            out.append(TableDiff(u.cname, u.lname, u.group, "", describe(b, u), "only in other"))
    return out
