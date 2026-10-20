# Pentatune

<img src="src/tsmec/app/assets/pentatune.svg" width="96" align="right" alt="">

Pentatune is a portable desktop tuning suite for T-SMEC (Dodge SMEC) on Windows and Linux. This is the skeleton from the design doc *A Modern Tuning Suite for T-SMEC*: phase 1 works, and the rest has its place in the code.

## Status

- **Tests:** 570 collected, 568 passing, 2 skipped (need private fixtures) - 83.5% line coverage, held by a coverage ratchet (`scripts/check_coverage.py`) that fails the build on a real drop.
- **CI:** GitHub Actions runs the suite and a PyInstaller build on Ubuntu and Windows for every push and pull request (`.github/workflows/ci.yml`).
- **Hardware:** nothing in this repo has run on the actual ECU yet. The calibration editor, build pipeline and checksum are proven against the car's own tune and BIN; everything serial or flash (hi-speed logger, Ostrich, One ROM, DRB, wideband) is tested only against simulators. See `AGENTS.md` for the rule this protects.
- **Branches:** `main` is the pre-NGC3 T-SMEC baseline (this README describes it). NGC3 ECU work lives only on `dev-pentatune` and `ngc3-round2-merge` and is not merged here. See "Branches" in `AGENTS.md`.

## Documentation map

| Where | For |
|---|---|
| This file | What Pentatune is, how to run it, how it's laid out |
| [`docs/features.md`](docs/features.md) | Every feature in detail: what it does and how it's been verified |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed, newest first |
| [`AGENTS.md`](AGENTS.md) | Rules and conventions for anyone (human or AI agent) changing this repo |
| [`docs/README.md`](docs/README.md) | Index of the process docs (firmware refactor, module system, bench sessions, agent skills) |
| `notes/` | Research findings about the ECU itself, not about this code |

## Run it

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -q            # quick run, ~1 min: skips tests marked slow
pytest -q --full     # everything (or TSMEC_FULL=1), ~5 min
tsmec check "path/to/tune.mpt"
tsmec gui
```

On Linux, Qt needs `libegl1 libgl1 libxkbcommon0 libfontconfig1` if they aren't already installed.

### Golden set check

The firmware refactor gates on five calibrations rebuilding their BINs byte for byte (playbook task P1-T1). The four archived calibrations are third-party files and are not in the repository, so the check reads them from `TSMEC_GOLDEN`, adds the car's own pair from `tests/fixtures`, and skips (exit 0) when the folder is unset or a file is missing:

```bash
TSMEC_GOLDEN=/path/to/_reference python -m tsmec.build.golden
TSMEC_GOLDEN=/path/to/_reference pytest -q tests/test_golden.py
```

It assembles each pair with the built-in assembler, ignores exactly the two bytes the playbook names (0x800C and 0xFF50, both written after assembly), reports any other difference by address with the nearest label, and exits non-zero on one. `--assembler asxxxx` runs the same comparison over ASxxxx output.

### ASxxxx (optional, for the independent cross-check)

`asm6811` is self-contained and the suite works without ASxxxx. Installing it gives a second,
independently-written assembler to compare against, which two tests use when it's on `PATH`
(`as6811` and `aslink`; otherwise they skip): `tests/test_asm6811.py::test_matches_asxxxx_own_6811_test_file`
(rebuilds ASxxxx's own opcode test file and checks every expected byte) and
`tests/test_golden.py::test_asxxxx_builds_the_same_five_images` (also needs `TSMEC_GOLDEN`).

ASxxxx V5.50 source lives in this machine's old Pentatune archive
(`cars/_archive/pentatune/_reference/assembler/`, GPL-3, not vendored into this repo) and is kept
built at `~/.local/src/asxxxx-6811/`. To (re)build just the two binaries this project needs:

```bash
cd ~/.local/src/asxxxx-6811/asxmak/linux/build
mkdir -p ../exe
make as6811 aslink
cp ../exe/as6811 ../exe/aslink ~/.local/bin/   # anywhere on PATH works
```

`as6811 t6811.asm` ships with the ASxxxx distribution and is **not vendored** (ASxxxx's licence):
a copy lives at `tests/fixtures/t6811.asm` (git-ignored, same as the other third-party fixtures),
or point `TSMEC_T6811` at your own copy.

### Test temp directory and slow tests

pytest's temp tree lives under `~/.cache/pentatune/pytest/run-*` (override with `TSMEC_TEST_TMP`, or pass your own `--basetemp`), not `/tmp`: on the desktop test host `/tmp` was found root-owned mode 755 with `/tmp/pytest-of-warlock` gone mid-run, which broke 341 tests with `FileNotFoundError`. The tree is deleted after a green run and kept after a failure.

The one slow test, `test_main_loop_and_oc1_run_10000_simulated_loops_clean` (~220 s of the ~280 s suite), is marked `slow` and shows as a skip unless you pass `--full`. The coverage ratchet always passes `--full`, so the floors still measure it.

### Coverage and the ratchet

```bash
QT_QPA_PLATFORM=offscreen python scripts/check_coverage.py    # suite under coverage + gate
python scripts/check_coverage.py --update-baseline            # ONLY to re-record the floors
```

One command runs pytest under coverage restricted to `src/` (the package is
`src/tsmec`), prints a per-module report, and exits non-zero naming the module
and the drop when any module falls below its floor in
`scripts/coverage_baseline.json`. The baseline carries the date and the
Python/PySide6/pytest/coverage versions of the run that set it, so a later drop
is attributable. The comparison is by percentage with a tolerance
(`tolerance_pp` in the file, per-module overrides possible), so a small edit does
not trip it, and a failing test that still
executes code does not pull a module down. A normal run never writes the
baseline; `--update-baseline` is the explicit flag that does.

Run it with the five private fixtures in place: the floors were recorded with
them, and without them the fixture-backed modules read near 0% and the gate
fires. That is why the gate is not in `.github/workflows/ci.yml`: the fixtures
are not ours to publish, so CI can only run the suite, never this baseline.

Cause of the shutdown aborts (ticket 11): each GUI test file used to build its own
`QApplication` and let it go, and widgets that outlived it were destroyed twice by
PySide's exit hook (SIGBUS, exit 135, after the summary or mid-run). `tests/conftest.py` now
holds one app for the session and clears widgets before it goes; ten consecutive quick runs and
one `--full` run exit 0. The recipe below stays as a fallback should a different crash appear.

Conditional recipe: if the full run dies with `Fatal Python error:
none_dealloc` (exit 134, no failure line) after the GUI tests have all passed,
that is the shiboken refcount bug recorded for Python 3.11 with PySide6 6.12;
it did NOT reproduce on the Python 3.13.12 venv the baseline was measured on.
If you do hit it, the crashed run is not a coverage result: re-measure with
`python scripts/check_coverage.py --per-file` (one `coverage run -a` per test
file, one combined report) or with `--pytest-args="-k not app"` to skip the GUI
modules, and `--report FILE` re-checks a saved coverage json without re-running.

## Portable build

```bash
pyinstaller packaging/tsmec.spec --noconfirm
```

This produces `dist/pentatune/`, a folder you can zip and run anywhere with no install. `pentatune` opens the app, and `pentatune cli check tune.mpt` runs the command line. Installed with pip, the commands are `pentatune-gui` and `pentatune` (the old `tsmec-gui` and `tsmec` still work).

For a Linux menu entry and taskbar icon: copy `packaging/pentatune.desktop` to `~/.local/share/applications/` and `packaging/pentatune.png` to `~/.local/share/icons/hicolor/256x256/apps/`. The Windows build uses `packaging/pentatune.ico`. Build on each OS for that OS. `.github/workflows/ci.yml` builds both on every push once this is in a GitHub repo. The Linux folder is about 170 MB today; trimming unused Qt modules will shrink it.

## Layout

```
src/tsmec/
  cal/       parser.py (load/edit/save), model.py, curves.py, convert.py (MAP sensor, injectors),
             fuel.py, autotune.py, boost.py, knock.py, history.py, cursor.py, timing.py, ramp.py, meta.py, binimage.py
  checks/    rules.py (add a rule = one decorated function + a test)
  build/     pipeline.py, asm6811.py (built-in assembler), checksum.py, s19.py, signatures.py
  logger/    channels.py, sources.py, logfile.py (CSV + BIN hash header), watchdog.py, wideband.py
  analysis/  report.py, dyno.py
  emu/       hc11mini.py (from smec_tools), firmware.py (run routines against a tune)
  app/       main.py (window, tabs), widgets.py (editors, plots, gauges), dialogs.py (Tools menu),
             panels.py (alarms, boost, knock, dyno, history, banks, wideband), emulator.py
  ostrich.py Moates Ostrich 2.0 driver and live sync
  cli.py
tests/       fixtures/ = the car's current 3-bar tune and BIN, plus the protect template
scripts/     check_coverage.py: per-module coverage report and the ratchet gate
             (floors in scripts/coverage_baseline.json)
docs/        how the project is built and changed (the firmware refactor playbook,
             the module system design)
notes/       research and findings about the ECU itself, not about this code
packaging/   PyInstaller spec and launcher
```

### docs/ and notes/

`docs/` is about the work: how to change the firmware safely, and how the module
system is designed. `notes/` is about the ECU: what the research found out, what
the firmware really does with each table, and the feature ideas that came from
it. The split is not cosmetic: `emu/footprint.py` and `cal/drivetrain.py` cite
`notes/firmware-enhancements.md` in their comments, and the footprint report is
regenerated into `notes/feature-footprint.md` by `tsmec footprint`.

| File | What it is |
|---|---|
| `docs/firmware-refactor-playbook.md` | Ground rules and phase plan for refactoring T-SMEC v19 without ever changing engine behaviour by accident (golden set, proof levels, the 68HC11 rules). |
| `docs/tsmec-module-system.md` | The four-layer design: build-time modules, the OUTMAP output router, user-defined outputs, and the module segment / segment swap. |
| `notes/feature-footprint.md` | Generated by `tsmec footprint ASM TUNE.mpt --out notes/feature-footprint.md`: per-feature code, RAM, tables and outputs, and what removing each unused feature frees. |
| `notes/firmware-enhancements.md` | What the processor has left (ROM, RAM, CPU, EEPROM), the byte-by-byte RAM reclaim list, and the enhancement ideas with their costs and risks. |
| `notes/onerom.md` | One ROM as an Ostrich replacement: what the research found, and the causes of the inconsistent starts. |
| `notes/onerom-coprocessor-report.md` | One ROM as a coprocessor: the six channels the two chips can talk over, and the bench test the address-trace features all depend on. |
| `notes/tsmec-ideas-from-other-tuners.md` | Features worth borrowing from HP Tuners, TunerStudio, Hondata, Haltech and others, with the forum and manual evidence for each. |
| `docs/features.md` | Full feature-by-feature reference: what each piece does, which module implements it, and how it has been verified. The old README table, moved here. |
| `docs/bench-runbook.md` | The script for the first hardware sessions with the car: step order, what each step proves, what to capture. |
| `docs/bench-fixtures.md` | Schema for turning a bench session into a replayable fixture, for whoever imports a new capture. |
| `docs/agents/` | Conventions an AI agent (or a human skimming for the same thing) needs before touching this repo: the local issue tracker format (`issue-tracker.md`), triage label strings (`triage-labels.md`), and domain-doc layout (`domain.md`). |
| `CHANGELOG.md` | Notable changes, newest first. |

## License

Pentatune is free software under the GNU General Public License v3 or later (see `LICENSE`). You can use, change and share it, including commercially, but anything you distribute that is built on it must also be released under the GPL with its source.

The Pentatune name, icon and wordmark are not covered by the GPL, and neither are the T-SMEC firmware files, stock tunes or BINs. `NOTICE` says what each is and who owns it. The wordmark uses Iconian Fonts' Dodger, which is free for non-commercial use.
