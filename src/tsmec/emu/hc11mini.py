# Vendored from smec_tools (hc11mini.py), the interpreter behind the 133 routine checks.
"""Small 68HC11 interpreter for subroutine-level tests. Only the opcodes needed
are implemented; anything else raises so gaps are visible, never silent."""
import re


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
    def __init__(self, rom):
        self.m = bytearray(0x10000)
        for i in range(0x8000, 0x10000):
            self.m[i] = rom[i - 0x8000]
        for i in range(0xB600, 0xB800):
            self.m[i] = 0xFF
        self.a = self.b = 0
        self.x = self.y = 0
        self.sp = 0xFF
        self.pc = 0
        self.n = self.z = self.v = self.c = 0
        self.cycles = 0
        self.stops = {}
        self.writes = []
        self.io_read = {}

    # memory
    def rd(self, a):
        a &= 0xFFFF
        if a in self.io_read:
            return self.io_read[a]() & 0xFF
        return self.m[a]

    def wr(self, a, v):
        a &= 0xFFFF
        self.writes.append((a, v & 0xFF))
        if a < 0x8000:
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

    def step(self):
        op = self.f8()
        idx = 'x'
        if op == 0x18:
            idx = 'y'
            op = self.f8()
        ireg = self.x if idx == 'x' else self.y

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
            if not isb and lo == 3:      # subd
                v = val16(); dd = self.d(); r = (dd - v) & 0xFFFF
                self.c = int(v > dd); self.v = int(((dd ^ v) & (dd ^ r) & 0x8000) != 0); self.nz16(r)
                self.a, self.b = r >> 8, r & 0xFF; return
            if isb and lo == 3:          # addd
                v = val16(); dd = self.d(); r = dd + v
                self.c = int(r > 0xFFFF); rr = r & 0xFFFF
                self.v = int((~(dd ^ v) & (dd ^ rr) & 0x8000) != 0); self.nz16(rr)
                self.a, self.b = rr >> 8, rr & 0xFF; return
            if not isb and lo == 0xC:    # cpx / cpy
                v = val16(); r = (ireg - v) & 0xFFFF
                self.c = int(v > ireg); self.v = int(((ireg ^ v) & (ireg ^ r) & 0x8000) != 0); self.nz16(r); return
            if isb and lo == 0xC:        # ldd
                v = val16(); self.nz16(v); self.v = 0
                self.a, self.b = v >> 8, v & 0xFF; return
            if isb and lo == 0xD and hi != 0xC0:   # std
                a = modes[hi](); v = self.d(); self.nz16(v); self.v = 0
                self.wr(a, v >> 8); self.wr(a + 1, v & 0xFF); return
            if lo == 0xE:                # ldx/ldy (isb) , lds (not isb)
                v = val16(); self.nz16(v); self.v = 0
                if isb:
                    if idx == 'x': self.x = v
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
                a = modes[hi](); self.nz16(ireg); self.v = 0
                self.wr(a, ireg >> 8); self.wr(a + 1, ireg & 0xFF); return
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
        if op in (0x0E, 0x0F, 0x01): return   # cli / sei / nop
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
