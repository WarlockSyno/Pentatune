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
    signed_scale: float | None = None   # set: raw is two's complement, this many units a count

    @property
    def raw_max(self) -> int:
        return 0xFF if self.size == 1 else 0xFFFF

    def to_eng(self, raw: int) -> float:
        if self.signed_scale is not None:
            half = 1 << (8 * self.size - 1)
            return (raw - 2 * half if raw >= half else raw) * self.signed_scale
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


# --- Per-channel tag overrides ------------------------------------------------------
# Some MPScan tags in the ASM carry scaling the firmware disproves. Each entry is one
# additive fix, keyed by channel short name (or RAM symbol), merged over the fields the
# tag parser produced in load_channels; a new fix is just another entry in this dict.
#
# FINADV (FinalAdvanceActual, RAM 0xD0): the ASM stores it as a signed byte in 0.5 deg
# units, offset 0 (T-SMEC v19 asm 7038 `staa FinalAdvanceActual`; the dwell code at 7042
# does `ldaa #0xa6` commented `0xa6 = 83deg`, i.e. 166 counts = 83 deg, and the
# anti-lag substitute works out to +-16 deg in the same scale). The tag's 0..255 ->
# -64..64 mapping adds a bogus -64 deg offset: key-on read -64 (raw 0, RAM zero-init)
# and idle read -48..-31 where the engine really sat at +16..+32 deg BTDC. Logs
# recorded before this fix keep their stored values: a log file holds decoded numbers,
# not raws, so old logs stay as they are.
#
# InjPW (InjectorPulsewidth_HB/LB, word at 0x5B/0x5C): the ASM stores output-compare timer
# ticks; TMSK2 = 0x02 sets the 68HC11 timer prescaler to /8 at a 2 MHz E-clock ("timer
# resolution = 4uSec per tick", asm 4920), so one raw count is 4 us and the value is
# raw * 0.004 ms (0 to 262.14 ms over the word), not the tag's raw * 0.75 "mSec" (ASM
# trace: idle raw 532 = 2.128 ms; key-on prime raw 8000 = PRSHOT cold 32 * 250 = 32 ms).
# The unit label "mSec" is kept: it is now correct. Logs recorded before this fix keep
# their stored values (187.5x too big).
TAG_OVERRIDES: dict[str, dict] = {
    "FINADV": dict(signed_scale=0.5, gauge_lo=-64.0, gauge_hi=64.0),
    "InjPW": dict(lo=0.0, hi=262.14, gauge_lo=0.0, gauge_hi=262.14),
}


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
        if ov := TAG_OVERRIDES.get(ch.name) or TAG_OVERRIDES.get(ch.symbol):
            ch = replace(ch, **ov)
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


# Named channel sets, offered by the Channels dialog's Preset list and by
# `pentatune log --preset <name>` (case-insensitive). "Default" IS the default
# list (pinned byte for byte by tests: growing it costs real ECU bandwidth);
# presets are additive, so a preset can name channels the default set leaves out.
# "Idle" is the small set for idle-quality work: target idle speed (TgtIdl, a word
# channel) plus the idle-relevant sensors and outputs. Names the firmware doesn't
# tag are simply skipped by pick(), so a preset never crashes on an ASM.
PRESETS: dict[str, list[str]] = {
    "Default": DEFAULT_NAMES,
    "Idle": ["RPM", "TgtIdl", "MAP", "MAPV", "TPSV", "COOL", "BATV", "InjPW", "FINADV",
             "AFRatio", "O2SensorValue", "O2CNTR", "ERS2", "ERS3"],
}


def preset_names(name: str) -> list[str]:
    """A preset's channel names by (case-insensitive) name; a copy, so callers can't
    mutate the preset. Unknown names raise KeyError."""
    for k, v in PRESETS.items():
        if k.lower() == name.lower():
            return list(v)
    raise KeyError(name)


# A small built-in set so the app's simulated dashboard works with no ASM loaded.
SIMULATED = [
    Channel("RPM", "EngineRpm_HB", 0x5D, "rpm", 0, 8192, 2, 0, 8000),
    Channel("MAP", "MapValue", 0x63, "psi", 0, 29, 1, 0, 30),
    Channel("AFRatio", "AFRatio", 0xCE, "ratio", 0, 100, 1, 10, 20),
    Channel("WGDC", "CurrentWastegateDutyCycle", 0x0A, "%", 0, 127, 1, 0, 99),
    Channel("FINADV", "FinalAdvanceActual", 0xD0, "deg", 0, 63.5, 1, -64, 64,
            signed_scale=0.5),   # lo/hi unused: signed 0.5 deg a count, like the live ASM channel
    Channel("PkRT", "PeakRec_KnockMax", 0xB4, "deg", 0, 127, 1, 0, 10),
]


# --- Replay-time channel derivation (ticket 49) --------------------------------------
# A log recorded with the MAPV volts column but no MAP psi (the 2026-12-15 channel
# sets) used to leave the analyze grid silently empty: nothing to bin boost on. The
# volts go through the same sensor scale the ECU and the live path use, so every
# consumer (analyze grid, histogram, compare channel list) sees the same MAP and
# BOOST (MAP - BARO) a live session would have shown.

def map_psi_from_volts(v: float, bar: float = 2.0,
                       mult: int | None = None, add: int | None = None) -> float:
    """The MAP psi a logged MAPV volt reading stands for, on the app's own scale:
    the 5 V / 8-bit A/D count (V/5*255, the same conversion
    emu.replay_check.volts_to_counts applies) fed through the ECU's
    ConvertMAPVoltsToValue (MAPMULT/MAPADD, cal/convert.py) onto the bar-rated psi
    scale (bar * 14.5 psi at byte 255). Without constants the MAP channel's linear
    tag scale stands in: count * bar * 14.5 / 255."""
    from ..cal.convert import PSI_PER_BAR
    counts = max(0, min(255, round(v / 5.0 * 255.0)))
    byte = counts if mult is None or add is None else \
        min(255, max(0, (counts * (256 + mult) + add) // 256))
    return byte * bar * PSI_PER_BAR / 255.0


def derive_channels(rows: list[dict], bar: float = 2.0,
                    mult: int | None = None, add: int | None = None) -> list[str]:
    """Add the replay-time derived channels to log rows, in place: MAP from the MAPV
    volts column (map_psi_from_volts) when the log has no MAP of its own, and BOOST
    (MAP - BARO, the live path's _derived definition) whenever it can be computed and
    isn't recorded already. Returns the derived channel names in order so callers can
    mark derived-vs-recorded (the source line, the log header)."""
    derived: list[str] = []
    if rows and any("MAPV" in r for r in rows) and not any("MAP" in r for r in rows):
        for r in rows:
            if "MAPV" in r:
                r["MAP"] = map_psi_from_volts(r["MAPV"], bar, mult, add)
        derived.append("MAP")
    if any("MAP" in r for r in rows) and not any("BOOST" in r for r in rows):
        for r in rows:
            if "MAP" in r:
                r["BOOST"] = r["MAP"] - r.get("BARO", 14.7)
        derived.append("BOOST")
    return derived
