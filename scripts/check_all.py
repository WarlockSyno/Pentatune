#!/usr/bin/env python3
"""Run every quality gate with one command and exit nonzero if any gate fails.

    python scripts/check_all.py            # all gates (the ratchet alone took ~28 min on the dev box)
    python scripts/check_all.py --quick    # skips the coverage ratchet (reported as SKIPPED)

Gates, in order:
  ruff      lint with the minimal rule set in pyproject.toml (F, E9, B006, B008; no formatting)
  pytest    the test suite (quick run, under pytest-xdist -n auto; the ratchet gate runs the slow test)
  lint      shared-state lint vs src/tsmec/emu/lint_baseline*.json (python -m tsmec.emu.lint)
  budgets   scenario runner loop-time / stack / ROM-layout budgets (python -m tsmec.emu.scenarios)
  ratchet   per-module coverage floors (scripts/check_coverage.py); needs all five fixtures
            AND TSMEC_GOLDEN, the conditions the floors were recorded under
  golden    golden-set byte-for-byte rebuild (python -m tsmec.build.golden): the five T-SMEC v19 pairs,
            unchanged by the per-platform gates below
  golden:<platform>
            one gate per further platform (tt3-v1, tt3ii-v1, tsbec-v3, tglhs-v1), each running
            python -m tsmec.build.golden --platform <platform>. T3 / T3 II rebuild released BINs; T-SBEC / T-GLHS
            have no released BIN and are gated on ASM-internal consistency only (docs/golden-sets.md). They need
            the archive fixtures (python scripts/fetch_golden_archive.py) and are SKIPPED, with that reason,
            when those are absent. They never stand in for the v19 gate: a missing v19 golden set is still
            its own SKIPPED line.

Each gate ends as PASS, FAIL or SKIPPED. SKIPPED always prints its reason: the
gate needs private, git-ignored files (fixtures, TSMEC_GOLDEN) that are absent.
SKIPPED is not PASS; it means that gate did not run here. Only FAIL makes the
exit code nonzero. CI never has the private files, by decision, so on CI the
fixture-backed gates SKIP and the rest run. Nothing here prints fixture contents.

--override NAME=COMMAND replaces a gate's command (and forces it to run). It
exists so the failure handling can be demonstrated and tested without touching
a baseline or a budget.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_coverage import PRIVATE_FIXTURES  # noqa: E402  (single source for the list)

sys.path.insert(0, str(ROOT / "src"))
from tsmec.build import golden_sets  # noqa: E402  (dependency-free registry; the gates themselves run in subprocesses)

PLATFORM_GATES = tuple(f"golden:{g.platform}" for g in golden_sets.archive_sets())
GATE_ORDER = ("ruff", "pytest", "lint", "budgets", "ratchet", "golden") + PLATFORM_GATES
PASS, FAIL, SKIPPED = "PASS", "FAIL", "SKIPPED"
NAME_WIDTH = max(len(n) for n in GATE_ORDER)


@dataclass
class Gate:
    name: str
    cmd: list[str] | None = None          # None only when skip_reason is set
    skip_reason: str | None = None
    note: str = ""                        # what the gate does, shown in the plan


@dataclass
class Result:
    name: str
    status: str
    detail: str = ""
    code: int | None = None
    tail: list[str] = field(default_factory=list)


def fixture_dir(env: dict[str, str], root: Path = ROOT) -> Path:
    return Path(env.get("TSMEC_FIXTURES") or root / "tests" / "fixtures")


def missing_fixtures(names: Sequence[str], env: dict[str, str], root: Path = ROOT) -> list[str]:
    fix = fixture_dir(env, root)
    return [n for n in names if not (fix / n).is_file()]


def golden_skip_reason(env: dict[str, str]) -> str | None:
    gold = env.get("TSMEC_GOLDEN")
    if not gold:
        return "TSMEC_GOLDEN is not set (the archived golden set is private)"
    if not Path(gold).expanduser().is_dir():
        return "TSMEC_GOLDEN is set but is not a folder"
    return None


def archive_dir(env: dict[str, str], root: Path = ROOT) -> Path:
    """Where the archive-derived golden fixtures live (same rule as golden_sets.archive_dir, but rooted at `root`)."""
    return Path(env.get(golden_sets.ARCHIVE_ENV) or fixture_dir(env, root) / "archive")


def platform_skip_reason(gset, env: dict[str, str], root: Path = ROOT) -> str | None:
    """None when every archive fixture the set reads is present, else which ones are missing and how to get them."""
    archive = archive_dir(env, root)
    missing = golden_sets.missing_files(gset, archive)
    if not missing:
        return None
    shown = ", ".join(missing[:3]) + (f" (+{len(missing) - 3} more)" if len(missing) > 3 else "")
    return (f"archive fixtures missing in {archive / gset.dirname}: {shown} "
            f"(extract them: python scripts/fetch_golden_archive.py)")


def ratchet_skip_reason(env: dict[str, str], miss_all: list[str], quick: bool) -> str | None:
    """The floors in scripts/coverage_baseline.json were recorded with the five private
    fixtures AND TSMEC_GOLDEN set (without the golden set the
    golden/races modules fall 17-19pp and the gate fires falsely)."""
    if quick:
        return "--quick given: coverage ratchet skipped (it runs the slow test)"
    why = []
    if miss_all:
        why.append("private fixtures missing: " + ", ".join(miss_all))
    gold = golden_skip_reason(env)
    if gold:
        why.append(gold)
    if why:
        return ("; ".join(why) + "; the floors were recorded with the fixtures and the golden set "
                "present and fire falsely without them")
    return None


def ruff_command() -> tuple[list[str] | None, str | None]:
    """(command, skip reason): `python -m ruff` when the wheel is installed, else a `ruff` on PATH."""
    if importlib.util.find_spec("ruff") is not None:
        return [sys.executable, "-m", "ruff", "check", "."], None
    exe = shutil.which("ruff")
    if exe:
        return [exe, "check", "."], None
    return None, 'ruff is not installed (pip install -e ".[dev]")'


def pytest_command(py: str) -> list[str]:
    """The suite runs under pytest-xdist (-n auto, every core; ticket 56) when xdist is installed -
    it is in the dev extras. Without it (a bare pytest install), fall back to the serial run so the
    gate still works; the tests themselves are worker-agnostic either way.

    xdist hung the ephemeral hosted Windows runner for hours inside worker spawn
    (seen on the 2026-12-18 run of 0e4aeae), so unknown Windows machines stay
    serial - same tests, same coverage, just slower. A trusted self-hosted runner
    can opt in: set TSMEC_CI_XDIST to the worker count (e.g. TSMEC_CI_XDIST=3 on
    the 4-core PVE VM; probed 2026-12-18, `-n 3` completes without hanging)."""
    if importlib.util.find_spec("xdist") is not None:
        if os.name == "posix":
            return [py, "-m", "pytest", "-q", "-n", "auto"]
        optin = os.environ.get("TSMEC_CI_XDIST", "")
        if optin.isdigit() and int(optin) > 0:
            return [py, "-m", "pytest", "-q", "-n", optin]
    return [py, "-m", "pytest", "-q"]


def build_gates(env: dict[str, str], *, quick: bool = False, root: Path = ROOT,
                outdir: Path | None = None, overrides: dict[str, list[str]] | None = None
                ) -> list[Gate]:
    py = sys.executable
    fix = fixture_dir(env, root)
    asm, cal = fix / "T-SMEC_v19.asm", fix / "car_3bar.mpt"
    miss_pair = missing_fixtures(("T-SMEC_v19.asm", "car_3bar.mpt"), env, root)
    miss_all = missing_fixtures(PRIVATE_FIXTURES, env, root)
    out = outdir or Path(tempfile.gettempdir()) / "pentatune-scenario-traces"

    def need(missing: list[str]) -> str | None:
        return ("private fixtures missing (not in the repo by design): " + ", ".join(missing)
                if missing else None)

    ruff_cmd, ruff_skip = ruff_command()
    gates = [
        Gate("ruff", ruff_cmd, ruff_skip, "ruff check (F, E9, B006, B008)"),
        Gate("pytest", pytest_command(py), None, "test suite (quick run, pytest-xdist -n auto)"),
        Gate("lint", [py, "-m", "tsmec.emu.lint", str(asm), str(cal)], need(miss_pair),
             "shared-state lint baseline"),
        Gate("budgets", [py, "-m", "tsmec.emu.scenarios", "--outdir", str(out)], need(miss_pair),
             "scenario loop/stack/ROM budgets"),
        Gate("ratchet", [py, str(root / "scripts" / "check_coverage.py")],
             ratchet_skip_reason(env, miss_all, quick), "per-module coverage floors"),
        Gate("golden", [py, "-m", "tsmec.build.golden"], golden_skip_reason(env),
             "golden-set rebuild"),
    ]
    for g in golden_sets.archive_sets():
        gates.append(Gate(f"golden:{g.platform}", [py, "-m", "tsmec.build.golden", "--platform", g.platform],
                          platform_skip_reason(g, env, root), f"{g.platform} golden set ({g.kind})"))
    for g in gates:
        if overrides and g.name in overrides:
            g.cmd, g.skip_reason = list(overrides[g.name]), None
    return gates


_FAILISH = re.compile(r"GATE FAIL|BUDGET FAILURE|^NEW ")
_COUNTS = re.compile(r"\d+ (?:passed|failed|skipped|errors?|deselected|xfailed|xpassed)")


def summarize_tail(name: str, lines: list[str]) -> str:
    """One short, content-free detail line from a gate's output tail."""
    if name == "pytest":
        for line in reversed(lines):
            if _COUNTS.search(line):
                return line.strip("= ").strip()
    hits = [l.strip() for l in lines if _FAILISH.search(l)]
    if hits:
        return hits[0][:200] + (f" (+{len(hits) - 1} more)" if len(hits) > 1 else "")
    for line in reversed(lines):
        if line.strip():
            return line.strip()[:200]
    return ""


def run_command(cmd: list[str], env: dict[str, str], cwd: Path = ROOT,
                keep: int = 40) -> tuple[int, list[str]]:
    """Run cmd, streaming its output through; return (exit code, last `keep` lines)."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace")
    tail: list[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        sys.stdout.write(line)
        tail.append(line.rstrip("\n"))
        del tail[:-keep]
    sys.stdout.flush()
    return proc.wait(), tail


Runner = Callable[[list[str], dict[str, str]], "tuple[int, list[str]]"]


def run_gates(gates: Sequence[Gate], env: dict[str, str], runner: Runner = run_command,
              out=None) -> list[Result]:
    out = out or sys.stdout
    results: list[Result] = []
    for g in gates:
        if g.skip_reason:
            print(f"\n=== {g.name}: SKIPPED ({g.skip_reason})", file=out, flush=True)
            results.append(Result(g.name, SKIPPED, g.skip_reason))
            continue
        print(f"\n=== {g.name}: running {g.note or ' '.join(g.cmd or [])}", file=out, flush=True)
        try:
            code, tail = runner(g.cmd or [], env)
        except OSError as e:                      # command could not even start
            results.append(Result(g.name, FAIL, f"could not start: {e}", None))
            continue
        detail = summarize_tail(g.name, tail)
        if code != 0:
            how = f"killed by signal {-code}" if code < 0 else f"exit {code}"
            detail = f"{how}; {detail}".rstrip("; ")
        results.append(Result(g.name, PASS if code == 0 else FAIL, detail, code, tail))
    return results


def exit_code(results: Sequence[Result]) -> int:
    return 1 if any(r.status == FAIL for r in results) else 0


def format_summary(results: Sequence[Result]) -> str:
    lines = ["", "=" * 70, "check_all summary", "=" * 70]
    for r in results:
        lines.append(f"{r.status:<8} {r.name:<{NAME_WIDTH}} {r.detail}")
    n = {s: sum(r.status == s for r in results) for s in (PASS, FAIL, SKIPPED)}
    lines.append("-" * 70)
    lines.append(f"{n[PASS]} passed, {n[FAIL]} failed, {n[SKIPPED]} skipped"
                 + ("  (SKIPPED gates did NOT run here; see reasons above)" if n[SKIPPED] else ""))
    lines.append("RESULT: " + ("FAIL" if n[FAIL] else "OK"))
    return "\n".join(lines)


def split_command(cmd: str, posix: bool | None = None) -> list[str]:
    """Split an override command line into argv.

    On Windows shlex runs in non-POSIX mode so backslashes in paths survive, but that mode
    keeps the quotes around a quoted argument (``"import sys"`` stays a string literal, which
    Python then evaluates instead of running). Strip one matching pair of surrounding quotes
    from each token there, so both platforms see the same argv."""
    posix = (os.name != "nt") if posix is None else posix
    parts = shlex.split(cmd, posix=posix)
    if not posix:
        parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]
    return parts


def parse_overrides(items: Sequence[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for item in items:
        name, sep, cmd = item.partition("=")
        if not sep or name not in GATE_ORDER or not cmd.strip():
            raise SystemExit(f"--override expects NAME=COMMAND with NAME in {GATE_ORDER}: {item!r}")
        out[name] = split_command(cmd)
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="\n".join(__doc__.splitlines()[2:]))
    ap.add_argument("--quick", action="store_true",
                    help="skip the coverage ratchet (it runs the ~220 s slow test); reported SKIPPED")
    ap.add_argument("--override", action="append", default=[], metavar="NAME=COMMAND",
                    help="replace a gate's command (testing hook; forces the gate to run)")
    args = ap.parse_args(argv)

    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    src = str(ROOT / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    with tempfile.TemporaryDirectory(prefix="pt-check-all-") as tmp:
        gates = build_gates(env, quick=args.quick, outdir=Path(tmp),
                            overrides=parse_overrides(args.override))
        t0 = time.monotonic()
        results = run_gates(gates, env)
        print(format_summary(results))
        print(f"elapsed {time.monotonic() - t0:.0f} s")
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
