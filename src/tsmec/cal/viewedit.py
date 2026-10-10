"""Editing a computed view: push a change made on the view back into the curves it is built from.

A view usually has more cells than its curves have points (a 15 x 22 grid from three
16-point curves), so most edits can't be hit exactly; an edit is a request, and the
result is the closest the curves can do, shown before anything changes.

How (every view, whatever its formula):

1. The unknowns are the y values of the source curves' points, in engineering units.
   x positions never move.
2. Each view cell's sensitivity to each point is measured by nudging the point one
   raw count and recomputing (a finite difference). That covers the interpolation
   weights, sums, products, min/max (only the winning table moves the cell), clamps
   and if() without any per-formula maths.
3. Least squares: the edited cells pull toward their requested values, and a damping
   term (per raw count) picks the smallest change that does it. For one cell between
   two points that splits the change by the interpolation weights, as you'd do by hand;
   for a row or a block it fits the points to the whole request. Repeated a few times
   (Gauss-Newton) for formulas that aren't sums.
4. Rounded to raw bytes, then nudged a count at a time while that gets closer, then
   recomputed: the preview shows the real result, not the solver's estimate.

Which table takes the change is a choice, not maths: +2 degrees at 3000 rpm and 6 psi
can be GOVNER at 3000 rpm (the whole column moves) or WOTMAP at 6 psi (the whole row).
`options()` solves each table on its own (and all together) and ranks them by how
close they get and how little else moves; the editor offers them in that order.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import curves
from .model import Kind
from .parser import CalFile
from .views import Evaluator, View, curve_points

DAMP = 1e-3         # per raw count squared, against 1 per (engineering unit of miss) squared
STAY = 0.02         # while rounding: per count squared away from the exact (unrounded) solution
ITERATIONS = 4
MOVED = 1e-6        # a cell moved if it changed by more than this


@dataclass
class Param:
    table: str
    index: int            # curve point
    x: float              # its x, engineering units (never changes)
    y: float              # its y now, engineering units
    raw: int
    raw_max: int
    step: float           # one raw count, in engineering units


@dataclass
class Change:
    table: str
    index: int
    x: float
    old_raw: int
    new_raw: int
    old: float
    new: float


@dataclass
class Result:
    view: View
    requested: dict[tuple[int, int], float]      # (row, col) -> what was asked for
    before: list[list[float]]
    after: list[list[float]]
    changes: list[Change]
    tables: list[str]                            # tables that were allowed to change
    notes: list[str] = field(default_factory=list)

    def achieved(self, cell) -> float:
        r, c = cell
        return self.after[r][c]

    def misses(self) -> dict[tuple[int, int], float]:
        """Edited cells that didn't land on the request: cell -> achieved minus requested."""
        return {k: self.achieved(k) - v for k, v in self.requested.items() if abs(self.achieved(k) - v) > MOVED}

    def moved(self) -> set[tuple[int, int]]:
        return {(r, c) for r, row in enumerate(self.after) for c, v in enumerate(row)
                if abs(v - self.before[r][c]) > MOVED}

    def collateral(self) -> set[tuple[int, int]]:
        """Cells that changed although they weren't edited."""
        return self.moved() - set(self.requested)


def editable_tables(cal: CalFile, view: View) -> list[str]:
    """The view's source tables whose points can move: curves (single values would shift the whole view)."""
    return [n for n in view.sources if n in cal.by_name and cal.by_name[n].kind in (Kind.CURVE, Kind.WCURVE)]


def _params(cal: CalFile, names: list[str]) -> list[Param]:
    out = []
    for n in names:
        t = cal.by_name[n]
        raw_max = 0xFFFF if t.kind == Kind.WCURVE else 0xFF
        span = (t.yaxis.hi - t.yaxis.lo) / raw_max
        for i, ((x, y), (_rx, ry)) in enumerate(zip(curve_points(t), curves.points(t))):
            out.append(Param(n, i, x, y, ry, raw_max, abs(span) or 1.0))
    return out


class _Model:
    """Evaluates the view with the curves' y values replaced by a parameter vector."""

    def __init__(self, cal: CalFile, view: View, params: list[Param]):
        self.cal, self.view, self.params = cal, view, params
        self.ev = Evaluator(cal)
        self.xs, self.ys = view.x.values, view.y.values[::-1]
        self.by_table: dict[str, list[int]] = {}
        for k, p in enumerate(params):
            self.by_table.setdefault(p.table, []).append(k)

    def _load(self, vec: list[float]):
        self.ev.invalidate()
        for name, ks in self.by_table.items():
            self.ev._curves[name] = [(self.params[k].x, vec[k]) for k in ks]

    def cells(self, vec: list[float], cells: list[tuple[int, int]]) -> list[float]:
        self._load(vec)
        return [self.ev.cell(self.view, self.xs[c], self.ys[r]) for r, c in cells]

    def grid(self, vec: list[float]) -> list[list[float]]:
        self._load(vec)
        return [[self.ev.cell(self.view, x, y) for x in self.xs] for y in self.ys]


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting (the systems here are a few dozen unknowns)."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-15:
            continue
        m[col], m[piv] = m[piv], m[col]
        for r in range(n):
            if r != col and m[r][col]:
                f = m[r][col] / m[col][col]
                m[r] = [u - f * v for u, v in zip(m[r], m[col])]
    return [m[i][n] / m[i][i] if abs(m[i][i]) > 1e-15 else 0.0 for i in range(n)]


def solve(cal: CalFile, view: View, requested: dict[tuple[int, int], float],
          tables: list[str] | None = None) -> Result:
    """Work out the curve changes that bring the `requested` cells (row, col as in Evaluator.grid,
    top row = highest y) closest to their values while moving the rest of the view least.
    Nothing in `cal` changes; `apply()` writes the result."""
    allowed = [n for n in (tables if tables is not None else editable_tables(cal, view))
               if n in editable_tables(cal, view)]
    params = _params(cal, allowed)
    model = _Model(cal, view, params)
    vec0 = [p.y for p in params]
    before = model.grid(vec0)
    rows, cols = len(before), len(before[0]) if before else 0
    notes: list[str] = []
    edited = [k for k in requested if 0 <= k[0] < rows and 0 <= k[1] < cols]
    if not params or not edited:
        notes.append("No curve in this view can change." if not params else "No cells to change.")
        return Result(view, dict(requested), before, [r[:] for r in before], [], allowed, notes)

    all_cells = [(r, c) for r in range(rows) for c in range(cols)]
    lk = getattr(cal, "locks", {})
    held = {k for k, p in enumerate(params) if p.index in lk.get(p.table, ())}   # locked points stay put
    vec = vec0[:]
    for _ in range(ITERATIONS):
        base = model.cells(vec, all_cells)
        # sensitivity of every cell to every point: one raw count up (down at the top of the range)
        cols_j: list[list[float]] = []
        for k, p in enumerate(params):
            h = p.step if vec[k] + p.step <= _eng_max(cal, p) + 1e-9 else -p.step
            v2 = vec[:]
            v2[k] += h
            cols_j.append([(a - b) / h for a, b in zip(model.cells(v2, all_cells), base)])
        # only points that can move an edited cell take part
        live = [k for k in range(len(params)) if k not in held
                and any(abs(cols_j[k][r * cols + c]) > 1e-12 for r, c in edited)]
        if not live:
            notes.append("The edited cells don't depend on the tables allowed to change (clamped, or locked).")
            break
        n = len(live)
        ata = [[0.0] * n for _ in range(n)]
        atb = [0.0] * n
        for cell in edited:
            i = cell[0] * cols + cell[1]
            resid = requested[cell] - base[i]
            row = [cols_j[k][i] for k in live]
            for a in range(n):
                if row[a]:
                    atb[a] += row[a] * resid
                    for b in range(n):
                        ata[a][b] += row[a] * row[b]
        for a, k in enumerate(live):   # damping on the total move from the start, in counts
            ata[a][a] += DAMP / (params[k].step ** 2)
            atb[a] -= DAMP * (vec[k] - vec0[k]) / (params[k].step ** 2)
        delta = _solve(ata, atb)
        moved = 0.0
        for a, k in enumerate(live):
            new = max(_eng_min(cal, params[k]), min(_eng_max(cal, params[k]), vec[k] + delta[a]))
            moved = max(moved, abs(new - vec[k]) / params[k].step)
            vec[k] = new
        if moved < 0.05:      # less than a twentieth of a count: settled
            break

    # round to bytes, then walk single counts while that brings the edited cells closer
    final = vec0[:]
    for k, p in enumerate(params):
        t = cal.by_name[p.table]
        final[k] = t.yaxis.to_eng(t.yaxis.to_raw(vec[k], p.raw_max), p.raw_max)
    final = _refine(cal, model, params, vec, final, edited, requested, held=held)
    changes = []
    for k, p in enumerate(params):
        t = cal.by_name[p.table]
        raw = t.yaxis.to_raw(final[k], p.raw_max)
        if raw != p.raw:
            changes.append(Change(p.table, p.index, p.x, p.raw, raw, p.y, final[k]))
        if vec[k] in (_eng_min(cal, p), _eng_max(cal, p)) and raw != p.raw:
            notes.append(f"{p.table} point {p.index + 1} hit the end of its range")
    after = model.grid(final)
    return Result(view, {k: requested[k] for k in edited}, before, after, changes, allowed, notes)


def _cost(model: _Model, params, exact, vec, edited, requested) -> float:
    got = model.cells(vec, edited)
    miss = sum((g - requested[c]) ** 2 for g, c in zip(got, edited)) / len(edited)
    return miss + STAY * sum(((v - e) / p.step) ** 2 for v, e, p in zip(vec, exact, params))


def _refine(cal, model: _Model, params, exact, vec, edited, requested, passes: int = 30,
            held: set[int] = frozenset()) -> list[float]:
    """Greedy whole-count search around the rounded solution (rounding can undo a small edit),
    kept near the exact solution so it doesn't trade one point against another to win a few hundredths."""
    now = model.cells(vec, edited)
    near = [k for k, p in enumerate(params) if k not in held and (
            any(abs(a - b) > 1e-12 for a, b in zip(model.cells(_bump(vec, k, p.step), edited), now))
            or any(abs(a - b) > 1e-12 for a, b in zip(model.cells(_bump(vec, k, -p.step), edited), now)))]
    best = _cost(model, params, exact, vec, edited, requested)
    for _ in range(passes):
        trial = None
        for k in near:
            for sgn in (1, -1):
                v2 = _bump(vec, k, sgn * params[k].step)
                if not _eng_min(cal, params[k]) - 1e-9 <= v2[k] <= _eng_max(cal, params[k]) + 1e-9:
                    continue
                c = _cost(model, params, exact, v2, edited, requested)
                if c < best - 1e-12 and (trial is None or c < trial[0]):
                    trial = (c, v2)
        if trial is None:
            break
        best, vec = trial
    return vec


def _bump(vec, k, h):
    v2 = vec[:]
    v2[k] += h
    return v2


@dataclass
class Option:
    label: str
    tables: list[str]
    result: Result

    @property
    def miss(self) -> float:
        m = self.result.misses()
        return max((abs(v) for v in m.values()), default=0.0)

    @property
    def score(self) -> float:
        """Lower is better: the worst miss as a share of the biggest requested change, plus the share
        of the view that moves without being asked."""
        r = self.result
        asked = max((abs(v - r.before[k[0]][k[1]]) for k, v in r.requested.items()), default=0.0) or 1.0
        cells = sum(len(row) for row in r.before) or 1
        return 2 * self.miss / asked + len(r.collateral()) / cells


def options(cal: CalFile, view: View, requested: dict[tuple[int, int], float]) -> list[Option]:
    """Each source curve on its own, then all together, best first (see Option.score)."""
    out = []
    tables = editable_tables(cal, view)
    for n in tables:
        r = solve(cal, view, requested, [n])
        if r.changes:
            out.append(Option(f"Change {n}", [n], r))
    if len(out) > 1:
        r = solve(cal, view, requested, tables)
        if r.changes:
            out.append(Option("Change all of them together", tables, r))
    out.sort(key=lambda o: (round(o.score, 3), len(o.result.changes)))
    return out


def _eng_min(cal, p: Param) -> float:
    a = cal.by_name[p.table].yaxis
    return min(a.lo, a.hi)


def _eng_max(cal, p: Param) -> float:
    a = cal.by_name[p.table].yaxis
    return max(a.lo, a.hi)


def requests_from_op(before: list[list[float]], cells: list[tuple[int, int]], op: tuple[str, float]) -> dict:
    """Turn cell maths (tabletools.parse_op: set, add, mul, pct) on selected cells into requested values."""
    kind, v = op
    out = {}
    for r, c in cells:
        cur = before[r][c]
        out[(r, c)] = {"set": v, "add": cur + v, "mul": cur * v, "pct": cur * (1 + v / 100)}[kind]
    return out


def apply(cal: CalFile, result: Result) -> None:
    """Write the result's curve changes as one undo step (slopes are rewritten with the points)."""
    if not result.changes:
        return
    convs = {}
    for ch in result.changes:   # each table's slope convention, before any of its points move
        t = cal.by_name[ch.table]
        if ch.table not in convs and curves.has_slope(t):
            convs[ch.table] = curves.convention(t)
    with cal.edit(f"Edit view {result.view.name}"):
        for ch in result.changes:
            curves._set_point_y(cal, cal.by_name[ch.table], ch.index, ch.new_raw, convs.get(ch.table))
