"""Tune snapshots: a copy of the tune every time it is saved, to compare
against or roll back to.

Snapshots live next to the tune in `<tune name>.history/`, one `.mpt` per save
named by time (a `-2`, `-3` suffix if two saves land in the same millisecond),
with an `index.json` holding each one's note and a sequence number, so listing
is newest-first even when two snapshots share a timestamp. Identical saves
in a row are skipped. Restoring copies the snapshot's values and header tags
(fuel targets, MAP sensor, injector size) into the open tune as one undo step,
so a restore can itself be undone.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

from ..fsutil import atomic_write
from .parser import CalFile

KEEP = 200


@dataclass
class Snapshot:
    path: Path
    when: float
    note: str
    seq: int = 0         # per-history save counter; breaks when-ties in the sort

    @property
    def label(self) -> str:
        s = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.when))
        return f"{s}  {self.note}" if self.note else s


def folder(tune: str | Path) -> Path:
    p = Path(tune)
    return p.with_name(p.name + ".history")


def _index(d: Path, repair: bool = False) -> dict:
    """The notes index. A missing one reads as {}. An unreadable one (half-written, hand-edited) also reads as
    {} so the snapshots still list, but with `repair` (a save is about to rewrite it) it is first moved aside
    to index.json.bad so the notes in it are not silently lost."""
    f = d / "index.json"
    try:
        idx = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(idx, dict) and all(isinstance(v, dict) for v in idx.values()):
            return idx
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    if repair:
        target, n = d / "index.json.bad", 1
        while target.exists():              # never overwrite an earlier set of lost notes
            n += 1
            target = d / f"index.json.bad.{n}"
        try:
            os.replace(f, target)
        except OSError:
            pass
    return {}


def snapshots(tune: str | Path) -> list[Snapshot]:
    """Newest first. Ties on `when` (same-millisecond saves, or index entries
    written before seq existed) break on seq then name, never on glob order."""
    d = folder(tune)
    if not d.is_dir():
        return []
    idx = _index(d)
    out = []
    for f in d.glob("*.mpt"):
        meta = idx.get(f.name, {})
        out.append(Snapshot(f, meta.get("when", f.stat().st_mtime),
                            meta.get("note", ""), meta.get("seq", 0)))
    return sorted(out, key=lambda s: (-s.when, -s.seq, s.path.name))


def save(cal: CalFile, note: str = "", tune: str | Path | None = None) -> Snapshot | None:
    """Snapshot the tune as it is now. Returns None when it matches the last snapshot."""
    tune = Path(tune or cal.path)
    return _store(tune, cal.text().encode("latin-1"), note)


def save_disk(tune: str | Path, note: str = "before save") -> Snapshot | None:
    """Snapshot the tune file as it is on disk right now, so the first overwrite of a session (or an overwrite
    of a file changed by another program) keeps a copy of what was there. None when there is no file or it
    matches the newest snapshot."""
    try:
        data = Path(tune).read_bytes()
    except OSError:
        return None
    return _store(Path(tune), data, note)


def _store(tune: Path, data: bytes, note: str) -> Snapshot | None:
    d = folder(tune)
    prev = snapshots(tune)
    if prev and prev[0].path.read_bytes() == data:
        return None
    d.mkdir(exist_ok=True)
    now = time.time()
    # Keep the readable timestamp name, but two saves inside one millisecond
    # used to build the same name and the second silently overwrote the first.
    # A "-2", "-3" suffix keeps both, and a per-history seq makes equal
    # timestamps order newest-first deterministically.
    idx = _index(d, repair=True)
    stem = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03d}"
    name, n = stem + ".mpt", 2
    while name in idx or (d / name).exists():
        name = f"{stem}-{n}.mpt"
        n += 1
    seq = max((m.get("seq", 0) for m in idx.values()), default=0) + 1
    atomic_write(d / name, data)
    idx[name] = {"when": now, "note": note, "seq": seq}
    # Keep index and files in step: an entry whose file was deleted by hand is
    # stale, a file the index missed gets an entry (mtime, seq 0).
    for gone in [k for k in idx if not (d / k).is_file()]:
        del idx[gone]
    for orphan in (f for f in d.glob("*.mpt") if f.name not in idx):
        idx[orphan.name] = {"when": orphan.stat().st_mtime, "note": "", "seq": 0}
    # Truncate the KEEP newest over the set that already includes this save, so
    # the snapshot just taken can never be the one dropped.
    order = sorted(idx, key=lambda k: (-idx[k]["when"], -idx[k]["seq"], k))
    for old in order[KEEP:]:
        (d / old).unlink(missing_ok=True)
        del idx[old]
    atomic_write(d / "index.json", json.dumps(idx, indent=1))
    return Snapshot(d / name, now, note, seq)


def restore(cal: CalFile, snap: Snapshot | str | Path) -> int:
    """Copy a snapshot's values into `cal` (one undo step). Returns tables changed."""
    src = CalFile.load(snap.path if isinstance(snap, Snapshot) else snap)
    bad = [t.cname for t in cal.tables
           if t.cname not in src.by_name or len(src.by_name[t.cname].data) != len(t.data)]
    if bad:
        raise ValueError(f"This snapshot has a different table layout ({', '.join(bad[:5])}); open it as a tune instead.")
    changed = set()
    with cal.edit("Restore snapshot"):
        for t in cal.tables:
            for i, d in enumerate(src.by_name[t.cname].data):
                if t.data[i].value != d.value:
                    cal.set_raw(t, i, d.value)
                    changed.add(t.cname)
        for key, val in src.header.items():
            if key in cal.header_lines and cal.header.get(key) != val:
                cal.set_tag(None, key, val)
    return len(changed)


def _as_cal(src: CalFile | Snapshot | str | Path) -> CalFile:
    """A CalFile for a snapshot, path or CalFile, so the diff helpers take any of them."""
    return src if isinstance(src, CalFile) else CalFile.load(src.path if isinstance(src, Snapshot) else src)


def table_changes(new: CalFile, old: CalFile | Snapshot | str | Path) -> list[tuple[str, int, int, int]]:
    """(table, cells that differ, was, now) between `new` and `old` (a snapshot, path or loaded
    file), in `new`'s tune order. `was`/`now` are the first differing cell's raw values, so a
    caller can show one representative value per table without re-reading anything."""
    src = _as_cal(old)
    out = []
    for t in new.tables:
        o = src.by_name.get(t.cname)
        if o is None or len(o.data) != len(t.data):
            continue
        differing = [(i, b.value, a.value) for i, (a, b) in enumerate(zip(t.data, o.data))
                     if a.value != b.value]
        if differing:
            i, was, now = differing[0]
            out.append((t.cname, len(differing), was, now))
    return out


def table_diff(cal: CalFile, snap: Snapshot | str | Path) -> list[tuple[str, int]]:
    """(table, cells that differ) between the open tune and a snapshot, in tune order."""
    return [(name, n) for name, n, _was, _now in table_changes(cal, snap)]


def summarize(changes: list[tuple[str, int, int, int]], cap: int = 3) -> str:
    """A one-line change list: "3 tables changed: CLDMAP +2 cells, REVLM2 1 cell, FANLO 1 cell, +1
    more". The first `cap` table names, then the count of the rest."""
    if not changes:
        return "no tables changed"
    items = [f"{name} +{n} cells" if n > 1 else f"{name} 1 cell" for name, n, _w, _n in changes[:cap]]
    more = len(changes) - cap
    return f"{len(changes)} tables changed: {', '.join(items)}" + (f", +{more} more" if more > 0 else "")


def change_description(prev: Snapshot | None, snap: Snapshot) -> str:
    """What a snapshot changed, vs the snapshot before it - the honest description of that row
    ("vs the open tune" is the right-hand diff's job, not this one). Snapshots taken by a plain
    save have an empty note, so the History browser shows this instead. Empty when the previous
    snapshot cannot be read (it is still listed, just without a summary)."""
    if prev is None:
        return "first snapshot - nothing before it to compare"
    try:
        changes = table_changes(CalFile.load(snap.path), prev.path)
    except Exception:
        return ""
    if not changes:
        return "save - no table changes (header or settings only)"
    return "save - " + summarize(changes)


def restore_tables(cal: CalFile, snap: Snapshot | str | Path, names) -> int:
    """Copy only these tables from a snapshot (one undo step). Returns cells changed."""
    src = CalFile.load(snap.path if isinstance(snap, Snapshot) else snap)
    names, n = list(names), 0
    with cal.edit(f"Restore {len(names)} table(s) from snapshot"):
        for name in names:
            t, o = cal.by_name.get(name), src.by_name.get(name)
            if t is None or o is None or len(o.data) != len(t.data):
                continue
            for i, d in enumerate(o.data):
                if t.data[i].value != d.value:
                    cal.set_raw(t, i, d.value)
                    n += 1
    return n
