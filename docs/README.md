# Docs index

Documentation for Pentatune, organized by who needs it.

## For tuners and users

| Doc | What it's for |
|---|---|
| [`user-guide.md`](user-guide.md) | Plain-language guide to installing Pentatune, opening and editing tunes safely, logging, auto-tune, live tuning with Ostrich / One ROM, building BINs, shortcuts, and troubleshooting. Also built into the app under **Help > User guide**. |
| [`features.md`](features.md) | Complete feature-by-feature reference and how each piece has been verified. |

## For developers and contributors

| Doc | What it's for |
|---|---|
| [`development.md`](development.md) | Building from source, running tests and quality gates, hardware worker mode, and cutting releases. |
| [`firmware-refactor-playbook.md`](firmware-refactor-playbook.md) | Ground rules and phase plan for changing T-SMEC v19 without ever changing engine behaviour by accident: the golden set, proof levels, the 68HC11 rules. |
| [`golden-sets.md`](golden-sets.md) | The golden sets by platform: which archive zips they come from (hash-pinned), how to extract them (`scripts/fetch_golden_archive.py`), and what each set can and cannot prove - T3 / T3 II rebuild released BINs, T-SBEC / T-GLHS have none and are gated on ASM-internal consistency. |
| [`tsmec-module-system.md`](tsmec-module-system.md) | The four-layer design for a modular firmware build: build-time modules, the OUTMAP output router, user-defined outputs, module segment / segment swap. |
| [`bench-runbook.md`](bench-runbook.md) | The script for hardware sessions with the car: step order, what each step proves, what to capture. Warlock runs the car side; nothing here authorises a flash. |
| [`bench-fixtures.md`](bench-fixtures.md) | Schema for turning a bench session into a replayable fixture, for whoever imports a new capture. |

## How agents (and humans) work in this repo

| Doc | What it's for |
|---|---|
| [`agents/issue-tracker.md`](agents/issue-tracker.md) | The local markdown issue tracker format: one directory per feature, `spec.md`, numbered ticket files, `Status:` lines, wayfinding map/child conventions. |
| [`agents/triage-labels.md`](agents/triage-labels.md) | The five triage roles (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`) and how they're written as `Status:` lines since this tracker has no real labels. |
| [`agents/domain.md`](agents/domain.md) | Where `GLOSSARY.md` and `docs/adr/` would live if this repo had them yet (it doesn't), and how to use that vocabulary once it does. |

See the repo root for `README.md` (what Pentatune is, in brief),
`docs/development.md` (how to build, test and run it from source),
`CHANGELOG.md` (what changed), and `AGENTS.md` (the non-negotiable rules:
never flash, never commit firmware/tunes, no push without approval, plus the
branch layout).

## Elsewhere in the repo

`notes/` is a separate tree from `docs/`: it's research about the ECU itself
(what the firmware really does with each table, enhancement ideas, One ROM
findings), not about how this codebase is built. See the "docs/ and notes/"
table in `development.md` for the full file list.
