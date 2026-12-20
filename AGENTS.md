# AGENTS.md — working on Pentatune

Pentatune is a Python/PySide6 tuning suite for T-SMEC (Dodge SMEC). The package
is still named `tsmec`. Read `README.md` for what this is, `docs/development.md` for how to
build, test and run it from source, `docs/features.md` for what every feature actually does and how it has been
verified, `CHANGELOG.md` for what changed, and `NOTICE` for licensing and what is
not ours to publish.

## Non-negotiable

1. **Never flash anything, and never touch the car.** No Ostrich writes, no BIN
   burns, no serial commands to an ECU. Every serial and flash path in this repo
   is simulator-tested only; none of it has been run on hardware. Warlock does
   the flashing, after his own review.
2. **Never commit third-party firmware, tunes or BINs to this repo.** `tests/fixtures/` holds
   the T-SMEC v19 source, the car's tune and its BIN. They are not ours to
   publish and are git-ignored. Same for `tsmec-suite.zip`, which contains
   copies of them. A commit that adds any of those is a leak, not a mistake.

   **Exception — the definitions channel.** Third-party-derived *definitions* (platform
   definitions, calibration metadata, provenance-ledgered packs generated from publicly
   circulated sources) are authored by the builder tooling in this repo but live ONLY in
   the separate definitions channel (`pentatune-definitions`), never in this repository or
   its releases. Every published pack must carry provenance metadata: source origin,
   source-file SHA-256, generating script version, and attribution. Takedown requests are
   honored the same way DDex89's projects honor them. Firmware images, tune payloads and
   BINs stay out of *both* places.
3. **Do not edit the owner's real tune files** (`*.mpt`, `*.tpl`, `*.bin` outside
   `tests/fixtures/`) or anything under `_reference/`. Copy them first.
4. **No commit, push, or remote without explicit approval.**

## Branches

- `main` is the pre-NGC3 T-SMEC baseline (`2627d7f`): this is what `README.md`
  and `docs/features.md` describe, and where test-harness and bench-validation
  work in `.scratch/` lands.
- NGC3 ECU work lives only on `dev-pentatune` (the read-only NGC3 import,
  `6528326`) and `ngc3-round2-merge` (ahead of it with the V2x definition
  rounds). Do not add NGC3 work to `main`; it is a later, separate
  implementation layered on top, not a refactor of it.
- No branch merges to `main` without Warlock's approval, same as non-negotiable
  item 4 above.

## The calibration files are the definition

There is no hand-written second copy of the table layouts. `cal/parser.py` reads
the MPTune `;mp...` tags, and every edit splices single number tokens in place,
so an unedited file saves back byte for byte and an edited one differs only in
the numbers that changed. Keep that property: it is what lets MPTune still open
a file this suite has touched.

**The firmware ASM is the truth.** MPTune's labels, the community wiki and the
old FAQs are wrong in several known places (see "Known traps" in
`docs/firmware-refactor-playbook.md`, section 9). When a display scale disagrees
with a tag, the fix is a `SCALE_FIXES`/`RANGE_FIXES` entry in `cal/parser.py`
with the reason in its description, never a change to the bytes or the tags.

## Build and test

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
QT_QPA_PLATFORM=offscreen pytest -q
```

To run every quality gate (tests, lint baseline, scenario budgets, coverage ratchet, golden)
with one PASS/FAIL/SKIPPED summary: `python scripts/check_all.py` (`--quick` skips the ratchet).
See `docs/development.md`.

Tests that need the fixtures skip when they are missing; point `TSMEC_FIXTURES`
at a folder holding them to run the ones that need them. Without them those skip and
the rest still run, so a green run is not proof the fixture-backed tests passed - check
the skip count (`pytest -q -rs` names each skip; see "Measuring the suite" in
`docs/development.md`). Do not write test counts into docs.

Known environment quirk: on Python 3.11 with PySide6 6.12, a full-suite run
aborts with `Fatal Python error: none_dealloc` during interpreter shutdown, after
the GUI tests have all passed. That is a shiboken refcount bug, not a defect in
this suite; it shows up as exit code 134 with no failure line.

## Layout of the reasoning

- `docs/` is about this project: how to change the firmware safely
  (`firmware-refactor-playbook.md`), how the module system is designed
  (`tsmec-module-system.md`), how to run the first hardware sessions
  (`bench-runbook.md`, `bench-fixtures.md`), and the full feature-by-feature
  reference (`features.md` - the old README table moved here). `docs/README.md`
  indexes all of it.
- `notes/` is about the ECU: research findings, the generated footprint report,
  enhancement costs, ideas from other tuners.
- `CHANGELOG.md` at the repo root records what changed, newest first. Add an
  entry under `## [Unreleased]` for anything a user or another agent would want
  to know about; don't wait for a release to exist first.

Some code comments cite `notes/firmware-enhancements.md` and
`notes/feature-footprint.md` by path. Keep those paths real.

## Conventions worth matching

- A safety rule is one decorated function in `checks/rules.py` plus a test in
  `tests/test_rules.py` that shows it firing on a real calibration. Rules that
  need a table the calibration does not have are skipped, never failed.
- Every edit is one undo step; group multi-cell changes with `cal.edit(label)`.
- Module names are numbered by the round of work that introduced them (`ui9`,
  `tools7`); they are history, not a pattern to extend — put new UI in the
  module it belongs to.
- Keep statements in README and docstrings honest about what has been tested.
  Mark inferred numbers as inferred; the suite's own docs use
  `[verified]` / `[measured]` / `[inferred]` and that convention is worth keeping.

## Agent skills

### Issue tracker

Agent-driven implementation work (specs, tickets, wayfinding) lives as local markdown
under `.scratch/<feature>/`. See `docs/agents/issue-tracker.md`. This tracker is not
pushed (`.scratch/` is git-ignored) and never carries firmware/tune/BIN content.

Human-facing work (anything Warlock wants to see without reading files over SSH:
car-side observations, ideas, bugs noticed while driving) lives as real GitHub Issues
on `WarlockSyno/Pentatune` instead. The two trackers overlap only where a local ticket
is also worth a human-visible issue; a local ticket that has one carries a
`**GitHub issue:** <url>` line near its `Status:` line, added when the issue is filed
or updated. Not every `.scratch` ticket needs a GitHub issue, and not every GitHub
issue needs a `.scratch` ticket - only make one when the other side actually benefits.

### Triage labels

Defaults: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`,
plus `parked` (deferred on purpose, e.g. a firmware decision waiting on Warlock). See
`docs/agents/triage-labels.md`. On GitHub these exist both as repo labels and as the
options of the project board's `Triage` field (see "Kanban board" below) - keep the two
in sync if the vocabulary ever changes.

### Kanban board

[`github.com/users/WarlockSyno/projects/1`](https://github.com/users/WarlockSyno/projects/1)
("Pentatune"), linked to the `WarlockSyno/Pentatune` repo. Two fields matter:

- **Status** - the actual kanban columns: `Todo` -> `In Progress` -> `Done`. A new issue
  lands in `Todo`; move it as work on it starts and finishes.
- **Triage** - the same five roles plus `parked`, as a single-select field so the board
  can be grouped or filtered by triage state instead of only by progress.

When publishing a `.scratch` ticket to the issue tracker (see above) also benefits from a
GitHub issue: open the issue with the same title and a `**Local ticket:** <path>` line,
label it with the triage role, add it to the Pentatune project, and set both the Status
and Triage fields. Add the reverse `**GitHub issue:** <url>` line to the local ticket.

### Domain docs

Single-context layout: `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
