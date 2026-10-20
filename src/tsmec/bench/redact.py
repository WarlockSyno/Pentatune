"""Strip the car and the owner out of a hardware check report before it becomes a fixture.

The importer keeps a fixture small on purpose: step outcomes, timings, firmware and a
few byte captures. Nothing about who owns the car belongs in it. This module removes
the things that can identify either:

- VINs, both labelled ("VIN: ...") and bare 17-character ones that pass the ISO 3779
  check digit. The check digit matters: without it, a 17-character part number or a
  run of hex would be mistaken for a VIN.
- Number plates, only where the report labels them ("plate: ABC123"); a bare word
  that looks like a plate is not touched.
- Owner home folders in any path the report copied (`/home/name`, `/Users/name`,
  `C:\\Users\\name`), so a report made on the owner's machine does not leak a login
  name.
- Email addresses.

Part numbers are not redacted: the importer only copies them when the report already
labelled them as calibration identity (see `importer.IDENTITY_KEYS`).

Counts are returned, never the values, so a fixture can say "one VIN removed" without
saying which.
"""
from __future__ import annotations

import re
from collections import Counter

REDACTED_VIN = "[VIN removed]"
REDACTED_PLATE = "[plate removed]"
REDACTED_EMAIL = "[email removed]"
HOME = "~"

# ISO 3779 transliteration and weights; position 9 is the check digit.
_VIN_VALUES = {**{c: i + 1 for i, c in enumerate("ABCDEFGH")},
               **{c: i for i, c in enumerate("JKLMN", start=1)},
               "P": 7, "R": 9,
               **{c: i + 2 for i, c in enumerate("STUVWXYZ")}}
_VIN_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
_VIN_RE = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b")
_VIN_LABEL_RE = re.compile(r"(?i)\bVIN\b\s*(?:number|no\.?|#)?\s*[:=]\s*([A-HJ-NPR-Z0-9]{11,17})")
_PLATE_RE = re.compile(r"(?i)\b(plate|licen[cs]e\s+plate|tag|registration)\b"
                       r"\s*(?:number|no\.?|#)?\s*[:=]\s*[\"']?([A-Za-z0-9][A-Za-z0-9-]{1,7})")
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_PATHS = (
    (re.compile(r"(?<![\w/])/home/[A-Za-z0-9._-]+"), HOME),
    (re.compile(r"(?<![\w/])/Users/[A-Za-z0-9._-]+"), HOME),
    (re.compile(r"[A-Za-z]:\\Users\\[^\\\s\"']+"), "%USERPROFILE%"),
)


def vin_ok(vin: str) -> bool:
    """True when `vin` is 17 characters and its check digit agrees (ISO 3779)."""
    if len(vin) != 17 or any(c not in _VIN_VALUES and not c.isdigit() for c in vin.upper()):
        return False
    total = 0
    for c, w in zip(vin.upper(), _VIN_WEIGHTS):
        total += (int(c) if c.isdigit() else _VIN_VALUES[c]) * w
    rest = total % 11
    return vin[8].upper() == ("X" if rest == 10 else str(rest))


def redact_text(text: str, counts: Counter | None = None) -> str:
    """Replace VINs, plates, home folders and emails in `text`; add one count per hit."""
    counts = counts if counts is not None else Counter()

    def vin_label(m: re.Match) -> str:
        counts["vin"] += 1
        return m.group(0)[:m.start(1) - m.start(0)] + REDACTED_VIN

    text = _VIN_LABEL_RE.sub(vin_label, text)

    def vin_bare(m: re.Match) -> str:
        if not vin_ok(m.group(0)):
            return m.group(0)
        counts["vin"] += 1
        return REDACTED_VIN

    text = _VIN_RE.sub(vin_bare, text)

    def plate(m: re.Match) -> str:
        counts["plate"] += 1
        return f"{m.group(1)}: {REDACTED_PLATE}"

    text = _PLATE_RE.sub(plate, text)

    def email(_m: re.Match) -> str:
        counts["email"] += 1
        return REDACTED_EMAIL

    text = _EMAIL_RE.sub(email, text)

    for rx, repl in _PATHS:
        text, n = rx.subn(repl, text)
        counts["path"] += n
    return text


def redact_obj(obj, counts: Counter | None = None):
    """`obj` with every string (keys included) redacted; dicts and lists are rebuilt."""
    counts = counts if counts is not None else Counter()
    if isinstance(obj, str):
        return redact_text(obj, counts)
    if isinstance(obj, dict):
        return {redact_text(k, counts) if isinstance(k, str) else k: redact_obj(v, counts)
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v, counts) for v in obj]
    return obj


def summary(counts: Counter) -> list[dict]:
    """`[{"kind": "vin", "count": 1}, ...]`, stable order, no values."""
    return [{"kind": k, "count": counts[k]} for k in ("vin", "plate", "email", "path") if counts[k]]
