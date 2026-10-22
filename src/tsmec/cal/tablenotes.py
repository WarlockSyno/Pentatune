"""Per-table notes ("leaned 2% after the 10/8 pull"), kept in `<tune>.notes.json` beside the tune.

They live outside the .mpt so MP Tuner never sees them and the tune bytes don't change.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..fsutil import atomic_write


def path_for(tune_path: str | Path) -> Path:
    p = Path(tune_path)
    return p.with_name(p.name + ".notes.json")


def load(tune_path: str | Path | None) -> dict[str, str]:
    if not tune_path:
        return {}
    p = path_for(tune_path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items() if str(v).strip()} if isinstance(data, dict) else {}


def save(tune_path: str | Path, notes: dict[str, str]) -> None:
    p = path_for(tune_path)
    keep = {k: v for k, v in sorted(notes.items()) if v.strip()}
    if not keep:
        if p.exists():
            p.unlink()
        return
    atomic_write(p, json.dumps(keep, indent=2) + "\n")


def set_note(tune_path: str | Path, name: str, text: str) -> dict[str, str]:
    notes = load(tune_path)
    if text.strip():
        notes[name] = text.strip()
    else:
        notes.pop(name, None)
    save(tune_path, notes)
    return notes
