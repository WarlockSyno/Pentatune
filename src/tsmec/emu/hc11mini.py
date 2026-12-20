# Vendored from smec_tools (hc11mini.py), the interpreter behind the 133 routine checks.
"""Small 68HC11 interpreter for subroutine-level tests. Only the opcodes needed
are implemented; anything else raises so gaps are visible, never silent."""
import re

from ..platform import TSMEC_V19

# The map this interpreter models, from the profile since ticket 03: the ROM window is
# what a `CPU(rom)` image is, writes below it land in RAM, the EEPROM window reads blank.
_ROM = TSMEC_V19.need_window("rom")
_EEPROM = TSMEC_V19.need_window("eeprom")
SIGN16 = TSMEC_V19.isa.sign_bit          # the 16-bit top bit, for the N/V flag arithmetic


def load_symbols(lst):
    sym = {}
    for l in open(lst, encoding='latin-1'):
        m = re.match(r'^\s+([0-9A-F]{4})\s.*?\s\d+\s+(\w+):', l)
        if m:
            sym.setdefault(m.group(2), int(m.group(1), 16))
            continue
        m = re.match(r'^\s+([0-9A-F]{4})\s+\d+\s+(\w+)\s*==?\s', l)
        if m:
            sym.setdefault(m.group(2), int(m.group(1), 16))
    return sym


class CPU:
    # Cycles per (index-page, opcode), keyed as step() decodes them: a
    # 0x18-prefixed op lands under ('y', op), everything else under ('x', op).
    # HC11 branch cost is fixed -- the third cycle (the PC+2+Rel add and the
    # $FFFF dummy read the cycle-by-cycle tables show) runs whether or not
    # the branch is taken: Motorola's Table 3-2 lists one number per mode,
    # Appendix A lists the same three-cycle sequence for every branch, and
    # BRN, which never branches, is documented as a 3-cycle instruction.
    # Values are from the M68HC11E Family Technical Data instruction-set
    # table (Motorola document M68HC11E/D, section 3.7) and the
    # cycle-by-cycle tables in Appendix A of the NXP M68HC11RM (Rev. 6.1),
    # cross-checked against the anchor counts NOP 2, LDAA imm 2, JSR ext 6,
    # BSR 6, MUL 10, RTS 5. Opcodes not listed add 0 cycles: only what
    # tests/test_hc11mini_opcodes.py verifies is here. CPD is the one
    # prefixed 16-bit op v19 runs: it lives on the 0x1A page (1A 83/93/A3/B3).
    CYCLES = {
        # inherent / single byte
        ('x', 0x02): 41,  # idiv
        ('x', 0x03): 41,  # fdiv
        ('x', 0x04): 3,  # lsrd (the asld twin just below)
        ('x', 0x05): 3,  # asld
        ('x', 0x06): 2,  # tap
        ('x', 0x08): 3,  # inx
        ('x', 0x09): 3,  # dex
        ('x', 0x0A): 2, ('x', 0x0B): 2,          # clv, sev
        ('x', 0x10): 2,  # sba
        ('x', 0x11): 2,  # cba
        ('x', 0x1B): 2,  # aba
        ('x', 0x16): 2,  # tab
        ('x', 0x17): 2,  # tba
        ('x', 0x19): 2,  # daa
        ('x', 0x30): 3,  # tsx
        ('x', 0x31): 3,  # ins
        ('x', 0x34): 3,  # des
        ('x', 0x35): 3,  # txs
        ('x', 0x32): 4, ('x', 0x33): 4,          # pula, pulb
        ('x', 0x36): 3, ('x', 0x37): 3,          # psha, pshb
        ('x', 0x38): 5, ('x', 0x3C): 4,          # pulx, pshx
        ('x', 0x39): 5,  # rts
        ('x', 0x3A): 3,  # abx
        ('x', 0x3D): 10,  # mul
        ('x', 0x40): 2, ('x', 0x50): 2,          # nega, negb
        ('x', 0x43): 2, ('x', 0x53): 2,          # coma, comb
        ('x', 0x44): 2, ('x', 0x54): 2,          # lsra, lsrb
        ('x', 0x46): 2, ('x', 0x56): 2,          # rora, rorb
        ('x', 0x47): 2, ('x', 0x57): 2,          # asra, asrb
        ('x', 0x48): 2, ('x', 0x58): 2,          # asla / lsla, aslb / lslb
        ('x', 0x49): 2, ('x', 0x59): 2,          # rola, rolb
        ('x', 0x4C): 2, ('x', 0x5C): 2,          # inca, incb
        ('x', 0x4A): 2, ('x', 0x5A): 2,          # deca, decb
        ('x', 0x4D): 2, ('x', 0x5D): 2,          # tsta, tstb
        ('x', 0x4F): 2, ('x', 0x5F): 2,          # clra, clrb
        ('y', 0x09): 4,  # dey
        ('y', 0x30): 4,  # tsy
        ('y', 0x35): 4,  # tys
        ('y', 0x38): 6,  # puly
        ('y', 0x3C): 5,  # pshy
        ('y', 0x3A): 4,  # aby
        ('y', 0x8F): 4,  # xgdy
        # relative (bra/bsr are unconditional but cost the same fixed 3/6).
        ('x', 0x20): 3, ('x', 0x22): 3, ('x', 0x23): 3, ('x', 0x24): 3,
        ('x', 0x25): 3, ('x', 0x26): 3, ('x', 0x27): 3, ('x', 0x28): 3,
        ('x', 0x29): 3, ('x', 0x2A): 3, ('x', 0x2B): 3, ('x', 0x2C): 3,
        ('x', 0x2D): 3, ('x', 0x2E): 3, ('x', 0x2F): 3,
        ('x', 0x12): 6, ('x', 0x13): 6,          # brset/brclr dir
        ('x', 0x1E): 7, ('x', 0x1F): 7,          # brset/brclr ix
        ('x', 0x14): 6, ('x', 0x15): 6,          # bset/bclr dir
        ('x', 0x1C): 7, ('x', 0x1D): 7,          # bset/bclr ix
        # immediate (8-bit groups: 2; dir 3, ix 4, ext 4 -- M68HC11E/D table 3-2)
        ('x', 0x80): 2, ('x', 0x81): 2, ('x', 0x82): 2, ('x', 0x84): 2,
        ('x', 0x85): 2, ('x', 0x86): 2, ('x', 0x88): 2, ('x', 0x89): 2,
        ('x', 0x8A): 2, ('x', 0x8B): 2,
        ('x', 0xC0): 2, ('x', 0xC1): 2, ('x', 0xC2): 2, ('x', 0xC4): 2,
        ('x', 0xC5): 2, ('x', 0xC6): 2, ('x', 0xC8): 2, ('x', 0xC9): 2,
        ('x', 0xCA): 2, ('x', 0xCB): 2,
        ('y', 0x80): 3, ('y', 0x81): 3, ('y', 0x82): 3, ('y', 0x84): 3,
        ('y', 0x85): 3, ('y', 0x86): 3, ('y', 0x88): 3, ('y', 0x89): 3,
        ('y', 0x8A): 3, ('y', 0x8B): 3,
        ('y', 0xC0): 3, ('y', 0xC1): 3, ('y', 0xC2): 3, ('y', 0xC4): 3,
        ('y', 0xC5): 3, ('y', 0xC6): 3, ('y', 0xC8): 3, ('y', 0xC9): 3,
        ('y', 0xCA): 3, ('y', 0xCB): 3,
        # direct page (8-bit groups)
        ('x', 0x90): 3, ('x', 0x91): 3, ('x', 0x92): 3, ('x', 0x94): 3,
        ('x', 0x95): 3, ('x', 0x96): 3, ('x', 0x97): 3, ('x', 0x98): 3,
        ('x', 0x99): 3, ('x', 0x9A): 3, ('x', 0x9B): 3,
        ('x', 0xD0): 3, ('x', 0xD1): 3, ('x', 0xD2): 3, ('x', 0xD4): 3,
        ('x', 0xD5): 3, ('x', 0xD6): 3, ('x', 0xD7): 3, ('x', 0xD8): 3,
        ('x', 0xD9): 3, ('x', 0xDA): 3, ('x', 0xDB): 3,
        # indexed (8-bit groups)
        ('x', 0xA0): 4, ('x', 0xA1): 4, ('x', 0xA2): 4, ('x', 0xA4): 4,
        ('x', 0xA5): 4, ('x', 0xA6): 4, ('x', 0xA7): 4, ('x', 0xA8): 4,
        ('x', 0xA9): 4, ('x', 0xAA): 4, ('x', 0xAB): 4,
        ('x', 0xE0): 4, ('x', 0xE1): 4, ('x', 0xE2): 4, ('x', 0xE4): 4,
        ('x', 0xE5): 4, ('x', 0xE6): 4, ('x', 0xE7): 4, ('x', 0xE8): 4,
        ('x', 0xE9): 4, ('x', 0xEA): 4, ('x', 0xEB): 4,
        # extended (8-bit groups)
        ('x', 0xB0): 4, ('x', 0xB1): 4, ('x', 0xB2): 4, ('x', 0xB4): 4,
        ('x', 0xB5): 4, ('x', 0xB6): 4, ('x', 0xB7): 4, ('x', 0xB8): 4,
        ('x', 0xB9): 4, ('x', 0xBA): 4,
        ('x', 0xF0): 4, ('x', 0xF1): 4, ('x', 0xF2): 4, ('x', 0xF4): 4,
        ('x', 0xF5): 4, ('x', 0xF6): 4, ('x', 0xF7): 4, ('x', 0xF8): 4,
        ('x', 0xF9): 4, ('x', 0xFA): 4,
        ('y', 0xA0): 5, ('y', 0xA6): 5, ('y', 0xA7): 5, ('y', 0xE0): 5,
        ('y', 0xE6): 5, ('y', 0xE7): 5,          # the 18-page 8-bit indexed pair
        # 16-bit loads/stores: ldd imm 3 dir 4 ix 5 ext 5; std dir 4 ix 5 ext 5
        ('x', 0xCC): 3, ('x', 0xDC): 4, ('x', 0xEC): 5, ('x', 0xFC): 5,
        ('x', 0xDD): 4, ('x', 0xED): 5, ('x', 0xFD): 5,
        ('x', 0x8E): 3,                          # lds imm
        ('x', 0xCE): 3, ('x', 0xDE): 4, ('x', 0xEE): 5, ('x', 0xFE): 5,
        ('x', 0xDF): 4, ('x', 0xEF): 5, ('x', 0xFF): 5,
        ('y', 0xCE): 4, ('y', 0xDE): 5, ('y', 0xEE): 6, ('y', 0xFE): 6,
        ('y', 0xDF): 5, ('y', 0xEF): 6, ('y', 0xFF): 6,
        # subd imm 4 dir 5 ix 6 ext 6; addd imm 4 dir 5 ix 6 ext 6
        ('x', 0x83): 4, ('x', 0x93): 5, ('x', 0xA3): 6, ('x', 0xB3): 6,
        ('x', 0xC3): 4, ('x', 0xD3): 5, ('x', 0xE3): 6, ('x', 0xF3): 6,
        ('y', 0xA3): 7, ('y', 0xE3): 7,          # 18-page subd/addd ind,Y
        # cpx imm 4 dir 5 ix 6 ext 6; cpy imm 5 dir 6 ix 7 ext 7
        ('x', 0x8C): 4, ('x', 0x9C): 5, ('x', 0xAC): 6, ('x', 0xBC): 6,
        ('y', 0x8C): 5, ('y', 0x9C): 6, ('y', 0xAC): 7, ('y', 0xBC): 7,
        # jumps and calls: jmp 3 (4 on the 18 page), jsr dir 5 ix 6, bsr 6
        ('x', 0x7E): 3, ('x', 0x6E): 3, ('y', 0x6E): 4,
        ('x', 0x9D): 5, ('x', 0xAD): 6, ('y', 0xAD): 7,
        ('x', 0xBD): 6, ('x', 0x8D): 6,          # jsr ext, bsr
        ('x', 0x3B): 12,                          # rti
        # cpd: the 0x1A page, same costs as the subd family it mirrors
        ('1a', 0x83): 5, ('1a', 0x93): 6, ('1a', 0xA3): 7, ('1a', 0xB3): 7,
        # dialect prefix pages the firmware's reachable stream runs
        ('1a', 0xEE): 6, ('cd', 0xEE): 6,        # ldy off,X / ldx off,Y
        # memory read-modify-write / store (ext 6, ix 6; the y-page pair 7)
        ('x', 0x78): 6, ('x', 0x68): 6, ('x', 0x79): 6, ('x', 0x69): 6,
        ('x', 0x7A): 6, ('x', 0x6A): 6, ('x', 0x7C): 6, ('x', 0x6C): 6,
        ('x', 0x7D): 6, ('x', 0x6D): 6, ('x', 0x7F): 6, ('x', 0x6F): 6,
        ('y', 0x78): 7, ('y', 0x68): 7, ('y', 0x79): 7, ('y', 0x69): 7,
        ('y', 0x7A): 7, ('y', 0x6A): 7, ('y', 0x7C): 7, ('y', 0x6C): 7,
        ('y', 0x7D): 7, ('y', 0x6D): 7, ('y', 0x7F): 7, ('y', 0x6F): 7,
    }

    def __init__(self, rom):
        self.m = bytearray(0x10000)
        for i in range(_ROM.start, _ROM.end):
            self.m[i] = rom[i - _ROM.start]
        for i in range(_EEPROM.start, _EEPROM.end):
            self.m[i] = 0xFF
        self.a = self.b = 0
        self.x = self.y = 0
        self.sp = 0xFF
        self.pc = 0
        self.n = self.z = self.v = self.c = 0
        # H: carry from bit 3, set by the add family only (add8/adc), never by
        # subtract/compare on the HC11. I: interrupt mask, set by SEI, cleared
        # by CLI. Neither is read by any firmware routine this interpreter
        # runs, but both modelled so flag tests can check them.
        self.h = self.i = 0
        self.cycles = 0
        self.stops = {}
        self.writes = []
        self.io_read = {}
        # io_write: addr -> callable(v), consulted before the shadow RAM store.
        # Peripheral models register these so the CPU sees registers, not memory.
        self.io_write = {}

    # memory
    def rd(self, a):
        a &= 0xFFFF
        if a in self.io_read:
            return self.io_read[a]() & 0xFF
        return self.m[a]

    def wr(self, a, v):
        a &= 0xFFFF
        self.writes.append((a, v & 0xFF))
        if a in self.io_write:
            self.io_write[a](v & 0xFF)
        if a < _ROM.start:
            self.m[a] = v & 0xFF

    def rd16(self, a):
        return (self.rd(a) << 8) | self.rd(a + 1)

    def f8(self):
        v = self.m[self.pc]
        self.pc = (self.pc + 1) & 0xFFFF
        return v

    def f16(self):
        return (self.f8() << 8) | self.f8()

    def push8(self, v):
        self.m[self.sp] = v & 0xFF
        self.sp = (self.sp - 1) & 0xFFFF

    def pull8(self):
        self.sp = (self.sp + 1) & 0xFFFF
        return self.m[self.sp]

    # flags
    def nz8(self, r):
        self.n = (r >> 7) & 1
        self.z = int((r & 0xFF) == 0)

    def nz16(self, r):
        self.n = (r >> 15) & 1
        self.z = int((r & 0xFFFF) == 0)

    def sub8(self, a, b, store=True):
        r = (a - b) & 0xFF
        self.nz8(r)
        self.c = int(b > a)
        self.v = int(((a ^ b) & (a ^ r) & 0x80) != 0)
        return r

    def add8(self, a, b):
        r = a + b
        self.c = int(r > 0xFF)
        # H is the carry from bit 3; only the add family (ADD, ADC, ABA)
        # touches it on the HC11 -- subtract and compare leave H alone.
        self.h = int((a & 0x0F) + (b & 0x0F) > 0x0F)
        rr = r & 0xFF
        self.v = int((~(a ^ b) & (a ^ rr) & 0x80) != 0)
        self.nz8(rr)
        return rr

    def logic(self, r):
        self.nz8(r)
        self.v = 0
        return r & 0xFF

    def rel(self):
        o = self.f8()
        return o - 256 if o & 0x80 else o

    def branch(self, cond):
        o = self.rel()
        if cond:
            self.pc = (self.pc + o) & 0xFFFF

    def d(self):
        return (self.a << 8) | self.b

    def ccr(self):
        """The CCR byte as the interrupt machinery stacks it: S (bit 7) and X
        (bit 6) always read back 1 per the M68HC11RM, then H I N Z V C."""
        return 0xC0 | self.h << 5 | self.i << 4 | self.n << 3 | self.z << 2 | self.v << 1 | self.c

    def set_ccr(self, b):
        """Inverse of ccr(); the S and X bits of the stacked byte are dropped,
        this interpreter has no stack-limit or XIRQ model."""
        self.h = (b >> 5) & 1
        self.i = (b >> 4) & 1
        self.n = (b >> 3) & 1
        self.z = (b >> 2) & 1
        self.v = (b >> 1) & 1
        self.c = b & 1

    def step(self):
        op = self.f8()
        idx = 'x'
        if op == 0x18:
            idx = 'y'
            op = self.f8()
        elif op == 0x1A:               # cpd page, and the X-indexed Y ops
            idx = '1a'
            op = self.f8()
        elif op == 0xCD:               # assembler's CD page: the Y-indexed X ops
            idx = 'cd'
            op = self.f8()
        self.cycles += self.CYCLES.get((idx, op), 0)
        ireg = self.y if idx in ('y', 'cd') else self.x

        def dir_():
            return self.f8()

        def ext():
            return self.f16()

        def ind():
            return (ireg + self.f8()) & 0xFFFF

        modes = {0x90: dir_, 0xA0: ind, 0xB0: ext, 0xD0: dir_, 0xE0: ind, 0xF0: ext}

        if op == 0x8F:      # xgdx / xgdy
            dd = self.d(); self.a, self.b = ireg >> 8, ireg & 0xFF
            if idx == 'x': self.x = dd
            else: self.y = dd
            return
        # ---- accumulator A/B group 0x80-0xFF
        if op >= 0x80:
            hi, lo = op & 0xF0, op & 0x0F
            isb = op >= 0xC0
            if lo in (0, 1, 2, 4, 5, 6, 8, 9, 0xA, 0xB) or (lo == 7 and hi not in (0x80, 0xC0)):
                if hi in (0x80, 0xC0):
                    if lo == 7:
                        raise NotImplementedError(hex(op))
                    val = self.f8()
                    addr = None
                else:
                    addr = modes[hi]()
                    val = None if lo == 7 else self.rd(addr)
                acc = self.b if isb else self.a
                if lo == 0:
                    acc = self.sub8(acc, val)
                elif lo == 1:
                    self.sub8(acc, val)
                elif lo == 2:
                    cin = self.c
                    r = (acc - val - cin) & 0xFF
                    self.c = int(val + cin > acc)
                    self.v = int(((acc ^ val) & (acc ^ r) & 0x80) != 0)
                    self.nz8(r)
                    acc = r
                elif lo == 4:
                    acc = self.logic(acc & val)
                elif lo == 5:
                    self.logic(acc & val)
                elif lo == 6:
                    acc = self.logic(val)
                elif lo == 7:
                    self.logic(acc)
                    self.wr(addr, acc)
                elif lo == 8:
                    acc = self.logic(acc ^ val)
                elif lo == 9:
                    cin = self.c
                    r = acc + val + cin
                    rr = r & 0xFF
                    self.h = int((acc & 0x0F) + (val & 0x0F) + cin > 0x0F)
                    self.v = int((~(acc ^ val) & (acc ^ rr) & 0x80) != 0)
                    self.c = int(r > 0xFF)
                    self.nz8(rr)
                    acc = rr
                elif lo == 0xA:
                    acc = self.logic(acc | val)
                elif lo == 0xB:
                    acc = self.add8(acc, val)
                if isb:
                    self.b = acc
                else:
                    self.a = acc
                return
            # 16-bit ops
            def val16():
                if hi in (0x80, 0xC0):
                    return self.f16()
                return self.rd16(modes[hi]())
            if not isb and lo == 3:      # subd (bare 83 page) / cpd (1A page)
                v = val16(); dd = self.d(); r = (dd - v) & 0xFFFF
                self.c = int(v > dd); self.v = int(((dd ^ v) & (dd ^ r) & SIGN16) != 0); self.nz16(r)
                if idx != '1a':          # cpd compares without storing
                    self.a, self.b = r >> 8, r & 0xFF
                return
            if isb and lo == 3:          # addd
                v = val16(); dd = self.d(); r = dd + v
                self.c = int(r > 0xFFFF); rr = r & 0xFFFF
                self.v = int((~(dd ^ v) & (dd ^ rr) & SIGN16) != 0); self.nz16(rr)
                self.a, self.b = rr >> 8, rr & 0xFF; return
            if not isb and lo == 0xC:    # cpx / cpy
                v = val16(); r = ((ireg if idx != 'cd' else self.x) - v) & 0xFFFF
                self.c = int(v > ireg); self.v = int(((ireg ^ v) & (ireg ^ r) & SIGN16) != 0)
                self.nz16(r); return
            if isb and lo == 0xC:        # ldd
                v = val16(); self.nz16(v); self.v = 0
                self.a, self.b = v >> 8, v & 0xFF; return
            if isb and lo == 0xD and hi != 0xC0:   # std
                a = modes[hi](); v = self.d(); self.nz16(v); self.v = 0
                self.wr(a, v >> 8); self.wr(a + 1, v & 0xFF); return
            if lo == 0xE:                # ldx/ldy (isb) , lds (not isb)
                v = val16(); self.nz16(v); self.v = 0
                if isb:
                    if idx in ('x', 'cd'): self.x = v
                    else: self.y = v
                else:
                    self.sp = v
                return
            if not isb and lo == 0xD:    # bsr (8D) / jsr
                if hi == 0x80:
                    o = self.rel(); tgt = (self.pc + o) & 0xFFFF
                else:
                    tgt = modes[hi]()
                self.push8(self.pc & 0xFF); self.push8(self.pc >> 8); self.pc = tgt; return
            if isb and lo == 0xF and hi != 0xC0:   # stx / sty
                a = modes[hi](); v = self.y if idx in ('y', '1a') else self.x
                self.nz16(v); self.v = 0
                self.wr(a, v >> 8); self.wr(a + 1, v & 0xFF); return
            raise NotImplementedError(hex(op))

        # ---- branches
        br = {0x20: lambda: True, 0x21: lambda: False,
              0x22: lambda: not (self.c or self.z), 0x23: lambda: bool(self.c or self.z),
              0x24: lambda: not self.c, 0x25: lambda: bool(self.c),
              0x26: lambda: not self.z, 0x27: lambda: bool(self.z),
              0x28: lambda: not self.v, 0x29: lambda: bool(self.v),
              0x2A: lambda: not self.n, 0x2B: lambda: bool(self.n),
              0x2C: lambda: not (self.n ^ self.v), 0x2D: lambda: bool(self.n ^ self.v),
              0x2E: lambda: not (self.z or (self.n ^ self.v)), 0x2F: lambda: bool(self.z or (self.n ^ self.v))}
        if op in br:
            self.branch(br[op]()); return

        # ---- bit ops
        if op in (0x12, 0x13, 0x14, 0x15, 0x1C, 0x1D, 0x1E, 0x1F):
            addr = self.f8() if op < 0x16 else (ireg + self.f8()) & 0xFFFF
            mask = self.f8()
            v = self.rd(addr)
            if op in (0x14, 0x1C):
                self.wr(addr, self.logic(v | mask)); return
            if op in (0x15, 0x1D):
                self.wr(addr, self.logic(v & ~mask & 0xFF)); return
            if op in (0x12, 0x1E):
                self.branch((~v & mask & 0xFF) == 0); return
            self.branch((v & mask) == 0); return

        # ---- inherent / memory single-operand
        if op == 0x39:
            self.pc = (self.pull8() << 8) | self.pull8(); return
        if op == 0x3B:                                       # rti
            self.set_ccr(self.pull8())
            self.b = self.pull8(); self.a = self.pull8()
            self.x = (self.pull8() << 8) | self.pull8()
            self.y = (self.pull8() << 8) | self.pull8()
            self.pc = (self.pull8() << 8) | self.pull8(); return
        if op in (0x02, 0x03):                               # idiv / fdiv
            # IDIV: D/X -> X, remainder -> D. FDIV: D*65536/X -> X, remainder
            # -> D. Flags per M68HC11E/D: Z quotient 0, N MSB of quotient,
            # C set when the X operand is 0 (quotient forced to $FFFF); IDIV
            # sets V on a $8000 dividend, FDIV when X <= D.
            d, x = self.d(), self.x
            self.v = int(d == SIGN16) if op == 0x02 else int(x <= d)
            if x == 0 or (op == 0x03 and x <= d):
                # quotient does not fit: C set on divide by zero, V set on the
                # overflow; the chip leaves $FFFF in X either way
                self.c = int(x == 0)
                q = 0xFFFF
            elif op == 0x02:                     # idiv: D / X
                self.c = 0
                q = d // x
                self.a, self.b = (d % x) >> 8, (d % x) & 0xFF
            else:                                # fdiv: D*65536 / X
                self.c = 0
                num = d << 16
                q = num // x
                self.a, self.b = (num % x) >> 8, (num % x) & 0xFF
            self.nz16(q)
            self.x = q
            return
        if op == 0x06:                                       # tap
            self.set_ccr(self.a); return
        if op == 0x7E:
            self.pc = self.f16(); return
        if op == 0x4F: self.a = 0; self.n = 0; self.z = 1; self.v = 0; self.c = 0; return
        if op == 0x5F: self.b = 0; self.n = 0; self.z = 1; self.v = 0; self.c = 0; return
        if op == 0x7F: self.wr(self.f16(), 0); self.n = 0; self.z = 1; self.v = 0; self.c = 0; return
        if op == 0x6F: self.wr(ind(), 0); self.n = 0; self.z = 1; self.v = 0; self.c = 0; return
        if op in (0x4C, 0x5C, 0x7C, 0x6C):
            if op == 0x4C: v = self.a
            elif op == 0x5C: v = self.b
            else:
                addr = self.f16() if op == 0x7C else ind(); v = self.rd(addr)
            r = (v + 1) & 0xFF; self.v = int(v == 0x7F); self.nz8(r)
            if op == 0x4C: self.a = r
            elif op == 0x5C: self.b = r
            else: self.wr(addr, r)
            return
        if op in (0x4A, 0x5A, 0x7A, 0x6A):
            if op == 0x4A: v = self.a
            elif op == 0x5A: v = self.b
            else:
                addr = self.f16() if op == 0x7A else ind(); v = self.rd(addr)
            r = (v - 1) & 0xFF; self.v = int(v == 0x80); self.nz8(r)
            if op == 0x4A: self.a = r
            elif op == 0x5A: self.b = r
            else: self.wr(addr, r)
            return
        if op in (0x4D, 0x5D, 0x7D, 0x6D):
            v = self.a if op == 0x4D else self.b if op == 0x5D else self.rd(self.f16() if op == 0x7D else ind())
            self.nz8(v); self.v = 0; self.c = 0; return
        if op in (0x40, 0x50):
            v = self.a if op == 0x40 else self.b
            r = (-v) & 0xFF; self.nz8(r); self.c = int(r != 0); self.v = int(r == 0x80)
            if op == 0x40: self.a = r
            else: self.b = r
            return
        if op in (0x43, 0x53):
            v = self.a if op == 0x43 else self.b
            r = (~v) & 0xFF; self.nz8(r); self.c = 1; self.v = 0
            if op == 0x43: self.a = r
            else: self.b = r
            return
        if op in (0x47, 0x57):
            v = self.a if op == 0x47 else self.b
            self.c = v & 1; r = (v >> 1) | (v & 0x80); self.nz8(r); self.v = self.n ^ self.c
            if op == 0x47: self.a = r
            else: self.b = r
            return
        if op in (0x78, 0x68, 0x79, 0x69):
            addr = self.f16() if op & 0xF0 == 0x70 else ind()
            v = self.rd(addr); cin = self.c if op & 0x0F == 9 else 0
            self.c = v >> 7; r = ((v << 1) | cin) & 0xFF; self.nz8(r); self.v = self.n ^ self.c
            self.wr(addr, r); return
        if op == 0x11: self.sub8(self.a, self.b); return
        if op == 0x10: self.a = self.sub8(self.a, self.b); return
        if op == 0x1B: self.a = self.add8(self.a, self.b); return
        if op == 0x17: self.a = self.logic(self.b); return
        if op == 0x16: self.b = self.logic(self.a); return
        if op == 0x05:
            dd = self.d(); r = (dd << 1) & 0xFFFF; self.c = dd >> 15; self.nz16(r); self.v = self.n ^ self.c
            self.a, self.b = r >> 8, r & 0xFF; return
        if op == 0x04:
            dd = self.d(); self.c = dd & 1; r = dd >> 1; self.nz16(r); self.v = self.n ^ self.c
            self.a, self.b = r >> 8, r & 0xFF; return
        if op in (0x44, 0x54):
            v = self.a if op == 0x44 else self.b
            self.c = v & 1; r = v >> 1; self.nz8(r); self.v = self.n ^ self.c
            if op == 0x44: self.a = r
            else: self.b = r
            return
        if op in (0x49, 0x59, 0x46, 0x56):                   # rola / rolb / rora / rorb
            v = self.a if op in (0x49, 0x46) else self.b
            if op in (0x49, 0x59):
                r = ((v << 1) | self.c) & 0xFF; self.c = v >> 7
            else:
                r = (v >> 1) | (self.c << 7); self.c = v & 1
            self.nz8(r); self.v = self.n ^ self.c
            if op in (0x49, 0x46): self.a = r
            else: self.b = r
            return
        if op in (0x48, 0x58):
            v = self.a if op == 0x48 else self.b
            self.c = v >> 7; r = (v << 1) & 0xFF; self.nz8(r); self.v = self.n ^ self.c
            if op == 0x48: self.a = r
            else: self.b = r
            return
        if op == 0x08:
            r = (ireg + 1) & 0xFFFF; self.z = int(r == 0)
            if idx == 'x': self.x = r
            else: self.y = r
            return
        if op == 0x09:
            r = (ireg - 1) & 0xFFFF; self.z = int(r == 0)
            if idx == 'x': self.x = r
            else: self.y = r
            return
        if op == 0x3A:
            if idx == 'x': self.x = (self.x + self.b) & 0xFFFF
            else: self.y = (self.y + self.b) & 0xFFFF
            return
        if op == 0x36: self.push8(self.a); return
        if op == 0x37: self.push8(self.b); return
        if op == 0x32: self.a = self.pull8(); return
        if op == 0x33: self.b = self.pull8(); return
        if op == 0x30:                                       # tsx / tsy
            if idx == 'x': self.x = (self.sp + 1) & 0xFFFF
            else: self.y = (self.sp + 1) & 0xFFFF
            return
        if op == 0x35: self.sp = (ireg - 1) & 0xFFFF; return   # txs / tys
        if op == 0x3C:
            self.push8(ireg & 0xFF); self.push8(ireg >> 8); return
        if op == 0x38:
            v = (self.pull8() << 8) | self.pull8()
            if idx == 'x': self.x = v
            else: self.y = v
            return
        if op == 0x3D:
            r = self.a * self.b; self.c = (r >> 7) & 1; self.a, self.b = r >> 8, r & 0xFF; return
        if op == 0x8F:
            dd = self.d(); self.a, self.b = ireg >> 8, ireg & 0xFF
            if idx == 'x': self.x = dd
            else: self.y = dd
            return
        if op == 0x0C: self.c = 0; return
        if op == 0x0D: self.c = 1; return
        if op == 0x0E: self.i = 0; return        # cli
        if op == 0x0F: self.i = 1; return        # sei
        if op == 0x01: return                    # nop
        raise NotImplementedError('opcode %02X at %04X' % (op, self.pc - 1))

    def call(self, addr, limit=200000):
        """Run a subroutine until it returns. self.stops maps address -> callable
        (acts as a stub: called, then an rts is simulated)."""
        self.sp = 0xFD
        self.push8(0xEF); self.push8(0xBE)      # return address 0xBEEF
        self.pc = addr
        n = 0
        while self.pc != 0xBEEF:
            if self.pc in self.stops:
                self.stops[self.pc](self)
                self.pc = (self.pull8() << 8) | self.pull8()
                continue
            self.step()
            n += 1
            if n > limit:
                raise RuntimeError('runaway at %04X' % self.pc)
        return n
