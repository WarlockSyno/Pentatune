"""Turn a hardware check report into a bench fixture.

Input is what `tsmec.hwcheck` saves: `<kind>-check-<stamp>.json` (authoritative) or the
readable `.txt` it writes beside it. A report is refused, never half-imported: a
missing header, a step line that does not parse, a RESULT line that disagrees with the
steps, or bytes that do not decode all raise `ReportFormatError` before anything is
written.

What survives: per-step outcome, detail, hint and time; the port name; the Ostrich
version and banks; a 16-byte RAM dump if the logger check got that far; a 32K ROM image
when one sits beside the report; and any capture records the report itself declares
(`"captures"`, a list in the fixture capture shape). What does not: anything the
whitelist below does not name, and anything `redact` can identify as the car or owner.
Part numbers are copied only from keys the report already labelled as calibration
identity.

A second input shape, a bench capture file (`tsmec.bench.capture/1`), is accepted for
devices hwcheck does not cover (wideband, DRB, RBCP) and for real byte captures later.
It has the same steps and captures, so it lands in the same fixture shape.

Nothing here talks to hardware. Importing a report cannot change the car.
"""
from __future__ import annotations

import base64
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import NoReturn

from . import fixtures
from . import redact
from ..platform import TSMEC_V19

_ROM = TSMEC_V19.need_window("rom")     # an Ostrich capture addresses the ROM window (ticket 03)

# Raw keys hwcheck writes into Report.extra that are safe and useful to keep. Anything
# else is dropped by name (never by value): a future report field cannot leak into a
# fixture just because it was added.
EXTRA_KEYS = ("bytes_per_second", "cal_values_differing_from_open_tune")
# Only these keys mean "this is the calibration's identity", so only these part numbers
# and IDs are copied. A part number sitting in free text is not copied.
IDENTITY_KEYS = ("cal_id", "calibration_id", "cal_part_number", "part_number")
TEXT_SUFFIXES = (".txt", ".log", ".md")

_HEADER = re.compile(r"^(?P<app>\S.*?) (?P<version>\d[\w.+-]*) hardware check: "
                     r"(?P<kind>logger|ostrich) on (?P<port>.+)$")
_STARTED = re.compile(r"^(?P<started>\d{4}-\d\d-\d\dT[\d:.+-]+)")
_STEP = re.compile(r"^\[(?P<mark>PASS|FAIL|skip)\] (?P<body>.*)$")
_MS = re.compile(r"  \((?P<ms>\d+) ms\)$")
_DETAIL = re.compile(r"^ {7}(?P<text>.*)$")
_RESULT = re.compile(r"^RESULT: (?P<result>.+)$")
_EXTRA = re.compile(r"^(?P<key>[A-Za-z_][\w ]*): (?P<value>.*)$")
_RAM = re.compile(r"RAM (?P<lo>[0-9A-Fa-f]{2})-(?P<hi>[0-9A-Fa-f]{2}):\s*"
                  r"(?P<bytes>(?:[0-9A-Fa-f]{2}\s+)*[0-9A-Fa-f]{2})")
_OSTRICH_READ = re.compile(r"0x(?P<addr>[0-9A-Fa-f]{4}):\s*"
                           r"(?P<bytes>(?:[0-9A-Fa-f]{2}\s+)*[0-9A-Fa-f]{2})")
_BANKS = re.compile(r"edit\s+(?P<edit>\d+).*?car runs\s+(?P<car>\d+)", re.I)
_OSTRICH_VERSION = re.compile(r"\bOstrich\s+(?P<v>\d+\.\d{2})\b")
_REPORT_NAME = re.compile(r"^(?:logger|ostrich)-check-[\w.-]+\.(?:json|txt)$", re.I)


class ReportFormatError(ValueError):
    """The input is not a report this importer can read, or it is internally inconsistent."""


def _refuse(where: str, why: str) -> NoReturn:
    raise ReportFormatError(f"{where}: {why}")


def _number(value: str):
    try:
        return int(value)
    except ValueError:
        pass
    try:
        f = float(value)
    except ValueError:
        return value
    return f if math.isfinite(f) else value


def parse_text(text: str, where: str = "report") -> dict:
    """Parse the `.txt` hwcheck writes into the same shape as its JSON."""
    lines = text.splitlines()
    if not lines:
        _refuse(where, "the file is empty")
    head = _HEADER.match(lines[0].strip())
    if not head:
        _refuse(where, "the first line is not a Pentatune hardware check header "
                       "(expected '<app> <version> hardware check: logger|ostrich on <port>')")
    body = [ln for ln in lines[1:] if ln.strip()]
    if not body:
        _refuse(where, "the report has a header but no platform line or steps")
    started = _STARTED.match(body[0].strip())
    if not started:
        _refuse(where, "the second non-blank line does not start with the timestamp hwcheck writes")

    steps: list[dict] = []
    extra: dict = {}
    current: dict | None = None
    result: str | None = None
    for raw in body[1:]:
        line = raw.rstrip()
        if result is not None:
            m = _EXTRA.match(line.strip())
            if not m:
                _refuse(where, f"line after RESULT does not parse as 'key: value': {line!r}")
            extra[m["key"].strip()] = _number(m["value"].strip())
            continue
        m = _STEP.match(line)
        if m:
            mark, name = m["mark"], m["body"]
            ms = 0.0
            if mm := _MS.search(name):
                ms, name = float(mm["ms"]), name[:mm.start()]
            if not name.strip():
                _refuse(where, "a step line has no name")
            current = {"name": name.strip(), "ok": {"PASS": True, "FAIL": False, "skip": None}[mark],
                       "detail": "", "hint": "", "ms": ms}
            steps.append(current)
            continue
        m = _DETAIL.match(line)
        if m:
            if current is None:
                _refuse(where, f"detail line before the first step: {line.strip()!r}")
            text_ = m["text"]
            if text_.startswith("Try: ") and current["ok"] is False:
                current["hint"] = text_[5:]
            else:
                current["detail"] = (current["detail"] + "\n" + text_) if current["detail"] else text_
            continue
        m = _RESULT.match(line.strip())
        if m:
            result = m["result"]
            continue
        _refuse(where, f"unrecognised line: {line!r}")

    if not steps:
        _refuse(where, "no steps found")
    if result is None:
        _refuse(where, "no RESULT line; the report is truncated")
    _check_result(where, steps, result)

    return {"kind": head["kind"], "port": head["port"].strip(),
            "started": started["started"], "steps": steps, "extra": extra}


def _check_result(where: str, steps: list[dict], result: str) -> None:
    failed = [s for s in steps if s["ok"] is False]
    if result == "all steps passed":
        if failed or any(s["ok"] is not True for s in steps):
            _refuse(where, "RESULT says all steps passed but a step did not")
        return
    m = re.fullmatch(r"stopped at '(.+)'", result)
    if m:
        if len(failed) != 1 or failed[0]["name"] != m[1]:
            _refuse(where, f"RESULT names {m[1]!r} but the step marked FAIL is "
                           + (repr(failed[0]["name"]) if failed else "missing"))
        return
    if result == "not run":
        if any(s["ok"] is not None for s in steps):
            _refuse(where, "RESULT says not run but a step has an outcome")
        return
    _refuse(where, f"unknown RESULT line: {result!r}")


def parse_json(doc, where: str = "report") -> dict:
    """Check the hwcheck JSON shape and return the shared report shape."""
    if not isinstance(doc, dict):
        _refuse(where, "top level must be an object")
    kind = doc.get("kind")
    if kind not in ("logger", "ostrich"):
        _refuse(where, f"kind must be 'logger' or 'ostrich', got {kind!r}")
    port = doc.get("port")
    if not isinstance(port, str) or not port:
        _refuse(where, "port is required")
    started = doc.get("started")
    if not isinstance(started, str) or not started:
        _refuse(where, "started is required")
    raw_steps = doc.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        _refuse(where, "steps must be a non-empty list")
    steps = []
    for i, s in enumerate(raw_steps):
        if not isinstance(s, dict):
            _refuse(where, f"step {i} must be an object")
        name = s.get("name")
        if not isinstance(name, str) or not name:
            _refuse(where, f"step {i} has no name")
        if "ok" not in s or s["ok"] not in (True, False, None):
            _refuse(where, f"step {i} '{name}': ok must be true, false or null")
        ms = s.get("ms", 0)
        if isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms < 0:
            _refuse(where, f"step {i} '{name}': ms must be a number")
        for key in ("detail", "hint"):
            if not isinstance(s.get(key, ""), str):
                _refuse(where, f"step {i} '{name}': {key} must be a string")
        steps.append({"name": name, "ok": s["ok"], "detail": s.get("detail", ""),
                      "hint": s.get("hint", ""), "ms": ms})
    extra = doc.get("extra", {})
    if not isinstance(extra, dict):
        _refuse(where, "extra must be an object")
    if any(s["ok"] is False for s in steps):
        failed = [s for s in steps if s["ok"] is False]
        if len(failed) > 1:
            _refuse(where, "more than one step is marked FAIL; hwcheck stops at the first")
    return {"kind": kind, "port": port, "started": started, "steps": steps, "extra": extra,
            "declared": doc.get("captures")}


def read_report(path: str | Path) -> dict:
    """Read a hwcheck `.json` or `.txt`, or a bench capture JSON, into a report dict."""
    p = Path(path)
    if not p.is_file():
        _refuse(str(p), "no such file")
    suffix = p.suffix.lower()
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        _refuse(str(p), f"cannot read as UTF-8 text ({e})")
    if suffix == ".json" or text.lstrip().startswith("{"):
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as e:
            _refuse(str(p), f"not JSON ({e})")
        if isinstance(doc, dict) and doc.get("schema") == fixtures.CAPTURE_SCHEMA:
            return doc
        rep = parse_json(doc, str(p))
        rep["format"] = "json"
        rep["declared"] = doc.get("captures")
        return rep
    if suffix in TEXT_SUFFIXES or suffix == "":
        rep = parse_text(text, str(p))
        rep["format"] = "txt"
        rep["declared"] = None
        return rep
    _refuse(str(p), f"unknown report type {suffix!r}; expected .json, .txt or .log")


def _steps_from_capture_doc(doc: dict, where: str) -> list[dict]:
    raw = doc.get("steps", [])
    if not isinstance(raw, list):
        _refuse(where, "steps must be a list")
    out = []
    for i, s in enumerate(raw):
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or not s["name"]:
            _refuse(where, f"step {i} needs a name")
        if s.get("ok", None) not in (True, False, None):
            _refuse(where, f"step {i}: ok must be true, false or null")
        ms = s.get("ms", 0)
        if isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms < 0:
            _refuse(where, f"step {i}: ms must be a number")
        out.append({"name": s["name"], "ok": s.get("ok"), "detail": str(s.get("detail", "")),
                    "hint": str(s.get("hint", "")), "ms": ms})
    return out


def _ram_capture(steps: list[dict]) -> dict | None:
    for s in steps:
        if s["name"] != "Read RAM" or s["ok"] is not True:
            continue
        m = _RAM.search(s["detail"])
        if not m:
            continue
        data = bytes.fromhex(m["bytes"].replace(" ", ""))
        lo, hi = int(m["lo"], 16), int(m["hi"], 16)
        if len(data) != hi - lo + 1:
            continue
        return {"device": "logger", "name": f"ram_{lo:02x}_{hi:02x}", "format": "ram",
                "encoding": "hex", "provenance": "raw", "address": lo,
                "bytes": data.hex(" "),
                "note": "RAM bytes as printed by the logger check; replay synthesizes the "
                        "handshake and requests only these addresses"}
    return None


def _ostrich_read(steps: list[dict]) -> dict | None:
    """The first eight bytes the check prints for 0x8000, when the step passed."""
    for s in steps:
        if s["name"] != "Reads agree" or s["ok"] is not True:
            continue
        m = _OSTRICH_READ.search(s["detail"])
        if not m:
            continue
        addr = int(m["addr"], 16)
        data = bytes.fromhex(m["bytes"].replace(" ", ""))
        if not _ROM.start <= addr or addr + len(data) > _ROM.end:
            continue
        return {"device": "ostrich", "name": f"read_{addr:04x}", "format": "read",
                "encoding": "hex", "provenance": "raw", "address": f"0x{addr:04x}",
                "bytes": data.hex(" "),
                "note": "the bytes the check printed for this address; replay needs a full "
                        "image capture for the Ostrich driver"}
    return None


def _firmware(steps: list[dict], extra: dict) -> str | None:
    v = extra.get("version")
    if isinstance(v, str) and v.strip():
        v = v.strip()
        return v[8:].strip() if v.lower().startswith("ostrich ") else v
    for s in steps:
        if m := _OSTRICH_VERSION.search(s["detail"]):
            return m["v"]
    return None


def _banks(extra: dict) -> dict | None:
    v = extra.get("banks")
    if not isinstance(v, str):
        return None
    m = _BANKS.search(v)
    if not m:
        return None
    return {"edit": int(m["edit"]), "car_runs": int(m["car"])}


def _rom_beside(p: Path) -> Path | None:
    for name in (p.with_suffix(".rom.bin"), p.with_suffix(".bin")):
        if name.is_file():
            return name
    return None


def fixture_from_report(path: str | Path, rom: str | Path | None = None,
                        wideband: str | Path | None = None, wideband_kind: str = "aem",
                        wideband_expect: list[float] | None = None) -> dict:
    """Build (but do not write) a validated fixture dict from one report."""
    p = Path(path)
    rep = read_report(p)
    where = str(p)
    doc = rep
    is_capture = doc.get("schema") == fixtures.CAPTURE_SCHEMA

    if is_capture:
        kind = doc.get("kind")
        if kind not in fixtures.DEVICES:
            _refuse(where, f"capture kind must be one of {', '.join(fixtures.DEVICES)}")
        steps = _steps_from_capture_doc(doc, where)
        provenance = doc.get("provenance", "capture")
        if provenance not in fixtures.PROVENANCE:
            _refuse(where, f"provenance must be {fixtures.PROVENANCE}")
        label = doc.get("label") or f"{kind} bench capture"
        declared_device = doc.get("device") if isinstance(doc.get("device"), dict) else {}
        port = doc.get("port") or declared_device.get("port")
        started = doc.get("started")
        extra = {}
        declared = doc.get("captures")
    else:
        kind, steps, port, started = rep["kind"], rep["steps"], rep["port"], rep["started"]
        provenance = "capture"
        label = f"{kind} check on {port}"
        extra = rep["extra"]
        declared = rep.get("declared")
        declared_device = {}

    # Redact before anything is copied out of the report. Counts only; values never
    # reach the fixture.
    counts = Counter()
    steps = redact.redact_obj(steps, counts)
    for s in steps:
        if s["ok"] is not False:
            s["hint"] = ""          # hwcheck only prints the hint when a step fails
    extra = redact.redact_obj(extra, counts)
    port = redact.redact_text(port, counts) if isinstance(port, str) else port
    label = redact.redact_text(label, counts)
    started = redact.redact_text(started, counts) if isinstance(started, str) else started

    captures: list[dict] = []
    if declared is not None:
        if not isinstance(declared, list):
            _refuse(where, "captures must be a list")
        for i, c in enumerate(declared):
            try:
                fixtures.capture_from_dict(c, provenance, f"{where}: capture {i}")
            except fixtures.FixtureError as e:
                _refuse(where, str(e))
            captures.append(redact.redact_obj(c, counts))

    if kind == "logger":
        if ram := _ram_capture(steps):
            captures.insert(0, ram)

    if kind == "ostrich":
        if read := _ostrich_read(steps):
            captures.insert(0, read)
        img_path = Path(rom) if rom else _rom_beside(p)
        if img_path is not None:
            if not img_path.is_file():
                _refuse(str(img_path), "ROM image not found")
            img = img_path.read_bytes()
            if len(img) != _ROM.size:
                _refuse(str(img_path), f"a ROM image is 32768 bytes, got {len(img)}")
            captures.insert(0, {"device": "ostrich", "name": "rom_image", "format": "image",
                                "encoding": "base64", "provenance": "raw",
                                "bytes": base64.b64encode(img).decode("ascii"),
                                "note": "32K ROM read at the bench, from "
                                        + redact.redact_text(img_path.name, counts)})

    if wideband is not None:
        if wideband_kind not in ("aem", "innovate"):
            _refuse(where, f"wideband kind must be 'aem' or 'innovate', got {wideband_kind!r}")
        wb = Path(wideband)
        if not wb.is_file():
            _refuse(str(wb), "wideband capture not found")
        data = wb.read_bytes()
        if not data:
            _refuse(str(wb), "wideband capture is empty")
        cap = {"device": "wideband", "name": f"{wideband_kind}_capture", "format": wideband_kind,
               "encoding": "hex", "provenance": "raw", "bytes": data.hex(" "),
               "note": "raw serial bytes from " + redact.redact_text(wb.name, counts)
                       + f", {wideband_kind} at "
                       f"{9600 if wideband_kind == 'aem' else 19200} baud"}
        if wideband_expect:
            cap["expect"] = [float(v) for v in wideband_expect]
        captures.append(cap)

    kept, dropped, identity = {}, [], {}
    for key, value in extra.items():
        if key in IDENTITY_KEYS:
            identity[key] = str(value)
        elif key in EXTRA_KEYS:
            kept[key] = value
        elif key in ("version", "banks"):
            pass                       # folded into device below
        else:
            dropped.append(key)

    device: dict = {"port": port}
    fw = declared_device.get("firmware") or _firmware(steps, extra)
    if fw:
        device["firmware"] = redact.redact_text(str(fw), counts)
    banks = declared_device.get("banks") if isinstance(declared_device.get("banks"), dict) else None
    banks = banks or _banks(extra)
    if banks:
        device["banks"] = banks

    source = {"report": redact.redact_text(p.name, counts),
              "format": "capture" if is_capture else doc.get("format", "json"),
              "importer": fixtures.IMPORTER, "dropped_fields": sorted(dropped)}
    out = {
        "schema": fixtures.SCHEMA,
        "kind": kind,
        "label": label,
        "provenance": provenance,
        "created": fixtures.stamp(),
        "device": device,
        "steps": steps,
        "captures": captures,
        "redactions": redact.summary(counts),
        "source": source,
        "notes": "Imported from a report; nothing was re-run and no hardware was touched. "
                 "Step names, details and hints are the report's own words.",
    }
    if started:
        out["started"] = started
    if kept:
        out["extras"] = dict(sorted(kept.items()))
    if identity:
        out["identity"] = dict(sorted(identity.items()))
    try:
        fixtures.validate(out, p)
    except fixtures.FixtureError as e:
        raise ReportFormatError(str(e)) from None
    return out


def import_report(path: str | Path, out: str | Path | None = None, **kwargs) -> Path:
    """Import one report and write `<stem>.fixture.json`; returns the fixture path."""
    p = Path(path)
    d = fixture_from_report(p, **kwargs)
    folder = Path(out) if out else p.parent / "fixtures"
    return fixtures.write_fixture(d, folder / f"{p.stem}.fixture.json")


def session_reports(folder: str | Path) -> list[Path]:
    """The hwcheck reports in a reports folder, one per session.

    Only `<logger|ostrich>-check-<stamp>.json|.txt` are returned, so a reports folder
    that also holds crash reports or event logs imports cleanly. When a `.json` and its
    `.txt` are both there, the `.json` wins; they import to the same fixture.
    """
    out: dict[str, Path] = {}
    for p in sorted(Path(folder).iterdir()):
        if not p.is_file() or p.name.endswith(".fixture.json") or not _REPORT_NAME.match(p.name):
            continue
        stem = p.with_suffix("").name
        if stem not in out or p.suffix.lower() == ".json":
            out[stem] = p
    return [out[k] for k in sorted(out)]


def import_folder(folder: str | Path, out: str | Path | None = None, **kwargs) -> list[Path]:
    """Every hardware check report in `folder`, imported in name order."""
    return [import_report(p, out, **kwargs) for p in session_reports(folder)]
