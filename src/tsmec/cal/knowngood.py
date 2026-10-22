"""A "known good" copy of a tune: the last version that ran fine on the car.

Kept beside the tune as `<tune>.knowngood.mpt` plus `<tune>.knowngood.json` (when and why),
so pre-flight and revert can compare against it instead of just the last save.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ..fsutil import atomic_write
from .parser import CalFile


def paths(tune_path: str | Path) -> tuple[Path, Path]:
    p = Path(tune_path)
    return p.with_name(p.name + ".knowngood.mpt"), p.with_name(p.name + ".knowngood.json")


def mark(cal: CalFile, note: str = "") -> dict:
    """Store the tune as it is now (in memory, saved or not) as known good."""
    mpt, info_path = paths(cal.path)
    cal.save(mpt)
    info = {"marked": datetime.now().isoformat(timespec="seconds"), "note": note.strip()}
    atomic_write(info_path, json.dumps(info, indent=2) + "\n")
    return info


def load(tune_path: str | Path | None) -> tuple[CalFile, dict] | None:
    if not tune_path:
        return None
    mpt, info_path = paths(tune_path)
    if not mpt.exists():
        return None
    try:
        info = json.loads(info_path.read_text(encoding="utf-8")) if info_path.exists() else {}
    except ValueError:
        info = {}
    return CalFile.load(mpt), info


def clear(tune_path: str | Path) -> None:
    for p in paths(tune_path):
        if p.exists():
            p.unlink()
