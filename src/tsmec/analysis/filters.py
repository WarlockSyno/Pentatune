"""Filters and math channels over a log, the way HP Tuners' Scanner does them.

An expression is written over channel names (any case; report.ALIASES names
work too, so `afr` means AFRatio and `coolant` COOL), numbers, + - * /,
comparisons < <= > >= == !=, `and` / `or` / `not`, and the functions

    abs(x)  min(a, b, ...)  max(a, b, ...)  clamp(x, lo, hi)  if(c, a, b)
    avg(x, s)     mean of x over the last s seconds (trailing window)
    slope(x, s)   (x now - x s seconds ago) / s, in units per second
    shift(x, s)   x as it was s seconds ago (negative s: s seconds ahead),
                  linearly interpolated between samples
    coalesce(a, b, ...)  the first of its arguments that has a value; channels
                  inside it may be missing from the log (WBAFR or AFRatio)

The window in avg/slope/shift is a constant number of seconds. Expressions
are evaluated a whole column at a time; a sample where a channel is blank, or
a window reaches past the log's ends, is NaN, and NaN is never true in a mask.
x / 0 is 0, as in cal.views. Never uses eval().

API:
    compile_filter(text) -> Filter      raises FilterError on a bad expression
    Filter.channels                     channel names the expression needs
    Filter.values(rows, times=None)     the expression per sample (floats)
    Filter.mask(rows, times=None)       list[bool]; unknown channel -> FilterError
    pad(mask, times, seconds)           widen every False region by `seconds` both sides
    math_channel(rows, times, name, expr)  adds a computed column to rows, returns its values
    times_of(rows)                      sample times in seconds from the log's t/time column
    key_map(rows) / canonical(name)     channel name lookup (case, aliases) used here
    value_at(times, values, t)          linear interpolation, NaN outside the log
    PRESETS                             named filter texts (WARM_ENGINE, STEADY_THROTTLE, ...)

`rows` are load_log rows (dicts of channel -> float); `times` default to
times_of(rows).
"""
from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

from .report import ALIASES

NAN = float("nan")

_TOK = re.compile(r"\s*(?:(?P<num>\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+)|(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
                  r"|(?P<op><=|>=|==|!=|[-+*/(),<>]))")
FUNCS = {"min": (2, None), "max": (2, None), "clamp": (3, 3), "abs": (1, 1), "if": (3, 3),
         "avg": (2, 2), "slope": (2, 2), "shift": (2, 2), "coalesce": (1, None)}
TIME_FUNCS = ("avg", "slope", "shift")
WORDS = ("and", "or", "not")

# Named filters. Channel names are the logger's (channels.DEFAULT_NAMES):
# COOL is degF, TPSV volts, AFRatio the ECU's wideband reading, WBAFR an
# external wideband column when one is logged.
WARM_ENGINE = "COOL >= 170"
STEADY_THROTTLE = "abs(slope(TPSV, 0.3)) < 0.5"
WIDEBAND_ALIVE = "coalesce(WBAFR, AFRatio) >= 9.5 and coalesce(WBAFR, AFRatio) <= 19.5"
NO_KNOCK = "max(RT1, RT2, RT3, RT4) == 0"
PRESETS = {"Warm engine": WARM_ENGINE, "Steady throttle": STEADY_THROTTLE,
           "Wideband alive": WIDEBAND_ALIVE, "No knock retard": NO_KNOCK}


class FilterError(ValueError):
    pass


def canonical(name: str) -> str:
    """report.ALIASES canonical name for `name`, else the name as written."""
    key = name.strip().lower()
    return next((c for c, al in ALIASES.items() if key == c.lower() or key in al), name.strip())


class _Parser:
    """Recursive descent, same shape as cal.views._Parser, plus and/or/not."""

    def __init__(self, text: str):
        self.toks, pos = [], 0
        text = text.strip()
        while pos < len(text):
            m = _TOK.match(text, pos)
            if not m or m.end() == pos:
                if not text[pos:].strip():
                    break
                raise FilterError(f"can't read the expression at {text[pos:pos + 12]!r}")
            pos = m.end()
            kind, tok = m.lastgroup, m.group(m.lastgroup)
            if kind == "name" and tok.lower() in WORDS:
                kind, tok = "op", tok.lower()
            self.toks.append((kind, tok))
        self.i = 0
        self.optional = 0   # > 0 while inside coalesce()

    def peek(self):
        return self.toks[self.i][1] if self.i < len(self.toks) else None

    def take(self, want=None):
        if self.i >= len(self.toks):
            raise FilterError("the expression ends early")
        t = self.toks[self.i]
        if want and t[1] != want:
            raise FilterError(f"expected {want!r}, found {t[1]!r}")
        self.i += 1
        return t

    def parse(self):
        if not self.toks:
            raise FilterError("empty expression")
        e = self.or_()
        if self.i != len(self.toks):
            raise FilterError(f"unexpected {self.peek()!r}")
        return e

    def or_(self):
        e = self.and_()
        while self.peek() == "or":
            self.take()
            e = ("op", "or", e, self.and_())
        return e

    def and_(self):
        e = self.not_()
        while self.peek() == "and":
            self.take()
            e = ("op", "and", e, self.not_())
        return e

    def not_(self):
        if self.peek() == "not":
            self.take()
            return ("not", self.not_())
        return self.compare()

    def compare(self):
        e = self.sum()
        while self.peek() in ("<", ">", "<=", ">=", "==", "!="):
            op = self.take()[1]
            e = ("op", op, e, self.sum())
        return e

    def sum(self):
        e = self.prod()
        while self.peek() in ("+", "-"):
            op = self.take()[1]
            e = ("op", op, e, self.prod())
        return e

    def prod(self):
        e = self.unary()
        while self.peek() in ("*", "/"):
            op = self.take()[1]
            e = ("op", op, e, self.unary())
        return e

    def unary(self):
        if self.peek() == "-":
            self.take()
            return ("neg", self.unary())
        if self.peek() == "+":
            self.take()
            return self.unary()
        return self.atom()

    def atom(self):
        kind, t = self.take()
        if kind == "num":
            return ("num", float(t))
        if t == "(":
            e = self.or_()
            self.take(")")
            return e
        if kind != "name":
            raise FilterError(f"unexpected {t!r}")
        low = t.lower()
        if low in FUNCS and self.peek() == "(":
            self.take("(")
            self.optional += low == "coalesce"
            args = [self.or_()]
            while self.peek() == ",":
                self.take(",")
                args.append(self.or_())
            self.optional -= low == "coalesce"
            self.take(")")
            lo, hi = FUNCS[low]
            if len(args) < lo or (hi and len(args) > hi):
                raise FilterError(f"{low}() takes {lo if lo == hi else f'{lo} or more'} arguments")
            if low in TIME_FUNCS:
                args[1] = ("num", _const(args[1], low))
            return ("fn", low, args)
        return ("ch", canonical(t), bool(self.optional))


def _const(e, fn: str) -> float:
    if e[0] == "num":
        return e[1]
    if e[0] == "neg":
        return -_const(e[1], fn)
    raise FilterError(f"{fn}(): the window must be a number of seconds")


def _names(e, optional: bool) -> set[str]:
    if e[0] == "ch":
        return {e[1]} if e[2] == optional else set()
    if e[0] == "op":
        return _names(e[2], optional) | _names(e[3], optional)
    if e[0] in ("neg", "not"):
        return _names(e[1], optional)
    if e[0] == "fn":
        return set().union(*(_names(a, optional) for a in e[2]))
    return set()


def times_of(rows: list[dict]) -> list[float]:
    """Sample times (s) from the `t` (suite and .mpl logs) or `Time` column."""
    for key in ("t", "T", "time", "Time", "TIME"):
        if rows and all(key in r for r in rows):
            return [r[key] for r in rows]
    raise FilterError("this log has no time column (t or Time); pass the sample times")


def times_or_rate(rows: list[dict], rate: float = 20.0) -> list[float]:
    """times_of(rows), or sample number / rate for logs without a time column."""
    try:
        return times_of(rows)
    except FilterError:
        return [i / rate for i in range(len(rows))]


def key_map(rows: list[dict]) -> dict[str, str]:
    """Lower-case and canonical name -> the key actually used in the rows."""
    keys = {}
    for r in rows:
        for k in r:
            keys.setdefault(k.lower(), k)
            keys.setdefault(canonical(k).lower(), k)
    return keys


def value_at(times: list[float], v: list[float], t: float) -> float:
    """v at time t, linear between samples; NaN outside the log."""
    if not times or t < times[0] or t > times[-1]:
        return NAN
    j = bisect_left(times, t)
    if times[j] == t or j == 0:
        return v[j]
    t0, t1 = times[j - 1], times[j]
    a, b = v[j - 1], v[j]
    return a + (b - a) * (t - t0) / (t1 - t0) if t1 != t0 else b


def _shift(times, v, s):
    return [value_at(times, v, t - s) for t in times]


def _avg(times, v, s):
    out, lo, total, n = [], 0, 0.0, 0
    for i, t in enumerate(times):
        if not math.isnan(v[i]):
            total, n = total + v[i], n + 1
        while times[lo] <= t - s + 1e-9 and lo < i:   # window (t - s, t], float-safe
            if not math.isnan(v[lo]):
                total, n = total - v[lo], n - 1
            lo += 1
        out.append(total / n if n else NAN)
    return out


def _truth(x: float) -> bool:
    return not math.isnan(x) and x != 0


def _binop(op, a, b):
    if op == "and":
        return 1.0 if _truth(a) and _truth(b) else 0.0
    if op == "or":
        return 1.0 if _truth(a) or _truth(b) else 0.0
    if math.isnan(a) or math.isnan(b):
        return NAN
    if op == "/":
        return a / b if b else 0.0
    return {"+": a + b, "-": a - b, "*": a * b, "<": float(a < b), ">": float(a > b),
            "<=": float(a <= b), ">=": float(a >= b), "==": float(a == b), "!=": float(a != b)}[op]


def _fn(name, vals):
    if any(math.isnan(v) for v in vals):
        return NAN
    if name == "min":
        return min(vals)
    if name == "max":
        return max(vals)
    if name == "abs":
        return abs(vals[0])
    return max(vals[1], min(vals[2], vals[0]))   # clamp


@dataclass
class Filter:
    text: str
    tree: tuple
    channels: list[str] = field(default_factory=list)   # needed: missing -> FilterError
    optional: list[str] = field(default_factory=list)   # inside coalesce(): may be missing

    def missing(self, rows: list[dict]) -> list[str]:
        keys = key_map(rows)
        return [c for c in self.channels if c.lower() not in keys]

    def values(self, rows: list[dict], times: list[float] | None = None) -> list[float]:
        """The expression evaluated at every sample."""
        miss = self.missing(rows)
        if miss:
            have = sorted({k for r in rows for k in r})
            raise FilterError(f"unknown channel(s): {', '.join(miss)} (log has: {', '.join(have)})")
        keys, n = key_map(rows), len(rows)
        if times is None and _needs_time(self.tree):
            times = times_of(rows)
        cols: dict[str, list[float]] = {}

        def col(name):
            if name not in cols:
                k = keys.get(name.lower())
                cols[name] = [r.get(k, NAN) for r in rows] if k else [NAN] * n
            return cols[name]

        def ev(e):
            k = e[0]
            if k == "num":
                return [e[1]] * n
            if k == "ch":
                return col(e[1])
            if k == "neg":
                return [-v for v in ev(e[1])]
            if k == "not":
                return [NAN if math.isnan(v) else float(v == 0) for v in ev(e[1])]
            if k == "op":
                return [_binop(e[1], a, b) for a, b in zip(ev(e[2]), ev(e[3]))]
            name, args = e[1], e[2]
            if name in TIME_FUNCS:
                v, s = ev(args[0]), args[1][1]
                if name == "avg":
                    return _avg(times, v, s)
                back = _shift(times, v, s)
                if name == "shift":
                    return back
                return [(a - b) / s if s else 0.0 for a, b in zip(v, back)]
            cols_ = [ev(a) for a in args]
            if name == "if":
                c, a, b = cols_
                return [NAN if math.isnan(x) else (y if x else z) for x, y, z in zip(c, a, b)]
            if name == "coalesce":
                return [next((v for v in vs if not math.isnan(v)), NAN) for vs in zip(*cols_)]
            return [_fn(name, list(vs)) for vs in zip(*cols_)]

        return ev(self.tree)

    def mask(self, rows: list[dict], times: list[float] | None = None) -> list[bool]:
        return [_truth(v) for v in self.values(rows, times)]


def _needs_time(e) -> bool:
    if e[0] == "fn":
        return e[1] in TIME_FUNCS or any(_needs_time(a) for a in e[2])
    if e[0] == "op":
        return _needs_time(e[2]) or _needs_time(e[3])
    if e[0] in ("neg", "not"):
        return _needs_time(e[1])
    return False


def compile_filter(text: str) -> Filter:
    tree = _Parser(text).parse()
    need = sorted(_names(tree, False))
    return Filter(text, tree, need, sorted(_names(tree, True) - set(need)))


def pad(mask: list[bool], times: list[float], seconds: float) -> list[bool]:
    """Widen every False region by `seconds` on both sides (drop the transitions)."""
    falses = [t for t, m in zip(times, mask) if not m]
    if not falses or seconds <= 0:
        return list(mask)
    out = []
    for t, m in zip(times, mask):
        if m:
            lo, hi = bisect_left(falses, t - seconds), bisect_right(falses, t + seconds)
            m = lo == hi
        out.append(m)
    return out


def math_channel(rows: list[dict], times: list[float] | None, name: str, expr: str) -> list[float]:
    """Evaluate `expr` and store it in every row as `name` (blank where it's NaN)."""
    vals = compile_filter(expr).values(rows, times)
    for r, v in zip(rows, vals):
        if math.isnan(v):
            r.pop(name, None)
        else:
            r[name] = v
    return vals


def row_filter(text: str, logs: list[list[dict]], pad_s: float = 0.0):
    """A `row -> bool` for code that takes one row at a time (auto tune).

    The expression is evaluated over each whole log first (time functions need
    the neighbours), optionally padded, then looked up by row identity."""
    f = compile_filter(text)
    keep: dict[int, bool] = {}
    for rows in logs:
        if not rows:
            continue
        times = times_or_rate(rows)
        m = f.mask(rows, times)
        if pad_s > 0:
            m = pad(m, times, pad_s)
        keep.update((id(r), ok) for r, ok in zip(rows, m))
    return lambda r: keep.get(id(r), False)
