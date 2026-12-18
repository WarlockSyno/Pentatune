"""Computed views: a 2D grid worked out from several 1D tables by a formula.

The firmware mostly stores curves (spark from rpm, spark from MAP, duty from
target boost) and adds them up at run time, so the number that reaches the
engine never appears in any one table. A view puts that number on an rpm x MAP
(or any x/y) grid, recomputed on every edit, with the parts of each cell on
hover.

A view is defined in YAML (built-ins below; your own in `views.yaml` next to
the tune):

    - id: wg_duty
      name: WOT wastegate duty
      x: {label: RPM, min: 0, max: 7000, interval: 500, unit: rpm}
      y: {label: Target boost, min: 0, max: 25, interval: 1, unit: psi}
      expression: clamp(DCWOT[y] + DCWADJ[x], 0, 100)
      unit: "%"

Expressions: numbers, x and y, a table's value at a point `TABLE[expr]`
(curves are interpolated in engineering units and held flat past their ends,
as the ECU's lookup does), a single-value table by name, `+ - * /`, comparisons
and `min max clamp abs if(cond, a, b)`. Nothing else is evaluated, so a view
file can't run code.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import curves
from .model import Kind, Table
from .parser import CalFile

BUILTIN = """
- id: timing_full
  name: Total timing, full throttle
  group: Spark
  x: {label: RPM, min: 0, max: 7000, interval: 500, unit: rpm}
  y: {label: Boost, min: -14, max: 28, interval: 2, unit: psi}
  expression: clamp(GOVNER[x] + min(if(WOTMAP[y] < 0, WOTMAP[y] * MAPMUL[x], WOTMAP[y]), RPMLMT[x]), 0, SPKLMT[x])
  unit: deg
  note: Warm engine, no knock retard. Interpolates in degrees, so it can differ from the ECU's byte arithmetic (and from the PTTIME/FTTIME views) by half a degree.
- id: timing_part
  name: Total timing, part throttle
  group: Spark
  x: {label: RPM, min: 0, max: 7000, interval: 500, unit: rpm}
  y: {label: Boost, min: -14, max: 28, interval: 2, unit: psi}
  expression: clamp(GOVNER[x] + min(min(if(HOTMAP[y] < 0, HOTMAP[y] * MAPMUL[x], HOTMAP[y]), if(WOTMAP[y] < 0, WOTMAP[y] * MAPMUL[x], WOTMAP[y])), RPMLMT[x]), 0, SPKLMT[x])
  unit: deg
  note: Warm engine, no knock retard, no closed-loop timer advance.
- id: wg_duty_t1
  name: WOT wastegate duty, turbo 1
  group: Boost
  x: {label: RPM, min: 0, max: 7000, interval: 500, unit: rpm}
  y: {label: Target boost, min: 0, max: 30, interval: 2, unit: psi}
  expression: clamp(DCWOT[y] + DCWADJ[x], 0, 100)
  unit: "%"
  note: Inferred from the table names (duty from target boost plus an rpm adjustment); not traced in the ASM.
"""


class ViewError(ValueError):
    pass


@dataclass
class Axis:
    label: str
    lo: float
    hi: float
    step: float
    unit: str = ""

    @property
    def values(self) -> list[float]:
        n = int(round((self.hi - self.lo) / self.step)) if self.step else 0
        return [self.lo + i * self.step for i in range(n + 1)]


@dataclass
class View:
    id: str
    name: str
    x: Axis
    y: Axis
    expression: str
    unit: str = ""
    group: str = "Computed views"
    note: str = ""
    source: str = "built-in"
    tree: object = field(default=None, repr=False)

    def __post_init__(self):
        self.tree = _Parser(self.expression).parse()

    @property
    def sources(self) -> list[str]:
        return sorted(_names(self.tree))


def _axis(d: dict, what: str) -> Axis:
    try:
        return Axis(str(d.get("label", what)), float(d["min"]), float(d["max"]), float(d["interval"]),
                    str(d.get("unit", "")))
    except (KeyError, TypeError, ValueError):
        raise ViewError(f"axis {what} needs min, max and interval") from None


def parse_views(text: str, source: str = "") -> list[View]:
    import yaml
    data = yaml.safe_load(text) or []
    if not isinstance(data, list):
        raise ViewError("a views file is a list of views")
    out = []
    for i, d in enumerate(data):
        if not isinstance(d, dict) or "expression" not in d:
            raise ViewError(f"view {i + 1}: needs at least name, x, y and expression")
        try:
            out.append(View(str(d.get("id", f"view{i + 1}")), str(d.get("name", d.get("id", f"View {i + 1}"))),
                            _axis(d.get("x") or {}, "x"), _axis(d.get("y") or {}, "y"), str(d["expression"]),
                            str(d.get("unit", "")), str(d.get("group", "Computed views")), str(d.get("note", "")),
                            source or "views.yaml"))
        except ViewError as e:
            raise ViewError(f"view {d.get('name', i + 1)}: {e}") from None
    return out


def builtin() -> list[View]:
    return parse_views(BUILTIN, "built-in")


def views_file(cal: CalFile) -> Path:
    return Path(cal.path).with_name("views.yaml")


def load_views(cal: CalFile) -> tuple[list[View], str | None]:
    """Built-ins plus views.yaml next to the tune. Returns (views, error in the user file or None)."""
    try:
        views = builtin()
    except ImportError:   # PyYAML missing: the tune still opens, just without computed views
        return [], "Computed views need PyYAML: run pip install pyyaml in the suite's venv"
    f = views_file(cal)
    if f.exists():
        try:
            views += parse_views(f.read_text(encoding="utf-8"), f.name)
        except Exception as e:  # yaml syntax, bad view: show it, keep the built-ins
            return views, f"{f.name}: {e}"
    return views, None


# ------------------------------------------------------------------ expressions
_TOK = re.compile(r"\s*(?:(?P<num>\d+\.?\d*|\.\d+)|(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<op><=|>=|==|!=|[-+*/()\[\],<>]))")
FUNCS = {"min": (2, None), "max": (2, None), "clamp": (3, 3), "abs": (1, 1), "if": (3, 3)}


class _Parser:
    def __init__(self, text: str):
        self.toks, pos = [], 0
        text = text.strip()
        while pos < len(text):
            m = _TOK.match(text, pos)
            if not m or m.end() == pos:
                raise ViewError(f"can't read the expression at {text[pos:pos + 12]!r}")
            pos = m.end()
            self.toks.append((m.lastgroup, m.group(m.lastgroup)))
        self.i, self.text = 0, text

    def peek(self):
        return self.toks[self.i][1] if self.i < len(self.toks) else None

    def take(self, want=None):
        if self.i >= len(self.toks):
            raise ViewError("the expression ends early")
        t = self.toks[self.i]
        if want and t[1] != want:
            raise ViewError(f"expected {want!r}, found {t[1]!r}")
        self.i += 1
        return t

    def parse(self):
        e = self.compare()
        if self.i != len(self.toks):
            raise ViewError(f"unexpected {self.peek()!r}")
        return e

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
            e = self.compare()
            self.take(")")
            return e
        if kind != "name":
            raise ViewError(f"unexpected {t!r}")
        low = t.lower()
        if low in ("x", "y"):
            return ("var", low)
        if low in FUNCS and self.peek() == "(":
            self.take("(")
            args = [self.compare()]
            while self.peek() == ",":
                self.take(",")
                args.append(self.compare())
            self.take(")")
            lo, hi = FUNCS[low]
            if len(args) < lo or (hi and len(args) > hi):
                raise ViewError(f"{low}() takes {lo if lo == hi else f'{lo} or more'} arguments")
            return ("fn", low, args)
        if self.peek() == "[":
            self.take("[")
            arg = self.compare()
            self.take("]")
            return ("at", t.upper(), arg)
        return ("tbl", t.upper())


def _names(e) -> set[str]:
    if e[0] in ("at", "tbl"):
        return {e[1]} | (_names(e[2]) if e[0] == "at" else set())
    if e[0] == "op":
        return _names(e[2]) | _names(e[3])
    if e[0] == "neg":
        return _names(e[1])
    if e[0] == "fn":
        return set().union(*(_names(a) for a in e[2]))
    return set()


def curve_points(t: Table) -> list[tuple[float, float]]:
    y_max = 0xFFFF if t.kind == Kind.WCURVE else 0xFF
    pts = [(t.xaxis.to_eng(x), t.yaxis.to_eng(y, y_max)) for x, y in curves.points(t)]
    return pts


def curve_at(pts: list[tuple[float, float]], x: float) -> float:
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x < x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 != x0 else y0
    return pts[-1][1]


class Evaluator:
    """Evaluates views against one tune; caches decoded curves until `invalidate()`."""

    def __init__(self, cal: CalFile):
        self.cal = cal
        self._curves: dict[str, list] = {}
        self._flags: list[str] | None = None      # why-notes collected during one cell_notes() call

    def invalidate(self):
        self._curves.clear()

    def check(self, view: View) -> list[str]:
        """Problems that stop the view from evaluating against this tune (unknown or unusable tables)."""
        bad = []
        for n in view.sources:
            t = self.cal.by_name.get(n)
            if not t:
                bad.append(f"{n}: no such table in this tune")
            elif t.kind in (Kind.CURVE, Kind.WCURVE) and not (t.xaxis and t.yaxis):
                bad.append(f"{n}: curve without axis scaling")
            elif t.kind not in (Kind.CURVE, Kind.WCURVE, Kind.SCALAR, Kind.WORD):
                bad.append(f"{n}: a {t.kind.value} table can't be used in a formula")
        return bad

    def _lookup(self, name: str, at: float | None) -> float:
        t = self.cal.by_name[name]
        if t.kind in (Kind.CURVE, Kind.WCURVE):
            if at is None:
                raise ViewError(f"{name} is a curve: use {name}[x] or {name}[y]")
            pts = self._curves.get(name)
            if pts is None:
                pts = self._curves[name] = curve_points(t)
            return curve_at(pts, at)
        if t.kind == Kind.WORD:
            v = t.data[0].value
            return t.yaxis.to_eng(v, 0xFFFF) if t.yaxis else float(v)
        return self.cal.value(name)

    def _ev(self, e, x, y, parts):
        k = e[0]
        if k == "num":
            return e[1]
        if k == "var":
            return x if e[1] == "x" else y
        if k == "neg":
            return -self._ev(e[1], x, y, parts)
        if k in ("at", "tbl"):
            arg = self._ev(e[2], x, y, parts) if k == "at" else None
            v = self._lookup(e[1], arg)
            if parts is not None:
                parts[f"{e[1]}[{arg:g}]" if arg is not None else e[1]] = v
            return v
        if k == "op":
            a, b = self._ev(e[2], x, y, parts), self._ev(e[3], x, y, parts)
            op = e[1]
            if op == "/":
                return a / b if b else 0.0
            return {"+": a + b, "-": a - b, "*": a * b, "<": float(a < b), ">": float(a > b),
                    "<=": float(a <= b), ">=": float(a >= b), "==": float(a == b), "!=": float(a != b)}[op]
        if k == "fn":
            name, args = e[1], e[2]
            if name == "if":
                return self._ev(args[1] if self._ev(args[0], x, y, parts) else args[2], x, y, parts)
            vals = [self._ev(a, x, y, parts) for a in args]
            if name == "min":
                return min(vals)
            if name == "max":
                return max(vals)
            if name == "abs":
                return abs(vals[0])
            out = max(vals[1], min(vals[2], vals[0]))   # clamp
            if self._flags is not None and out != vals[0]:
                self._flags.append(f"a clamp() in the expression held the value at {out:g}")
            return out
        raise ViewError(f"bad node {k}")

    def cell(self, view: View, x: float, y: float, breakdown: bool = False):
        parts = {} if breakdown else None
        v = self._ev(view.tree, x, y, parts)
        return (v, parts) if breakdown else v

    def cell_notes(self, view: View, x: float, y: float) -> tuple[float, dict[str, float], list[str]]:
        """cell(breakdown=True) plus why-notes for the hover card: a clamp() that actually limited
        the result at this cell (ticket 51)."""
        parts: dict[str, float] = {}
        flags: list[str] = []
        self._flags = flags
        try:
            v = self._ev(view.tree, x, y, parts)
        finally:
            self._flags = None
        return v, parts, flags

    def grid(self, view: View) -> list[list[float]]:
        """grid[row][col]: rows are y values high to low (as drawn), columns x values."""
        bad = self.check(view)
        if bad:
            raise ViewError("; ".join(bad))
        xs, ys = view.x.values, view.y.values[::-1]
        return [[self.cell(view, x, y) for x in xs] for y in ys]
