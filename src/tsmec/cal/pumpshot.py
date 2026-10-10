"""Accel enrichment ("pump shot") calculator.

Formulas from the SMEC tuning FAQ (fast_archive/lm-smec-sbecd-tuning-faq.txt,
"How do I adjust the Pump Shot?"), checked against CalculatePartThrottleTransientFuel_MM
in T-SMEC_v19.asm (lines 6330-6500). Where they differ the ASM wins:

    MAP part (6338-6366):  dMAP = MapValue - AverageMAPValue          (raw MAP counts)
                           e    = dMAP - MAPTRG; none if negative
                           e    = min(e, MAPMAX)
                           shot = AESLOP(coolant) * e                 (8 x 8 bit multiply)
    TPS part (6420-6443):  same with TpsVolts - AverageTPSVolts, POSTRG, THRMAX, POSSLP(coolant)
    total                = MAP part + TPS part -> Pulsewidth_PartThrottleEnrichment (PTPW),
                           added to the pulsewidth after the fuel modifiers (6825)

* The FAQ multiplies by DeltaMAP itself; the ASM multiplies by the excess over the
  trigger (`suba MAPTRG`, 6356).
* AETIME / THRTCN are the averages' filter gains: each update moves the average
  AETIME/256 of the way to the current value (ProcessMapOrTpsBlockData, 9152-9170,
  run on each distributor rising edge, 6747-6758). A larger value makes the average
  catch up faster and the shot shorter: the FAQ says the opposite.
* With CONFIG TransFuelTPS set and the throttle closed, the MAP part is skipped (6347-6350).

Units (inferred): PTPW is added to the pulsewidth in the same units as the fuel
table words, which MP Tuner scales at 4 us per count (fuel.PW_FACTOR). MAP counts
use MAPTRG's own axis; TPS counts are 5 V / 255 (TpsVolts).

    calc(cal, dmap_psi=0, dtps_v=0, coolant=195, map_psi=0, off_idle=True) -> Result
    decay(cal, dmap_psi=0, dtps_v=0, coolant=195, events=16)               -> list[float] us per update
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import curves
from .fuel import PW_FACTOR
from .parser import CalFile
from .timing import lookup

TPS_V_PER_COUNT = 5 / 255


@dataclass
class Part:
    kind: str            # "MAP" or "TPS"
    delta_raw: int
    trigger_raw: int
    max_raw: int
    used_raw: int        # excess over trigger, capped
    slope_raw: int       # AESLOP / POSSLP at this coolant
    raw: int             # slope x used
    us: float


@dataclass
class Result:
    map: Part
    tps: Part
    raw: int
    us: float
    base_us: float       # MAPTBL pulsewidth at map_psi, before the fuel modifiers
    percent: float
    explain: dict[str, str] = field(default_factory=dict)


def _map_per_count(cal: CalFile) -> float:
    ax = cal.by_name["MAPTRG"].yaxis
    return (ax.hi - ax.lo) / 255


def _part(cal: CalFile, kind: str, delta_raw: int, coolant: float) -> Part:
    trig, cap, slope = ("MAPTRG", "MAPMAX", "AESLOP") if kind == "MAP" else ("POSTRG", "THRMAX", "POSSLP")
    t_raw, m_raw = cal.raw(trig), cal.raw(cap)
    st = cal.by_name[slope]
    s_raw = lookup(st, st.xaxis.to_raw(coolant))
    delta_raw = max(0, min(255, delta_raw))
    used = min(delta_raw - t_raw, m_raw) if delta_raw >= t_raw else 0
    raw = s_raw * used
    return Part(kind, delta_raw, t_raw, m_raw, used, s_raw, raw, raw * PW_FACTOR)


def base_pw_us(cal: CalFile, map_psi: float, table: str = "MAPTBL") -> float:
    """Part-throttle fuel table pulsewidth at a gauge MAP, interpolated."""
    t = cal.by_name[table]
    x = t.xaxis.to_raw(map_psi) if t.xaxis else 0
    pts = curves.points(t)
    if x <= pts[0][0]:
        return pts[0][1] * PW_FACTOR
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x < x1:
            return (y0 + (y1 - y0) * (x - x0) / (x1 - x0)) * PW_FACTOR
    return pts[-1][1] * PW_FACTOR


def calc(cal: CalFile, dmap_psi: float = 0.0, dtps_v: float = 0.0, coolant: float = 195.0,
         map_psi: float = 0.0, off_idle: bool = True) -> Result:
    """Pump shot for MAP and TPS above their averages by dmap_psi / dtps_v, at a coolant temperature."""
    per = _map_per_count(cal)
    m = _part(cal, "MAP", round(dmap_psi / per), coolant)
    skip_map = not off_idle and _trans_fuel_tps(cal)
    if skip_map:
        m = Part("MAP", m.delta_raw, m.trigger_raw, m.max_raw, 0, m.slope_raw, 0, 0.0)
    t = _part(cal, "TPS", round(dtps_v / TPS_V_PER_COUNT), coolant)
    raw = (m.raw + t.raw) & 0xFFFF       # addd, no carry check (6441)
    us = raw * PW_FACTOR
    base = base_pw_us(cal, map_psi)
    ex = {
        "MAPTRG": f"MAP must rise {m.trigger_raw * per:.2f} psi ({m.trigger_raw} counts) above its average "
                  f"before any MAP shot",
        "MAPMAX": f"the excess is capped at {m.max_raw * per:.2f} psi ({m.max_raw} counts)",
        "AESLOP": f"{m.slope_raw} at {coolant:g} deg: {m.slope_raw} x {m.used_raw} = {m.raw} -> {m.us:.0f} us",
        "POSTRG": f"TPS must rise {t.trigger_raw * TPS_V_PER_COUNT:.3f} V ({t.trigger_raw} counts) above its "
                  f"average before any TPS shot",
        "THRMAX": f"the excess is capped at {t.max_raw * TPS_V_PER_COUNT:.3f} V ({t.max_raw} counts)",
        "POSSLP": f"{t.slope_raw} at {coolant:g} deg: {t.slope_raw} x {t.used_raw} = {t.raw} -> {t.us:.0f} us",
        "AETIME": f"MAP average gain {_gain(cal, 'AETIME', coolant)}/256 per update; bigger = shorter shot",
        "THRTCN": f"TPS average gain {_gain(cal, 'THRTCN', coolant)}/256 per update; bigger = shorter shot",
    }
    if skip_map:
        ex["CONFIG"] = "TransFuelTPS is set and the throttle is closed, so the MAP part is skipped"
    return Result(m, t, raw, us, base, 100 * us / base if base else 0.0, ex)


def _gain(cal: CalFile, name: str, coolant: float) -> int:
    t = cal.by_name[name]
    return lookup(t, t.xaxis.to_raw(coolant))


def _trans_fuel_tps(cal: CalFile) -> bool:
    t = cal.by_name.get("CONFIG")
    return bool(t and t.data[0].value & 0x02)    # cfg_UseTPSTransFuelEarly


def decay(cal: CalFile, dmap_psi: float = 0.0, dtps_v: float = 0.0, coolant: float = 195.0,
          events: int = 16) -> list[float]:
    """Shot (us) after each average update for a sudden step, as the averages catch up.

    Approximate: the averages move gain/256 of the remaining gap per update, one
    update per distributor rising edge (two per crank turn on a four-cylinder).
    """
    per = _map_per_count(cal)
    gm, gt = _gain(cal, "AETIME", coolant) / 256, _gain(cal, "THRTCN", coolant) / 256
    dm, dt = dmap_psi / per, dtps_v / TPS_V_PER_COUNT
    out = []
    for _ in range(events):
        m = _part(cal, "MAP", int(dm), coolant)
        t = _part(cal, "TPS", int(dt), coolant)
        out.append(((m.raw + t.raw) & 0xFFFF) * PW_FACTOR)
        # gain 0 makes the average jump to the current value (9154-9157)
        dm, dt = dm * (1 - gm if gm else 0), dt * (1 - gt if gt else 0)
    return out
