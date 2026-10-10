"""MP Scan log files (.mpl), read for replay and analysis.

Format, from MP Scan's own code (ScanMain load/save, clsLogFileLayout): an
XmlSerializer document, root `clsLogFileLayout`. `ConfigLayout` lists the
gauges (`clsGauge`: GaugeShortName, EcuSize, AnalogPort, ECUMinValue,
ECUMaxValue, DisplayValueConstant, GaugeType, ...); `DataLayout` holds one
`<string>` per sample: "MM/dd/yyyy HH:mm:ss.fff,raw1,raw2,...", one raw value
per gauge in order. Scaling: raw / full * (ECUMax - ECUMin) + ECUMin +
DisplayValueConstant, full = 255 (byte), 65535 (word) or 1023 (analog port).

When the layout has an "afr" gauge, one more column holds MP Scan's calculated
AFR. That is predicted from pulsewidth and MAP, not measured, so it is kept as
CalcAFR rather than AFRatio. MP Scan shows MAP as gauge psi; it is turned into
absolute psi here to match the suite's logs.

Not checked against a real .mpl yet (no sample in the project). Function-set
lookups (custom piecewise scaling) aren't applied.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

ATMOSPHERIC = 14.7


def _f(el, tag, default=0.0) -> float:
    v = el.findtext(tag)
    try:
        return float(v) if v not in (None, "") else default
    except ValueError:
        return default


def is_mpl(path: str | Path) -> bool:
    with open(path, "rb") as f:
        head = f.read(512).lstrip(b"\xef\xbb\xbf \r\n\t")
    return head.startswith(b"<") and b"clsLogFileLayout" in head


def read_mpl(path: str | Path) -> tuple[dict, list[dict[str, float]]]:
    """(header, rows) like analysis.report.load_log: rows keyed by channel name, plus t in seconds."""
    text = Path(path).read_bytes()
    if b"<!DOCTYPE" in text or b"<!ENTITY" in text:
        raise ValueError("this .mpl declares a DTD or entities; refusing to read it")
    root = ET.fromstring(text)
    gauges = []
    for g in root.iter("clsGauge"):
        name = (g.findtext("GaugeShortName") or g.findtext("GaugeType") or f"G{len(gauges) + 1}").strip()
        size = int(_f(g, "EcuSize", 1))
        analog = (g.findtext("AnalogPort") or "").lower().startswith("analog")
        full = 1023.0 if analog and size != 1 else (255.0 if size == 1 else 65535.0)
        gauges.append({"name": name, "full": full, "lo": _f(g, "ECUMinValue"), "hi": _f(g, "ECUMaxValue", 255.0),
                       "k": _f(g, "DisplayValueConstant"), "afr": (g.findtext("GaugeType") or "") == "afr",
                       "units": (g.findtext("GaugeUnits") or "").lower()})
    from .report import ALIASES
    canon = {}
    for i, g in enumerate(gauges):
        key = g["name"].lower()
        c = next((c for c, al in ALIASES.items() if key == c.lower() or key in al), g["name"])
        if g["afr"]:      # the afr gauge's own column is MAP (MP Scan's CSV export calls it MAP)
            c = "MAP"
        canon[i] = c
    has_afr = any(g["afr"] for g in gauges)
    rows, t0 = [], None
    data = root.find("DataLayout")
    for s in (data.findall("string") if data is not None else []):
        parts = (s.text or "").split(",")
        if len(parts) < 2:
            continue
        try:
            when = datetime.strptime(parts[0].strip(), "%m/%d/%Y %H:%M:%S.%f")
        except ValueError:
            when = None
        row: dict[str, float] = {}
        if when:
            t0 = t0 or when
            row["t"] = (when - t0).total_seconds()
        for i, raw in enumerate(parts[1:]):
            try:
                v = float(raw)
            except ValueError:
                continue
            if i < len(gauges):
                g = gauges[i]
                val = v / g["full"] * (g["hi"] - g["lo"]) + g["lo"] + g["k"]
                name = canon[i]
                if name == "MAP" and g["lo"] < 0:          # MP Scan shows MAP as gauge psi
                    val += ATMOSPHERIC
                row[name] = val
            elif has_afr and i == len(gauges):
                row["CalcAFR"] = v
        rows.append(row)
    header = {"source": "MP Scan", "progVer": root.findtext("progVer") or "",
              "sample_rate_ms": _f(root, "SampleRate", 0), "gauges": [g["name"] for g in gauges]}
    return header, rows
