"""Golden-set byte-identity check (playbook task P1-T1, "everything else depends on this").

Assemble the T-SMEC firmware source once per golden calibration, compare each
image with its reference BIN byte for byte, and report every difference by
address with the nearest assembler label. Two bytes are masked and only two:
0x800C (CHKFIX_ChecksumFixupValue) and 0xFF50 (the byte MPTune writes its
checksum correction into), because both are written after assembly and the
assembler output legitimately differs there. Every other byte, including the
last one at 0xFFFE/0xFFFF, is compared and must match.

The golden calibrations are third-party files and are never published, so the
check skips instead of failing when they are absent:

    TSMEC_GOLDEN=/path/to/_reference python -m tsmec.build.golden
    python -m tsmec.build.golden --golden /path --assembler asxxxx

`TSMEC_GOLDEN` names a folder of `*.mpt` files, each with a matching `*.bin` of
the same stem (the archived 22/25 ATX/MTX calibrations and their BINs). The
fifth pair is the car's own, read from `tests/fixtures` or `TSMEC_FIXTURES`.
With `TSMEC_GOLDEN` unset or missing the whole check is skipped and the exit
code is 0: a partial run over one pair must never look like the five-pair gate
passing. Exit code is 1 when any image differs, 2 when assembly or setup fails.

Platform-keyed sets (ticket 06). The five-pair check above is the platform `tsmec-v19` and runs
exactly as before when no platform is named. Other platforms register their own set in
`golden_sets.GOLDEN_SETS` (T3, T3 II with released BINs; T-SBEC v3 and T-GLHS, which have none and
are gated on ASM-internal consistency only); their fixtures are extracted from the public archive
by `scripts/fetch_golden_archive.py` into a git-ignored folder and checked by `golden_platforms`:

    python -m tsmec.build.golden --list-platforms
    python -m tsmec.build.golden --platform tt3-v1          # or tt3ii-v1, tsbec-v3, tglhs-v1, all

See docs/golden-sets.md for where every golden comes from and what each set can and cannot prove.

Status of the two assembler paths, stated honestly:

* built-in assembler (`assembler="python"`, `asm6811.assemble`): [measured],
  see `tests/test_golden.py`.
* ASxxxx (`assembler="asxxxx"`, through `build.pipeline` and the `smec.lst`
  symbol table): [unverified]. ASxxxx V5 is not installed in this environment,
  so the code path is written and reviewed but has not been run against the
  golden set. Run it where as6811/aslink are on PATH (or pass `--asx-dir`) to
  turn that into a measured result.
"""
from __future__ import annotations

import argparse
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import asm6811, checksum, golden_sets, pipeline

ROM_BASE = checksum.ROM_BASE
ROM_SIZE = checksum.ROM_SIZE      # both from the profile since ticket 03 (build/checksum.py)
ROM_LAST = ROM_BASE + ROM_SIZE - 1

GOLDEN_ENV = "TSMEC_GOLDEN"
FIXTURES_ENV = "TSMEC_FIXTURES"

CHKFIX = 0x800C        # CHKFIX_ChecksumFixupValue, the firmware's own spare byte
MPTUNE_FIX = checksum.MPTUNE_FIX   # where MPTune (and this suite) puts the checksum correction
MASKED = (CHKFIX, MPTUNE_FIX)

CAR_PAIR = ("car_3bar.mpt", "car_3bar.bin")
DEFAULT_FIRMWARE = "T-SMEC_v19.asm"


class GoldenError(RuntimeError):
    """The check could not run (missing setup, unusable assembler)."""


def fixtures_dir() -> Path:
    """`TSMEC_FIXTURES` if set, else the repo's git-ignored `tests/fixtures`."""
    return Path(os.environ.get(FIXTURES_ENV) or Path(__file__).resolve().parents[3] / "tests" / "fixtures")


def firmware_path(fixtures: Path | str | None = None) -> Path:
    return (Path(fixtures) if fixtures is not None else fixtures_dir()) / DEFAULT_FIRMWARE


@dataclass(frozen=True)
class Pair:
    """One calibration and the reference image it has to rebuild."""

    name: str
    cal: Path
    ref: Path


@dataclass
class Discovery:
    directory: Path | None
    pairs: list[Pair] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (name, why)


def discover(golden_dir: Path | str | None = None, fixtures: Path | str | None = None) -> Discovery:
    """Golden pairs from `golden_dir` (default `$TSMEC_GOLDEN`), plus the car's own pair.

    A pair needs both the `.mpt` and the `.bin`; a calibration without its BIN is
    listed as skipped, never waited on and never failed.
    """
    raw = str(golden_dir) if golden_dir is not None else os.environ.get(GOLDEN_ENV, "")
    if not raw.strip():
        return Discovery(None, [], [("<golden>", f"{GOLDEN_ENV} is not set")])
    directory = Path(raw).expanduser()
    if not directory.is_dir():
        return Discovery(directory, [], [("<golden>", f"{directory} is not a directory")])

    pairs: list[Pair] = []
    skipped: list[tuple[str, str]] = []
    for cal in sorted(directory.glob("*.mpt")):
        ref = cal.with_suffix(".bin")
        if ref.is_file():
            pairs.append(Pair(cal.stem, cal, ref))
        else:
            skipped.append((cal.stem, f"no {ref.name} beside {cal.name}"))
    if not pairs and not skipped:
        skipped.append(("<golden>", f"no *.mpt + *.bin pairs in {directory}"))

    fix = Path(fixtures) if fixtures is not None else fixtures_dir()
    car_cal, car_ref = fix / CAR_PAIR[0], fix / CAR_PAIR[1]
    if car_cal.is_file() and car_ref.is_file():
        pairs.append(Pair(car_cal.stem, car_cal, car_ref))
    else:
        missing = ", ".join(p.name for p in (car_cal, car_ref) if not p.is_file())
        skipped.append((car_cal.stem, f"{missing} not in {fix}"))
    return Discovery(directory, pairs, skipped)


def nearest_label(symbols: dict[str, int], address: int) -> tuple[str, int]:
    """Greatest symbol address at or below `address` (within ROM), plus the offset.

    Returns ("", 0) when no symbol is at or below it. Ties at the same address
    pick the alphabetically first name, so the report is stable run to run.
    """
    best_name, best_addr = "", None
    for name, addr in symbols.items():
        if not (ROM_BASE <= addr <= ROM_LAST) or addr > address:
            continue
        if best_addr is None or addr > best_addr or (addr == best_addr and name < best_name):
            best_name, best_addr = name, addr
    return best_name, (address - best_addr if best_addr is not None else 0)


@dataclass(frozen=True)
class Difference:
    address: int
    expected: int   # the reference image's byte
    got: int        # the assembled image's byte
    label: str = ""
    offset: int = 0  # bytes past `label`

    def text(self) -> str:
        where = f"{self.label}+{self.offset:#04x}" if self.label else "(no label at or below it)"
        return f"{self.address:#06x} expected 0x{self.expected:02x} got 0x{self.got:02x}  {where}"


def compare_images(image: bytes, reference: bytes, symbols: dict[str, int] | None = None,
                   masked: tuple[int, ...] = MASKED) -> list[Difference]:
    """Every unmasked byte where `image` (32K, 0x8000-0xFFFF) differs from `reference`.

    `masked` are addresses, not offsets, and defaults to exactly the two checksum
    bytes the playbook names.
    """
    image, reference = bytes(image), bytes(reference)
    if len(image) != ROM_SIZE or len(reference) != ROM_SIZE:
        raise GoldenError(f"expected two {ROM_SIZE}-byte images, got {len(image)} and {len(reference)}")
    mask = frozenset(masked)
    out = []
    for offset, (got, expected) in enumerate(zip(image, reference)):
        if got == expected or ROM_BASE + offset in mask:
            continue
        label, delta = nearest_label(symbols or {}, ROM_BASE + offset)
        out.append(Difference(ROM_BASE + offset, expected, got, label, delta))
    return out


def masked_differences(image: bytes, reference: bytes, masked: tuple[int, ...] = MASKED) -> list[int]:
    """Which of the masked addresses actually differ (they are expected to)."""
    return [addr for addr in masked if image[addr - ROM_BASE] != reference[addr - ROM_BASE]]


@dataclass
class Result:
    name: str
    status: str                      # "pass", "fail", "skip" or "error"
    differences: list[Difference] = field(default_factory=list)
    masked_hits: list[int] = field(default_factory=list)
    detail: str = ""                 # skip reason or error message
    cal: Path | None = None
    notes: list[str] = field(default_factory=list)  # short facts a platform set reports per image (golden_platforms)

    @property
    def ok(self) -> bool:
        return self.status in ("pass", "skip")


@dataclass
class Report:
    assembler: str
    results: list[Result] = field(default_factory=list)
    directory: Path | None = None
    masked: tuple[int, ...] = MASKED

    @property
    def passed(self) -> list[Result]:
        return [r for r in self.results if r.status == "pass"]

    @property
    def failed(self) -> list[Result]:
        return [r for r in self.results if r.status == "fail"]

    @property
    def skipped(self) -> list[Result]:
        return [r for r in self.results if r.status == "skip"]

    @property
    def errors(self) -> list[Result]:
        return [r for r in self.results if r.status == "error"]

    @property
    def ok(self) -> bool:
        return not self.failed and not self.errors

    @property
    def exit_code(self) -> int:
        """0 when every image is identical (or nothing could be checked), 1 on a
        difference, 2 when the check itself could not run."""
        if self.errors:
            return 2
        return 1 if self.failed else 0

    def text(self) -> str:
        checked = self.passed + self.failed + self.errors
        if not checked:
            why = "; ".join(f"{r.name}: {r.detail}" for r in self.skipped) or "nothing to check"
            return (f"golden set: skipped ({why})\n"
                    f"  to run it: {GOLDEN_ENV}=/path/to/_reference python -m tsmec.build.golden")
        head = f"golden set: {len(checked)} pair(s), assembler {self.assembler}"
        if self.directory is not None:
            head += f", {self.directory}"
        lines = [head]
        for r in self.results:
            if r.status == "pass":
                note = ""
                if r.masked_hits:
                    note = " (masked bytes differ as expected: " + ", ".join(
                        f"{a:#06x}" for a in r.masked_hits) + ")"
                lines.append(f"  pass  {r.name}{note}")
            elif r.status == "fail":
                lines.append(f"  FAIL  {r.name}  ({len(r.differences)} difference(s))")
                lines.extend(f"        {d.text()}" for d in r.differences)
            elif r.status == "skip":
                lines.append(f"  skip  {r.name}: {r.detail}")
            else:
                lines.append(f"  error {r.name}: {r.detail}")
        identical = len(self.passed)
        total = len(self.passed) + len(self.failed) + len(self.errors)
        mask_note = ", ".join(f"{a:#06x}" for a in self.masked)
        if self.failed:
            lines.append(f"{identical} of {total} identical, {len(self.failed)} different "
                         f"(masked: {mask_note})")
        elif self.errors:
            lines.append(f"{identical} of {total} identical, {len(self.errors)} could not be built")
        else:
            lines.append(f"{identical} of {total} identical (masked: {mask_note})")
        return "\n".join(lines)


def _assemble_python(asm: Path, cal: Path) -> tuple[bytes, dict[str, int]]:
    res = asm6811.assemble(asm, cal)
    return res.image, res.symbols


def _assemble_asxxxx(asm: Path, cal: Path, asx_dir: Path | None) -> tuple[bytes, dict[str, int]]:
    """Build through ASxxxx (as6811/aslink) with pipeline.build, symbols from the listing."""
    from ..emu.hc11mini import load_symbols

    if not pipeline.asxxxx_available(asx_dir):
        raise GoldenError("as6811 not found; install ASxxxx V5, put it on PATH or pass --asx-dir")
    with tempfile.TemporaryDirectory(prefix="tsmec-golden-asx-") as tmp:
        out = Path(tmp)
        # force=True: this check is about byte identity, not the safety rules; a
        # calibration with findings still has to reproduce its reference image.
        rec = pipeline.build(asm, cal, out, asx_dir=asx_dir, force=True, assembler="asxxxx")
        image = (out / "smec.bin").read_bytes()
        symbols = load_symbols(out / "smec.lst")
    if rec.fix_address and rec.fix_address not in (f"{CHKFIX:#06x}", f"{MPTUNE_FIX:#06x}"):
        raise GoldenError(f"checksum went to {rec.fix_address}, not one of the two masked bytes")
    return image, symbols


def assemble_pair(pair: Pair, asm: Path, assembler: str = "python",
                  asx_dir: Path | None = None) -> tuple[bytes, dict[str, int]]:
    """Assemble one calibration with the built-in assembler or with ASxxxx."""
    if assembler == "python":
        return _assemble_python(asm, pair.cal)
    if assembler == "asxxxx":
        return _assemble_asxxxx(asm, pair.cal, asx_dir)
    raise GoldenError(f"unknown assembler {assembler!r}")


def check_pair(pair: Pair, asm: Path, assembler: str = "python", asx_dir: Path | None = None,
               masked: tuple[int, ...] = MASKED) -> Result:
    """Assemble `pair.cal`, compare with `pair.ref`, and return one result row."""
    for path in (pair.cal, pair.ref):
        if not path.is_file():
            return Result(pair.name, "skip", detail=f"{path} not found", cal=pair.cal)
    if not asm.is_file():
        return Result(pair.name, "skip", detail=f"firmware source {asm} not found", cal=pair.cal)
    try:
        image, symbols = assemble_pair(pair, asm, assembler, asx_dir)
    except (asm6811.AsmError, pipeline.BuildError, GoldenError) as e:
        return Result(pair.name, "error", detail=str(e), cal=pair.cal)
    reference = pair.ref.read_bytes()
    try:
        diffs = compare_images(image, reference, symbols, masked)
        hits = masked_differences(image, reference, masked)
    except GoldenError as e:
        return Result(pair.name, "error", detail=str(e), cal=pair.cal)
    return Result(pair.name, "fail" if diffs else "pass", diffs, hits, cal=pair.cal)


def check(golden_dir: Path | str | None = None, fixtures: Path | str | None = None,
          asm: Path | str | None = None, assembler: str = "python",
          asx_dir: Path | str | None = None, masked: tuple[int, ...] = MASKED) -> Report:
    """The whole gate: discover the five pairs and compare each one.

    `assembler="auto"` tries ASxxxx and falls back to the built-in assembler.
    """
    if assembler == "auto":
        assembler = "asxxxx" if pipeline.asxxxx_available(Path(asx_dir) if asx_dir else None) else "python"
    asx = Path(asx_dir) if asx_dir else None
    found = discover(golden_dir, fixtures)
    if not found.pairs:
        return Report(assembler, [Result(name, "skip", detail=why) for name, why in found.skipped],
                      found.directory, masked)
    source = Path(asm) if asm is not None else firmware_path(fixtures)
    results = [check_pair(p, source, assembler, asx, masked) for p in found.pairs]
    results.extend(Result(name, "skip", detail=why) for name, why in found.skipped)
    return Report(assembler, results, found.directory, masked)


def _platform_listing() -> str:
    rows = ["golden sets by platform:"]
    for g in golden_sets.GOLDEN_SETS:
        if g.legacy:
            rows.append(f"  {g.platform:<9} {g.kind:<12} {g.title}")
        else:
            miss = golden_sets.missing_files(g)
            state = "fixtures present" if not miss else f"{len(miss)} of {len(g.files())} fixture file(s) missing"
            rows.append(f"  {g.platform:<9} {g.kind:<12} {len(g.images)} image(s), {state}: {g.title}")
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tsmec.build.golden",
                                 description="Assemble each golden calibration and compare it "
                                             "byte for byte with its reference BIN.")
    ap.add_argument("--platform", default=golden_sets.V19,
                    help=f"which platform's golden set to run: one of {', '.join(golden_sets.platforms())}, "
                         f"or 'all' (default: {golden_sets.V19}, the five-pair gate)")
    ap.add_argument("--list-platforms", action="store_true", help="list the registered golden sets and exit")
    ap.add_argument("--archive", type=Path, help=f"folder the archive fixtures were extracted into, for the "
                                                f"non-v19 platforms (default: ${golden_sets.ARCHIVE_ENV} or "
                                                f"<fixtures>/archive)")
    ap.add_argument("--golden", type=Path, help=f"folder of *.mpt/*.bin pairs (default: ${GOLDEN_ENV})")
    ap.add_argument("--fixtures", type=Path, help=f"folder holding the car's pair (default: ${FIXTURES_ENV} "
                                                 f"or tests/fixtures)")
    ap.add_argument("--asm", type=Path, help=f"firmware source (default: <fixtures>/{DEFAULT_FIRMWARE})")
    ap.add_argument("--assembler", choices=("python", "asxxxx", "auto"), default=None,
                    help="built-in asm6811 (default), ASxxxx V5, or whichever is installed (tsmec-v19 only)")
    ap.add_argument("--asx-dir", type=Path, help="folder holding as6811/aslink")
    a = ap.parse_args(argv)
    if a.list_platforms:
        print(_platform_listing())
        return 0
    known = golden_sets.platforms()
    if a.platform != "all" and a.platform not in known:
        print(f"unknown platform {a.platform!r}; known: {', '.join(known)}, all")
        return 2
    wanted = list(known) if a.platform == "all" else [a.platform]
    if a.assembler not in (None, "python") and wanted != [golden_sets.V19]:
        print("--assembler asxxxx/auto applies to tsmec-v19 only: the other sets are built with the built-in "
              "assembler")
        return 2

    code = 0
    for i, platform in enumerate(wanted):
        if i:
            print()
        if platform == golden_sets.V19:
            report = check(a.golden, a.fixtures, a.asm, a.assembler or "python", a.asx_dir)
        else:
            from . import golden_platforms   # lazy: the v19 path never needs it
            try:
                report = golden_platforms.check_set(platform, a.archive)
            except GoldenError as e:
                print(f"golden set [{platform}]: could not run: {e}")
                code = max(code, 2)
                continue
        print(report.text())
        code = max(code, report.exit_code)
    return code


if __name__ == "__main__":  # pragma: no cover - exercised through subprocess in tests
    raise SystemExit(main())
