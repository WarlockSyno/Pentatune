"""Read a calibration out of a ROM image, using a tune as the template.

The calibration data in a .mpt/.tpl is contiguous from 0x8000 (`.org DataOrg`;
the `.org` lines inside it are commented out), so the n-th byte of the cal's
data is the n-th byte of the BIN. The car's tune and the BIN MPTune built
from it agree byte for byte over all 1959 bytes, which is what this relies on.

The template supplies the tags, comments and layout; the BIN supplies the
numbers. The template has to come from the same firmware version as the BIN.
"""
from __future__ import annotations

import os
from pathlib import Path

from ..build import checksum
from ..platform import TSMEC_V19
from .parser import CalFile

_ROM = TSMEC_V19.need_window("rom")
ROM_BASE = _ROM.start


def cal_bytes(cal: CalFile) -> bytes:
    out = bytearray()
    for d in sorted(cal._all_data(), key=lambda d: (d.line, d.col)):
        out += d.value.to_bytes(d.size, "big")
    return bytes(out)


def _offset(image: bytes) -> int:
    """File offset of the ROM base, from the platform's image layouts: 0 for a 32 KB
    image (file offset 0 is CPU 0x8000), 0x8000 for a 64 KB dump (the ROM window sits
    halfway up). The 32K-or-64K choice is the largest declared layout that fits the file;
    a file too short for even that reads as the smallest layout and fails below, where
    the error can say what it was missing."""
    return _ROM.start - TSMEC_V19.layout_for_size(len(image)).base


def layout_mismatches(cal: CalFile, tmpl: CalFile) -> list[str]:
    """Tables whose layout bytes (a curve's point count, a word curve's 0xFF end) disagree."""
    bad = []
    for t in cal.tables:
        u = tmpl.by_name[t.cname]
        if t.kind.value == "curve" and t.data[0].value != u.data[0].value:
            bad.append(t.cname)
        elif t.kind.value == "wcurve" and t.data[-1].value != 0xFF:
            bad.append(t.cname)
    return bad


def _sensor_bar(cal: CalFile) -> float | None:
    """The MAP sensor the sensor constants (mpmapaxis b / w) agree on, if any."""
    fits = None
    for t in cal.tables:
        if t.mapaxis not in ("b", "w") or not t.choice_options():
            continue
        ok = {float(l.split()[0]) for l, v in t.choice_options() if v == t.data[0].value and l.endswith(" Bar")}
        fits = ok if fits is None else fits & ok
    if not fits:
        return None
    return cal.map_bar if cal.map_bar in fits else min(fits)


def load(template: str | Path, image_path: str | Path) -> tuple[CalFile, list[str]]:
    """A copy of the template holding the BIN's values. Returns (cal, notes).

    The copy keeps the template's path's folder but takes the BIN's name with a
    .mpt suffix, so saving never overwrites the template by accident.
    """
    cal = CalFile.load(template)
    image = Path(image_path).read_bytes()
    base = _offset(image)
    data = sorted(cal._all_data(), key=lambda d: (d.line, d.col))
    need = sum(d.size for d in data)
    if len(image) - base < need:
        raise ValueError(f"{Path(image_path).name} is too short to hold this calibration ({need} bytes)")
    tmpl = CalFile.load(template)
    pos = base
    for d in data:
        v = int.from_bytes(image[pos:pos + d.size], "big")
        pos += d.size
        if v != d.value:
            cal._write(d, v)
    notes = []
    try:
        notes.append("Checksum OK" if checksum.is_valid(image) else "Checksum BAD: this BIN would set fault 53")
    except ValueError as e:
        notes.append(str(e))
    bad = layout_mismatches(cal, tmpl)
    if bad:
        raise ValueError(f"This BIN doesn't fit the template's layout: {len(bad)} table(s) have a different number "
                         f"of points ({', '.join(bad[:5])}{'...' if len(bad) > 5 else ''}). Pick a template made "
                         "for the same firmware and table layout as the BIN.")
    changed = sum(1 for t in cal.tables
                  if [d.value for d in t.data] != [d.value for d in tmpl.by_name[t.cname].data])
    notes.append(f"{changed} table(s) differ from the template")
    bar = _sensor_bar(cal)
    if bar and bar != cal.map_bar:
        cal.set_tag(None, "mpbar", f"{bar:.1f}")
        notes.append(f"MAP sensor set to {bar:g} bar from MAPMULT/MAPADD (the template said {tmpl.map_bar:g})")
    notes.append(f"Injector size ({cal.header.get('mpinjsize', '?')} lb/hr) comes from the template; a BIN doesn't record it")
    cal.path = derive_tune_path(template, image_path)
    cal.undo_stack.clear()
    cal.redo_stack.clear()
    return cal, notes


def derive_tune_path(template: str | Path, image_path: str | Path) -> Path:
    """Where Save will write a tune built from a BIN: the BIN's name with .mpt, next to the template, but never
    the template itself or any file that already exists (a BIN and tune that share a base name, `car.bin` and
    `car.mpt`, used to point Save at the real tune). Falls back to `<name>-from-bin.mpt`, then `-2`, `-3`..."""
    template = Path(template)
    stem = Path(image_path).stem

    def taken(p: Path) -> bool:
        try:
            if p.exists():
                return True
        except OSError:
            return True
        return os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(template))

    cand = template.with_name(stem + ".mpt")
    if not taken(cand):
        return cand
    cand = template.with_name(stem + "-from-bin.mpt")
    n = 2
    while taken(cand):
        cand = template.with_name(f"{stem}-from-bin-{n}.mpt")
        n += 1
    return cand
