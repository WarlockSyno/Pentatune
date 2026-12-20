# Golden sets by platform

The golden gate is the suite's regression proof: rebuild known calibrations and compare the result with
something that was not produced by the code under test. Until ticket 06 (the ecu-agnostic program) it
covered one platform, T-SMEC v19. Each platform now registers its own set in
`src/tsmec/build/golden_sets.py`, keyed by platform id; the five-pair v19 gate is the `tsmec-v19` entry and
runs exactly as before (`docs/development.md`, "Golden set check").

Marks used below: **[measured]** = run on 2026-12-19 on the desktop (Python 3.14, ASxxxx V05.50) and
reproduced by a test; **[not traced]** = deliberately out of scope here (the per-family checksum routines are
ticket 07).

## What each set proves, and what it cannot

| platform id | firmware | images | evidence | what a pass means |
|---|---|---:|---|---|
| `tsmec-v19` | T-SMEC v19 | 5 | released BINs (private, `TSMEC_GOLDEN` + the car's pair) | byte-identical rebuild except 0x800C / 0xFF50 |
| `tt3-v1` | T-T3 v1 (1991 Turbo III SBEC) | 2 | **released BINs** | byte-identical rebuild of each BIN except the `CHKFIX_*` byte and 0xFF50 |
| `tt3ii-v1` | T-T3 II v1 | 2 | **released BINs** | same |
| `tsbec-v3` | T-SBEC v3 (1990-91 SBEC) | 9 | **none exists** (ASM-internal only) | every tune assembles, reset vector in ROM, two builds from differently placed copies identical, v19 checksum arithmetic applicable |
| `tglhs-v1` | T-GLHS v1 (Shelby GLHS) | 2 | **none exists** (ASM-internal only) | every tune assembles, reset vector in ROM, deterministic; checksum **not checked** |

Reading the table honestly:

* **T3 / T3 II are real cross-checks.** The archive zips ship the BINs MPTune produced. [measured] all four
  images rebuild byte-identical except exactly two bytes each: the `CHKFIX_ChecksumFixupValue` byte (its address
  is not fixed here: 0x8EE4 / 0x9190 for T3, 0x8F29 / 0x9201 for T3 II, because it sits in a calibration table that
  changes size; v19's is always 0x800C) and 0xFF50 (the byte MPTune writes its correction into). Both differ in
  all four references, so the mask hides real differences rather than being decoration. The checksum correction
  itself is masked, not reproduced.
* **T-SBEC and T-GLHS have no released BIN anywhere in the archive**, so no image in those sets was ever compared
  with anything a car ran. Their gate is *self-consistency*: it catches an assembler or source regression, not a
  wrong image. This gap is printed with every report of those sets (`GoldenSet.gap`) and is the reason ticket 07
  must not call these families verified on this evidence alone.
  The one external check those images get is `tests/test_golden_platforms.py::test_asxxxx_builds_the_same_images_for_every_family`:
  [measured] the built-in assembler equals real ASxxxx byte for byte over the whole image for all 15 calibrations
  (needs `as6811`/`aslink`; skips without them).
* **The checksum routines are [not traced].** What *is* recorded, as pinned facts a drift would trip over:
  * T3 and T-SBEC: `ENDITM_ECUID` is at 0x8002, so the firmware's own compare byte (`cmpa ENDITM_ECUID+1`) is
    0x8003, which is the byte the v19 model targets. All four released T3 / T3 II BINs satisfy MPTune's model
    (`byte sum == byte at 0x8003`), [measured].
  * **T3 II: open for ticket 07.** `ENDITM_ECUID` is at 0x8004, so the firmware compares byte 0x8005, not 0x8003,
    and the released BINs hold 0x42 / 0x50 there while their byte sum (0x71) equals 0x8003. Whether those BINs
    pass the firmware's own check was not traced. Do not assume the v19 model for T3 II.
  * T-GLHS: no `ENDITM_ECUID` or `CHKFIX_*` symbol; its own routine (`ChecksumLoop`, sums from the chip-ID
    labels) differs, and its code starts at 0xA000 (nothing assembles at 0x8000-0x9FFF), which the v19 memory
    map does not describe. The v19 model is not applied.
* **The ticket text said "8 tunes" for T-SBEC**; the zip holds 9 `.tpl` calibrations (all used) plus
  `TSBEC.MPc` / `TSBEC.MPr` (MPTune project files, not used).
* SBECII has no definition of its own: T3 / T3 II covered those cars (program spec).

## Where the goldens come from

Everything non-v19 comes from five zips in the public turbonator-wiki archive, held in the local clone at
`cars/turbonator-wiki/wiki/data/media_attic/` (the wiki appends a timestamp to every upload):

| set folder | zip | zip SHA-256 |
|---|---|---|
| `t-t3v1` | `t-t3v1.1422378003.zip` | `c30094ed184345b376ee24ce45c73fca3c157683e1e89cb57cbc85345ff0e1cb` |
| `t-t3_iiv1` | `t-t3_iiv1.1422378006.zip` | `0313cc61a4f52300dc1d6d8990ac6c196a7eab621135209921e9ffd3404c4d92` |
| `t-sbec_v3` | `t-sbec_v3.1422378005.zip` | `ff670114be28358ad1fa830c9a1c43ac2e4c9827e980043f2451abc13071ff7a` |
| `t-glhsv1` | `t-glhsv1.1422378002.zip` | `b7ec4c36e7b08075f37894048c77c4f14ff8446af555470fc153bfd0ba1153b5` |

(`t-smec_v19_6.zip` is in the same folder; it is not used: v19 keeps its own gate. [measured] its
`T-SMEC_v19.asm` differs from the copy in `tests/fixtures` in exactly one line, the `.define CalDataFile`
path MPTune rewrites, so the v19 firmware the gate builds is the publicly archived one.)

Every file a set reads (firmware, each calibration, each released BIN) is also pinned by SHA-256 in
`golden_sets.py`. A fixture that does not match its pin is reported as **fixture drift** (exit 2, "could not be
checked"), never as a pass or a quiet skip, so a hand-edited or wrongly extracted file cannot make a golden
meaningless.

**The third-party files are never in this repository** (`AGENTS.md`, non-negotiable 2). Only their names and
hashes are committed. They are extracted into a git-ignored folder:

```bash
python scripts/fetch_golden_archive.py                 # find the zips beside the repo, extract into the default folder
python scripts/fetch_golden_archive.py --list          # show what it would do; changes nothing
python scripts/fetch_golden_archive.py --source /path/to/media_attic --dest /path/to/archive
```

No download happens; the zips are local. The script checks each zip and each member against its pin before
writing, extracts only the files a set reads, writes `<dest>/.gitignore` (`*`) before the first file, and
refuses to write if `git check-ignore` says the destination is not ignored. Environment:

| variable | meaning | default |
|---|---|---|
| `TSMEC_ARCHIVE_ZIPS` | folder holding the wiki zips | a `turbonator-wiki/wiki/data/media_attic` beside the repo or above it |
| `TSMEC_ARCHIVE_FIXTURES` | where the extracted fixtures live | `<fixtures>/archive` |
| `TSMEC_FIXTURES` | the existing private-fixtures folder | `tests/fixtures` |

Layout: `<archive>/<set folder>/<file>`, e.g. `tests/fixtures/archive/t-t3v1/T-T3v1.asm`.

Extract with the script, not by hand: it is what writes the self-ignoring `.gitignore` (the repository has no tracked
ignore file of its own), and `tests/test_fetch_golden_archive.py` fails if anything under the archive folder is
visible to git. The T3 / T3 II pairs use the shipped `.mpt` (the tune each BIN was built from); the `.tpl` beside
it differs only in `;mptbladdr` header values and assembles to the same bytes [measured], so it is not extracted.

## Running them

```bash
python -m tsmec.build.golden --list-platforms           # every set, its kind, and whether its fixtures are present
python -m tsmec.build.golden --platform tt3-v1          # one set (tt3ii-v1, tsbec-v3, tglhs-v1)
python -m tsmec.build.golden --platform all             # v19 first (skips without TSMEC_GOLDEN), then the four
python -m tsmec.build.golden                            # no flag: the v19 five-pair gate, unchanged
python scripts/check_all.py --quick                     # adds one golden:<platform> line per set to the summary
pytest -q tests/test_golden_platforms.py tests/test_fetch_golden_archive.py tests/test_asm6811_quirks.py
```

Exit codes match the v19 gate: 0 identical / consistent, or nothing to check; 1 a difference or inconsistency; 2
the check could not run (fixture drift, assembly failure). A set is skipped **as a whole** when any of its files
is absent, so a partial extraction never looks like a passing set.

`check_all.py` reports each platform as its own gate: `golden` (v19, unchanged command and skip rule) and
`golden:tt3-v1`, `golden:tt3ii-v1`, `golden:tsbec-v3`, `golden:tglhs-v1`. The per-platform gates print
`SKIPPED` with the missing files and the fetch command when the archive is not extracted (always the case on CI,
by decision). They never substitute for the v19 line: a machine without `TSMEC_GOLDEN` still shows `golden`
SKIPPED however complete its archive is.

## Assembler dialect quirks

The family sources use two constructs the v19 source does not; `asm6811.assemble(..., quirks=...)` accepts them
only when asked, so the v19 build is strictly unchanged. Both are [measured] against ASxxxx V05.50 and the
released BINs:

* `chem`: `chem2 title ...` header lines and `.chem 3 n LB600 ...` calibration-metadata lines. ASxxxx rejects
  each with an `o` error, still writes the object file and emits no bytes for the line (a plain `as6811` run of
  T3 exits 2 yet its image equals the released BIN apart from the masked bytes). The quirk skips the lines the
  same way and records each in `Result.messages`. This also means `build.pipeline`'s ASxxxx path, which treats any
  `?ASxxxx-Error` as a failure, cannot build these sources as it stands: that is ticket 07's build-parity item.
* `hash-expr` (T-GLHS only): `anda ~#flg_bit5` and `andb ~#0x20` assemble as *extended-mode* ANDs of $FFDF
  (`B4 FF DF`, `F4 FF DF`) - ASxxxx ignores the `#` after `~`. The author plainly meant an immediate; the bytes
  ASxxxx produces are what MPTune built, so those are what is reproduced. Worth a look when the GLHS source is
  next reviewed (a likely latent bug in the original).

## Adding a platform

1. Put the public source zip's SHA-256 and every used file's SHA-256 in a new `GoldenSet` in `golden_sets.py`
   (`RELEASED_BIN` only if a released BIN exists; otherwise `CONSISTENCY`, and write the gap in `gap=`).
2. Add the asm6811 quirks it needs (measure them against ASxxxx; never guess).
3. Run `scripts/fetch_golden_archive.py`, then `python -m tsmec.build.golden --platform <id>`.
4. `check_all.py` and the tests pick the new set up from the registry; adjust the counts in
   `test_the_documented_inventory_of_the_archive_sets`.
