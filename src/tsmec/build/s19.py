"""Motorola S-record to a 32K ROM image (0x8000-0xFFFF), unused bytes 0xFF."""
from __future__ import annotations

from pathlib import Path


def s19_addresses(path: str | Path) -> set[int]:
    """Every address an S-record file writes."""
    out = set()
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line.startswith("S1"):
            n, addr = int(line[2:4], 16), int(line[4:8], 16)
            out.update(range(addr, addr + n - 3))
    return out


def s19_to_image(path: str | Path, base: int = 0x8000, size: int = 0x8000) -> bytes:
    mem = bytearray([0xFF]) * size
    used: dict[int, int] = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line.startswith("S1"):
            continue
        n = int(line[2:4], 16)
        addr = int(line[4:8], 16)
        data = bytes.fromhex(line[8:8 + 2 * (n - 3)])
        for i, b in enumerate(data):
            a = addr + i
            if a in used and used[a] != b:
                raise ValueError(f"overlapping data at {a:#06x}")
            used[a] = b
            if base <= a < base + size:
                mem[a - base] = b
    return bytes(mem)
