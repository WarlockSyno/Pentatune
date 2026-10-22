## What and why

<!-- One or two sentences. Link the issue: "Refs #N". -->

## Checklist

- [ ] `QT_QPA_PLATFORM=offscreen pytest -q` passes
- [ ] `ruff check .` passes
- [ ] `python scripts/check_all.py` has no FAIL (SKIPPED gates are listed below)
- [ ] New or changed behaviour has a test that uses synthetic data, not the private fixtures
- [ ] `CHANGELOG.md` has an entry under `## [Unreleased]`
- [ ] No firmware, tune, BIN or fixture content in the diff, the description or any attachment
- [ ] Nothing in this change flashes, writes to or talks to real hardware

## What I could not run

<!-- Skipped tests or gates (they need the private fixtures or TSMEC_GOLDEN), anything hardware-only, and
what you did instead. Write "nothing" if everything ran. -->
