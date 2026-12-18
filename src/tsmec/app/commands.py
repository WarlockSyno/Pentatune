"""Streamlining: command palette, review before save, undo history panel and the pop-out log window."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QGraphicsDropShadowEffect,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMenu, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from ..cal import names
from ..cal.diff import diff
from ..cal.parser import CalFile
from . import theme


# ---------------------------------------------------------------- command palette
@dataclass
class Command:
    title: str          # what the list shows
    kind: str           # "Table", "Feature", "View", "Action"
    run: Callable[[], None]
    haystack: str = ""  # extra words to match (description, shortcut)
    detail: str = ""
    action: QAction | None = None   # the menu action behind a menu entry


def menu_commands(menubar) -> list[Command]:
    """Every enabled action in the menu bar, as "Menu > Item"."""
    out: list[Command] = []

    def walk(menu: QMenu, path: str):
        for a in menu.actions():
            if a.isSeparator():
                continue
            text = a.text().replace("&", "")
            if a.menu():
                walk(a.menu(), f"{path} > {text}" if path else text)
                continue
            if not text or not a.isVisible():
                continue
            keys = a.shortcut().toString()
            title = f"{path} > {text}"
            if a.isCheckable():
                title += "  (on)" if a.isChecked() else "  (off)"
            out.append(Command(title, "Action", a.trigger, keys, keys, a))
    for top in menubar.actions():
        if top.menu():
            walk(top.menu(), top.text().replace("&", ""))
    return out


def table_commands(cal: CalFile | None, go: Callable[[str], None]) -> list[Command]:
    if not cal:
        return []
    out = []
    for t in cal.tables:
        doc = names.description(t)
        out.append(Command(f"{t.cname}  {names.display_name(t)}", "Table", lambda k=t.cname: go(k),
                           f"{t.lname} {doc.text}", "unused" if names.unused(t) else ""))
    return out


def match(cmds: list[Command], text: str, limit: int = 60) -> list[Command]:
    """Every word must appear; titles that start with the query come first, then tables, then the rest."""
    words = text.lower().split()
    if not words:
        return cmds[:limit]
    hits = []
    for c in cmds:
        title = c.title.lower()
        hay = f"{title} {c.haystack.lower()}"
        if all(w in hay for w in words):
            name = title.split("  ")[0] if c.kind == "Table" else title
            rank = (0 if name == text.lower().strip() else 1 if title.startswith(words[0])
                    else 2 if all(w in title for w in words) else 3,
                    {"Table": 0, "Feature": 1, "View": 1}.get(c.kind, 2), len(title))
            hits.append((rank, c))
    hits.sort(key=lambda h: h[0])
    return [c for _, c in hits[:limit]]


class CommandPalette(QDialog):
    """Ctrl+K: type part of a table name, description, feature or menu item and press Enter."""

    def __init__(self, parent, commands: Callable[[], list[Command]]):
        super().__init__(parent, Qt.Popup)
        self.commands = commands
        self.setObjectName(theme.POPUP_OBJECT_NAME)
        self.setMinimumWidth(640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        self.edit = QLineEdit(placeholderText="Type a table, feature or command (e.g. fan off, injectors, dark)")
        self.list = QListWidget()
        self.list.setMinimumHeight(360)
        lay.addWidget(self.edit)
        lay.addWidget(self.list)
        self.edit.textChanged.connect(self._fill)
        self.edit.returnPressed.connect(self.run_current)
        self.list.itemActivated.connect(lambda _: self.run_current())
        self.edit.installEventFilter(self)
        self._all: list[Command] = []
        self.apply_theme()
        shadow = QGraphicsDropShadowEffect(self)   # subtle lift; kept even where the platform
        shadow.setBlurRadius(24)                   # composites popups without it
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 90))
        self.setGraphicsEffect(shadow)

    def apply_theme(self):
        """Re-read the popup stylesheet from the current theme (called on open, so a dark/light flip shows)."""
        self.setStyleSheet(theme.popup_qss())

    def open_palette(self):
        self._all = self.commands()
        self.apply_theme()
        self.edit.clear()
        self._fill("")
        p = self.parentWidget()
        if p:
            g = p.geometry()
            self.move(g.x() + (g.width() - self.width()) // 2, g.y() + 80)
        self.show()
        self.edit.setFocus()

    def _fill(self, text: str):
        self.list.clear()
        for c in match(self._all, text):
            it = QListWidgetItem(f"{c.kind:8}  {c.title}" + (f"     {c.detail}" if c.detail else ""))
            it.setData(Qt.UserRole, c)
            if c.detail == "unused":
                it.setForeground(QColor("#999"))
            self.list.addItem(it)
        if not self.list.count() and text.strip():
            none = QListWidgetItem("No matching commands")
            none.setFlags(Qt.NoItemFlags)          # a placeholder, not a runnable row
            self.list.addItem(none)
        if self.list.count() and self.list.item(0).data(Qt.UserRole) is not None:
            self.list.setCurrentRow(0)

    def eventFilter(self, obj, ev):
        if obj is self.edit and ev.type() == ev.Type.KeyPress and ev.key() in (Qt.Key_Down, Qt.Key_Up):
            r = self.list.currentRow() + (1 if ev.key() == Qt.Key_Down else -1)
            self.list.setCurrentRow(max(0, min(self.list.count() - 1, r)))
            return True
        return super().eventFilter(obj, ev)

    def run_current(self):
        it = self.list.currentItem()
        if not it:
            return
        cmd: Command | None = it.data(Qt.UserRole)
        if cmd is None:                            # the "No matching commands" placeholder row
            return
        self.hide()
        cmd.run()


# ---------------------------------------------------------------- review before save
class ReviewDialog(QDialog):
    """Every table that differs from the file on disk, old next to new, with revert, and a revision note."""
    revert = Signal(str)

    def __init__(self, parent, saved: CalFile | None, cal: CalFile, has_notes: bool):
        super().__init__(parent)
        self.setWindowTitle("Review changes before saving")
        self.resize(980, 520)
        self.saved, self.cal = saved, cal
        lay = QVBoxLayout(self)
        self.summary = QLabel()
        lay.addWidget(self.summary)
        self.grid = QTableWidget(0, 4)
        self.grid.setHorizontalHeaderLabels(["Table", "Saved", "Now", ""])
        self.grid.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.grid.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.grid.setEditTriggers(QTableWidget.NoEditTriggers)
        self.grid.setWordWrap(True)
        self.grid.setColumnWidth(0, 230)
        lay.addWidget(self.grid, 1)
        self.note = QPlainTextEdit()
        self.note.setPlaceholderText("Optional: what you changed and why. Added to the tune's revision notes "
                                     "with today's date.")
        self.note.setMaximumHeight(80)
        self.note.setEnabled(has_notes)
        if not has_notes:
            self.note.setPlaceholderText("This tune has no revision notes block, so a note can't be stored in it.")
        lay.addWidget(self.note)
        row = QHBoxLayout()
        self.dont = QCheckBox("Don't review before every save (View > Review changes before saving)")
        row.addWidget(self.dont)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)
        self.fill()

    def changes(self):
        if self.saved is None:
            return []
        return [d for d in diff(self.saved, self.cal) if d.status != "only in this"]

    def fill(self):
        ch = self.changes()
        self.grid.setRowCount(len(ch))
        for r, d in enumerate(ch):
            t = self.cal.by_name.get(d.cname)
            label = f"{d.cname}  {names.display_name(t)}" if t else d.cname
            for c, text in enumerate((label, d.a, d.b)):
                self.grid.setItem(r, c, QTableWidgetItem(text))
            b = QPushButton("Revert")
            b.setToolTip("Put this table back to the saved values (one undo step)")
            b.clicked.connect(lambda _=False, n=d.cname: (self.revert.emit(n), self.fill()))
            self.grid.setCellWidget(r, 3, b)
        self.grid.resizeRowsToContents()
        self.summary.setText(f"{len(ch)} table(s) differ from the saved file." if ch else
                             "Nothing differs from the saved file.")


# ---------------------------------------------------------------- undo history
class HistoryPanel(QWidget):
    """The undo steps, oldest first; later (undone) steps greyed. Click a step to go back or forward to it."""
    jumped = Signal()

    def __init__(self):
        super().__init__()
        self.cal: CalFile | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.itemClicked.connect(self._clicked)
        lay.addWidget(self.list)
        tip = QLabel("Click a step to go back (or forward) to just after it.")
        tip.setStyleSheet("color: gray")
        tip.setWordWrap(True)
        lay.addWidget(tip)

    def set_cal(self, cal: CalFile | None):
        self.cal = cal
        self.refresh()

    def refresh(self):
        self.list.clear()
        it = QListWidgetItem("When the tune was opened")
        it.setData(Qt.UserRole, 0)
        self.list.addItem(it)
        if not self.cal:
            return
        done, undone = self.cal.undo_stack, self.cal.redo_stack
        for i, (label, _) in enumerate(done):
            it = QListWidgetItem(f"{i + 1}. {label}")
            it.setData(Qt.UserRole, i + 1)
            self.list.addItem(it)
        for k, (label, _) in enumerate(reversed(undone)):
            it = QListWidgetItem(f"{len(done) + k + 1}. {label}  (undone)")
            it.setData(Qt.UserRole, len(done) + k + 1)
            it.setForeground(QColor("#999"))
            self.list.addItem(it)
        self.list.setCurrentRow(len(done))

    def go_to(self, n: int):
        """Undo or redo until exactly n steps are applied."""
        if not self.cal:
            return
        moved = False
        while len(self.cal.undo_stack) > n and self.cal.undo():
            moved = True
        while len(self.cal.undo_stack) < n and self.cal.redo():
            moved = True
        if moved:
            self.jumped.emit()
        self.refresh()

    def _clicked(self, it):
        self.go_to(it.data(Qt.UserRole))


# ---------------------------------------------------------------- pop-out log
class PopOut(QMainWindow):
    """Holds a tab's widget in its own window (e.g. the Log on a second screen); closing it docks the tab back."""
    closed = Signal(object)    # the widget, to put back

    def __init__(self, title: str, widget: QWidget):
        super().__init__()
        self.setWindowTitle(title)
        self.setCentralWidget(widget)
        self.resize(1200, 800)
        back = QAction("Put back in the main window", self)
        back.triggered.connect(self.close)
        self.menuBar().addAction(back)

    def closeEvent(self, ev):
        w = self.takeCentralWidget()
        if w is not None:
            self.closed.emit(w)
        ev.accept()
