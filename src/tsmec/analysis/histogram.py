"""Histograms ("logged data tables") over a log, as in HP Tuners' Scanner.

Each sample goes to the cell of the NEAREST breakpoint on each axis (values
past either end land in the end cells), which is how HP Tuners bins and what
lines a histogram up with a table whose cells sit on those breakpoints. 1D
when y_channel is None (one row of cells, one per x breakpoint).

    h = Histogram("MAP", axis_from_table(cal, "MAPTBL"), value_channel="AFRatio")
    h.fill(rows, mask=compile_filter(WARM_ENGINE).mask(rows))
    h.cells[0][i]    value of cell i (None: fewer than min_hits samples)
    h.hits[0][i]     samples in that cell

API:
    Histogram(x_channel, x_breaks, y_channel=None, y_breaks=None, value_channel="",
              mode="avg" | "min" | "max" | "last" | "count", min_hits=1)
    Histogram.fill(rows, mask=None)        adds samples (call again to add another log)
    Histogram.cells / .hits                grid[y][x]
    Histogram.copy_text(with_axis=True, values=None, blank="")
        tab-separated text for cal.tabletools.parse_clipboard / paste_special; a
        1D histogram without axis is one number per line, in point order
    axis_from_table(cal, table, offset=None) -> breakpoints at a curve's points
    correction_pct(hist, target_fn) -> grid of % fuel change per cell

Channel names follow filters (any case, report.ALIASES). A 1D histogram of
measured AFR against a fuel table's MAP points, run through correction_pct and
copy_text(with_axis=False, blank="0"), is a column for Paste Special
"multiply %" on that table: blank cells paste as 0 % (no change), since
paste_special needs one value per selected cell.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import filters

MODES = ("avg", "min", "max", "last", "count")
ATMOSPHERIC = 14.7


def nearest(breaks: list[float], v: float) -> int:
    """Index of the breakpoint nearest v (the lower one on a tie)."""
    best, dist = 0, abs(v - breaks[0])
    for i, b in enumerate(breaks[1:], 1):
        d = abs(v - b)
        if d < dist:
            best, dist = i, d
    return best


@dataclass
class Histogram:
    x_channel: str
    x_breaks: list[float]
    y_channel: str | None = None
    y_breaks: list[float] | None = None
    value_channel: str = ""
    mode: str = "avg"
    min_hits: int = 1
    hits: list[list[int]] = field(init=False)
    _acc: list[list[float | None]] = field(init=False, repr=False)

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f"unknown histogram mode {self.mode!r}; use one of {', '.join(MODES)}")
        if not self.x_breaks:
            raise ValueError("no x breakpoints")
        if (self.y_channel is None) != (not self.y_breaks):
            raise ValueError("a 2D histogram needs both y_channel and y_breaks")
        if self.mode != "count" and not self.value_channel:
            raise ValueError("value_channel is needed unless mode is 'count'")
        ny = len(self.y_breaks) if self.y_channel else 1
        self.hits = [[0] * len(self.x_breaks) for _ in range(ny)]
        self._acc = [[None] * len(self.x_breaks) for _ in range(ny)]

    def fill(self, rows: list[dict], mask: list[bool] | None = None) -> None:
        keys = filters.key_map(rows)
        names = [self.x_channel] + ([self.y_channel] if self.y_channel else []) + \
                ([self.value_channel] if self.mode != "count" else [])
        cols = []
        for n in names:
            k = keys.get(filters.canonical(n).lower()) or keys.get(n.lower())
            if not k:
                raise filters.FilterError(f"unknown channel: {n}")
            cols.append(k)
        kx, ky = cols[0], cols[1] if self.y_channel else None
        kv = cols[-1] if self.mode != "count" else None
        for i, r in enumerate(rows):
            if mask is not None and not mask[i]:
                continue
            if kx not in r or (ky and ky not in r) or (kv and kv not in r):
                continue
            xi = nearest(self.x_breaks, r[kx])
            yi = nearest(self.y_breaks, r[ky]) if ky else 0
            self._add(yi, xi, r[kv] if kv else 0.0)

    def _add(self, yi: int, xi: int, v: float) -> None:
        n = self.hits[yi][xi] = self.hits[yi][xi] + 1
        a = self._acc[yi][xi]
        if self.mode == "avg":
            v = v if a is None else a + (v - a) / n
        elif self.mode == "min" and a is not None:
            v = min(a, v)
        elif self.mode == "max" and a is not None:
            v = max(a, v)
        self._acc[yi][xi] = v

    @property
    def cells(self) -> list[list[float | None]]:
        out = []
        for hrow, arow in zip(self.hits, self._acc):
            out.append([(float(h) if self.mode == "count" else a) if h >= self.min_hits and h else None
                        for h, a in zip(hrow, arow)])
        return out

    def copy_text(self, with_axis: bool = True, values: list[list[float | None]] | None = None,
                  blank: str = "") -> str:
        """Tab-separated cells (or `values`, a grid of the same shape). With axis:
        a header line of x breakpoints and, for 2D, a first column of y."""
        grid = values if values is not None else self.cells

        def f(v):
            return blank if v is None else f"{v:.6g}"
        lines = []
        if not self.y_channel:
            vals = grid[0]
            if with_axis:   # header with text so parse_clipboard sees an axis column
                lines.append(f"{self.x_channel}\t{self.value_channel or 'count'}")
                lines += [f"{x:g}\t{f(v)}" for x, v in zip(self.x_breaks, vals)]
            else:
                lines += [f(v) for v in vals]
            return "\n".join(lines)
        if with_axis:
            lines.append("\t" + "\t".join(f"{x:g}" for x in self.x_breaks))
        for y, row in zip(self.y_breaks, grid):
            cells = "\t".join(f(v) for v in row)
            lines.append(f"{y:g}\t{cells}" if with_axis else cells)
        return "\n".join(lines)


def axis_from_table(cal, table, offset: float | None = None) -> list[float]:
    """A curve's x axis points in engineering units, in point order (the order
    tabletools indexes cells in). `table` is a Table or its short name.

    offset is added to every point. None means: for a MAP axis in gauge psi
    (axis starts below zero, like the fuel tables' -14.7 .. 29.4) add 14.7 so
    the points are absolute psi, as the logged MAP channel is."""
    from ..cal import curves
    from ..cal.model import Kind
    t = cal.by_name[table] if isinstance(table, str) else table
    if t.kind not in (Kind.CURVE, Kind.WCURVE) or not t.xaxis:
        raise ValueError(f"{t.cname} is not a curve with an x axis")
    if offset is None:
        offset = ATMOSPHERIC if t.xaxis.name.upper() == "MAP" and t.xaxis.lo < 0 else 0.0
    return [t.xaxis.to_eng(x) + offset for x, _ in curves.points(t)]


def correction_pct(hist: Histogram, target_fn) -> list[list[float | None]]:
    """% fuel change per cell from a histogram of measured AFR: measured / target - 1.
    target_fn(x) for 1D, target_fn(x, y) for 2D, x and y the cell's breakpoints.
    Lean (measured above target) gives a positive %, i.e. add fuel."""
    out = []
    ys = hist.y_breaks if hist.y_channel else [None]
    for y, row in zip(ys, hist.cells):
        line = []
        for x, afr in zip(hist.x_breaks, row):
            tgt = target_fn(x) if y is None else target_fn(x, y)
            line.append(None if afr is None or not tgt else (afr / tgt - 1) * 100)
        out.append(line)
    return out
