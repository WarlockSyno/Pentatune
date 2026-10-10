"""Always-on logging helpers: a rolling buffer, a WOT pull trigger and channel profiles.

`Rolling` keeps the last `seconds` of samples whether or not you are recording,
so "save the last 10 minutes" works after something happened.

`WotTrigger` watches throttle and rpm: it fires "start" when TPS reaches full
throttle, and re-arms only once the throttle is closed and rpm is below
`rearm_rpm`, so one pull gives one mark (and a lift mid-pull doesn't).
The full and closed TPS voltages are the ones auto tune uses.
"""
from __future__ import annotations

from collections import deque
from pathlib import Path

PROFILES = {
    "WOT pull": ["RPM", "MAP", "TPSV", "AFRatio", "FINADV", "WGDC", "BSTT", "InjPW", "RT1", "RT2", "RT3", "RT4",
                 "PkRT", "COOL", "BATV", "VEHSPD", "BARO"],
    "Cruise": ["RPM", "MAP", "TPSV", "AFRatio", "O2SensorValue", "COOL", "VEHSPD", "FINADV", "InjPW", "AISPOS",
               "BATV", "BARO"],
}


class Rolling:
    def __init__(self, seconds: float = 600.0):
        self.seconds = seconds
        self.rows: deque[dict] = deque()
        self.names: list[str] = []

    def add(self, t: float, vals: dict) -> None:
        self.rows.append(dict(vals, t=t))
        for k in vals:
            if k not in self.names:
                self.names.append(k)
        while self.rows and self.rows[0]["t"] < t - self.seconds:
            self.rows.popleft()

    def clear(self) -> None:
        self.rows.clear()
        self.names = []

    def span(self) -> float:
        return self.rows[-1]["t"] - self.rows[0]["t"] if len(self.rows) > 1 else 0.0

    def since(self, t: float) -> list[dict]:
        return [r for r in self.rows if r["t"] >= t]

    def save(self, path: str | Path, last: float | None = None, note: str = "") -> int:
        """Write the buffer (or its last `last` seconds) as a normal log. Returns rows written."""
        from .logfile import LogWriter
        rows = list(self.rows)
        if last is not None and rows:
            rows = [r for r in rows if r["t"] >= rows[-1]["t"] - last]
        w = LogWriter(path, list(self.names), note=note or "rolling buffer")
        try:
            t0 = rows[0]["t"] if rows else 0.0
            for r in rows:
                w.write(r["t"] - t0, {k: v for k, v in r.items() if k != "t"})
        finally:
            w.close()
        return len(rows)


class WotTrigger:
    def __init__(self, full_tps: float = 4.0, closed_tps: float = 0.9, rearm_rpm: float = 2000.0):
        self.full_tps, self.closed_tps, self.rearm_rpm = full_tps, closed_tps, rearm_rpm
        self.armed = True
        self.pulls = 0

    def feed(self, vals: dict) -> str | None:
        """'start' when a pull begins, 'rearm' when it's over and the trigger is ready again."""
        tps = vals.get("TPSV")
        if tps is None:
            return None
        if self.armed and tps >= self.full_tps:
            self.armed = False
            self.pulls += 1
            return "start"
        if not self.armed and tps < self.closed_tps and vals.get("RPM", 0) < self.rearm_rpm:
            self.armed = True
            return "rearm"
        return None
