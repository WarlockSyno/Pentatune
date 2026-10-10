"""Log analysis: where the engine spent its time, and what AFR, boost and
knock looked like there.

Works on suite logs (`tsmec-log/1` CSV) and on any CSV with a header row whose
columns can be matched to the channel names below. MAP is taken as absolute
psi (the ECU's MapValue); boost = MAP - BARO, or MAP - 14.7 when no BARO
column exists.
"""
from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

ALIASES = {
    "RPM": ["rpm", "engine rpm", "enginerpm"],
    "MAP": ["map", "mapvalue", "map psi"],
    "BARO": ["baro", "baropressure"],
    "AFRatio": ["afratio", "afr", "wideband afr", "lambda afr"],
    "TPSV": ["tpsv", "tps", "tps volts", "tpsvolts"],
    "WBAFR": ["wbafr", "wideband", "wb afr", "aem afr", "innovate afr"],
    "BSTT": ["bstt", "boost target", "boosttarget"],
    "WGDC": ["wgdc", "wg duty", "wastegate duty"],
    "FINADV": ["finadv", "spark", "advance", "spark advance"],
    "COOL": ["cool", "coolant", "clt"],
    "RT1": ["rt1"], "RT2": ["rt2"], "RT3": ["rt3"], "RT4": ["rt4"],
}
KNOCK = ["RT1", "RT2", "RT3", "RT4"]


def load_log(path: str | Path) -> tuple[dict, list[dict[str, float]]]:
    """Rows keyed by canonical channel name where a column matched; others keep their header.
    MP Scan .mpl logs are read too (analysis.mpl)."""
    from .mpl import is_mpl, read_mpl
    if is_mpl(path):
        return read_mpl(path)
    with open(path, newline="", encoding="utf-8-sig") as f:
        first = f.readline()
        header = {}
        if first.startswith("#"):
            try:
                header = json.loads(first[1:].strip())
            except json.JSONDecodeError:
                pass
        else:
            f.seek(0)
        reader = csv.DictReader(f)
        rename = {}
        for col in reader.fieldnames or []:
            key = col.strip().lower()
            canon = next((c for c, al in ALIASES.items() if key == c.lower() or key in al), col.strip())
            rename[col] = canon
        rows = []
        for r in reader:
            row = {}
            for k, v in r.items():
                if k is None or v in ("", None):
                    continue
                try:
                    row[rename[k]] = float(v)
                except (ValueError, KeyError):
                    pass
            rows.append(row)
    return header, rows


@dataclass
class Cell:
    n: int = 0
    afr_sum: float = 0.0
    afr_min: float = math.inf
    afr_max: float = -math.inf
    knock_max: float = 0.0

    @property
    def afr_mean(self) -> float | None:
        return self.afr_sum / self.n if self.n else None


@dataclass
class Report:
    samples: int
    rpm_bins: list[float]
    boost_bins: list[float]
    cells: dict[tuple[int, int], Cell]
    peak_boost: float | None = None
    peak_rpm: float | None = None
    max_overshoot: float | None = None      # boost above target, psi
    wot_afr_min: float | None = None
    wot_afr_max: float | None = None
    knock_max: float = 0.0
    findings: list[str] = field(default_factory=list)


def _boost(r: dict) -> float | None:
    if "MAP" not in r:
        return None
    return r["MAP"] - r.get("BARO", 14.7)


def analyze(rows: list[dict[str, float]], rpm_step: float = 500, boost_step: float = 2.0,
            lean_afr: float = 12.5, lean_boost: float = 5.0, wot_tps: float = 4.0) -> Report:
    rpm_bins = [i * rpm_step for i in range(int(8000 / rpm_step) + 1)]
    boost_bins = [-14.0 + i * boost_step for i in range(int(44 / boost_step) + 1)]
    cells: dict[tuple[int, int], Cell] = {}
    rep = Report(len(rows), rpm_bins, boost_bins, cells)
    lean_hits = 0
    for r in rows:
        rpm, boost = r.get("RPM"), _boost(r)
        knock = max((r[k] for k in KNOCK if k in r), default=0.0)
        rep.knock_max = max(rep.knock_max, knock)
        if rpm is not None:
            rep.peak_rpm = max(rep.peak_rpm or 0, rpm)
        if boost is not None:
            rep.peak_boost = boost if rep.peak_boost is None else max(rep.peak_boost, boost)
            if "BSTT" in r:
                over = boost - r["BSTT"]
                rep.max_overshoot = over if rep.max_overshoot is None else max(rep.max_overshoot, over)
        if rpm is None or boost is None:
            continue
        i = min(int(rpm // rpm_step), len(rpm_bins) - 1)
        j = max(0, min(int((boost - boost_bins[0]) // boost_step), len(boost_bins) - 1))
        c = cells.setdefault((i, j), Cell())
        c.n += 1
        c.knock_max = max(c.knock_max, knock)
        afr = r.get("WBAFR", r.get("AFRatio"))
        if afr is not None:
            c.afr_sum += afr
            c.afr_min = min(c.afr_min, afr)
            c.afr_max = max(c.afr_max, afr)
            if r.get("TPSV", 0) >= wot_tps:
                rep.wot_afr_min = afr if rep.wot_afr_min is None else min(rep.wot_afr_min, afr)
                rep.wot_afr_max = afr if rep.wot_afr_max is None else max(rep.wot_afr_max, afr)
            if boost >= lean_boost and afr > lean_afr:
                lean_hits += 1

    f = rep.findings
    if lean_hits:
        f.append(f"AFR leaner than {lean_afr:.1f} above {lean_boost:.0f} psi boost in {lean_hits} sample(s).")
    if rep.max_overshoot is not None and rep.max_overshoot > 2.0:
        f.append(f"Boost overshot target by up to {rep.max_overshoot:.1f} psi.")
    if rep.knock_max > 0:
        f.append(f"Knock retard seen, up to {rep.knock_max:.1f}°.")
    if rep.wot_afr_min is None:
        f.append("No wide-open-throttle samples with AFR in this log.")
    return rep


def format_report(rep: Report) -> str:
    def fmt(v, unit="", p=1):
        return "-" if v is None else f"{v:.{p}f}{unit}"
    lines = [f"{rep.samples} samples",
             f"peak rpm {fmt(rep.peak_rpm, '', 0)}, peak boost {fmt(rep.peak_boost, ' psi')}, "
             f"max overshoot {fmt(rep.max_overshoot, ' psi')}",
             f"WOT AFR {fmt(rep.wot_afr_min)} to {fmt(rep.wot_afr_max)}, max knock retard {rep.knock_max:.1f} deg"]
    lines += [f"- {x}" for x in rep.findings]
    lines.append("")
    lines.append("Mean AFR by rpm (rows) and boost psi (columns), cells with samples only:")
    used_j = sorted({j for _, j in rep.cells})
    used_i = sorted({i for i, _ in rep.cells})
    lines.append("rpm\\psi " + "".join(f"{rep.boost_bins[j]:>7.0f}" for j in used_j))
    for i in used_i:
        row = f"{rep.rpm_bins[i]:>7.0f} "
        for j in used_j:
            c = rep.cells.get((i, j))
            row += f"{c.afr_mean:>7.1f}" if c and c.afr_mean is not None else f"{'.':>7}"
        lines.append(row)
    return "\n".join(lines)
