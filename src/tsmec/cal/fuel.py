"""Fuel by target AFR, the way MPTune's fuel calculator stores it.

The calibration keeps three target-AFR lists in its header, 61 values each
(split over two tag lines, 31 + 30):

    ;mpfuelnone1/2   closed throttle   -> MAPIDL
    ;mpfuelpart1/2   part throttle     -> MAPTBL
    ;mpfuelfull1/2   full throttle     -> WOTTBL

Entry k is the target at k psi absolute MAP (0 to 60 psi), confirmed from MP
Tuner's calcPW in the decompile.

`delivered()` runs MPTune's own engine model the other way round: from each
point's pulsewidth (raw word x 4 = microseconds) and the `;mpfuelparms` /
`;mpinjsize` header it gives the AFR the table actually delivers, so you can
see where a hand-tuned table has drifted from its targets.

Changing a target scales pulsewidth by old AFR / new AFR at each point's MAP.
That needs no engine model and is exact for a fixed air mass, so it holds
whatever MPTune's own formula is. Suggestions from a log work the same way:
measured AFR / target AFR at each point.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from . import curves
from .model import Table
from .parser import CalFile

TABLES = {"none": "MAPIDL", "part": "MAPTBL", "full": "WOTTBL"}
LABELS = {"none": "Closed throttle", "part": "Part throttle", "full": "Full throttle"}
BINS = 61
ATMOSPHERIC = 14.7


def targets(cal: CalFile, which: str) -> list[float]:
    vals = []
    for half in ("1", "2"):
        raw = cal.header.get(f"mpfuel{which}{half}", "")
        vals += [float(v) for v in raw.split(",") if v.strip()]
    if len(vals) != BINS:
        raise ValueError(f"target AFR list for {which} throttle has {len(vals)} values, expected {BINS}")
    return vals


def afr_at(tgt: list[float], psi_abs: float) -> float:
    if psi_abs <= 0:
        return tgt[0]
    if psi_abs >= BINS - 1:
        return tgt[-1]
    i = int(psi_abs)
    f = psi_abs - i
    return tgt[i] + (tgt[i + 1] - tgt[i]) * f


def point_map_abs(t: Table, x: int) -> float:
    """Absolute MAP (psi) of a fuel-table point; the x axis is gauge psi."""
    return t.xaxis.to_eng(x) + ATMOSPHERIC


PW_FACTOR = 4  # T-SMEC fuel words are pulsewidth / 4 microseconds (MPTune FuelFactor, codebase 11)


@dataclass
class Engine:
    """MPTune's fuel model inputs, from `;mpfuelparms` and `;mpinjsize`."""
    iat_c: float
    fuel_psi: float
    inj_bar: float
    fsg: float
    displ_l: float
    inj_lb: float

    @classmethod
    def from_cal(cls, cal: CalFile) -> "Engine":
        parms = cal.header.get("mpfuelparms", "")
        inj = cal.header.get("mpinjsize", "")
        f = [v.strip() for v in parms.split(",")]
        if len(f) < 6 or not inj.strip():
            raise ValueError("this calibration has no ;mpfuelparms / ;mpinjsize header")
        sg = "".join(ch for ch in f[4].split("_")[0] if ch in "0123456789.")
        return cls(float(f[1]), float(f[2]), float(f[3]), float(sg), float(f[5]), float(inj))

    @property
    def flow_cc(self) -> float:
        """Injector flow (cc/min) at the set fuel pressure."""
        return self.inj_lb * 10.5 * math.sqrt(self.fuel_psi / (self.inj_bar * 14.5))

    def air_kg(self, psi_abs: float) -> float:
        return psi_abs * 6894.7573 / (287.05 * (273.15 + self.iat_c)) * (self.displ_l / 4000)

    def afr(self, psi_abs: float, pw_us: float) -> float:
        fuel_kg = pw_us * self.flow_cc / 6e7 * (self.fsg * 999 / 1e6)
        return self.air_kg(psi_abs) / fuel_kg if fuel_kg > 0 else float("inf")

    def pw_us(self, psi_abs: float, afr: float) -> float:
        return self.air_kg(psi_abs) / afr / self.flow_cc / (self.fsg * 999) * 6e7 * 1e6


@dataclass
class Delivered:
    point: int
    map_abs: float
    pw_us: float
    afr: float
    target: float


def delivered(cal: CalFile, which: str) -> list[Delivered]:
    """AFR each fuel point delivers by MPTune's model, next to its target."""
    eng = Engine.from_cal(cal)
    t = cal.by_name[TABLES[which]]
    tgt = targets(cal, which)
    out = []
    for i, (x, y) in enumerate(curves.points(t)):
        m = point_map_abs(t, x)
        pw = y * PW_FACTOR
        out.append(Delivered(i, m, pw, eng.afr(m, pw), afr_at(tgt, m)))
    return out


def _pw_at(pts: list[tuple[float, float]], map_abs: float) -> float:
    """Pulsewidth (us) linearly interpolated between a fuel table's points at a live
    absolute MAP — the per-point analogue of `afr_at` for targets."""
    if map_abs <= pts[0][0]:
        return pts[0][1]
    if map_abs >= pts[-1][0]:
        return pts[-1][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= map_abs <= x1 and x1 > x0:
            return y0 + (y1 - y0) * (map_abs - x0) / (x1 - x0)
    return pts[-1][1]


def model_afr(cal: CalFile, map_abs: float, tps: float | None,
              idle_tps: float = 0.9, wot_tps: float = 4.0) -> float | None:
    """AFR the tune's fuel tables deliver at a live point (absolute MAP psi, TPS volts),
    by the same MPTune model `delivered()` reports per table point: the table is picked
    by throttle position like `suggest()` does, and the pulsewidth is interpolated
    between the table's points at the live MAP (the model is per-cycle, so it needs no
    RPM). This is a computed value from the tune — never a measurement.

    Returns None when the throttle mode can't be told (`tps` is None). Raises
    ValueError on a calibration without the ;mpfuelparms header, the named table or
    any points in it.
    """
    which = _mode({"TPSV": tps}, idle_tps, wot_tps) if tps is not None else None
    if which is None:
        return None
    t = cal.by_name.get(TABLES[which])
    if t is None:
        raise ValueError(f"this calibration has no {TABLES[which]} table")
    pts = [(point_map_abs(t, x), y * PW_FACTOR) for x, y in curves.points(t)]
    if not pts:
        raise ValueError(f"the {TABLES[which]} table has no points")
    return Engine.from_cal(cal).afr(map_abs, _pw_at(pts, map_abs))


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _write_targets(cal: CalFile, which: str, tgt: list[float]) -> None:
    cal.set_tag(None, f"mpfuel{which}1", ",".join(_fmt(v) for v in tgt[:31]))
    cal.set_tag(None, f"mpfuel{which}2", ",".join(_fmt(v) for v in tgt[31:]))


def _scale_points(cal: CalFile, t: Table, factors: list[float]) -> None:
    pts = curves.points(t)
    for i, ((_x, y), k) in enumerate(zip(pts, factors)):
        if abs(k - 1) > 1e-9:
            curves._set_point_y(cal, t, i, max(0, min(0xFFFF, round(y * k))))


def set_targets(cal: CalFile, which: str, new: list[float]) -> list[tuple[float, float, float]]:
    """Retarget one fuel table. Returns (MAP abs, old PW, new PW) per point."""
    if len(new) != BINS or any(v <= 0 for v in new):
        raise ValueError("need 61 positive AFR targets")
    t = cal.by_name[TABLES[which]]
    old = targets(cal, which)
    before = curves.points(t)
    factors = [afr_at(old, point_map_abs(t, x)) / afr_at(new, point_map_abs(t, x)) for x, _ in before]
    with cal.edit(f"{LABELS[which]} AFR targets"):
        _scale_points(cal, t, factors)
        _write_targets(cal, which, new)
    after = curves.points(t)
    return [(point_map_abs(t, x), y0, y1) for (x, y0), (_x, y1) in zip(before, after)]


@dataclass
class Suggestion:
    point: int
    map_abs: float
    samples: int
    measured: float
    target: float

    @property
    def factor(self) -> float:
        return self.measured / self.target


def _mode(r: dict, idle_tps: float, wot_tps: float) -> str | None:
    tps = r.get("TPSV")
    if tps is None:
        return None
    return "none" if tps < idle_tps else "full" if tps >= wot_tps else "part"


def suggest(cal: CalFile, which: str, rows: list[dict], min_samples: int = 10,
            idle_tps: float = 0.9, wot_tps: float = 4.0, map_is_absolute: bool = True) -> list[Suggestion]:
    """Per-point fuel corrections from logged AFR. Needs RPM-independent rows with MAP, AFRatio, TPSV."""
    t = cal.by_name[TABLES[which]]
    tgt = targets(cal, which)
    xs = [point_map_abs(t, x) for x, _ in curves.points(t)]
    edges = [(xs[i - 1] + xs[i]) / 2 if i else -1e9 for i in range(len(xs))] + [1e9]
    acc: list[list[float]] = [[] for _ in xs]
    for r in rows:
        if "MAP" not in r or r.get("WBAFR", r.get("AFRatio")) is None or _mode(r, idle_tps, wot_tps) != which:
            continue
        m = r["MAP"] if map_is_absolute else r["MAP"] + r.get("BARO", ATMOSPHERIC)
        for i in range(len(xs)):
            if edges[i] <= m < edges[i + 1]:
                acc[i].append(r.get("WBAFR", r.get("AFRatio")))
                break
    out = []
    for i, vals in enumerate(acc):
        if len(vals) >= min_samples:
            out.append(Suggestion(i, xs[i], len(vals), sum(vals) / len(vals), afr_at(tgt, xs[i])))
    return out


def apply_suggestions(cal: CalFile, which: str, sugg: list[Suggestion], limit: float = 0.15) -> None:
    """Apply corrections, each capped at +/- `limit` (15% by default) per pass."""
    t = cal.by_name[TABLES[which]]
    factors = [1.0] * len(curves.points(t))
    for s in sugg:
        factors[s.point] = max(1 - limit, min(1 + limit, s.factor))
    with cal.edit(f"{LABELS[which]} fuel from log"):
        _scale_points(cal, t, factors)
