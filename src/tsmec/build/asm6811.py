"""Pure-Python 68HC11 assembler for the T-SMEC firmware (ASxxxx as6811 syntax).

Covers what T-SMEC v19 and its calibration files use, and reports anything
else as an error with file:line instead of guessing:

* directives: .title .area .define .include .org .byte/.db .word/.dw .str
  .ascii .msg .ifdef .ifndef .if .else .endif
* equates ``Name == expr`` / ``Name = expr``, labels ``Label:`` (``Label :``)
* numbers ``0x1F`` ``0H1F`` ``$%1010`` ``$$1F`` ``$#12`` ``0b101`` ``0d12``
  ``12`` (decimal default radix), ``'c``; ``.`` is the current location
* operators: unary ``~ - + < >`` (``<``/``>`` = low/high byte), binary
  ``* / % + - << >> & ^ |`` and parentheses
* every 68HC11 mnemonic and addressing mode, including the 0x18/0x1A/0xCD
  prefixed Y forms and ``bset/bclr/brset/brclr``

Two passes, like ASxxxx: in pass 1 an operand without ``#``/``*``/index picks
direct page if its value is already known and < 0x100, extended otherwise
(forward references are extended); pass 2 reuses those sizes.
Symbols are case-insensitive (v19 relies on this), mnemonics too.

    res = assemble("T-SMEC_v19.asm", "car.mpt")
    res.image      # 32 KB, 0x8000-0xFFFF, unused bytes 0xFF
    res.symbols    # {"CHKFIX_ChecksumFixupValue": 0x800C, ...}
    res.listing    # [(addr, b"..", "file:line", "source text"), ...]
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..platform import TSMEC_V19

_ROM = TSMEC_V19.need_window("rom")    # the image this assembler emits covers the ROM window (ticket 03)
ISA = TSMEC_V19.isa

ROM_BASE = _ROM.start
ROM_SIZE = _ROM.size

# Opt-in dialect quirks, named so a caller says exactly which ASxxxx behaviour it wants. The default
# (no quirks) is the strict v19 behaviour every existing build and the v19 golden set rely on, so
# nothing below changes it: a quirk only ever turns an AsmError into an accepted line.
QUIRKS = {
    # `chem2 title ...` and `.chem 3 n LB600 ...` are CHeM2 calibration-header metadata in the T-SBEC /
    # T3 / T3 II sources. ASxxxx rejects each with an 'o' error ("directive / mnemonic error"), still
    # writes the object file and emits no bytes for the line [measured: the T3 / T3 II released BINs
    # equal an ASxxxx build made with those errors, see tests/test_golden_platforms.py]. This quirk
    # skips the lines the same way, and records each skip in Result.messages.
    "chem": "skip CHeM2 metadata statements (chem2 ..., .chem ...) like ASxxxx's error-and-continue",
    # T-GLHS has `anda ~#flg_bit5` and `andb ~#0x20`. ASxxxx assembles both as extended-mode ANDs of
    # $FFDF (B4 FF DF, F4 FF DF): the `#` right after a `~` is a no-op, so `~#x` means `~x` [measured
    # against ASxxxx V5 on the desktop; only the `~#` shape occurs in the sources, so only it is handled].
    # The author plainly meant an immediate; the bytes ASxxxx (hence MPTune) produce are what is reproduced.
    "hash-expr": "a '#' right after '~' inside an expression is ignored (ASxxxx reads ~#x as ~x)",
}
_HASH_IN_EXPR = re.compile(r"(?<=~)\s*#")
_CHEM_STATEMENTS = ("chem2", ".chem")


class AsmError(Exception):
    """Assembly failed. The message starts with file:line."""


@dataclass
class Result:
    image: bytes
    symbols: dict[str, int]
    listing: list[tuple[int, bytes, str, str]] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    used: set[int] = field(default_factory=set)  # addresses written (whole 64K space)

    def chkfix_address(self) -> int:
        for name, val in self.symbols.items():
            if name.startswith("CHKFIX_"):
                return val
        raise AsmError("CHKFIX label not found in the symbol table")

    def listing_text(self) -> str:
        """Listing in the column layout of an ASxxxx .lst, close enough for
        pipeline.chkfix_address() and hc11mini.load_symbols() to read."""
        out = []
        for addr, data, where, src in self.listing:
            lineno = where.rsplit(":", 1)[-1]
            out.append(f"    {addr:04X} {data[:6].hex(' ').upper():<18} {lineno:>5} {src.rstrip()}")
            for i in range(6, len(data), 6):
                out.append(f"    {addr + i:04X} {data[i:i + 6].hex(' ').upper()}")
        return "\n".join(out) + "\n"


# ---------------------------------------------------------------- opcode table
INHERENT = {
    "aba": b"\x1b", "abx": b"\x3a", "aby": b"\x18\x3a", "asla": b"\x48", "aslb": b"\x58",
    "asld": b"\x05", "asra": b"\x47", "asrb": b"\x57", "cba": b"\x11", "clc": b"\x0c",
    "cli": b"\x0e", "clra": b"\x4f", "clrb": b"\x5f", "clv": b"\x0a", "coma": b"\x43",
    "comb": b"\x53", "daa": b"\x19", "deca": b"\x4a", "decb": b"\x5a", "des": b"\x34",
    "dex": b"\x09", "dey": b"\x18\x09", "fdiv": b"\x03", "idiv": b"\x02", "inca": b"\x4c",
    "incb": b"\x5c", "ins": b"\x31", "inx": b"\x08", "iny": b"\x18\x08", "lsla": b"\x48",
    "lslb": b"\x58", "lsld": b"\x05", "lsra": b"\x44", "lsrb": b"\x54", "lsrd": b"\x04",
    "mul": b"\x3d", "nega": b"\x40", "negb": b"\x50", "nop": b"\x01", "psha": b"\x36",
    "pshb": b"\x37", "pshx": b"\x3c", "pshy": b"\x18\x3c", "pula": b"\x32", "pulb": b"\x33",
    "pulx": b"\x38", "puly": b"\x18\x38", "rola": b"\x49", "rolb": b"\x59", "rora": b"\x46",
    "rorb": b"\x56", "rti": b"\x3b", "rts": b"\x39", "sba": b"\x10", "sec": b"\x0d",
    "sei": b"\x0f", "sev": b"\x0b", "stop": b"\xcf", "swi": b"\x3f", "tab": b"\x16",
    "tap": b"\x06", "tba": b"\x17", "test": b"\x00", "tpa": b"\x07", "tsta": b"\x4d",
    "tstb": b"\x5d", "tsx": b"\x30", "tsy": b"\x18\x30", "txs": b"\x35", "tys": b"\x18\x35",
    "wai": b"\x3e", "xgdx": b"\x8f", "xgdy": b"\x18\x8f",
}

BRANCH = {
    "bra": 0x20, "brn": 0x21, "bhi": 0x22, "bls": 0x23, "bcc": 0x24, "bhs": 0x24,
    "bcs": 0x25, "blo": 0x25, "bne": 0x26, "beq": 0x27, "bvc": 0x28, "bvs": 0x29,
    "bpl": 0x2a, "bmi": 0x2b, "bge": 0x2c, "blt": 0x2d, "bgt": 0x2e, "ble": 0x2f,
    "bsr": 0x8d,
}

# General register/memory ops: base opcode (immediate form), immediate width in
# bytes (0 = no immediate mode), and the prefix bytes for the immediate/direct/
# extended forms, the X-indexed form and the Y-indexed form.
#   imm = base, dir = base+0x10, indexed = base+0x20, ext = base+0x30
GENERAL: dict[str, tuple[int, int, bytes, bytes, bytes]] = {}


def _g(names, base, imm, pre=b"", prex=b"", prey=b"\x18"):
    for n in names.split():
        GENERAL[n] = (base, imm, pre, prex, prey)


for _i, _n in enumerate(["sub", "cmp", "sbc", None, "and", "bit", "lda", "sta",
                         "eor", "adc", "ora", "add"]):
    if _n:
        _g(_n + "a", 0x80 + _i, 0 if _n == "sta" else 1)
        _g(_n + "b", 0xC0 + _i, 0 if _n == "sta" else 1)
_g("subd", 0x83, 2); _g("addd", 0xC3, 2); _g("ldd", 0xCC, 2); _g("std", 0xCD, 0)
_g("lds", 0x8E, 2); _g("sts", 0x8F, 0)
_g("jsr", 0x8D, 0)  # imm slot 0x8D is bsr, so no immediate
_g("ldx", 0xCE, 2, prey=b"\xcd"); _g("stx", 0xCF, 0, prey=b"\xcd"); _g("cpx", 0x8C, 2, prey=b"\xcd")
_g("ldy", 0xCE, 2, b"\x18", b"\x1a", b"\x18"); _g("sty", 0xCF, 0, b"\x18", b"\x1a", b"\x18")
_g("cpy", 0x8C, 2, b"\x18", b"\x1a", b"\x18")
_g("cpd cmpd", 0x83, 2, b"\x1a", b"\x1a", b"\xcd")

# Memory-only ops (no direct page form): ext = 0x70+n, indexed = 0x60+n
MEMORY = {"neg": 0x0, "com": 0x3, "lsr": 0x4, "ror": 0x6, "asr": 0x7, "asl": 0x8,
          "lsl": 0x8, "rol": 0x9, "dec": 0xA, "inc": 0xC, "tst": 0xD, "jmp": 0xE, "clr": 0xF}

# bit ops: direct, X-indexed opcodes
BITOPS = {"bset": (0x14, 0x1C), "bclr": (0x15, 0x1D), "brset": (0x12, 0x1E), "brclr": (0x13, 0x1F)}

MNEMONICS = set(INHERENT) | set(BRANCH) | set(GENERAL) | set(MEMORY) | set(BITOPS)


# --------------------------------------------------------------- expressions
_TOKEN = re.compile(r"""
    \s*(?:
      (?P<loc>[0-9]+\$)
     |(?P<num>0[xXhH][0-9A-Fa-f]+|0[bB][01]+|0[oOqQ][0-7]+|0[dD][0-9]+
             |\$%[01]+|\$\$[0-9A-Fa-f]+|\$\#[0-9]+|\$&[0-7]+|[0-9]+)
     |(?P<chr>'.)
     |(?P<sym>[A-Za-z_][A-Za-z0-9_$]*)
     |(?P<dot>\.(?![A-Za-z0-9_]))
     |(?P<op><<|>>|[-+~*/%&|^()<>])
    )""", re.X)


def _num(t: str) -> int:
    p = t[:2].lower()
    if p in ("0x", "0h", "$$"):
        return int(t[2:], 16)
    if p in ("0b", "$%"):
        return int(t[2:], 2)
    if p in ("0o", "0q", "$&"):
        return int(t[2:], 8)
    if p in ("0d", "$#"):
        return int(t[2:], 10)
    return int(t, 10)


class _Expr:
    """Recursive-descent evaluator. Returns None when a symbol is not yet known
    (pass 1 forward reference)."""

    BINARY = [("|",), ("^",), ("&",), ("<<", ">>"), ("+", "-"), ("*", "/", "%")]

    def __init__(self, text, lookup, where):
        self.toks = []
        pos, text = 0, text.rstrip()
        while pos < len(text):
            m = _TOKEN.match(text, pos)
            if not m or m.end() == pos:
                raise AsmError(f"{where}: can't parse expression {text!r} at {text[pos:].strip()!r}")
            pos = m.end()
            kind = m.lastgroup
            self.toks.append((kind, m.group(kind)))
        self.i, self.lookup, self.where, self.text = 0, lookup, where, text
        self.local = getattr(lookup, "__self__", None) and lookup.__self__.local_name or (lambda t: t)

    def peek(self):
        return self.toks[self.i][1] if self.i < len(self.toks) else None

    def value(self):
        if not self.toks:
            raise AsmError(f"{self.where}: missing expression")
        v = self.binary(0)
        if self.i != len(self.toks):
            raise AsmError(f"{self.where}: unexpected {self.peek()!r} in expression {self.text!r}")
        return v

    def binary(self, level):
        if level == len(self.BINARY):
            return self.unary()
        v = self.binary(level + 1)
        while self.i < len(self.toks) and self.toks[self.i][0] == "op" and self.peek() in self.BINARY[level]:
            op = self.peek()
            self.i += 1
            r = self.binary(level + 1)
            if v is None or r is None:
                v = None
                continue
            if op in "/%" and r == 0:
                raise AsmError(f"{self.where}: division by zero")
            v = {"|": v | r, "^": v ^ r, "&": v & r, "<<": v << r, ">>": v >> r, "+": v + r,
                 "-": v - r, "*": v * r, "/": v // r if r else 0, "%": v % r if r else 0}[op]
            v &= 0xFFFF
        return v

    def unary(self):
        if self.i >= len(self.toks):
            raise AsmError(f"{self.where}: expression {self.text!r} ends early")
        kind, t = self.toks[self.i]
        self.i += 1
        if kind == "op":
            if t == "(":
                v = self.binary(0)
                if self.peek() != ")":
                    raise AsmError(f"{self.where}: missing ')' in {self.text!r}")
                self.i += 1
                return v
            if t in "~-+<>":
                v = self.unary()
                if v is None:
                    return None
                return {"~": ~v & 0xFFFF, "-": -v & 0xFFFF, "+": v, "<": v & 0xFF, ">": (v >> 8) & 0xFF}[t]
            raise AsmError(f"{self.where}: unexpected {t!r} in expression {self.text!r}")
        if kind == "num":
            return _num(t) & 0xFFFF
        if kind == "chr":
            return ord(t[1])
        if kind == "dot":
            return self.lookup(".")
        if kind == "loc":
            return self.lookup(self.local(t))
        return self.lookup(t)


# -------------------------------------------------------------------- source
def _strip_comment(line: str) -> str:
    out, q = [], None
    i = 0
    while i < len(line):
        c = line[i]
        if q:
            if c == q:
                q = None
        elif c == '"':
            q = c
        elif c == "'":  # character constant: take the next char literally
            out.append(c)
            if i + 1 < len(line):
                out.append(line[i + 1])
            i += 2
            continue
        elif c == ";":
            break
        out.append(c)
        i += 1
    return "".join(out).rstrip()


def _split_operands(s: str) -> list[str]:
    parts, depth, cur, q = [], 0, [], None
    for c in s:
        if q:
            cur.append(c)
            if c == q:
                q = None
            continue
        if c == '"':
            q = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(c)
    parts.append("".join(cur).strip())
    return parts


_LABEL = re.compile(r"^\s*([A-Za-z_.$][\w.$]*|[0-9]+\$)\s*::?")
_EQU = re.compile(r"^\s*([A-Za-z_.$][\w.$]*)\s*(==|=:|=)\s*(.*)$")


def _read(path: Path) -> list[str]:
    return path.read_bytes().decode("latin-1").replace("\r\n", "\n").replace("\r", "\n").split("\n")


class _Assembler:
    def __init__(self, asm_path: Path, defines: dict[str, str], include_dirs: list[Path],
                 quirks: frozenset[str] = frozenset()):
        self.quirks = quirks
        self.asm_path = asm_path
        self.forced = dict(defines)
        self.include_dirs = include_dirs
        self.symbols: dict[str, int | None] = {}  # keyed by lower-case name
        self.names: dict[str, str] = {}  # lower-case -> spelling at first definition
        self.decisions: list[int] = []  # pass-1 size choices, in statement order

    # ---- helpers
    def err(self, msg):
        raise AsmError(f"{self.where}: {msg}")

    def lookup(self, name):
        if name == ".":
            return self.pc
        # Symbols are case-insensitive, as in the ASxxxx build MPTune uses
        # (v19 references FANTMP_FanTurnOnTempAbove45Mph, the cal spells it ...MPH).
        key = name.lower()
        if self.symbols.get(key) is not None:
            return self.symbols[key]
        if self.pass_no == 2:
            self.err(f"undefined symbol {name!r}")
        return None

    def ev(self, text, need=False):
        if "hash-expr" in self.quirks:
            text = _HASH_IN_EXPR.sub("", text)
        v = _Expr(text, self.lookup, self.where).value()
        if v is None and need:
            self.err(f"value of {text!r} must be known here (no forward references)")
        return v

    def ev_at(self, text, offset):
        """Evaluate with '.' at the byte being emitted, as ASxxxx does in .byte/.word lists."""
        pc = self.pc
        self.pc = pc + offset
        try:
            return self.ev(text)
        finally:
            self.pc = pc

    def emit(self, data: bytes):
        if self.pass_no == 2:
            for i, b in enumerate(data):
                a = (self.pc + i) & 0xFFFF
                if a in self.mem and self.mem[a] != b:
                    self.err(f"overlapping data at {a:#06x}")
                self.mem[a] = b
            self.listing.append((self.pc, bytes(data), self.where, self.src))
        self.pc += len(data)
        if self.pc > 0x10000:
            self.err("code runs past 0xFFFF")

    def local_name(self, t: str) -> str:
        """ASxxxx reusable labels (1$, 2$): scoped between ordinary labels."""
        return f"{self.scope}~{t}"

    def define(self, name, value, label=False):
        if name[0].isdigit():
            name = self.local_name(name)
        elif label:
            self.scope = name.lower()
        key = name.lower()
        if label:
            if self.pass_no == 2 and self.symbols.get(key) not in (None, value):
                self.err(f"phase error: {name} was {self.symbols[key]:#06x} in pass 1, now {value:#06x}")
            if key in self.defined_this_pass:
                self.err(f"label {name!r} defined twice")
        self.names.setdefault(key, name)
        self.symbols[key] = value
        self.defined_this_pass.add(key)

    def decide(self, choice_fn):
        """Return the pass-1 size choice for this statement (index into decisions)."""
        if self.pass_no == 1:
            c = choice_fn()
            self.decisions.append(c)
            return c
        c = self.decisions[self.stmt]
        self.stmt += 1
        return c

    # ---- driver
    def run(self):
        for self.pass_no in (1, 2):
            self.pc = 0
            self.scope = ""
            self.mem: dict[int, int] = {}
            self.listing = []
            self.messages = []
            self.defines = dict(self.forced)
            self.defined_this_pass: set[str] = set()
            self.stmt = 0
            self.cond: list[tuple[bool, bool]] = []  # (active, parent_active)
            self.file(self.asm_path, 0)
            if self.cond:
                raise AsmError(f"{self.asm_path}: {len(self.cond)} .if block(s) not closed")

    def file(self, path: Path, depth: int):
        if depth > 8:
            self.err("includes nested too deep")
        try:
            lines = _read(path)
        except OSError as e:
            raise AsmError(f"{getattr(self, 'where', path)}: can't read {path}: {e}") from None
        for n, raw in enumerate(lines, 1):
            self.where = f"{path}:{n}"
            self.src = raw
            self.line(raw, path, depth)

    def substitute(self, text):
        for k, v in self.defines.items():
            text = re.sub(rf"(?<![\w$.]){re.escape(k)}(?![\w$])", lambda _m: v, text)
        return text

    def active(self):
        return all(a for a, _ in self.cond)

    def line(self, raw: str, path: Path, depth: int):
        s = _strip_comment(raw)
        if not s.strip():
            return
        head = s.strip().split(None, 1)
        d0 = head[0].lower()
        # conditionals are processed even inside inactive blocks
        if d0 in (".if", ".ifdef", ".ifndef", ".ifeq", ".ifne", ".ifgt", ".iflt", ".ifge", ".ifle"):
            if not self.active():
                self.cond.append((False, False))
                return
            arg = head[1].strip() if len(head) > 1 else ""
            if not arg:
                self.err(f"{d0} needs an argument")
            if d0 in (".ifdef", ".ifndef"):
                name = arg.split()[0]
                known = name.lower() in self.defined_this_pass or name in self.defines
                self.cond.append(((known if d0 == ".ifdef" else not known), True))
            else:
                v = self.ev(arg, need=True)
                v = v - (1 << ISA.word_bits) if v & ISA.sign_bit else v   # 16-bit sign extension, from the profile (ticket 03)
                ok = {".if": v != 0, ".ifne": v != 0, ".ifeq": v == 0, ".ifgt": v > 0, ".iflt": v < 0,
                      ".ifge": v >= 0, ".ifle": v <= 0}[d0]
                self.cond.append((ok, True))
            return
        if d0 == ".else":
            if not self.cond:
                self.err(".else without .if")
            a, parent = self.cond[-1]
            self.cond[-1] = (parent and not a, parent)
            return
        if d0 == ".endif":
            if not self.cond:
                self.err(".endif without .if")
            self.cond.pop()
            return
        if not self.active():
            return

        if d0 == ".define":
            m = re.match(r"\s*\.define\s+([A-Za-z_][\w$]*)\s*(.*)$", s, re.I)
            if not m:
                self.err("bad .define")
            name, val = m.group(1), m.group(2).strip()
            if val and not val[0].isalnum() and len(val) >= 2 and val[-1] == val[0]:
                val = val[1:-1]
            if name not in self.forced:
                self.defines[name] = val
            return

        s = self.substitute(s)

        # labels (one or more) at the start of the line
        while True:
            m = _LABEL.match(s)
            if not m or s[m.end():m.end() + 1] == "=":
                break
            self.define(m.group(1), self.pc, label=True)
            s = s[m.end():]
        if not s.strip():
            if self.pass_no == 2:
                self.listing.append((self.pc, b"", self.where, self.src))
            return

        m = _EQU.match(s)
        if m and not s.strip().startswith("."):
            name, val = m.group(1), m.group(3).strip()
            v = self.ev(val)
            if self.pass_no == 2 and v is None:
                self.err(f"can't evaluate {val!r}")
            self.define(name, v)
            if self.pass_no == 2:
                self.listing.append((v if v is not None else 0, b"", self.where, self.src))
            return

        parts = s.strip().split(None, 1)
        op = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        if "chem" in self.quirks and op in _CHEM_STATEMENTS:
            if self.pass_no == 2:
                self.messages.append(f"{self.where}: skipped CHeM2 metadata ({op})")
            return
        if op.startswith("."):
            self.directive(op, rest, path, depth)
        elif op in MNEMONICS or (re.match(r"[abdxy](\s|$)", rest, re.I) and op + rest[0].lower() in MNEMONICS):
            self.instruction(op, rest)
        else:
            self.err(f"unknown mnemonic or directive {parts[0]!r}")

    # ---- directives
    def directive(self, op, rest, path, depth):
        if op in (".title", ".sbttl", ".area", ".module", ".list", ".nlist", ".page", ".radix"):
            if op == ".radix" and rest.strip().lower() not in ("d", "decimal", "10"):
                self.err("only decimal .radix is supported")
            return
        if op == ".msg":
            self.messages.append(rest.strip().strip('"'))
            return
        if op == ".include":
            r = rest.strip()
            if len(r) >= 2 and not r[0].isalnum() and r[-1] == r[0]:
                r = r[1:-1]
            p = Path(r)
            if not p.is_absolute():
                for base in [path.parent, *self.include_dirs]:
                    if (base / p).exists():
                        p = base / p
                        break
            if not p.exists():
                self.err(f"include file not found: {r}")
            where, src = self.where, self.src
            self.file(p, depth + 1)
            self.where, self.src = where, src
            return
        if op == ".org":
            self.pc = self.ev(rest, need=True)
            return
        if op in (".byte", ".db", ".fcb"):
            out = bytearray()
            for e in _split_operands(rest):
                if e.startswith('"'):
                    out += self.string(e)
                    continue
                v = self.ev_at(e, len(out))
                if v is not None and not (v <= 0xFF or v >= 0xFF00):
                    self.err(f"byte value {e!r} = {v:#x} out of range")
                out.append((v or 0) & 0xFF)
            self.emit(bytes(out))
            return
        if op in (".word", ".dw", ".fdb"):
            out = bytearray()
            for e in _split_operands(rest):
                v = self.ev_at(e, len(out)) or 0
                out += bytes([(v >> 8) & 0xFF, v & 0xFF])
            self.emit(bytes(out))
            return
        if op in (".str", ".ascii", ".strz", ".asciz"):
            data = self.string(rest.strip())
            if op in (".strz", ".asciz"):
                data += b"\0"
            self.emit(data)
            return
        if op in (".blkb", ".ds", ".rmb"):
            self.pc = (self.pc + self.ev(rest, need=True)) & 0xFFFF
            return
        self.err(f"unsupported directive {op}")

    def string(self, r):
        if len(r) < 2 or r[0].isalnum() or r[-1] != r[0]:
            self.err(f"bad string {r!r}")
        return r[1:-1].encode("latin-1")

    # ---- instructions
    def _known(self, op):
        return op in INHERENT or op in BRANCH or op in BITOPS or op in MEMORY or op in GENERAL

    def instruction(self, op, rest):
        # ASxxxx also takes the accumulator as a separate word: "adc a #1", "ldd" stays as is
        m = re.match(r"([abdxy])(?:\s+|$)(.*)", rest, re.I)
        if m and self._known(op + m.group(1).lower()):
            op, rest = op + m.group(1).lower(), m.group(2).strip()
        if op in INHERENT:
            if rest:
                self.err(f"{op} takes no operand")
            self.emit(INHERENT[op])
            return
        if op in BRANCH:
            if not rest:
                self.err(f"{op} needs a target")
            self.emit(bytes([BRANCH[op], self.rel(rest, 2)]))
            return
        if op in BITOPS:
            self.bitop(op, rest)
            return
        if not rest:
            self.err(f"{op} needs an operand")
        ops = _split_operands(rest)
        mode, val = self.mode(ops, op)
        if op in MEMORY:
            n = MEMORY[op]
            if mode == "imm":
                self.err(f"{op} has no immediate mode")
            if mode == "dir":           # no direct mode on the 6811: ASxxxx emits extended 00 nn
                mode = "ext"
            if mode == "auto":
                self.decide(lambda: 1)
                mode = "ext"
            if mode == "ext":
                self.emit(bytes([0x70 + n]) + self.w16(val))
            else:
                pre = b"\x18" if mode == "iy" else b""
                self.emit(pre + bytes([0x60 + n, self.off(val)]))
            return
        base, imm, pre, prex, prey = GENERAL[op]
        if mode == "imm":
            if not imm:
                self.err(f"{op} has no immediate mode")
            v = self.ev(val)
            data = self.w16(val, v) if imm == 2 else self.b8(val, v)
            self.emit(pre + bytes([base]) + data)
            return
        if mode == "auto":
            def choose():
                v = self.ev(val)
                return 0 if (v is not None and v < 0x100) else 1
            mode = "dir" if self.decide(choose) == 0 else "ext"
        if mode == "dir":
            v = self.ev(val)
            if v is not None and v > 0xFF:
                self.err(f"direct page address {val!r} = {v:#x} is above 0xFF")
            self.emit(pre + bytes([base + 0x10, (v or 0) & 0xFF]))
        elif mode == "ext":
            self.emit(pre + bytes([base + 0x30]) + self.w16(val))
        else:
            self.emit((prex if mode == "ix" else prey) + bytes([base + 0x20, self.off(val)]))

    def mode(self, ops, op):
        if len(ops) == 2:
            r = ops[1].strip().lower()
            if r not in ("x", "y"):
                self.err(f"bad index register {ops[1]!r}")
            off = ops[0].strip()
            off = off[1:].strip() if off.startswith("*") else off      # "*dir,x": same encoding
            return ("ix" if r == "x" else "iy"), (off or "0")
        if len(ops) != 1:
            self.err(f"too many operands for {op}")
        o = ops[0]
        if o.startswith("#"):
            return "imm", o[1:].strip()
        if o.startswith("*"):
            return "dir", o[1:].strip()
        return "auto", o

    def b8(self, text, v=None):
        v = self.ev(text) if v is None else v
        if v is None:
            return b"\0"
        if not (v <= 0xFF or v >= 0xFF00):
            self.err(f"8-bit value {text!r} = {v:#x} out of range")
        return bytes([v & 0xFF])

    def w16(self, text, v=None):
        v = self.ev(text) if v is None else v
        v = v or 0
        return bytes([(v >> 8) & 0xFF, v & 0xFF])

    def off(self, text):
        v = self.ev(text)
        if v is not None and v > 0xFF:
            self.err(f"index offset {text!r} = {v:#x} must be 0-255")
        return (v or 0) & 0xFF

    def rel(self, text, length):
        v = self.ev(text)
        if v is None:
            return 0
        d = v - ((self.pc + length) & 0xFFFF)
        if self.pass_no == 2 and not -128 <= d <= 127:
            self.err(f"branch to {text!r} out of range ({d:+d} bytes)")
        return d & 0xFF

    def bitop(self, op, rest):
        ops = _split_operands(rest)
        dop, xop = BITOPS[op]
        want = 3 if op.startswith("br") else 2
        if len(ops) >= 2 and ops[1].strip().lower() in ("x", "y"):
            reg = ops[1].strip().lower()
            off, tail = ops[0].strip() or "0", ops[2:]
            off = off[1:].strip() or "0" if off.startswith("*") else off
            pre = b"\x18" if reg == "y" else b""
            if len(tail) != want - 1:
                self.err(f"{op} expects {'offset,x, #mask, label' if want == 3 else 'offset,x, #mask'}")
            head = pre + bytes([xop, self.off(off)])
        else:
            if len(ops) != want:
                self.err(f"{op} expects {'*addr, #mask, label' if want == 3 else '*addr, #mask'}")
            a = ops[0].strip()
            a = a[1:].strip() if a.startswith("*") else a
            v = self.ev(a)
            if v is not None and v > 0xFF:
                self.err(f"{op} direct address {a!r} = {v:#x} is above 0xFF")
            if v is None and self.pass_no == 2:
                self.err(f"can't evaluate {a!r}")
            head = bytes([dop, (v or 0) & 0xFF])
            tail = ops[1:]
        mask = tail[0].strip()
        mask = mask[1:].strip() if mask.startswith("#") else mask
        data = head + self.b8(mask)
        if want == 3:
            data += bytes([self.rel(tail[1], len(data) + 1)])
        self.emit(data)


def assemble(asm_path, cal_path=None, *, defines: dict[str, str] | None = None,
             include_dirs=(), base: int = ROM_BASE, size: int = ROM_SIZE, fill: int = 0xFF,
             quirks=()) -> Result:
    """Assemble `asm_path`. `cal_path` replaces the file named by `.define
    CalDataFile` (what MPTune rewrites). Returns a Result; raises AsmError.

    `quirks` names opt-in ASxxxx behaviours from `QUIRKS` (none by default, which is the strict
    behaviour T-SMEC v19 is built with); an unknown name is a ValueError, never silently ignored."""
    asm_path = Path(asm_path)
    unknown = sorted(set(quirks) - set(QUIRKS))
    if unknown:
        raise ValueError(f"unknown assembler quirk(s) {unknown}; known: {sorted(QUIRKS)}")
    defs = dict(defines or {})
    if cal_path is not None:
        defs["CalDataFile"] = str(Path(cal_path).resolve())
    a = _Assembler(asm_path, defs, [Path(p) for p in include_dirs], frozenset(quirks))
    a.run()
    img = bytearray([fill]) * size
    for addr, b in a.mem.items():
        if base <= addr < base + size:
            img[addr - base] = b
    syms = {a.names[k]: v for k, v in a.symbols.items() if v is not None}
    return Result(bytes(img), syms, a.listing, a.messages, set(a.mem))
