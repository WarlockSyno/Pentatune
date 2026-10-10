"""The event log: a timestamped list of what happened in a session.

Connects, writes, builds, faults, wideband dropouts and alarms go here, so after
a drive you can see what happened when. Every event is also appended to
`events-<date>.txt` in the reports folder (Help > Open reports folder).
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout,
                               QWidget)

ICONS = {"connect": "🔌", "write": "✍", "build": "🔨", "fault": "⚠", "wideband": "📉", "alarm": "🚨",
         "log": "⏺", "ostrich": "🐦", "restore": "↩", "info": "•"}


class EventLog(QObject):
    added = Signal(object)      # (when, kind, text)

    def __init__(self, folder: Path | None = None):
        super().__init__()
        from collections import deque
        self.events: deque[tuple[float, str, str]] = deque(maxlen=5000)   # the daily file keeps them all
        self._folder = folder

    def folder(self) -> Path | None:
        if self._folder is not None:
            return self._folder
        try:
            from ..hwcheck import reports_dir
            return reports_dir()
        except OSError:
            return None

    def path(self, when: float | None = None) -> Path | None:
        f = self.folder()
        return f / time.strftime("events-%Y-%m-%d.txt", time.localtime(when or time.time())) if f else None

    def add(self, kind: str, text: str) -> None:
        now = time.time()
        ev = (now, kind, text)
        self.events.append(ev)
        p = self.path(now)
        if p is not None:
            try:
                with open(p, "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%H:%M:%S', time.localtime(now))}  {kind:<9} {text}\n")
            except OSError:
                pass
        self.added.emit(ev)


LOG = EventLog()


def add(kind: str, text: str) -> None:
    LOG.add(kind, text)


class EventPanel(QWidget):
    """The dock's contents: newest at the bottom."""

    def __init__(self, log: EventLog | None = None):
        super().__init__()
        self.log = log or LOG
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        lay.addWidget(self.list)
        row = QHBoxLayout()
        self.where = QLabel("")
        self.where.setStyleSheet("color: gray")
        clear = QPushButton("Clear list")
        clear.setToolTip("Clear this list; the file keeps everything")
        clear.clicked.connect(self.list.clear)
        row.addWidget(self.where, 1)
        row.addWidget(clear)
        lay.addLayout(row)
        for ev in self.log.events:
            self._add(ev)
        self.log.added.connect(self._add)

    def _add(self, ev):
        when, kind, text = ev
        it = QListWidgetItem(f"{time.strftime('%H:%M:%S', time.localtime(when))}  {ICONS.get(kind, '•')} {text}")
        it.setToolTip(kind)
        self.list.addItem(it)
        self.list.scrollToBottom()
        p = self.log.path(when)
        self.where.setText(f"Also saved to {p.name}" if p else "")
