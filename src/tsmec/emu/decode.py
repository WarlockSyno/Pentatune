"""68HC11 instruction decoder, built from the assembler's own opcode tables so the two can't disagree.

`decode(mem, addr)` -> Insn with the mnemonic, addressing mode, length and operand. Modes:
inh, imm, dir, ext, ix, iy, rel. Bit ops carry `mask` (and `target` for brset/brclr).
"""
from __future__ import annotations

from dataclasses import dataclass

from ..build.asm6811 import BITOPS, BRANCH, GENERAL, INHERENT, MEMORY

WIDE = {"ldd", "std", "ldx", "stx", "ldy", "sty", "lds", "sts", "subd", "addd", "cpx", "cpy", "cpd", "cmpd"}
WRITE = {"staa", "stab", "std", "stx", "sty", "sts", "clr"}
RMW = {"inc", "dec", "neg", "com", "lsr", "ror", "asr", "asl", "lsl", "rol", "bset", "bclr"}
CONTROL = {"jsr", "jmp", "bsr"}


@dataclass(frozen=True)
class Insn:
    addr: int
    mn: str
    mode: str
    length: int
    operand: int | None = None      # immediate value, memory address, or index offset
    mask: int | None = None
    target: int | None = None       # branch / jump / call target

    @property
    def end(self) -> int:
        return self.addr + self.length

    @property
    def width(self) -> int:
        return 2 if self.mn in WIDE else 1

    @property
    def writes(self) -> bool:
        return self.mn in WRITE or self.mn in RMW

    @property
    def reads(self) -> bool:
        return self.mn not in WRITE and self.mn not in CONTROL and self.mode not in ("inh", "rel", "imm")


def _table() -> dict[bytes, tuple[str, str, int]]:
    t: dict[bytes, tuple[str, str, int]] = {}

    def put(code: bytes, mn: str, mode: str, n: int):
        t.setdefault(code, (mn, mode, n))
    for mn, code in INHERENT.items():
        put(code, mn, "inh", len(code))
    for mn, op in BRANCH.items():
        put(bytes([op]), mn, "rel", 2)
    for mn, (base, imm, pre, prex, prey) in GENERAL.items():
        if imm:
            put(pre + bytes([base]), mn, "imm", len(pre) + 1 + imm)
        put(pre + bytes([base + 0x10]), mn, "dir", len(pre) + 2)
        put(pre + bytes([base + 0x30]), mn, "ext", len(pre) + 3)
        put(prex + bytes([base + 0x20]), mn, "ix", len(prex) + 2)
        put(prey + bytes([base + 0x20]), mn, "iy", len(prey) + 2)
    for mn, n in MEMORY.items():
        put(bytes([0x70 + n]), mn, "ext", 3)
        put(bytes([0x60 + n]), mn, "ix", 2)
        put(bytes([0x18, 0x60 + n]), mn, "iy", 3)
    for mn, (d, x) in BITOPS.items():
        extra = 1 if mn.startswith("br") else 0
        put(bytes([d]), mn, "dir", 3 + extra)
        put(bytes([x]), mn, "ix", 3 + extra)
        put(bytes([0x18, x]), mn, "iy", 4 + extra)
    return t


TABLE = _table()


def decode(mem, addr: int) -> Insn | None:
    """The instruction at `addr` (mem is indexable by full 16-bit address), or None if not an opcode."""
    two = bytes([mem[addr], mem[(addr + 1) & 0xFFFF]])
    hit = TABLE.get(two) if two[0] in (0x18, 0x1A, 0xCD) else None
    plen = 2
    if hit is None:
        hit, plen = TABLE.get(two[:1]), 1
    if hit is None:
        return None
    mn, mode, n = hit
    b = [mem[(addr + i) & 0xFFFF] for i in range(n)]
    rest = b[plen:]
    operand = mask = target = None
    if mode == "rel":
        off = rest[0] - 256 if rest[0] & 0x80 else rest[0]
        target = (addr + n + off) & 0xFFFF
    elif mn in BITOPS:
        operand, mask = rest[0], rest[1]
        if len(rest) > 2:
            off = rest[2] - 256 if rest[2] & 0x80 else rest[2]
            target = (addr + n + off) & 0xFFFF
    elif mode in ("dir", "ix", "iy"):
        operand = rest[0]
    elif mode == "ext":
        operand = rest[0] << 8 | rest[1]
    elif mode == "imm":
        operand = rest[0] if len(rest) == 1 else rest[0] << 8 | rest[1]
    if mn in ("jsr", "jmp") and mode in ("dir", "ext"):
        target = operand
    return Insn(addr, mn, mode, n, operand, mask, target)
