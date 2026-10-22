"""Locked cells: points you have finished tuning and don't want anything to move.

Stored per tune in `<tune>.locks.json` as {table: [cell index, ...]}, with the
cell indexes `tabletools` uses (a curve's point number, an array's byte).
Auto tune, the table tools, cell maths, dragging and computed-view edits all
go through `curves._set_point_y` or `tabletools._write`, which skip locked
cells. Copying tables from another tune and `pentatune set` skip a locked table.
Undo and redo still restore a locked cell: they replay raw history, and so do
Revert to saved / known good. A MAP-sensor conversion (cal/convert.py) and taking
the Ostrich's values move locked cells too: they keep the tune the same physically
or match what the car runs.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..fsutil import atomic_write
from .parser import CalFile


def path_for(tune: str | Path) -> Path:
    p = Path(tune)
    return p.with_name(p.name + ".locks.json")


def get(cal: CalFile) -> dict[str, set[int]]:
    if not hasattr(cal, "locks"):
        cal.locks = {}
    return cal.locks


def load(cal: CalFile) -> dict[str, set[int]]:
    cal.locks = {}
    if cal.path:
        try:
            data = json.loads(path_for(cal.path).read_text(encoding="utf-8"))
            cal.locks = {k: set(int(i) for i in v) for k, v in data.items() if v}
        except (OSError, ValueError, TypeError):
            pass
    return cal.locks


def save(cal: CalFile) -> None:
    if not cal.path:
        return
    data = {k: sorted(v) for k, v in sorted(get(cal).items()) if v}
    p = path_for(cal.path)
    if data:
        atomic_write(p, json.dumps(data, indent=1))
    else:
        p.unlink(missing_ok=True)


def is_locked(cal: CalFile, name: str, i: int) -> bool:
    return i in get(cal).get(name, ())


def locked(cal: CalFile, name: str) -> set[int]:
    return set(get(cal).get(name, ()))


def free(cal: CalFile, name: str, idx) -> list[int]:
    """The cells of `idx` that aren't locked."""
    lk = get(cal).get(name, ())
    return [i for i in idx if i not in lk]


def set_locked(cal: CalFile, name: str, idx, on: bool, persist: bool = True) -> None:
    s = get(cal).setdefault(name, set())
    if on:
        s.update(idx)
    else:
        s.difference_update(idx)
    if not s:
        get(cal).pop(name, None)
    if persist:
        save(cal)


def toggle(cal: CalFile, name: str, idx) -> bool:
    """Lock the cells if any is unlocked, else unlock them all. Returns the new state."""
    idx = list(idx)
    on = any(not is_locked(cal, name, i) for i in idx)
    set_locked(cal, name, idx, on)
    return on
