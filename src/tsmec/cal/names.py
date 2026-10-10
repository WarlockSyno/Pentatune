"""Readable names and descriptions for tables.

The tune's own short names (TMPHLD) and MP Tuner's descriptions are often
cryptic or placeholders ("Detailed Description", "Desc"). `tabledocs.DOCS`
holds a name and description for every T-SMEC v19 table, written from what
the firmware does with it; this module picks the best text available:

    display_name(t)   short readable name ("Curve A hold/decay temp switch")
    description(t)    -> Doc(text, basis, tune_text): basis is "asm" (read from the
                      firmware), "tune" (MP Tuner's text), "inferred" or "name"
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .model import Table

PLACEHOLDERS = {"", "desc", "description", "detailed description", "none", "tbd", "n/a"}
UPPER = {"map": "MAP", "tps": "TPS", "afr": "AFR", "egr": "EGR", "ais": "AIS", "o2": "O2", "ptu": "PTU",
         "wot": "WOT", "ecu": "ECU", "asd": "ASD", "cel": "CEL", "iat": "IAT", "nb": "NB", "wb": "WB",
         "epp": "EPP", "pte": "PTE", "ob": "OB", "pn": "PN", "dc": "DC", "wg": "WG", "id": "ID", "pw": "PW"}


@dataclass
class Doc:
    text: str
    basis: str          # asm | tune | inferred | name
    tune_text: str      # MP Tuner's own description ("" if it was a placeholder)


def _docs() -> dict:
    try:
        from .tabledocs import DOCS
    except ImportError:   # no curated text yet
        return {}
    return DOCS


def is_placeholder(text: str, lname: str = "") -> bool:
    s = re.sub(r"\d+$", "", text.strip().lower()).strip()
    norm = re.sub(r"[^a-z0-9]", "", text.lower())
    return s in PLACEHOLDERS or (bool(lname) and norm == re.sub(r"[^a-z0-9]", "", lname.lower()))


def humanize(lname: str) -> str:
    """FuelFullThrottle -> "Fuel full throttle"; keeps MAP, TPS, O2 ... upper case."""
    s = lname.replace("_", " ")
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", s)
    words = [w for w in s.split() if w]
    out = []
    for i, w in enumerate(words):
        lw = w.lower()
        if lw in UPPER:
            out.append(UPPER[lw])
        elif w.isupper() and (len(w) > 1 or i):   # SPKADD, "curve A"
            out.append(w)
        else:
            out.append(lw if i else lw.capitalize())
    return " ".join(out)


def display_name(t: Table) -> str:
    d = _docs().get(t.cname)
    if d and d.get("name"):
        return d["name"]
    return humanize(t.lname) if t.lname else t.cname


def unused(t: Table) -> bool:
    """The firmware never reads this table (per tabledocs)."""
    d = _docs().get(t.cname)
    return bool(d) and "not read by v19 firmware" in d.get("desc", "").lower()


def description(t: Table) -> Doc:
    tune = "" if is_placeholder(t.desc, t.lname) else t.desc.strip()
    d = _docs().get(t.cname)
    if d and d.get("desc"):
        return Doc(d["desc"], d.get("basis", "inferred"), tune)
    if tune:
        return Doc(tune, "tune", tune)
    return Doc("No description in the tune or the firmware notes yet.", "name", "")
