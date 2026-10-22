"""Where live samples come from.

`SimulatedSource` drives the UI without a car. `SerialSource` reads the ECU
over the hi-speed logger protocol (see protocol.py).
"""
from __future__ import annotations

import logging
import math
import time
from typing import Iterator, Protocol

from .channels import Channel
from .protocol import UNREADABLE, SmecLink

log = logging.getLogger(__name__)


class LogSource(Protocol):
    channels: list[Channel]

    def samples(self) -> Iterator[tuple[float, dict[str, float]]]: ...
    def close(self) -> None: ...


class SimulatedSource:
    """A fake pull: rpm sweeps up, boost builds, AFR richens. For UI work only."""

    def __init__(self, channels: list[Channel], rate_hz: float = 20.0):
        self.channels = channels
        self.rate = rate_hz
        self._open = True

    def samples(self):
        t0 = time.monotonic()
        while self._open:
            t = time.monotonic() - t0
            phase = (t % 12) / 12
            rpm = 900 + 5200 * phase
            boost = max(0.0, min(20.0, (rpm - 2500) / 120))
            vals = {"RPM": rpm, "MAP": 14.7 + boost, "BARO": 14.7, "TPSV": 4.5 if phase > 0.05 else 0.6,
                    "COOL": 190 + math.sin(t / 7), "BATV": 14.1, "VEHSPD": 60 * phase,
                    "AFRatio": 14.7 - boost * 0.15, "FINADV": 30 - boost, "WGDC": 40 + boost * 2,
                    "BSTT": 20.0, "RT1": 0.0, "PkRT": 0.0, "PkMAP": 14.7 + boost}
            yield t, {c.name: vals.get(c.name, 0.0) for c in self.channels}
            time.sleep(1 / self.rate)

    def close(self):
        self._open = False


class SerialSource:
    """Live values from the ECU over the hi-speed logger link.

    Each sample reads every channel's bytes one request at a time. The ECU answers one byte per
    OC1 interrupt (~0.5 ms), so the USB adapter's latency timer sets the pace: at FTDI's default
    16 ms a 21-byte set gives ~3 samples/s (measured on the car), at 1 ms ~15-25/s. The port is put
    in low-latency mode where pyserial can (Linux); slow channels are read every SLOW_EVERY samples.
    """
    SLOW = {"COOL", "BATV", "BARO", "ATMP", "IAT", "AISPOS", "TurbFlg"}
    SLOW_EVERY = 8

    def __init__(self, port: str | object, channels: list[Channel]):
        if isinstance(port, str):
            import serial  # pyserial; imported here so the app runs without it
            port = serial.Serial(port, timeout=0.2)
            try:
                port.set_low_latency_mode(True)    # Linux: 1 ms instead of the FTDI 16 ms latency timer
            except Exception:                       # Windows: Device Manager > Port > Advanced > Latency
                pass
        self.channels = [c for c in channels if not set(c.addresses) & UNREADABLE]
        self.link = SmecLink(port)
        self._open = True

    def samples(self):
        try:
            self.link.connect()
            t0 = time.monotonic()
            last: dict[str, float] = {}
            n = 0
            while self._open:
                vals = {}
                for c in self.channels:
                    if c.name in self.SLOW and c.name in last and n % self.SLOW_EVERY:
                        vals[c.name] = last[c.name]      # slow-changing: read every SLOW_EVERY samples
                        continue
                    if len(c.addresses) == 2:
                        raw = self.link.read_word(*c.addresses)
                    else:
                        raw = 0
                        for a in c.addresses:
                            raw = raw << 8 | self.link.read(a)
                    vals[c.name] = last[c.name] = c.to_eng(raw)
                n += 1
                yield time.monotonic() - t0, vals
        finally:  # the reading thread owns the port, so it shuts the link
            try:
                self.link.close()
            except Exception as e:  # never let a dead cable replace the original error or keep the port open
                log.debug("closing the SMEC link failed: %r", e)
            finally:
                close = getattr(self.link.port, "close", None)
                if close:
                    try:
                        close()
                    except Exception as e:       # best-effort cleanup in a finally; must not mask the original error
                        log.debug("closing the serial port failed: %r", e)

    def close(self):
        """Ask the reading loop to stop after the current sample."""
        self._open = False
