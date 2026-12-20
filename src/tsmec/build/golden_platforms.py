"""Golden checks for the non-v19 platform sets in `golden_sets.GOLDEN_SETS` (ticket 06).

`golden.py` stays the v19 gate. This module runs the other registered sets with the built-in
assembler (`asm6811`, with the quirks the family's source needs):

* `RELEASED_BIN` sets (T3, T3 II): rebuild each calibration and compare it with its released BIN
  byte for byte, masking exactly two bytes - the `CHKFIX_*` fixup byte (its address floats with the
  calibration, read from the assembler's symbol table; v19's is fixed at 0x800C) and 0xFF50, the byte
  MPTune writes its correction into. Those two are written after assembly, so they differ in the
  reference too. The pinned SHA-256 of every file means the fixture is the exact released file.
* `CONSISTENCY` sets (T-SBEC v3, T-GLHS): no released BIN exists, so there is nothing external to
  compare with. The gate is ASM-internal: the tune assembles, nothing lands below the ROM, the reset
  vector is in ROM, a second build from a differently placed copy is identical, and (T-SBEC only) the
  v19 checksum arithmetic can be applied. See `GoldenSet.gap`: this is NOT proof the image is right.

Nothing here traces any family's checksum routine; that is ticket 07. The report says so.

    python -m tsmec.build.golden --platform tt3-v1
    python -m tsmec.build.golden --platform all --archive /path/to/extracted/archive

Exit codes match golden.py: 0 identical/consistent or nothing to check (the set is skipped as a
whole when ANY of its files is absent: a partial run must never look like the full gate passing),
1 a difference or inconsistency, 2 the check could not run (fixture drift, assembly failure).
"""
from __future__ import annotations

import hashlib
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import asm6811, checksum, golden
from . import golden_sets as gs

CHKFIX_PREFIX = "CHKFIX_"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _chkfix_address(symbols: dict[str, int]) -> int | None:
    for name, addr in symbols.items():
        if name.upper().startswith(CHKFIX_PREFIX):
            return addr
    return None


def _symbol(symbols: dict[str, int], name: str) -> int | None:
    want = name.lower()
    for k, v in symbols.items():
        if k.lower() == want:
            return v
    return None


@dataclass
class PlatformReport(golden.Report):
    """A `golden.Report` that knows which registered set it describes, so it can say what the set cannot prove."""

    gset: gs.GoldenSet | None = None

    def text(self) -> str:
        g = self.gset
        assert g is not None
        head = f"golden set [{g.platform}]: {g.title}"
        checked = self.passed + self.failed + self.errors
        if not checked:
            why = "; ".join(r.detail for r in self.skipped) or "nothing to check"
            return (f"{head}\n  skipped: {why}\n"
                    f"  to run it: python scripts/fetch_golden_archive.py, then "
                    f"python -m tsmec.build.golden --platform {g.platform}")
        quirks = f", quirks: {', '.join(g.quirks)}" if g.quirks else ""
        lines = [head, f"  assembler {self.assembler}{quirks}, {self.directory}"]
        for r in self.results:
            note = f"  [{'; '.join(r.notes)}]" if r.notes else ""
            if r.status == "pass":
                lines.append(f"  pass  {r.name}{note}")
            elif r.status == "fail":
                lines.append(f"  FAIL  {r.name}  ({len(r.differences)} difference(s)){note}")
                lines.extend(f"        {d.text()}" for d in r.differences)
                if r.detail:
                    lines.append(f"        {r.detail}")
            elif r.status == "skip":
                lines.append(f"  skip  {r.name}: {r.detail}")
            else:
                lines.append(f"  error {r.name}: {r.detail}")
        if g.gap:      # before the count, so the last line (what check_all shows) is the verdict, not the caveat
            lines.append(f"  note: {g.gap}")
        good, total = len(self.passed), len(checked)
        word = "identical to the released BIN" if g.kind == gs.RELEASED_BIN else "consistent"
        mask = (f" (masked: {CHKFIX_PREFIX}* and {golden.MPTUNE_FIX:#06x})" if g.kind == gs.RELEASED_BIN else "")
        if self.failed:
            lines.append(f"{good} of {total} {word}, {len(self.failed)} not{mask}")
        elif self.errors:
            lines.append(f"{good} of {total} {word}, {len(self.errors)} could not be checked{mask}")
        else:
            lines.append(f"{good} of {total} {word}{mask}")
        return "\n".join(lines)


def _assemble_elsewhere(gset: gs.GoldenSet, asm: Path, cal: Path) -> bytes:
    """The same build from copies under other names in a temp folder: it must not depend on where, or
    under what name, the firmware and the tune sit."""
    with tempfile.TemporaryDirectory(prefix="tsmec-golden-platform-") as tmp:
        base = Path(tmp) / "elsewhere"
        base.mkdir()
        asm2, cal2 = base / "firmware-copy.asm", base / ("tune-copy" + cal.suffix)
        shutil.copyfile(asm, asm2)
        shutil.copyfile(cal, cal2)
        return asm6811.assemble(asm2, cal2, quirks=gset.quirks).image


def _model_problems(gset: gs.GoldenSet, res: asm6811.Result, image: bytes, notes: list[str]) -> list[str]:
    """Can the v19 checksum arithmetic be applied to this family's image? Arithmetic only: the firmware's
    own routine is not traced here (ticket 07), and `fix()` then `is_valid()` is true for any image whose
    correction byte is outside the summed-and-compared bytes, so the pinned ECUID address is what makes
    this more than a tautology."""
    problems = []
    ecuid = _symbol(res.symbols, "ENDITM_ECUID")
    if ecuid is None:
        problems.append("no ENDITM_ECUID symbol: the firmware's compare byte cannot be located")
    elif ecuid + 1 != gset.ecuid_target:
        problems.append(f"firmware compare byte (ENDITM_ECUID+1) is {ecuid + 1:#06x}, pinned {gset.ecuid_target:#06x}")
    fix_at = checksum.MPTUNE_FIX if checksum.MPTUNE_FIX not in res.used else _chkfix_address(res.symbols)
    if fix_at is None:
        problems.append(f"{checksum.MPTUNE_FIX:#06x} is occupied and the source has no {CHKFIX_PREFIX}* byte to correct with")
        return problems
    try:
        fixed = checksum.fix(image, fix_at)
    except ValueError as e:
        problems.append(str(e))
        return problems
    if not checksum.is_valid(fixed):
        problems.append(f"the v19 checksum does not validate after the correction at {fix_at:#06x}")
    else:
        notes.append(f"checksum arithmetic ok, correction at {fix_at:#06x}")
    return problems


def _check_released(im: gs.GoldenImage, res: asm6811.Result, ref: Path, cal: Path) -> golden.Result:
    chkfix = _chkfix_address(res.symbols)
    if chkfix is None:
        return golden.Result(im.name, "error", detail=f"no {CHKFIX_PREFIX}* symbol: cannot name the masked byte", cal=cal)
    masked = (chkfix, golden.MPTUNE_FIX)
    reference = ref.read_bytes()
    try:
        diffs = golden.compare_images(res.image, reference, res.symbols, masked)
        hits = golden.masked_differences(res.image, reference, masked)
    except golden.GoldenError as e:
        return golden.Result(im.name, "error", detail=str(e), cal=cal)
    notes = [f"released BIN sha256 {(im.ref_sha256 or '')[:12]}"]
    notes.append("released BIN satisfies the byte-sum model" if checksum.is_valid(reference)
                 else "released BIN does NOT satisfy the byte-sum model")
    return golden.Result(im.name, "fail" if diffs else "pass", diffs, hits, cal=cal, notes=notes)


def _check_consistency(gset: gs.GoldenSet, im: gs.GoldenImage, res: asm6811.Result, asm: Path, cal: Path) -> golden.Result:
    problems: list[str] = []
    notes: list[str] = []
    image = res.image
    below = sum(1 for a in res.used if a < asm6811.ROM_BASE)
    if below:
        problems.append(f"{below} byte(s) assembled below {asm6811.ROM_BASE:#06x}, outside the 32K ROM image")
    vector = checksum.reset_vector(image)
    if checksum.reset_ok(image):
        notes.append(f"reset {vector:#06x}")
    else:
        problems.append(f"reset vector {vector:#06x} is not inside the ROM")
    try:
        again = _assemble_elsewhere(gset, asm, cal)
    except asm6811.AsmError as e:
        problems.append(f"the copy built elsewhere failed to assemble: {e}")
    else:
        if again == image:
            notes.append("deterministic")
        else:
            problems.append(f"a second build from a copy elsewhere differs in {sum(a != b for a, b in zip(again, image))} byte(s)")
    if gset.checksum == gs.MODEL_V19:
        problems += _model_problems(gset, res, image, notes)
    else:
        notes.append("checksum not checked")
    return golden.Result(im.name, "fail" if problems else "pass", detail="; ".join(problems), cal=cal, notes=notes)


def check_image(gset: gs.GoldenSet, im: gs.GoldenImage, folder: Path) -> golden.Result:
    """One image of a registered set: verify the pins, assemble, then run the set's kind of check."""
    asm, cal = folder / gset.firmware, folder / im.cal
    ref = folder / im.ref if im.ref else None
    pins = [(gset.firmware, gset.firmware_sha256), (im.cal, im.cal_sha256)] + ([(im.ref, im.ref_sha256)] if im.ref else [])
    drift = [name for name, want in pins if _sha(folder / name) != want]
    if drift:
        return golden.Result(im.name, "error", cal=cal, detail=(
            f"fixture drift: {', '.join(drift)} does not match the SHA-256 pinned in golden_sets.py "
            f"(re-extract with scripts/fetch_golden_archive.py)"))
    try:
        res = asm6811.assemble(asm, cal, quirks=gset.quirks)
    except asm6811.AsmError as e:
        return golden.Result(im.name, "error", detail=str(e), cal=cal)
    if gset.kind == gs.RELEASED_BIN:
        assert ref is not None
        return _check_released(im, res, ref, cal)
    return _check_consistency(gset, im, res, asm, cal)


def check_set(gset: gs.GoldenSet | str, archive: Path | str | None = None, assembler: str = "python") -> PlatformReport:
    """Run one registered non-v19 set. `archive` defaults to `golden_sets.archive_dir()`."""
    if isinstance(gset, str):
        gset = gs.get(gset)
    if gset.legacy:
        raise golden.GoldenError(f"{gset.platform} is checked by golden.check(), not golden_platforms")
    if assembler != "python":
        raise golden.GoldenError(f"the {gset.platform} set is built with the built-in assembler only; ASxxxx "
                                 f"parity for it is a test (tests/test_golden_platforms.py), not a gate mode")
    root = Path(archive) if archive is not None else gs.archive_dir()
    folder = root / gset.dirname
    missing = gs.missing_files(gset, root)
    if missing:
        shown = ", ".join(missing[:3]) + (f" (+{len(missing) - 3} more)" if len(missing) > 3 else "")
        return PlatformReport(assembler, [golden.Result(gset.platform, "skip", detail=f"{len(missing)} file(s) missing in {folder}: {shown}")],
                              folder, gset=gset)
    results = [check_image(gset, im, folder) for im in gset.images]
    return PlatformReport(assembler, results, folder, gset=gset)
