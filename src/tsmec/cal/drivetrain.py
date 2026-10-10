"""Gear ratios, final drive and tire size: expected rpm per mph, gear from a log, true road speed.

The ECU's speed comes from the transaxle sensor, turned into mph with constants hard-coded for the
stock tire (`CalculateVehicleSpeed`). So rpm / ECU mph depends only on the gear and the final drive,
which is how a gear is told apart (the tire size doesn't matter for that), and the true mph is the
ECU's mph times new tire / stock tire.

The firmware side (gear detection, boost by gear, the speed constant in the tune) isn't built yet:
see notes/firmware-enhancements.md, "Boost by gear, with the suite". `write_to_tune` fills the
proposed tables when a tune has them and says which are missing otherwise. Their names and scales
(GEARBD, SPDCOR) are a proposal until that firmware exists.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

INCH_MIN_PER_MPH = 63360 / 60          # inches travelled per minute at 1 mph
MIN_MPH = 5.0                          # below this the ratio is noise (and the converter slips most)
BAND_TABLE = "GEARBD"                  # proposed: one byte per gear boundary, rpm per ECU-mph
SPEED_TABLE = "SPDCOR"                 # proposed: word, true/ECU speed x 32768 (1.0 = stock tire)


def tire_diameter(spec: str) -> float:
    """Diameter in inches from "205/60R15", "205/60-15", "P205/60R15" or a plain number of inches."""
    s = (spec or "").strip().upper()
    m = re.fullmatch(r"P?(\d{3})\s*/\s*(\d{2})\s*[A-Z-]*\s*(\d{2}(?:\.\d)?)", s)
    if m:
        width_mm, aspect, rim = float(m[1]), float(m[2]), float(m[3])
        return rim + 2 * width_mm * aspect / 100 / 25.4
    try:
        d = float(s.rstrip('"').replace("IN", ""))
    except ValueError:
        raise ValueError(f"Not a tire size: {spec!r}. Try 205/60R15 or a diameter in inches.") from None
    if not 10 <= d <= 40:
        raise ValueError(f"{d:g} inches isn't a plausible tire diameter")
    return d


@dataclass
class Drivetrain:
    ratios: list[float] = field(default_factory=list)   # 1st, 2nd, ... (overdrive below 1.0 is fine)
    final: float = 0.0
    tire: str = ""                    # what's on the car now
    stock_tire: str = ""              # what the ECU's speed constants assume; blank = same as `tire`
    slip: float = 0.08                # torque converter slip allowed when deciding the gear (8%)

    def check(self) -> list[str]:
        out = []
        if not self.ratios:
            out.append("Enter at least one gear ratio")
        if any(r <= 0 for r in self.ratios):
            out.append("Gear ratios must be above 0")
        if any(a <= b for a, b in zip(self.ratios, self.ratios[1:])):
            out.append("Gear ratios must go down from 1st to top gear")
        if self.final <= 0:
            out.append("Enter the final drive ratio")
        for what, spec in (("tire", self.tire), ("stock tire", self.stock_tire)):
            if spec or what == "tire":
                try:
                    tire_diameter(spec)
                except ValueError as e:
                    out.append(str(e))
        return out

    @property
    def diameter(self) -> float:
        return tire_diameter(self.tire)

    @property
    def stock_diameter(self) -> float:
        return tire_diameter(self.stock_tire) if self.stock_tire else self.diameter

    @property
    def speed_factor(self) -> float:
        """True mph / ECU mph: the ECU assumes the stock tire's circumference."""
        return self.diameter / self.stock_diameter

    def rpm_per_mph(self, gear: int, ecu_mph: bool = False) -> float:
        """Engine rpm per mph in `gear` (1-based), converter locked. With ecu_mph, per mph as the ECU
        reads it (stock-tire basis), which is what the firmware would compare."""
        d = self.stock_diameter if ecu_mph else self.diameter
        return INCH_MIN_PER_MPH * self.ratios[gear - 1] * self.final / (math.pi * d)

    def rpm_at(self, gear: int, mph: float) -> float:
        return mph * self.rpm_per_mph(gear)

    def mph_at(self, gear: int, rpm: float) -> float:
        return rpm / self.rpm_per_mph(gear)

    def bands(self, ecu_mph: bool = True) -> list[float]:
        """The rpm-per-mph boundaries between gears, highest first (between 1st and 2nd, 2nd and 3rd, ...):
        the geometric middle of the two gears, so a slipping converter (higher rpm) still reads right."""
        k = [self.rpm_per_mph(g, ecu_mph) for g in range(1, len(self.ratios) + 1)]
        return [math.sqrt(a * b) for a, b in zip(k, k[1:])]

    def gear_of(self, rpm: float, ecu_mph: float) -> int | None:
        """The gear a sample was in, or None when too slow to tell or nothing fits (shifting, slipping,
        neutral). `ecu_mph` is the ECU's logged speed."""
        if ecu_mph is None or rpm is None or ecu_mph < MIN_MPH or not self.ratios:
            return None
        seen = rpm / ecu_mph
        best, err = None, None
        for g in range(1, len(self.ratios) + 1):
            k = self.rpm_per_mph(g, ecu_mph=True)
            e = seen / k - 1             # positive: more rpm than locked (converter slip)
            if -self.slip / 2 <= e <= self.slip and (err is None or abs(e) < abs(err)):
                best, err = g, e
        return best

    def to_dict(self) -> dict:
        return {"ratios": list(self.ratios), "final": self.final, "tire": self.tire,
                "stock_tire": self.stock_tire, "slip": self.slip}

    @classmethod
    def from_dict(cls, d: dict) -> "Drivetrain":
        return cls([float(r) for r in d.get("ratios", [])], float(d.get("final", 0) or 0),
                   d.get("tire", "") or "", d.get("stock_tire", "") or "", float(d.get("slip", 0.08) or 0.08))


def annotate(dt: Drivetrain, rows: list[dict], rpm: str = "RPM", mph: str = "VEHSPD") -> list[dict]:
    """Copies of logged rows with Gear and TrueMPH added (where rpm and speed were logged)."""
    out = []
    for r in rows:
        r2 = dict(r)
        v, n = r.get(mph), r.get(rpm)
        if v is not None:
            r2["TrueMPH"] = v * dt.speed_factor
        if v is not None and n is not None:
            g = dt.gear_of(n, v)
            if g:
                r2["Gear"] = g
        out.append(r2)
    return out


def write_to_tune(cal, dt: Drivetrain) -> tuple[list[str], list[str]]:
    """Write the gear bands and the speed correction into the tune's proposed tables, as one undo
    step. Returns (written, missing) table names; a table this firmware doesn't have is skipped."""
    written, missing = [], []
    todo = []
    t = cal.by_name.get(BAND_TABLE)
    if t is None:
        missing.append(BAND_TABLE)
    else:
        b = dt.bands()
        if len(t.data) < len(b):
            raise ValueError(f"{BAND_TABLE} holds {len(t.data)} boundaries; {len(dt.ratios)} gears need {len(b)}")
        vals = [min(255, max(0, round(x))) for x in b] + [0] * (len(t.data) - len(b))
        todo.append((t, vals))
    t = cal.by_name.get(SPEED_TABLE)
    if t is None:
        missing.append(SPEED_TABLE)
    else:
        todo.append((t, [min(0xFFFF, round(dt.speed_factor * 32768))]))
    if todo:
        with cal.edit("Drivetrain: gear bands and speed correction"):
            for t, vals in todo:
                for i, v in enumerate(vals):
                    cal.set_raw(t, i, v)
                written.append(t.cname)
    return written, missing
