"""The parts of a calibration that aren't tables: revision notes, group
descriptions, and the model year / engine code in MDLCDE.

Revision notes are the comment lines between `;mprevisionstart` and
`;mprevisionend`. Group descriptions are the comment lines between
`;mpgroupstart <path>` and `;mpgroupend`. MPTune shows both; we do too, and
the notes can be edited.

MDLCDE is one word: the high byte picks the model year (`;mpmodelyr` list) and
the low byte the engine and transmission (`;mpengtran` list), both written as
two hex digits.
"""
from __future__ import annotations

from .parser import CalFile

MODEL_TABLE = "MDLCDE"


def _strip(line: str) -> str:
    s = line.lstrip()
    return s[1:] if s.startswith(";") else s


def _find(cal: CalFile, start: str, end: str, from_line: int = 0) -> tuple[int, int] | None:
    """(first, last) line indexes of the block body, exclusive of the markers."""
    for i in range(from_line, len(cal.lines)):
        if cal.lines[i].strip().lower().startswith(";" + start):
            for j in range(i + 1, len(cal.lines)):
                if cal.lines[j].strip().lower().startswith(";" + end):
                    return i + 1, j
            return None
    return None


def revision_notes(cal: CalFile) -> str | None:
    blk = _find(cal, "mprevisionstart", "mprevisionend")
    if blk is None:
        return None
    return "\n".join(_strip(l) for l in cal.lines[blk[0]:blk[1]])


def set_revision_notes(cal: CalFile, text: str) -> None:
    blk = _find(cal, "mprevisionstart", "mprevisionend")
    if blk is None:
        raise ValueError("this calibration has no revision notes block (;mprevisionstart)")
    new = [";" + l for l in text.replace("\r\n", "\n").split("\n")]
    cal.replace_lines(blk[0], blk[1] - blk[0], new)


def group_descriptions(cal: CalFile) -> dict[str, str]:
    """Group path (as in ;mpgrp, e.g. '1_-_Fuel\\E_-_O2_Controller\\') -> text."""
    out: dict[str, str] = {}
    i = 0
    while True:
        blk = _find(cal, "mpgroupstart", "mpgroupend", i)
        if blk is None:
            return out
        path = cal.lines[blk[0] - 1].strip()[len(";mpgroupstart"):].strip()
        out[path] = " ".join(_strip(l).strip() for l in cal.lines[blk[0]:blk[1]]).strip()
        i = blk[1] + 1


def effective_group_description(path: str, descriptions: dict[str, str],
                                overrides: dict[str, str] | None = None) -> str:
    """What a group page shows: an override stored OUTSIDE the tune (descstore) wins; then the
    tune's own ;mpgroup text, spelled with underscores or spaces; otherwise ''. An override
    explicitly saved blank wins too - blanking garbage is a legitimate fix."""
    if overrides is not None and path in overrides:
        return overrides[path]
    return descriptions.get(path) or descriptions.get(path.replace("_", " "), "")


def _codes(cal: CalFile, key: str) -> list[tuple[int, str]]:
    t = cal.by_name.get(MODEL_TABLE)
    if not t:
        return []
    out = []
    for line in t.tags.get(key + "_list", "").splitlines():
        code, _, name = line.partition(" ")
        try:
            out.append((int(code, 16), name.replace("_", " ").strip()))
        except ValueError:
            continue
    return out


def model_years(cal: CalFile) -> list[tuple[int, str]]:
    return _codes(cal, "mpmodelyr")


def engines(cal: CalFile) -> list[tuple[int, str]]:
    return _codes(cal, "mpengtran")


def model_code(cal: CalFile) -> tuple[int, int] | None:
    t = cal.by_name.get(MODEL_TABLE)
    if not t or not t.data:
        return None
    v = t.data[0].value
    return v >> 8, v & 0xFF


def set_model_code(cal: CalFile, year: int | None = None, engine: int | None = None) -> None:
    y, e = model_code(cal)
    y = y if year is None else year
    e = e if engine is None else engine
    with cal.edit("Model year / engine"):
        cal.set_raw(cal.by_name[MODEL_TABLE], 0, (y << 8) | e)


def describe_model(cal: CalFile) -> str | None:
    code = model_code(cal)
    if code is None:
        return None
    y = dict(model_years(cal)).get(code[0], f"unknown year {code[0]:02X}")
    e = dict(engines(cal)).get(code[1], f"unknown engine {code[1]:02X}")
    return f"{y}, {e}"
