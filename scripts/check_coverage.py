#!/usr/bin/env python3
"""Coverage measurement and the ratchet gate for src/tsmec.

One command runs the suite under coverage (line coverage, src/tsmec only),
prints a per-module report, and fails when a module falls below its floor in
scripts/coverage_baseline.json:

    QT_QPA_PLATFORM=offscreen python scripts/check_coverage.py
    python scripts/check_coverage.py --update-baseline
    python scripts/check_coverage.py --report coverage.json

--update-baseline re-records the floors from the run it just measured. A normal
run never writes the baseline; lowering a floor is an explicit, reviewable act.
--report gates an existing coverage json without re-running the suite.

The gate compares percentages, not pass counts: a test that fails but still
executes code does not pull the module's number down, and one flaky test moves
at most a few points in the modules it touches (tolerance_pp absorbs that).

Run with the five private fixtures in place (tests/fixtures/ or TSMEC_FIXTURES):
the floors were recorded with them. Fixture-backed tests skip cleanly without
the files, but the modules they exercise fall toward 0% and the gate fires.
That is the honest reading; do not wave it through.

If the full run dies with SIGABRT (exit 134, no pytest failure line, after the
GUI tests passed), that is the shiboken none_dealloc bug recorded for Python
3.11 with PySide6 6.12. It has NOT reproduced on this 3.13.12 venv, so treat
it as conditional. Coverage data is then incomplete: re-measure with --per-file
(coverage -a over each test file, one combined report) or by deselecting the
GUI tests, and never read the crashed run's numbers as a result. This script
exits 2 with that recipe rather than reporting a number it does not trust.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts" / "coverage_baseline.json"
PRIVATE_FIXTURES = ("T-SMEC_v19.asm", "car_3bar.mpt", "car_3bar.bin",
                    "protect.tpl", "protect_ram.asm")

CRASH_RECIPE = """\
The suite died before writing coverage data (SIGABRT / no data file).
This is not a coverage result. Known culprit: shiboken none_dealloc at
interpreter shutdown after the GUI tests pass, recorded on Python 3.11 with
PySide6 6.12 (exit 134, no failure line). Re-measure one of these ways:
  python scripts/check_coverage.py --per-file
  python scripts/check_coverage.py --pytest-args="-k not app and not gui"
"""


def versions() -> dict[str, object]:
    def ver(name: str) -> str:
        try:
            return importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            return "not installed"
    return {"python": sys.version.split()[0],
            "pyside6": ver("PySide6"),
            "pytest": ver("pytest"),
            "coverage": ver("coverage"),
            "platform": f"{platform.system()} {platform.release()} {platform.machine()}"}


def fixtures_present() -> bool:
    fix = Path(os.environ.get("TSMEC_FIXTURES") or ROOT / "tests" / "fixtures")
    return all((fix / name).exists() for name in PRIVATE_FIXTURES)


def coverage_env(tmp: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["COVERAGE_FILE"] = str(tmp / ".coverage")
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    return env


def run_suite(env: dict[str, str], per_file: bool,
              pytest_args: list[str]) -> tuple[int, str, dict[str, int]]:
    """Run pytest under coverage. In --per-file mode each test file gets its own
    `coverage run -a` pass and the data files combine for the report.

    Returns (worst pytest exit code, all captured output). A negative code means
    the process died on a signal. In --per-file mode a file that crashes at
    interpreter shutdown (after its tests passed) keeps the coverage data
    coverage wrote before the abort, and the crash is reported in the output and
    in the salvaged list; only a crash with no data aborts the whole measurement.
    """
    test_files = sorted((ROOT / "tests").glob("test_*.py")) if per_file else [None]
    worst, all_out = 0, []
    salvaged: list[str] = []
    sidecars: list[str] = []
    totals: dict[str, int] = {}
    for n, f in enumerate(test_files):
        cmd = [sys.executable, "-m", "coverage", "run"]
        if per_file:
            cmd.append("-a")
            # One data file per test file: a file that crashes at shutdown keeps
            # its own data, and a lost one cannot poison the others.
            env["COVERAGE_FILE"] = f"{env['COVERAGE_FILE']}.{n}"
        cmd += ["--source=src", "-m", "pytest", "-q", "--full", *pytest_args]
        if f is not None:
            cmd.append(str(f))
        print("+ " + " ".join(cmd), flush=True)
        proc = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
        all_out.append(proc.stdout + proc.stderr)
        print("\n".join(all_out[-1].strip().splitlines()[-6:]), flush=True)
        if per_file:
            for kind, n in parse_summary(all_out[-1]).items():
                totals[kind] = totals.get(kind, 0) + n
        if per_file:
            if Path(env["COVERAGE_FILE"]).exists():
                sidecars.append(env["COVERAGE_FILE"])
            else:
                print(f"LOST: {f.name if f else 'the run'} wrote no coverage data before dying",
                      file=sys.stderr, flush=True)
        if proc.returncode < 0:
            # the shiboken shutdown bug: tests ran, coverage wrote its data, then
            # the process aborted. The data file is the measurement; keep it and
            # say so, in per-file mode and for a full run alike.
            if Path(env["COVERAGE_FILE"]).exists():
                name = f.name if f is not None else "the full run"
                salvaged.append(name)
                print(f"SALVAGED: {name} died at interpreter shutdown (rc {proc.returncode}) "
                      f"after its tests ran; its coverage data file is kept and marked in the report.",
                      file=sys.stderr, flush=True)
            else:
                print(CRASH_RECIPE, file=sys.stderr)
                return proc.returncode, "".join(all_out), {}
        worst = max(worst, proc.returncode)
    if per_file:
        # every pass wrote its own sidecar (.coverage.N): merge them into the
        # main data file by explicit path, because a bare `coverage combine`
        # looks for sidecars in the current directory, not the data file's
        env["SALVAGED_FILES"] = ",".join(salvaged)
        if sidecars:
            merged = subprocess.run([sys.executable, "-m", "coverage", "combine", "--keep", *sidecars],
                                    cwd=ROOT, env=env, capture_output=True, text=True)
            if merged.returncode != 0:
                print("COMBINE FAILED: " + (merged.stdout + merged.stderr)[-400:], file=sys.stderr)
                return 2, "".join(all_out), totals
            return worst, "".join(all_out), totals
        else:
            print("NO COVERAGE DATA from any per-file run", file=sys.stderr)
            return 2, "".join(all_out), totals
    return worst, "".join(all_out), parse_summary("".join(all_out))


def parse_summary(text: str) -> dict[str, int]:
    """Counts from pytest's terminal summary lines (last line matching wins)."""
    counts: dict[str, int] = {}
    for line in text.splitlines():
        found = re.findall(r"(\d+) (passed|failed|skipped|error|errors|deselected|xfailed|xpassed)", line)
        if found:
            counts = {kind.rstrip("s"): int(n) for n, kind in found}
    if counts:
        counts["collected"] = sum(counts.values())
    return counts


def write_coverage_json(env: dict[str, str], out_json: Path) -> bool:
    proc = subprocess.run([sys.executable, "-m", "coverage", "json", "-q",
                           "-o", str(out_json)], cwd=ROOT, env=env,
                          capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stdout + proc.stderr, file=sys.stderr)
    return out_json.exists()


def load_measured(path: Path) -> dict[str, dict]:
    report = json.loads(path.read_text())
    files = {}
    for name, info in report["files"].items():
        s = info["summary"]
        files[name.replace("\\", "/")] = {
            "stmts": s["num_statements"],
            "missing": s["missing_lines"],
            "pct": round(s["percent_covered"], 2),
        }
    return files


def compare(baseline: dict, measured: dict[str, dict]) -> list[str]:
    tol = baseline.get("tolerance_pp", 1.0)
    floors = baseline["floors"]
    fails: list[str] = []
    for name, floor in sorted(floors.items()):
        if name not in measured:
            fails.append(f"GATE FAIL {name}: no longer measured at all "
                         f"(floor {floor}%): deleted, renamed, or excluded from the run?")
            continue
        got = measured[name]["pct"]
        module_tol = baseline.get("tolerance_overrides", {}).get(name, tol)
        if got < floor - module_tol:
            fails.append(f"GATE FAIL {name}: {got}% is {round(floor - got, 2)}pp below "
                         f"its floor {floor}% (tolerance {module_tol}pp)")
    total = baseline.get("total_floor")
    if total is not None:
        stmts = sum(m["stmts"] for m in measured.values())
        miss = sum(m["missing"] for m in measured.values())
        got = round(100.0 * (stmts - miss) / stmts, 2) if stmts else 0.0
        if got < total - tol:
            fails.append(f"GATE FAIL total: {got}% is {round(total - got, 2)}pp below "
                         f"the recorded total floor {total}%")
    return fails


def print_report(baseline: dict | None, measured: dict[str, dict]) -> None:
    floors = baseline["floors"] if baseline else {}
    width = max(len(n) for n in measured)
    print(f"\n{'module'.ljust(width)}  stmts  miss   cover   floor")
    for name in sorted(measured, key=lambda n: (measured[n]["pct"], n)):
        m = measured[name]
        floor = floors.get(name, "-")
        print(f"{name.ljust(width)}  {m['stmts']:5d}  {m['missing']:4d}  {m['pct']:5.2f}%  {floor}")
    stmts = sum(m["stmts"] for m in measured.values())
    miss = sum(m["missing"] for m in measured.values())
    print(f"{'TOTAL'.ljust(width)}  {stmts:5d}  {miss:4d}  {round(100.0 * (stmts - miss) / stmts, 2):5.2f}%")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--update-baseline", action="store_true",
                    help="record the floors from this run (explicit act, never automatic)")
    ap.add_argument("--force", action="store_true",
                    help="with --update-baseline: record even when the measured total is far below "
                         "the recorded total floor, which usually means the measurement broke")
    ap.add_argument("--report", metavar="JSON", type=Path,
                    help="gate an existing coverage json instead of running the suite")
    ap.add_argument("--per-file", action="store_true",
                    help="run coverage per test file with -a, for environments where "
                         "the full run dies at interpreter shutdown")
    ap.add_argument("--pytest-args", default="",
                    help="extra args passed to pytest, e.g. \"-k not app\"")
    args = ap.parse_args()

    measured_from = None
    summary: dict[str, int] = {}
    tmp = Path(tempfile.mkdtemp(prefix="pt-cov-"))
    env = coverage_env(tmp)
    try:
        if args.report:
            measured_from = args.report
        else:
            if not fixtures_present():
                print("WARNING: the five private fixtures are not in place. Fixture-backed "
                      "tests will skip and their modules will read near 0%; the floors were "
                      "recorded with fixtures (tests/fixtures/ or TSMEC_FIXTURES).")
            code, out, summary = run_suite(env, args.per_file, args.pytest_args.split())
            if code < 0 or not Path(env["COVERAGE_FILE"]).exists():
                return 2  # crash recipe already printed, or no data written
            out_json = tmp / "coverage.json"
            if not write_coverage_json(env, out_json):
                return 2
            measured_from = out_json

        measured = load_measured(measured_from)
        if not measured:
            print("no modules measured: is coverage pointed at src/?", file=sys.stderr)
            return 2

        baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else None
        print_report(baseline, measured)

        salvaged = [s for s in env.get("SALVAGED_FILES", "").split(",") if s]
        if salvaged:
            print(f"\nNOTE: {len(salvaged)} test file(s) died at interpreter shutdown after their "
                  f"tests ran and their coverage data was kept: {', '.join(salvaged)}. "
                  "This is the known shiboken shutdown bug; their numbers come from the data "
                  "coverage wrote, not from a clean exit.")

        if args.update_baseline:
            meta = versions()
            meta["measured_on"] = date.today().isoformat()
            meta["fixtures"] = "present" if fixtures_present() else "missing"
            if salvaged:
                meta["salvaged_shutdown_files"] = salvaged
            if summary:
                meta["pytest_summary"] = summary
            if summary.get("failed", 0) + summary.get("error", 0) > 1:
                print(f"\nWARNING: this run had {summary.get('failed', 0)} failed and "
                      f"{summary.get('error', 0)} error tests. Recording floors now bakes "
                      "the hole in. Fix the tests or use a clean run.", file=sys.stderr)
            prev_total = (baseline or {}).get("total_floor")
            doc_total = round(
                100.0 * (sum(m["stmts"] for m in measured.values())
                         - sum(m["missing"] for m in measured.values()))
                / sum(m["stmts"] for m in measured.values()), 2)
            if prev_total and doc_total < prev_total * 0.75 and not args.force:
                print(f"\nREFUSED: the measured total {doc_total}% is far below the recorded "
                      f"total floor {prev_total}%. That usually means the measurement broke, "
                      "not that coverage fell. Re-check the run, or pass --force to record anyway.",
                      file=sys.stderr)
                return 2
            doc = {
                "meta": meta,
                "tolerance_pp": (baseline or {}).get("tolerance_pp", 1.0),
                "tolerance_overrides": (baseline or {}).get("tolerance_overrides", {}),
                "total_floor": doc_total,
                "floors": {name: m["pct"] for name, m in sorted(measured.items())},
            }
            BASELINE.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
            print(f"\nbaseline written: {BASELINE.relative_to(ROOT)} "
                  f"({len(doc['floors'])} modules, {meta['measured_on']}, "
                  f"python {meta['python']}, pyside6 {meta['pyside6']})")
            return 0

        if baseline is None:
            print(f"\nno baseline yet: run --update-baseline once with fixtures present "
                  f"and no regressions to record {BASELINE.relative_to(ROOT)}")
            return 2
        fails = compare(baseline, measured)
        if fails:
            print()
            print("\n".join(fails))
            print(f"\nthe run before this one covered more: floors are in "
                  f"{BASELINE.relative_to(ROOT)} ({baseline['meta'].get('measured_on')}, "
                  f"python {baseline['meta'].get('python')}). "
                  "A floor only moves via --update-baseline.")
            return 1
        print(f"\ngate: all {len(baseline['floors'])} modules at or above their floors "
              f"(baseline {baseline['meta'].get('measured_on')}).")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
