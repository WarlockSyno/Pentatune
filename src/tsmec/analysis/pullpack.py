"""Pull packs: a recorded log bundled with the tune that was running and your notes.

Beside `pull.csv` go `pull.csv.tune.mpt` (the tune as it was when logging stopped) and
`pull.csv.pack.json` (when, which tune file, table notes, whether it was known good), so
two logs can be compared tune-to-tune as well as trace-to-trace.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ..cal.parser import CalFile


def paths(log_path: str | Path) -> tuple[Path, Path]:
    p = Path(log_path)
    return p.with_name(p.name + ".tune.mpt"), p.with_name(p.name + ".pack.json")


def write(log_path: str | Path, cal: CalFile, notes: dict[str, str] | None = None,
          known_good: bool = False, comment: str = "") -> Path:
    mpt, info = paths(log_path)
    cal.save(mpt)
    data = {"saved": datetime.now().isoformat(timespec="seconds"), "tune": str(cal.path),
            "notes": notes or {}, "known_good": known_good, "comment": comment}
    info.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return info


def load(log_path: str | Path | None) -> tuple[CalFile, dict] | None:
    if not log_path:
        return None
    mpt, info = paths(log_path)
    if not mpt.exists():
        return None
    try:
        data = json.loads(info.read_text(encoding="utf-8")) if info.exists() else {}
    except ValueError:
        data = {}
    return CalFile.load(mpt), data
