"""Whole-tune conversions: MAP sensor change and injector resize.

MAP sensor change. A MAP count is absolute pressure, so going from a B1-bar to
a B2-bar sensor multiplies every MAP-valued byte by B1/B2. Each table says
which of its values are MAP-valued with `;mpmapaxis`:

    x    x values are MAP                  y    y values are MAP
    -y   y is "per MAP count" (x B2/B1)    x-y  x is MAP, y is per MAP count
    b, w MAPMULT / MAPADD sensor constants, picked from the table's own choices

Curves get their slopes recomputed. The rule set was checked against the 2-bar
protect template and the car's 3-bar tune, which MPTune converted.

Injector resize. Tables tagged `;mpinjscale` hold pulsewidth-like values:
`scale` and `word` values scale by old/new flow, `sqrt` by its square root.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from . import curves
from .model import Kind, Table
from .parser import CalFile


def _round(v: float) -> int:
    return int(math.floor(v + 0.5))  # half up, as MPTune does on the stock data


def _fmt(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".")


def _rescale_axis(cal: CalFile, t: Table, key: str, factor: float) -> None:
    """Stretch an axis tag's top end: lo stays, span * factor."""
    parts = t.tags[key].split()
    lo, hi = float(parts[1]), float(parts[2])
    parts[2] = _fmt(lo + (hi - lo) * factor)
    cal.set_tag(t, key, " ".join(parts))


def _scale_curve(cal: CalFile, t: Table, fx: float, fy: float, warn: list[str]) -> None:
    word = t.kind == Kind.WCURVE
    ymax = 0xFFFF if word else 0xFF
    pts = curves.points(t)
    conv = curves.convention(t)
    new = []
    for x, y in pts:
        nx = _round(x * fx) if fx != 1 else x
        if fy != 1:
            sy = y - 256 if conv[0] and y > 127 and not word else y
            ny = _round(sy * fy)
            ny = ny & 0xFF if ny < 0 and not word else ny
        else:
            ny = y
        if nx > 0xFF or ny > ymax:
            warn.append(f"{t.cname}: a point ran past the top of the new scale and was clipped")
        new.append((min(nx, 0xFF), min(ny, ymax)))
    step = 3 if word else (4 if curves.has_slope(t) else 2)
    for i, (x, y) in enumerate(new):
        base = i * 3 if word else 1 + i * step
        cal.set_raw(t, base, x)
        cal.set_raw(t, base + 1, y)
    if word:
        for i in range(len(new) - 1):
            cal.set_raw(t, i * 3 + 2, curves.slope(new[i], new[i + 1]))
        # the last slope extrapolates past the final point (e.g. fuel above the
        # table's top MAP), so keep it physically the same
        last = (len(new) - 1) * 3 + 2
        cal.set_raw(t, last, min(0xFFFF, _round(t.data[last].value * fy / fx)))
    elif curves.has_slope(t):
        for i in range(len(new) - 1):
            s = curves.slope(new[i], new[i + 1], *conv)
            cal.set_raw(t, 1 + i * 4 + 2, s >> 8)
            cal.set_raw(t, 1 + i * 4 + 3, s & 0xFF)


def _pick_choice(cal: CalFile, t: Table, bar: float) -> None:
    want = f"{bar:.1f} Bar"
    for label, raw in t.choice_options():
        if label == want:
            cal.set_raw(t, 0, raw)
            return
    raise ValueError(f"{t.cname} has no setting for a {bar:g}-bar sensor")


KPA_PER_PSI = 6.895
PSI_PER_BAR = 14.5          # the ECU's psi scale: a B-bar sensor reads B * 14.5 psi at byte 255


@dataclass(frozen=True)
class MapSensorPreset:
    """A named MAP sensor: its constants, where they came from, and how well they fit its curve."""

    key: str
    name: str
    bar: float
    mult: int                    # MAPMULT byte
    add: int                     # MAPADD word
    source: str                  # where the constants (or the curve behind them) come from
    curve: str = ""              # the datasheet curve the constants were fitted to; "" if none
    v_lo: float = 0.0            # the curve's valid voltage range
    v_hi: float = 0.0
    worst_psi: float | None = None   # signed worst-case error against the curve, psi
    rms_psi: float | None = None


def _map_counts(v: float) -> int:
    """The ADC count the ECU reads at voltage v (5 V full scale, 8-bit)."""
    return _round(v / 5 * 255)


def map_converter_errors(mult: int, add: int, slope: float, offset: float, v_lo: float, v_hi: float,
                         bar: float, kpa_per_psi: float = KPA_PER_PSI) -> tuple[float, float]:
    """(worst, rms) error in psi of MAPMULT/MAPADD against kPa = slope*V + offset over v_lo..v_hi.

    The ECU converter (`ConvertMAPVoltsToValue`) is byte = (counts*(256+MULT) + ADD)//256 with
    counts = round(V/5*255); if MULT >= 0x80 the multiplier is MULT itself instead of 256+MULT.
    The bar rating sets the psi scale: byte 255 = bar * 14.5 psi. The byte saturates on carry,
    so it is clamped to 0..255 here like the routine does. Errors are evaluated per count, each
    against the sensor at the voltage that produces that count (V = counts*5/255).
    """
    psi_per_byte = bar * PSI_PER_BAR / 255
    counts_per_v = 255 / 5
    worst = rms = 0.0
    n = 0
    for c in range(_map_counts(v_lo), _map_counts(v_hi) + 1):
        v = c / counts_per_v
        byte = min(255, max(0, (c * (256 + mult) + add) // 256))
        e = byte * psi_per_byte - (slope * v + offset) / kpa_per_psi
        if abs(e) > abs(worst):
            worst = e
        rms += e * e
        n += 1
    return worst, math.sqrt(rms / n)


def fit_map_constants(slope: float, offset: float, v_lo: float, v_hi: float, bar: float,
                      kpa_per_psi: float = KPA_PER_PSI) -> tuple[int, int, float, float]:
    """Fit (MAPMULT, MAPADD) for a linear sensor curve kPa = slope*V + offset.

    Returns (mult, add, rms_psi, worst_psi). The slope fixes MULT (counts per volt is 255/5, the
    psi scale comes from the bar rating) and ADD carries the curve's offset, scaled into converter
    counts. Raises ValueError when ADD would be negative - ADD is an unsigned word and the routine
    saturates on carry, so such a curve cannot be represented - or when MULT leaves 0x00-0x7F,
    where the converter's multiplier form changes.
    """
    psi_per_byte = bar * PSI_PER_BAR / 255
    mult = _round(slope / (255 / 5) / kpa_per_psi / psi_per_byte * 256 - 256)
    if not 0 <= mult < 0x80:
        raise ValueError(f"the sensor slope {slope:g} kPa/V needs MAPMULT {mult}, outside 0x00-0x7F")
    add = _round(offset / kpa_per_psi / psi_per_byte * 256)
    if add < 0:
        raise ValueError(f"the sensor curve needs a negative MAPADD ({add}); MAPADD is unsigned and "
                         "the converter saturates on carry, so this curve cannot be represented")
    if add > 0xFFFF:
        raise ValueError(f"the sensor curve needs MAPADD {add}, past the 16-bit word")
    worst, rms = map_converter_errors(mult, add, slope, offset, v_lo, v_hi, bar, kpa_per_psi)
    return mult, add, rms, worst


def _build_presets() -> dict[str, MapSensorPreset]:
    gm_worst, gm_rms = map_converter_errors(0x07, 0x00F1, 61.639, 1.106, 0.5, 4.9, 3.0)
    gm = MapSensorPreset(
        "gm-12223861", "GM/Delphi 12223861 3-bar", 3.0, 0x07, 0x00F1,
        "owner-supplied Delphi 12223861 datasheet curve, fitted with fit_map_constants (ticket 12)",
        "kPa = 61.639*V + 1.106", 0.5, 4.9, gm_worst, gm_rms)
    s60 = MapSensorPreset(
        "volvo-s60-3bar", "Volvo S60 3-bar (the tune default)", 3.0, 0x09, 0x0700,
        "the tune's own ;mpchoices '3.0 Bar' constants (MAPMULT 0x09 / MAPADD 0x0700)")
    return {p.key: p for p in (s60, gm)}


MAP_SENSOR_PRESETS: dict[str, MapSensorPreset] = _build_presets()


def _get_preset(sensor: str | None) -> MapSensorPreset | None:
    if sensor is None:
        return None
    preset = MAP_SENSOR_PRESETS.get(sensor)
    if preset is None:
        known = ", ".join(MAP_SENSOR_PRESETS)
        raise ValueError(f"unknown MAP sensor preset {sensor!r}; known presets: {known}")
    return preset


def _constants_applied(cal: CalFile, preset: MapSensorPreset) -> bool:
    ts = [t for t in cal.tables if t.mapaxis in ("b", "w")]
    return bool(ts) and all(t.data[0].value == (preset.mult if t.mapaxis == "b" else preset.add)
                            for t in ts)


def sensor_constants(cal: CalFile) -> tuple[int, int, float] | None:
    """The tune's MAP sensor (MAPMULT, MAPADD, bar) from its mpmapaxis byte/word
    tables, or None when it doesn't carry both constants."""
    mult = add = None
    for t in cal.tables:
        if t.mapaxis == "b":
            mult = t.data[0].value
        elif t.mapaxis == "w":
            add = t.data[0].value
    return (mult, add, cal.map_bar) if mult is not None and add is not None else None


def change_map_sensor(cal: CalFile, new_bar: float, sensor: str | None = None) -> list[str]:
    """Rescale every MAP-valued number for a new sensor. Returns warnings.

    `sensor` names an entry in MAP_SENSOR_PRESETS: its constants are written to the MAPMULT /
    MAPADD tables instead of the tune's own bar choice (same bar rating required), so a named
    sensor with a different curve than the tune's default can be refitted.
    """
    preset = _get_preset(sensor)
    old_bar = cal.map_bar
    if preset is not None and abs(new_bar - preset.bar) > 1e-9:
        raise ValueError(f"the {preset.name} preset is a {preset.bar:g}-bar sensor; ask for "
                         f"{preset.bar:g}, not {new_bar:g}")
    if new_bar == old_bar and (preset is None or _constants_applied(cal, preset)):
        return []
    f = old_bar / new_bar
    warn: list[str] = []
    label = f"MAP sensor {old_bar:g} to {new_bar:g} bar"
    if preset is not None:
        label += f" ({preset.name})"
    with cal.transaction(label):
        for t in cal.tables:
            mode = t.mapaxis
            if not mode:
                continue
            if mode in ("b", "w"):
                if preset is not None:
                    cal.set_raw(t, 0, preset.mult if mode == "b" else preset.add)
                else:
                    _pick_choice(cal, t, new_bar)
                continue
            fx = f if mode in ("x", "x-y") else 1.0
            fy = {"y": f, "-y": 1 / f, "x-y": 1 / f}.get(mode, 1.0)
            if t.kind in (Kind.CURVE, Kind.WCURVE):
                _scale_curve(cal, t, fx, fy, warn)
            elif t.tbltype == 11:
                # ramp grid: word 0 = rpm boundaries, word 1 = MAP boundaries (two bytes)
                d = t.data[1].value
                hi, lo = _round((d >> 8) * f), _round((d & 0xFF) * f)
                cal.set_raw(t, 1, min(hi, 0xFF) << 8 | min(lo, 0xFF))
            else:
                for i, d in enumerate(t.data):
                    lim = 0xFF if d.size == 1 else 0xFFFF
                    v = _round(d.value * fy)
                    if v > lim:
                        warn.append(f"{t.cname} clipped at the top of the new scale")
                    cal.set_raw(t, i, min(v, lim))
            if fx != 1 and "mpxaxis" in t.tags:
                _rescale_axis(cal, t, "mpxaxis", 1 / f)
            if mode in ("y", "x-y") and "mpyaxis" in t.tags:
                _rescale_axis(cal, t, "mpyaxis", 1 / f)
        cal.set_tag(None, "mpbar", f"{new_bar:.1f}")
    return warn


def resize_injectors(cal: CalFile, new_size: float) -> list[str]:
    """Rescale fuel tables for new injectors (same fuel pressure). Returns warnings."""
    if not math.isfinite(new_size) or new_size <= 0:
        raise ValueError("new injector size must be greater than 0 lb/hr")
    old = float(cal.header.get("mpinjsize", "0") or 0)
    if not old:
        raise ValueError("calibration has no injector size (;mpinjsize)")
    ratio = old / new_size
    warn: list[str] = []
    with cal.edit(f"Injectors {old:g} to {new_size:g} lb/hr"):
        for t in cal.tables:
            mode = t.tags.get("mpinjscale")
            if not mode:
                continue
            k = math.sqrt(ratio) if mode == "sqrt" else ratio
            if t.kind in (Kind.CURVE, Kind.WCURVE):
                _scale_curve(cal, t, 1.0, k, warn)
            else:
                for i, d in enumerate(t.data):
                    lim = 0xFF if d.size == 1 else 0xFFFF
                    v = _round(d.value * k)
                    if v > lim:
                        warn.append(f"{t.cname} clipped at its maximum")
                    cal.set_raw(t, i, min(v, lim))
        cal.set_tag(None, "mpinjsize", f"{new_size:.1f}")
    return warn
