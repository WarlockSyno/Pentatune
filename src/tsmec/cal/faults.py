"""Fault codes: the ECU's stored-fault list, the flash-code table and the fault mask tables.

How T-SMEC v19 really stores faults (traced from the ASM, not from the RAM comments):

* Every fault is thrown with a fault *index* in A (`ldd #0xIIBB`, then
  ThrowNonCriticalError / ThrowCriticalError, ASM 4370-4460).
* The eight bytes 0x1E-0x25 (ErrorBitRegister0-3, ErrorBitRegisterStored0-3)
  are one list of up to eight fault indexes, newest in 0x25: a new fault is
  removed from the list if present and pushed in at 0x25, shifting older ones
  down (ASM 4420-4436). Zero is an empty slot.
* The two-digit Chrysler code is ErrorCodesToDash_Table[index] read as BCD
  (FlashCodesOutOnCEL, ASM 4116-4220; the table is at ASM 4223).
* A pushed fault is also queued for EEPROM history at 0xB620-0xB65F (ASM 4440-4456),
  and the CEL flash-out reads EEPROM 0xB618+n for slots past the eight RAM bytes.
  Neither the hi-speed logger (RAM 0x00-0xFF) nor the Ostrich can see that EEPROM,
  so the suite shows only the RAM list.
* DRB 0x17 clears the list with the engine stopped (logger.drb.clear_codes), not
  running as some guides say: ClearErrorCodes only counts when DistOF > 0x28.

The bit-per-code comments on those RAM equates (ASM 451-522) are the stock
SMEC layout and do not describe this firmware; they are kept only as the
source of the code descriptions and as `legacy_register` / `legacy_bit`.

Masks:

* FLTMSK..FLTMSK7 hold fault *indexes* (not bits). A thrown index found in
  that zero-terminated list is ignored: not stored, and the caller's limp-in
  reaction is skipped too (ASM 4377-4384, carry clear).
* IPLMSK / IPLMSK2 pick which limp-in flags (RAM b45_IPL1 / b46_IPL2) light
  the power-loss light (ASM 4572-4583).
* PIAMSK / PIBMSK enable the output-driver check on PIA1 port A / B bits
  (ASM 4286, 4344); the fault each bit raises comes from PIA1AManipulation_Table.

API:
    fault_map(asm)                    -> list[Fault], one per table index (index 0 is unused)
    decode(values, asm)               -> list[Fault] stored now, newest first
    channels_needed(asm)              -> list[ChannelRef] for the eight list bytes
    masked_faults(cal, asm)           -> list[Fault] in the FLTMSK list
    set_fault_masked(cal, code, masked, asm)   one undo step; masks every index of that code
    masks(cal, asm)                   -> list[MaskBit] for IPLMSK, IPLMSK2, PIAMSK, PIBMSK
    set_mask(cal, cname, bit, on)     one undo step
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .model import Kind
from .parser import CalFile

LIST_SYMBOLS = ["ErrorBitRegister0", "ErrorBitRegister1", "ErrorBitRegister2", "ErrorBitRegister3",
                "ErrorBitRegisterStored0", "ErrorBitRegisterStored1", "ErrorBitRegisterStored2",
                "ErrorBitRegisterStored3"]
MASK_LIST = ["FLTMSK", "FLTMSK2", "FLTMSK3", "FLTMSK4", "FLTMSK5", "FLTMSK6", "FLTMSK7"]

# Codes the ASM comments don't describe: the standard Chrysler list.
CHRYSLER = {
    61: "Baro read solenoid",
    62: "EMR mileage not stored",
    63: "EEPROM write denied",
}

# Codes whose ASM comment is the stock SMEC meaning but v19 throws them for something else
FIXED_TEXT = {
    37: "Part throttle unlock (torque converter) solenoid circuit "
        "(the ASM comment says Barometric Read Solenoid; in v19 the baro solenoid is code 61)",
}

# Where each index is thrown in v19, from the `ldd #0xIIBB` before each call.
SET_BY = {
    1: "distributor sync, via ErrorBitManipulation_Table (ASM 4466-4489)",
    2: "ROM checksum (ASM 4113) and the internal battery temperature sensor out of range (ASM 1648)",
    3: "O2 stuck rich, no switch for LTHTIM (ASM 3138-3147)",
    4: "O2 stuck lean, no switch for LTHTIM (ASM 3138-3147)",
    5: "charging system check (ASM 4653)",
    6: "charging system check (ASM 4659)",
    7: "overboost cut (ASM 5605, 5710)",
    8: "battery volts high with the alternator field off (ASM 9242)",
    9: "ignition coil check (ASM 4739)",
    10: "ASD relay output, PIA1 A bit 5 (ASM 4286-4311)",
    11: "charging, via ErrorBitManipulation_Table (ASM 4466-4489)",
    12: "part throttle unlock output, PIA1 A bit 2 (ASM 4286-4311)",
    13: "wastegate solenoid output, PIA1 B bit 6 (ASM 4344-4355)",
    14: "fan relay output, PIA1 A bit 4 (ASM 4286-4311)",
    15: "speed control (ASM 8483, 8499)",
    16: "A/C relay output, PIA1 A bit 3 (ASM 4286-4311)",
    17: "EGR solenoid output, PIA1 B bit 7 (ASM 4365-4367)",
    18: "purge solenoid output, PIA1 A bit 1 (ASM 4286-4311)",
    20: "injector driver, via ErrorBitManipulation_Table (ASM 4466-4489)",
    21: "injector driver, via ErrorBitManipulation_Table (ASM 4466-4489)",
    23: "injector A current (ASM 4770-4777)",
    24: "injector B current (ASM 4770-4777)",
    25: "AIS motor (ASM 4710, and ErrorBitManipulation_Table)",
    26: "TPS out of range (ASM 7714)",
    27: "TPS out of range (ASM 7714)",
    28: "charge temp sensor out of range (ASM 7576)",
    29: "charge temp sensor out of range (ASM 7576)",
    30: "coolant sensor out of range (ASM 7651)",
    31: "coolant sensor out of range (ASM 7651)",
    32: "O2 sensor stuck in the middle (ASM 5025)",
    33: "thermostat: engine too cool (ASM 4985)",
    34: "battery voltage sense (ASM 4539)",
    35: "vehicle speed sensor (ASM 4696)",
    36: "MAP volts low (ASM 4876)",
    37: "MAP volts high (ASM 4878)",
    38: "MAP pneumatic, via ErrorBitManipulation_Table (ASM 4466-4489)",
    39: "MAP pneumatic: MAP doesn't move (ASM 4857)",
    40: "ignition coil verify (ASM 5118)",
    44: "ASD relay / no distributor pulses (ASM 5001)",
    46: "EGR system (ASM 5459)",
    47: "baro read solenoid output, PIA1 B bit 5 (ASM 4344-4361)",
}

# PIA1AManipulation_Table (ASM 4230): port A bit b -> table[8 + b]; port B bit b -> table[16 + b],
# which for bits 5-7 runs on into ErrorBitManipulation_Table (0x2F, 0x0D, 0x11). 0xFF = no fault.
PIA_FAULT_INDEX = {
    "PIAMSK": {1: 0x12, 2: 0x0C, 3: 0x10, 4: 0x0E, 5: 0x0A},
    "PIBMSK": {5: 0x2F, 6: 0x0D, 7: 0x11},
}
# Limp-in flag bits and the fault index whose throw sets them (bset after the call).
IPL_FAULT_INDEX = {
    "IPLMSK": {0: [0x1C, 0x1D], 1: [0x1E, 0x1F], 2: [0x06], 4: [0x22], 5: [0x24, 0x25], 6: [0x1A, 0x1B],
               7: [0x27]},      # ASM 7579, 7659, 4662, 4542, 4881, 7717, 4860
    "IPLMSK2": {3: [0x0D], 4: [0x17, 0x18], 7: [0x2E]},     # ASM 4355, 4779, 5461
}
IPL_MAJOR_NOTE = "set by any critical fault (ThrowCriticalError with EGR configured, ASM 4372-4376)"


@dataclass(frozen=True)
class Fault:
    code: int                     # Chrysler two-digit code, e.g. 45
    index: int                    # fault index stored in the RAM list and in FLTMSK
    description: str
    source: str                   # "asm" (RAM equate comments) or "chrysler" (standard SMEC list)
    set_by: str = ""              # where v19 throws it, if found
    legacy_register: str = ""     # stock bit layout from the ASM comments (not used by v19)
    legacy_bit: int | None = None


@dataclass
class ChannelRef:
    name: str          # logger short name, or the RAM symbol if not a channel
    symbol: str
    address: int
    in_channel_list: bool


@dataclass
class MaskBit:
    table: str
    bit: int
    label: str                    # MP Tuner's label
    is_set: bool
    effect: str                   # what a set bit does
    faults: list[Fault] = field(default_factory=list)


_TABLE_RE = re.compile(r"^ErrorCodesToDash_Table:")
_BYTES_RE = re.compile(r"^\s*\.byte\s+(.*?)\s*(;.*)?$")
_REG_RE = re.compile(r"^(ErrorBitRegister[0-3])\s*==")
_BITDEF_RE = re.compile(r"^\s+b\w+\s*=\s*\$%([01]{8})\s*;\s*(\d\d)\s+(.*)$")
_EQU_RE = re.compile(r"^(\w+)\s*==\s*(0x[0-9A-Fa-f]+)")


def _read(asm) -> list[str]:
    return Path(asm).read_text(encoding="latin-1").splitlines()


def dash_table(asm) -> list[int]:
    """ErrorCodesToDash_Table, one BCD code per fault index."""
    lines, out, on = _read(asm), [], False
    for line in lines:
        if _TABLE_RE.match(line):
            on = True
            continue
        if on:
            m = _BYTES_RE.match(line)
            if not m:
                break
            out += [int(t, 16) for t in m.group(1).split(",") if t.strip()]
    if not out:
        raise ValueError("ErrorCodesToDash_Table not found in the ASM")
    return out


def _descriptions(lines: list[str]) -> dict[int, tuple[str, str, int]]:
    """Code -> (description, register, bit) from the comments on ErrorBitRegister0-3."""
    out, reg = {}, None
    for line in lines:
        m = _REG_RE.match(line)
        if m:
            reg = m.group(1)
            continue
        if reg and (b := _BITDEF_RE.match(line)):
            text = b.group(3).strip()
            if text.lower().startswith("nothing"):
                text = "Overboost"
            out.setdefault(int(b.group(2)), (text, reg, int(b.group(1), 2).bit_length() - 1))
        elif reg and line.strip() and not line[0].isspace():
            reg = None
    return out


def fault_map(asm) -> list[Fault]:
    """Every fault index in ErrorCodesToDash_Table (from 1; index 0 is an empty slot)."""
    lines = _read(asm)
    table, desc = dash_table(asm), _descriptions(lines)
    out = []
    for i, bcd in enumerate(table):
        if i == 0:
            continue
        code = (bcd >> 4) * 10 + (bcd & 0x0F)
        if code in desc:
            text, reg, bit = desc[code]
            text = FIXED_TEXT.get(code, text)
            out.append(Fault(code, i, text, "asm", SET_BY.get(i, ""), reg, bit))
        else:
            out.append(Fault(code, i, CHRYSLER.get(code, "Unknown"), "chrysler" if code in CHRYSLER else "",
                             SET_BY.get(i, "")))
    return out


def _by_index(asm) -> dict[int, Fault]:
    return {f.index: f for f in fault_map(asm)}


def addresses(asm) -> dict[str, int]:
    out = {}
    for line in _read(asm):
        m = _EQU_RE.match(line)
        if m and m.group(1) in LIST_SYMBOLS:
            out[m.group(1)] = int(m.group(2), 16)
    return out


def channels_needed(asm) -> list[ChannelRef]:
    """The eight fault-list bytes, as logger channels where the ASM tags them, else by address."""
    from ..logger.channels import load_channels
    by_sym = {c.symbol: c for c in load_channels(asm)}
    addr = addresses(asm)
    out = []
    for s in LIST_SYMBOLS:
        c = by_sym.get(s)
        out.append(ChannelRef(c.name if c else s, s, c.address if c else addr[s], c is not None))
    return out


def decode(values: dict, asm) -> list[Fault]:
    """Faults in the ECU's list, newest first.

    `values` maps any of: logger names (ERR0..ERS3), RAM symbols, or addresses
    (0x1E-0x25) to the byte read there. Unknown indexes come back as code 0.
    """
    refs = channels_needed(asm)
    faults = _by_index(asm)
    out = []
    for r in reversed(refs):             # 0x25 (newest) first
        v = None
        for k in (r.name, r.symbol, r.address):
            if k in values:
                v = int(values[k])
                break
        if not v:
            continue
        out.append(faults.get(v, Fault(0, v, f"Unknown fault index {v}", "")))
    return out


# ---------- FLTMSK list ----------

def _list_tables(cal: CalFile):
    return [cal.by_name[n] for n in MASK_LIST if n in cal.by_name]


def masked_faults(cal: CalFile, asm) -> list[Fault]:
    """Faults in the FLTMSK list, in order; the firmware stops reading at the first zero."""
    faults = _by_index(asm)
    out = []
    for t in _list_tables(cal):
        v = t.data[0].value
        if not v:
            break
        out.append(faults.get(v, Fault(0, v, f"Unknown fault index {v}", "")))
    return out


def set_fault_masked(cal: CalFile, code: int, masked: bool, asm) -> list[int]:
    """Add or remove every index of a code in the FLTMSK list, as one undo step.

    Keeps the list packed (no zero before a used slot). Returns the new list.
    """
    idx = [f.index for f in fault_map(asm) if f.code == code]
    if not idx:
        raise ValueError(f"code {code} is not in ErrorCodesToDash_Table")
    tables = _list_tables(cal)
    now = [f.index for f in masked_faults(cal, asm)]
    new = [i for i in now if i not in idx] + (idx if masked else [])
    new = list(dict.fromkeys(new))
    if len(new) > len(tables):
        raise ValueError(f"the fault mask list has {len(tables)} slots; masking code {code} needs {len(new)}")
    with cal.edit(f"{'mask' if masked else 'unmask'} code {code}"):
        for t, v in zip(tables, new + [0] * (len(tables) - len(new))):
            cal.set_raw(t, 0, v)
    return new


# ---------- bit masks ----------

EFFECTS = {
    "IPLMSK": "this limp-in flag lights the power-loss light",
    "IPLMSK2": "this limp-in flag lights the power-loss light",
    "PIAMSK": "the output driver on this PIA1 port A pin is checked for faults",
    "PIBMSK": "the output driver on this PIA1 port B pin is checked for faults",
}


def masks(cal: CalFile, asm) -> list[MaskBit]:
    faults = _by_index(asm)
    out = []
    for name in ("IPLMSK", "IPLMSK2", "PIAMSK", "PIBMSK"):
        t = cal.by_name.get(name)
        if not t or t.kind != Kind.BITFIELD:
            continue
        v = t.data[0].value
        for b in range(8):
            label = t.choices[b].replace("_", " ") if b < len(t.choices) else f"bit{b}"
            if name in PIA_FAULT_INDEX:
                ids = [PIA_FAULT_INDEX[name][b]] if b in PIA_FAULT_INDEX[name] else []
            else:
                ids = IPL_FAULT_INDEX[name].get(b, [])
            effect = EFFECTS[name]
            if name == "IPLMSK2" and b == 6:
                effect += "; " + IPL_MAJOR_NOTE
            out.append(MaskBit(name, b, label, bool(v >> b & 1), effect, [faults[i] for i in ids if i in faults]))
    return out


def set_mask(cal: CalFile, cname: str, bit: int, on: bool) -> None:
    """Set or clear one bit of IPLMSK, IPLMSK2, PIAMSK or PIBMSK, as one undo step."""
    if cname not in EFFECTS:
        raise ValueError(f"{cname} is not a bit mask; use set_fault_masked for FLTMSK")
    from .firmware_features import set_bit
    set_bit(cal, cname, bit, on)
