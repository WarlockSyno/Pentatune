"""Command line: `pentatune <command>`. Everything the app does is reachable here."""
from __future__ import annotations

import argparse
import difflib
import sys
from pathlib import Path

from .cal import curves
from .fsutil import atomic_write
from .cal.model import Kind
from .cal.parser import CalFile
from .checks.rules import ERROR, run_all
from .platform import (ASSMFILE_TAG, REGISTRY, Platform, UnknownPlatformError,
                       platform_for_assmfile, platform_ids)


class CliUsageError(Exception):
    """A mistake in what the user typed (an unknown table or feature, the wrong kind of file): one line on stderr
    and exit status 2, not a traceback."""


# Every subcommand that takes a firmware ASM resolves it in the same order (ticket 05): the
# explicit <asm> argument wins (the v19 workflow, unchanged), then --platform names a registered
# profile for the ambiguous cases, and finally the tune's own ';mpassmfile' declaration is looked
# up through the platform registry (tsmec.platform). Commands that take no tune (channels, log,
# rbcp patch) have only the first two steps: there is no declaration to fall back to.
RESOLUTION = "<asm> argument, then --platform, then the tune's ';mpassmfile' declaration"


def _platform_notice(cal: CalFile) -> str | None:
    """The one-line warning for a tune that names no platform this suite knows (None when it is
    fine, nothing to announce). Printed on stderr so stdout stays machine-readable: since ticket
    02 such a tune shows and edits the ;mp tags' own scales, and that must not be silent."""
    declared = (cal.header.get(ASSMFILE_TAG) or "").strip()
    if cal.platform is not None:
        return None
    if not declared:
        return (f"WARNING  {cal.path.name} declares no ';{ASSMFILE_TAG}', so it names no ECU: the ;mp tags' own "
                "scales are shown and no firmware-specific corrections or rules apply. Declare the firmware in "
                "the tune's header, or pass --platform where the command takes one.")
    return (f"WARNING  no platform profile matches ';{ASSMFILE_TAG} {declared}' on {cal.path.name}: the ;mp tags' "
            f"own scales are shown and no firmware-specific corrections or rules apply (registered: "
            f"{', '.join(platform_ids())}).")


def _load_cal(path) -> CalFile:
    """CalFile.load, with "this file is not a calibration" (a ValueError whose message already says what to do)
    reported as a usage error instead of a traceback. Every CLI calibration load passes through here, so the
    undeclared-ECU notice is announced once, at load, wherever a tune is opened."""
    try:
        cal = CalFile.load(path)
    except ValueError as e:
        raise CliUsageError(str(e)) from None
    notice = _platform_notice(cal)
    if notice:
        print(notice, file=sys.stderr)
    return cal


def _platform_flag(s) -> None:
    """--platform on a subcommand that takes a firmware ASM: an explicit profile for the ambiguous
    cases (the tune declares nothing, or its firmware source is not on disk beside it)."""
    s.add_argument("--platform", metavar="ID", choices=list(platform_ids()),
                   help="resolve the firmware ASM from this registered platform when <asm> is omitted "
                        f"(resolution: {RESOLUTION}; registered: {', '.join(platform_ids())})")


def _platform_of_file(asm: Path) -> Platform | None:
    """The platform a firmware file's name answers to (None: matches no registered profile)."""
    try:
        return platform_for_assmfile(asm.name)
    except UnknownPlatformError:
        return None


def _find_asm_file(platform: Platform, cal_dir: Path | None, declared: str = "") -> Path:
    """The firmware source file for `platform`: the declared ';mpassmfile' value tried as a path
    first (the tag may carry one), then the profile's registered source names — each next to the
    tune and in the current directory, and also matched case-insensitively, because MPTune writes
    the tag from the tuner's machine and the file on disk need not share its spelling (the v19
    fixture is T-SMEC_v19.asm where the tag says t-smec_v19.asm)."""
    names = ([declared] if declared else []) + list(platform.asm_patterns)
    dirs = ([cal_dir] if cal_dir else []) + ([] if cal_dir == Path.cwd() else [Path.cwd()])
    for d in dirs:
        for n in names:
            cand = d / n.replace("\\", "/")
            if cand.is_file():
                return cand
        fold = {e.name.casefold(): e for e in d.iterdir()} if d.is_dir() else {}
        for n in names:
            hit = fold.get(Path(n.replace("\\", "/")).name)
            if hit is not None and hit.is_file():
                return hit
    looked = ", ".join(str(d) for d in dirs)
    raise CliUsageError(f"no firmware ASM found for platform {platform.id!r}: looked for "
                        f"{', '.join(sorted(set(names)))} in {looked}; pass <asm> explicitly "
                        f"(resolution: {RESOLUTION})")


def _warn_mismatch(declared: str, declared_platform: Platform | None, what: str,
                   other: Platform | None) -> None:
    """The chosen ASM (--platform or an explicit file) and the tune's own ';mpassmfile' disagree:
    say so on stderr and go on. A warning, never a refusal — the explicit choice wins by design."""
    if not declared:
        return          # nothing declared: the undeclared-ECU notice already covered it
    if other is declared_platform:
        return
    have = declared_platform.id if declared_platform else "no registered profile matches it"
    got = other.id if other else "it matches no registered platform"
    print(f"WARNING  the tune declares ';{ASSMFILE_TAG} {declared}' ({have}) but {what} — {got}: "
          "using it anyway", file=sys.stderr)


def _resolve_asm(a, cal: CalFile | None) -> tuple[Path, Platform | None]:
    """The firmware ASM for a subcommand, in RESOLUTION order. Returns (asm path, the platform it
    was resolved from). Warnings go to stderr; nothing here refuses an explicit choice."""
    explicit, flag = getattr(a, "asm", None), getattr(a, "platform", None)
    declared = (cal.header.get(ASSMFILE_TAG) or "").strip() if cal else ""
    declared_platform = cal.platform if cal else None

    if explicit:
        asm = Path(explicit)
        if not asm.is_file():
            raise CliUsageError(f"{asm}: no such firmware ASM file")
        plat = _platform_of_file(asm)
        _warn_mismatch(declared, declared_platform, f"the <asm> you passed ({asm})", plat)
        return asm, plat

    if flag:
        platform = REGISTRY[flag]
        _warn_mismatch(declared, declared_platform, f"--platform {flag}", platform)
        return _find_asm_file(platform, cal.path.parent if cal else None), platform

    if cal is None:
        raise CliUsageError(f"no firmware ASM given; pass <asm> or --platform (resolution: {RESOLUTION})")
    if declared_platform is None:
        if declared:
            raise CliUsageError(f"no platform profile matches ';{ASSMFILE_TAG} {declared}' on {cal.path.name}, "
                                f"so Pentatune will not guess the ECU; pass <asm> or --platform (registered: "
                                f"{', '.join(platform_ids())})")
        raise CliUsageError(f"{cal.path.name} declares no ';{ASSMFILE_TAG}', so Pentatune will not guess its "
                            f"ECU; pass <asm> or --platform (resolution: {RESOLUTION})")
    return _find_asm_file(declared_platform, cal.path.parent, declared), declared_platform


def _shift_optional_asm(a) -> None:
    """<asm> is optional on these subcommands, and argparse binds positionals from the left, so
    when it is left out the remaining positionals shift one place: `build CAL OUT`, `footprint CAL`,
    `emu CAL`, `log PORT OUT`. One positional that cannot be resolved is rejected by the command
    with its usage line, never silently mis-read."""
    if a.cmd == "build" and a.out is None and a.cal is not None:
        a.out, a.cal, a.asm = a.cal, a.asm, None
    elif a.cmd in ("footprint", "emu") and a.cal is None and a.asm is not None:
        a.cal, a.asm = a.asm, None
    elif a.cmd == "log" and a.out is None and a.port is not None:
        a.out, a.port, a.asm = a.port, a.asm, None


def _table_names(cal: CalFile, names: list[str]) -> None:
    """Fail on the first name the calibration does not have, before anything is printed or changed."""
    for n in names:
        if n not in cal.by_name:
            near = difflib.get_close_matches(n, list(cal.by_name), n=3, cutoff=0.6)
            hint = f" (did you mean {', '.join(near)}?)" if near else " (`pentatune show <cal>` lists every table)"
            raise CliUsageError(f"no table named {n!r} in this calibration{hint}")


def _show(cal: CalFile, name: str) -> str:
    t = cal.by_name[name]
    unit = t.yaxis.unit if t.yaxis else ""
    if t.kind == Kind.CHOICE:
        raw = t.data[0].value
        label = next((l for l, v in t.choice_options() if v == raw), "?")
        return f"{t.cname} = {label}  (raw {t.data[0].text})  {t.lname}"
    if t.kind == Kind.SCALAR:
        return f"{t.cname} = {cal.value(name):.2f} {unit}  (raw {t.data[0].text})  {t.lname}"
    if t.kind == Kind.BITFIELD:
        v = t.data[0].value
        bits = [f"  bit{i} {'ON ' if v >> i & 1 else 'off'} {c}" for i, c in enumerate(t.choices)]
        return f"{t.cname} = {t.data[0].text}\n" + "\n".join(bits)
    if t.kind in (Kind.CURVE, Kind.WCURVE):
        pts = curves.points(t)
        xa, ya = t.xaxis, t.yaxis
        ym = 0xFFFF if t.kind == Kind.WCURVE else 0xFF
        rows = [f"  {xa.to_eng(x) if xa else x:8.1f} -> {ya.to_eng(y, ym) if ya else y:8.2f}" for x, y in pts]
        return f"{t.cname} ({len(pts)} points, {xa.unit if xa else ''} -> {unit})\n" + "\n".join(rows)
    if t.tbltype == 16:
        from .cal import timing
        g = timing.grid(cal, t)
        head = "  psi  " + " ".join(f"{r:5.0f}" for r in g.rpm)
        rows = [f"{p:+5.0f}  " + " ".join(f"{v:5.1f}" for v in row) for p, row in reversed(list(zip(g.map_psi, g.deg)))]
        return f"{t.cname} total timing, degrees (computed view)\n{head}\n" + "\n".join(rows)
    from .cal import ramp
    if ramp.is_ramp(t):
        rows = []
        for c in range(10):
            (rr, rl), (lr, ll) = ramp.cell(t, "ramp", c), ramp.cell(t, "limit", c)
            rows.append(f"  {ramp.cell_label(t, c):38} ramp {rr:3}/{rl:<3} ({ramp.percent(rr):.1f}%/{ramp.percent(rl):.1f}%)"
                        f"  limit {lr:3}/{ll:<3}")
        return f"{t.cname} O2 ramp grid, rich/lean kicks\n" + "\n".join(rows)
    return f"{t.cname} ({t.kind.value}) = " + " ".join(d.text for d in t.data)


def _save(cal: CalFile, out: str | None) -> None:
    cal.save(out)
    print(f"saved {out or cal.path}")


def _print_sensor_report(cal: CalFile, old: dict[str, int], sensor: str) -> None:
    """The constant diff and the fit error for a named MAP sensor preset."""
    from .cal.convert import MAP_SENSOR_PRESETS
    preset = MAP_SENSOR_PRESETS[sensor]
    for name, oldv in old.items():
        t = cal.by_name.get(name)
        if t is None:
            continue
        newv = t.data[0].value
        w = 4 if t.data[0].size == 2 else 2
        print(f"  {t.cname} 0x{oldv:0{w}X} -> 0x{newv:0{w}X}")
    if preset.worst_psi is not None:
        print(f"  worst error {preset.worst_psi:+.2f} psi, rms {preset.rms_psi:.2f} psi against "
              f"{preset.name} ({preset.curve}) over {preset.v_lo:g}-{preset.v_hi:g} V")


def _rbcp(a) -> int:
    from .logger import rbcp
    from .logger.channels import DEFAULT_NAMES, load_channels, pick
    if a.action == "patch":
        if len(a.args) == 1 and a.platform:
            # patch OUT.asm --platform ID: the ASM comes from the profile's registered source,
            # looked for in the current directory (rbcp patch takes no tune to declare it)
            out = Path(a.args[0])
            src = _find_asm_file(REGISTRY[a.platform], None)
        elif len(a.args) == 2:
            src, out = Path(a.args[0]), Path(a.args[1])
        else:
            print("usage: pentatune rbcp patch ASM OUT.asm", file=sys.stderr)
            return 2
        names = [n.strip() for n in a.channels.split(",") if n.strip()] or DEFAULT_NAMES
        chans = pick(load_channels(src, a.bar), names)
        far = [c.name for c in chans if any(x >= 0x100 for x in c.addresses)]
        chans = [c for c in chans if c.name not in far]
        try:
            layout = rbcp.Layout(chans, a.every)
            out.write_text(rbcp.firmware_patch(src.read_text(encoding="latin-1"), layout), encoding="latin-1")
        except ValueError as e:
            print(f"rbcp: {e}", file=sys.stderr)
            return 1
        lay = out.with_suffix(".rbcp.json")
        lay.write_text(layout.to_json())
        print(f"wrote {out} and {lay}: {len(chans)} channels, {layout.frame_len}-byte frame every "
              f"{layout.every} loop(s)" + (f"; skipped (not in internal RAM): {', '.join(far)}" if far else ""))
        print("Build it with `pentatune build`. Untested on a car: bench test with the One ROM first.")
        return 0
    if len(a.args) not in (2, 3):
        print("usage: pentatune rbcp log LAYOUT.json OUT.csv [PORT]", file=sys.stderr)
        return 2
    import time
    from .logger.logfile import LogWriter
    layout = rbcp.Layout.load(a.args[0])
    port = a.args[2] if len(a.args) == 3 else rbcp.find_port()
    if not port:
        print("no One ROM serial port found (vid 1209 pid f542); give the port", file=sys.stderr)
        return 1
    src = rbcp.RbcpSource(port, layout)
    w = LogWriter(a.args[1], [c.name for c in layout.channels], note=f"One ROM {port}")
    start, n = time.monotonic(), 0
    try:
        for t, vals in src.samples():
            w.write(t, vals)
            n += 1
            if a.seconds and time.monotonic() - start > a.seconds:
                src.close()
    except KeyboardInterrupt:
        src.close()
    finally:
        w.close()
    p = src.parser
    print(f"{n} samples written to {a.args[1]} ({p.dropped} frames missed, {p.skipped} other bytes skipped)")
    return 0


EXIT_EPILOG = """exit status:
  0  done (for `check`: no error-level finding)
  1  findings or a failed operation (`check` found an error, a build or device step failed)
  2  usage error, or a file that cannot be read or written (missing, a directory, no permission)"""

EXIT_IO = 2


def _tolerate_console_encoding() -> None:
    """Output must never kill a command. A table description holds characters (>=, lambda, the degree sign) that a
    Windows console or a redirected pipe (cp437/cp1252) cannot encode; print a `?` for those instead of raising
    UnicodeEncodeError. The stream's own encoding is kept, so output that already worked is byte-for-byte the same.
    A windowed exe has no stdout at all (None)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: list[str] | None = None) -> int:
    """Run one command and return its exit status (see EXIT_EPILOG). A file the command cannot read or write is
    one line on stderr and status 2, not a traceback."""
    _tolerate_console_encoding()
    try:
        return _main(argv)
    except CliUsageError as e:
        print(f"pentatune: error: {e}", file=sys.stderr)
        return EXIT_IO
    except OSError as e:
        if e.filename is None and not e.strerror:        # e.g. serial.SerialException: a device step failed
            print(f"pentatune: error: {e}", file=sys.stderr)
            return 1
        print(f"pentatune: error: {e.filename or 'I/O'}: {e.strerror or e}", file=sys.stderr)
        return EXIT_IO


def _main(argv: list[str] | None) -> int:
    p = argparse.ArgumentParser(prog="pentatune", description="T-SMEC tuning suite", epilog=EXIT_EPILOG,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("check", help="run safety rules on a calibration")
    s.add_argument("cal")
    s = sub.add_parser("show", help="print tables from a calibration")
    s.add_argument("cal")
    s.add_argument("names", nargs="*", help="tables to print (all when omitted); an unknown name fails before "
                                            "anything is printed")
    s = sub.add_parser("set", help="set a single-byte table to an engineering value")
    s.add_argument("cal")
    s.add_argument("name")
    s.add_argument("value", type=float)
    s = sub.add_parser("bin", help="verify a 32K BIN: checksum and known-bug signatures")
    s.add_argument("bin")
    s = sub.add_parser("build", help="assemble, merge cal, fix checksum, check")
    s.add_argument("asm", nargs="?", help="firmware ASM; when omitted it is resolved: " + RESOLUTION)
    s.add_argument("cal", nargs="?")
    s.add_argument("out", nargs="?")
    s.add_argument("--asx", help="folder holding as6811/aslink")
    s.add_argument("--force", action="store_true", help="build even if safety errors are found")
    _platform_flag(s)
    s = sub.add_parser("diff", help="compare two calibrations")
    s.add_argument("a")
    s.add_argument("b")
    s = sub.add_parser("analyze", help="summarise a log: AFR by rpm and boost, overshoot, knock")
    s.add_argument("log")
    s = sub.add_parser("channels", help="list loggable RAM values from the firmware ASM")
    s.add_argument("asm", nargs="?", help="firmware ASM (resolution: the <asm> argument, then --platform)")
    _platform_flag(s)
    s.add_argument("--bar", type=float, default=2.0, help="MAP sensor bar rating (3 for a 3-bar)")
    s = sub.add_parser("log", help="log from the ECU over a serial port to CSV")
    s.add_argument("asm", nargs="?", help="firmware ASM, for channel addresses "
                                          "(resolution: the <asm> argument, then --platform)")
    s.add_argument("port", nargs="?", help="serial port, e.g. COM3 or /dev/ttyUSB0")
    s.add_argument("out", nargs="?", help="CSV file to write")
    s.add_argument("--bar", type=float, default=2.0)
    s.add_argument("--preset", help="named channel set instead of the default: "
                                    "default or idle (case-insensitive; the Channels dialog lists them)")
    s.add_argument("--seconds", type=float, default=0, help="stop after this long (0 = until Ctrl+C)")
    _platform_flag(s)
    s = sub.add_parser("footprint", help="what each firmware feature uses: code, RAM, tables, outputs (read only)")
    s.add_argument("asm", nargs="?", help="firmware ASM; when omitted it is resolved: " + RESOLUTION)
    s.add_argument("cal", nargs="?", help="the tune (.mpt) to assemble with")
    s.add_argument("--out", help="write the Markdown report here (default: print it)")
    _platform_flag(s)
    s = sub.add_parser("rbcp", help="One ROM single-cable logging: patch the firmware ASM, or log from its USB port")
    s.add_argument("action", choices=["patch", "log"])
    s.add_argument("args", nargs="+", help="patch: ASM OUT.asm   log: LAYOUT.json OUT.csv [PORT]")
    _platform_flag(s)
    s.add_argument("--channels", default="", help="patch: short names, comma separated (default: the dashboard set)")
    s.add_argument("--every", type=int, default=2, help="patch: send every Nth main loop (1, 2, 4, 8, 16)")
    s.add_argument("--bar", type=float, default=2.0)
    s.add_argument("--seconds", type=float, default=0, help="log: stop after this long (0 = until Ctrl+C)")
    s = sub.add_parser("mapsensor", help="convert a calibration to a different MAP sensor")
    s.add_argument("cal", nargs="?", help="the tune (.mpt); omit with --list-sensors")
    s.add_argument("bar", type=float, nargs="?", help="new sensor, e.g. 3 for a 3-bar")
    s.add_argument("--sensor", help="named sensor preset for the constants, e.g. gm-12223861 "
                                    "(--list-sensors shows them)")
    s.add_argument("--list-sensors", action="store_true", help="list the named MAP sensor presets and exit")
    s.add_argument("-o", "--out", help="write here instead of over the input")
    s = sub.add_parser("injectors", help="rescale fuel for new injectors (lb/hr, same fuel pressure)")
    s.add_argument("cal")
    s.add_argument("size", type=float)
    s.add_argument("-o", "--out")
    s = sub.add_parser("fuel", help="show or change target AFRs, or suggest fuel from a log")
    s.add_argument("cal")
    s.add_argument("which", choices=["none", "part", "full"], help="closed, part or full throttle")
    s.add_argument("--set", metavar="AFR", help="new targets: one AFR for all, or 61 comma-separated values")
    s.add_argument("--suggest", metavar="LOG", help="log with MAP, AFRatio and TPSV columns")
    s.add_argument("--apply", action="store_true", help="apply the suggestions (each capped at 15%%)")
    s.add_argument("-o", "--out")
    s = sub.add_parser("autotune", help="correct all three fuel tables from a wideband log")
    s.add_argument("cal")
    s.add_argument("logs", nargs="+")
    s.add_argument("--apply", action="store_true", help="write the corrections (each capped at 15%%)")
    s.add_argument("--min-coolant", type=float, default=160.0)
    s.add_argument("--lag", type=float, default=0.0, help="wideband delay in seconds (pairs AFR with earlier rows)")
    s.add_argument("--max-spread", type=float, default=1.0, help="hold back points whose AFR scatters more")
    s.add_argument("--filter", metavar="EXPR", help="only use rows where EXPR is true, e.g. 'abs(slope(TPSV,0.3))<1'")
    s.add_argument("-o", "--out")
    s = sub.add_parser("faults", help="decode the ECU's stored fault codes and the fault masks")
    s.add_argument("cal")
    s.add_argument("asm", nargs="?", help="firmware ASM (the code table comes from it); when omitted it is "
                                          "resolved: " + RESOLUTION)
    _platform_flag(s)
    s.add_argument("--log", help="a log with the fault list channels: show what was stored")
    s = sub.add_parser("tuningmode", help="freeze the ECU's adaptives while tuning (or put them back)")
    s.add_argument("cal")
    s.add_argument("action", choices=["on", "off", "status"])
    s.add_argument("-o", "--out")
    s = sub.add_parser("feature", help="one firmware feature's tables, option bits and channels")
    s.add_argument("cal")
    s.add_argument("key", nargs="?", help="feature key; omit to list them")
    s = sub.add_parser("histogram", help="bin a log channel on a table's axis (or even steps)")
    s.add_argument("log")
    s.add_argument("--cal", help="tune to take breakpoints from")
    s.add_argument("--table", help="table whose x axis gives the breakpoints")
    s.add_argument("-x", default="MAP", help="x channel (default MAP)")
    s.add_argument("-y", help="y channel for a 2D histogram")
    s.add_argument("-v", "--value", default="AFRatio", help="channel to average (default AFRatio)")
    s.add_argument("--mode", default="avg", choices=["avg", "min", "max", "last", "count"])
    s.add_argument("--min-hits", type=int, default=5)
    s.add_argument("--filter", metavar="EXPR", help="only rows where EXPR is true")
    s.add_argument("--pad", type=float, default=0.0, help="also drop this many seconds either side")
    s = sub.add_parser("ostrich", help="Moates Ostrich 2.0: find it, read/write the ROM, send a tune's changes")
    s.add_argument("action", choices=["find", "read", "write", "sync"])
    s.add_argument("file", nargs="?", help="read: BIN to save; write: BIN to send; sync: tune (.mpt) to send")
    s.add_argument("--port", help="serial port (default: the first Ostrich found)")
    s = sub.add_parser("frombin", help="read a BIN's calibration using a tune as the template")
    s.add_argument("template")
    s.add_argument("bin")
    s.add_argument("out", help=".mpt to write")
    s = sub.add_parser("info", help="model year, engine, revision notes")
    s.add_argument("cal")
    s = sub.add_parser("wgtune", help="wastegate duty corrections from full-throttle logs (BSTT vs boost)")
    s.add_argument("cal")
    s.add_argument("logs", nargs="+")
    s.add_argument("--table", default="DCWOT", choices=["DCWOT", "T2DCWOT"])
    s.add_argument("--apply", action="store_true", help="write the changes (each capped at 5%%)")
    s.add_argument("-o", "--out")
    s = sub.add_parser("knock", help="timing pull suggestions from knock in logs")
    s.add_argument("cal")
    s.add_argument("logs", nargs="+")
    s.add_argument("--apply", action="store_true", help="pull the suggested timing (at most 2 degrees a point)")
    s.add_argument("-o", "--out")
    s = sub.add_parser("dyno", help="wheel hp and torque per full-throttle pull, from vehicle speed")
    s.add_argument("log")
    s.add_argument("--weight", type=float, default=3000.0, help="lb, with driver")
    s.add_argument("--cda", type=float, default=0.65, help="drag area, m2")
    s.add_argument("--rate", type=float, default=20.0, help="Hz, if the log has no t column")
    s = sub.add_parser("history", help="list a tune's snapshots, take one, or restore one")
    s.add_argument("cal")
    s.add_argument("--save", metavar="NOTE", nargs="?", const="", help="take a snapshot now")
    s.add_argument("--restore", metavar="N", type=int, help="restore snapshot N (1 = newest) into the tune file")
    s = sub.add_parser("emu", help="run the firmware's SparkAdvance against the tune and compare with the model")
    s.add_argument("asm", nargs="?", help="firmware ASM; when omitted it is resolved: " + RESOLUTION)
    s.add_argument("cal", nargs="?")
    s.add_argument("--part", action="store_true", help="part throttle instead of full")
    _platform_flag(s)
    s = sub.add_parser("gui", help="open the desktop app (from pentatune-cli it stays attached to the console)")
    s.add_argument("--reset-layout", action="store_true",
                   help="forget the saved window size and dock arrangement (if the window is stuck or slow)")

    a = p.parse_args(argv)
    _shift_optional_asm(a)     # <asm> omitted: the remaining positionals shift one place left

    if a.cmd == "check":
        findings = run_all(_load_cal(a.cal))
        for f in findings:
            print(f"{f.severity.upper():8} {f.message}")
        print(f"{len(findings)} finding(s)")
        return 1 if any(f.severity == ERROR for f in findings) else 0

    if a.cmd == "show":
        cal = _load_cal(a.cal)
        _table_names(cal, a.names)
        for n in a.names or [t.cname for t in cal.tables]:
            print(_show(cal, n))
        return 0

    if a.cmd == "set":
        from .cal import locks
        cal = _load_cal(a.cal)
        _table_names(cal, [a.name])
        t = cal.by_name[a.name]
        if t.kind != Kind.SCALAR or not t.yaxis:
            print(f"{a.name} is a {t.kind.value}; use the app to edit it", file=sys.stderr)
            return 2
        if 0 in locks.load(cal).get(a.name, ()):
            print(f"{a.name} is locked; unlock it in the app first", file=sys.stderr)
            return 2
        cal.set_raw(t, 0, t.yaxis.to_raw(a.value))
        cal.save()
        print(_show(cal, a.name))
        return 0

    if a.cmd == "bin":
        from .build import checksum, signatures
        img = Path(a.bin).read_bytes()
        if len(img) != checksum.ROM_SIZE:
            raise CliUsageError(f"{a.bin}: not a 32K ROM image ({len(img)} bytes, expected 32768)")
        print(f"checksum: {'OK' if checksum.is_valid(img) else 'BAD (fault 53)'}")
        rv = checksum.reset_vector(img)
        print(f"reset vector: {rv:#06x} " + ("OK" if checksum.reset_ok(img) else "NOT IN ROM: this image won't start"))
        for sig, state in signatures.scan(img):
            print(f"{sig.id}: {state}  ({sig.meaning})")
        return 0

    if a.cmd == "build":
        from .build.pipeline import BuildError, build
        if a.cal is None or a.out is None:
            raise CliUsageError("usage: pentatune build [ASM] CAL OUT (the ASM resolves: " + RESOLUTION + ")")
        cal = _load_cal(a.cal)             # the declaration decides the ASM when none is given
        asm, _ = _resolve_asm(a, cal)
        try:
            rec = build(asm, Path(a.cal), Path(a.out), Path(a.asx) if a.asx else None, a.force)
        except BuildError as e:
            print(e, file=sys.stderr)
            return 1
        print(f"built {a.out}/smec.bin  sha256 {rec.bin_sha256[:12]}  checksum {'OK' if rec.checksum_ok else 'BAD'}")
        return 0

    if a.cmd == "diff":
        from .cal.diff import diff
        rows = diff(_load_cal(a.a), _load_cal(a.b))
        for r in rows:
            print(f"{r.cname:10} {r.status:9}  {r.a}  ->  {r.b}")
        print(f"{len(rows)} table(s) differ")
        return 0

    if a.cmd == "analyze":
        from .analysis.report import analyze, format_report, load_log
        _, rows = load_log(a.log)
        print(format_report(analyze(rows)))
        return 0

    if a.cmd == "channels":
        from .logger.channels import load_channels
        asm, _ = _resolve_asm(a, None)
        for c in load_channels(asm, a.bar):
            print(f"{c.name:14} {c.address:#04x} {'word' if c.size == 2 else 'byte'}  {c.lo:g}..{c.hi:g} {c.unit}  {c.symbol}")
        return 0

    if a.cmd == "log":
        import time
        from .logger.channels import DEFAULT_NAMES, PRESETS, load_channels, pick, preset_names
        from .logger.logfile import LogWriter
        from .logger.protocol import LinkError
        from .logger.sources import SerialSource
        if a.preset:
            try:
                names = preset_names(a.preset)
            except KeyError:
                raise CliUsageError(f"no channel preset named {a.preset!r} "
                                    f"(presets: {', '.join(PRESETS)})") from None
        else:
            names = DEFAULT_NAMES
        if a.port is None or a.out is None:
            raise CliUsageError("usage: pentatune log [ASM] PORT OUT (the ASM resolves: the <asm> "
                                "argument, then --platform)")
        asm, _ = _resolve_asm(a, None)
        src = SerialSource(a.port, pick(load_channels(asm, a.bar), names))
        w = LogWriter(a.out, [c.name for c in src.channels], note=f"{a.port}")
        start, n = time.monotonic(), 0
        try:
            for t, vals in src.samples():
                w.write(t, vals)
                n += 1
                if a.seconds and time.monotonic() - start > a.seconds:
                    src.close()
        except KeyboardInterrupt:
            src.close()
        except LinkError as e:
            print(f"link error: {e}", file=sys.stderr)
            return 1
        finally:
            w.close()
        print(f"{n} samples written to {a.out}")
        return 0

    if a.cmd == "footprint":
        from .emu import footprint
        if a.cal is None:
            raise CliUsageError("usage: pentatune footprint [ASM] CAL (the ASM resolves: " + RESOLUTION + ")")
        cal = _load_cal(a.cal)
        asm, _ = _resolve_asm(a, cal)
        text = footprint.report(footprint.analyse(asm, a.cal))
        if a.out:
            Path(a.out).write_text(text)
            print(f"wrote {a.out}")
        else:
            print(text)
        return 0

    if a.cmd == "rbcp":
        return _rbcp(a)

    if a.cmd == "mapsensor" and a.list_sensors:
        from .cal.convert import MAP_SENSOR_PRESETS
        for p in MAP_SENSOR_PRESETS.values():
            err = (f"worst {p.worst_psi:+.2f} psi, rms {p.rms_psi:.2f} psi against its curve"
                   if p.worst_psi is not None else "the constants define the sensor (no separate curve)")
            print(f"{p.key}  {p.name}  {p.bar:g} bar  MAPMULT 0x{p.mult:02X} MAPADD 0x{p.add:04X}")
            print(f"  {err}; source: {p.source}")
        return 0

    if a.cmd == "mapsensor" and (a.cal is None or a.bar is None):
        print("usage: pentatune mapsensor CAL BAR [--sensor NAME] [-o OUT] "
              "(or `mapsensor --list-sensors`)", file=sys.stderr)
        return 2

    if a.cmd in ("mapsensor", "injectors"):
        from .cal import convert
        cal = _load_cal(a.cal)
        sensor = a.sensor if a.cmd == "mapsensor" else None
        if sensor:
            old = {t.cname: t.data[0].value for t in cal.tables if t.mapaxis in ("b", "w")}
        try:
            warn = (convert.change_map_sensor(cal, a.bar, sensor) if a.cmd == "mapsensor"
                    else convert.resize_injectors(cal, a.size))
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        for w in dict.fromkeys(warn):
            print(f"WARNING  {w}")
        print(cal.undo_stack[-1][0] if cal.undo_stack else "nothing to change")
        if sensor:
            _print_sensor_report(cal, old, sensor)
        _save(cal, a.out)
        return 0

    if a.cmd == "fuel":
        from .cal import fuel
        cal = _load_cal(a.cal)
        tgt = fuel.targets(cal, a.which)
        if a.set:
            vals = [float(v) for v in a.set.split(",")]
            new = vals * fuel.BINS if len(vals) == 1 else vals
            for m, old, now in fuel.set_targets(cal, a.which, new):
                print(f"  {m:5.1f} psi abs  {old:6} -> {now:6}")
            _save(cal, a.out)
            return 0
        if a.suggest:
            from .analysis.report import load_log
            _, rows = load_log(a.suggest)
            sugg = fuel.suggest(cal, a.which, rows)
            for g in sugg:
                print(f"  point {g.point + 1:2}  {g.map_abs:5.1f} psi abs  {g.samples:5} samples  "
                      f"AFR {g.measured:5.2f} vs {g.target:5.2f}  fuel x{g.factor:.3f}")
            if not sugg:
                print("no point has enough samples")
            if a.apply and sugg:
                fuel.apply_suggestions(cal, a.which, sugg)
                _save(cal, a.out)
            return 0
        for k in range(0, fuel.BINS, 5):
            print(f"  {k:2} psi abs  " + " ".join(f"{v:5.2f}" for v in tgt[k:k + 5]))
        try:
            rows = [d for d in fuel.delivered(cal, a.which) if d.pw_us > 0]
        except ValueError:
            rows = []
        if rows:
            print("Delivered now (MPTune's fuel model):")
            for d in rows:
                print(f"  point {d.point + 1:2}  {d.map_abs:5.1f} psi abs  {d.pw_us:6.0f} us  "
                      f"AFR {d.afr:5.2f} vs target {d.target:5.2f}")
        return 0

    if a.cmd == "autotune":
        from .analysis.report import load_log
        from .cal.autotune import AutoTune
        cal = _load_cal(a.cal)
        logs = [load_log(log)[1] for log in a.logs]
        accept = None
        if a.filter:
            from .analysis.filters import row_filter
            accept = row_filter(a.filter, logs)
        at = AutoTune(cal, min_coolant=a.min_coolant, lag=a.lag, max_spread=a.max_spread, accept=accept)
        for rows in logs:
            for r in rows:
                at.feed(r)
        print(f"{at.used} of {at.seen} samples used; skipped: " +
              (", ".join(f"{k} {v}" for k, v in at.skipped.items()) or "none"))
        for c in at.noisy():
            print(f"  {c.which:4} point {c.point + 1:2}  held back: AFR spread {c.spread:.2f} (limit {at.max_spread})")
        for c in at.ready():
            print(f"  {c.which:4} point {c.point + 1:2}  {c.map_abs:5.1f} psi abs  {c.samples:5} samples  "
                  f"AFR {c.measured:5.2f} vs {c.target:5.2f}  fuel {(c.factor - 1) * 100:+.1f}%")
        if a.apply:
            print(f"corrected {at.apply()} point(s)")
            _save(cal, a.out)
        return 0

    if a.cmd == "faults":
        from .cal import faults
        cal = _load_cal(a.cal)
        asm, _ = _resolve_asm(a, cal)
        if a.log:
            from .analysis.report import load_log
            rows = load_log(a.log)[1]
            seen = {}
            for r in rows:
                seen.update({k: v for k, v in r.items() if v})
            act = faults.decode(seen, asm)
            print("stored faults:" if act else "no stored faults in that log")
            for f in act:
                print(f"  {f.code:02d}  {f.description}")
        masked = faults.masked_faults(cal, asm)
        print("ignored (FLTMSK): " + (", ".join(f"{f.code:02d} {f.description}" for f in masked) or "none"))
        for m in faults.masks(cal, asm):
            if m.is_set:
                print(f"  {m.table} bit {m.bit} ({m.label}) on: {m.effect}")
        return 0

    if a.cmd == "tuningmode":
        from .cal import tuningmode
        cal = _load_cal(a.cal)
        if a.action == "status":
            print("tuning mode is " + ("on: " + ", ".join(f"{k}=0x{v:02X} saved" for k, v in tuningmode.saved(cal).items())
                                       if tuningmode.is_enabled(cal) else "off"))
            return 0
        if a.action == "on":
            for s_ in tuningmode.enable(cal):
                print(f"  {s_.table} = 0x{s_.value:02X}: {s_.effect}")
        else:
            for k, v in tuningmode.disable(cal).items():
                print(f"  {k} back to 0x{v:02X}")
        _save(cal, a.out)
        return 0

    if a.cmd == "feature":
        from .cal import firmware_features as ff
        cal = _load_cal(a.cal)
        if not a.key:
            for f in ff.features(cal):
                print(f"  {f.key:10} {f.title}")
            return 0
        from .cal.diff import describe
        try:
            f = ff.feature(cal, a.key)
        except KeyError:
            keys = [x.key for x in ff.features(cal)]
            raise CliUsageError(f"no feature {a.key!r}; known: {', '.join(keys)}") from None
        print(f"{f.title}\n\n{f.description}\n")
        for n in f.notes:
            print(f"note: {n}")
        for b in f.bits:
            print(f"  {b.table} bit {b.index} {b.name}: {'on' if b.is_set else 'off'}")
        for t in f.tables:
            print(f"  {t.cname:10} {describe(cal, t)}")
        if f.missing:
            print("  not in this tune: " + ", ".join(f.missing))
        if f.channels:
            print("  log channels: " + ", ".join(f.channels))
        return 0

    if a.cmd == "histogram":
        from .analysis import filters, histogram
        from .analysis.report import load_log
        rows = load_log(a.log)[1]
        if a.table:
            if not a.cal:
                print("--table needs --cal")
                return 2
            breaks = histogram.axis_from_table(_load_cal(a.cal), a.table)
        else:
            vals = [r[a.x] for r in rows if a.x in r]
            lo, hi = min(vals), max(vals)
            breaks = [lo + (hi - lo) * i / 11 for i in range(12)] if hi > lo else [lo]
        ybreaks = None
        if a.y:
            yv = [r[a.y] for r in rows if a.y in r]
            ybreaks = [min(yv) + (max(yv) - min(yv)) * i / 7 for i in range(8)] if yv else None
        mask = None
        if a.filter:
            times = filters.times_or_rate(rows)
            mask = filters.compile_filter(a.filter).mask(rows, times)
            if a.pad:
                mask = filters.pad(mask, times, a.pad)
            print(f"{sum(mask)} of {len(rows)} rows pass the filter")
        h = histogram.Histogram(a.x, breaks, a.y, ybreaks, a.value, a.mode, a.min_hits)
        h.fill(rows, mask)
        print(h.copy_text(True))
        return 0

    if a.cmd == "ostrich":
        from .build import checksum
        from .ostrich import LiveSync, Ostrich, OstrichError, scan_ports
        found = scan_ports() if not a.port or a.action == "find" else []
        if a.action == "find":
            for p_, v in found:
                print(f"{p_}: Ostrich {v}")
            print(f"{len(found)} Ostrich(es) found")
            return 0 if found else 1
        port = a.port or (found[0][0] if found else None)
        if not port or not a.file:
            print("need a port (none found) and a file", file=sys.stderr)
            return 2
        dev = Ostrich(port)
        try:
            print(f"Ostrich {dev.detect()} on {port}")
            if a.action == "read":
                img = dev.read_rom()
                atomic_write(a.file, img)
                print(f"saved {a.file}; checksum {'OK' if checksum.is_valid(img) else 'BAD'}")
            elif a.action == "write":
                img = Path(a.file).read_bytes()
                if not checksum.is_valid(img):
                    print("refusing: this BIN's checksum is bad (fault 53)", file=sys.stderr)
                    return 1
                dev.write_rom(img)
                print("written and verified")
            else:
                live = LiveSync(dev, _load_cal(a.file))
                if not live.firmware_ok():
                    print("the Ostrich holds no working program; write a full BIN first", file=sys.stderr)
                    return 1
                print(f"sent {live.push()} byte(s); in sync")
        except OstrichError as e:
            print(e, file=sys.stderr)
            return 1
        finally:
            dev.close()
        return 0

    if a.cmd == "frombin":
        from .cal import binimage
        try:
            cal, notes = binimage.load(a.template, a.bin)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
        for n in notes:
            print(n)
        notice = _platform_notice(cal)      # the written tune inherits the template's declaration
        if notice:
            print(notice, file=sys.stderr)
        _save(cal, a.out)
        return 0

    if a.cmd == "info":
        from .cal import meta
        cal = _load_cal(a.cal)
        print(f"model: {meta.describe_model(cal) or 'no MDLCDE table'}")
        print(f"MAP sensor: {cal.map_bar:g} bar   injectors: {cal.header.get('mpinjsize', '?')} lb/hr")
        notes = meta.revision_notes(cal)
        if notes:
            print("revision notes:\n" + notes)
        return 0

    if a.cmd in ("wgtune", "knock"):
        from .analysis.report import load_log
        cal = _load_cal(a.cal)
        if a.cmd == "wgtune":
            from .cal.boost import WastegateTune
            tool = WastegateTune(cal, a.table)
        else:
            from .cal.knock import KnockAdvisor
            tool = KnockAdvisor(cal)
        for log in a.logs:
            for r in load_log(log)[1]:
                tool.feed(r)
        if a.cmd == "wgtune":
            print(f"{tool.used} of {tool.seen} samples used; skipped: " +
                  (", ".join(f"{k} {v}" for k, v in tool.skipped.items()) or "none"))
            for p in tool.points:
                if p.samples:
                    print(f"  target {p.target_psi:5.1f} psi  {p.samples:5} samples  short by {p.error:+5.1f} psi  "
                          f"duty {p.duty:5.1f}%  change {tool.change(p):+.1f}%")
        else:
            print(f"{tool.knocks} knock sample(s) in {tool.seen}")
            for p in tool.suggestions():
                print(f"  {p.table} {p.map_psi:+5.1f} psi  {p.events} events  worst {p.worst:.1f} deg at "
                      f"{p.rpm_at_worst:.0f} rpm  advance {p.advance:.1f} -> {p.advance - p.retard:.1f}")
        if a.apply:
            n = tool.apply()
            cal.save(a.out or a.cal)
            print(f"changed {n} point(s); wrote {a.out or a.cal}")
        return 0

    if a.cmd == "dyno":
        from .analysis import dyno
        from .analysis.report import load_log
        rows = load_log(a.log)[1]
        car = dyno.Car(a.weight, a.cda)
        for i, (s0, e0) in enumerate(dyno.pulls(rows)):
            seg = rows[s0:e0]
            times = [r["t"] for r in seg] if all("t" in r for r in seg) else [k / a.rate for k in range(len(seg))]
            hp, tq = dyno.peak(dyno.run(seg, times, car))
            if hp:
                print(f"pull {i + 1}: {hp.hp:.0f} whp at {hp.rpm:.0f} rpm, {tq.tq:.0f} lb-ft at {tq.rpm:.0f} rpm")
        idc = dyno.peak_duty(rows)
        if idc:
            print(f"peak injector duty {idc[0]:.0f}% at {idc[1]:.0f} rpm")
        return 0

    if a.cmd == "history":
        from .cal import history
        cal = _load_cal(a.cal)
        if a.save is not None:
            snap = history.save(cal, a.save)
            print(f"saved {snap.path.name}" if snap else "unchanged since the last snapshot")
        snaps = history.snapshots(a.cal)
        if a.restore:
            n = history.restore(cal, snaps[a.restore - 1])
            cal.save()
            print(f"restored {snaps[a.restore - 1].label}: {n} table(s) changed")
            return 0
        for i, sn in enumerate(snaps, 1):
            print(f"{i:3}  {sn.label}")
        return 0

    if a.cmd == "emu":
        from .emu.firmware import Firmware, spark_check
        if a.cal is None:
            raise CliUsageError("usage: pentatune emu [ASM] CAL (the ASM resolves: " + RESOLUTION + ")")
        cal = _load_cal(a.cal)
        asm, _ = _resolve_asm(a, cal)
        sc = spark_check(Firmware(asm, cal), cal, full=not a.part)
        bad = sc.mismatches
        n = len(sc.rpm) * len(sc.map_psi)
        print(f"firmware SparkAdvance vs suite model: {n - len(bad)} of {n} points agree")
        for r, m, f, mdl in bad[:20]:
            print(f"  {r:5.0f} rpm {m:+5.0f} psi  firmware {f:.1f}  model {mdl:.1f}")
        return 1 if bad else 0

    if a.cmd == "gui":
        from .app.main import run, reset_layout
        if a.reset_layout:
            reset_layout()
        return run([sys.argv[0]])
    return 0


if __name__ == "__main__":
    sys.exit(main())
