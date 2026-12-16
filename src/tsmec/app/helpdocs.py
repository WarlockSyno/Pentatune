"""In-app documentation dialogs: User Guide, Keyboard Shortcuts & Icons legend, and About Pentatune."""
from __future__ import annotations

from html import escape
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPushButton, QSplitter, QTableWidget,
                               QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from .. import APP_NAME, __version__
from ..disclaimer import DISCLAIMER_TEXT, DISCLAIMER_TITLE
from .icons import app_icon

REPO_URL = "https://github.com/WarlockSyno/Pentatune"

_FALLBACK_GUIDE = """# Pentatune User Guide

Open a calibration file (`.mpt` or `.tpl`) with **File > Open calibration...** or open a 32K `.bin`
with **File > Open BIN with a tune as template...**.

- Press **Ctrl+F** to search the table list, or **Ctrl+K** for the Command Palette.
- Press **F1** to open the Table Help Pane for whichever table is selected.
- Use **Tools > Hardware check** before your first live logging or Ostrich session.
- Always keep a backup copy of your original tune and BIN.
"""

SHORTCUTS: list[tuple[str, list[tuple[str, str]]]] = [
    ("Files and navigation", [
        ("Ctrl+O", "Open a calibration (.mpt or .tpl)"),
        ("Ctrl+S", "Save calibration (with optional review of changes)"),
        ("Ctrl+Z / Ctrl+Y", "Undo / Redo"),
        ("Ctrl+F", "Search the table list"),
        ("Ctrl+K", "Command Palette (find any table, feature, view or menu action)"),
        ("F1", "Show the Table Help Pane (follows the selected table)"),
        ("Alt+Left / Alt+Right", "Go Back / Forward through recently viewed tables"),
        ("Ctrl+D", "Add or remove the current table from Favourites"),
        ("Ctrl+P", "Pin the current table open beside the editor"),
        ("Ctrl+Shift+D", "Show only tables changed since the last save"),
    ]),
    ("Editing tables and curves", [
        ("+ or = / -", "Increase / decrease selected cells by one step"),
        ("F2 or double-click", "Type a value or cell maths (*1.05, +10, -5%, =12.5, 0 to 8%)"),
        ("Ctrl+Shift+S", "Smooth selected cells (3-point average)"),
        ("Ctrl+I", "Interpolate linearly between the first and last selected cell"),
        ("Ctrl+R", "Ramp a change across the selected cells"),
        ("Ctrl+L", "Lock / unlock selected cells (protects them from bulk tools and auto tune)"),
        ("Ctrl+C / Ctrl+Shift+C", "Copy values / Copy values with axis breakpoints"),
        ("Ctrl+Shift+V", "Paste Special (add, subtract, multiply %, half %, average, replace)"),
        ("Ctrl+B", "Build BIN from the open tune and firmware ASM"),
    ]),
    ("Workspaces and views", [
        ("Ctrl+1", "Tune workspace (table list and editor)"),
        ("Ctrl+2", "Live workspace (editor above live gauges, following the ECU)"),
        ("Ctrl+3", "Review workspace (changed tables, safety checks, and undo history)"),
        ("Ctrl+Shift+L", "Pop out the Log tab into its own window (for a second screen)"),
    ]),
    ("Logging and live tuning", [
        ("M", "Drop a marker while recording or replaying a log (Log tab)"),
        ("Ctrl+Up / Ctrl+Down", "Raise / lower the live curve point the ECU is reading"),
        ("Ctrl+Shift+W", "Wideband fix at the live point on fuel tables (capped at 15%)"),
        ("Ctrl+U", "Send unsent changes to the connected Ostrich or One ROM"),
        ("F9", "A/B bank swap between working bank and bank B (Ostrich connected)"),
        ("F12", "PANIC: switch the car to the safe bank immediately (Ostrich connected)"),
    ]),
]

ICONS_LEGEND: list[tuple[str, str, str]] = [
    ("●", "Unsaved change", "The table differs from the tune file saved on disk."),
    ("⇡", "Not on Ostrich", "The table differs from what the connected Ostrich or One ROM holds."),
    ("◇", "Not in last BIN", "The table differs from the last BIN you built or wrote."),
    ("🔒", "Locked cell(s)", "Skipped by auto tune, table tools, cell maths, dragging, and copying tables."),
    ("🔑", "Key-cycle table", "Read by the ECU only at startup. Live edits take effect after key off/on."),
    ("📝", "Table note", "You attached a note to this table (stored in <tune>.notes.json beside the tune)."),
    ("🔧", "One-click fix", "A safety check finding that Pentatune can fix automatically in one undo step."),
    ("⛔ / ⚠", "Safety error / warning", "Click the status-bar badge to open Safety Checks and jump to each table."),
]


def user_guide_path() -> Path | None:
    """Locate user-guide.md in bundled assets or the source repo's docs/ folder."""
    here = Path(__file__).resolve()
    candidates = [
        here.parent / "assets" / "user-guide.md",
        here.parents[3] / "docs" / "user-guide.md",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def user_guide_markdown() -> str:
    """Read the user guide markdown, falling back to a concise built-in summary."""
    p = user_guide_path()
    if p is not None:
        try:
            return p.read_text(encoding="utf-8")
        except OSError:
            pass
    return _FALLBACK_GUIDE


def guide_sections(md: str) -> list[tuple[str, str]]:
    """Split a markdown guide into [(title, markdown_body), ...] by level-2 headings."""
    lines = md.splitlines()
    sections: list[tuple[str, list[str]]] = []
    title = "Overview"
    buf: list[str] = []
    for line in lines:
        if line.startswith("## "):
            if any(x.strip() for x in buf):
                sections.append((title, buf))
            title = line[3:].strip()
            buf = [line]
        else:
            buf.append(line)
    if any(x.strip() for x in buf):
        sections.append((title, buf))
    return [(t, "\n".join(body).strip()) for t, body in sections]


class UserGuideDialog(QDialog):
    """Offline, searchable User Guide dialog with a section list and Markdown viewer."""

    def __init__(self, parent=None, markdown_text: str | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} User Guide")
        self.resize(980, 680)
        self._full_md = user_guide_markdown() if markdown_text is None else markdown_text
        self._sections = guide_sections(self._full_md)

        lay = QVBoxLayout(self)
        split = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter topics...")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        ll.addWidget(self.search)
        self.toc = QListWidget()
        self.toc.currentItemChanged.connect(self._show_item)
        ll.addWidget(self.toc, 1)

        self.viewer = QTextBrowser()
        self.viewer.setOpenExternalLinks(True)
        split.addWidget(left)
        split.addWidget(self.viewer)
        split.setSizes([250, 710])
        lay.addWidget(split, 1)

        row = QHBoxLayout()
        sc_btn = QPushButton("Keyboard shortcuts and icons...")
        sc_btn.clicked.connect(lambda: ShortcutsDialog(self).exec())
        row.addWidget(sc_btn)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)
        self._fill_toc("")

    def _fill_toc(self, query: str):
        q = query.strip().lower()
        self.toc.clear()
        if not q:
            it = QListWidgetItem("Full guide (all sections)")
            it.setData(Qt.UserRole, self._full_md)
            self.toc.addItem(it)
        for title, body in self._sections:
            if not q or q in title.lower() or q in body.lower():
                it = QListWidgetItem(title)
                it.setData(Qt.UserRole, body)
                self.toc.addItem(it)
        if self.toc.count():
            self.toc.setCurrentRow(0)
        else:
            self.viewer.setMarkdown(f"No topics matched `{query}`.")

    def _filter(self, text: str):
        self._fill_toc(text)

    def _show_item(self, current, _previous=None):
        if current is None:
            return
        body = current.data(Qt.UserRole) or ""
        self.viewer.setMarkdown(body)


class ShortcutsDialog(QDialog):
    """Quick reference for keyboard shortcuts and table/status-bar icons."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Keyboard shortcuts and icons")
        self.resize(740, 540)
        lay = QVBoxLayout(self)
        tabs = QTabWidget()

        sc_tab = QWidget()
        sl = QVBoxLayout(sc_tab)
        sc_table = QTableWidget(0, 2)
        sc_table.setHorizontalHeaderLabels(["Shortcut", "Action"])
        sc_table.setEditTriggers(QTableWidget.NoEditTriggers)
        sc_table.verticalHeader().setVisible(False)
        sc_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        sc_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for group, items in SHORTCUTS:
            r = sc_table.rowCount()
            sc_table.insertRow(r)
            hdr = QTableWidgetItem(group)
            f = hdr.font()
            f.setBold(True)
            hdr.setFont(f)
            sc_table.setItem(r, 0, hdr)
            sc_table.setSpan(r, 0, 1, 2)
            for key, desc in items:
                r = sc_table.rowCount()
                sc_table.insertRow(r)
                sc_table.setItem(r, 0, QTableWidgetItem(key))
                sc_table.setItem(r, 1, QTableWidgetItem(desc))
        sl.addWidget(sc_table)
        tabs.addTab(sc_tab, "Keyboard shortcuts")

        ic_tab = QWidget()
        il = QVBoxLayout(ic_tab)
        ic_table = QTableWidget(len(ICONS_LEGEND), 3)
        ic_table.setHorizontalHeaderLabels(["Icon", "Name", "What it means"])
        ic_table.setEditTriggers(QTableWidget.NoEditTriggers)
        ic_table.verticalHeader().setVisible(False)
        ic_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        ic_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        ic_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        for r, (icon, name, meaning) in enumerate(ICONS_LEGEND):
            ic_table.setItem(r, 0, QTableWidgetItem(icon))
            ic_table.setItem(r, 1, QTableWidgetItem(name))
            ic_table.setItem(r, 2, QTableWidgetItem(meaning))
        il.addWidget(ic_table)
        lights = QLabel(
            "<b>Status bar lights (bottom right):</b> Green = active / in sync, "
            "Yellow = waiting or unsent changes, Red = alarm / PANIC, Grey = not connected. "
            "Click ECU to open the Log tab, Wideband to configure a serial wideband, or Ostrich for the Ostrich menu."
        )
        lights.setWordWrap(True)
        il.addWidget(lights)
        tabs.addTab(ic_tab, "Icons and badges")

        lay.addWidget(tabs, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class DisclaimerDialog(QDialog):
    """The full liability disclaimer (Help > Disclaimer, first run, and from About)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} {DISCLAIMER_TITLE}")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        self.viewer = QTextBrowser()
        self.viewer.setPlainText(DISCLAIMER_TEXT)
        lay.addWidget(self.viewer, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def plain_text(self) -> str:
        return self.viewer.toPlainText()


class AboutDialog(QDialog):
    """About Pentatune: version, license, safety reminder, and quick links."""

    def __init__(self, parent=None, open_guide=None):
        super().__init__(parent)
        self.setWindowTitle(f"About {APP_NAME}")
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)

        top = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(64, 64))
        top.addWidget(logo)
        title = QLabel(
            f"<span style='font-size:16pt'><b>{escape(APP_NAME)}</b></span> "
            f"<span style='color:#888'>v{escape(__version__)}</span><br>"
            "Desktop tuning suite for the Dodge SMEC (T-SMEC) turbo ECU."
        )
        title.setWordWrap(True)
        top.addWidget(title, 1)
        lay.addLayout(top)

        body = QLabel(
            "<p>Open and edit MP Tuner calibrations losslessly, inspect 2D/3D computed timing views, "
            "log and auto-tune, tune live with an Ostrich 2.0 or One ROM, and build verified BIN images.</p>"
            "<p><b>Disclaimer:</b> Pentatune is provided as is, with no warranty of any kind and no liability "
            "for harm or damage to equipment, vehicles, property or persons. The full text opens "
            "below and is shown on first start.</p>"
            f"<p>Licensed under GPL-3.0-or-later (see LICENSE and NOTICE).<br>"
            f"Project page: <a href='{REPO_URL}'>{REPO_URL}</a></p>"
        )
        body.setWordWrap(True)
        body.setOpenExternalLinks(True)
        lay.addWidget(body)

        row = QHBoxLayout()
        db = QPushButton("Read the full disclaimer...")
        db.clicked.connect(lambda: DisclaimerDialog(self).exec())
        row.addWidget(db)
        if open_guide is not None:
            gb = QPushButton("Open User Guide...")
            gb.clicked.connect(lambda: (self.accept(), open_guide()))
            row.addWidget(gb)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)
