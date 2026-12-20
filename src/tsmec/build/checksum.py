"""ROM checksum, as checked by CaculateChecksum in T-SMEC v19 (fault 53).

The firmware sums every byte from 0x8000 to 0xFFFF, skipping the on-chip
EEPROM window 0xB600-0xB7FF, and compares the low byte of the sum with the
low byte of the ECU ID (ENDITM, 0x8003). One spare byte is adjusted so the
two match. MPTune always uses the byte at 0xFF50 (its template line
"checksum n 8003 FF50"; the CHKFIX table just shows that byte), and so does
this suite whenever the firmware leaves 0xFF50 free, so builds come out byte
for byte the same as MPTune's. CHKFIX (0x800C) is the fallback.

Since ticket 03 the numbers this module ships come from the platform profile
(`tsmec.platform`, the `tsmec-v19` profile): the ROM and EEPROM windows, and
the checksum model's target and fixer addresses. This module stays the
*implementation* of that model; other modules read these constants rather
than re-deriving them.
"""
from __future__ import annotations

from ..platform import TSMEC_V19

_ROM = TSMEC_V19.need_window("rom")
_EEPROM = TSMEC_V19.need_window("eeprom")
_MODEL = TSMEC_V19.checksums[0]         # the additive byte sum this module implements
_TARGET, _FIXERS = _MODEL.target, _MODEL.fixers
if _TARGET is None or not _FIXERS:      # a checksum model that cannot be fixed is a broken profile, say so where it breaks
    raise ValueError(f"{TSMEC_V19.id}: checksum model {_MODEL.name!r} has no target field or fixer bytes; "
                     "build/checksum.py has nothing to resolve")

ROM_BASE = _ROM.start                   # image offset 0 = this CPU address (the 32k-bin layout)
ROM_SIZE = _ROM.size                    # the length of a 32K image
EEPROM = (_EEPROM.start - ROM_BASE, _EEPROM.end - ROM_BASE)   # as image offsets
TARGET_OFFSET = _TARGET.address - ROM_BASE                    # ENDITM_ECUID + 1
MPTUNE_FIX = _FIXERS[0].address         # where MPTune puts the correction ("checksum n 8003 FF50")


def rom_sum(image: bytes) -> int:
    if len(image) != ROM_SIZE:
        raise ValueError(f"expected a 32K image, got {len(image)} bytes")
    return (sum(image[:EEPROM[0]]) + sum(image[EEPROM[1]:])) & 0xFF


def is_valid(image: bytes) -> bool:
    return rom_sum(image) == image[TARGET_OFFSET]


def fix(image: bytes, chkfix_addr: int) -> bytes:
    """Return a copy of the image with CHKFIX set so the checksum passes."""
    off = chkfix_addr - ROM_BASE
    if EEPROM[0] <= off < EEPROM[1] or off == TARGET_OFFSET:
        raise ValueError(f"CHKFIX at {chkfix_addr:#06x} can't be inside the summed target or EEPROM window")
    out = bytearray(image)
    out[off] = (out[off] + image[TARGET_OFFSET] - rom_sum(image)) & 0xFF
    return bytes(out)


def reset_vector(image: bytes) -> int | None:
    """The reset vector (0xFFFE) of a 32K image, or None for other sizes."""
    if len(image) != ROM_SIZE:
        return None
    return (image[ROM_SIZE - 2] << 8) | image[ROM_SIZE - 1]


def reset_ok(image: bytes) -> bool:
    """A runnable image's reset vector points into the ROM (a blank one reads 0xFFFF)."""
    v = reset_vector(image)
    return v is not None and ROM_BASE <= v < 0xFFC0
