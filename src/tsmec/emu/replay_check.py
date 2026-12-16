"""Log-replay accuracy harness: measure the emulator against a recorded log.

The rest of `tsmec.emu` answers "what does the firmware do with a scripted
drive cycle". This module answers the question next to it: "does the emulated
engine match what the car actually did?" -- it feeds a steady segment of a
recorded tsmec-log/1 CSV back into the emulator as stimulus and prints, per
channel, the logged median against the emulated median with the absolute and
percent error, so emulator accuracy is measured instead of assumed.

Input and stimulus
------------------
The log is read with the Log tab's own reader (`logger.logfile.read_log`:
a `# {json}` header line, then a column row, one CSV row per sample). The
engineering values go back to raw A/D counts with the channel scales in
`logger.channels` (the same `;MPScan;` tags the Log tab decodes with, MAP and
BARO rescaled for the cal's `mpbar`):

- MAPV, TPSV (volts): counts = round(V / 5 * 255), the 5 V 8-bit A/D.
- MAP (psi, only when MAPV is absent) and BARO (psi): the inverse of the
  channel's linear tag scale.
- BATV: counts = V / 16 * 255, per the TBAT/BATV channel scale (0..16 V).
- COOL (degF): the inverse of the channel's linear tag scale -- the same
  transfer the Log tab uses to turn a coolant count into degrees (the ASM
  tags COOL as a linear -40..260 degF channel; there is no table inverse to
  apply). A raw count can be forced with `--cool-count`.
- RPM and VEHSPD stay engineering: the rpm script is in rpm, the speedo
  train in mph.

The scenario is `default_scenarios()`' idle scenario with every stimulus
field replaced (`dataclasses.replace`): a constant rpm, a constant mph from
VEHSPD, and constant A/D counts per channel, on the real four-blade
distributor (`dist_pulses=4`, `dist_sync=True` -- default_scenarios' notes),
so the rpm word reads the same scale a real log does: on the single-blade
shape the older scenarios keep for trace stability, 750 rpm reads 1499 on
the word (187 decoded), where the car and this harness read 6000 (750
decoded). Constants are correct here by construction -- the segment is
chosen to be steady -- and they keep the MAP race from `default_scenarios()`'
notes in mind (MAP must be fed at one count from t=0 or the per-edge update
trips the stuck-sensor latch). The simulated run
is capped at `--duration-ms` (default 2000, ~180 main loops): a steady hour
of log would otherwise run for hours, and a constant stimulus needs only a
few hundred loops to settle.

Compared channels
-----------------
InjPW, FINADV, RPM, MAP and BARO. InjPW is raw x 0.004 ms and FINADV a
signed count x 0.5 deg, the scales fixed in 189cfa8; the trace's
`spark_adv_raw` (CalculatedSparkAdvance) stands in for FinalAdvanceActual --
same 0.5 deg a count, recorded at 0xA0 rather than 0xD0 -- so a FINADV
mismatch may be advance-vs-final-advance, not emulator error. RPM, MAP and
BARO are the channels' own engineering scales (`Channel.to_eng`).

Old logs (recorded before 189cfa8) hold the old tag scales, not the raws:
InjPW is raw x 0.75 "mSec" (187.5x too big) and FINADV is the tag's
0..255 -> -64..64 mapping. The log stores decoded numbers, so the inverse is
applied to the decoded values: old InjPW ms / 187.5 is raw x 0.004, and old
FINADV deg -> (deg + 64) * 255 / 256 counts -> x 0.5 deg. Detection is a
giveaway heuristic, not metadata: any InjPW value above 100 ms cannot be a
new-scale log, so such a log is refused unless `--old-scales` is passed.

Validity
--------
The comparison is only meaningful on a healthy run. It is marked invalid --
every verdict reads "invalid", and the tool exits nonzero -- when the run
hit a chip escalation or Stop_Routine, when the MAP channel did not land on
the fed counts (the stuck-sensor latch / limp-in the scenario notes
describe), or when fault codes beyond the three deterministic model
artifacts (42/43/44, the coil-driver verifications that the model's static
PIA2 sense lines cannot satisfy; see test_scenarios.py) appear in the tail.

Entry point
-----------
The CLI's `emu` subcommand is a leaf (`pentatune emu ASM CAL` runs the spark
check), not a group, so there is nothing to hang a `replay-check` child off
without breaking it; the entry point is:

    python -m tsmec.emu.replay_check ASM CAL LOG.csv [--from T --to T]

Tests inject the emulator (`run=`) and the firmware builder, so the unit
tests run on a synthetic log with no ASM at all; the fixture-backed twin in
tests/test_replay_check.py runs the real firmware.
"""
from __future__ import annotations

import argparse
import statistics
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..cal.parser import CalFile
from ..logger.channels import Channel, load_channels
from ..logger.logfile import read_log
from .firmware import Firmware
from .scenarios import (AD_AMBIENT, AD_BATTERY, AD_COOLANT, AD_MAP, AD_TPS,
                        Scenario, ScenarioResult, default_scenarios,
                        run_scenario)

# Scales around the 189cfa8 fix, and the giveaway that dates a log.
NEW_INJPW_MS_PER_COUNT = 0.004
OLD_INJPW_MS_PER_COUNT = 0.75          # the old MPScan tag: raw x 0.75 "mSec"
OLD_INJPW_FACTOR = OLD_INJPW_MS_PER_COUNT / NEW_INJPW_MS_PER_COUNT   # 187.5
OLD_FINADV_OFFSET_DEG = 64.0           # the old tag mapped 0..255 to -64..64
OLD_INJPW_GIVEAWAY_MS = 100.0          # no new-scale log idles anywhere near this

# Codes the model itself always raises a few hundred ms into a run (static
# PIA2 driver-sense lines); anything else invalidates the comparison.
MODEL_ARTIFACT_FAULTS = {"42", "43", "44"}

# channel -> (absolute tolerance, percent tolerance; None = not used).
DEFAULT_TOLERANCES: dict[str, tuple[float, float | None]] = {
    "InjPW": (0.3, 15.0),
    "FINADV": (5.0, None),
    "RPM": (150.0, 5.0),
    "MAP": (1.5, 10.0),
    "BARO": (1.0, 10.0),
}

# What the table compares, with each side's unit.
COMPARE_UNITS: dict[str, str] = {
    "InjPW": "mSec", "FINADV": "deg", "RPM": "rpm", "MAP": "psi", "BARO": "psi",
}


class UsageError(Exception):
    """A log the harness cannot replay; the message says what to do."""


class OldLogError(UsageError):
    """A log recorded before 189cfa8, refused unless --old-scales."""


# ----------------------------------------------------------------- log side
def select_segment(rows: list[dict[str, float]], *, t_from: float | None = None,
                   t_to: float | None = None, frac: float = 0.05,
                   min_rows: int = 5) -> list[dict[str, float]]:
    """The rows to replay: `t_from`..`t_to` seconds when given, otherwise the
    longest stretch whose RPM standard deviation stays under `frac` of its
    mean (a steady segment; a constant stimulus needs one). When no window of
    `min_rows` rows is steady, the whole log is used -- the table still says
    how far off everything was."""
    if t_from is not None or t_to is not None:
        picked = [r for r in rows
                  if (t_from is None or r["t"] >= t_from)
                  and (t_to is None or r["t"] <= t_to)]
        if not picked:
            raise UsageError(f"no rows between t={t_from} and t={t_to}")
        return picked
    rpms = [r.get("RPM", 0.0) for r in rows]
    best: tuple[int, int] | None = None
    for i in range(max(len(rows) - min_rows + 1, 0)):
        for j in range(i + min_rows, len(rows) + 1):
            window = rpms[i:j]
            mean = statistics.fmean(window)
            if mean <= 0 or statistics.pstdev(window) >= frac * mean:
                break
            if best is None or j - i > best[1] - best[0]:
                best = (i, j)
    return list(rows[best[0]:best[1]]) if best else list(rows)


def _columns(seg: list[dict[str, float]]) -> set[str]:
    return set().union(*(r.keys() for r in seg)) if seg else set()


def looks_like_old_scales(rows: list[dict[str, float]]) -> bool:
    """True when any InjPW value could only come from the pre-189cfa8 scale."""
    return any(r.get("InjPW", 0.0) > OLD_INJPW_GIVEAWAY_MS for r in rows)


def correct_old_injpw(ms: float) -> float:
    """Old decoded mSec (raw x 0.75) back to raw, forward onto the new scale."""
    return ms / OLD_INJPW_FACTOR


def correct_old_finadv(deg: float) -> float:
    """Old decoded deg (tag 0..255 -> -64..64) onto the signed x 0.5 scale."""
    # old eng = raw * (128/255) - 64; new eng = raw * 0.5 (raw stays under 128)
    return (deg + OLD_FINADV_OFFSET_DEG) * 255.0 / 256.0


def logged_medians(seg: list[dict[str, float]], *, old_scales: bool) -> dict[str, float]:
    """The segment's logged medians for the compared channels, in engineering
    units, with the pre-189cfa8 scale correction applied when asked."""
    out: dict[str, float] = {}
    for name, values in _medians_by_channel(seg).items():
        if name == "InjPW" and old_scales:
            values = [correct_old_injpw(v) for v in values]
        if name == "FINADV" and old_scales:
            values = [correct_old_finadv(v) for v in values]
        out[name] = statistics.median(values)
    return out


def _medians_by_channel(seg: list[dict[str, float]]) -> dict[str, list[float]]:
    cols = _columns(seg) & set(COMPARE_UNITS)
    return {c: [r[c] for r in seg if c in r] for c in sorted(cols)}


# ------------------------------------------------------------- stimulus side
def volts_to_counts(v: float) -> int:
    """The 5 V, 8-bit A/D: counts = round(V / 5 * 255), clamped."""
    return _clamp(round(v / 5.0 * 255.0), 0, 255)


def eng_to_counts(ch: Channel, value: float) -> int:
    """The inverse of a channel's linear tag scale (what the Log tab decodes
    with). Signed channels have no linear inverse and are never stimulus."""
    if ch.signed_scale is not None:
        raise UsageError(f"{ch.name} is a signed channel; it is not valid A/D stimulus")
    lo, hi = ch.lo, ch.hi
    if hi == lo:
        raise UsageError(f"{ch.name} has a flat scale ({lo}..{hi}); cannot invert")
    return _clamp(round((value - lo) / (hi - lo) * ch.raw_max), 0, ch.raw_max)


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, value))


@dataclass
class Stimulus:
    """The log segment turned back into emulator stimulus."""
    rpm: float
    mph: float
    ad: dict[int, int] = field(default_factory=dict)     # A/D index -> counts
    counts: dict[str, int] = field(default_factory=dict)  # channel -> counts, for the report
    notes: list[str] = field(default_factory=list)


def build_stimulus(seg: list[dict[str, float]], channels: dict[str, Channel],
                   *, cool_counts: int | None = None) -> Stimulus:
    """Convert a steady segment's engineering values back into raw A/D counts
    (see the module docstring for the per-channel scale)."""
    cols = _columns(seg)
    missing = [c for c in ("RPM", "TPSV", "BATV", "BARO") if c not in cols]
    if "MAPV" not in cols and "MAP" not in cols:
        missing.append("MAPV (or MAP)")
    if "COOL" not in cols and cool_counts is None:
        missing.append("COOL (or --cool-count)")
    if missing:
        raise UsageError("log is missing needed channel(s): " + ", ".join(missing))

    stim = Stimulus(rpm=statistics.median(r["RPM"] for r in seg),
                    mph=statistics.median(r["VEHSPD"] for r in seg) if "VEHSPD" in cols else 0.0)
    _need = lambda n: channels[n]  # noqa: E731  (checked just below)
    for name in (("MAP",) if "MAPV" not in cols else ()) + ("BATV", "BARO") + \
                (() if cool_counts is not None else ("COOL",)):
        if name not in channels:
            raise UsageError(f"the firmware has no {name} log channel to invert")

    if "MAPV" in cols:
        map_counts = volts_to_counts(statistics.median(r["MAPV"] for r in seg))
        stim.notes.append("MAP fed from MAPV volts (V/5*255)")
    else:
        map_counts = eng_to_counts(_need("MAP"), statistics.median(r["MAP"] for r in seg))
        stim.notes.append("MAP fed from logged psi through the cal's MAP channel scale")
    tps_counts = volts_to_counts(statistics.median(r["TPSV"] for r in seg))
    bat_counts = eng_to_counts(_need("BATV"), statistics.median(r["BATV"] for r in seg))
    if cool_counts is not None:
        cool = _clamp(int(cool_counts), 0, 255)
        stim.notes.append("COOL counts forced with --cool-count")
    else:
        cool = eng_to_counts(_need("COOL"), statistics.median(r["COOL"] for r in seg))
        stim.notes.append("COOL fed from logged degF through the channel's linear tag scale")
    baro_counts = eng_to_counts(_need("BARO"), statistics.median(r["BARO"] for r in seg))

    stim.counts = {"MAP": map_counts, "TPSV": tps_counts, "BATV": bat_counts,
                   "COOL": cool, "BARO": baro_counts}
    stim.ad = {AD_MAP: map_counts, AD_TPS: tps_counts, AD_BATTERY: bat_counts,
               AD_COOLANT: cool, AD_AMBIENT: baro_counts}
    return stim


def build_scenario(stim: Stimulus, idle: Scenario, duration_ms: float) -> Scenario:
    """The idle scenario with every stimulus field replaced by the segment's
    constants (constant MAP per the race note in default_scenarios())."""
    return replace(idle, name="replay_check", duration_ms=duration_ms,
                   rpm=[(0, stim.rpm)], mph=[(0, stim.mph)],
                   dist_pulses=4, dist_sync=True,   # the real 4-blade distributor, so the
                                                    # rpm word reads a real log's scale
                   ad={**idle.ad, **{ch: [(0, counts)] for ch, counts in stim.ad.items()}},
                   note="log-replay accuracy harness: steady segment fed back "
                        "as constant stimulus; " + "; ".join(stim.notes))


# -------------------------------------------------------------- emulator side
def tail_medians(result: ScenarioResult, tail: int) -> dict[str, float]:
    """Medians over the last `tail` main-loop rows (the settled end of the
    run, not the warm-up)."""
    rows = result.rows[-tail:] if tail > 0 else result.rows
    if not rows:
        raise UsageError("the emulated run produced no main-loop rows to compare")
    return {
        "InjPW": statistics.median(r["inj_pw_raw"] for r in rows) * NEW_INJPW_MS_PER_COUNT,
        "FINADV": float(statistics.median(_signed(r["spark_adv_raw"]) for r in rows)) * 0.5,
        "RPM": float(statistics.median(r["rpm_raw"] for r in rows)),
        "MAP": float(statistics.median(r["map_raw"] for r in rows)),
        "BARO": float(statistics.median(r["baro_raw"] for r in rows)),
    }


def _signed(raw: int) -> int:
    return raw - 256 if raw >= 128 else raw


def emulated_engineering(raw_medians: dict[str, float],
                         channels: dict[str, Channel]) -> dict[str, float]:
    """Raw loop medians onto the compared channels' engineering scales. RPM
    through the RPM channel (the word reads twice the scripted crank rpm; the
    channel scale is the firmware's own math, so it cancels), MAP and BARO
    through theirs, FINADV as the signed x 0.5 deg scale."""
    out = dict(raw_medians)
    for name in ("RPM", "MAP", "BARO"):
        out[name] = channels[name].to_eng(raw_medians[name])
    return out


def _validity(result: ScenarioResult, stim: Stimulus, medians: dict[str, float]) -> list[str]:
    """Why the comparison is invalid (empty = valid)."""
    reasons: list[str] = []
    if result.error:
        reasons.append(f"chip escalation: {result.error}")
    if result.stop_hit is not None:
        reasons.append("Stop_Routine entered: the run did not keep running")
    faults = set(result.fault_codes) - MODEL_ARTIFACT_FAULTS
    if faults:
        reasons.append("fault code(s) beyond the model artifacts "
                       f"{sorted(MODEL_ARTIFACT_FAULTS)}: {sorted(faults)} -- limp-in path, "
                       "comparison invalid")
    if abs(medians["MAP"] - stim.counts["MAP"]) > 2:
        reasons.append(f"the emulated MAP ({medians['MAP']:.0f} counts) did not land on the fed "
                       f"{stim.counts['MAP']} -- stuck-sensor latch / limp-in, comparison invalid")
    return reasons


@dataclass
class ChannelCompare:
    channel: str
    logged: float
    emulated: float
    tol_abs: float
    tol_pct: float | None

    @property
    def abs_err(self) -> float:
        return abs(self.emulated - self.logged)

    @property
    def pct_err(self) -> float | None:
        return None if self.logged == 0 else self.abs_err / abs(self.logged) * 100.0

    @property
    def ok(self) -> bool:
        if self.abs_err <= self.tol_abs:
            return True
        pct = self.pct_err
        return pct is not None and self.tol_pct is not None and pct <= self.tol_pct


@dataclass
class ReplayReport:
    stimulus: Stimulus
    segment: list[dict[str, float]] = field(default_factory=list)
    compares: list[ChannelCompare] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    faults: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.invalid and all(c.ok for c in self.compares)

    @property
    def exit_code(self) -> int:
        if self.invalid:
            return 2
        return 0 if all(c.ok for c in self.compares) else 1


def replay_check(log_path: str | Path, idle: Scenario, channels: dict[str, Channel],
                 fw=None, *, run=run_scenario, t_from: float | None = None,
                 t_to: float | None = None, tail: int = 20, duration_ms: float = 2000.0,
                 cool_counts: int | None = None, old_scales: bool = False,
                 tolerances: dict[str, tuple[float, float | None]] | None = None,
                 frac: float = 0.05) -> ReplayReport:
    """Replay one log's steady segment through the emulator and compare.

    `run` is the emulator entry point (injected so tests need no ASM); `fw`
    is the Firmware it runs. `channels` maps channel name -> Channel (from
    `load_channels(asm, cal.map_bar)`), and `idle` is the idle scenario from
    `default_scenarios(cal)`.
    """
    tolerances = tolerances or DEFAULT_TOLERANCES
    _header, rows = read_log(log_path)
    if not rows:
        raise UsageError("the log has no data rows")
    if looks_like_old_scales(rows) and not old_scales:
        raise OldLogError(
            "this log's InjPW values are far above any new-scale reading: it was "
            f"recorded before 189cfa8 (InjPW raw x {OLD_INJPW_MS_PER_COUNT:g} mSec, FINADV with a "
            "-64 deg offset). Re-log, or pass --old-scales to apply the inverse correction")
    seg = select_segment(rows, t_from=t_from, t_to=t_to, frac=frac)
    stim = build_stimulus(seg, channels, cool_counts=cool_counts)
    sc = build_scenario(stim, idle, duration_ms)
    result = run(sc, fw)
    medians = tail_medians(result, tail)
    channels.setdefault("RPM", Channel("RPM", "EngineRpm_HB", 0x5D, "rpm", 0, 8192, 2))
    report = ReplayReport(stimulus=stim, segment=seg,
                          invalid=_validity(result, stim, medians),
                          faults=list(result.fault_codes))
    logged = logged_medians(seg, old_scales=old_scales)
    if "MAP" not in logged and "MAPV" in _columns(seg):
        # MAPV-only log: the logged MAP is the converter's own decode of the
        # volts (exactly the "MAP != converter(MAPV)" check's other side).
        logged["MAP"] = channels["MAP"].to_eng(stim.counts["MAP"])
    emulated = emulated_engineering(medians, channels)
    for name in ("InjPW", "FINADV", "RPM", "MAP", "BARO"):
        if name not in logged:
            report.invalid.append(f"{name} is not in the log; it cannot be compared")
            continue
        if name not in channels and name not in ("InjPW", "FINADV"):
            report.invalid.append(f"{name} has no channel scale to decode the emulated raw")
            continue
        tol_abs, tol_pct = tolerances.get(name, (float("inf"), None))
        report.compares.append(ChannelCompare(name, logged[name], emulated[name], tol_abs, tol_pct))
    return report


# ------------------------------------------------------------------- output
def format_report(report: ReplayReport) -> str:
    lines = [
        f"segment: {len(report.segment)} rows, "
        f"t={report.segment[0]['t']:.1f}..{report.segment[-1]['t']:.1f} s",
        f"stimulus: rpm {report.stimulus.rpm:g}, mph {report.stimulus.mph:g}, "
        + ", ".join(f"{k} {v} counts" for k, v in sorted(report.stimulus.counts.items())),
    ]
    lines += [f"note: {n}" for n in report.stimulus.notes]
    if report.faults:
        lines.append(f"fault codes seen: {', '.join(report.faults)}")
    lines.append("")
    lines.append(f"{'channel':<8} {'logged':>12} {'emulated':>12} {'abs err':>10} "
                 f"{'% err':>8}  verdict")
    for c in report.compares:
        unit = COMPARE_UNITS[c.channel]
        verdict = "ok" if c.ok else "OFF"
        if report.invalid:
            verdict = "invalid"
        pct = "n/a" if c.pct_err is None else f"{c.pct_err:.1f}%"
        lines.append(f"{c.channel:<8} {c.logged:>9.3f} {unit:<2} {c.emulated:>9.3f} {unit:<2} "
                     f"{c.abs_err:>10.3f} {pct:>8}  {verdict}")
    lines.append("tolerances: " + ", ".join(
        f"{c.channel} abs {c.tol_abs:g}" + (f" / {c.tol_pct:g}%" if c.tol_pct is not None else "")
        for c in report.compares))
    for reason in report.invalid:
        lines.append(f"INVALID: {reason}")
    return "\n".join(lines)


# ---------------------------------------------------------------------- CLI
def build_firmware(asm: str | Path, cal: CalFile) -> Firmware:
    return Firmware(asm, cal)


def parse_tol(specs: list[str] | None) -> dict[str, tuple[float, float | None]]:
    """--tol CH=ABS overrides of the default absolute tolerances."""
    out: dict[str, tuple[float, float | None]] = {}
    for spec in specs or []:
        name, _, value = spec.partition("=")
        if name not in COMPARE_UNITS or not value:
            raise UsageError(f"--tol expects CHANNEL=ABS with CHANNEL one of "
                             f"{', '.join(COMPARE_UNITS)}; got {spec!r}")
        out[name] = (float(value), DEFAULT_TOLERANCES[name][1])
    return out


def main(argv: list[str] | None = None, *, run=run_scenario,
         build_fw=build_firmware, channels: dict[str, Channel] | None = None,
         idle: Scenario | None = None) -> int:
    """`channels` and `idle` are injectable so tests can run the CLI without
    the ASM: when both are given, the cal and ASM are never read."""
    p = argparse.ArgumentParser(
        prog="python -m tsmec.emu.replay_check",
        description="Replay a steady segment of a recorded log through the "
                    "emulator and print logged vs emulated per channel.")
    p.add_argument("asm", help="the firmware ASM the log was taken with")
    p.add_argument("cal", help="the calibration (.mpt) the log was taken with")
    p.add_argument("log", help="a tsmec-log/1 CSV recorded with 189cfa8 or later")
    p.add_argument("--from", dest="t_from", type=float, metavar="T",
                   help="segment start in seconds (default: auto, longest steady stretch)")
    p.add_argument("--to", dest="t_to", type=float, metavar="T", help="segment end in seconds")
    p.add_argument("--frac", type=float, default=0.05,
                   help="auto-segment RPM std threshold, fraction of the mean (default 0.05)")
    p.add_argument("--tail", type=int, default=20,
                   help="emulated median over the last N main-loop rows (default 20)")
    p.add_argument("--duration-ms", type=float, default=2000.0,
                   help="simulated run length cap in ms (default 2000)")
    p.add_argument("--cool-count", type=int, default=None, metavar="COUNTS",
                   help="force the coolant A/D counts (overrides the logged COOL)")
    p.add_argument("--old-scales", action="store_true",
                   help="the log predates 189cfa8: apply the InjPW /187.5 and "
                        "FINADV offset inverse corrections to the logged values")
    p.add_argument("--tol", action="append", metavar="CH=ABS", default=None,
                   help=f"absolute tolerance override, e.g. --tol InjPW=0.25 "
                        f"({', '.join(COMPARE_UNITS)})")
    a = p.parse_args(argv)
    try:
        tolerances = {**DEFAULT_TOLERANCES, **parse_tol(a.tol)}
        cal = None
        if channels is None or idle is None:
            cal = CalFile.load(a.cal)
            channels = channels or {c.name: c for c in load_channels(a.asm, cal.map_bar)}
            idle = idle or next((s for s in default_scenarios(cal) if s.name == "idle"), None)
            if idle is None:
                raise UsageError("the firmware has no idle scenario to replace")
        report = replay_check(a.log, idle, channels, build_fw(a.asm, cal), run=run,
                              t_from=a.t_from, t_to=a.t_to, tail=a.tail,
                              duration_ms=a.duration_ms, cool_counts=a.cool_count,
                              old_scales=a.old_scales, tolerances=tolerances,
                              frac=a.frac)
    except UsageError as e:
        print(f"replay-check: {e}", file=sys.stderr)
        return 3
    print(format_report(report))
    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
