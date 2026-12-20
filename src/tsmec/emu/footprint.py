"""What each firmware feature uses: code, RAM, calibration tables and output pins.

Step 1 of the module system (notes: "T-SMEC Module System"). Read only: it assembles the ASM with
a tune, walks the code from every main-loop call, the interrupt vectors and the reset code, and
records for each feature

* the code it reaches, and how much of that no other feature reaches (what removing it frees);
* the RAM bytes it reads and writes (direct, extended, and indexed with a known `ldx #`);
* the calibration tables it reads (by address, or `ldx #TABLE` handed to a lookup routine);
* the output bits it drives (PIA1_A_Buffer and the PIA port registers);
* RAM it writes that other features read, so a removal can't silently break them.

Limits: indexed accesses whose base isn't a constant loaded just before are counted separately,
not attributed; jump tables are followed when they are the `ldx #Table ... ldx 0,x / jmp 0,x`
shape v19 uses. Static, so it says what code *can* touch, not what runs on the car.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from ..build import asm6811
from ..cal import binimage
from ..cal.parser import CalFile
from ..platform import TSMEC_V19
from .decode import Insn, decode

_ROM_BASE = TSMEC_V19.need_window("rom").start   # image offset 0 (ticket 03)

RAM_END = 0x100
CODE_END = 0xFEA0                 # copyright strings and vectors after this
STACK = range(0xDA, 0x100)
VECTORS = 0xFFD6
METADATA = {"MDLCDE", "SETUP", "SETUP2", "CHKFIX", "SRCID", "CCDCFG"}   # read by tools, not by the code
# output registers worth naming: (address, name)
OUTPUT_REGS = {0x002C: "PIA1_A_Buffer", 0x4002: "PIA1 port B", 0x5000: "PIA2 port A", 0x5002: "PIA2 port B"}


@dataclass
class Feature:
    name: str
    entry: int
    kind: str                                   # main, interrupt, reset, core
    code: set[int] = field(default_factory=set)            # instruction start addresses
    size: int = 0                               # bytes of code reached
    exclusive: int = 0                          # bytes no other feature reaches
    reads: set[int] = field(default_factory=set)
    writes: set[int] = field(default_factory=set)
    bits: dict[int, int] = field(default_factory=lambda: defaultdict(int))   # addr -> bits written
    rbits: dict[int, int] = field(default_factory=lambda: defaultdict(int))  # addr -> bits read
    tables: set[str] = field(default_factory=set)
    outputs: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    unknown_indexed: int = 0
    calls: set[int] = field(default_factory=set)
    restarts: list[str] = field(default_factory=list)   # fault vectors that run the reset code
    freed: list[int] | None = None              # set for parts of a feature (see SUBFEATURES)

    @property
    def ram(self) -> set[int]:
        return {a for a in self.reads | self.writes if a < RAM_END}


@dataclass
class Footprint:
    features: list[Feature]
    names: dict[int, str]                       # RAM address -> symbol
    insns: dict[int, Insn]
    owners: dict[int, list[str]]                # RAM address -> features touching it
    unreached: int                              # code bytes no entry reaches
    indirect: list[int]                         # unresolved indirect jumps / calls
    reached: int = 0                            # code bytes some entry reaches
    reach_by: dict[int, set[str]] = field(default_factory=dict)   # instruction -> features reaching it
    all_tables: list[str] = field(default_factory=list)

    @property
    def unused_tables(self) -> list[str]:
        """Calibration tables no code is seen reading (by address or as a lookup pointer)."""
        used = set().union(*(f.tables for f in self.features))
        return [t for t in self.all_tables if t not in used]

    def unused_split(self) -> tuple[list[str], list[str], list[str]]:
        """(metadata, probably read through a neighbour, apparently unused). A table whose name differs
        from a used table only by a trailing number or letter (FANTMP2, MP3, FLTMSK4, EGR15A) is
        usually read as an offset from that table, which this analysis can't always follow."""
        used = set().union(*(f.tables for f in self.features))
        stem = lambda n: re.sub(r"\d+[A-Z]?$|[A-Z]$", "", n)       # noqa: E731
        count: dict[str, int] = defaultdict(int)
        for t in self.all_tables:
            count[stem(t)] += 1
        stems = {stem(t) for t in used} | {k for k, n in count.items() if n > 1}
        meta, sib, dead = [], [], []
        for t in self.unused_tables:
            (meta if t in METADATA else sib if stem(t) in stems else dead).append(t)
        return meta, sib, dead

    def by_name(self, name: str) -> Feature:
        return next(f for f in self.features if f.name == name)

    def freed_ram(self, f: Feature) -> list[int]:
        """RAM only this feature touches (never the stack): what turning it off gives back."""
        if f.freed is not None:
            return f.freed
        return sorted(a for a in f.ram if self.owners[a] == [f.name] and a not in STACK)

    def removal(self, names: list[str]) -> tuple[int, list[int], dict[int, list[str]]]:
        """Turning these features off together: (code bytes freed, RAM freed, RAM the removed code
        writes that a remaining feature reads, by bit). Scratch bytes (Temp*) are left out of the last.
        A part of a feature (SUBFEATURES) counts with its own figures."""
        fs = [self.by_name(n) for n in names]
        whole = {f.name for f in fs if f.freed is None}
        gone = {pc for pc, by in self.reach_by.items() if by and by <= whole}
        for f in fs:
            if f.freed is not None:
                gone |= {pc for pc in f.code if self.reach_by.get(pc, set()) <= {f.kind[8:]}}
        code = sum(self.insns[pc].length for pc in gone)
        ram = sorted({a for a, o in self.owners.items() if set(o) <= whole and a not in STACK}
                     | {a for f in fs if f.freed is not None for a in f.freed})
        probe = Feature("", 0, "")
        probe.code = gone
        _effects(probe, self.insns, self._targets, self._spans)
        keep = [g for g in self.features if g.name not in whole and g.freed is None]
        broken = {}
        for a, m in sorted(probe.bits.items()):
            if a >= RAM_END or a in ram or a in OUTPUT_REGS or self.label(a).lower().startswith("temp"):
                continue
            readers = [g.name for g in keep if g.rbits.get(a, 0) & m and not (pc_in(g.code, gone))]
            if readers:
                broken[a] = readers
        return code, ram, broken

    def dependents(self, f: Feature) -> dict[int, list[str]]:
        """RAM this feature writes that other features read."""
        out = {}
        for a in sorted(f.writes):
            if a >= RAM_END:
                continue
            others = [g.name for g in self.features if g is not f and a in g.reads]
            if others:
                out[a] = others
        return out

    def label(self, a: int) -> str:
        return self.names.get(a, f"0x{a:02X}")


def _ram_names(asm_text: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for line in asm_text.splitlines():
        m = re.match(r"^\s*(\w+)\s*==\s*(0x[0-9A-Fa-f]+)", line)
        if m and int(m[2], 16) < RAM_END:
            out.setdefault(int(m[2], 16), m[1])
    return out


def _table_spans(cal: CalFile, symbols: dict[str, int]) -> list[tuple[int, int, str]]:
    lower = {k.lower(): v for k, v in symbols.items()}
    starts = sorted((lower[t.label.lower()], t.cname) for t in cal.tables if t.label.lower() in lower)
    end = _ROM_BASE + len(binimage.cal_bytes(cal))
    return [(a, (starts[i + 1][0] if i + 1 < len(starts) else end), n) for i, (a, n) in enumerate(starts)]


def pc_in(code: set[int], gone: set[int]) -> bool:
    return bool(code) and code <= gone


class _Walker:
    def __init__(self, mem, labels: set[int], code_lo: int):
        self.mem, self.labels, self.code_lo = mem, labels, code_lo
        self.insns: dict[int, Insn] = {}
        self.indirect: list[int] = []

    def _jump_table(self, at: int, prev: list[Insn]) -> list[int]:
        base = next((p.operand for p in reversed(prev) if p.mn == "ldx" and p.mode == "imm"), None)
        if base is None or base < self.code_lo:
            return []
        start = min((l for l in self.labels if base <= l < base + 4), default=base)
        out = []
        for a in range(start, start + 64, 2):
            w = self.mem[a] << 8 | self.mem[a + 1]
            if w not in self.labels or not self.code_lo <= w < CODE_END:
                break
            out.append(w)
        return out

    def walk(self, entry: int, stop: set[int] = frozenset()) -> tuple[set[int], set[int]]:
        """Instruction addresses reachable from `entry` (following calls), and the calls made."""
        seen: set[int] = set()
        calls: set[int] = set()
        todo = [(entry, [])]
        while todo:
            pc, hist = todo.pop()
            while pc not in seen and pc not in stop and self.code_lo <= pc < CODE_END:
                i = self.insns.get(pc) or decode(self.mem, pc)
                if i is None:
                    break
                self.insns[pc] = i
                seen.add(pc)
                hist = (hist + [i])[-8:]
                mn = i.mn
                if mn in ("rts", "rti", "swi", "stop", "test"):
                    break
                if mn in ("jsr", "bsr"):
                    if i.target is not None:
                        calls.add(i.target)
                        todo.append((i.target, []))
                    else:
                        self.indirect.append(pc)
                elif mn == "jmp":
                    if i.target is not None:
                        todo.append((i.target, []))
                    else:
                        tbl = self._jump_table(pc, hist)
                        if not tbl:
                            self.indirect.append(pc)
                        todo += [(t, []) for t in tbl]
                    break
                elif i.target is not None:      # branches, brset/brclr
                    todo.append((i.target, []))
                    if mn == "bra":
                        break
                pc = i.end
        return seen, calls


ARRAY_SPAN = 4      # bytes credited to an `ldx #base / abx / off,x` access (per-cylinder arrays)


def _effects(f: Feature, insns: dict[int, Insn], targets: set[int], spans):
    """Data accesses of the instructions in f.code, with `ldx #` / `ldy #` constants tracked.
    Records bytes read and written and, per byte, which bits are read (`rbits`) and written (`bits`)."""
    x = y = None                        # (base, is_array) once loaded with a constant
    acc: dict[str, tuple[int, int] | None] = {"a": None, "b": None}   # (loaded from, bits changed)
    for pc in sorted(f.code):
        i = insns[pc]
        if pc in targets:
            x = y = None
        addrs: list[int] = []
        if i.mode in ("dir", "ext"):
            addrs = [i.operand]
        elif i.mode in ("ix", "iy"):
            reg = x if i.mode == "ix" else y
            if reg is not None:
                base, arr = reg
                addrs = [base + i.operand + k for k in range(ARRAY_SPAN if arr else 1)]
            elif i.mn not in ("jmp", "jsr"):
                f.unknown_indexed += 1
        if i.mode == "imm" and i.operand is not None and i.mn in ("ldx", "ldy", "ldd"):
            for lo, hi, name in spans:
                if lo <= i.operand < hi:
                    f.tables.add(name)
        if addrs and i.mn not in ("jsr", "jmp"):
            for addr in addrs:
                span = range(addr, addr + i.width) if i.mask is None else (addr,)
                for a in span:
                    if i.reads or i.mn in ("brset", "brclr"):
                        f.reads.add(a)
                        f.rbits[a] |= i.mask if i.mn in ("brset", "brclr") else 0xFF
                    if i.writes:
                        f.writes.add(a)
                        if i.mask is not None:
                            m = i.mask
                        else:
                            r = i.mn[-1] if i.mn in ("staa", "stab") else None
                            src = acc.get(r) if r else None
                            m = src[1] if src and src[0] == a else 0xFF
                        f.bits[a] |= m
                for lo, hi, name in spans:
                    if lo <= addr < hi:
                        f.tables.add(name)
            a0 = addrs[0]
            if a0 in OUTPUT_REGS and i.writes and a0 in f.bits:
                f.outputs[OUTPUT_REGS[a0]] |= f.bits[a0]
        # constants in X / Y
        if i.mn in ("ldx", "ldy"):
            v = (i.operand, False) if i.mode == "imm" else None
            if i.mn == "ldx":
                x = v
            else:
                y = v
        elif i.mn in ("abx", "aby"):
            if i.mn == "abx" and x is not None:
                x = (x[0], True)
            elif i.mn == "aby" and y is not None:
                y = (y[0], True)
        elif i.mn in ("inx", "dex", "xgdx", "pulx", "tsx", "jsr", "bsr"):
            x = None
            if i.mn in ("jsr", "bsr"):
                y = None
        elif i.mn in ("iny", "dey", "xgdy", "puly", "tsy"):
            y = None
        _track_acc(i, acc)
        if i.mn in ("rts", "rti", "jmp", "bra"):
            x = y = None
            acc = {"a": None, "b": None}


def _track_acc(i: Insn, acc: dict) -> None:
    """Which bits of a RAM byte A or B has changed since it was loaded from that byte, so a store
    back says which bits a feature writes ("ldab PIA1_A_Buffer ... andb #0xEF ... stab")."""
    mn = i.mn
    r = mn[-1] if mn[-1] in "ab" and len(mn) >= 4 else None
    if mn in ("tab", "tba"):
        acc["b" if mn == "tab" else "a"] = acc["a" if mn == "tab" else "b"]
    elif r and mn[:-1] == "lda":
        acc[r] = (i.operand, 0) if i.mode in ("dir", "ext") else None
    elif r and mn[:-1] in ("ora", "eor", "and") and i.mode == "imm":
        if acc[r] is not None:
            acc[r] = (acc[r][0], acc[r][1] | (i.operand if mn[:-1] != "and" else ~i.operand & 0xFF))
    elif r and mn[:-1] in ("sta", "cmp", "bit"):
        pass
    elif r or mn in ("ldd", "mul", "xgdx", "xgdy", "aba", "sba", "pula", "pulb", "idiv", "fdiv"):
        for k in ("a", "b") if not r else (r,):
            acc[k] = None


# Option-guarded parts of a bigger routine, reported on their own (label: parent feature)
SUBFEATURES = {"CalcWGDutyCycleT2": "CalcWGDutyCycle_MM"}


def _labels(listing, lo: int) -> dict[int, str]:
    """Code labels as written in the source (`Name:`), first one per address."""
    out: dict[int, str] = {}
    for addr, _d, _w, src in listing:
        m = re.match(r"^\s*(\w+)\s*:", src)
        if m and addr >= lo and not re.fullmatch(r"[LR]\d+", m[1]):
            out.setdefault(addr, m[1])
    return out


def analyse(asm: str | Path, cal_path: str | Path, subfeatures: dict[str, str] | None = None) -> Footprint:
    asm = Path(asm)
    cal = CalFile.load(cal_path)
    res = asm6811.assemble(asm, cal_path)
    mem = bytearray(0x10000)
    mem[_ROM_BASE:] = res.image
    sym = {k.lower(): v for k, v in res.symbols.items()}
    code_lo = _ROM_BASE + len(binimage.cal_bytes(cal))
    labels = {v for v in res.symbols.values() if code_lo <= v < CODE_END}
    names = _labels(res.listing, code_lo)
    w = _Walker(mem, labels, code_lo)
    main = sym["mainprogramloop"]

    # the main loop's own instructions, and the calls it makes in order
    core = Feature("Main loop (core)", main, "core")
    pc, order = main, []
    while True:
        i = decode(mem, pc)
        core.code.add(pc)
        w.insns[pc] = i
        if i.mn == "jsr" and i.target is not None:
            order.append(i.target)
        if i.mn == "jmp" and i.target == main:
            break
        pc = i.end
    features = [core]
    for t in dict.fromkeys(order):
        f = Feature(names.get(t, f"sub_{t:04X}"), t, "main")
        f.code, f.calls = w.walk(t)
        features.append(f)

    # interrupts; the fault vectors (COP, bad opcode, unused timers...) restart the ECU through the
    # reset code, so they are folded into "Reset / start-up"
    reset_t = mem[0xFFFE] << 8 | mem[0xFFFF]
    reset = Feature("Reset / start-up", reset_t, "reset")
    reset.code, reset.calls = w.walk(reset_t, stop={main})
    restarts = []
    for t in dict.fromkeys(mem[a] << 8 | mem[a + 1] for a in range(VECTORS, 0x10000, 2)):
        if t == reset_t:
            continue
        f = Feature(names.get(t, f"vector_{t:04X}"), t, "interrupt")
        f.code, f.calls = w.walk(t, stop={main})
        if len(f.code & reset.code) > 0.8 * len(reset.code):
            restarts.append(f.name)
            reset.code |= f.code
            continue
        features.append(f)
    reset.restarts = restarts
    features.append(reset)

    # option-guarded parts, measured inside their parent
    subs = []
    for label, parent in (SUBFEATURES if subfeatures is None else subfeatures).items():
        if label.lower() in sym and any(f.name == parent for f in features):
            t = sym[label.lower()]
            f = Feature(label, t, f"part of {parent}")
            f.code, f.calls = w.walk(t)
            subs.append(f)

    targets = {i.target for i in w.insns.values() if i.target is not None} | labels
    spans = _table_spans(cal, res.symbols)
    reach: dict[int, int] = defaultdict(int)
    for f in features:
        for pc in f.code:
            reach[pc] += 1
    for f in features:
        f.size = sum(w.insns[pc].length for pc in f.code)
        f.exclusive = sum(w.insns[pc].length for pc in f.code if reach[pc] == 1)
        _effects(f, w.insns, targets, spans)
    owners: dict[int, list[str]] = defaultdict(list)
    for f in features:
        for a in sorted(f.ram):
            owners[a].append(f.name)
    for s in subs:                                  # exclusive = only the parent reaches it, through s
        parent = next(f for f in features if f.name == s.kind[8:])
        rest = Feature("", 0, "")
        rest.code = parent.code - s.code
        _effects(rest, w.insns, targets, spans)
        _effects(s, w.insns, targets, spans)
        s.size = sum(w.insns[pc].length for pc in s.code)
        s.exclusive = sum(w.insns[pc].length for pc in s.code if reach[pc] == 1 and pc not in rest.code)
        s.freed = sorted(a for a in s.ram if owners.get(a) == [parent.name] and a not in rest.ram
                         and a not in STACK)
    all_code = set().union(*(f.code for f in features))
    reached = sum(w.insns[pc].length for pc in all_code)
    instr = [a for a, d, _w, src in res.listing if d and code_lo <= a < CODE_END
             and re.match(r"^\s*(\w+\s*:)?\s*[a-zA-Z]{2,5}\b(?!\s*=)", src.split(";")[0])
             and not src.split(";")[0].strip().lower().split(":")[-1].strip().startswith(".")]
    unreached = sorted(a for a in instr if a not in all_code)
    fp = Footprint(features + subs, _ram_names(asm.read_text(encoding="latin-1")), w.insns, dict(owners),
                   sum(w.insns[a].length if a in w.insns else decode(mem, a).length for a in unreached),
                   sorted(set(w.indirect)))
    fp.reached = reached
    by: dict[int, set[str]] = defaultdict(set)
    for f in features:
        for pc in f.code:
            by[pc].add(f.name)
    fp.reach_by = dict(by)
    fp._targets, fp._spans = targets, spans
    fp.all_tables = [t.cname for t in cal.tables]
    return fp


def _bits(m: int) -> str:
    return ",".join(str(b) for b in range(7, -1, -1) if m >> b & 1)


# Features the car doesn't use (CONFIG / OPTN bits, notes/firmware-enhancements.md), as removal groups
CANDIDATES = {
    "Cruise control": ["ControlCruiseServo0_MM", "ControlCruiseServo1_MM"],
    "EGR": ["ExhGasRecirc_MM"],
    "T2 wastegate routine": ["CalcWGDutyCycleT2"],
    "Canister purge": ["ControlPurgeSolenoid_MM"],
    "NO2 retard": ["CalculateNO2Retard_Routine_MM"],
    "Knock shown on the CEL": ["UseCELForKnockIndication_MM"],
}


def report(fp: Footprint) -> str:
    """Markdown: removal candidates, a summary table, unused tables, then one section per feature."""
    total = sum(f.exclusive for f in fp.features if f.freed is None)
    L = ["# T-SMEC v19 feature footprint", "",
         "Generated by `pentatune footprint` (read only): static analysis of the assembled firmware with the tune. "
         "It says what each feature's code *can* touch, not what runs on the car.", "",
         f"- Code reached from the main loop, interrupts and reset: {fp.reached} bytes; unreached: {fp.unreached} "
         f"bytes; unresolved indirect jumps: {len(fp.indirect)}.",
         f"- Code that belongs to exactly one feature: {total} bytes.",
         "- RAM figures are upper bounds where code uses an index register the analysis can't follow "
         "(the 'unknown indexed' count); per-cylinder arrays are credited 4 bytes from their base.",
         "- Outputs written through flag bytes (port B is built from BitFlags_2d) show on the routine that "
         "copies the flags, not on the feature that sets them.", "",
         "## Removal candidates", "",
         "| Group | Code freed (B) | RAM freed | Other features read what it writes |",
         "| --- | --- | --- | --- |"]
    for name, members in CANDIDATES.items():
        try:
            code, ram, broken = fp.removal(members)
        except StopIteration:
            continue
        dep = "; ".join(f"{fp.label(a)} ({', '.join(v[:3])}{'...' if len(v) > 3 else ''})"
                        for a, v in broken.items()) or "none"
        L.append(f"| {name} | {code} | {len(ram)}: {', '.join(fp.label(a) for a in ram) or '-'} | {dep} |")
    L += ["", "A dependency means the removed code keeps something else up to date (cruise writes "
          "VehicleSpeed, for example); that part has to stay or move before the rest can go.", "",
          "## All features", "",
          "| Feature | Kind | Code (B) | Only this (B) | RAM touched | RAM only this | Tables | Outputs |",
          "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for f in fp.features:
        outs = "; ".join(f"{k} bits {_bits(v)}" for k, v in f.outputs.items())
        L.append(f"| {f.name} | {f.kind} | {f.size} | {f.exclusive} | {len(f.ram)} | {len(fp.freed_ram(f))} | "
                 f"{len(f.tables)} | {outs} |")
    meta, sib, dead = fp.unused_split()
    L += ["", "## Tables no code is seen reading", "",
          "- No reference found: " + (", ".join(dead) or "none") + ". Some tables are read as an offset "
          "from an unrelated label (the ASM trace found CLDHLD read that way), so check each one in the ASM "
          "before treating it as dead.",
          "- Probably read as an offset from a neighbour (check before removing): " + (", ".join(sib) or "none") + ".",
          "- Identification and checksum data, read by tools: " + (", ".join(meta) or "none") + "."]
    for f in fp.features:
        L += ["", f"### {f.name}", "",
              f"Entry 0x{f.entry:04X}, {f.kind}. Code reached {f.size} B, {f.exclusive} B of it only by this feature."]
        if f.restarts:
            L.append("Also reached through these vectors, which restart the ECU: " + ", ".join(f.restarts) + ".")
        freed = fp.freed_ram(f)
        if freed:
            L.append("RAM only this feature touches: " + ", ".join(fp.label(a) for a in freed) + ".")
        if f.writes & set(range(RAM_END)):
            L.append("Writes: " + ", ".join(fp.label(a) for a in sorted(f.writes) if a < RAM_END) + ".")
        if f.tables:
            L.append("Tables: " + ", ".join(sorted(f.tables)) + ".")
        if f.outputs:
            L.append("Outputs: " + "; ".join(f"{k} bits {_bits(v)}" for k, v in f.outputs.items()) + ".")
        if f.unknown_indexed:
            L.append(f"Indexed accesses with an unknown base: {f.unknown_indexed}.")
    return "\n".join(L) + "\n"
