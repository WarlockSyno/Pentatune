"""Bulk edits on a selection of cells of one table (HP Tuners / MP Tuner style).

Cells are addressed by a flat index list, in the order the editor shows them:

    SCALAR, WORD     one cell, index 0
    ARRAY            one cell per byte, index = byte position
    CURVE, WCURVE    one cell per point (its y value; x never changes), index = point
    O2 ramp grid     10 x 4 grid as in the ramp editor: index = row * 4 + col, rows
                     are cells 0-8 + idle, cols ramp rich, ramp lean, limit rich,
                     limit lean (values in 1/512 kicks, no axis scaling)

Values are engineering units (y axis; WORD uses the full 16-bit range, as in
views.py). Writes are clamped to the axis range by `Axis.to_raw`, every call is
one undo step, and curve slopes either side of a changed point are rewritten
with the table's own slope convention.

API:
    editable(t)                               -> bool, whether these tools apply
    cells(t)                                  -> current values, in index order
    labels(t) / xs(t)                         -> per-cell label / x value (curves, else None)
    scale(cal, t, idx, percent=, add=)        cell *= 1 + percent/100, then += add
    set_value(cal, t, idx, value)
    smooth(cal, t, idx, passes=1)             3-point average, ends of the selection kept
    interpolate(cal, t, idx)                  straight line from first to last selected
    reset(cal, t, idx, original)              values from another copy of the tune
    paste_special(cal, t, idx, values, mode)  mode in PASTE_MODES
    ramp_change(cal, t, idx, start, end, kind) change ramped from `start` to `end` across the selection
    parse_ramp("0 to 8%")                     -> (start, end, "pct" | "add")
    nudge_weighted(cal, t, weights, ...)      move the points the ECU is reading, by how much it uses each
    parse_clipboard(text) -> Clip             tab/newline numbers, optional axis row/column
    copy_text(t, idx, with_axis)              text for the clipboard; parse_clipboard reads it back
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from . import curves, ramp
from .model import Kind, Table
from .parser import CalFile

PASTE_MODES = ("add", "subtract", "multiply_pct", "multiply_pct_half", "average", "replace")
RAMP_COLS = ("Ramp rich", "Ramp lean", "Limit rich", "Limit lean")


# ---------- addressing ----------
def editable(t: Table) -> bool:
    return t.kind in (Kind.SCALAR, Kind.WORD, Kind.ARRAY, Kind.CURVE, Kind.WCURVE) or ramp.is_ramp(t)


def _raw_max(t: Table) -> int:
    return 0xFFFF if t.kind in (Kind.WORD, Kind.WCURVE) else 0xFF


def _raws(t: Table) -> list[int]:
    if ramp.is_ramp(t):
        out = []
        for c in range(10):
            out += [*ramp.cell(t, "ramp", c), *ramp.cell(t, "limit", c)]
        return out
    if t.kind in (Kind.CURVE, Kind.WCURVE):
        return [y for _, y in curves.points(t)]
    if t.kind in (Kind.SCALAR, Kind.WORD):
        return [t.data[0].value]
    if t.kind == Kind.ARRAY:
        return [d.value for d in t.data]
    raise ValueError(f"{t.cname}: a {t.kind.value} table can't be edited as cells")


def _to_eng(t: Table, raw: int) -> float:
    if t.yaxis and not ramp.is_ramp(t):
        return t.yaxis.to_eng(raw, _raw_max(t))
    return float(raw)


def _to_raw(t: Table, v: float) -> int:
    if t.yaxis and not ramp.is_ramp(t):
        return t.yaxis.to_raw(v, _raw_max(t))
    return max(0, min(_raw_max(t), round(v)))


def cells(t: Table) -> list[float]:
    """Current engineering value of every cell, in index order."""
    return [_to_eng(t, r) for r in _raws(t)]


def xs(t: Table) -> list[float | None]:
    """x position of each cell: the point's x (engineering) for curves, else None."""
    if t.kind in (Kind.CURVE, Kind.WCURVE):
        return [t.xaxis.to_eng(x) if t.xaxis else float(x) for x, _ in curves.points(t)]
    return [None] * len(_raws(t))


def labels(t: Table) -> list[str]:
    """Row label of each cell, for "copy with axis" and tooltips."""
    if ramp.is_ramp(t):
        return [f"{ramp.cell_label(t, i // 4)}: {RAMP_COLS[i % 4]}" for i in range(40)]
    if t.kind in (Kind.CURVE, Kind.WCURVE):
        return [_fmt(x) for x in xs(t)]
    return [str(i + 1) for i in range(len(_raws(t)))]


def _check(t: Table, idx: list[int]) -> list[int]:
    n = len(_raws(t))
    bad = [i for i in idx if not 0 <= i < n]
    if bad:
        raise IndexError(f"{t.cname} has {n} cells; no cell {bad[0]}")
    return sorted(set(idx))


# ---------- writing ----------
def _write(cal: CalFile, t: Table, new: dict[int, float], label: str) -> None:
    """Write engineering values {index: value} as one undo step."""
    lk = getattr(cal, "locks", {}).get(t.cname, ())
    raws = {i: _to_raw(t, v) for i, v in new.items() if i not in lk}   # locked cells stay put
    with cal.edit(f"{t.cname} {label}"):
        if ramp.is_ramp(t):
            for c in {i // 4 for i in raws}:
                for sec, base in (("ramp", 0), ("limit", 2)):
                    rich, lean = ramp.cell(t, sec, c)
                    rich = raws.get(c * 4 + base, rich)
                    lean = raws.get(c * 4 + base + 1, lean)
                    cal.set_raw(t, ramp._index(sec, c), (rich << 8) | lean)
        elif t.kind in (Kind.CURVE, Kind.WCURVE):
            _write_curve(cal, t, raws)
        elif t.kind in (Kind.SCALAR, Kind.WORD, Kind.ARRAY):
            for i, r in raws.items():
                cal.set_raw(t, i, r)


def _write_curve(cal: CalFile, t: Table, raws: dict[int, int]) -> None:
    """Set point y values, then rewrite every slope next to a changed point once."""
    word = curves.is_word(t)
    conv = curves.convention(t) if curves.has_slope(t) else None  # before the edit changes the scoring
    step = 3 if word else (4 if conv else 2)
    for i, y in raws.items():
        cal.set_raw(t, i * step + (1 if word else 2), y)
    if conv is None:
        return
    pts = curves.points(t)
    for i in sorted({j for i in raws for j in (i - 1, i)}):
        if not 0 <= i < len(pts) - 1:
            continue
        s = curves.slope(pts[i], pts[i + 1], *conv)
        if word:
            cal.set_raw(t, i * 3 + 2, s)
        else:
            cal.set_raw(t, 1 + i * 4 + 2, s >> 8)
            cal.set_raw(t, 1 + i * 4 + 3, s & 0xFF)


# ---------- operations ----------
def scale(cal: CalFile, t: Table, idx: list[int], percent: float | None = None, add: float | None = None) -> None:
    """Multiply the selected cells by 1 + percent/100, then add `add`."""
    idx, vals = _check(t, idx), cells(t)
    k, a = 1 + (percent or 0) / 100, add or 0
    _write(cal, t, {i: vals[i] * k + a for i in idx}, "scale")


def nudge(cal: CalFile, t: Table, idx: list[int], steps: int = 1) -> None:
    """Move each selected cell by `steps` of the smallest change the ECU can hold."""
    idx, vals = _check(t, idx), cells(t)
    ax = t.yaxis if t.yaxis and not ramp.is_ramp(t) else None
    q = abs(ax.hi - ax.lo) / _raw_max(t) if ax else 1.0
    _write(cal, t, {i: vals[i] + steps * q for i in idx}, "nudge")


OP_CHARS = "=+-*/"


def parse_op(text: str) -> tuple[str, float] | None:
    """Cell maths as typed into a grid: "*1.05", "/2", "+10", "-3", "+5%", "-2%", "=12.5" or a bare "12.5".
    Returns (op, number) with op one of set, add, mul, pct; None if it isn't one."""
    s = text.strip().replace(" ", "")
    if not s:
        return None
    op, rest = (s[0], s[1:]) if s[0] in OP_CHARS else ("=", s)
    pct = rest.endswith("%")
    try:
        v = parse_number(rest.rstrip("%"))
    except ValueError:
        return None
    if op == "=":
        return None if pct else ("set", v)
    if op in "+-":
        v = v if op == "+" else -v
        return ("pct", v) if pct else ("add", v)
    if pct:
        return None
    if op == "/":
        if v == 0:
            return None
        v = 1 / v
    return "mul", v


def apply_op(cal: CalFile, t: Table, idx: list[int], text: str, back=None, fwd=None) -> str:
    """Apply typed cell maths to the selected cells as one undo step. `back` turns a typed
    display value (°C, kPa, ...) into the table's own units and `fwd` the other way; with both,
    * and % act on the shown value (x2 on 50°C is 100°C, not 2 x 122°F). Returns a description."""
    op = parse_op(text)
    if op is None:
        raise ValueError(f"Not cell maths: {text!r}. Try *1.05, /2, +10, -3, +5%, =12.5")
    kind, v = op
    if kind in ("pct", "mul") and back and fwd:
        k = 1 + v / 100 if kind == "pct" else v
        idx, vals = _check(t, idx), cells(t)
        _write(cal, t, {i: back(fwd(vals[i]) * k) for i in idx}, "scale")
        return f"{v:+g}%" if kind == "pct" else f"x{v:g}"
    back = back or (lambda x: x)
    if kind == "set":
        set_value(cal, t, idx, back(v))
        return f"set to {v:g}"
    if kind == "add":
        scale(cal, t, idx, add=back(v) - back(0))
        return f"{v:+g}"
    if kind == "pct":
        scale(cal, t, idx, percent=v)
        return f"{v:+g}%"
    scale(cal, t, idx, percent=(v - 1) * 100)
    return f"x{v:g}"


def parse_ramp(text: str) -> tuple[float, float, str] | None:
    """"0 to 8%", "-2% to +5%", "0 to 1.5", "+0..+3": a change ramped from the first selected cell to
    the last. With % on either end it is a percentage, else an amount added."""
    import re
    s = text.strip().replace(" ", "").lower()
    m = re.fullmatch(r"([+-]?\d*\.?\d+)(%?)(?:to|\.\.|→|->)([+-]?\d*\.?\d+)(%?)", s)
    if not m:
        return None
    a, pa, b, pb = m.groups()
    return float(a), float(b), "pct" if (pa or pb) else "add"


def ramp_change(cal: CalFile, t: Table, idx: list[int], start: float, end: float, kind: str = "pct") -> None:
    """Change the selection by an amount that goes in a straight line from `start` (first selected
    cell) to `end` (last), e.g. 0% at the low end up to 8% at the top. One undo step."""
    idx, vals = _check(t, idx), cells(t)
    if kind not in ("pct", "add"):
        raise ValueError(f"ramp kind {kind!r}")
    n = len(idx)
    new = {}
    for k, i in enumerate(idx):
        d = start + (end - start) * (k / (n - 1) if n > 1 else 0)
        new[i] = vals[i] * (1 + d / 100) if kind == "pct" else vals[i] + d
    _write(cal, t, new, f"ramp {start:g} to {end:g}{'%' if kind == 'pct' else ''}")


def nudge_weighted(cal: CalFile, t: Table, weights: dict[int, float], steps: int = 1,
                   percent: float | None = None) -> dict[int, float]:
    """Move the points the ECU is reading between, by how much it uses each (interpolation weights).

    With `percent`, each point changes by percent * weight. Otherwise by whole steps of the
    resolution: both neighbours when the ECU sits well between them, only the nearer one when it's
    within a third of a segment of it (a fraction of a step can't be stored). Returns the change per
    point in engineering units."""
    vals = cells(t)
    ax = t.yaxis if t.yaxis and not ramp.is_ramp(t) else None
    q = abs(ax.hi - ax.lo) / _raw_max(t) if ax else 1.0
    new = {}
    for i, w in weights.items():
        if not 0 <= i < len(vals) or w <= 0:
            continue
        if percent is not None:
            new[i] = vals[i] * (1 + percent * w / 100)
        elif w >= 1 / 3:
            new[i] = vals[i] + steps * q
    before = {i: vals[i] for i in new}
    _write(cal, t, new, "live nudge" if percent is None else f"live {percent:+g}%")
    after = cells(t)
    return {i: after[i] - before[i] for i in new}


def set_value(cal: CalFile, t: Table, idx: list[int], value: float) -> None:
    _write(cal, t, {i: value for i in _check(t, idx)}, "set")


def smooth(cal: CalFile, t: Table, idx: list[int], passes: int = 1) -> None:
    """3-point moving average over the selected cells (in index order); the
    first and last selected keep their value. On curves the neighbours are
    weighted by x: new = y/3 + 2/3 * (line between the neighbours at this x),
    which is the plain (a + b + c) / 3 when the points are evenly spaced."""
    idx, vals, x = _check(t, idx), cells(t), xs(t)
    v = {i: vals[i] for i in idx}
    for _ in range(passes):
        nv = dict(v)
        for a, b, c in zip(idx, idx[1:], idx[2:]):
            if x[b] is not None and x[c] != x[a]:
                mid = v[a] + (v[c] - v[a]) * (x[b] - x[a]) / (x[c] - x[a])
            else:
                mid = (v[a] + v[c]) / 2
            nv[b] = v[b] / 3 + mid * 2 / 3
        v = nv
    _write(cal, t, v, "smooth")


def interpolate(cal: CalFile, t: Table, idx: list[int]) -> None:
    """Straight line from the first to the last selected cell (by x on curves,
    by index otherwise); the two ends keep their value."""
    idx, vals, x = _check(t, idx), cells(t), xs(t)
    if len(idx) < 3:
        return
    a, b = idx[0], idx[-1]
    pos = (lambda i: x[i]) if x[a] is not None and x[b] != x[a] else (lambda i: i)
    _write(cal, t, {i: vals[a] + (vals[b] - vals[a]) * (pos(i) - pos(a)) / (pos(b) - pos(a)) for i in idx[1:-1]},
           "interpolate")


def reset(cal: CalFile, t: Table, idx: list[int], original: CalFile) -> None:
    """Put the selected cells back to their value in `original` (another loaded
    copy of the same tune, e.g. the file as last saved)."""
    from .transfer import compatible
    o = original.by_name.get(t.cname)
    why = "not in the original" if o is None else compatible(o, t)
    if why:
        raise ValueError(f"{t.cname}: {why}")
    ov = cells(o)
    _write(cal, t, {i: ov[i] for i in _check(t, idx)}, "reset")


def paste_special(cal: CalFile, t: Table, idx: list[int], values: list[float], mode: str) -> None:
    """Combine clipboard values with the selected cells, one value per cell in
    index order (a single value goes to every cell).

    add, subtract, replace: cell +/-/= v.  multiply_pct: cell *= 1 + v/100;
    multiply_pct_half: half that change.  average: (cell + v) / 2."""
    if mode not in PASTE_MODES:
        raise ValueError(f"unknown paste mode {mode!r}")
    idx, vals = _check(t, idx), cells(t)
    if len(values) == 1:
        values = values * len(idx)
    if len(values) != len(idx):
        raise ValueError(f"{len(values)} values for {len(idx)} selected cells")
    op = {"add": lambda c, v: c + v, "subtract": lambda c, v: c - v,
          "multiply_pct": lambda c, v: c * (1 + v / 100), "multiply_pct_half": lambda c, v: c * (1 + v / 200),
          "average": lambda c, v: (c + v) / 2, "replace": lambda c, v: v}[mode]
    _write(cal, t, {i: op(vals[i], v) for i, v in zip(idx, values)}, f"paste {mode.replace('_', ' ')}")


# ---------- clipboard ----------
@dataclass
class Clip:
    rows: list[list[float | None]]          # blank cells are None
    row_labels: list[str] = field(default_factory=list)
    col_labels: list[str] = field(default_factory=list)

    @property
    def values(self) -> list[float]:
        """Every number, row by row, blanks skipped: what paste_special takes."""
        return [v for r in self.rows for v in r if v is not None]


class NumberRefused(ValueError):
    """Text that looks like a number but can't be trusted as one (ambiguous comma, inf, nan). The message
    says why and is fit to show the user."""


_THOUSANDS = re.compile(r"^[+-]?\d{1,3}(,\d{3})+(\.\d+)?$")
_EU_THOUSANDS = re.compile(r"^[+-]?\d{1,3}(\.\d{3})+,\d+$")
_LONE_COMMA = re.compile(r"^([+-]?\d*),(\d+)$")


def parse_number(text: str) -> float:
    """A finite number from user text. `1,5` is 1.5 (a lone comma with 1-2 digits after it is a decimal
    point); `1,234,567` and `1,234.5` use the comma for thousands; `1.234,5` is European. A lone comma
    followed by three digits (`1,234`) could be 1.234 or 1234, so it is refused rather than guessed, as is
    any other comma pattern, and inf / nan / numbers too big to hold. Plain garbage raises ValueError."""
    s = text.strip()
    if "_" in s:                    # float() would read 1_0 as 10.0
        raise ValueError(f"'{text.strip()}' is not a number")
    if "," in s:
        m = _LONE_COMMA.match(s)
        if m and len(m.group(2)) <= 2:
            whole = m.group(1) + ("0" if m.group(1) in ("", "+", "-") else "")
            s = f"{whole}.{m.group(2)}"
        elif _THOUSANDS.match(s) and not (s.count(",") == 1 and "." not in s and len(s.split(",")[1]) == 3):
            s = s.replace(",", "")
        elif _EU_THOUSANDS.match(s):
            s = s.replace(".", "").replace(",", ".")
        else:
            raise NumberRefused(f"'{text.strip()}' is ambiguous: a comma could be a decimal point or a thousands "
                                "separator. Type it with a '.' for the decimal point and no thousands separators.")
    try:
        v = float(s)
    except ValueError:
        raise ValueError(f"'{text.strip()}' is not a number") from None
    if not math.isfinite(v):
        raise NumberRefused(f"'{text.strip()}' is not a finite number")
    return v


def _num(s: str) -> float | None:
    """parse_number for clipboard cells: None for text, NumberRefused for ambiguous or non-finite numbers."""
    try:
        return parse_number(s)
    except NumberRefused:
        # A cell with words in it ("Load, kPa") is a label, not a refused number. Only number-like
        # text and the inf/nan spellings are refused.
        t = s.strip()
        if re.search(r"[A-Za-z]", t) and not re.fullmatch(r"[+-]?(inf|infinity|nan)", t, re.IGNORECASE):
            return None
        raise
    except ValueError:
        return None


def parse_clipboard(text: str) -> Clip:
    """Tab/newline separated numbers. A first line that has text in it or starts
    with an empty cell is an axis header; with a header, or when any row starts
    with text, the first column is the axis / row label column."""
    lines = [ln.split("\t") for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln.strip()]
    if not lines:
        return Clip([])
    first = lines[0]
    header = not first[0].strip() or any(c.strip() and _num(c) is None for c in first)
    body = lines[1:] if header else lines
    label_col = header or any(r[0].strip() and _num(r[0]) is None for r in body)
    clip = Clip([])
    if header:
        clip.col_labels = [c.strip() for c in (first[1:] if label_col else first)]
    for r in body:
        if label_col:
            clip.row_labels.append(r[0].strip())
            r = r[1:]
        clip.rows.append([_num(c) if c.strip() else None for c in r])
    return clip


def _fmt(v: float) -> str:
    return f"{round(v, 3):g}"


def copy_text(t: Table, idx: list[int], with_axis: bool = False) -> str:
    """Clipboard text for the selected cells. 1D tables give one value per line
    (with the axis: a header line, then `x <tab> value`). The ramp grid gives
    the selection's bounding rectangle, blanks where a cell isn't selected."""
    idx, vals = _check(t, idx), cells(t)
    if ramp.is_ramp(t):
        rows = range(min(i // 4 for i in idx), max(i // 4 for i in idx) + 1)
        cols = range(min(i % 4 for i in idx), max(i % 4 for i in idx) + 1)
        sel = set(idx)
        out = [[_fmt(vals[r * 4 + c]) if r * 4 + c in sel else "" for c in cols] for r in rows]
        if with_axis:
            out = [[""] + [RAMP_COLS[c] for c in cols]] + [[ramp.cell_label(t, r)] + o for r, o in zip(rows, out)]
        return "\n".join("\t".join(o) for o in out)
    if not with_axis:
        return "\n".join(_fmt(vals[i]) for i in idx)
    xa, ya, lab = t.xaxis, t.yaxis, labels(t)
    curve = t.kind in (Kind.CURVE, Kind.WCURVE)
    head = [f"{xa.name} ({xa.unit})" if curve and xa else ("x" if curve else "#"),
            f"{ya.name} ({ya.unit})" if ya else "value"]
    return "\n".join(["\t".join(head)] + [f"{lab[i]}\t{_fmt(vals[i])}" for i in idx])
