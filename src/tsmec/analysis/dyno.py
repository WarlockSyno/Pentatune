"""Virtual dyno: wheel horsepower from how fast the car speeds up.

Power at the wheels = (mass x acceleration + aero drag + rolling drag) x speed,
from the logged vehicle speed (VEHSPD, mph). It only means something for a
pull in one gear on flat road, so `pulls` finds stretches at full throttle
where speed keeps rising, and `run` smooths speed before differentiating
(raw speed steps make acceleration noisy). Torque comes from power and rpm.

It is an estimate: weight, drag area and rolling resistance are your inputs,
and the ECU's speed signal is coarse. Use it to compare runs on the same road,
not as a dyno sheet.
"""
from __future__ import annotations

from dataclasses import dataclass

G = 9.81
RHO = 1.2           # air density, kg/m3
MPH = 0.44704       # m/s
LB = 0.453592       # kg
HP = 745.7          # W


@dataclass
class Car:
    weight_lb: float = 3000.0     # with driver
    cda: float = 0.65             # drag coefficient x frontal area, m2
    crr: float = 0.015            # rolling resistance


@dataclass
class DynoPoint:
    t: float
    rpm: float
    mph: float
    hp: float
    tq: float


def pulls(rows: list[dict], times: list[float] | None = None, wot_tps: float = 4.0,
          min_len: int = 10) -> list[tuple[int, int]]:
    """(start, end) index ranges at full throttle with speed and rpm present."""
    out, start = [], None
    for i, r in enumerate(rows + [{}]):
        ok = r.get("TPSV", 0) >= wot_tps and "VEHSPD" in r and "RPM" in r
        if ok and start is None:
            start = i
        elif not ok and start is not None:
            if i - start >= min_len:
                out.append((start, i))
            start = None
    return out


def _smooth(v: list[float], n: int) -> list[float]:
    if n <= 1:
        return list(v)
    out = []
    for i in range(len(v)):
        h = min(n // 2, i, len(v) - 1 - i)    # centred, so a steady climb isn't bent at the ends
        out.append(sum(v[i - h:i + h + 1]) / (2 * h + 1))
    return out


def run(rows: list[dict], times: list[float], car: Car | None = None, smooth: int = 7) -> list[DynoPoint]:
    """Power and torque along one pull (rows and their times in seconds)."""
    car = car or Car()
    if len(rows) < max(3, smooth + 1):
        return []
    m = car.weight_lb * LB
    v = _smooth([r["VEHSPD"] * MPH for r in rows], smooth)
    out = []
    edge = max(1, smooth // 2)     # the ends are barely smoothed: leave them out
    for i in range(edge, len(rows) - edge):
        dt = times[i + 1] - times[i - 1]
        if dt <= 0:
            continue
        a = (v[i + 1] - v[i - 1]) / dt
        f = m * a + 0.5 * RHO * car.cda * v[i] ** 2 + car.crr * m * G
        hp = max(0.0, f * v[i] / HP)
        rpm = rows[i]["RPM"]
        tq = hp * 5252 / rpm if rpm > 0 else 0.0
        out.append(DynoPoint(times[i], rpm, v[i] / MPH, hp, tq))
    return out


def peak(points: list[DynoPoint]) -> tuple[DynoPoint | None, DynoPoint | None]:
    """(peak power point, peak torque point)."""
    if not points:
        return None, None
    return max(points, key=lambda p: p.hp), max(points, key=lambda p: p.tq)


def peak_duty(rows: list[dict], injections_per_cycle: int = 2) -> tuple[float, float] | None:
    """(highest injector duty %, rpm there) in a log."""
    from ..logger.watchdog import injector_duty
    best = None
    for r in rows:
        d = injector_duty(r, injections_per_cycle)
        if d is not None and (best is None or d > best[0]):
            best = (d, r.get("RPM", 0.0))
    return best
