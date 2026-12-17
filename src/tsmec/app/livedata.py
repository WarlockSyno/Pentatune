"""Shared live state the table editors read: recent samples, auto tune's cells and the log range.

The Log tab writes here; a TableEditor reads it to draw the trace trail, the
log scatter and the correction view, without the two knowing each other.
"""
from __future__ import annotations

from collections import deque

from PySide6.QtCore import QObject, Signal


class LiveData(QObject):
    changed = Signal()             # new samples or a new replay
    range_changed = Signal()
    source_changed = Signal()      # the displayed data source changed (ticket 38)

    def __init__(self):
        super().__init__()
        self.recent: deque[dict] = deque(maxlen=3000)   # live samples (about 2-5 minutes)
        self.replay: list[dict] = []                      # the replayed log, if any
        self.range: tuple[int, int] | None = None         # selected rows of the replay
        self.autotune = None                              # cal.autotune.AutoTune, or None
        self.kind = "none"                                # none | replay | sim | live
        self.source = ""                                  # what the gauges are being fed from

    def rows(self) -> list[dict]:
        """The samples to draw: the replay (or its selected range) if one is open, else live ones."""
        if self.replay:
            if self.range:
                a, b = self.range
                return self.replay[a:b + 1]
            return self.replay
        return list(self.recent)

    def set_replay(self, rows: list[dict], source: str = ""):
        """Open (or, with no rows, close) a replay and name the file it came from."""
        self.replay = rows
        self.range = None
        self.kind = "replay" if rows else "none"
        self.source = source if rows else ""
        self.source_changed.emit()
        self.changed.emit()

    def set_source(self, kind: str, source: str = ""):
        """Name a live/simulated session so every consumer can show where samples come from."""
        self.kind, self.source = kind, source
        self.source_changed.emit()

    def clear_source(self):
        self.set_source("none", "")

    def set_range(self, r: tuple[int, int] | None):
        self.range = r
        self.range_changed.emit()


STORE = LiveData()
