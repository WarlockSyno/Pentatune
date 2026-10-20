"""Command line for the bench kit.

    python -m tsmec.bench import REPORT|FOLDER [REPORT|FOLDER ...] [--out DIR] [--rom BIN]
    python -m tsmec.bench replay FIXTURE [FIXTURE ...]
    python -m tsmec.bench list DIR
    python -m tsmec.bench capture-wideband PORT [--kind aem|innovate] [--seconds 10] [--out FILE]

`import` exits 2 when a report is refused (nothing written for that report), `replay`
exits 1 when a parser disagrees with the recording. Both print the reason on stderr.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import capture as wbcapture
from . import fixtures, importer, replay
from .fixtures import FixtureError
from .importer import ReportFormatError, import_report


def _import(a) -> int:
    expect = [float(v) for v in a.wideband_expect.split(",") if v.strip()] if a.wideband_expect else None
    if expect and not a.wideband:
        print("--wideband-expect needs --wideband", file=sys.stderr)
        return 2
    paths = []
    for name in a.reports:
        p = Path(name)
        if p.is_dir():
            paths += importer.session_reports(p)
        else:
            paths.append(p)
    if not paths:
        print("no hardware check reports found (expected <logger|ostrich>-check-*.json or .txt)",
              file=sys.stderr)
        return 2
    bad = 0
    for p in paths:
        try:
            out = importer.import_report(p, a.out, rom=a.rom, wideband=a.wideband,
                                         wideband_kind=a.wideband_kind, wideband_expect=expect)
        except (ReportFormatError, OSError) as e:
            print(f"refused: {e}", file=sys.stderr)
            bad += 1
            continue
        print(out)
    return 2 if bad else 0


def _replay(a) -> int:
    bad = 0
    for name in a.fixtures:
        fx = fixtures.load_fixture(name)
        try:
            result = replay.replay_fixture(fx)
        except (FixtureError, replay.ReplayError) as e:
            print(f"FAIL {Path(name).name}: {e}", file=sys.stderr)
            bad += 1
            continue
        if a.json:
            print(json.dumps({"fixture": str(name), "result": result}, default=str))
        else:
            print(f"ok {Path(name).name}: {result}")
    return 1 if bad else 0


def _list(a) -> int:
    for fx in fixtures.load_dir(a.dir):
        outcome = "no steps" if fx.ok is None else ("passed" if fx.ok else "failed")
        print(f"{fx.path.name}: {fx.kind}, {fx.provenance}, {outcome}, "
              f"{len(fx.captures)} capture(s)")
    return 0


def _capture(a) -> int:
    data = wbcapture.capture(a.port, a.kind, a.seconds)
    out = Path(a.out or f"wideband-{a.kind}-{fixtures.stamp().replace(':', '')}.bin")
    out.write_bytes(data)
    print(f"{len(data)} bytes from {a.port} at {a.kind} baud -> {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m tsmec.bench", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("import", help="turn hardware check reports into fixtures")
    s.add_argument("reports", nargs="+", metavar="REPORT")
    s.add_argument("--out", help="folder for the fixtures (default: a fixtures/ folder beside the report)")
    s.add_argument("--rom", help="32K ROM image read at the bench, for an Ostrich report")
    s.add_argument("--wideband", help="raw wideband bytes captured at the bench")
    s.add_argument("--wideband-kind", choices=["aem", "innovate"], default="aem")
    s.add_argument("--wideband-expect", help="AFR values read off the gauge, comma separated")
    s.set_defaults(fn=_import)

    s = sub.add_parser("replay", help="push a fixture's bytes through the parsers")
    s.add_argument("fixtures", nargs="+", metavar="FIXTURE")
    s.add_argument("--json", action="store_true", help="print the decoded values as JSON")
    s.set_defaults(fn=_replay)

    s = sub.add_parser("list", help="summarise a folder of fixtures")
    s.add_argument("dir")
    s.set_defaults(fn=_list)

    s = sub.add_parser("capture-wideband", help="read a wideband's serial output to a file (no ECU traffic)")
    s.add_argument("port")
    s.add_argument("--kind", choices=["aem", "innovate"], default="aem")
    s.add_argument("--seconds", type=float, default=10.0)
    s.add_argument("--out")
    s.set_defaults(fn=_capture)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
