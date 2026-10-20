"""Read a wideband's serial stream for a few seconds, and nothing else.

`WidebandReader` decodes live for the dashboard; this grabs the raw bytes so a bench
session can keep them. It writes no ECU traffic: the port is the wideband's own serial
output, opened read-only in effect, and the function never sends a byte.

The importer attaches the file with `--wideband`, so a gauge reading noted at the bench
can become an expected value instead of "the parser said so".
"""
from __future__ import annotations

import time

from ..logger.wideband import KINDS


def read_stream(port, seconds: float, size: int = 64, sleep=time.sleep,
                clock=time.monotonic) -> bytes:
    """Collect `port.read(size)` for `seconds`; returns the bytes exactly as they came."""
    end = clock() + seconds
    out = bytearray()
    while clock() < end:
        chunk = port.read(size)
        if chunk:
            out += chunk
        else:
            sleep(0.01)
    return bytes(out)


def capture(port_name: str, kind: str = "aem", seconds: float = 10.0, size: int = 64) -> bytes:
    """Open `port_name` at the wideband's baud, read for `seconds`, close, return bytes."""
    if kind not in KINDS:
        raise ValueError(f"wideband kind must be one of {', '.join(KINDS)}")
    import serial

    port = serial.Serial(port_name, KINDS[kind], timeout=0.2)
    try:
        return read_stream(port, seconds, size)
    finally:
        port.close()
