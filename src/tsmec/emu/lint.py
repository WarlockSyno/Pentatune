"""Static shared-state lint: RAM the main loop and the interrupt handlers share without a critical section.

Works on the decoded instruction stream of the assembled firmware (the same decoder the footprint
uses), never on source text. A finding is one access to a RAM byte (below 0x100, outside the stack)
that another execution context also touches, where interrupts are enabled (or the state is unknown)
at that instruction, so the two can race. Contexts are the main loop, the reset/start-up code, and
each interrupt vector's handler; the fault vectors that just restart the ECU are folded into reset,
like footprint.py does.

Access kinds:

- "16-bit read": ldd/ldx/ldy/lds/subd/addd/cpd/cmpd/cpx/cpy from RAM. One wide read is atomic on
  the 6811 (interrupts are taken at instruction boundaries), but it is normally the front half of a
  read-use-decide or read-add-store sequence that is not atomic, so an unsynchronised wide read of
  a variable a handler writes is the hazard this lint exists for.
- "16-bit write": std/stx/sty/sts to RAM.
- "read-modify-write": inc/dec/neg/com/lsr/ror/asr/asl/lsl/rol/bset/bclr on RAM, and the assembler
  idiom `ldaa V / change A / staa V`, reported at the load, where the un-atomic window opens. A
  multi-instruction 16-bit RMW (`ldd V / addd #n / std V`) is covered by its leading 16-bit read.
- "flag store": staa/stab/clr to a byte any context also reaches with bit ops (bset/bclr/brset/brclr)
  or whose symbol name contains "flag". Lost flag events are the classic cross-context bug.
- "store" (other 8-bit stores) and plain 8-bit reads are recorded but never reported: a byte store
  is atomic and last-writer-wins on a value byte is usually tolerable, and reporting every flag
  poll would drown the lint.

Decision rule for "is this access protected": the I interrupt mask is tracked per instruction, per
context. It starts masked at interrupt and reset entry (the hardware sets I on entry) and enabled
at the main loop. sei sets it, cli clears it, tap makes it unknown (v19 has one, in the shutdown
path). The state follows branches and propagates into called subroutines, and a subroutine called
from several contexts is analysed once per caller state. An access counts as protected only if the
state is masked at that exact instruction. Consequences:

- a `sei / access / cli` window in the main loop protects the access even against a handler that
  does cli later: while I is masked that handler cannot start at all;
- the OC1 handler re-enables interrupts part way through (L1001, `cli`, to shorten latency), so
  everything after that point is exposed: being "inside a handler" is not protection;
- a handler can still wrap a later access in its own sei/cli pair and that section is honoured;
- a cli inside an apparent section exposes everything after it: the last I-changing instruction
  before the access decides.

A side is reported only where it can actually be preempted: main and reset by any handler, a
handler only by another handler (the main loop cannot interrupt it), and only if that opponent
also touches the variable.

What this lint cannot see: indexed accesses whose base is not a constant `ldx #`/`ldy #` (counted
per context, never attributed); jump tables, followed only in the `ldx #Table / jmp 0,x` shape
v19 uses; self-modifying code; the separate XIRQ mask (v19 never enables XIRQ, and the `tap` in
Stop_Routine is treated as unknown); a handler preempting itself after its own cli (its own source
would have to fire again); RMW sequences split by a branch target or a call.

The baseline (lint_baseline.json) records the firmware's existing findings. compare() reports only
NEW ones; re-recording is the explicit --record flag of this module's CLI, never automatic.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from ..build import asm6811
from ..cal import binimage
from ..cal.parser import CalFile
from ..platform import TSMEC_V19
from .decode import WIDE, Insn, decode

_ROM_BASE = TSMEC_V19.need_window("rom").start   # image offset 0 (ticket 03)

RAM_END = 0x100
STACK = range(0xDA, 0x100)        # same stack window footprint.py uses
CODE_END = 0xFEA0                 # copyright strings and vectors after this
VECTORS = 0xFFD6
MAIN_SYMBOL = "mainprogramloop"
BASELINE = Path(__file__).with_name("lint_baseline.json")

MASKED, ENABLED, MIXED = "masked", "enabled", "mixed"

REPORTED = {"16-bit read", "16-bit write", "read-modify-write", "flag store"}
RMW = {"inc", "dec", "neg", "com", "lsr", "ror", "asr", "asl", "lsl", "rol", "bset", "bclr"}
BYTE_WRITES = {"staa", "stab", "clr"}
BITOPS = {"bset", "bclr", "brset", "brclr"}
# ops that change A or B without reloading it, so the register stops mirroring the byte it came from
ACC_DIRTY = {"aba", "sba", "daa", "mul", "asld", "lsld",
             "adda", "suba", "anda", "ora", "eora", "adca", "sbca",
             "addb", "subb", "andb", "orb", "eorb", "adcb", "sbcb",
             "inca", "deca", "nega", "coma", "lsra", "rora", "asra", "asla", "rola",
             "incb", "decb", "negb", "comb", "lsrb", "rorb", "asrb", "aslb", "rolb"}
ACC_B_DIRTY = {n for n in ACC_DIRTY if n.endswith("b")}     # mul/asld/lsld change both
ACC_KILL = {"clra", "clrb", "pula", "pulb", "ldd", "std", "addd", "subd", "mul",
            "asld", "lsld", "xgdx", "xgdy", "jsr", "bsr"}
TERMINAL = {"rts", "rti", "swi", "stop", "test", "wai"}


@dataclass(frozen=True)
class Finding:
    routine: str
    addr: int
    var: str
    kind: str
    context: str = ""
    critical_section: bool = False       # True only in include_protected mode, see analyse()

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.routine, f"0x{self.addr:04X}", self.var, self.kind)


@dataclass
class LintResult:
    findings: list[Finding]              # reported: shared and not protected (all shared ones if include_protected)
    states: dict[str, dict[int, str]]    # context -> instruction address -> I mask state
    entries: dict[str, int]              # context -> entry address
    mem: bytearray
    symbols: dict[str, int]
    routines: int                        # routine bodies walked, all contexts summed
    unknown_indexed: int                 # indexed accesses the analysis could not attribute
    indirect: list[int]                  # unresolved indirect jumps / calls


@dataclass
class _Acc:
    routine: str
    addr: int
    var: int
    kind: str | None                     # None: touched, but a plain 8-bit read (never reported)
    state: str
    context: str
    bit: bool = False


class _Ctx:
    def __init__(self, name: str, kind: str, entry: int):
        self.name, self.kind, self.entry = name, kind, entry
        self.addrs: dict[int, set[int]] = {}     # routine entry -> instruction addresses
        self.state: dict[int, str] = {}
        self.memo: dict[tuple[int, str], frozenset] = {}
        self.accs: list[_Acc] = []
        self.unknown_indexed = 0


def _merge(old: str | None, new: str) -> str:
    return new if old is None or old == new else MIXED


def _merged(states: frozenset) -> str:
    return next(iter(states)) if len(states) == 1 else MIXED


class _Lint:
    def __init__(self, mem: bytearray, name_of, code_lo: int, labels: set[int]):
        self.mem, self.name_of, self.code_lo, self.labels = mem, name_of, code_lo, labels
        self.insns: dict[int, Insn | None] = {}
        self.indirect: list[int] = []

    def insn(self, pc: int) -> Insn | None:
        if pc not in self.insns:
            self.insns[pc] = decode(self.mem, pc)
        return self.insns[pc]

    def walk(self, ctx: _Ctx, entry: int, st: str, stop: frozenset = frozenset(),
             stack: tuple = ()) -> frozenset:
        """Instructions of one routine body reached from `entry`, with the I mask state at each one.
        Returns the states at its rts instructions; the caller resumes with those merged. Calls
        propagate the state into the callee, so a subroutine is checked once per caller state."""
        if entry in stack or len(stack) > 40:
            return frozenset([st])           # recursion: assume it comes back in the state it was called
        hit = ctx.memo.get((entry, st))
        if hit is not None:
            return hit
        st0 = st
        ctx.memo[(entry, st)] = frozenset()  # re-entry during the walk: no return state known
        exits: set[str] = set()
        done: set[tuple[int, str]] = set()
        todo = [(entry, st, [])]
        while todo:
            pc, st, hist = todo.pop()
            while self.code_lo <= pc < CODE_END and pc not in stop:
                i = self.insn(pc)
                if i is None:
                    break
                ctx.state[pc] = _merge(ctx.state.get(pc), st)
                ctx.addrs.setdefault(entry, set()).add(pc)
                if (pc, st) in done:
                    break
                done.add((pc, st))
                hist = (hist + [i])[-8:]
                mn = i.mn
                if mn == "rts":
                    exits.add(st)
                    break
                if mn in TERMINAL:
                    break
                if mn in ("jsr", "bsr"):
                    if i.target is not None:
                        st = _merged(self.walk(ctx, i.target, st, stop, stack + (entry,)))
                    else:
                        self.indirect.append(pc)
                        st = MIXED
                    pc = i.end
                    continue
                if mn == "jmp":
                    if i.target is not None:
                        pc = i.target
                        continue
                    tbl = self.jump_table(hist)
                    if tbl:
                        todo += [(t, st, []) for t in tbl]
                    else:
                        self.indirect.append(pc)
                    break
                if i.target is not None:
                    todo.append((i.target, st, []))
                    if mn == "bra":
                        pc = i.target
                        continue
                if mn == "sei":
                    st = MASKED
                elif mn == "cli":
                    st = ENABLED
                elif mn == "tap":
                    st = MIXED
                pc = i.end
        out = frozenset(exits)
        ctx.memo[(entry, st0)] = out
        return out

    def jump_table(self, hist: list[Insn]) -> list[int]:
        """The `ldx #Table ... jmp 0,x` shape v19 uses (same rule as footprint.py)."""
        base = next((p.operand for p in reversed(hist) if p.mn == "ldx" and p.mode == "imm"), None)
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

    def collect(self, ctx: _Ctx) -> None:
        """One pass per routine body in address order: memory accesses with kind and I mask state.
        Register provenance resets at routine entry, at branch/call targets and across calls, so a
        sequence is only credited when the whole of it is straight-line code."""
        targets = {ins.target for ins in self.insns.values()
                   if ins is not None and ins.target is not None}
        seq_seen: set[tuple[int, int]] = set()
        for entry in sorted(ctx.addrs):
            acc: dict[str, list | None] = {"a": None, "b": None}   # [var, dirty, load addr, routine]
            x = y = None                                           # index register loaded with a constant
            rname = self.name_of(entry)
            for pc in sorted(ctx.addrs[entry]):
                i = self.insns[pc]
                if i is None:                # the walk only records decoded instructions
                    continue
                if pc in targets:
                    acc = {"a": None, "b": None}
                    x = y = None
                st = ctx.state.get(pc, MIXED)
                addrs: list[int] = []
                if i.mode in ("dir", "ext") and i.operand is not None and i.mn not in ("jsr", "jmp"):
                    addrs = [i.operand]
                elif i.mode in ("ix", "iy") and i.mn not in ("jsr", "jmp"):
                    base = x if i.mode == "ix" else y
                    if base is not None:
                        addrs = [base + i.operand]
                    else:
                        ctx.unknown_indexed += 1
                completes = False
                if i.mn in ("staa", "stab") and i.mode in ("dir", "ext") and i.operand is not None:
                    got = acc[i.mn[-1]]
                    if got and got[0] == i.operand and got[1] and (got[2], i.operand) not in seq_seen:
                        seq_seen.add((got[2], i.operand))
                        ctx.accs.append(_Acc(got[3], got[2], got[0], "read-modify-write",
                                             ctx.state.get(got[2], MIXED), ctx.name))
                        completes = True
                for a in addrs:
                    if a >= RAM_END or a in STACK:
                        continue
                    kind = None if i.mn in ("jsr", "jmp") else _kind(i)
                    if kind == "byte store" and completes:
                        kind = None        # this store is the tail of the RMW reported at the load
                    span = range(a, a + 2) if i.mn in WIDE else (a,)
                    for b in span:
                        ctx.accs.append(_Acc(rname, pc, b, kind if b == a else None,
                                             st, ctx.name, bit=i.mn in BITOPS))
                # register provenance
                mn = i.mn
                if mn in ("ldx", "ldy"):
                    v = i.operand if i.mode == "imm" else None
                    if mn == "ldx":
                        x = v
                    else:
                        y = v
                elif mn in ("inx", "dex", "abx", "tsx", "pulx", "xgdx"):
                    x = None
                elif mn in ("iny", "dey", "aby", "tsy", "puly", "xgdy"):
                    y = None
                if mn in ACC_KILL:
                    acc = {"a": None, "b": None}
                elif mn in ("ldaa", "ldab", "staa", "stab"):
                    r = mn[-1]
                    acc[r] = ([i.operand, False, pc, rname]
                              if i.mode in ("dir", "ext") and i.operand is not None
                              and i.operand < RAM_END else None)
                elif mn in ACC_DIRTY:
                    regs = ("b",) if mn in ACC_B_DIRTY else ("a", "b") if mn in ("mul", "asld", "lsld") else ("a",)
                    for reg in regs:
                        if acc[reg]:
                            acc[reg][1] = True
                elif mn in ("tab", "tba"):
                    src, dst = ("b", "a") if mn == "tab" else ("a", "b")
                    acc[dst] = list(acc[src]) if acc[src] else None


def _kind(i: Insn) -> str | None:
    if i.mn in RMW:
        return "read-modify-write"
    if i.mn in WIDE:
        return "16-bit write" if i.writes else "16-bit read"
    if i.mn in BYTE_WRITES:
        return "byte store"              # flag store or store, once the flag bytes are known
    return None                          # plain 8-bit reads, tst, brset/brclr: recorded, never reported


def analyse(mem: bytearray, symbols: dict[str, int] | None = None, *, main: int | None = None,
            reset: int | None = None, handlers: dict[str, int] | None = None, code_lo: int = 0x9000,
            include_protected: bool = False, listing: list | None = None) -> LintResult:
    """Lint one assembled image. `main` is the main loop entry, `reset` the reset code entry
    (default: the reset vector), `handlers` maps context name to entry address (default: the
    interrupt vector table, with the restart-the-ECU vectors folded into reset). Routine and
    context names prefer source labels from `listing`, then symbols."""
    symbols = dict(symbols or {})
    low = {k.lower(): v for k, v in symbols.items()}
    names: dict[int, str] = {}
    for k, v in symbols.items():
        names.setdefault(v, k)
    labels: dict[int, str] = {}
    ram: dict[int, str] = {}
    for addr, _d, _w, src in listing or ():
        m = re.match(r"^\s*(\w+)\s*:", src)
        if m and not re.fullmatch(r"[LR]\d+", m[1]):
            labels.setdefault(addr, m[1])
        v = re.match(r"^\s*(\w+)\s*==\s*(0x[0-9A-Fa-f]+)", src)
        if v and int(v[2], 16) < RAM_END:       # same rule as footprint._ram_names
            ram.setdefault(int(v[2], 16), v[1])

    def name_of(addr: int) -> str:
        return labels.get(addr) or names.get(addr) or f"sub_{addr:04X}"

    def var_of(addr: int) -> str:
        return ram.get(addr) or names.get(addr) or f"0x{addr:02X}"

    L = _Lint(mem, name_of, code_lo, {v for v in symbols.values() if code_lo <= v < CODE_END})
    main_t = main if main is not None else low.get(MAIN_SYMBOL)
    stop = frozenset({main_t} if main_t is not None else ())
    contexts: list[_Ctx] = []
    if main_t is not None:
        c = _Ctx(name_of(main_t), "main", main_t)
        L.walk(c, main_t, ENABLED)
        contexts.append(c)
    reset_t = (mem[0xFFFE] << 8 | mem[0xFFFF]) if reset is None else reset
    rctx = None
    if reset_t is not None and code_lo <= reset_t < CODE_END:
        rctx = _Ctx("reset", "reset", reset_t)
        L.walk(rctx, reset_t, MASKED, stop=stop)
        contexts.append(rctx)
    auto = handlers is None
    if auto:
        handlers = {}
        for a in range(VECTORS, 0x10000, 2):
            t = mem[a] << 8 | mem[a + 1]
            if t in (reset_t, main_t) or not code_lo <= t < CODE_END:
                continue
            handlers.setdefault(name_of(t), t)
    for name, t in (handlers or {}).items():
        c = _Ctx(name, "interrupt", t)
        L.walk(c, t, MASKED, stop=stop)
        # a vector whose code is the reset code again (COP fail, unused timers) is folded into it,
        # so the reset code does not race with itself under two names
        if auto and rctx is not None and len(c.state.keys() & rctx.state.keys()) > 0.8 * len(rctx.state):
            for e, addrs in c.addrs.items():
                rctx.addrs.setdefault(e, set()).update(addrs)
            for pc, st in c.state.items():
                rctx.state[pc] = _merge(rctx.state.get(pc), st)
            rctx.unknown_indexed += c.unknown_indexed
        else:
            contexts.append(c)
    for c in contexts:
        L.collect(c)
    findings = _findings(contexts, var_of, include_protected)
    return LintResult(findings=findings,
                      states={c.name: c.state for c in contexts},
                      entries={c.name: c.entry for c in contexts},
                      mem=mem, symbols=symbols,
                      routines=sum(len(c.addrs) for c in contexts),
                      unknown_indexed=sum(c.unknown_indexed for c in contexts),
                      indirect=sorted(set(L.indirect)))


def _findings(contexts: list[_Ctx], var_of, include_protected: bool) -> list[Finding]:
    bits = {a.var for c in contexts for a in c.accs if a.bit}
    for c in contexts:
        for a in c.accs:
            if a.kind == "byte store":
                if a.var in bits or "flag" in var_of(a.var).lower():
                    a.kind = "flag store"
                else:
                    a.kind = "store"
    shared: dict[int, set[str]] = {}
    for c in contexts:
        for a in c.accs:
            shared.setdefault(a.var, set()).add(c.name)
    irqs = {c.name for c in contexts if c.kind == "interrupt"}
    # who can preempt whom: main and reset can be interrupted by any handler, a handler only by
    # another one, and only while its own I mask is clear (that is the exposure condition)
    out: dict[tuple, Finding] = {}
    for c in contexts:
        opp = irqs - {c.name} if c.kind == "interrupt" else irqs
        for a in c.accs:
            if a.kind not in REPORTED or not (shared[a.var] & opp):
                continue
            protected = a.state == MASKED
            if protected and not include_protected:
                continue
            f = Finding(a.routine, a.addr, var_of(a.var), a.kind, c.name, protected)
            k = (a.addr, a.var, a.kind)
            old = out.get(k)
            if old is None or (old.critical_section and not protected):
                out[k] = f
            elif not protected and c.name not in old.context:
                out[k] = replace(old, context=f"{old.context}+{c.name}")
    return sorted(out.values(), key=lambda f: (f.addr, f.var, f.kind))


def lint(mem: bytearray, symbols: dict[str, int] | None = None, **kw) -> list[Finding]:
    """The ticket's entry point: an assembled image plus symbols, returning the findings."""
    return analyse(mem, symbols, **kw).findings


def lint_firmware(asm: str | Path, cal: str | Path) -> LintResult:
    """Assemble the firmware with a tune and lint it with the firmware's conventions."""
    res = asm6811.assemble(asm, cal)
    mem = bytearray(0x10000)
    mem[_ROM_BASE:] = res.image
    code_lo = _ROM_BASE + len(binimage.cal_bytes(CalFile.load(cal)))
    return analyse(mem, res.symbols, code_lo=code_lo, listing=res.listing)


# ----------------------------------------------------------------- the baseline

def load_baseline(path: str | Path = BASELINE) -> dict:
    return json.loads(Path(path).read_text())


def compare(result: LintResult, path: str | Path = BASELINE) -> tuple[list[Finding], list[tuple]]:
    """(new, resolved): findings the baseline does not know, and baseline entries gone from the
    firmware. Only `new` fails a run; a resolved entry is good news. Never writes anything."""
    base = load_baseline(path)
    known = {(f["routine"], f["addr"], f["var"], f["kind"]) for f in base.get("findings", [])}
    have = {f.key for f in result.findings}
    new = [f for f in result.findings if f.key not in known]
    return new, sorted(known - have)


def record_baseline(result: LintResult, path: str | Path = BASELINE, meta: dict | None = None) -> dict:
    """Write the baseline. Explicit: only the CLI's --record flag and tests call this."""
    data = {"count": len(result.findings),
            "findings": [{"routine": f.routine, "addr": f"0x{f.addr:04X}", "var": f.var,
                          "kind": f.kind, "context": f.context} for f in result.findings],
            **(meta or {})}
    Path(path).write_text(json.dumps(data, indent=1) + "\n")
    return data


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m tsmec.emu.lint",
        description="static shared-state lint: RAM the main loop and the interrupt handlers share "
                    "without a critical section")
    p.add_argument("asm", help="the firmware ASM")
    p.add_argument("cal", help="the tune (.mpt) to assemble with")
    p.add_argument("--baseline", default=str(BASELINE), help=f"default: {BASELINE.name} in this package")
    p.add_argument("--record", action="store_true",
                   help="re-record the baseline from this firmware (explicit, never automatic)")
    a = p.parse_args(argv)
    r = lint_firmware(a.asm, a.cal)
    if a.record:
        meta = {"source": {"asm": str(a.asm), "cal": str(a.cal)}, "routines": r.routines,
                "contexts": sorted(r.entries), "unknown_indexed": r.unknown_indexed,
                "note": "re-record only with --record, after reviewing each new finding"}
        data = record_baseline(r, a.baseline, meta)
        print(f"recorded {data['count']} shared-state findings to {a.baseline}")
        return 0
    if not Path(a.baseline).exists():
        print(f"no baseline at {a.baseline}; record one first with --record", file=sys.stderr)
        return 2
    new, resolved = compare(r, a.baseline)
    for f in new:
        print(f"NEW  {f.routine}  {f.addr:#06x}  {f.var}  {f.kind}  (in {f.context})")
    n = load_baseline(a.baseline).get("count", "?")
    print(f"baseline {n} findings, current firmware {len(r.findings)}: "
          f"{len(new)} new, {len(resolved)} no longer present")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
