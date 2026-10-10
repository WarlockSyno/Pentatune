"""Safety rules run on every save and every build.

A rule is a function taking a CalFile and returning Findings. Rules that need
a table the calibration doesn't have (older cals, features not built in) are
skipped, never failed. Errors block a build; warnings don't.

To add a rule: write a function, decorate it with @rule, add a test in
tests/test_rules.py that shows it firing on a real calibration.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from ..cal import curves
from ..cal.model import Kind
from ..cal.parser import CalFile

ERROR, WARNING = "error", "warning"


@dataclass
class Finding:
    rule: str
    severity: str
    message: str
    tables: tuple[str, ...] = ()
    table: str | None = None   # the table to jump to on click; defaults to the first of `tables`

    def __post_init__(self):
        if self.table is None and self.tables:
            self.table = self.tables[0]
        elif self.table is not None and not self.tables:
            self.tables = (self.table,)


RULES: list[Callable[[CalFile], list[Finding]]] = []


def rule(fn):
    RULES.append(fn)
    return fn


def _has(cal: CalFile, *names: str) -> bool:
    return all(n in cal.by_name for n in names)


def _bit(cal: CalFile, cname: str, choice: str) -> bool | None:
    t = cal.by_name.get(cname)
    if not t or t.kind != Kind.BITFIELD or choice not in t.choices:
        return None
    return bool(t.data[0].value >> t.choices.index(choice) & 1)


def max_boost_target(cal: CalFile) -> float | None:
    """Highest boost the calibration asks for, in psi."""
    targets = []
    if _has(cal, "LOWBST"):
        targets.append(cal.value("LOWBST"))
    w = cal.by_name.get("WSGRPM")
    if w and w.yaxis:
        targets += [w.yaxis.to_eng(y) for _, y in curves.points(w)]
    return max(targets) if targets else None


@rule
def overboost_below_target(cal: CalFile) -> list[Finding]:
    target = max_boost_target(cal)
    if target is None or not _has(cal, "MPSHFT"):
        return []
    limit = cal.value("MPSHFT")
    if cal.raw("MPSHFT") == 0xFF or limit > target:
        return []
    return [Finding("overboost_below_target", ERROR,
                    f"Overboost fuel cut (MPSHFT) is {limit:.1f} psi but boost target reaches {target:.1f} psi. "
                    f"The engine will cut fuel at full boost.", ("MPSHFT", "LOWBST", "WSGRPM"))]


@rule
def overboost_cut_disabled(cal: CalFile) -> list[Finding]:
    """$FF in the overboost cut turns it off: legal, but it should be a decision, not an accident."""
    off = [n for n in ("MPSHFT", "MPSHFA") if _has(cal, n) and cal.raw(n) == 0xFF]
    out = []
    if off:
        out.append(Finding("overboost_cut_disabled", WARNING,
                           f"Overboost fuel cut is disabled ({' and '.join(off)} = $FF). Nothing stops a stuck "
                           f"wastegate from over-boosting the engine.", tuple(off)))
    if _has(cal, "LMPSHF") and cal.raw("LMPSHF") == 0xFF:
        out.append(Finding("overboost_cut_disabled", WARNING,
                           "The wastegate-fault overboost cut is disabled (LMPSHF = $FF): with a failed wastegate "
                           "solenoid nothing limits boost.", ("LMPSHF",)))
    return out


@rule
def absolute_overboost_sane(cal: CalFile) -> list[Finding]:
    target = max_boost_target(cal)
    if target is None or not _has(cal, "OBABS"):
        return []
    v = cal.value("OBABS")
    if cal.raw("OBABS") in (0, 0xFF) or v > target:
        return []
    return [Finding("absolute_overboost_sane", ERROR,
                    f"Absolute overboost cut (OBABS) is {v:.1f} psi, at or below the {target:.1f} psi boost target.",
                    ("OBABS",))]


@rule
def fan_hysteresis(cal: CalFile) -> list[Finding]:
    out = []
    for on, off, where in (("FANTMP1", "FANTMP2", "above 45 mph"), ("FANTMP3", "FANTMP4", "below 35 mph")):
        if not _has(cal, on, off):
            continue
        t_on, t_off = cal.value(on), cal.value(off)
        if t_off >= t_on:
            out.append(Finding("fan_hysteresis", ERROR,
                               f"Fan {where}: turns off at {t_off:.0f}°F, at or above turn-on {t_on:.0f}°F. "
                               f"The fan will cycle rapidly between them.", (on, off), table=off))
    return out


@rule
def launch_resume_below_cut(cal: CalFile) -> list[Finding]:
    if not _has(cal, "STGRON", "STGROF"):
        return []
    cut, resume = cal.value("STGROF"), cal.value("STGRON")
    if resume < cut:
        return []
    return [Finding("launch_resume_below_cut", ERROR,
                    f"Launch control resumes at {resume:.0f} rpm, not below the {cut:.0f} rpm cut.",
                    ("STGRON", "STGROF"))]


@rule
def features_need_egr_off(cal: CalFile) -> list[Finding]:
    """Protect-build features borrow EGR RAM, so EGR must be off in CONFIG."""
    if not _bit(cal, "CONFIG", "EGR_Installed"):
        return []
    on = [c for c in ("Rotational_Idle_Enable", "Peak_Recorder_Enable") if _bit(cal, "OPTN1", c)]
    if not on:
        return []
    return [Finding("features_need_egr_off", ERROR,
                    f"{', '.join(on)} share RAM with EGR control, but EGR is enabled in CONFIG.",
                    ("CONFIG", "OPTN1"))]


@rule
def curve_slopes_consistent(cal: CalFile) -> list[Finding]:
    out = []
    for t in cal.tables:
        if t.kind in (Kind.CURVE, Kind.WCURVE) and curves.has_slope(t):
            bad = curves.slope_mismatches(t)
            if bad:
                pts = ", ".join(str(i + 1) for i in bad)
                out.append(Finding("curve_slopes_consistent", WARNING,
                                   f"{t.cname}: stored slope after point {pts} doesn't match the points "
                                   f"(probably hand-edited). The ECU interpolates with the stored slope.",
                                   (t.cname,)))
    return out


@rule
def lean_protect_sane(cal: CalFile) -> list[Finding]:
    """Lean protection trips when AFR goes leaner than LNPAFR under boost."""
    if not _has(cal, "LNPAFR"):
        return []
    v = cal.value("LNPAFR")
    if 11.5 <= v <= 14.0:
        return []
    why = "it will trip on a normal rich WOT mixture" if v < 11.5 else "the engine is already dangerously lean before it trips"
    return [Finding("lean_protect_sane", WARNING, f"Lean protection limit (LNPAFR) is {v:.1f}:1; {why}.", ("LNPAFR",))]


@rule
def protection_arms_below_target(cal: CalFile) -> list[Finding]:
    """PRTMAP is the boost above which the protect build watches AFR."""
    target = max_boost_target(cal)
    if target is None or not _has(cal, "PRTMAP"):
        return []
    v = cal.value("PRTMAP")
    if v < target:
        return []
    return [Finding("protection_arms_below_target", WARNING,
                    f"Lean protection only arms above {v:.1f} psi (PRTMAP), at or above the {target:.1f} psi "
                    f"boost target, so it never watches a normal pull.", ("PRTMAP",))]


@rule
def logger_baud_unchanged(cal: CalFile) -> list[Finding]:
    """The suite logger and MP Scan both expect the stock DRB rates."""
    out = []
    for name, want, rate in (("BAUDLO", 0x22, "7812.5"), ("BAUDHI", 0x01, "62500")):
        if _has(cal, name) and cal.raw(name) != want:
            out.append(Finding("logger_baud_unchanged", WARNING,
                               f"{name} is {cal.raw(name):#04x}, not {want:#04x} ({rate} baud). "
                               f"Datalogging won't connect.", (name,)))
    return out


def run_all(cal: CalFile) -> list[Finding]:
    findings = [f for r in RULES for f in r(cal)]
    return sorted(findings, key=lambda f: f.severity != ERROR)
