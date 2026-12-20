"""Motorola S-record to a 32K ROM image (0x8000-0xFFFF), unused bytes 0xFF.

Records are checked for count/line-length agreement and a correct one's
complement checksum before any byte reaches an image: a build that reads a
corrupted .s19 must fail, not silently produce a short ROM.
"""
from __future__ import annotations

from pathlib import Path

from ..platform import TSMEC_V19

_ROM = TSMEC_V19.need_window("rom")     # a plain S-record of the ROM window, no bank trickery (ticket 03)
ROM_BASE = _ROM.start
ROM_SIZE = _ROM.size


def _records(path: str | Path):
    """(address, data) for every S1 record. Other record types (S0 headers,
    S9/S5 trailers) are skipped."""
    for no, line in enumerate(Path(path).read_text().splitlines(), 1):
        line = line.strip()
        if not line.startswith("S1"):
            continue
        try:
            n, addr = int(line[2:4], 16), int(line[4:8], 16)
        except ValueError:
            raise ValueError(f"line {no}: not an S1 record: {line!r}") from None
        if n < 3 or len(line) != 2 * (n + 2):
            raise ValueError(f"line {no}: record length {len(line) // 2} disagrees with count {n}")
        data = bytes.fromhex(line[8:8 + 2 * (n - 3)])
        if (n + (addr >> 8) + (addr & 0xFF) + sum(data) + int(line[-2:], 16)) & 0xFF != 0xFF:
            raise ValueError(f"line {no}: bad checksum at {addr:#06x}")
        if addr + len(data) > 0x10000:
            raise ValueError(f"line {no}: record at {addr:#06x} runs past 0xFFFF")
        yield addr, data


def s19_addresses(path: str | Path) -> set[int]:
    """Every address an S-record file writes."""
    out = set()
    for addr, data in _records(path):
        out.update(range(addr, addr + len(data)))
    return out


def s19_to_image(path: str | Path, base: int = ROM_BASE, size: int = ROM_SIZE) -> bytes:
    mem = bytearray([0xFF]) * size
    used: dict[int, int] = {}
    for addr, data in _records(path):
        for i, b in enumerate(data):
            a = addr + i
            if a in used and used[a] != b:
                raise ValueError(f"overlapping data at {a:#06x}")
            used[a] = b
            if base <= a < base + size:
                mem[a - base] = b
    return bytes(mem)
