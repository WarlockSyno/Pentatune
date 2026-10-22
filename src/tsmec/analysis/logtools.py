"""Log tools: markers, overlaying two logs, and stats over a time range.

Markers. A log's markers live in a sidecar file next to it, `<log>.marks.json`:

    {"format": "tsmec-marks/1", "marks": [{"t": 12.3, "text": "2nd gear pull"}, ...]}

so the CSV itself (logger.logfile, `tsmec-log/1`) is never rewritten and every
reader of it keeps working. A log may also carry an optional `MARK` column
(0 = none, n = marker n pressed at that sample, e.g. from a button while
recording); read_markers turns each sample where MARK changes to a non-zero
value into a marker "Marker n". When both name the same time, the sidecar's
text wins. Times are seconds from the log's t column.

API:
    marks_path(log_path) -> Path
    read_markers(path) -> list[(t, text)]          sidecar + MARK column, sorted by t
    write_markers(path, marks)                     replaces the sidecar
    add_marker(target, t, text="") -> list         target: a log path (sidecar updated)
                                                   or a list of (t, text) kept in memory
    align(a_times, b_rows, b_times, channel, offset_s=0.0) -> list[float]
        b's channel resampled at a's times, b shifted later by offset_s (NaN off the ends)
    auto_offset(a_rows, a_times, b_rows, b_times, channel="RPM", max_offset_s=20.0, step_s=None)
        -> offset_s for align, by best normalised cross-correlation of the channel
    stats(rows, times, t0, t1, channels) -> {channel: Stats(min, max, avg, count)}
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from ..fsutil import atomic_write
from . import filters

NAN = float("nan")
MARK = "MARK"


# ---------- markers ----------
def marks_path(log_path: str | Path) -> Path:
    p = Path(log_path)
    return p.with_name(p.name + ".marks.json")


def _sidecar(path: str | Path) -> list[tuple[float, str]]:
    p = marks_path(path)
    if not p.exists():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    return [(float(m["t"]), str(m.get("text", ""))) for m in data.get("marks", [])]


def _mark_column(path: str | Path) -> list[tuple[float, str]]:
    from .report import load_log
    try:
        _, rows = load_log(path)
    except (OSError, ValueError):
        return []
    out, prev = [], 0.0
    for r in rows:
        m = r.get(MARK, 0.0)
        if m and m != prev and "t" in r:
            out.append((r["t"], f"Marker {m:g}"))
        prev = m
    return out


def read_markers(path: str | Path) -> list[tuple[float, str]]:
    side = _sidecar(path)
    have = {round(t, 3) for t, _ in side}
    col = [m for m in _mark_column(path) if round(m[0], 3) not in have] if Path(path).exists() else []
    return sorted(side + col, key=lambda m: m[0])


def write_markers(path: str | Path, marks: list[tuple[float, str]]) -> None:
    data = {"format": "tsmec-marks/1",
            "marks": [{"t": round(t, 3), "text": text} for t, text in sorted(marks, key=lambda m: m[0])]}
    atomic_write(marks_path(path), json.dumps(data, indent=1) + "\n")


def add_marker(target, t: float, text: str = "") -> list[tuple[float, str]]:
    """Add a marker to a log's sidecar (target is a path) or to a list (in place).
    Returns the markers, sorted. An empty text becomes "Marker n"."""
    marks = target if isinstance(target, list) else _sidecar(target)
    marks.append((float(t), text or f"Marker {len(marks) + 1}"))
    marks.sort(key=lambda m: m[0])
    if not isinstance(target, list):
        write_markers(target, marks)
    return marks


# ---------- overlay ----------
def _series(rows: list[dict], times: list[float], channel: str) -> tuple[list[float], list[float]]:
    """(times, values) of the samples that have `channel`."""
    keys = filters.key_map(rows)
    k = keys.get(filters.canonical(channel).lower()) or keys.get(channel.lower())
    if not k:
        raise filters.FilterError(f"unknown channel: {channel}")
    pts = [(t, r[k]) for t, r in zip(times, rows) if k in r]
    return [p[0] for p in pts], [p[1] for p in pts]


def align(a_times: list[float], b_rows: list[dict], b_times: list[float], channel: str,
          offset_s: float = 0.0) -> list[float]:
    """b's `channel` at each of a's times, with b moved later by offset_s
    (a sample b logged at tb lines up with a's tb + offset_s)."""
    bt, bv = _series(b_rows, b_times, channel)
    return [filters.value_at(bt, bv, t - offset_s) for t in a_times]


def _grid(ts: list[float], vs: list[float], t0: float, step: float) -> list[float]:
    """vs resampled at t0, t0 + step, ... up to the last sample."""
    n = int((ts[-1] - t0) / step + 1e-9) + 1
    return [filters.value_at(ts, vs, t0 + i * step) for i in range(n)]


def auto_offset(a_rows: list[dict], a_times: list[float], b_rows: list[dict], b_times: list[float],
                channel: str = "RPM", max_offset_s: float = 20.0, step_s: float | None = None,
                min_overlap_s: float = 2.0) -> float:
    """The offset_s (within +-max_offset_s) that best lines b up with a on `channel`:
    the peak of the normalised cross-correlation on a common grid (a's median
    sample interval unless step_s is given), refined between grid steps."""
    at, av = _series(a_rows, a_times, channel)
    bt, bv = _series(b_rows, b_times, channel)
    if len(at) < 2 or len(bt) < 2:
        raise ValueError("both logs need at least two samples of " + channel)
    if step_s is None:
        dts = sorted(t1 - t0 for t0, t1 in zip(at, at[1:]) if t1 > t0)
        step_s = max(dts[len(dts) // 2] if dts else 0.1, 0.01)
    # b is resampled on a's grid (b-clock time at0 + (s0 + j) * step), so moving
    # it by m steps puts gb[j] at a-grid index s0 + j + m and offset = m * step
    s0 = math.ceil((bt[0] - at[0]) / step_s - 1e-9)
    ga, gb = _grid(at, av, at[0], step_s), _grid(bt, bv, at[0] + s0 * step_s, step_s)
    lim, need = int(max_offset_s / step_s), max(3, int(min_overlap_s / step_s))
    score: dict[int, float] = {}
    for m in range(-lim, lim + 1):
        shift = s0 + m
        lo, hi = max(0, shift), min(len(ga), len(gb) + shift)
        if hi - lo < need:
            continue
        r = _corr(ga[lo:hi], gb[lo - shift:hi - shift])
        if r is not None:
            score[m] = r
    if not score:
        raise ValueError("the logs don't overlap enough at any offset in range")
    m = max(score, key=score.get)
    frac = 0.0
    if m - 1 in score and m + 1 in score:   # parabola through the peak and its neighbours
        r0, r1, r2 = score[m - 1], score[m], score[m + 1]
        den = r0 - 2 * r1 + r2
        frac = max(-0.5, min(0.5, 0.5 * (r0 - r2) / den)) if den < 0 else 0.0
    return (m + frac) * step_s


def _corr(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None


# ---------- range stats ----------
@dataclass
class Stats:
    min: float | None
    max: float | None
    avg: float | None
    count: int


def stats(rows: list[dict], times: list[float], t0: float, t1: float, channels: list[str]) -> dict[str, Stats]:
    """min / max / mean / sample count of each channel for t0 <= t <= t1."""
    if t0 > t1:
        t0, t1 = t1, t0
    out = {}
    for ch in channels:
        ts, vs = _series(rows, times, ch)
        vals = [v for t, v in zip(ts, vs) if t0 <= t <= t1 and not math.isnan(v)]
        out[ch] = Stats(min(vals), max(vals), sum(vals) / len(vals), len(vals)) if vals else Stats(None, None, None, 0)
    return out
