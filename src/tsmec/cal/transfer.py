"""Copy tables between two loaded tunes (MP Tuner "copy tables / groups /
entire cal", EFILive's copy tables).

A table is copied raw, byte for byte (points, slopes and count byte included),
so it is only allowed when both tables have the same layout and the same axes:
the same raw value then means the same thing in both. Curves with a different
number of points are refused: the parser edits numbers in place and can't
grow or shrink a table.

API:
    compatible(src, dst)              -> None, or why src can't be copied onto dst
    copy_tables(src, dst, names)      -> [(name, "copied" | "same" | reason)], one undo step on dst
    names_in_group(cal, group)        -> table names in a group and its subgroups
    all_names(cal)                    -> every table name (the entire cal)
"""
from __future__ import annotations

from .model import Axis, Table
from .parser import CalFile


def _axis_text(a: Axis | None) -> str:
    return "none" if a is None else f"{a.name} {a.lo:g} to {a.hi:g} {a.unit}{' signed' if a.signed else ''}"


def _same_axis(a: Axis | None, b: Axis | None) -> bool:
    if a is None or b is None:
        return a is b
    return (abs(a.lo - b.lo) < 1e-6 and abs(a.hi - b.hi) < 1e-6
            and a.unit.strip().lower() == b.unit.strip().lower() and a.signed == b.signed)


def compatible(src: Table, dst: Table) -> str | None:
    """None when src can be copied onto dst, else the reason it can't."""
    if src.kind != dst.kind or src.tbltype != dst.tbltype:
        return f"different table type ({src.kind.value} {src.tbltype} vs {dst.kind.value} {dst.tbltype})"
    if [d.size for d in src.data] != [d.size for d in dst.data]:
        return f"different size ({len(src.data)} vs {len(dst.data)} values)"
    for name, a, b in (("x", src.xaxis, dst.xaxis), ("y", src.yaxis, dst.yaxis)):
        if not _same_axis(a, b):
            return f"{name} axis differs ({_axis_text(a)} vs {_axis_text(b)})"
    if src.choices != dst.choices:
        return "different choice / bit list"
    return None


def copy_tables(src: CalFile, dst: CalFile, names: list[str], respect_locks: bool = True) -> list[tuple[str, str]]:
    """Copy the named tables from src into dst as one undo step on dst. A table with locked cells
    (cal/locks.py) is left alone unless `respect_locks` is False (reverting, which is like undo)."""
    report = []
    with dst.edit(f"copy {len(names)} table(s) from {src.path.name}"):
        for n in names:
            s, d = src.by_name.get(n), dst.by_name.get(n)
            if s is None or d is None:
                report.append((n, "not in the source tune" if s is None else "not in this tune"))
                continue
            why = compatible(s, d)
            if why:
                report.append((n, why))
                continue
            vals = [x.value for x in s.data]
            if vals == [x.value for x in d.data]:
                report.append((n, "same"))
                continue
            if respect_locks and getattr(dst, "locks", {}).get(n):
                report.append((n, "has locked cells in this tune: unlock them to copy it"))
                continue
            for i, v in enumerate(vals):
                dst.set_raw(d, i, v)
            report.append((n, "copied"))
    return report


def _parts(group: str) -> list[str]:
    g = group.replace("/", "\\").replace("_", " ")
    return [p.strip().lower() for p in g.split("\\") if p.strip()]


def names_in_group(cal: CalFile, group: str) -> list[str]:
    """Tables in `group` and its subgroups. Takes the raw `;mpgrp` text
    ("1_-_Fuel\\B_-_Running\\") or the tree path ("1 - Fuel/B - Running")."""
    want = _parts(group)
    return [t.cname for t in cal.tables if _parts(t.group)[:len(want)] == want]


def all_names(cal: CalFile) -> list[str]:
    return [t.cname for t in cal.tables]
