"""Data model for a T-SMEC calibration (.mpt / .tpl).

The calibration file is assembler source with MP Tuner tags (`;mptbltype`,
`;mpyaxis`, ...) above each table. Those tags are the definition: we never keep
a separate, hand-written copy of table layouts.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum


class Kind(str, Enum):
    SCALAR = "scalar"      # one byte, linear scale
    WORD = "word"          # one 16-bit value
    BITFIELD = "bitfield"  # one byte, eight named bits
    CHOICE = "choice"      # one byte picked from a list
    CURVE = "curve"        # count byte + (x, y[, slope16]) points
    WCURVE = "wcurve"      # (x byte, y word, slope word) points ending in x = 0xFF (fuel, dwell)
    ARRAY = "array"        # fixed list of bytes
    RAW = "raw"            # not decoded yet; shown and edited as raw data


@dataclass
class Axis:
    name: str
    lo: float
    hi: float
    unit: str

    signed: bool = False     # raw is two's complement (MP Tuner types 2, 12, 13, 14, 19)

    def to_eng(self, raw: int, raw_max: int = 255) -> float:
        if self.signed:   # MP Tuner: (s - AxisMin) * factor + min, AxisMin = -128 or -32768
            raw = (raw + (raw_max + 1) // 2) & raw_max
        return self.lo + (self.hi - self.lo) * raw / raw_max

    def to_raw(self, value: float, raw_max: int = 255) -> int:
        span = self.hi - self.lo
        raw = math.floor((value - self.lo) / span * raw_max + 0.5) if span else 0   # halves round up
        raw = max(0, min(raw_max, raw))
        if self.signed:
            raw = (raw - (raw_max + 1) // 2) & raw_max
        return raw


@dataclass
class Datum:
    """One number in a `.byte` / `.word` directive, with where it lives in the file."""
    line: int        # index into CalFile.lines
    col: int         # char offset of the token in that line
    text: str        # the token as written, e.g. "0x4F"
    size: int        # 1 for .byte, 2 for .word
    comment: str = ""  # the line's trailing comment, e.g. "Cell 3 Ramp Rich/Lean"

    @property
    def value(self) -> int:
        return int(self.text, 0)


@dataclass
class Table:
    label: str               # full assembler label, e.g. MPSHFT_OverboostFuel...
    cname: str               # short name, e.g. MPSHFT
    lname: str
    group: str
    tbltype: int
    subtype: str
    xaxis: Axis | None
    yaxis: Axis | None
    desc: str
    choices: list[str] = field(default_factory=list)
    mapaxis: str | None = None
    tags: dict[str, str] = field(default_factory=dict)
    data: list[Datum] = field(default_factory=list)
    kind: Kind = Kind.RAW
    tag_lines: dict[str, int] = field(default_factory=dict)  # tag -> line index, for in-place edits

    def choice_options(self) -> list[tuple[str, int]]:
        """(label, raw) pairs for CHOICE tables, from `;mpchoices label raw ...`."""
        toks = self.choices
        try:
            return [(toks[i].replace("_", " "), int(toks[i + 1], 16)) for i in range(0, len(toks) - 1, 2)]
        except ValueError:
            return []

    @property
    def path(self) -> list[str]:
        return [p.replace("_", " ") for p in self.group.strip("\\").split("\\") if p]
