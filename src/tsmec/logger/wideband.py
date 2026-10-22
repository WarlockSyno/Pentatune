"""Wideband O2 over a serial port, merged into the log as WBAFR.

Two common outputs:

- AEM (UEGO X-Series and older 30-0300): ASCII lines like "14.7\\r\\n" at 9600
  baud. Some send lambda ("1.00"); a value under 2 is taken as lambda.
- Innovate MTS (LC-1, LC-2, LM-2) at 19200 baud: packets that start with a
  header word (bits 15, 13, 9 and 7 set, bit 8 clear: 0xB2 0x80 masked), whose
  length is in the header. The first sub-packet of each is the wideband: two
  words, the first carrying the function bits and AFR multiplier, the second
  the lambda value. lambda = (L + 500) / 1000, AFR = lambda x AF / 10.

Both formats are from the makers' published specs; neither has been checked
against a real gauge here.
"""
from __future__ import annotations

import threading
import time

STOICH = 14.7
KINDS = {"aem": 9600, "innovate": 19200}


class AemParser:
    def __init__(self, stoich: float = STOICH):
        self.stoich = stoich
        self._buf = b""

    def feed(self, data: bytes) -> list[float]:
        self._buf += data
        out = []
        while b"\n" in self._buf or b"\r" in self._buf:
            cut = min(i for i in (self._buf.find(b"\n"), self._buf.find(b"\r")) if i >= 0)
            line, self._buf = self._buf[:cut], self._buf[cut + 1:]
            try:
                v = float(line.strip().decode("ascii", "replace"))
            except ValueError:
                continue
            if 0 < v < 2:
                v *= self.stoich
            if 5 <= v <= 30:
                out.append(v)
        self._buf = self._buf[-64:]
        return out


class InnovateParser:
    """MTS serial protocol: header word then `length` data words, 7 bits per byte."""

    def __init__(self):
        self._buf = bytearray()

    @staticmethod
    def _is_header(b0: int, b1: int) -> bool:
        return (b0 & 0xB2) == 0xB2 and (b1 & 0x80) == 0x80

    def feed(self, data: bytes) -> list[float]:
        self._buf += data
        out = []
        while len(self._buf) >= 2:
            if not self._is_header(self._buf[0], self._buf[1]):
                del self._buf[0]
                continue
            words = ((self._buf[0] & 0x01) << 7) | (self._buf[1] & 0x7F)
            need = 2 + 2 * words
            if len(self._buf) < need:
                break
            pkt, self._buf = bytes(self._buf[:need]), self._buf[need:]
            if words < 2:
                continue
            w0 = (pkt[2] << 8) | pkt[3]
            w1 = (pkt[4] << 8) | pkt[5]
            func = (w0 >> 10) & 0x07
            af = ((w0 >> 1) & 0x80) | (w0 & 0x7F)      # AFR multiplier x10
            lam = (((w1 >> 8) & 0x7F) << 7) | (w1 & 0x7F)
            if func in (0, 1):                           # 0 = lambda, 1 = O2 level (x0.1%), skip that
                if func == 0 and af:
                    out.append((lam + 500) / 1000 * af / 10)
        return out


def parser_for(kind: str):
    return AemParser() if kind == "aem" else InnovateParser()


class WidebandReader:
    """Reads a wideband in the background; `.afr` is the latest reading (or None if stale)."""

    def __init__(self, port: str | object, kind: str = "aem", stale_s: float = 1.0):
        if isinstance(port, str):
            import serial
            port = serial.Serial(port, KINDS[kind], timeout=0.1)
        self.port, self.kind, self.stale_s = port, kind, stale_s
        self.parser = parser_for(kind)
        self._afr: float | None = None
        self._at = 0.0
        self._run = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        while self._run:
            try:
                data = self.port.read(64)
            except Exception:
                break
            for v in self.parser.feed(data or b""):
                self._afr, self._at = v, time.monotonic()
            if not data:
                time.sleep(0.02)

    @property
    def alive(self) -> bool:
        """False once the reading thread has died (cable pulled, port gone)."""
        return self.thread.is_alive()

    @property
    def afr(self) -> float | None:
        if self._afr is None or time.monotonic() - self._at > self.stale_s:
            return None
        return self._afr

    def merge(self, sample: dict) -> dict:
        v = self.afr
        if v is not None:
            sample["WBAFR"] = v
        return sample

    def close(self):
        self._run = False
        self.thread.join(timeout=1)
        try:
            self.port.close()
        except Exception:       # closing a port that may already be gone
            pass
