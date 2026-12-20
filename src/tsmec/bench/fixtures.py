"""Bench fixtures: what a hardware session becomes on disk, and the rules for reading it.

One fixture is one JSON file per session. It has three jobs: say what the run did
(steps, timings, firmware), hold the bytes a replay needs, and say where every byte
came from. `provenance` is not decoration:

- a synthetic fixture is authored by hand and proves nothing about a car. Its label
  must begin with "SYNTHETIC" (enforced here), so it can never be mistaken for a
  bench session.
- a capture fixture came from a hardware check report. Its captures are "raw" (bytes
  printed in the report), "derived" (bytes reconstructed from values the report
  states, such as the answers behind a RAM dump) or "synthetic" (authored, which a
  capture fixture is not allowed to mix in).

`load_fixture` is strict on purpose: a fixture that is missing a field, has an
unknown key, or carries bytes that do not decode is refused with a message naming the
problem, rather than half-read. Replay code therefore only ever sees validated data.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..platform import TSMEC_V19

_ROM = TSMEC_V19.need_window("rom")     # the ROM window a capture must sit inside (ticket 03)

SCHEMA = "tsmec.bench.fixture/1"
CAPTURE_SCHEMA = "tsmec.bench.capture/1"
IMPORTER = "tsmec.bench/1"

DEVICES = ("logger", "ostrich", "wideband", "drb", "rbcp")
PROVENANCE = ("synthetic", "capture")
CAPTURE_PROVENANCE = ("raw", "derived", "synthetic")
ENCODINGS = ("hex", "base64", "ascii", "transcript")

# device -> the capture formats replay knows how to push through a parser
FORMATS = {
    "logger": ("ram", "transcript"),
    "ostrich": ("image", "read", "transcript"),
    "wideband": ("aem", "innovate"),
    "drb": ("transcript",),
    "rbcp": ("frames",),
}

_TOP_KEYS = {"schema", "kind", "label", "provenance", "created", "started", "device", "steps",
             "captures", "redactions", "source", "notes", "identity", "extras"}
_DEVICE_KEYS = {"port", "firmware", "banks", "model"}
_STEP_KEYS = {"name", "ok", "detail", "hint", "ms"}
_CAPTURE_KEYS = {"device", "name", "format", "encoding", "provenance", "note", "bytes", "text",
                 "exchanges", "address", "reads", "expect", "layout", "chunk_size", "actuator",
                 "expect_taken"}
_SOURCE_KEYS = {"report", "format", "importer", "dropped_fields"}


class FixtureError(ValueError):
    """A fixture (or one capture) is malformed; the message says what and where."""


def _addr(value, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise FixtureError(f"{where}: address must be an int or a '0x..' string, got {value!r}")
    if isinstance(value, str):
        try:
            value = int(value, 0)
        except ValueError:
            raise FixtureError(f"{where}: {value!r} is not a number") from None
    return value


def _bytes_from(text: str, encoding: str, where: str) -> bytes:
    if not isinstance(text, str):
        raise FixtureError(f"{where}: {encoding} data must be a string")
    try:
        if encoding == "hex":
            return bytes.fromhex(text)
        if encoding == "base64":
            return base64.b64decode(text, validate=True)
        if encoding == "ascii":
            return text.encode("ascii")
    except (ValueError, UnicodeEncodeError) as e:
        raise FixtureError(f"{where}: {encoding} data does not decode ({e})") from None
    raise FixtureError(f"{where}: encoding must be one of {ENCODINGS}, got {encoding!r}")


@dataclass
class Capture:
    """One replayable blob: bytes, a transcript, an image or a frame stream."""

    device: str
    name: str
    format: str
    provenance: str
    encoding: str | None = None
    note: str = ""
    data: bytes = b""
    exchanges: list[tuple[bytes, bytes]] = field(default_factory=list)
    address: int | None = None
    reads: list[int] = field(default_factory=list)
    expect: list | None = None
    layout: dict | None = None
    chunk_size: int | None = None
    actuator: int | None = None
    expect_taken: bool | None = None

    def to_dict(self) -> dict:
        d: dict = {"device": self.device, "name": self.name, "format": self.format,
                   "provenance": self.provenance}
        if self.note:
            d["note"] = self.note
        if self.encoding:
            d["encoding"] = self.encoding
        if self.encoding == "transcript":
            d["exchanges"] = [[req.hex(" "), rsp.hex(" ")] for req, rsp in self.exchanges]
        elif self.encoding == "ascii":
            d["text"] = self.data.decode("ascii")
        elif self.encoding == "base64":
            d["bytes"] = base64.b64encode(self.data).decode("ascii")
        elif self.encoding == "hex":
            d["bytes"] = self.data.hex(" ")
        for key in ("address", "reads", "expect", "layout", "chunk_size", "actuator", "expect_taken"):
            value = getattr(self, key)
            if value is not None and value != []:
                d[key] = value
        return d

    @property
    def hex(self) -> str:
        return self.data.hex(" ")


@dataclass
class Fixture:
    kind: str
    label: str
    provenance: str
    created: str
    device: dict
    steps: list[dict]
    captures: list[Capture]
    redactions: list[dict] = field(default_factory=list)
    source: dict = field(default_factory=dict)
    notes: str = ""
    identity: dict = field(default_factory=dict)
    extras: dict = field(default_factory=dict)
    started: str | None = None
    path: Path | None = None

    @property
    def firmware(self) -> str | None:
        return self.device.get("firmware")

    @property
    def port(self) -> str | None:
        return self.device.get("port")

    @property
    def ok(self) -> bool | None:
        if not self.steps:
            return None
        return all(s["ok"] is True for s in self.steps)

    @property
    def failed(self) -> dict | None:
        return next((s for s in self.steps if s["ok"] is False), None)

    def of(self, device: str | None = None) -> list[Capture]:
        return [c for c in self.captures if device is None or c.device == device]

    def to_dict(self) -> dict:
        d = {"schema": SCHEMA, "kind": self.kind, "label": self.label,
             "provenance": self.provenance, "created": self.created,
             "device": self.device, "steps": self.steps,
             "captures": [c.to_dict() for c in self.captures]}
        if self.started:
            d["started"] = self.started
        if self.redactions:
            d["redactions"] = self.redactions
        if self.identity:
            d["identity"] = self.identity
        if self.extras:
            d["extras"] = self.extras
        if self.source:
            d["source"] = self.source
        if self.notes:
            d["notes"] = self.notes
        return d


def capture_from_dict(d: dict, fixture_provenance: str, where: str = "capture") -> Capture:
    """Validate one capture record and build a `Capture`; raises FixtureError."""
    if not isinstance(d, dict):
        raise FixtureError(f"{where}: must be an object")
    unknown = set(d) - _CAPTURE_KEYS
    if unknown:
        raise FixtureError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}")
    device = d.get("device")
    if device not in DEVICES:
        raise FixtureError(f"{where}: device must be one of {', '.join(DEVICES)}, got {device!r}")
    name = d.get("name")
    if not isinstance(name, str) or not name:
        raise FixtureError(f"{where}: name is required")
    where = f"{where} '{name}'"
    fmt = d.get("format")
    if not isinstance(fmt, str) or fmt not in FORMATS[device]:
        raise FixtureError(f"{where}: {device} format must be one of {', '.join(FORMATS[device])}, "
                           f"got {fmt!r}")
    provenance = d.get("provenance", "raw" if fixture_provenance == "capture" else "synthetic")
    if provenance not in CAPTURE_PROVENANCE:
        raise FixtureError(f"{where}: provenance must be one of {CAPTURE_PROVENANCE}")
    if fixture_provenance == "synthetic" and provenance != "synthetic":
        raise FixtureError(f"{where}: a synthetic fixture cannot hold a {provenance} capture")
    if fixture_provenance == "capture" and provenance == "synthetic":
        raise FixtureError(f"{where}: a capture fixture cannot hold synthetic bytes")

    note = d.get("note", "")
    if not isinstance(note, str):
        raise FixtureError(f"{where}: note must be a string")

    encoding = d.get("encoding")
    cap = Capture(device=device, name=name, format=fmt, provenance=provenance, note=note,
                  encoding=encoding)
    if encoding == "transcript":
        ex = d.get("exchanges")
        if not isinstance(ex, list) or not ex:
            raise FixtureError(f"{where}: a transcript needs a non-empty exchanges list")
        for i, pair in enumerate(ex):
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise FixtureError(f"{where}: exchange {i} must be [request, response]")
            cap.exchanges.append((_bytes_from(pair[0], "hex", f"{where} exchange {i} request"),
                                  _bytes_from(pair[1], "hex", f"{where} exchange {i} response")))
    elif encoding in ("hex", "base64", "ascii"):
        key = "text" if encoding == "ascii" else "bytes"
        if key not in d:
            raise FixtureError(f"{where}: {encoding} data needs '{key}'")
        cap.data = _bytes_from(d[key], encoding, where)
    else:
        raise FixtureError(f"{where}: encoding must be one of {ENCODINGS[:-1]}, got {encoding!r}")

    if "address" in d:
        cap.address = _addr(d["address"], where)
    if "reads" in d:
        reads = d["reads"]
        if not isinstance(reads, list) or not reads:
            raise FixtureError(f"{where}: reads must be a non-empty list of RAM addresses")
        cap.reads = [_addr(a, where) for a in reads]
    if "expect" in d:
        if not isinstance(d["expect"], list):
            raise FixtureError(f"{where}: expect must be a list")
        cap.expect = d["expect"]
    if "layout" in d:
        if not isinstance(d["layout"], dict):
            raise FixtureError(f"{where}: layout must be an object")
        cap.layout = d["layout"]
    if "chunk_size" in d:
        if not isinstance(d["chunk_size"], int) or isinstance(d["chunk_size"], bool) or d["chunk_size"] < 1:
            raise FixtureError(f"{where}: chunk_size must be a positive integer")
        cap.chunk_size = d["chunk_size"]
    if "actuator" in d:
        sub = _addr(d["actuator"], where)
        if not 0 <= sub <= 0xFF:
            raise FixtureError(f"{where}: actuator sub-test must be 0-255")
        cap.actuator = sub
    if "expect_taken" in d:
        if not isinstance(d["expect_taken"], bool):
            raise FixtureError(f"{where}: expect_taken must be true or false")
        cap.expect_taken = d["expect_taken"]

    # ----- per device/format rules -----
    if device == "logger" and fmt == "ram":
        if cap.address is None:
            raise FixtureError(f"{where}: a RAM capture needs the address of its first byte")
        if not 1 <= len(cap.data) <= 0x100:
            raise FixtureError(f"{where}: a RAM capture holds 1 to 256 bytes")
        if not 0 <= cap.address <= 0xFF or cap.address + len(cap.data) > 0x100:
            raise FixtureError(f"{where}: RAM capture at {cap.address:#04x} runs past 0xFF")
    if device == "logger" and fmt == "transcript":
        if not cap.reads:
            raise FixtureError(f"{where}: a logger transcript needs 'reads' so replay knows which "
                               f"addresses to request")
        if any(not 0 <= a <= 0xFF for a in cap.reads):
            raise FixtureError(f"{where}: logger reads must be RAM addresses (0-255)")
        if any(a in (0xF2, 0xFE) for a in cap.reads):
            raise FixtureError(f"{where}: RAM 0xF2 and 0xFE cannot be read in hi-speed mode "
                               f"(the protocol uses them as commands)")
    if device == "ostrich" and fmt == "image":
        if len(cap.data) != _ROM.size:
            raise FixtureError(f"{where}: a ROM image is 32768 bytes, got {len(cap.data)}")
    if device == "ostrich" and fmt == "read":
        if cap.address is None:
            raise FixtureError(f"{where}: an Ostrich read capture needs an address")
        if not cap.data:
            raise FixtureError(f"{where}: an Ostrich read capture needs bytes")
        if not _ROM.start <= cap.address or cap.address + len(cap.data) > _ROM.end:
            raise FixtureError(f"{where}: read at {cap.address:#06x} is outside the 32K ROM")
    if device == "wideband":
        if cap.encoding not in ("ascii", "hex"):
            raise FixtureError(f"{where}: a wideband capture is ascii or hex bytes")
        if cap.expect is not None and any(isinstance(v, bool) or not isinstance(v, (int, float))
                                          for v in cap.expect):
            raise FixtureError(f"{where}: expect must hold numbers (AFR values)")
    if device == "rbcp":
        if cap.encoding != "hex":
            raise FixtureError(f"{where}: an RBCP capture holds hex bytes")
        if not cap.layout:
            raise FixtureError(f"{where}: an RBCP capture needs the layout it was logged with")
        if not isinstance(cap.expect, list) or not all(isinstance(v, dict) for v in cap.expect):
            raise FixtureError(f"{where}: an RBCP capture needs expect as a list of value objects")
    if device == "drb":
        if cap.encoding != "transcript":
            raise FixtureError(f"{where}: a DRB capture is a transcript")
    return cap


def validate(d: dict, path: Path | None = None) -> Fixture:
    """Check a whole fixture object; returns a `Fixture`. Raises FixtureError."""
    where = str(path) if path else "fixture"
    if not isinstance(d, dict):
        raise FixtureError(f"{where}: top level must be an object")
    unknown = set(d) - _TOP_KEYS
    if unknown:
        raise FixtureError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}")
    if d.get("schema") != SCHEMA:
        raise FixtureError(f"{where}: schema must be {SCHEMA!r}, got {d.get('schema')!r}")
    kind = d.get("kind")
    if kind not in DEVICES:
        raise FixtureError(f"{where}: kind must be one of {', '.join(DEVICES)}, got {kind!r}")
    provenance = d.get("provenance")
    if provenance not in PROVENANCE:
        raise FixtureError(f"{where}: provenance must be {PROVENANCE}")
    label = d.get("label")
    if not isinstance(label, str) or not label.strip():
        raise FixtureError(f"{where}: label is required")
    if provenance == "synthetic" and not label.strip().upper().startswith("SYNTHETIC"):
        raise FixtureError(f"{where}: a synthetic fixture's label must start with 'SYNTHETIC'")
    if not isinstance(d.get("created"), str) or not d["created"]:
        raise FixtureError(f"{where}: created is required (ISO timestamp)")
    if "started" in d and not isinstance(d["started"], str):
        raise FixtureError(f"{where}: started must be a string")

    device = d.get("device", {})
    if not isinstance(device, dict):
        raise FixtureError(f"{where}: device must be an object")
    unknown = set(device) - _DEVICE_KEYS
    if unknown:
        raise FixtureError(f"{where}: unknown device key(s) {', '.join(sorted(unknown))}")
    if device.get("port") is not None and not isinstance(device["port"], str):
        raise FixtureError(f"{where}: device.port must be a string")
    if device.get("firmware") is not None and not isinstance(device["firmware"], str):
        raise FixtureError(f"{where}: device.firmware must be a string")
    banks = device.get("banks")
    if banks is not None and (not isinstance(banks, dict) or set(banks) - {"edit", "car_runs"}):
        raise FixtureError(f"{where}: device.banks must be {{edit, car_runs}} or null")

    steps = d.get("steps")
    if not isinstance(steps, list):
        raise FixtureError(f"{where}: steps must be a list")
    clean_steps = []
    for i, s in enumerate(steps):
        sw = f"{where}: step {i}"
        if not isinstance(s, dict):
            raise FixtureError(f"{sw} must be an object")
        unknown = set(s) - _STEP_KEYS
        if unknown:
            raise FixtureError(f"{sw}: unknown key(s) {', '.join(sorted(unknown))}")
        if not isinstance(s.get("name"), str) or not s["name"]:
            raise FixtureError(f"{sw}: name is required")
        if "ok" not in s or s["ok"] not in (True, False, None):
            raise FixtureError(f"{sw} '{s['name']}': ok must be true, false or null")
        ms = s.get("ms", 0)
        if isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms < 0:
            raise FixtureError(f"{sw}: ms must be a number")
        for key in ("detail", "hint"):
            if not isinstance(s.get(key, ""), str):
                raise FixtureError(f"{sw}: {key} must be a string")
        clean_steps.append({"name": s["name"], "ok": s["ok"], "detail": s.get("detail", ""),
                            "hint": s.get("hint", ""), "ms": ms})

    captures = d.get("captures")
    if not isinstance(captures, list):
        raise FixtureError(f"{where}: captures must be a list")
    clean_caps = [capture_from_dict(c, provenance, f"{where}: capture {i}")
                  for i, c in enumerate(captures)]
    if kind not in {c.device for c in clean_caps} and clean_caps:
        raise FixtureError(f"{where}: kind is {kind} but no capture is for a {kind}")

    redactions = d.get("redactions", [])
    if not isinstance(redactions, list) or not all(
            isinstance(r, dict) and set(r) == {"kind", "count"} and isinstance(r["count"], int)
            for r in redactions):
        raise FixtureError(f"{where}: redactions must be a list of {{kind, count}}")
    source = d.get("source", {})
    if not isinstance(source, dict):
        raise FixtureError(f"{where}: source must be an object")
    unknown = set(source) - _SOURCE_KEYS
    if unknown:
        raise FixtureError(f"{where}: unknown source key(s) {', '.join(sorted(unknown))}")
    notes = d.get("notes", "")
    if not isinstance(notes, str):
        raise FixtureError(f"{where}: notes must be a string")
    identity = d.get("identity", {})
    if not isinstance(identity, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                                             for k, v in identity.items()):
        raise FixtureError(f"{where}: identity must be an object of strings")
    extras = d.get("extras", {})
    if not isinstance(extras, dict) or any(
            not isinstance(k, str) or isinstance(v, (dict, list))
            for k, v in extras.items()):
        raise FixtureError(f"{where}: extras must be an object of plain values")

    return Fixture(kind=kind, label=label, provenance=provenance,
                   created=d["created"], device=device, steps=clean_steps,
                   captures=clean_caps, redactions=redactions, source=source,
                   notes=notes, identity=identity, extras=extras,
                   started=d.get("started"), path=path)


def load_fixture(path: str | Path) -> Fixture:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        raise FixtureError(f"{p}: cannot read ({e})") from None
    try:
        d = json.loads(text)
    except json.JSONDecodeError as e:
        raise FixtureError(f"{p}: not JSON ({e})") from None
    return validate(d, p)


def load_dir(folder: str | Path) -> list[Fixture]:
    """Every `*.json` fixture in `folder`, sorted by name."""
    return [load_fixture(p) for p in sorted(Path(folder).glob("*.json"))]


def write_fixture(d: dict, path: str | Path) -> Path:
    """Validate then write atomically, so a bad fixture never lands half-written."""
    validate(d, Path(path))
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return p


def stamp() -> str:
    return datetime.now().isoformat(timespec="seconds")
