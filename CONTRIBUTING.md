# Contributing to Pentatune

Thanks for helping. Pentatune is a tuning suite for the T-SMEC (Dodge SMEC) engine controller, so a few
rules are about safety and licensing, not style. The longer version for people and AI agents is
[`AGENTS.md`](AGENTS.md); how to build, test and release is [`docs/development.md`](docs/development.md).

## Ground rules

1. **Nothing here touches a car.** Do not add or run code that flashes, burns or writes to an ECU or an
   Ostrich from a test or a script. Every serial and flash path is tested against simulators only, and the
   owner flashes after his own review.
2. **Private fixtures are never committed, uploaded or pasted.** `tests/fixtures/` holds the T-SMEC v19
   source, the car's tune and its BIN. They are not ours to publish (see [`NOTICE`](NOTICE)) and are
   git-ignored. Do not attach firmware, tunes or BIN bytes (or excerpts of them) to a commit, a pull request,
   an issue, a comment or a CI artifact. If a report needs them, describe the file and where it came from.
3. **Do not edit someone's real tune files** (`*.mpt`, `*.tpl`, `*.bin`). Work on a copy.
4. **New tests use synthetic data**, not the private fixtures: build a tune with `tests/synth.py` (the `synth_mpt`
   fixture). A test that can only run against a fixture is marked `@pytest.mark.needs_fixtures(...)` so it skips
   with a reason when the fixture is absent. CI fails if the skip count grows past `CI_SKIP_BUDGET`.

## Setup

Python 3.12 or newer (the version CI tests; see `requires-python` in `pyproject.toml`).

```bash
python3 -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"      # add ,build to also install PyInstaller for local packaging
```

On Linux, Qt needs `libegl1 libgl1 libxkbcommon0 libfontconfig1`. Set `QT_QPA_PLATFORM=offscreen` to run the
GUI tests without a display (`scripts/check_all.py` sets it for you).

## The three commands

```bash
QT_QPA_PLATFORM=offscreen pytest -q -n auto   # the test suite, on every core (pytest-xdist)
QT_QPA_PLATFORM=offscreen pytest -q -n auto -m "not slow"   # fast everyday run (deliberately-slow tests out)
ruff check .                             # lint: a minimal rule set, no formatting
python scripts/check_all.py              # every gate with one PASS / FAIL / SKIPPED line each (--quick skips the slow coverage ratchet)
```

Run all three before you open a pull request. CI runs the lint and `check_all.py` on Ubuntu and Windows.

## What "green with skips" means

A green run is not the same as a complete run. Tests that need the private fixtures **skip** when the
fixtures are missing, and `check_all.py` prints `SKIPPED` (with the reason) for gates that need them. CI never
has the fixtures, by decision, so a green CI run has covered less than a full local run.

- Read the summary, not just the exit code: `pytest -q -rs` lists every skip and why.
- Do not quote a test count from a document; measure it (see "Measuring the suite" in
  [`docs/development.md`](docs/development.md)).
- If you changed behaviour that a skipped test or gate covers, say so in the pull request. Say plainly what you
  could not run. The maintainer may have the fixtures and will run them.

## Changes

- Add an entry under `## [Unreleased]` in [`CHANGELOG.md`](CHANGELOG.md) for anything a user or another
  contributor would want to know about.
- Keep claims honest about what was tested. The docs mark numbers `[verified]`, `[measured]` or `[inferred]`;
  keep doing that.
- Keep a change to one concern. Do not reformat code you are not changing.
- Do not use em-dashes in code, docs or commit messages.

## Issues

Use the issue template. A maintainer sets the triage role (`needs-triage`, `needs-info`, `ready-for-agent`,
`ready-for-human`, `wontfix`, or `parked`); what each one means is in
[`docs/agents/triage-labels.md`](docs/agents/triage-labels.md). New issues start as `needs-triage`.
