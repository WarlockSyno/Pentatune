"""Display units: show the tune and the log in °C, kPa, lambda or km/h.

The tune and the ECU always work in MP Tuner's units (°F, psi, AFR, mph);
this only changes what is shown and typed. A unit string alone is not enough
to tell what a number is: the tune tags coolant temps and spark advance both
as "Degrees", and some MP Tuner axes are simply wrong. So `quantity` also
looks at the axis, table or channel it belongs to:

- temperature: degF / F always; Deg / deg / Degrees only on the SMEC's
  temperature scale (-200 .. 260 °F over 0-255, the same as the COOL channel)
  or with a temperature name. Spark advance and retard never convert.
- pressure: psi. Gauge (relative to baro, or a difference) unless it is
  absolute MAP: the logged MAP / AvMAP / BARO / PkMAP channels and MINAMP,
  which the firmware stores straight into the average MAP. Both convert by
  scale only; absolute keeps an " abs" on its label.
- afr: "AFR", or "ratio" on an AFR axis / channel (WB2AFR, AFRatio, WBAFR).
- speed: mph; speed_rate: mph/sec.

Anything else (rpm, volts, counts, factors, "in"/"out") is left alone.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, fields

SYSTEMS: dict[str, tuple[str, ...]] = {
    "temperature": ("F", "C"),
    "pressure": ("psi", "kPa", "bar"),
    "mixture": ("AFR", "lambda"),
    "speed": ("mph", "km/h"),
}

STOICH = 14.7          # gasoline; E85 is about 9.8
KPA_PER_PSI = 6.894757
KMH_PER_MPH = 1.609344
TEMP_RANGE = (-200.0, 260.0)   # the SMEC's coolant / charge / battery temp scale, °F

# Tables whose MP Tuner axis looks like a temperature but isn't (see tabledocs).
NOT_TEMPERATURE = {"CLDLMT", "LOTTRG", "ADVCLS"}
# psi values that are absolute MAP rather than boost or a MAP difference.
ABSOLUTE_PRESSURE = {"MAP", "AvMAP", "BARO", "PkMAP", "MINAMP"}
# Tagged psi in the .mpt but not a pressure (a coil-check battery voltage, a cruise pulse table).
NOT_PRESSURE = {"COILLO", "RESTBL"}
AFR_NAMES = {"AFRatio", "WBAFR", "CalcAFR", "PkAFR"}

_TEMP_UNITS = {"degf", "°f", "f"}
_DEG_UNITS = {"deg", "degrees", "degree"}
_TEMP_WORDS = re.compile(r"temp|coolant|\bclt\b|\bcts\b")
_SPARK_WORDS = re.compile(r"advance|retard|spark|knock")


@dataclass
class Prefs:
    temperature: str = "F"
    pressure: str = "psi"
    mixture: str = "AFR"
    speed: str = "mph"
    stoich: float = STOICH

    def load(self, settings, prefix: str = "units/") -> "Prefs":
        """Read from a QSettings-like object (value(key, default)); bad values keep the default."""
        for f in fields(self):
            v = settings.value(prefix + f.name, getattr(self, f.name))
            if f.name == "stoich":
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
                if 5.0 <= v <= 20.0:
                    self.stoich = v
            elif v in SYSTEMS[f.name]:
                setattr(self, f.name, v)
        return self

    def save(self, settings, prefix: str = "units/") -> None:
        for f in fields(self):
            settings.setValue(prefix + f.name, getattr(self, f.name))


PRESETS: dict[str, Prefs] = {
    "US (MP Tuner)": Prefs(),
    "Metric": Prefs("C", "kPa", "AFR", "km/h"),
    "Metric, bar and lambda": Prefs("C", "bar", "lambda", "km/h"),
}


def load(settings, prefix: str = "units/") -> Prefs:
    return Prefs().load(settings, prefix)


def save(settings, prefs: Prefs, prefix: str = "units/") -> None:
    prefs.save(settings, prefix)


# ---------- classification ----------

def _context(context) -> tuple[set[str], str, tuple[float, float] | None]:
    """(ids, words, range): table / channel names, lower-case axis and table
    words, and the engineering range of the axis or channel if known."""
    ids: set[str] = set()
    words: list[str] = []
    rng = None
    items = context if isinstance(context, (tuple, list)) else [context]
    for c in items:
        if c is None:
            continue
        if isinstance(c, str):
            ids.add(c)
            words.append(c)
            continue
        for attr in ("cname", "symbol"):          # Table, Channel
            if getattr(c, attr, None):
                ids.add(getattr(c, attr))
        if hasattr(c, "symbol") and getattr(c, "name", None):   # Channel short name
            ids.add(c.name)
        for attr in ("name", "lname"):
            if isinstance(getattr(c, attr, None), str):
                words.append(getattr(c, attr))
        if isinstance(getattr(c, "lo", None), (int, float)) and isinstance(getattr(c, "hi", None), (int, float)):
            rng = (float(c.lo), float(c.hi))
    return ids, " ".join(words).lower().replace("_", " "), rng


def quantity(unit: str, context=None) -> str | None:
    """Quantity key for a value in `unit`, or None when it never converts.

    `context` is what the value belongs to: an Axis, a Table, a Channel, a
    table or channel name, or a tuple of those (e.g. (table, axis)).
    Keys: temperature, pressure, pressure_abs, afr, speed, speed_rate.
    """
    u = (unit or "").strip().lower()
    ids, words, rng = _context(context)
    if u in _TEMP_UNITS or u in _DEG_UNITS:
        if ids & NOT_TEMPERATURE:
            return None
        if rng == TEMP_RANGE:
            return "temperature"
        if u in _TEMP_UNITS and "timer" not in words:
            return "temperature"
        if rng is None and _TEMP_WORDS.search(words) and not _SPARK_WORDS.search(words):
            return "temperature"
        return None   # spark advance / retard, or nothing to go on
    if u == "psi":
        if ids & NOT_PRESSURE:
            return None
        return "pressure_abs" if ids & ABSOLUTE_PRESSURE else "pressure"
    if u == "afr":
        return "afr"
    if u in ("ratio", "") and (ids & AFR_NAMES or re.search(r"\bafr\b", words)):
        return "afr"
    if u == "mph":
        return "speed"
    if u in ("mph/sec", "mph/s"):
        return "speed_rate"
    return None


# ---------- conversion ----------

def _linear(q: str, prefs: Prefs) -> tuple[float, float, str] | None:
    """(scale, offset, label) with display = value * scale + offset; None if unchanged."""
    if q == "temperature":
        return (1.0, 0.0, "°F") if prefs.temperature == "F" else (5 / 9, -32 * 5 / 9, "°C")
    if q in ("pressure", "pressure_abs"):
        tail = " abs" if q == "pressure_abs" else ""
        scale = {"psi": 1.0, "kPa": KPA_PER_PSI, "bar": KPA_PER_PSI / 100}.get(prefs.pressure, 1.0)
        return scale, 0.0, (prefs.pressure if prefs.pressure in SYSTEMS["pressure"] else "psi") + tail
    if q == "afr":
        if prefs.mixture == "lambda":
            return 1 / (prefs.stoich or STOICH), 0.0, "λ"
        return 1.0, 0.0, "AFR"
    if q in ("speed", "speed_rate"):
        tail = "/s" if q == "speed_rate" else ""
        return (KMH_PER_MPH, 0.0, "km/h" + tail) if prefs.speed == "km/h" else (1.0, 0.0, "mph" + tail)
    return None


def to_display(value: float, unit: str, prefs: Prefs, context=None) -> tuple[float, str]:
    """(value, unit) as the user wants to see it."""
    lin = _linear(quantity(unit, context), prefs)
    if lin is None:
        return value, unit
    scale, offset, lab = lin
    return value * scale + offset, lab


def from_display(value: float, unit: str, prefs: Prefs, context=None) -> float:
    """A value typed in display units, back in the tune's own `unit`."""
    lin = _linear(quantity(unit, context), prefs)
    if lin is None:
        return value
    scale, offset, _ = lin
    return (value - offset) / scale


def label(unit: str, prefs: Prefs, context=None) -> str:
    """Unit text for a header or axis title."""
    lin = _linear(quantity(unit, context), prefs)
    return lin[2] if lin else unit


# ---------- what the ECU can store ----------

def step(axis, raw_max: int = 255) -> float:
    """Engineering size of one raw count on `axis`."""
    return (axis.hi - axis.lo) / raw_max if raw_max else 0.0


def snap(axis, value: float, raw_max: int = 255) -> float:
    """The nearest value the ECU can store (clamped to the axis range)."""
    return axis.to_eng(axis.to_raw(value, raw_max), raw_max)
