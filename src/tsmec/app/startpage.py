"""Layout pieces: the start page shown before a tune is open."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from .. import APP_NAME, __version__
from .icons import app_icon


class StartPage(QWidget):
    """Recent tunes, the last log and the first things you'd do, instead of an empty window."""
    open_path = Signal(str)
    replay_path = Signal(str)

    def __init__(self, recent: list[str], last_log: str, actions: list[tuple[str, str, Callable[[], None]]]):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 30, 40, 30)
        top = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(48, 48))
        top.addWidget(logo)
        head = QLabel(f"<span style='font-size:18pt'><b>{APP_NAME}</b></span> "
                      f"<span style='color:#888'>{__version__}</span><br>"
                      "<span style='color:#888'>Tuning for T-SMEC</span>")
        top.addWidget(head, 1)
        lay.addLayout(top)
        cols = QHBoxLayout()
        lay.addLayout(cols, 1)

        left = QVBoxLayout()
        left.addWidget(QLabel("<b>Recent tunes</b>"))
        self.recent = QListWidget()
        self.recent.setMaximumWidth(620)
        for p in recent:
            it = QListWidgetItem(f"{Path(p).name}    {Path(p).parent}")
            it.setData(Qt.UserRole, p)
            if not Path(p).exists():
                it.setText(it.text() + "    (missing)")
                it.setFlags(it.flags() & ~Qt.ItemIsEnabled)
            self.recent.addItem(it)
        if not recent:
            it = QListWidgetItem("No tunes opened yet")
            it.setFlags(Qt.NoItemFlags)
            self.recent.addItem(it)
        self.recent.itemActivated.connect(self._open)
        self.recent.itemDoubleClicked.connect(self._open)
        left.addWidget(self.recent)
        if last_log and Path(last_log).exists():
            b = QPushButton(f"Replay last log: {Path(last_log).name}")
            b.clicked.connect(lambda: self.replay_path.emit(last_log))
            left.addWidget(b)
        cols.addLayout(left, 2)

        right = QVBoxLayout()
        right.addWidget(QLabel("<b>Start</b>"))
        for text, tip, fn in actions:
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setMinimumHeight(34)
            b.clicked.connect(fn)
            right.addWidget(b)
        tips = QLabel("<p style='color:#888'>Tips: Ctrl+K finds any table or command. Ctrl+F searches the table "
                      "list. Alt+Left / Alt+Right go back and forward. Press F1 for table help, or open "
                      "Help &gt; User guide anytime.</p>")
        tips.setWordWrap(True)
        right.addWidget(tips)
        right.addStretch(1)
        cols.addLayout(right, 1)

    def _open(self, it):
        p = it.data(Qt.UserRole)
        if p:
            self.open_path.emit(p)


class TuneCard(QWidget):
    """In place of the start page once a tune is open but no table is: what the tune is, how it
    looks safety-wise, and a way into the tables. A loaded tune is never shown beside the
    recent-tunes list (so its 'No tunes opened yet' state can't go stale under it)."""
    open_table = Signal(str)

    def __init__(self, cal, findings: int = 0):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 30, 40, 30)
        self.name_label = QLabel(f"<span style='font-size:16pt'><b>{cal.path.name}</b></span>")
        lay.addWidget(self.name_label)
        lay.addWidget(QLabel(f"{len(cal.tables)} tables  ·  {cal.map_bar:g}-bar MAP  ·  "
                             f"{cal.header.get('mpinjsize', '?')} lb/hr"))
        lay.addWidget(QLabel(f"{findings} safety finding(s) — see the Safety checks list."
                             if findings else "No safety findings."))
        first = cal.tables[0].cname if cal.tables else ""
        # ticket 44: a raw internal table name (ENDIT1) never goes on a primary button, and the
        # button is never elided; the table name it will open lives on the tooltip.
        self.open_btn = QPushButton("Open first table")
        self.open_btn.setMinimumHeight(34)
        self.open_btn.setToolTip(f"Opens {first} - the tree on the left lists all "
                                 f"{len(cal.tables)} tables" if first else "This tune has no tables")
        if first:
            self.open_btn.clicked.connect(lambda: self.open_table.emit(first))
        else:
            self.open_btn.setEnabled(False)
        lay.addWidget(self.open_btn)
        lay.addStretch(1)
