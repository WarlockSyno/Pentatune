"""Bench validation kit: turn a hardware session into evidence that outlives the story.

Three parts, all usable with no hardware:

- `fixtures` is the on-disk shape (one JSON per session) and the strict reader for it.
- `importer` reads a hardware check report (the `.txt` and `.json` that `hwcheck` saves)
  and writes a fixture, redacting the car and owner on the way.
- `replay` pushes a fixture's bytes through the logger protocol, the Ostrich driver, the
  wideband parsers (and the DRB and RBCP parsers) with no serial port open.

One command per job:

    python -m tsmec.bench import "~/.local/share/pentatune/reports/logger-check-20261019-120000.json"
    python -m tsmec.bench replay tests/bench_fixtures/synthetic-logger-transcript.json

Everything in `tests/bench_fixtures/` is synthetic and labelled so. A real capture is
the owner's data: import it outside the repository and do not commit it.
"""
from __future__ import annotations

from .fixtures import (CAPTURE_SCHEMA, DEVICES, Fixture, FixtureError, SCHEMA, load_dir,
                       load_fixture, validate, write_fixture)
from .importer import ReportFormatError, fixture_from_report, import_folder, import_report
from .replay import ReplayError, replay_file, replay_fixture

__all__ = ["CAPTURE_SCHEMA", "DEVICES", "SCHEMA", "Fixture", "FixtureError", "ReplayError",
           "ReportFormatError", "fixture_from_report", "import_folder", "import_report",
           "load_dir", "load_fixture", "replay_file", "replay_fixture", "validate",
           "write_fixture"]
