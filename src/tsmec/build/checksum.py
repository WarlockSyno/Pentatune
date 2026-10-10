"""ROM checksum, as checked by CaculateChecksum in T-SMEC v19 (fault 53).

The firmware sums every byte from 0x8000 to 0xFFFF, skipping the on-chip
EEPROM window 0xB600-0xB7FF, and compares the low byte of the sum with the
low byte of the ECU ID (ENDITM, 0x8003). One spare byte is adjusted so the
two match. MP Tuner always uses the byte at 0xFF50 (its template line
"checksum n 8003 FF50"; the CHKFIX table just shows that byte), and so does
this suite whenever the firmware leaves 0xFF50 free, so builds come out byte
for byte the same as MP Tuner's. CHKFIX (0x800C) is the fallback.
"""
from __future__ import annotations

ROM_BASE = 0x8000
EEPROM = (0xB600 - ROM_BASE, 0xB800 - ROM_BASE)
TARGET_OFFSET = 0x8003 - ROM_BASE  # ENDITM_ECUID + 1
MP_TUNER_FIX = 0xFF50              # where MP Tuner puts the correction ("checksum n 8003 FF50")


def rom_sum(image: bytes) -> int:
    if len(image) != 0x8000:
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
    if len(image) != 0x8000:
        return None
    return (image[0x7FFE] << 8) | image[0x7FFF]


def reset_ok(image: bytes) -> bool:
    """A runnable image's reset vector points into the ROM (a blank one reads 0xFFFF)."""
    v = reset_vector(image)
    return v is not None and ROM_BASE <= v < 0xFFC0
