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

    def __init__(self):
        super().__init__()
        self.recent: deque[dict] = deque(maxlen=3000)   # live samples (about 2-5 minutes)
        self.replay: list[dict] = []                      # the replayed log, if any
        self.range: tuple[int, int] | None = None         # selected rows of the replay
        self.autotune = None                              # cal.autotune.AutoTune, or None

    def rows(self) -> list[dict]:
        """The samples to draw: the replay (or its selected range) if one is open, else live ones."""
        if self.replay:
            if self.range:
                a, b = self.range
                return self.replay[a:b + 1]
            return self.replay
        return list(self.recent)

    def set_replay(self, rows: list[dict]):
        self.replay = rows
        self.range = None
        self.changed.emit()

    def set_range(self, r: tuple[int, int] | None):
        self.range = r
        self.range_changed.emit()


STORE = LiveData()
