"""Datalog channels, read from the `;MPScan;` tags on the RAM equates in the ASM.

Each tagged equate looks like

    EngineRpm_HB  == 0x005D;MPScan;RPM;word;rpm;0;0.00;8,000.00;1,000.00;250.00;1.00;0.00;8,192.00;gauge-a

fields after the address: MPScan, short name, byte|word, unit, display format,
gauge min, gauge max, major tick, minor tick, (unused, always 1.00), value at
raw 0, value at raw max, gauge style. A word is the _HB address and the byte
after it. Short name "None" means "not loggable on its own" (e.g. a _LB byte).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

TAG_RE = re.compile(r"^(\w+)\s*==\s*(0x[0-9A-Fa-f]+)\s*;MPScan;(.*)$")


@dataclass(frozen=True)
class Channel:
    name: str        # short name, e.g. RPM
    symbol: str      # RAM label in the ASM
    address: int
    unit: str
    lo: float        # engineering value at raw 0
    hi: float        # engineering value at raw max
    size: int = 1
    gauge_lo: float = 0.0
    gauge_hi: float = 255.0

    @property
    def raw_max(self) -> int:
        return 0xFF if self.size == 1 else 0xFFFF

    def to_eng(self, raw: int) -> float:
        return self.lo + (self.hi - self.lo) * raw / self.raw_max

    @property
    def addresses(self) -> list[int]:
        return [self.address] if self.size == 1 else [self.address, self.address + 1]


def _num(s: str) -> float:
    return float(s.replace(",", ""))


# AFRatio is the output of the WB2AFR lookup (T-SMEC v19, ReadWideband), so it
# carries WB2AFR's y scaling: 10 to 20 AFR over 0-255 in the templates. The ASM
# tags it 0 to 100, which can't be right for an AFR.
AFR_RANGE = (10.0, 20.0)


def afr_range(cal) -> tuple[float, float]:
    """AFRatio's scaling from the tune's WB2AFR y axis, or the template default."""
    t = cal.by_name.get("WB2AFR") if cal else None
    return (t.yaxis.lo, t.yaxis.hi) if t and t.yaxis else AFR_RANGE


def load_channels(asm: str | Path, map_bar: float = 2.0, afr: tuple[float, float] | None = AFR_RANGE) -> list[Channel]:
    """All loggable RAM values in the firmware, in address order.

    The MAP channels are tagged for a 2-bar sensor; with `map_bar` set from the
    calibration their range is scaled to match (inferred, check against a gauge).
    AFRatio takes the WB2AFR scaling (`afr`, see AFR_RANGE) instead of its tag.
    """
    out: dict[str, Channel] = {}
    for line in Path(asm).read_text(encoding="latin-1").splitlines():
        m = TAG_RE.match(line.strip())
        if not m:
            continue
        sym, addr, rest = m.group(1), int(m.group(2), 16), m.group(3).split(";")
        if len(rest) < 11 or rest[0] == "None":
            continue
        try:
            ch = Channel(name=rest[0], symbol=sym, address=addr, unit=rest[2],
                         size=2 if rest[1] == "word" else 1,
                         gauge_lo=_num(rest[4]), gauge_hi=_num(rest[5]),
                         lo=_num(rest[9]), hi=_num(rest[10]))
        except ValueError:
            continue
        if ch.unit == "psi" and map_bar != 2.0:
            ch = replace(ch, hi=ch.lo + (ch.hi - ch.lo) * map_bar / 2, gauge_hi=ch.gauge_hi * map_bar / 2)
        if ch.symbol == "AFRatio" and afr:
            ch = replace(ch, lo=afr[0], hi=afr[1], gauge_lo=afr[0], gauge_hi=afr[1])
        out.setdefault(ch.name, ch)
    return sorted(out.values(), key=lambda c: c.address)


# What the dashboard and a default log show, by short name. These are the
# channels the emulator plan asks for; any that the firmware lacks are skipped.
DEFAULT_NAMES = ["RPM", "MAP", "TPSV", "COOL", "BATV", "VEHSPD", "AFRatio", "O2SensorValue",
                 "FINADV", "WGDC", "BSTT", "InjPW", "AISPOS", "RT1", "RT2", "RT3", "RT4", "TurbFlg",
                 "BARO", "PkMAP", "PkAFR", "PkRT", "PkLoop"]   # BARO: boost = MAP - BARO, not MAP - 14.7


def pick(channels: list[Channel], names: list[str] = DEFAULT_NAMES) -> list[Channel]:
    by = {c.name: c for c in channels}
    return [by[n] for n in names if n in by]


# A small built-in set so the app's simulated dashboard works with no ASM loaded.
SIMULATED = [
    Channel("RPM", "EngineRpm_HB", 0x5D, "rpm", 0, 8192, 2, 0, 8000),
    Channel("MAP", "MapValue", 0x63, "psi", 0, 29, 1, 0, 30),
    Channel("AFRatio", "AFRatio", 0xCE, "ratio", 0, 100, 1, 10, 20),
    Channel("WGDC", "CurrentWastegateDutyCycle", 0x0A, "%", 0, 127, 1, 0, 99),
    Channel("FINADV", "FinalAdvanceActual", 0xD0, "deg", -64, 64, 1, -10, 45),
    Channel("PkRT", "PeakRec_KnockMax", 0xB4, "deg", 0, 127, 1, 0, 10),
]
