"""Hardware check: walk the first connection to the ECU logger and the Ostrich one step at a time.

Each check runs a list of small steps and stops at the first failure, so a report
says exactly where things went wrong ("the ECU didn't echo 0x12" rather than
"logging didn't work"). Reports are saved as JSON plus a readable .txt to send back.

The ports are anything pyserial-like, so the simulated ECU and Ostrich run the same steps.
"""
from __future__ import annotations

import json
import platform
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import APP_NAME, __version__, appdata
from .platform import TSMEC_V19 as _PROFILE   # aliased: `import platform` above is the standard library's

# The probe address the Ostrich steps read twice: the ROM window's base on the ECU bus.
_PROBE_ADDR = _PROFILE.need_window("rom").start


@dataclass
class Step:
    name: str
    ok: bool | None = None       # None: not run (an earlier step failed)
    detail: str = ""
    hint: str = ""               # what to try when it fails
    ms: float = 0.0


@dataclass
class Report:
    kind: str                    # "logger" or "ostrich"
    port: str
    steps: list[Step] = field(default_factory=list)
    started: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return bool(self.steps) and all(s.ok for s in self.steps)

    @property
    def failed(self) -> Step | None:
        return next((s for s in self.steps if s.ok is False), None)

    def text(self) -> str:
        lines = [f"{APP_NAME} {__version__} hardware check: {self.kind} on {self.port}",
                 f"{self.started}  ·  {platform.platform()}  ·  Python {platform.python_version()}", ""]
        for s in self.steps:
            mark = {True: "PASS", False: "FAIL", None: "skip"}[s.ok]
            lines.append(f"[{mark}] {s.name}" + (f"  ({s.ms:.0f} ms)" if s.ok is not None else ""))
            if s.detail:
                lines.append(f"       {s.detail}")
            if s.ok is False and s.hint:
                lines.append(f"       Try: {s.hint}")
        lines += ["", "RESULT: " + ("all steps passed" if self.ok else
                                    f"stopped at '{self.failed.name}'" if self.failed else "not run")]
        for k, v in self.extra.items():
            lines.append(f"{k}: {v}")
        return "\n".join(lines) + "\n"


def reports_dir() -> Path:
    """Where hardware check reports (and WOT trigger pulls) go: $TSMEC_REPORTS, else the reports
    folder under the per-user Pentatune data root, with the old home folders migrated in once."""
    return appdata.reports_dir()


def save(report: Report, folder: Path | None = None) -> Path:
    """Write <kind>-check-<time>.txt and .json; returns the .txt path."""
    folder = folder or reports_dir()
    stem = f"{report.kind}-check-{datetime.now():%Y%m%d-%H%M%S}"
    (folder / f"{stem}.json").write_text(json.dumps(asdict(report), indent=2, default=str), encoding="utf-8")
    p = folder / f"{stem}.txt"
    p.write_text(report.text(), encoding="utf-8")
    return p


def _run(report: Report, plan: list[tuple[str, str, Callable[[], str]]],
         progress: Callable[[Step], None] | None = None) -> Report:
    """Run (name, hint, fn) steps in order; fn returns a detail string or raises."""
    report.steps = [Step(name, hint=hint) for name, hint, _ in plan]
    for step, (_, _, fn) in zip(report.steps, plan):
        t0 = time.perf_counter()
        try:
            step.detail = fn() or ""
            step.ok = True
        except Exception as e:      # any failure is the answer we're after
            step.ok = False
            step.detail = f"{type(e).__name__}: {e}"
        step.ms = (time.perf_counter() - t0) * 1000
        if progress:
            progress(step)
        if not step.ok:
            break
    return report


# ---------------------------------------------------------------- ECU logger
def logger_check(port, channels: list | None = None, n_rate: int = 200,
                 progress: Callable[[Step], None] | None = None, port_name: str | None = None) -> Report:
    """The hi-speed logger, step by step. `port` is a port name or an open pyserial-like object;
    `channels` (from the ASM) lets it read and sanity-check MAP, coolant and battery with the key on."""
    from .logger import protocol as P
    rep = Report("logger", port_name or (port if isinstance(port, str) else type(port).__name__))
    st: dict = {}

    def open_port():
        if isinstance(port, str):
            import serial
            st["port"] = serial.Serial(port, P.LOW_BAUD, timeout=0.5)
        else:
            st["port"] = port
        st["link"] = P.SmecLink(st["port"])
        return f"opened at {P.LOW_BAUD} baud"

    def echo():
        p = st["port"]
        p.baudrate = P.LOW_BAUD
        p.reset_input_buffer()
        p.write(bytes([P.CMD_HISPEED]))
        r = p.read(1)
        if not r:
            raise P.LinkError("nothing came back at 7812 baud")
        if r[0] != P.CMD_HISPEED:
            raise P.LinkError(f"got {r.hex()} instead of the 12 echo")
        return "ECU echoed 0x12 (DRB link alive, hi-speed mode requested)"

    def confirm():
        p, link = st["port"], st["link"]
        time.sleep(link.settle)
        p.baudrate = P.HIGH_BAUD
        p.reset_input_buffer()
        got = []
        for _ in range(3):
            try:
                b = link._xfer(P.CMD_CONFIRM)
                got.append(b)
                if b == P.CMD_CONFIRM:
                    link.fast = True
                    return f"0xF2 confirmed at {P.HIGH_BAUD} baud" + (f" after {len(got)} tries" if len(got) > 1 else "")
            except P.LinkError:
                got.append(None)
                time.sleep(link.settle)
        raise P.LinkError("no 0xF2 confirm; answers were " + ", ".join("none" if g is None else f"{g:#04x}" for g in got))

    def ram():
        link = st["link"]
        a = [link.read(x) for x in range(0x00, 0x10)]
        b = [link.read(x) for x in range(0x00, 0x10)]
        st["ram"] = a
        same = sum(x == y for x, y in zip(a, b))
        return f"RAM 00-0F: {bytes(a).hex(' ')}  ({same}/16 unchanged on a second read)"

    def values():
        if not channels:
            return "no ASM set, so no channel addresses: skipped the value check"
        link, out, warn = st["link"], [], []
        expect = {"MAP": (8, 16, "psi abs with the engine off"), "BARO": (8, 16, "psi"),
                  "BATV": (10.5, 15.5, "V"), "COOL": (-40, 260, "°F")}
        for c in channels:
            if c.name not in expect:
                continue
            raw = 0
            for a in c.addresses:
                raw = (raw << 8) | link.read(a)
            v = c.to_eng(raw)
            lo, hi, note = expect[c.name]
            out.append(f"{c.name} {v:.1f}")
            if not lo <= v <= hi:
                warn.append(f"{c.name} {v:.1f} is outside {lo}-{hi} ({note})")
        st["values"] = out
        if warn:
            raise ValueError("; ".join(warn) + ". The link works but the scaling or addresses may be wrong")
        return ", ".join(out) or "none of MAP/BARO/BATV/COOL in the channel list"

    def rate():
        link = st["link"]
        t0 = time.perf_counter()
        for i in range(n_rate):
            link.read(i % 0xF0)
        dt = time.perf_counter() - t0
        rep.extra["bytes_per_second"] = round(n_rate / dt) if dt else None
        return f"{n_rate} reads in {dt * 1000:.0f} ms = {n_rate / dt:.0f} bytes/s" if dt else "instant (simulated)"

    def leave():
        st["link"].close()
        return "sent 0xFE; the ECU is back on the normal DRB link"

    plan = [
        ("Open the port", "check the port name, that no other program (MP Scan) has it open, and the USB driver", open_port),
        ("ECU echoes 0x12 at 7812 baud", "key on, check the cable (RX/TX, ground) and that the ECU runs T-SMEC", echo),
        ("ECU confirms hi-speed mode (0xF2 at 62500)", "the adapter must handle 62500 baud; FTDI does, some CH340s don't", confirm),
        ("Read RAM", "if bytes are all 00 or FF, the baud switch is off; try again with a shorter cable", ram),
        ("Key-on values look sane", "compare with MP Scan; a wrong MAP may mean the wrong map_bar", values),
        ("Read speed", "", rate),
        ("Leave hi-speed mode", "", leave),
    ]
    _run(rep, plan, progress)
    if rep.failed and st.get("link") and st["link"].fast:
        try:
            st["link"].close()
        except Exception:       # best-effort close after a failed step; the report already holds that failure
            pass
    return rep


# ---------------------------------------------------------------- Ostrich
def ostrich_check(port, cal=None, progress: Callable[[Step], None] | None = None,
                  port_name: str | None = None) -> Report:
    """Detect, read, a harmless write-back, banks, and the ROM's checksum and reset vector.
    With `cal` (the open tune), also say whether the Ostrich's cal bytes match it."""
    from .build import checksum
    from .ostrich import Ostrich
    rep = Report("ostrich", port_name or (port if isinstance(port, str) else type(port).__name__))
    st: dict = {}

    def open_dev():
        st["dev"] = Ostrich(port)
        return "port open at 921600 baud"

    def version():
        v = st["dev"].detect()
        rep.extra["version"] = v
        return f"Ostrich {v}"

    def read_twice():
        dev = st["dev"]
        a, b = dev.read(_PROBE_ADDR, 256), dev.read(_PROBE_ADDR, 256)
        if a != b:
            raise ValueError(f"two reads of {_PROBE_ADDR:#06x} differ: noisy link or the cable is loose")
        return f"{_PROBE_ADDR:#06x}: {a[:8].hex(' ')} ... (two reads agree)"

    def write_back():
        dev = st["dev"]
        a = dev.read(0xFF00, 16)
        dev.write(0xFF00, a, verify=True)     # the same bytes back: proves writes without changing anything
        return "wrote 16 bytes back unchanged at 0xFF00 and read them back"

    def banks():
        dev = st["dev"]
        rw, emu = dev.rw_bank(), dev.emulation_bank()
        rep.extra["banks"] = f"edit {rw}, car runs {emu}"
        return f"edits go to bank {rw}; the car runs bank {emu}"

    def rom():
        img = st["dev"].read_rom()
        st["img"] = img
        ok = checksum.is_valid(img)
        rv = checksum.reset_vector(img)
        if not ok or not checksum.reset_ok(img):
            raise ValueError(f"checksum {'OK' if ok else 'BAD (fault 53)'}, reset vector {rv:#06x}"
                             f"{'' if checksum.reset_ok(img) else ' (not in ROM: will not start)'}")
        return f"32K read; checksum OK, reset vector {rv:#06x}"

    def matches():
        if cal is None:
            return "no tune open to compare with"
        from .ostrich import cal_layout
        img, diff = st["img"], 0
        for addr, d in cal_layout(cal):
            off = addr - checksum.ROM_BASE
            if img[off:off + d.size] != d.value.to_bytes(d.size, "big"):
                diff += 1
        rep.extra["cal_values_differing_from_open_tune"] = diff
        return ("its cal bytes match the open tune" if diff == 0 else
                f"{diff} cal values differ from the open tune (Ostrich > Send changes to sync)")

    plan = [
        ("Open the port", "check the port and the Ostrich's USB driver (FTDI, 921600 baud)", open_dev),
        ("Ostrich answers its version", "power: the Ostrich needs USB or the car's 5 V; try another USB port", version),
        ("Reads agree", "a loose ribbon or a long USB cable; reseat the Ostrich", read_twice),
        ("Harmless write and read-back", "write-protect switch or a damaged bank", write_back),
        ("Banks", "", banks),
        ("ROM checksum and reset vector", "write a known-good BIN before starting the car", rom),
        ("Compare with the open tune", "", matches),
    ]
    try:
        _run(rep, plan, progress)
    finally:
        if "dev" in st and isinstance(port, str):   # we opened it: close it, pass or fail
            st["dev"].close()
    return rep
