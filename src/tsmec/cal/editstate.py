"""Where each edit lives: the tune file, the Ostrich, and the last BIN.

A table can be changed in the editor but not saved, saved but not sent to the
Ostrich, and sent but not in any BIN yet. This module answers, per table:

    file     the values differ from the saved .mpt
    ostrich  the values differ from what the connected Ostrich holds
    bin      the values differ from the last BIN built or written to the Ostrich

Ostrich and BIN values are read straight out of a ROM image with the same byte
layout the live sync uses (`ostrich.cal_layout`), so they are exactly what the
car would run. The last BIN's values are kept next to the tune in
`<tune>.lastbin.json`.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from ..fsutil import atomic_write
from ..platform import TSMEC_V19
from .parser import CalFile

ROM_BASE = TSMEC_V19.need_window("rom").start    # image offset 0 (ticket 03)


def image_values(cal: CalFile, image: bytes) -> dict[str, list[int]]:
    """Each table's raw values as they sit in a 32K ROM image."""
    from ..ostrich import cal_layout
    at = {id(d): addr for addr, d in cal_layout(cal)}
    out = {}
    for t in cal.tables:
        vals = []
        for d in t.data:
            off = at[id(d)] - ROM_BASE
            vals.append(int.from_bytes(image[off:off + d.size], "big"))
        out[t.cname] = vals
    return out


def cal_values(cal: CalFile) -> dict[str, list[int]]:
    return {t.cname: [d.value for d in t.data] for t in cal.tables}


def differing(cal: CalFile, other: dict[str, list[int]] | None) -> set[str]:
    """Tables whose values differ from `other` (None: unknown, nothing reported)."""
    if other is None:
        return set()
    return {t.cname for t in cal.tables if other.get(t.cname) != [d.value for d in t.data]}


def take(cal: CalFile, values: dict[str, list[int]], names, label: str = "Take values from the Ostrich") -> int:
    """Copy these tables' values into the tune as one undo step. Returns cells changed."""
    n = 0
    with cal.edit(label):
        for name in names:
            t = cal.by_name[name]
            for i, v in enumerate(values[name]):
                if t.data[i].value != v:
                    cal.set_raw(t, i, v)
                    n += 1
    return n


# ---------- the last BIN ----------
def lastbin_path(tune: str | Path) -> Path:
    p = Path(tune)
    return p.with_name(p.name + ".lastbin.json")


def record_bin(cal: CalFile, values: dict[str, list[int]], what: str) -> None:
    """Remember the values in a BIN just built or written (`what` says which)."""
    if not cal.path:
        return
    data = {"when": time.time(), "what": what, "values": values}
    try:
        atomic_write(lastbin_path(cal.path), json.dumps(data))
    except OSError:
        pass


def last_bin(cal: CalFile) -> tuple[dict[str, list[int]], str, float] | None:
    if not cal.path:
        return None
    try:
        d = json.loads(lastbin_path(cal.path).read_text(encoding="utf-8"))
        return d["values"], d.get("what", ""), d.get("when", 0.0)
    except (OSError, ValueError, KeyError, TypeError):
        return None


@dataclass
class Where:
    """For one table: True means "this edit isn't there yet", None means "can't tell"."""
    file: bool | None
    ostrich: bool | None
    bin: bool | None

    def badge(self) -> str:
        """A short mark for the table list: one letter per place the edit is missing from."""
        return "".join(k for k, v in (("F", self.file), ("O", self.ostrich), ("B", self.bin)) if v)

    def text(self) -> str:
        parts = []
        for label, v, yes, no in (("File", self.file, "not saved", "saved"),
                                  ("Ostrich", self.ostrich, "not sent", "matches"),
                                  ("Last BIN", self.bin, "not in it", "matches")):
            if v is not None:
                parts.append(f"{label}: {yes if v else no}")
        return " · ".join(parts)


def where(names, file_diff: set[str], ost_diff: set[str] | None, bin_diff: set[str] | None) -> dict[str, Where]:
    return {n: Where(n in file_diff, None if ost_diff is None else n in ost_diff,
                     None if bin_diff is None else n in bin_diff) for n in names}
