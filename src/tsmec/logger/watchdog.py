"""Safety watchdog for live logging: flags overboost, lean under boost, knock,
coolant and injector duty while you drive.

The overboost limit comes from the tune's overboost cut (MPSHFT) when it is
enabled, else from the defaults, which you can change. An
alarm fires only after `hold` consecutive bad samples, so one noisy reading
doesn't trip it, and repeats at most every `repeat_s` seconds.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ATMOSPHERIC = 14.7


@dataclass
class Limits:
    overboost_psi: float = 20.0       # gauge
    lean_afr: float = 12.5            # above this AFR ...
    lean_above_psi: float = 5.0       # ... while boost is above this (gauge)
    knock_deg: float = 3.0
    coolant_f: float = 230.0
    idc_pct: float = 90.0
    hold: int = 3
    repeat_s: float = 5.0

    @classmethod
    def from_cal(cls, cal) -> "Limits":
        lim = cls()
        if "MPSHFT" in cal.by_name and cal.raw("MPSHFT") != 0xFF:   # $FF = cut disabled
            lim.overboost_psi = cal.value("MPSHFT")
        return lim


@dataclass
class Alarm:
    t: float
    kind: str
    message: str
    value: float


@dataclass
class Watchdog:
    limits: Limits = field(default_factory=Limits)
    injections_per_cycle: int = 2

    def __post_init__(self):
        self._count: dict[str, int] = {}
        self._last: dict[str, float] = {}
        self.history: list[Alarm] = []

    def _checks(self, s: dict):
        L = self.limits
        boost = s["MAP"] - s.get("BARO", ATMOSPHERIC) if "MAP" in s else None
        afr = s.get("WBAFR", s.get("AFRatio"))
        knock = max((s[k] for k in ("RT1", "RT2", "RT3", "RT4", "PkRT", "KNOCK") if k in s), default=None)
        if boost is not None:
            yield "overboost", boost > L.overboost_psi, boost, f"Boost {boost:.1f} psi is over the {L.overboost_psi:.1f} psi limit"
            if afr is not None:
                yield "lean", boost > L.lean_above_psi and afr > L.lean_afr, afr, \
                    f"Lean under boost: AFR {afr:.1f} at {boost:.1f} psi (limit {L.lean_afr:.1f})"
        if knock is not None:
            yield "knock", knock >= L.knock_deg, knock, f"Knock retard {knock:.1f}° (limit {L.knock_deg:.1f}°)"
        if "COOL" in s:
            yield "coolant", s["COOL"] >= L.coolant_f, s["COOL"], f"Coolant {s['COOL']:.0f}°F (limit {L.coolant_f:.0f}°F)"
        d = injector_duty(s, self.injections_per_cycle)
        if d is not None:
            yield "idc", d >= L.idc_pct, d, f"Injector duty {d:.0f}% (limit {L.idc_pct:.0f}%)"

    def reset(self) -> None:
        """A new logging session: its clock starts at 0 again, so old alarm times must not mute it."""
        self._count.clear()
        self._last.clear()

    def check(self, s: dict, t: float = 0.0) -> list[Alarm]:
        """Feed one sample; returns alarms that fire now."""
        out = []
        for kind, bad, value, msg in self._checks(s):
            self._count[kind] = self._count.get(kind, 0) + 1 if bad else 0
            if self._count[kind] >= self.limits.hold and t - self._last.get(kind, -1e9) >= self.limits.repeat_s:
                self._last[kind] = t
                a = Alarm(t, kind, msg, value)
                self.history.append(a)
                out.append(a)
        return out


def pulsewidth_ms(s: dict) -> float | None:
    """Injector pulsewidth in ms from InjPW, decoded as raw * 0.004: the ASM
    stores output-compare ticks of the /8 timer prescaler at a 2 MHz E-clock,
    4 us per count (logger.channels.TAG_OVERRIDES; issue 11)."""
    v = s.get("InjPW")
    return None if v is None else float(v)


def injector_duty(s: dict, injections_per_cycle: int = 2) -> float | None:
    """Duty % = pulsewidth x injections per second. 2 per 4-stroke cycle = once a rev (batch fire)."""
    pw, rpm = pulsewidth_ms(s), s.get("RPM")
    if pw is None or not rpm:
        return None
    per_s = rpm / 120 * injections_per_cycle
    return pw / 1000 * per_s * 100
