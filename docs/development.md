# Developing Pentatune

Everything for people building, testing or changing Pentatune. If you only want to use it, the [README](../README.md) is all you need. Rules for anyone changing this repo (human or AI agent) are in [`AGENTS.md`](../AGENTS.md).

## Project status

- **Tests:** counts change with every commit, so none is written down here; see "Measuring the suite" below. Line coverage is held by a coverage ratchet (`scripts/check_coverage.py`, floors in `scripts/coverage_baseline.json`) that fails the build on a real drop.
- **CI:** GitHub Actions runs the suite and a PyInstaller build on Ubuntu and Windows for every push to main and every pull request (`.github/workflows/ci.yml`; a branch is tested through its pull request, so push-only branches are not built). A newer push to the same branch or pull request cancels the older run; only main uploads the build artifact (3 days).
- **Hardware:** nothing in this repo has run on the actual ECU yet. The calibration editor, build pipeline and checksum are proven against the car's own tune and BIN; everything serial or flash (hi-speed logger, Ostrich, One ROM, DRB, wideband) is tested only against simulators. See `AGENTS.md` for the rule this protects.
- **Branches:** `main` is the pre-NGC3 T-SMEC baseline (the README describes it). NGC3 ECU work lives only on `dev-pentatune` and `ngc3-round2-merge` and is not merged here. See "Branches" in `AGENTS.md`.


## Set up and test

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -q            # quick run: skips tests marked slow
pytest -q --full     # everything (or TSMEC_FULL=1)
pytest -q -n auto    # the suite on every core (pytest-xdist): the everyday run
pytest -q -n auto -m "not slow"          # the fast everyday run: everything except the deliberately-slow tests
pytest -q -n auto --full                 # the complete suite, in parallel
ruff check .         # lint (minimal rules: F, E9, B006, B008; the code is not auto-formatted)
pentatune check "path/to/tune.mpt"
pentatune gui
```

On Linux, Qt needs `libegl1 libgl1 libxkbcommon0 libfontconfig1` if they aren't already installed.

### Parallel runs (pytest-xdist)

`pytest-xdist` is a dev dependency; `pytest -n auto` runs the suite on every core (each worker gets
its own temp tree and its own `TSMEC_SETTINGS`/`TSMEC_REPORTS` paths — the suite is written so no
test shares state across workers). The CI skip-budget guard keeps working under `-n auto`: it is
evaluated once on the controller, never per worker (measured 2026-12-18 on the 16-core dev box: full
suite `--full -n auto` about 5 minutes, `-m "not slow"` about 1 minute).

The `slow` marker names the deliberately-slow tests (hardware-thread joins that wait out real
timeouts, emulator near-real-time runs, watchdog grace periods, and the ~220 s hardware-model run):
`-m "not slow"` deselects them for a fast everyday run; `--full` (or `TSMEC_FULL=1`) keeps them, and
CI runs the complete suite through `scripts/check_all.py`, whose pytest gate uses `-n auto` too.

### GUI hardware worker mode

The GUI runs Ostrich and One ROM traffic on the hardware worker by default. `TSMEC_HW_THREADED` is read when the
main window is created: unset, `1`, `true`, `yes`, and `on` select threaded mode; `0`, `false`, `no`, and `off`
select the legacy synchronous path. Values are case-insensitive and surrounding whitespace is ignored. An invalid
value also selects the synchronous path, preserving the old exact-`1` fallback instead of enabling worker-owned
hardware traffic by accident. The worker and busy widget are absent in that explicit opt-out mode.

### Measuring the suite

Do not trust a number in a document; measure it:

```bash
pytest -q --collect-only | tail -1   # how many tests exist
time pytest -q -n auto -rs           # passed / skipped summary, wall time on this machine, and why each skip skipped
```

With no private fixtures, every test that needs them skips, so a green run with many skips covered less
(see `CONTRIBUTING.md`). Compare the skip count and the `-rs` reasons, not just the exit code.

### Why tests skip on a full-fixture machine (measured)

`pytest -q -rs` with all six private fixtures in `TSMEC_FIXTURES` and nothing else set, Windows 11, Python 3.12,
PySide6 offscreen, v0.1.0 plus the CLI fixes: **1654 passed, 21 skipped** (21 → 27 since ticket 56 added five
slow marks; only the slow row below changed). Every skip is intended; none is a
Windows path or fixture-discovery problem.

| Skips | Reason | Run them with |
|---:|---|---|
| 6 | `TSMEC_LOG` not set: no real car log on this machine (`test_analysis_real_log.py`) | point `TSMEC_LOG` at a real log |
| 6 | `TSMEC_GOLDEN` not set: the four archived third-party calibrations are private (`test_golden.py`) | point `TSMEC_GOLDEN` at the archive |
| 4 | archive fixtures not extracted: the T3 / T3 II released-BIN rebuild, the planted-change/tamper check, the T-SBEC / T-GLHS consistency sets and the ASxxxx parity over all 15 archive images (`test_golden_platforms.py`; added by ticket 06, after the measurement above) | `python scripts/fetch_golden_archive.py` (the parity test also needs ASxxxx) |
| 4 | ASxxxx (`as6811`/`aslink`) not on PATH: `test_asm6811` (1), `test_asxxxx_warnings` (2), `test_golden` parity (1) | install ASxxxx, see below |
| 8 | slow tests, opt-in (`test_hardware_model` 1, `test_scenarios` 3, `test_diffharness` 1, `test_replay_check` 2, `test_hw_threaded_exit` quit-busy 1; ticket 56 added the last seven) | `--full` or `TSMEC_FULL=1` |
| 2 | Windows only: `subprocess.run` itself waits for a grandchild that holds the pipes after a kill (`test_proc_cancel`) | cannot run on Windows by design |
| 1 | POSIX only: directory fsync (`test_review_leftovers`) | run on Linux/macOS |

Linux (CachyOS, Python 3.14, ASxxxx installed) skips 24 on the same footing: the 6 real-log, 7 golden-set (the
parity test skips there for `TSMEC_GOLDEN`, not for ASxxxx) and 8 slow skips, plus 3 Windows file-locking tests
(`test_windows_paths`) that only run on Windows. CI cannot see the fixtures, so the budget guard above
(`CI_SKIP_BUDGET`) is what makes a new skip visible there; the reasons table is the thing to re-measure with `-rs` when that number moves.

A test that needs a private fixture says so with `@pytest.mark.needs_fixtures("car_3bar.mpt")` (name the files;
none named means all five) or, in a fixture or at module level, `conftest.skip_without_fixtures(...)`. Those are
the only way a missing fixture becomes a skip: a `FileNotFoundError` that escapes a test is a failure, not a
skip. New tests should use `tests/synth.py` (the `synth_mpt` fixture) instead, so CI runs them.

With `CI=true` the run also fails when more tests skip than `CI_SKIP_BUDGET` in `tests/conftest.py` (the number
skipped with no fixtures when the guard was added). Port the new skip to the synthetic tune, or raise the
budget in the same change if the skip is deliberate; lower it when tests move off the fixtures.

### Golden set check

The firmware refactor gates on five calibrations rebuilding their BINs byte for byte (playbook task P1-T1). The four archived calibrations are third-party files and are not in the repository, so the check reads them from `TSMEC_GOLDEN`, adds the car's own pair from `tests/fixtures`, and skips (exit 0) when the folder is unset or a file is missing:

```bash
TSMEC_GOLDEN=/path/to/_reference python -m tsmec.build.golden
TSMEC_GOLDEN=/path/to/_reference pytest -q tests/test_golden.py
```

It assembles each pair with the built-in assembler, ignores exactly the two bytes the playbook names (0x800C and 0xFF50, both written after assembly), reports any other difference by address with the nearest label, and exits non-zero on one. `--assembler asxxxx` runs the same comparison over ASxxxx output.

That is the platform `tsmec-v19`. Other platforms register their own golden sets (T3 and T3 II rebuild released BINs; T-SBEC v3 and T-GLHS have none, so they are gated on ASM-internal consistency only), keyed by platform id: `python -m tsmec.build.golden --list-platforms`, `--platform tt3-v1`, `--platform all`. Their fixtures come from the public turbonator-wiki archive, extracted by `python scripts/fetch_golden_archive.py` into a git-ignored folder (`TSMEC_ARCHIVE_FIXTURES`, default `tests/fixtures/archive`); with no flag the command is still the v19 gate, byte for byte as before. [`golden-sets.md`](golden-sets.md) says where every golden comes from and what each set can and cannot prove.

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

### One command: every gate

```bash
QT_QPA_PLATFORM=offscreen python scripts/check_all.py           # everything (the ratchet alone took ~28 min on the dev box)
QT_QPA_PLATFORM=offscreen python scripts/check_all.py --quick   # same, minus the coverage ratchet
```

`scripts/check_all.py` runs the gates below in order, streams their output, then prints one
`PASS` / `FAIL` / `SKIPPED` line per gate and exits 1 if any gate failed (0 otherwise). A
failing gate does not stop the later ones. `QT_QPA_PLATFORM=offscreen` is set for you when unset.

| gate | what it runs | needs |
|---|---|---|
| `ruff` | `ruff check .` with the rules in `pyproject.toml` (F, E9, B006, B008) | `ruff` (in the `[dev]` extra); `SKIPPED` if it is not installed |
| `pytest` | `python -m pytest -q` (quick run; the slow test is left to the ratchet) | nothing; fixture-backed tests skip on their own |
| `lint` | `python -m tsmec.emu.lint ASM CAL`: shared-state findings vs `src/tsmec/emu/lint_baseline.json` (verdicts in `lint_baseline_verdicts.json`) | `T-SMEC_v19.asm`, `car_3bar.mpt` |
| `budgets` | `python -m tsmec.emu.scenarios`: ten scenarios from reset, 10.75 ms loop budget, 34-byte stack hard fail, ROM layout | same two fixtures |
| `ratchet` | `scripts/check_coverage.py` (suite under coverage with `--full`, per-module floors) | all five private fixtures and `TSMEC_GOLDEN` |
| `golden` | `python -m tsmec.build.golden` | `TSMEC_GOLDEN` pointing at a folder |
| `golden:<platform>` (`tt3-v1`, `tt3ii-v1`, `tsbec-v3`, `tglhs-v1`) | `python -m tsmec.build.golden --platform <platform>` | the archive fixtures (`python scripts/fetch_golden_archive.py`); one line per platform, never a substitute for `golden` |

`lint` and `budgets` are also enforced inside `pytest` (`tests/test_lint.py`,
`tests/test_scenarios.py`); the standalone gates run the same code through their own CLIs so a
breach shows up as its own named line. They are not a second implementation.

**SKIPPED means the gate did not run here**, and the reason is printed (which fixtures are
missing, or that `TSMEC_GOLDEN` is unset, or `--quick`). It is not a pass and it does not fail
the run. In particular the ratchet is skipped unless all five private fixtures are present and
`TSMEC_GOLDEN` points at a folder, because its floors were recorded under those conditions
and fire falsely without them (observed: without `TSMEC_GOLDEN`,
`build/golden.py` and `emu/races.py` read 17-19 points under their floors). Read the
summary, not just the exit code: a green run with `SKIPPED` lines covered less.

CI (`.github/workflows/ci.yml`) calls this same command. By decision CI never gets the private
fixtures or the golden set, so there `lint`, `budgets`, `ratchet`, `golden` and every `golden:<platform>` print `SKIPPED`
and only `pytest` gates; the full set runs locally. Nothing in the entry point prints fixture
contents.

`--override NAME=COMMAND` swaps one gate's command (testing hook, used by
`tests/test_check_all.py` and to demonstrate that a failing gate gives a nonzero exit without
editing a baseline or a budget).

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
fires. That is why `scripts/check_all.py` reports the ratchet as SKIPPED, and why
CI (which has no fixtures) never runs this baseline: the fixtures are not ours to publish.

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


## Cutting a release

Releases are built by `.github/workflows/release.yml`. Pushing a tag builds every package and
creates a **draft** GitHub release for you to review and publish. Draft releases are only
visible to you (and other maintainers) until you publish them.

```bash
# 1. set __version__ in src/tsmec/__init__.py (the only place; pyproject.toml reads it), set the newest
#    <release version="..."> in packaging/linux/io.github.WarlockSyno.Pentatune.metainfo.xml to match,
#    rename the CHANGELOG.md [Unreleased] section to "## [VERSION] - DATE" (its text becomes the release
#    notes), then commit and push. `python scripts/release_check.py version` checks all of it offline.
# 2. tag it; the tag must be "v" plus exactly that version (a prerelease uses the PEP 440 spelling in
#    __version__, e.g. 0.2.0rc1 and tag v0.2.0rc1), or the workflow stops before building
git tag vX.Y.Z
git push origin vX.Y.Z
```

| File on the release | Built by |
|---|---|
| `Pentatune-VERSION-windows-setup.exe` | Inno Setup (`packaging/windows/pentatune.iss`). Per-user install by default, optional desktop shortcut. |
| `Pentatune-VERSION-windows-portable.zip` | The PyInstaller folder, zipped. Unzip and run `pentatune.exe`. |
| `Pentatune-VERSION-x86_64.AppImage` | `packaging/linux/build-appimage.sh`. `chmod +x` it and run. |
| `Pentatune-VERSION-x86_64.flatpak` | `packaging/linux/build-flatpak.sh`. `flatpak install --user Pentatune-VERSION-x86_64.flatpak`. |
| `SHA256SUMS.txt` | Checksums of the files above. |

Before the draft release is created the workflow also runs `scripts/check_all.py` and fails if any of the five files
above is missing or empty. The release notes are the CHANGELOG section for the version.

Each package is smoke-tested in the workflow before it is uploaded (starts the app headless; the
Windows installer is installed silently, started and uninstalled). To try the whole thing without
publishing anything, run **Actions > release > Run workflow**: it builds everything and keeps the
files as workflow artifacts, with no release.

Notes:
- **Licences.** The PyInstaller spec bundles `LICENSE`, `NOTICE` and a generated `THIRD_PARTY_LICENSES.txt`
  (`scripts/gen_third_party_licenses.py`, built from the installed package metadata; it names each component and
  points at the upstream licence texts, it does not reproduce them). The installer, AppImage and Flatpak install the
  same three files. How much more to ship (for example the full Qt/LGPL texts) is the owner's decision.
- **Not signed.** Windows SmartScreen may warn about the unsigned installer and portable exe; this has not been verified on a real machine, and it stops once the build is code-signed.
- **Windows CLI.** `pentatune.exe` is a windowed (GUI-subsystem) app, so `pentatune.exe cli ...` prints nothing
  in a terminal. The same folder (portable zip and installed copy) also holds `pentatune-cli.exe`, a console exe
  from the same build: `pentatune-cli check tune.mpt`, `pentatune-cli --help` (no leading `cli`; a bare launch
  prints the usage error and never opens the GUI). The launcher picks the CLI by the exe name: it must start with
  `pentatune-cli`, so a browser's `pentatune-cli (1).exe` still works; any other name opens the GUI. A "no tty and
  no arguments" fallback was rejected: the windowed exe also has no console when started from Explorer.
  `pentatune-cli gui` (the `gui` subcommand) opens the GUI attached to that console, which stays open until the
  window closes; use `pentatune.exe` to start the app. The installer's shortcuts point at `pentatune.exe` only and it
  does not edit PATH: run `pentatune-cli.exe` by path or add the install folder to PATH yourself. The release
  smoke test checks that `pentatune-cli.exe --help` prints the usage text and that `check` on a synthetic tune
  prints its report, in the portable build and in the silently installed copy. AppImage and Flatpak are
  unaffected: the Linux binary already prints to the terminal, so they keep launching `pentatune` (the folder
  also holds an unused `pentatune-cli`, the same program, which `ci.yml` checks on both OSes).
- **CLI exit codes (#38).** `pentatune-cli` (and `pentatune cli`, `python -m tsmec.cli`) exits 0 when done, 1 for
  findings or a failed operation (`check` found an error-level finding, a build or device step failed) and 2 for a
  usage error or a file it cannot read or write (missing, a directory, no permission): that case is one line on
  stderr, `pentatune: error: <path>: <reason>`, not a traceback. `--help` ends with the same list.
- **Flatpak** grants `--device=all` (USB-serial adapters for the Ostrich and logger cable) and
  access to the home folder. Why, and the runtime choice, are in `packaging/linux/README.md`.
- **Building locally.** Linux packages need the PyInstaller folder first, ideally built on an old
  distro (CI uses Ubuntu 22.04) so the bundled libraries run on older systems:
  `pyinstaller packaging/tsmec.spec --noconfirm`, then
  `packaging/linux/build-appimage.sh dist/pentatune 0.1.0 out` and
  `packaging/linux/build-flatpak.sh dist/pentatune 0.1.0 out`, smoke-tested with
  `packaging/linux/smoke-test.sh appimage|flatpak FILE`.

## Pinned release builds

`pyproject.toml` gives version ranges with upper bounds (`PySide6>=6.6,<7`, `pyinstaller>=6.3,<7`, ...), so a plain
`pip install` takes the newest release inside them. The release workflow does not: its Windows, AppImage and
Flatpak jobs run `pip install -r packaging/requirements-release.txt`, which holds the exact version of every package,
including the Qt pieces and PyInstaller's helpers (Windows-only and macOS-only ones carry environment markers).
`ci.yml` keeps installing the ranges (`.[dev,build]`), so a new upstream release breaks a pull request before it
can break a release.

Regenerate the file after changing a dependency range or taking a Dependabot update (uv, universal resolution so
one file serves Linux and Windows on the CI Python):

```bash
uv pip compile pyproject.toml --extra build --universal --python-version 3.12 -o packaging/requirements-release.txt
```

It is generated from `pyproject.toml`, not frozen from a development venv, so it holds exactly what the project
asks for and nothing a developer happened to install. `tests/test_ci_config.py` checks that every pin satisfies the
ranges and that the Qt pieces share one version. Dependabot (`.github/dependabot.yml`) proposes updates to the
actions, to `pyproject.toml` and to this file, with the Qt packages in one pull request.

Not pinned: the Inno Setup on the Windows runner image is used when it is already there; `choco install` is
pinned (`--version=6.7.1`) and only runs when it is not. The Flathub builder and the `org.kde.Platform//6.10` /
`org.kde.Sdk//6.10` runtimes are branches, not versions; they are cached between runs (see `release.yml`) but not
pinned. Actions are `actions/*` (GitHub's own) pinned to a major tag, bumped by Dependabot, not to commit SHAs.

## Portable build

```bash
pip install -e ".[build]"        # PyInstaller (not part of the dev extra)
pyinstaller packaging/tsmec.spec --noconfirm
```

This produces `dist/pentatune/`, a folder you can zip and run anywhere with no install. `pentatune` opens the app, and `pentatune cli check tune.mpt` runs the command line. On Windows the app exe is windowed and prints nothing, so use `pentatune-cli check tune.mpt` there (a console exe in the same folder; on Linux both names print). Installed with pip, the commands are `pentatune-gui` and `pentatune` (the old `tsmec-gui` and `tsmec` still work).

For a Linux menu entry and taskbar icon: copy `packaging/pentatune.desktop` to `~/.local/share/applications/` and `packaging/pentatune.png` to `~/.local/share/icons/hicolor/256x256/apps/`. The Windows build uses `packaging/pentatune.ico`. Build on each OS for that OS. `.github/workflows/ci.yml` builds both on every push once this is in a GitHub repo. The spec drops the Qt libraries, plugins and translations the app cannot load (`packaging/bundle_trim.py`: Quick, Qml, Pdf, VirtualKeyboard, Network, the eglfs/linuxfb/vnc/minimalegl/vkkhrdisplay platforms, the evdev `generic` plugins, `tls`, `networkinformation`, the qpdf image plugin, Qt's own `.qm` catalogs and, on Windows, `opengl32sw.dll`, the software OpenGL the app never loads: it draws with QPainter and `src` creates no OpenGL context, see #37). The GUI platforms (xcb, wayland, offscreen, minimal, windows, cocoa), the platform themes, input contexts, image and icon plugins and the Core/Gui/Widgets/DBus/Svg/OpenGL libraries stay. If `src` ever imports another Qt module (QtNetwork, QtQml, ...), take it off the list in `bundle_trim.py` first; `tests/test_bundle_trim.py` fails if `src` imports a module the trim removes. A Linux build on a dev box measured 244.7 MiB before and 213.9 MiB after (see CHANGELOG, #21); a CI Ubuntu build will differ with the distro's libraries.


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
regenerated into `notes/feature-footprint.md` by `pentatune footprint`.

| File | What it is |
|---|---|
| `docs/firmware-refactor-playbook.md` | Ground rules and phase plan for refactoring T-SMEC v19 without ever changing engine behaviour by accident (golden set, proof levels, the 68HC11 rules). |
| `docs/tsmec-module-system.md` | The four-layer design: build-time modules, the OUTMAP output router, user-defined outputs, and the module segment / segment swap. |
| `notes/feature-footprint.md` | Generated by `pentatune footprint ASM TUNE.mpt --out notes/feature-footprint.md`: per-feature code, RAM, tables and outputs, and what removing each unused feature frees. |
| `notes/firmware-enhancements.md` | What the processor has left (ROM, RAM, CPU, EEPROM), the byte-by-byte RAM reclaim list, and the enhancement ideas with their costs and risks. |
| `notes/onerom.md` | One ROM as an Ostrich replacement: what the research found, and the causes of the inconsistent starts. |
| `notes/onerom-coprocessor-report.md` | One ROM as a coprocessor: the six channels the two chips can talk over, and the bench test the address-trace features all depend on. |
| `notes/tsmec-ideas-from-other-tuners.md` | Features worth borrowing from HP Tuners, TunerStudio, Hondata, Haltech and others, with the forum and manual evidence for each. |
| `docs/features.md` | Full feature-by-feature reference: what each piece does, which module implements it, and how it has been verified. The old README table, moved here. |
| `docs/bench-runbook.md` | The script for the first hardware sessions with the car: step order, what each step proves, what to capture. |
| `docs/bench-fixtures.md` | Schema for turning a bench session into a replayable fixture, for whoever imports a new capture. |
| `docs/agents/` | Conventions an AI agent (or a human skimming for the same thing) needs before touching this repo: the local issue tracker format (`issue-tracker.md`), triage label strings (`triage-labels.md`), and domain-doc layout (`domain.md`). |
| `CHANGELOG.md` | Notable changes, newest first. |
