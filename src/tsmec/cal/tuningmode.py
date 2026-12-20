"""Tuning mode: freeze the adaptives while you build the base tune.

The SMEC tuning FAQ (fast_archive/lm-smec-sbecd-tuning-faq.txt) says to set
NoCellUpdateAboveThisMAP (MAPLIM), AdaptiveRetard_MinMAPForAdjustment (ARMPIC)
and StopAdaptiveWGWhenMapIsThisCloseToBoostTarget (MPROOF) to 0xFF, noting the
stock values to put back. Checked against T-SMEC v19:

    MAPLIM   ASM 3054-3056  MapValue > MAPLIM -> open loop flag -> no cell update (3277).
             0xFF would let the cells learn at every MAP, so tuning mode writes 0x00.
    ARMPIC   ASM 7946, 7994 MapValue <= ARMPIC -> learned retard not applied. 0xFF: never applied.
    MPROOF   ASM 9623       T1 wastegate adaptive steps up only when the error is >= MPROOF. 0xFF: never.
    MPDEL1   ASM 9602       T1 wastegate adaptive steps down only when overshoot >= MPDEL1. 0xFF: never.
    T2MPROOF ASM 9894       same as MPROOF for T2 boost control (OPTN2 T2_Boost_Control).
    T2MPFLOR ASM 9924       T2 step-down gate. 0xFF: never.

The learned values themselves stay in RAM; watch them with adaptive_channels().

    enable(cal, settings=SETTINGS)   saves the old bytes in a `;pentatune-tuningmode NAME=0xNN,...`
                                      comment line (plain ';', deliberately not an ';mp' tag, so
                                      MPTune opens the file without its "Unknown table definition
                                      code" warning; the legacy `;mptuningmode` form is still read),
                                      then writes the tuning values; one undo step
    disable(cal)                     puts the saved bytes back and removes the line; one undo step
    is_enabled(cal)                  -> bool
    saved(cal)                       -> {name: raw} from the header line
    adaptive_channels(asm, map_bar)  -> list[AdaptiveChannel] for a live "learned values" view
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..logger.channels import Channel, load_channels
from .parser import CalFile

# The bookkeeping line must stay OUT of the ';mp' namespace: MPTune treats every ';mp...' line as
# its own vocabulary and warns "Unknown table definition code at location N" about any code it does
# not know, so the legacy `;mptuningmode` form made every re-open of a tuning-mode tune in MPTune
# look corrupt. enable() writes the plain-comment form; the legacy one is still read (found, parsed
# and removed) so tunes saved by older Pentatune versions keep working.
TAG = "mptuningmode"               # legacy form; the parser registers it in header_lines
TAG_NEW = "pentatune-tuningmode"   # what enable() writes: a plain ';' comment MPTune ignores
TAG_LINE_RE = re.compile(rf"^\s*;(?:{TAG}|{TAG_NEW})\b[ \t]*(.*)$")


@dataclass(frozen=True)
class Setting:
    table: str
    value: int
    effect: str


SETTINGS: tuple[Setting, ...] = (
    Setting("MAPLIM", 0x00, "fuel adaptive cells stop learning"),
    Setting("ARMPIC", 0xFF, "learned knock retard is not applied"),
    Setting("MPROOF", 0xFF, "T1 wastegate adaptive stops stepping up"),
    Setting("MPDEL1", 0xFF, "T1 wastegate adaptive stops stepping down"),
    Setting("T2MPROOF", 0xFF, "T2 wastegate adaptive stops stepping up"),
    Setting("T2MPFLOR", 0xFF, "T2 wastegate adaptive stops stepping down"),
)
# The FAQ's own recipe, for reference: note MAPLIM = 0xFF does the opposite in v19.
FAQ_SETTINGS = (Setting("MAPLIM", 0xFF, "FAQ"), Setting("ARMPIC", 0xFF, "FAQ"), Setting("MPROOF", 0xFF, "FAQ"))


def _tag_line(cal: CalFile) -> int | None:
    for i, line in enumerate(cal.lines):
        if TAG_LINE_RE.match(line):
            return i
        if cal.tables and cal.tables[0].data and i >= cal.tables[0].data[0].line:
            return None
    return None


def is_enabled(cal: CalFile) -> bool:
    return _tag_line(cal) is not None


def saved(cal: CalFile) -> dict[str, int]:
    i = _tag_line(cal)
    if i is None:
        return {}
    out = {}
    for part in TAG_LINE_RE.match(cal.lines[i]).group(1).split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = int(v.strip(), 0)
    return out


def _insert_at(cal: CalFile) -> int:
    for key in ("mpbar", "mpinjsize", "mpassmfile", "mpver"):
        if key in cal.header_lines:
            return cal.header_lines[key] + 1
    return 0


def enable(cal: CalFile, settings: tuple[Setting, ...] = SETTINGS) -> list[Setting]:
    """Turn tuning mode on. Returns the settings applied (tables the cal lacks are skipped)."""
    if is_enabled(cal):
        raise ValueError("tuning mode is already on")
    use = [s for s in settings if s.table in cal.by_name and cal.by_name[s.table].data]
    if not use:
        raise ValueError("this cal has none of the adaptive threshold tables")
    keep = ",".join(f"{s.table}=0x{cal.raw(s.table):02X}" for s in use)
    with cal.edit("Tuning mode on"):
        cal.replace_lines(_insert_at(cal), 0, [f";{TAG_NEW} {keep}"])
        for s in use:
            cal.set_raw(cal.by_name[s.table], 0, s.value)
    return use


def disable(cal: CalFile) -> dict[str, int]:
    """Turn tuning mode off: restore the saved bytes. Returns what was restored."""
    i = _tag_line(cal)
    if i is None:
        raise ValueError("tuning mode is not on")
    old = {k: v for k, v in saved(cal).items() if k in cal.by_name}
    with cal.edit("Tuning mode off"):
        for k, v in old.items():
            cal.set_raw(cal.by_name[k], 0, v)
        cal.replace_lines(i, 1, [])
    if cal.header_lines.get(TAG) == i:   # legacy line only: the parser registered it as an ';mp' tag,
        cal.header_lines.pop(TAG)        # so forget the stale line number (the plain-comment form is
        cal.header.pop(TAG, None)        # never registered, nothing to clean up for it)
    return old


# ---------- learned values, live ----------

ADAPTIVE_GROUPS = (
    ("Fuel cells", [f"AutoCalCell{i}" for i in range(12)] + ["AutoCalCell12idle"]),
    ("Wastegate cells", [f"DCCOR{i}_" for i in range(1, 6)]),
    ("Knock retard", [f"Cylinder{i}Retard" for i in range(1, 5)]),
    ("Adaptive retard", ["AdaptiveRetardIndex"]),
)


@dataclass
class AdaptiveChannel:
    group: str
    channel: Channel

    @property
    def unit(self) -> str:
        return self.channel.unit


def adaptive_channels(asm, map_bar: float = 2.0) -> list[AdaptiveChannel]:
    """The learned-value channels the logger can read, grouped, in display order."""
    chans = load_channels(asm, map_bar)
    out = []
    for group, symbols in ADAPTIVE_GROUPS:
        for s in symbols:
            c = next((c for c in chans if c.symbol == s or (s.endswith("_") and c.symbol.startswith(s))), None)
            if c:
                out.append(AdaptiveChannel(group, c))
    return out
