"""Log files: CSV with a one-line JSON header naming the exact BIN.

Every log carries the SHA-256 of the image it was taken with, so a log is
never read against the wrong calibration.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path


class LogWriter:
    def __init__(self, path: str | Path, channel_names: list[str], bin_sha256: str = "", note: str = ""):
        self.f = open(path, "w", newline="")
        self.f.write("# " + json.dumps({"format": "tsmec-log/1", "bin_sha256": bin_sha256, "note": note}) + "\n")
        self.w = csv.writer(self.f)
        self.names = channel_names
        self.w.writerow(["t"] + channel_names)
        self.f.flush()
        self._flushed = 0.0

    def write(self, t: float, values: dict[str, float]) -> None:
        self.w.writerow([f"{t:.3f}"] + [f"{values.get(n, ''):.3f}" if n in values else "" for n in self.names])
        if abs(t - self._flushed) >= 1.0:     # at most ~1 s of a pull is lost if the laptop dies
            self.f.flush()
            self._flushed = t

    def close(self) -> None:
        self.f.close()


def read_log(path: str | Path) -> tuple[dict, list[dict[str, float]]]:
    with open(path, newline="") as f:
        header = json.loads(f.readline()[2:])
        rows = [{k: float(v) for k, v in r.items() if v != ""} for r in csv.DictReader(f)]
    return header, rows
