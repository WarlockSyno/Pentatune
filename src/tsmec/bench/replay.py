"""Replay imported bytes through the real parsers, with no hardware attached.

Three ports stand in for the car:

- `ReplayPort` plays a recorded request/response transcript and raises the moment the
  driver sends something the recording does not contain. A parser that starts asking a
  different question, retrying differently or reading a different address fails here
  instead of quietly passing.
- `RecordedRamPort` behaves like the ECU's hi-speed link but can only answer for RAM
  bytes that were actually captured. Reading past the capture is an error, not a zero.
- `SimulatedOstrich` is the Ostrich's own protocol model from `tsmec.ostrich`; a
  recorded 32K image is loaded into it and read back through `Ostrich`.

`replay_fixture` dispatches on the fixture's kind and returns what was decoded. Every
mismatch raises `ReplayError` with both values, so a regression reads as "expected
14.7, got 15.0" rather than a bare assert.

No code here opens a serial port, even if one exists. Tests are safe to run on a
machine with the car plugged in.
"""
from __future__ import annotations

import json
from collections import deque

from ..build import checksum
from ..logger import drb, rbcp
from ..logger.protocol import (CMD_CONFIRM, CMD_EXIT, CMD_HISPEED, HIGH_BAUD, LOW_BAUD,
                               SmecLink)
from ..logger.wideband import AemParser, InnovateParser
from ..ostrich import Ostrich, ROM_SIZE, SimulatedOstrich
from ..platform import TSMEC_V19
from .fixtures import Fixture, FixtureError

_ROM_BASE = TSMEC_V19.need_window("rom").start   # a capture without an address sits at image offset 0 (ticket 03)

TOL = 1e-6


class ReplayError(ValueError):
    """The recording and the parser disagree; the message names both sides."""


def _eq(got, want, what: str) -> None:
    if isinstance(want, float) and isinstance(got, (int, float)):
        if abs(got - want) <= TOL:
            return
    elif got == want:
        return
    raise ReplayError(f"{what}: expected {want!r}, got {got!r}")


class ReplayPort:
    """A pyserial-like port that answers only the recorded exchanges, in order."""

    def __init__(self, exchanges: list[tuple[bytes, bytes]]):
        self._queue = deque(exchanges)
        self._current = b""
        self.baudrate: int | None = None
        self.log: list[tuple[int | None, bytes, bytes]] = []

    def write(self, data) -> int:
        req = bytes(data)
        if not self._queue:
            raise ReplayError(f"request {req.hex(' ')!r} arrived after the recording ended")
        want, response = self._queue[0]
        if req != want:
            raise ReplayError(f"request {req.hex(' ')!r} does not match the recording's next "
                              f"request {want.hex(' ')!r}")
        self._queue.popleft()
        self._current = response
        self.log.append((self.baudrate, req, response))
        return len(req)

    def read(self, n: int = 1) -> bytes:
        out, self._current = self._current[:n], self._current[n:]
        return out

    def reset_input_buffer(self) -> None:
        self._current = b""

    def close(self) -> None:
        pass

    def assert_done(self) -> None:
        left = len(self._queue)
        if left or self._current:
            raise ReplayError(f"the driver stopped before the recording did: {left} exchange(s) "
                              f"and {len(self._current)} byte(s) left")


class RecordedRamPort:
    """The ECU's hi-speed link, able to answer only for captured RAM addresses."""

    def __init__(self, address: int, data: bytes):
        self.ram = {address + i: b for i, b in enumerate(data)}
        self.baudrate = LOW_BAUD
        self.fast = False
        self.reads: list[int] = []
        self._out = bytearray()

    def reset_input_buffer(self) -> None:
        self._out.clear()

    def write(self, data) -> int:
        req = bytes(data)
        if len(req) != 1:
            raise ReplayError(f"the link sent {len(req)} bytes at once; the SMEC link sends one")
        b = req[0]
        if not self.fast:
            _eq(self.baudrate, LOW_BAUD, "hi-speed request baud")
            if b == CMD_HISPEED:
                self.fast = True
            self._out.append(b)          # the ECU echoes every byte at the low rate
            return 1
        _eq(self.baudrate, HIGH_BAUD, "read request baud")
        if b == CMD_CONFIRM:
            self._out.append(CMD_CONFIRM)
            return 1
        if b == CMD_EXIT:
            self._out.append(self.ram.get(CMD_EXIT, CMD_EXIT))
            self.fast = False
            return 1
        if b not in self.ram:
            raise ReplayError(f"the driver read RAM {b:#04x}, which the capture does not hold "
                              f"({len(self.ram)} byte(s) from {min(self.ram):#04x})")
        self._out.append(self.ram[b])
        self.reads.append(b)
        return 1

    def read(self, n: int = 1) -> bytes:
        out, self._out = bytes(self._out[:n]), self._out[n:]
        return out

    def close(self) -> None:
        pass


def replay_logger(fx: Fixture) -> dict:
    """Push each logger capture through `SmecLink`, including the hi-speed handshake."""
    caps = fx.of("logger")
    if not caps:
        raise FixtureError(f"{fx.label}: no logger captures to replay")
    out: dict = {"reads": {}, "captures": []}
    for cap in caps:
        if cap.format == "ram":
            port = RecordedRamPort(cap.address, cap.data)
            link = SmecLink(port, settle=0)
            link.connect()
            values = {a: link.read(a) for a in sorted(port.ram)}
            link.close()
            _eq(len(port.reads), len(port.ram), f"{cap.name}: addresses read")
            _eq(sorted(port.reads), sorted(port.ram), f"{cap.name}: addresses read")
            for a, b in port.ram.items():
                _eq(values[a], b, f"{cap.name}: RAM {a:#04x}")
            out["reads"].update(values)
            out["captures"].append(cap.name)
        elif cap.format == "transcript":
            # What each recorded read should decode to: walk the transcript in the same
            # order as `reads`, skipping the handshake exchanges.
            expected: list[int] = []
            for req, rsp in cap.exchanges:
                if len(expected) < len(cap.reads) and req == bytes([cap.reads[len(expected)]]):
                    if len(rsp) != 1:
                        raise ReplayError(f"{cap.name}: the answer to RAM "
                                          f"{cap.reads[len(expected)]:#04x} is {len(rsp)} bytes, "
                                          f"not one")
                    expected.append(rsp[0])
            if len(expected) != len(cap.reads):
                raise ReplayError(f"{cap.name}: the recording holds {len(expected)} of the "
                                  f"{len(cap.reads)} reads it lists")
            port = ReplayPort(cap.exchanges)
            link = SmecLink(port, settle=0)
            link.connect()
            values = {}
            for a in cap.reads:
                values[a] = link.read(a)
            link.close()
            port.assert_done()
            for a, want in zip(cap.reads, expected):
                _eq(values[a], want, f"{cap.name}: RAM {a:#04x}")
            out["reads"].update(values)
            out["captures"].append(cap.name)
        else:
            raise FixtureError(f"{cap.name}: {cap.format!r} is not a logger capture")
    return out


def replay_ostrich(fx: Fixture) -> dict:
    """Load a recorded image into `SimulatedOstrich` and read it back through `Ostrich`,
    or replay a recorded retry-ladder transcript through the real driver."""
    caps = fx.of("ostrich")
    if not caps:
        raise FixtureError(f"{fx.label}: no Ostrich captures to replay")
    images = [c for c in caps if c.format == "image"]
    out: dict = {"captures": []}
    for cap in images:
        sim = SimulatedOstrich(cap.data)
        dev = Ostrich(sim)
        if fx.firmware:
            _eq(dev.detect(), fx.firmware, f"{cap.name}: Ostrich version")
        if not checksum.is_valid(cap.data):
            raise ReplayError(f"{cap.name}: the captured image has a bad checksum")
        if not checksum.reset_ok(cap.data):
            raise ReplayError(f"{cap.name}: the captured image's reset vector is not in ROM")
        got = dev.read_rom(ROM_SIZE)
        _eq(len(got), ROM_SIZE, f"{cap.name}: ROM length")
        if got != cap.data:
            first = next(i for i, (a, b) in enumerate(zip(got, cap.data)) if a != b)
            raise ReplayError(f"{cap.name}: read-back differs at {checksum.ROM_BASE + first:#06x}: "
                              f"expected {cap.data[first]:02x}, got {got[first]:02x}")
        banks = fx.device.get("banks") or {}
        if "edit" in banks:
            _eq(dev.rw_bank(), banks["edit"], f"{cap.name}: R/W bank")
        if "car_runs" in banks:
            _eq(dev.emulation_bank(), banks["car_runs"], f"{cap.name}: emulation bank")
        out.update({"image": True, "checksum": True,
                    "reset_vector": checksum.reset_vector(cap.data),
                    "bytes": len(cap.data), "captures": [cap.name]})
    dev = Ostrich(SimulatedOstrich(images[0].data)) if images else None
    if dev is not None:
        for small in caps:
            if small.format != "read":
                continue
            _eq(dev.read(small.address, len(small.data)), small.data,
                f"{small.name}: Ostrich read at {small.address:#06x}")
            out["captures"].append(small.name)
    for cap in caps:
        if cap.format != "transcript":
            continue
        # bench-validation 13: a recorded block-write retry ladder (measured on
        # firmware 20.09: nak, VV resync, page re-select, clean resend) replayed
        # through the real driver's recovery path.
        port = ReplayPort(cap.exchanges)
        dev = Ostrich(port)
        bank = (fx.device.get("banks") or {}).get("edit")
        if bank is not None:
            dev.set_rw_bank(bank)              # its exchange is recorded first
        if not cap.exchanges:
            raise ReplayError(f"{cap.name}: an empty retry transcript")
        final_req = cap.exchanges[-1][0]
        data = final_req[5:-1]                 # the ZW request's block bytes (header + data + checksum)
        dev._write_block_once_more(cap.address or _ROM_BASE, data, 1, 1)
        port.assert_done()
        out["captures"].append(cap.name)
        out["retry"] = True
    return out


def replay_wideband(fx: Fixture) -> dict:
    """Feed captured ASCII or MTS bytes through the AEM or Innovate parser."""
    caps = fx.of("wideband")
    if not caps:
        raise FixtureError(f"{fx.label}: no wideband captures to replay")
    values: list[float] = []
    for cap in caps:
        parser = AemParser() if cap.format == "aem" else InnovateParser()
        got: list[float] = []
        step = cap.chunk_size or len(cap.data) or 1
        for i in range(0, len(cap.data), step):
            got += parser.feed(cap.data[i:i + step])
        if cap.expect is not None:
            _eq(len(got), len(cap.expect), f"{cap.name}: decoded readings")
            for i, (a, b) in enumerate(zip(got, cap.expect)):
                _eq(a, float(b), f"{cap.name}: reading {i}")
        elif any(not 5.0 <= v <= 30.0 for v in got):
            raise ReplayError(f"{cap.name}: decoded {got!r}, outside 5-30 AFR")
        values += got
    return {"afr": values}


def replay_drb(fx: Fixture) -> dict:
    """Replay a DRB transcript through `Drb.actuator`."""
    caps = fx.of("drb")
    if not caps:
        raise FixtureError(f"{fx.label}: no DRB captures to replay")
    out = {}
    for cap in caps:
        sub = 0x08 if cap.actuator is None else cap.actuator
        port = ReplayPort(cap.exchanges)
        taken = drb.Drb(port, settle=0).actuator(sub)
        _eq(taken, True if cap.expect_taken is None else cap.expect_taken,
            f"{cap.name}: actuator {sub:#04x} accepted")
        port.assert_done()
        out[cap.name] = taken
    return out


def replay_rbcp(fx: Fixture) -> dict:
    """Feed captured One ROM pipe bytes through `FrameParser` with the recorded layout."""
    caps = fx.of("rbcp")
    if not caps:
        raise FixtureError(f"{fx.label}: no RBCP captures to replay")
    out = {}
    for cap in caps:
        layout = rbcp.Layout.from_json(json.dumps(cap.layout))
        parser = rbcp.FrameParser(layout)
        frames = parser.feed(cap.data)
        _eq(len(frames), len(cap.expect), f"{cap.name}: frames decoded")
        for i, ((_seq, vals), want) in enumerate(zip(frames, cap.expect)):
            for name, value in want.items():
                _eq(round(vals[name], 6), round(float(value), 6),
                    f"{cap.name}: frame {i} {name}")
        out[cap.name] = len(frames)
    return out


REPLAYERS = {"logger": replay_logger, "ostrich": replay_ostrich, "wideband": replay_wideband,
             "drb": replay_drb, "rbcp": replay_rbcp}


def replay_fixture(fx: Fixture) -> dict:
    """Replay every device the fixture holds captures for, keyed by device.

    A logger fixture with a wideband capture attached replays both; a failed logger
    report with nothing but a wideband capture still replays that capture.
    """
    devices = list(dict.fromkeys(c.device for c in fx.captures))
    if not devices:
        raise FixtureError(f"{fx.label}: no captures to replay")
    return {d: REPLAYERS[d](fx) for d in devices}


def replay_file(path) -> dict:
    from .fixtures import load_fixture
    return replay_fixture(load_fixture(path))
