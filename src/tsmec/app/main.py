"""Desktop app: Tune, Log, Analyze and Emulator tabs over the same core library."""
from __future__ import annotations

import atexit
import os
import sys
from dataclasses import dataclass, replace
from html import escape
import threading
from functools import partial
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEventLoop, QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDockWidget,
                               QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
                               QPushButton, QScrollArea, QSlider, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import APP_NAME, __version__
from ..analysis.report import analyze, format_report, load_log
from ..build import checksum, signatures
from ..fsutil import atomic_write
from ..hw import commands as HW
from ..hw import queue as HWQ
from ..hw.imagesync import ImageView
from ..hw.service import HardwareService
from ..cal import binimage, meta, names
from ..cal.diff import describe, diff
from ..cal.parser import CalFile
from ..checks.rules import ERROR, run_all
from ..logger.channels import DEFAULT_NAMES, SIMULATED, load_channels, pick
from ..logger.logfile import LogWriter
from ..logger.sources import SerialSource, SimulatedSource
from .emulator import EmulatorTab
from .panels import (BanksDialog, BoostPanel, DynoView, HistoryDialog, KnockPanel, WatchdogPanel,
                     WidebandDialog)
from . import crash, theme, ui9, ui10, ui11, ui12, widgets
from .busy import HardwareBusyWidget
from . import icons as app_icons
from .dashboard import Dashboard
from .widgets import GridView, StripChart, TableEditor


def _settings() -> QSettings:
    from .settings import open_settings     # TSMEC_SETTINGS (.ini, tests) or Pentatune/Pentatune
    return open_settings()


def str_list(v) -> list[str]:
    """A QSettings list value: a one-item list comes back as a plain string, and none as None."""
    if not v:
        return []
    return [v] if isinstance(v, str) else [str(x) for x in v]


# ---------------------------------------------------------------- Tune

class TuneTab(QWidget):
    findings_changed = Signal(list)
    edited = Signal()
    table_shown = Signal(str)            # a table opened in the editor (the help pane follows it)
    point_selected = Signal(str, int)    # one curve point picked (the log highlights its samples)

    def __init__(self):
        super().__init__()
        self.cal: CalFile | None = None
        self.dirty = False
        self.ed: TableEditor | None = None
        self.live: dict | None = None        # last logged sample, for the table cursor
        self.trace: dict[str, int] = {}      # table -> point the Ostrich saw read
        self.items: dict[str, QTreeWidgetItem] = {}
        split = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit(placeholderText="Search tables (short name, name or description)  Ctrl+F")
        self.search.textChanged.connect(self._filter)
        self.changed_only = QCheckBox("Changed only")
        self.changed_only.setToolTip("Show only tables that differ from the saved file")
        self.changed_only.toggled.connect(lambda _: self._filter(self.search.text()))
        srow = QHBoxLayout()
        srow.addWidget(self.search, 1)
        srow.addWidget(self.changed_only)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Table", "What it is", "Value"])
        self.tree.setColumnWidth(0, 150)
        self.tree.setColumnWidth(1, 220)
        self.tree.setColumnWidth(2, 260)
        self.tree.setColumnHidden(2, True)     # View > Value column; the value is in each tooltip
        self.tree.currentItemChanged.connect(self._select)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        ll.addLayout(srow)
        ll.addWidget(self.tree)
        self.saved: CalFile | None = None    # the file as last saved, for "what changed"
        self.history: list[str] = []         # back / forward through what was opened
        self.hpos = -1
        self._navigating = False
        self.simple = False                  # Simple view: hide tables the firmware never reads
        self.notes: dict[str, str] = {}      # per-table notes, from <tune>.notes.json
        self.follow = "off"                  # follow mode: "fuel" / "spark" opens the table the ECU is using
        self.ost_values: dict | None = None  # what the connected Ostrich holds, per table (None: not connected)
        self.bin_values: dict | None = None  # the last BIN built or written, per table
        pm = QPixmap(10, 10)
        pm.fill(QColor("#f2994a"))
        self._dot = QIcon(pm)
        self.editor = QScrollArea()
        self.editor.setWidgetResizable(True)
        self.editor.setWidget(QLabel("Open a calibration (.mpt or .tpl) to start."))
        self.pinned = QTabWidget()            # tables kept open beside the main editor
        self.pinned.setTabsClosable(True)
        self.pinned.tabCloseRequested.connect(self._unpin)
        self.pinned.hide()
        split.addWidget(left)
        split.addWidget(self.editor)
        split.addWidget(self.pinned)
        split.setSizes([330, 1000, 0])
        self.split = split
        QVBoxLayout(self).addWidget(split)

    def load(self, path: str):
        self.set_cal(CalFile.load(path))

    def set_cal(self, cal: CalFile, dirty: bool = False):
        if cal is not self.cal:
            from ..cal import editstate, locks, tablenotes
            self.notes = tablenotes.load(cal.path)
            locks.load(cal)
            lb = editstate.last_bin(cal)
            self.bin_values = lb[0] if lb else None
            self.ost_values = None
            self._load_saved(cal)
            self.history, self.hpos = [], -1
            while self.pinned.count():
                self._unpin(0)
        self.cal = cal
        self.dirty = dirty
        self.groups = meta.group_descriptions(cal)
        self.tree.clear()
        self.items.clear()
        groups: dict[tuple, QTreeWidgetItem] = {}
        for t in self.cal.tables:
            parent = self.tree.invisibleRootItem()
            for depth in range(len(t.path)):
                key = tuple(t.path[:depth + 1])
                if key not in groups:
                    groups[key] = QTreeWidgetItem(parent, [t.path[depth]])
                    groups[key].setFirstColumnSpanned(True)
                    gpath = "\\".join(t.path[:depth + 1]).replace(" ", "_") + "\\"
                    desc = self.groups.get(gpath) or self.groups.get(gpath.replace("_", " "))
                    if desc:
                        groups[key].setToolTip(0, desc)
                        groups[key].setData(0, Qt.UserRole + 1, desc)
                parent = groups[key]
            it = QTreeWidgetItem(parent, [t.cname, names.display_name(t), ""])
            it.setData(0, Qt.UserRole, t.cname)
            self.items[t.cname] = it
            self._set_summary(t.cname)
            if names.unused(t):
                it.setText(1, names.display_name(t) + "  (unused)")
            if names.description(t).basis == "name" or names.unused(t):
                it.setForeground(1, QBrush(QColor("#999")))
            self.items[t.cname] = it
        self.tree.sortItems(0, Qt.AscendingOrder)
        self._add_views()
        self._add_features()
        self.recheck()
        self.mark_changes()
        self._filter(self.search.text())

    def set_simple(self, on: bool):
        self.simple = on
        self._filter(self.search.text())

    def nav_items(self) -> list[tuple[str, str, str]]:
        """(title, kind, key) for every computed view and feature page in the tree."""
        out = []

        def walk(item):
            for i in range(item.childCount()):
                c = item.child(i)
                key = c.data(0, Qt.UserRole)
                if isinstance(key, str) and key.startswith(("view:", "feature:")):
                    out.append((c.text(0), "View" if key.startswith("view:") else "Feature", key))
                walk(c)
        walk(self.tree.invisibleRootItem())
        return out

    def _add_views(self):
        """A "Computed views" branch: built-ins plus the tune's views.yaml."""
        from ..cal import views as V
        self.views, err = V.load_views(self.cal)
        self.view_eval = V.Evaluator(self.cal)
        root = QTreeWidgetItem(["Computed views"])
        root.setToolTip(0, "Grids worked out from several tables. Read only; edit the source tables.")
        self.tree.insertTopLevelItem(0, root)
        root.setFirstColumnSpanned(True)
        self._view_root = root   # PySide doesn't take ownership here; without this, gc deletes the branch
        groups = {}
        for v in self.views:
            parent = groups.get(v.group)
            if parent is None:
                parent = groups[v.group] = QTreeWidgetItem(root, [v.group])
                parent.setFirstColumnSpanned(True)
            it = QTreeWidgetItem(parent, [v.name, "Computed view"])
            it.setData(0, Qt.UserRole, "view:" + v.id)
            it.setToolTip(0, v.expression)
        edit = QTreeWidgetItem(root, ["Edit my views (views.yaml)..."])
        edit.setData(0, Qt.UserRole, "views:edit")
        if err:
            edit.setText(1, "error")
            edit.setToolTip(0, err)
            edit.setForeground(0, QBrush(QColor("#d64545")))

    def _add_features(self):
        """A "Firmware features" branch: one page per feature (launch, anti-lag, ...)."""
        from ..cal import firmware_features as ff
        root = QTreeWidgetItem(["Firmware features"])
        root.setToolTip(0, "Each feature's tables and option bits on one page, described from the firmware")
        self.tree.insertTopLevelItem(1, root)
        self._feature_root = root
        root.setFirstColumnSpanned(True)
        for f in ff.features(self.cal):
            if not f.tables and not f.bits:
                continue
            it = QTreeWidgetItem(root, [f.title, "Feature page"])
            it.setData(0, Qt.UserRole, "feature:" + f.key)

    def _open_feature(self, key: str):
        from .tools7 import FeaturePage
        page = FeaturePage(self.cal, key)
        page.jump.connect(self.show_table)
        page.changed.connect(self._changed)
        self.editor.setWidget(page)
        self.ed = None

    # ----- what changed since the last save -----
    def _load_saved(self, cal: CalFile):
        try:
            self.saved = CalFile.load(cal.path) if cal.path and Path(cal.path).exists() else None
        except Exception:   # a file that changed on disk under us: no comparison
            self.saved = None

    def mark_saved(self):
        """After a save: the file on disk is the new baseline."""
        self._load_saved(self.cal)
        self.mark_changes()
        if self.ed:
            self._open_editor(self.ed.t.cname)

    def changed_tables(self) -> list[str]:
        if not self.cal or not self.saved:
            return []
        out = []
        for t in self.cal.tables:
            s = self.saved.by_name.get(t.cname)
            if s is None or [d.value for d in s.data] != [d.value for d in t.data]:
                out.append(t.cname)
        return out

    def where(self) -> dict:
        """Per table: is this edit missing from the file, the Ostrich, the last BIN (cal/editstate.py)."""
        from ..cal import editstate
        if not self.cal:
            return {}
        return editstate.where(self.items, set(self.changed_tables()),
                               editstate.differing(self.cal, self.ost_values) if self.ost_values else None,
                               editstate.differing(self.cal, self.bin_values) if self.bin_values else None)

    BADGES = (("file", " ●", "not saved to the file"), ("ostrich", " ⇡", "not on the Ostrich yet"),
              ("bin", " ◇", "not in the last BIN"))

    def mark_changes(self):
        from ..cal import startup
        changed = set(self.changed_tables())
        where = self.where()
        lk = getattr(self.cal, "locks", {}) if self.cal else {}
        for n, it in self.items.items():
            f = it.font(0)
            f.setBold(n in changed)
            for col in (0, 1, 2):
                it.setFont(col, f)
            w = where.get(n)
            marks = "".join(m for key, m, _ in self.BADGES if w and getattr(w, key))
            it.setText(0, n + marks + (" 🔒" if lk.get(n) else "") + (" 🔑" if startup.when_read(n) == "key" else "")
                       + (" 📝" if self.notes.get(n) else ""))
            tip = [w.text()] if w and (self.ost_values or self.bin_values or w.file) else []
            if startup.when_read(n):
                tip.append(startup.note(n))
            extra = "".join(f"<br>{escape(x)}" for x in tip)
            it.setData(0, Qt.UserRole + 3, extra)
            base = it.data(0, Qt.UserRole + 2) or ""
            for col in (0, 1, 2):
                it.setToolTip(col, base + extra)
        if self.ed and self.ed.t.cname in where:
            self.ed.set_where(where[self.ed.t.cname].text())
        self.changed_only.setText(f"Changed only ({len(changed)})" if changed else "Changed only")
        if self.changed_only.isChecked():
            self._filter(self.search.text())

    # ----- navigation: back / forward, recent, favourites, pinned -----
    def _remember(self, key: str):
        if self._navigating or not key:
            return
        if 0 <= self.hpos < len(self.history) and self.history[self.hpos] == key:
            return
        crash.crumb(f"opened {key}")
        self.history = self.history[:self.hpos + 1] + [key]
        self.hpos = len(self.history) - 1
        if not key.startswith(("view", "feature")):
            s = _settings()
            recent = [k for k in str_list(s.value("recent_tables")) if k != key]
            s.setValue("recent_tables", ([key] + recent)[:12])

    def go(self, key: str):
        """Open a table, view or feature page by its tree key."""
        def find(item):
            for i in range(item.childCount()):
                c = item.child(i)
                if c.data(0, Qt.UserRole) == key:
                    return c
                hit = find(c)
                if hit:
                    return hit
            return None
        it = self.items.get(key) or find(self.tree.invisibleRootItem())
        if it:
            self.tree.setCurrentItem(it)

    def back(self, step: int = -1):
        i = self.hpos + step
        if 0 <= i < len(self.history):
            self.hpos = i
            self._navigating = True
            try:
                self.go(self.history[i])
            finally:
                self._navigating = False

    @staticmethod
    def favourites() -> list[str]:
        return str_list(_settings().value("favourites"))

    def toggle_favourite(self, name: str):
        fav = self.favourites()
        fav = [f for f in fav if f != name] if name in fav else fav + [name]
        _settings().setValue("favourites", fav)

    def pin(self, name: str):
        if not self.cal or name not in self.cal.by_name:
            return
        for i in range(self.pinned.count()):
            if self.pinned.tabText(i) == name:
                self.pinned.setCurrentIndex(i)
                return
        ed = TableEditor(self.cal, self.cal.by_name[name], self.saved, self.notes.get(name, ""))
        ed.changed.connect(self._changed)
        ed.note_requested.connect(self.edit_note)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(ed)
        self.pinned.addTab(area, name)
        self.pinned.setCurrentWidget(area)
        if self.pinned.isHidden():
            self.pinned.show()
            w = sum(self.split.sizes())
            self.split.setSizes([int(w * 0.25), int(w * 0.4), int(w * 0.35)])

    def _unpin(self, i: int):
        w = self.pinned.widget(i)
        self.pinned.removeTab(i)
        if w:
            w.deleteLater()
        if not self.pinned.count():
            self.pinned.hide()

    def _refresh_pinned(self):
        for i in range(self.pinned.count()):
            name = self.pinned.tabText(i)
            ed = TableEditor(self.cal, self.cal.by_name[name], self.saved, self.notes.get(name, ""))
            ed.changed.connect(self._changed)
            ed.note_requested.connect(self.edit_note)
            self.pinned.widget(i).setWidget(ed)

    def _tree_menu(self, pos):
        it = self.tree.itemAt(pos)
        key = it and it.data(0, Qt.UserRole)
        if not key or key not in self.items:
            return
        from PySide6.QtWidgets import QMenu
        m = QMenu(self)
        fav = key in self.favourites()
        m.addAction("Remove from favourites" if fav else "Add to favourites", lambda: self.toggle_favourite(key))
        m.addAction("Open beside (pin)", lambda: self.pin(key))
        m.addAction("Edit note..." if self.notes.get(key) else "Add note...", lambda: self.edit_note(key))
        if key in self.changed_tables() and self.saved and key in self.saved.by_name:
            m.addAction("Revert to saved", lambda: self._revert(key))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def _revert(self, name: str):
        from ..cal import transfer
        transfer.copy_tables(self.saved, self.cal, [name], respect_locks=False)
        self.refresh_all()

    def _summary(self, name: str) -> str:
        return describe(self.cal, self.cal.by_name[name])

    def _set_summary(self, name: str):
        """Value column and the hover tooltip (name, description, current value, note)."""
        t, it = self.cal.by_name[name], self.items[name]
        val = self._summary(name)
        it.setText(2, val)
        tip = (f"<b>{t.cname}</b> &nbsp;{escape(names.display_name(t))}<br>{escape(names.description(t).text)}"
               f"<br><br><b>Now:</b> {escape(val[:300])}")
        if self.notes.get(name):
            tip += f"<br><b>📝 Note:</b> {escape(self.notes[name])}"
        it.setData(0, Qt.UserRole + 2, tip)
        extra = it.data(0, Qt.UserRole + 3) or ""
        for col in (0, 1, 2):
            it.setToolTip(col, tip + extra)

    # ----- per-table notes -----
    def edit_note(self, name: str):
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getMultiLineText(self, f"Note for {name}",
                                                 "Kept beside the tune in a .notes.json file (MP Tuner never sees it):",
                                                 self.notes.get(name, ""))
        if ok:
            self.set_note(name, text)

    def set_note(self, name: str, text: str):
        from ..cal import tablenotes
        if not self.cal or not self.cal.path:
            return
        self.notes = tablenotes.set_note(self.cal.path, name, text)
        if name in self.items:
            self._set_summary(name)
        self.mark_changes()
        if self.ed and self.ed.t.cname == name:
            self._open_editor(name)
        self._refresh_pinned()

    # ----- follow mode -----
    def set_follow(self, kind: str):
        self.follow = kind if kind in ("fuel", "spark") else "off"
        if self.live:
            self.set_live(self.live)

    def _follow(self, sample: dict | None):
        from ..cal.cursor import follow_table
        name = follow_table(self.cal, sample, self.follow) if self.cal and self.follow != "off" else None
        if not name or (self.ed and self.ed.t.cname == name):
            return
        g = self.ed._grid if self.ed else None
        if g is not None and g.state() == QTableWidget.EditingState:
            return      # don't yank the table away while you're typing in it
        self._navigating = True
        try:
            self.go(name)
        finally:
            self._navigating = False

    def _select(self, cur, _prev):
        name = cur and cur.data(0, Qt.UserRole)
        if name and name != "views:edit":
            self._remember(name)
        if name == "views:edit":
            from .views import ViewsFileDialog
            if ViewsFileDialog(self, self.cal).exec() == QDialog.Accepted:
                self.set_cal(self.cal, self.dirty)
            return
        if name and name.startswith("view:"):
            self._open_view(name[5:])
        elif name and name.startswith("feature:"):
            self._open_feature(name[8:])
        elif name:
            self._open_editor(name)
        elif cur:
            desc = cur.data(0, Qt.UserRole + 1) or "No description for this group."
            lab = QLabel(f"<b>{cur.text(0)}</b><p>{desc}</p>")
            lab.setWordWrap(True)
            lab.setAlignment(Qt.AlignTop)
            self.editor.setWidget(lab)
            self.ed = None

    def refresh_all(self):
        """After a whole-tune change (conversion, undo of one): every summary and the open editor."""
        self.dirty = True
        for n in self.items:
            self._set_summary(n)
        cur = self.current()
        if cur and cur.startswith("view:"):
            self._open_view(cur[5:])
        elif cur and cur.startswith("feature:"):
            self._open_feature(cur[8:])
        elif cur and not cur.startswith("views:"):
            self._open_editor(cur)
        self._refresh_pinned()
        self.recheck()
        self.mark_changes()
        self.edited.emit()

    def _open_view(self, vid: str):
        from .views import ViewEditor
        v = next((v for v in self.views if v.id == vid), None)
        if v:
            self.view_eval.invalidate()
            ed = ViewEditor(self.cal, v, self.view_eval)
            ed.jump.connect(self.show_table)
            ed.applied.connect(self.refresh_all)
            self.editor.setWidget(ed)
            self.ed = None

    def _open_editor(self, name: str):
        ed = TableEditor(self.cal, self.cal.by_name[name], self.saved, self.notes.get(name, ""))
        ed.changed.connect(self._changed)
        ed.note_requested.connect(self.edit_note)
        ed.point_selected.connect(self.point_selected)
        self.editor.setWidget(ed)
        self.ed = ed
        w = self.where().get(name)
        if w:
            ed.set_where(w.text())
        self.table_shown.emit(name)
        if name in self.trace:
            ed.set_active(self.trace[name])
        elif self.live:
            ed.set_cursor(self.live)

    def set_live(self, sample: dict | None):
        """A logged sample (live or replayed): move the cursor on the open table."""
        self.live = sample
        self._follow(sample)
        if self.ed and self.ed.t.cname not in self.trace:
            self.ed.set_cursor(sample)

    def set_trace(self, active: dict[str, int]):
        """Points the Ostrich saw the ECU read; the trace wins over the logged estimate."""
        self.trace = active
        if self.ed and self.ed.t.cname in active:
            self.ed.set_active(active[self.ed.t.cname])
        for n, it in self.items.items():
            it.setIcon(0, self._dot if n in active else QIcon())

    def current(self) -> str | None:
        it = self.tree.currentItem()
        return it.data(0, Qt.UserRole) if it else None

    def show_table(self, name: str):
        it = self.items.get(name)
        if it:
            self.tree.setCurrentItem(it)

    def _changed(self, name: str):
        self.dirty = True
        if name in self.items:
            self._set_summary(name)
        self.recheck()
        self.mark_changes()
        self.edited.emit()

    def undo(self, redo: bool = False):
        if not self.cal:
            return
        names = self.cal.redo() if redo else self.cal.undo()
        if not names:
            return
        self.refresh_all()

    def recheck(self):
        findings = run_all(self.cal)
        flagged = {n for f in findings for n in f.tables}
        for n, it in self.items.items():
            it.setForeground(0, QBrush(QColor(theme.colors()["bad"])) if n in flagged else QBrush())
        self.findings_changed.emit(findings)

    def _filter(self, text: str):
        if not self.cal:
            return
        text = text.lower()
        changed = set(self.changed_tables()) if self.changed_only.isChecked() else set()
        for n, it in self.items.items():
            t = self.cal.by_name[n]
            hit = (not text or text in n.lower() or text in t.lname.lower() or text in t.desc.lower()
                   or text in names.display_name(t).lower() or text in names.description(t).text.lower())
            if hit and self.changed_only.isChecked():
                hit = n in changed
            if hit and self.simple and names.unused(t) and text != n.lower():
                hit = False
            it.setHidden(not hit)
            p = it.parent()
            while p and hit:
                p.setHidden(False)
                p.setExpanded(bool(text) or self.changed_only.isChecked())
                p = p.parent()

        def tidy(item) -> bool:      # hide groups left with nothing visible in them
            if item.childCount() == 0:
                return not item.isHidden()
            vis = [tidy(item.child(i)) for i in range(item.childCount())]
            any_vis = any(vis)
            if item is not root:
                item.setHidden(not any_vis)
            return any_vis
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            top = root.child(i)
            if top.data(0, Qt.UserRole) is None and top.text(0) not in ("Computed views", "Firmware features"):
                tidy(top)


# ---------------------------------------------------------------- Log

class _Pump(QObject):
    sample = Signal(float, dict)
    failed = Signal(str)
    stopped = Signal()


SIM = "Simulated data"
HW_THREADED_ENV = "TSMEC_HW_THREADED"     # GUI hardware worker mode; unset is enabled (S7 slice 7)
_HW_THREADED_TRUE = frozenset(("1", "true", "yes", "on"))
_HW_THREADED_FALSE = frozenset(("0", "false", "no", "off"))


def _hw_threaded_enabled(raw: str | None) -> bool:
    """Return the GUI hardware-mode choice, keeping invalid values on the inline path.

    Unset is the new threaded default. Explicit false values retain the synchronous
    path, and an unrecognised value follows the old exact-``1`` convention rather
    than accidentally enabling worker-owned hardware traffic.
    """
    if raw is None:
        return True
    value = raw.strip().lower()
    if value in _HW_THREADED_TRUE:
        return True
    if value in _HW_THREADED_FALSE:
        return False
    return False


HW_SHUTDOWN_MS = 5000
HW_CLOSE_WAIT_MS = 15_000
S6_MIXED_ROM_NOTE = ("The Ostrich may hold a mix of old and new bytes and its checksum is probably bad: the car would "
                     "set code 53 or run mixed code. Reconnect and write the full BIN again before key-on.")
# Ostrich menu entries that need the bulk commands (S7 slice 5): off when threaded. The trace, PANIC, Back to the
# working bank and A/B run on the worker since slice 4b.
_THREADED_OFF = ()
# Banks (and with it the fix for a bad bank) is switched off with the flag on (S7 slice 5): the refusal texts say so
_BANKS_OFF = "Banks is switched off with TSMEC_HW_THREADED: restart Pentatune without it, then "
_BANKS_OFF_SHORT = "Banks is off with TSMEC_HW_THREADED: restart Pentatune without it, then "
_REFUSAL_KINDS = ("Superseded", "Cancelled", "Closed")      # the command never ran (`refusal` in the hw package)


@dataclass(eq=False)
class _SwitchAsk:
    """One bank switch the threaded window asked the worker for and has not heard back about yet. Compared by
    identity; the order of `MainWindow._hw_asks` is the order of the requests."""
    bank: int
    what: str               # "PANIC", "A/B swap", "Back to the working bank": the words of every message about it
    quiet: bool             # the watchdog asked: no modal box for a refusal
    panic: bool
    session: int            # the connection it was meant for
    reason: str = ""        # the watchdog's reason
_BUSY_KINDS = ("Busy", "Dropped")
LIVE_KEY = "ostrich/live"      # Ostrich > Live update on every edit, remembered between starts


class AutoTunePanel(QWidget):
    """Collects wideband AFR per fuel point from live data or a replayed log, then corrects the fuel tables."""
    applied = Signal()

    def __init__(self):
        super().__init__()
        self.at = None
        lay = QVBoxLayout(self)
        self.collect = QCheckBox("Collect from live logging")
        self.collect.setChecked(True)
        lay.addWidget(self.collect)
        row = QHBoxLayout()
        self.run_log = QPushButton("Run replayed log")
        self.run_log.setEnabled(False)
        self.apply_btn = QPushButton("Apply to tune")
        self.apply_btn.clicked.connect(self.apply)
        reset = QPushButton("Reset")
        reset.clicked.connect(self.reset)
        for b in (self.run_log, self.apply_btn, reset):
            row.addWidget(b)
        lay.addLayout(row)
        g = QHBoxLayout()
        from PySide6.QtWidgets import QDoubleSpinBox
        self.lag = QDoubleSpinBox()
        self.lag.setRange(0, 2)
        self.lag.setSingleStep(0.05)
        self.lag.setValue(0.2)
        self.lag.setSuffix(" s")
        self.lag.setToolTip("Wideband delay: each AFR reading is matched to the conditions this long before it")
        self.spread = QDoubleSpinBox()
        self.spread.setRange(0.1, 5)
        self.spread.setSingleStep(0.1)
        self.spread.setValue(1.0)
        self.spread.setToolTip("Hold back a point whose AFR readings scatter more than this (std dev, AFR)")
        for w in (QLabel("WB lag"), self.lag, QLabel("Max scatter"), self.spread):
            g.addWidget(w)
        g.addStretch(1)
        lay.addLayout(g)
        f = QHBoxLayout()
        from ..analysis import filters
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter, e.g. abs(slope(TPSV, 0.3)) < 0.5 and COOL > 170")
        self.preset = QComboBox()
        self.preset.addItem("Presets...", "")
        for k, v in filters.PRESETS.items():
            self.preset.addItem(k, v)
        self.preset.activated.connect(self._preset)
        f.addWidget(self.filter, 1)
        f.addWidget(self.preset)
        lay.addLayout(f)
        for w in (self.lag, self.spread):
            w.valueChanged.connect(self._rebuild)
        self.filter.editingFinished.connect(self._rebuild)
        self._cal = None
        self._buf: list[dict] = []
        self._log_mask = None
        self.status = QLabel("Open a calibration to auto tune.")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Throttle, MAP abs", "Samples", "AFR", "Target", "Fuel"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        lay.addWidget(self.table)
        self._shown = 0

    def _preset(self, i: int):
        text = self.preset.itemData(i)
        if text:
            cur = self.filter.text().strip()
            self.filter.setText(f"{cur} and {text}" if cur else text)
            self._rebuild()
        self.preset.setCurrentIndex(0)

    def _accept(self, row: dict) -> bool:
        """The filter for one row: from the whole replayed log, or live from the last few seconds."""
        if self._log_mask is not None:
            return self._log_mask(row)
        if not self._filter:
            return True
        try:
            return self._filter.mask(self._buf, [r["t"] for r in self._buf])[-1]
        except Exception:
            return False

    def _rebuild(self, *_):
        from ..analysis.filters import FilterError, compile_filter
        self._filter = None
        text = self.filter.text().strip()
        if text:
            try:
                self._filter = compile_filter(text)
                self.filter.setStyleSheet("")
            except FilterError as e:
                self.filter.setStyleSheet("color:#d64545")
                self.filter.setToolTip(str(e))
        self.set_cal(self._cal)

    def run_rows(self, rows: list[dict]):
        """Feed a whole replayed log, with the filter evaluated over the log."""
        from ..analysis.filters import FilterError, row_filter
        if not self.at:
            return
        text = self.filter.text().strip()
        try:
            self._log_mask = row_filter(text, [rows]) if text else None
        except FilterError as e:
            QMessageBox.warning(self, "Filter", str(e))
            return
        try:
            for r in rows:
                self.feed(r, live=False)
        finally:
            self._log_mask = None
        self.refresh()

    def set_cal(self, cal):
        from ..cal.autotune import AutoTune
        self._cal = cal
        if not hasattr(self, "_filter"):
            self._filter = None
        try:
            self.at = AutoTune(cal, lag=self.lag.value(), max_spread=self.spread.value(),
                               accept=self._accept) if cal else None
            from .livedata import STORE
            STORE.autotune = self.at        # the fuel table editors show its cells
        except (KeyError, ValueError) as e:  # a cal without fuel targets
            self.at = None
            self.status.setText(f"Auto tune unavailable for this calibration: {e}")
            return
        self.refresh()

    def feed(self, row: dict, live: bool = True):
        if self.at and (self.collect.isChecked() or not live):
            if live:
                import time
                row = dict(row, t=row.get("t", time.monotonic()))
                if self._filter:
                    self._buf = [r for r in self._buf if r["t"] >= row["t"] - 5] + [row]
            self.at.feed(row)
            self._shown += 1
            if self._shown % 20 == 0:
                self.refresh()

    def refresh(self):
        at = self.at
        if not at:
            return
        why = ", ".join(f"{k} {v}" for k, v in sorted(at.skipped.items(), key=lambda kv: -kv[1])[:3])
        ready = at.ready()
        noisy = at.noisy()
        self.status.setText(f"{at.used} of {at.seen} samples used" + (f" (skipped: {why})" if why else "") +
                            f". {len(ready)} point(s) have {at.min_samples}+ samples. Corrections are capped at "
                            f"±{at.limit * 100:.0f}% per Apply; warm engine and steady throttle only." +
                            (f" {len(noisy)} point(s) held back: AFR too scattered." if noisy else ""))
        rows = [c for c in at.cells.values() if c.samples]
        rows.sort(key=lambda c: (list(fuel_tables()).index(c.which), c.point))
        self.table.setRowCount(len(rows))
        for i, c in enumerate(rows):
            f = c.factor
            vals = (f"{c.which.title()} {c.map_abs:.1f} psi", str(c.samples), f"{c.measured:.2f}",
                    f"{c.target:.2f}", f"{(f - 1) * 100:+.1f}%")
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c.samples < at.min_samples:
                    it.setForeground(QBrush(QColor("#999")))
                elif j == 4 and abs(f - 1) > 0.05:
                    it.setForeground(QBrush(QColor("#d64545")))
                self.table.setItem(i, j, it)
        self.apply_btn.setEnabled(bool(ready))

    before_apply = None     # the main window keeps a restore point first; False stops the apply

    def apply(self):
        if not self.at:
            return
        if self.before_apply and self.at.ready() and not self.before_apply():
            return      # no restore point and the user chose not to go on without one
        n = self.at.apply()
        self.refresh()
        if n:
            self.applied.emit()
            self.status.setText(f"Applied corrections to {n} fuel point(s) as one undo step. Log again and repeat "
                                "until the corrections are small.")

    def reset(self):
        if self.at:
            self.at.reset()
            self.refresh()


def fuel_tables():
    from ..cal.fuel import TABLES
    return TABLES


class LogTab(QWidget):
    """MP Scan's job: live gauges and charts from the ECU, recording, and replay of a saved log."""
    sample_seen = Signal(dict)
    GAUGES = (("RPM", "rpm", 0, 8000), ("BOOST", "psi", -15, 30), ("AFRatio", "AFR", 10, 18),
              ("FINADV", "deg", -10, 45), ("WGDC", "%", 0, 100), ("KNOCK", "deg", 0, 10))
    # more channels the dashboard can show (anything else logged is added with a 0-100 range)
    EXTRA = (("COOL", "degF", -40, 260), ("MAP", "psi", 0, 45), ("BARO", "psi", 10, 16), ("TPSV", "V", 0, 5),
             ("VEHSPD", "mph", 0, 160), ("WBAFR", "AFR", 10, 18), ("BATTV", "V", 8, 16))

    def __init__(self, asm_path):
        super().__init__()
        self.asm_path = asm_path      # callable returning the ASM path or ""
        self.map_bar = 2.0
        self.afr = (10.0, 20.0)
        self.overboost: float | None = None
        self.cal: CalFile | None = None
        self.notes_getter = lambda: {}          # table notes for pull packs (set by the main window)
        self.known_good_getter = lambda: False
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.port = QComboBox()
        self.port.setMinimumWidth(180)
        refresh = QPushButton("Refresh ports")
        refresh.clicked.connect(self.refresh_ports)
        pickb = QPushButton("Channels...")
        pickb.clicked.connect(self.pick_channels)
        self.record = QCheckBox("Record to file")
        self.btn = QPushButton("Start")
        self.btn.clicked.connect(self.toggle)
        replay = QPushButton("Replay log...")
        replay.clicked.connect(self.open_replay)
        mark = QPushButton("Marker (M)")
        mark.setToolTip("Mark this moment in the log, with an optional note (recording or replay)")
        mark.setShortcut("M")
        mark.clicked.connect(self.add_marker)
        from ..logger.rolling import PROFILES, Rolling, WotTrigger
        self.profile = QComboBox()
        self.profile.setToolTip("Channel profile: a named set of channels to log (takes effect at the next Start)")
        self._fill_profiles()
        self.profile.activated.connect(self._pick_profile)
        for w in (QLabel("Source"), self.port, refresh, pickb, self.profile, self.record, self.btn, mark):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(replay)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        self.rolling = Rolling(600)
        self.save_last = QPushButton("Save last 10 min")
        self.save_last.setToolTip("The last 10 minutes are always kept while logging, recording or not: save them "
                                  "as a log after something happened")
        self.save_last.clicked.connect(self._save_last_clicked)   # clicked(bool) would arrive as `path`
        self.wot = QCheckBox("WOT trigger")
        self.wot.setToolTip("At full throttle (TPS 4.0 V+): mark the recording, or if not recording, save the pull "
                            "(with 5 s before it) to the reports folder. Re-arms when the throttle is closed and "
                            "rpm is below 2000.")
        self.wot.setChecked(_settings().value("log/wot_trigger", False) in (True, "true"))
        self.wot.toggled.connect(lambda on: _settings().setValue("log/wot_trigger", on))
        self.trigger = WotTrigger()
        self.pull_writer: LogWriter | None = None
        self.reconnect = QCheckBox("Reconnect if the link drops")
        self.reconnect.setToolTip("If the logger cable or ECU drops out, keep trying every 3 s (up to a minute) and "
                                  "carry on in the same recording")
        self.reconnect.setChecked(_settings().value("log/reconnect", True) not in (False, "false"))
        self.reconnect.toggled.connect(lambda on: _settings().setValue("log/reconnect", on))
        for w in (self.save_last, self.wot, self.reconnect):
            row2.addWidget(w)
        row2.addStretch(1)
        lay.addLayout(row2)
        self.PROFILES = PROFILES
        self.replay_bar = QWidget()
        rb = QHBoxLayout(self.replay_bar)
        rb.setContentsMargins(0, 0, 0, 0)
        self.play = QPushButton("Play")
        self.play.clicked.connect(self._play)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.valueChanged.connect(self._show_at)
        self.cursor = QLabel()
        self.marks = QComboBox()
        self.marks.setToolTip("Jump to a marker")
        self.marks.activated.connect(self._jump_mark)
        for w in (self.play, self.slider, self.cursor, self.marks):
            rb.addWidget(w)
        rb.setStretch(1, 1)
        self.replay_bar.hide()
        lay.addWidget(self.replay_bar)
        from .ui15 import HitBar
        self.hitbar = HitBar()
        self.hitbar.jump.connect(lambda i: self.slider.setValue(i))
        self.hitbar.range_changed.connect(self._range)
        self.hits_label = QLabel("Select a curve point in the Tune tab to see the samples that used it; drag "
                                 "across this bar to pick a time range (double-click clears it).")
        self.hits_label.setStyleSheet("color: gray")
        self.hits_label.setWordWrap(True)
        self.next_hit = QPushButton("Next hit")
        self.next_hit.clicked.connect(self._next_hit)
        self.next_hit.setEnabled(False)
        hb = QHBoxLayout()
        hb.addWidget(self.hits_label, 1)
        hb.addWidget(self.next_hit)
        self.hits_box = QWidget()
        hv = QVBoxLayout(self.hits_box)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.addWidget(self.hitbar)
        hv.addLayout(hb)
        self.hits_box.hide()
        lay.addWidget(self.hits_box)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.status = QLabel("")
        lay.addWidget(self.status)
        self.banner = QLabel("")
        self.banner.setStyleSheet("background:#d64545;color:white;font-weight:bold;padding:6px;border-radius:4px")
        self.banner.setWordWrap(True)
        self.banner.hide()
        self.banner_timer = QTimer(self)
        self.banner_timer.setSingleShot(True)
        self.banner_timer.timeout.connect(self.banner.hide)
        lay.addWidget(self.banner)
        self.dash = Dashboard()
        self.dash.setToolTip("Right-click a gauge to change its channel, range, warning or style; "
                             "the layout is saved")
        self.dash.set_channels(self.GAUGES + self.EXTRA)
        self.dash.load(_settings())
        self.dash.changed.connect(lambda: self.dash.save(_settings()))
        lay.addWidget(self.dash)
        split = QSplitter()
        charts = QWidget()
        cl = QVBoxLayout(charts)
        self.charts = {
            "RPM": StripChart("RPM", "rpm", 0, 7000),
            "BOOST": StripChart("Boost", "psi", -15, 30),
            "AFRatio": StripChart("AFR", "", 10, 18),
            "WGDC": StripChart("WG duty", "%", 0, 100),
            "FINADV": StripChart("Spark", "deg", -10, 45),
            "KNOCK": StripChart("Knock retard", "deg", 0, 10),
        }
        for c in self.charts.values():
            cl.addWidget(c)
        self.values = QTableWidget(0, 2)
        self.values.setHorizontalHeaderLabels(["Channel", "Value"])
        self.values.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.values.setEditTriggers(QTableWidget.NoEditTriggers)
        self.autotune = AutoTunePanel()
        self.autotune.run_log.clicked.connect(self._autotune_log)
        self.watchdog = WatchdogPanel()
        self.watchdog.alarm.connect(self._alarm)
        self.boost = BoostPanel()
        self.boost.run_log.clicked.connect(lambda: self._tune_log(self.boost))
        self.knock = KnockPanel()
        self.knock.run_log.clicked.connect(lambda: self._tune_log(self.knock))
        side = QTabWidget()
        side.addTab(self.values, "Values")
        side.addTab(self.watchdog, "Alarms")
        side.addTab(self.autotune, "Fuel")
        side.addTab(self.boost, "Boost")
        side.addTab(self.knock, "Knock")
        from .tools7 import LearnedPanel
        self.learned = LearnedPanel()
        side.addTab(self.learned, "Learned")
        self.side = side
        split.addWidget(charts)
        split.addWidget(side)
        split.setSizes([760, 420])
        lay.addWidget(split, 1)
        self.src = None
        self.wb = None
        self._last_t = 0.0
        self.last_seen = 0.0     # monotonic time of the last sample, for the status light
        self.last_vals: dict = {}
        self.replay_path = ""
        self.writer: LogWriter | None = None
        self.rows: list[dict] = []
        self._rows: dict[str, int] = {}
        self._wb_missing_since: float | None = None
        self._wb_down = False
        self._retry = None            # (port, channels, attempts) while reconnecting
        self._chans = None
        self.pump = None
        self._gen = 0
        self._store_n = 0
        self.refresh_ports()

    def refresh_ports(self):
        if self.src:
            return               # the combo shows the port being logged; it's refreshed after Stop
        self.port.clear()
        self.port.addItem(SIM)
        from .. import portwatch
        for p in portwatch.comports():
            self.port.addItem(p.device)
        want = _settings().value("log_port", "")
        if want and self.port.findText(want) >= 0:
            self.port.setCurrentIndex(self.port.findText(want))

    def set_cal(self, cal: CalFile | None):
        self.cal = cal
        self.map_bar = cal.map_bar if cal else 2.0
        from ..logger.channels import afr_range
        self.afr = afr_range(cal)
        self.overboost = cal.value("MPSHFT") if cal and "MPSHFT" in cal.by_name else None
        self.charts["BOOST"].limit = self.overboost
        self.charts["BOOST"].update()
        self.dash.set_channel_warn("BOOST", self.overboost)
        self.autotune.set_cal(cal)
        self.watchdog.set_cal(cal)
        self.boost.set_cal(cal)
        self.knock.set_cal(cal)
        asm = self.asm_path()
        if asm and Path(asm).exists():
            from ..cal.tuningmode import adaptive_channels
            try:
                self.learned.set_channels(adaptive_channels(asm, self.map_bar))
            except Exception:   # an ASM the tags can't be read from: just no learned view
                self.learned.set_channels([])

    def _alarm(self, a):
        self.banner.setText(f"⚠  {a.message}")
        self.banner.show()
        self.banner_timer.start(6000)

    def _start_wideband(self) -> str:
        port, kind = _settings().value("wb_port", ""), _settings().value("wb_kind", "aem")
        if not port:
            return ""
        from ..logger.wideband import WidebandReader
        try:
            self.wb = WidebandReader(port, kind)
        except Exception as e:
            QMessageBox.warning(self, "Wideband", f"Couldn't open the wideband on {port}: {e}\nLogging without it.")
            return ""
        return f", wideband on {port}"

    def _chosen(self) -> list[str]:
        v = _settings().value("channels", "")
        return [n for n in v.split(",") if n] if isinstance(v, str) and v else list(DEFAULT_NAMES)

    def _channels(self):
        asm = self.asm_path()
        if asm and Path(asm).exists():
            return pick(load_channels(asm, self.map_bar, self.afr), self._chosen()), Path(asm).name
        return SIMULATED, None

    def pick_channels(self):
        from .dialogs import ChannelPicker
        asm = self.asm_path()
        if not asm or not Path(asm).exists():
            QMessageBox.information(self, "Channels", "Set the firmware ASM in File > Settings first: the channel "
                                                      "list comes from its ;MPScan tags.")
            return
        dlg = ChannelPicker(self, load_channels(asm, self.map_bar, self.afr), self._chosen())
        if dlg.exec() == QDialog.Accepted:
            _settings().setValue("channels", ",".join(dlg.chosen()))

    @property
    def gauges(self) -> dict:
        """Channel -> gauge widget on the dashboard (first gauge per channel)."""
        out = {}
        for slot, g in zip(self.dash.slots, self.dash.gauges):
            out.setdefault(slot.channel, g)
        return out

    def _set_names(self, names):
        known = {n for n, *_ in self.GAUGES + self.EXTRA}
        more = tuple((n, "", 0, 100) for n in names if n not in known)
        if more:
            self.dash.set_channels(self.GAUGES + self.EXTRA + more)
        self.values.setRowCount(len(names))
        for i, n in enumerate(names):
            self.values.setItem(i, 0, QTableWidgetItem(n))
            self.values.setItem(i, 1, QTableWidgetItem(""))
        self._rows = {n: i for i, n in enumerate(names)}

    def toggle(self):
        if self._retry:          # stop while reconnecting
            self._retry = None
            if self.src:
                self.src.close()        # a reconnect attempt may already be running
            self.src = None
            self._gen += 1             # its late signals are ignored
            self._finish_stop()
            return
        if self.src:
            self.src.close()
            self.btn.setEnabled(False)
            self.status.setText("Stopping...")
            return
        self._stop_replay()
        chans, asm_name = self._channels()
        if self.port.currentText() == SIM:
            self.src = SimulatedSource(chans if asm_name else SIMULATED)
            where = "simulated data"
        else:
            if not asm_name:
                QMessageBox.warning(self, "Log", "Set the firmware ASM in Settings first: channel addresses come from it.")
                return
            try:
                self.src = SerialSource(self.port.currentText(), chans)
            except Exception as e:  # port busy, missing driver, no pyserial
                QMessageBox.critical(self, "Log", f"Couldn't open {self.port.currentText()}: {e}")
                return
            where = f"{self.port.currentText()} (channels from {asm_name})"
            from .. import portwatch
            portwatch.confirm(_settings(), "log", self.port.currentText())
        where += self._start_wideband()
        names = [c.name for c in self.src.channels] + (["WBAFR"] if self.wb else [])
        self._set_names(names)
        for c in self.charts.values():
            c.set_window([])
        if self.record.isChecked():
            path, _ = QFileDialog.getSaveFileName(self, "Record log to", f"tsmec_{datetime.now():%Y%m%d_%H%M%S}.csv",
                                                  "Log (*.csv)")
            if path:
                self.writer = LogWriter(path, names, note=where)
                _settings().setValue("last_log", path)
        self.dash.clear_values()     # fresh high/low marks and no stale values from the last session
        self.rolling.clear()
        self.watchdog.dog.reset()       # t restarts at 0: old alarm times would mute the new session
        self.trigger = type(self.trigger)()
        self._chans = chans
        self.btn.setText("Stop")
        self.status.setText(f"Logging from {where}" + (f", recording to {self.writer.f.name}" if self.writer else ""))
        from . import eventlog
        from .keepawake import AWAKE
        eventlog.add("log", f"Logging started from {where}" + (f", recording to {Path(self.writer.f.name).name}"
                                                                if self.writer else ""))
        AWAKE.hold("logging")
        self._run_source()

    def _stale(self) -> bool:
        """A signal from a run that was stopped or replaced."""
        s = self.sender()
        return isinstance(s, _Pump) and getattr(s, "gen", self._gen) != self._gen

    def _run_source(self):
        self._gen += 1
        pump = _Pump()
        pump.gen = self._gen
        pump.sample.connect(self._on_sample)
        pump.failed.connect(self._on_failed)
        pump.stopped.connect(self._on_stopped)
        self.pump = pump
        src = self.src
        self._t_offset = self._last_t if self._retry else 0.0

        def run():
            try:
                for t, vals in src.samples():
                    pump.sample.emit(t, vals)
            except Exception as e:  # link errors end the session, they don't crash the app
                pump.failed.emit(str(e))
            pump.stopped.emit()
        threading.Thread(target=run, daemon=True).start()

    @staticmethod
    def _derived(vals: dict) -> dict:
        boost = vals["MAP"] - vals.get("BARO", 14.7) if "MAP" in vals else vals.get("BOOST")
        knock = max((vals[k] for k in ("RT1", "RT2", "RT3", "RT4", "PkRT") if k in vals), default=vals.get("KNOCK"))
        return {"BOOST": boost, "KNOCK": knock, "AFRatio": vals.get("WBAFR", vals.get("AFRatio"))}

    def _show_values(self, vals: dict):
        d = self._derived(vals)
        self.dash.set_values({**vals, **{k: v for k, v in d.items() if v is not None}})
        for n, v in vals.items():
            i = self._rows.get(n)
            if i is not None:
                self.values.item(i, 1).setText(f"{v:.2f}")

    def add_marker(self):
        from ..analysis import logtools
        if self.writer:
            path, t = self.writer.f.name, self._last_t
        elif self.rows:
            path, t = self.replay_path, self.rows[self.slider.value()].get("t", float(self.slider.value()))
        else:
            self.status.setText("Markers go into a log: record or replay one first.")
            return
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(self, "Marker", f"Note for t = {t:.2f} s (optional):")
        if not ok:
            return
        marks = logtools.read_markers(path)
        logtools.write_markers(path, marks + [(t, text or f"Marker {len(marks) + 1}")])
        self._fill_marks(path)
        self.status.setText(f"Marker at {t:.2f} s saved next to {Path(path).name}")

    def _fill_marks(self, path: str):
        from ..analysis import logtools
        self.marks.clear()
        ms = logtools.read_markers(path) if path else []
        self.marks.addItem(f"{len(ms)} marker(s)", None)
        for t, text in sorted(ms):
            self.marks.addItem(f"{t:.1f}s  {text}", t)

    def _jump_mark(self, i: int):
        t = self.marks.itemData(i)
        if t is None or not self.rows:
            return
        best = min(range(len(self.rows)), key=lambda k: abs(self.rows[k].get("t", k) - t))
        self.slider.setValue(best)

    def _on_sample(self, t, vals):
        if self._stale():
            return
        t += getattr(self, "_t_offset", 0.0)      # after a reconnect the recording's clock carries on
        self._last_t = t
        self.last_seen = time.monotonic()
        if self._retry:
            from . import eventlog
            eventlog.add("connect", f"Logger link back after {self._retry[2]} attempt(s)")
            self.status.setText("Link back: logging again" + (f", still recording to {self.writer.f.name}"
                                                             if self.writer else ""))
            self._retry = None
        if self.wb:
            self.wb.merge(vals)
            self._watch_wideband("WBAFR" in vals)
        if self.writer:
            self.writer.write(t, vals)
        self.rolling.add(t, vals)
        self._feed_trigger(t, vals)
        from .livedata import STORE
        STORE.recent.append(dict(vals, t=t))
        self._store_n += 1
        if self._store_n % 20 == 0:     # not len(): a full deque would emit on every sample
            STORE.changed.emit()
        derived = self._derived(vals)
        for n, c in self.charts.items():
            v = derived.get(n, vals.get(n))
            if v is not None:
                c.push(v)
        self._show_values(vals)
        self.autotune.feed(vals)
        self.boost.feed(vals)
        self.knock.feed(vals)
        self.learned.feed(vals)
        self.last_vals = vals
        self.watchdog.feed(vals, t)
        self.sample_seen.emit(vals)

    def _on_failed(self, msg):
        if self._stale():
            return
        from . import eventlog
        eventlog.add("fault", f"Logger link failed: {msg}")
        port = self.port.currentText()
        if self.reconnect.isChecked() and port != SIM and self.src is not None and self._chans:
            n = self._retry[2] if self._retry else 0
            if n >= 20:
                eventlog.add("fault", f"Gave up reconnecting the logger after {n} tries: {msg}")
                self._retry = None
                QMessageBox.warning(self, "Log stopped", f"Gave up reconnecting after {n} tries: {msg}")
                return                  # _on_stopped finishes the stop
            self._retry = (port, self._chans, n)
            self.status.setText(f"Link dropped ({msg}). Reconnecting...")
            self.banner.setText(f"⚠  Logger link dropped: reconnecting ({msg})")
            self.banner.show()
            self.banner_timer.start(6000)
            return
        QMessageBox.warning(self, "Log stopped", msg)

    def _try_reconnect(self):
        from . import eventlog
        if not self._retry:
            return
        port, chans, n = self._retry
        n += 1
        self._retry = (port, chans, n)
        try:
            self.src = SerialSource(port, chans)
        except Exception as e:
            if n >= 20:
                eventlog.add("fault", f"Gave up reconnecting the logger after {n} tries: {e}")
                self._retry = None
                self._finish_stop()
                return
            self.status.setText(f"Reconnecting to {port} (try {n}): {e}")
            QTimer.singleShot(3000, self._try_reconnect)
            return
        self._run_source()

    def _on_stopped(self):
        if self._stale():
            return
        self.src = None
        if self._retry:          # the link dropped: keep the recording open and try again
            QTimer.singleShot(3000, self._try_reconnect)
            return
        self._finish_stop()

    def _finish_stop(self):
        from . import eventlog
        from .keepawake import AWAKE
        AWAKE.release("logging")
        self._close_pull()
        if self.wb:
            self.wb.close()
            self.wb = None
        eventlog.add("log", "Logging stopped" + (f", saved {Path(self.writer.f.name).name}" if self.writer else ""))
        if self.writer:
            self.writer.close()
            msg = f"Saved {self.writer.f.name}"
            if self.cal is not None and self.cal.path:
                from ..analysis import pullpack
                try:
                    pullpack.write(self.writer.f.name, self.cal, self.notes_getter(), self.known_good_getter())
                    msg += " with the tune that was running (pull pack)"
                except OSError as e:
                    msg += f" (couldn't save the pull pack: {e})"
            self.status.setText(msg)
            self.writer = None
        else:
            self.status.setText("Stopped")
        self.btn.setText("Start")
        self.btn.setEnabled(True)

    # ----- replay -----
    def open_replay(self):
        path, _ = QFileDialog.getOpenFileName(self, "Replay log", "", "Logs (*.csv *.mpl);;All files (*)")
        if path:
            self.replay(path)

    def replay(self, path: str):
        if self.src:
            QMessageBox.information(self, "Replay", "Stop live logging first.")
            return
        _settings().setValue("last_log", path)
        try:
            _, rows = load_log(path)
        except Exception as e:
            QMessageBox.critical(self, "Couldn't read log", str(e))
            return
        if not rows:
            QMessageBox.information(self, "Replay", "That log has no rows.")
            return
        self.rows = rows
        self.replay_path = path
        self._fill_marks(path)
        from .livedata import STORE
        STORE.set_replay(rows)
        self.hitbar.set_rows(len(rows))
        self.hits_box.show()
        names = sorted({k for r in rows[:50] for k in r if k != "t"})
        self._set_names(names)
        self.series = {}
        for n in self.charts:
            self.series[n] = [self._derived(r).get(n, r.get(n)) for r in rows]
        self.replay_bar.show()
        for p in (self.autotune, self.boost, self.knock):
            p.run_log.setEnabled(True)
        self.slider.setRange(0, len(rows) - 1)
        self.slider.setValue(0)
        self._show_at(0)
        self.status.setText(f"Replaying {Path(path).name}: {len(rows)} samples. Drag the slider or press Play.")

    def _show_at(self, i: int):
        if not self.rows:
            return
        i = max(0, min(i, len(self.rows) - 1))
        for n, c in self.charts.items():
            c.set_window([v for v in self.series[n][max(0, i - 299):i + 1] if v is not None])
        r = self.rows[i]
        self._show_values(r)
        self.learned.feed(r)
        self.sample_seen.emit(r)
        t = r.get("t")
        self.cursor.setText(f"{i + 1}/{len(self.rows)}" + (f"  t={t:.2f}s" if t is not None else ""))

    def _play(self):
        if self.timer.isActive():
            self.timer.stop()
            self.play.setText("Play")
        else:
            if self.slider.value() >= self.slider.maximum():
                self.slider.setValue(0)
            self.timer.start(50)
            self.play.setText("Pause")

    def _tick(self):
        if self.slider.value() >= self.slider.maximum():
            self._play()
            return
        self.slider.setValue(self.slider.value() + 1)

    def _selected_rows(self) -> list[dict]:
        """The replayed log, or the part of it picked on the hit bar."""
        r = self.hitbar.range
        return self.rows[r[0]:r[1] + 1] if r else self.rows

    def _autotune_log(self):
        if not self.rows or not self.autotune.at:
            return
        self.autotune.run_rows(self._selected_rows())
        self.side.setCurrentWidget(self.autotune)
        from .livedata import STORE
        STORE.changed.emit()

    def _tune_log(self, panel):
        if not self.rows or not panel.tool:
            return
        for r in self._selected_rows():
            panel.feed(r, live=False)
        panel.refresh()
        self.side.setCurrentWidget(panel)

    def _stop_replay(self):
        self.timer.stop()
        self.play.setText("Play")
        self.replay_bar.hide()
        for p in (self.autotune, self.boost, self.knock):
            p.run_log.setEnabled(False)
        self.rows = []
        self.hits_box.hide()
        self.hitbar.set_rows(0)
        from .livedata import STORE
        if STORE.replay:
            STORE.set_replay([])

    # ----- round 15: rolling buffer, WOT trigger, profiles, point hits, wideband watch -----
    def _save_last_clicked(self):
        self.save_rolling()

    def save_rolling(self, path: str | None = None) -> int:
        if not self.rolling.rows:
            self.status.setText("Nothing to save yet: start logging first (the last 10 minutes are kept).")
            return 0
        if path is None:
            path, _ = QFileDialog.getSaveFileName(self, "Save the last 10 minutes as",
                                                  f"tsmec_last10_{datetime.now():%Y%m%d_%H%M%S}.csv", "Log (*.csv)")
            if not path:
                return 0
        n = self.rolling.save(path, note="last 10 minutes (rolling buffer)")
        from . import eventlog
        eventlog.add("log", f"Saved the last {self.rolling.span() / 60:.1f} min ({n} samples) to {Path(path).name}")
        self.status.setText(f"Saved {n} samples to {path}")
        return n

    def _feed_trigger(self, t: float, vals: dict):
        if not self.wot.isChecked():
            return
        ev = self.trigger.feed(vals)
        if self.pull_writer and ev is None:
            self.pull_writer.write(t, vals)
        if ev == "start":
            from . import eventlog
            n = self.trigger.pulls
            if self.writer:
                from ..analysis import logtools
                path = self.writer.f.name
                logtools.write_markers(path, logtools.read_markers(path) + [(t, f"WOT pull {n}")])
                self.status.setText(f"WOT pull {n} marked at {t:.1f} s")
                eventlog.add("log", f"WOT pull {n} marked at {t:.1f} s")
            else:
                from ..hwcheck import reports_dir
                d = reports_dir() / "pulls"
                d.mkdir(exist_ok=True)
                path = d / f"pull_{datetime.now():%Y%m%d_%H%M%S}_{n}.csv"
                self.pull_writer = LogWriter(path, list(self.rolling.names), note=f"WOT pull {n} (trigger)")
                for r in self.rolling.since(t - 5):      # 5 s before the pull
                    self.pull_writer.write(r["t"], {k: v for k, v in r.items() if k != "t"})
                self.status.setText(f"WOT pull {n}: saving to {path.name}")
                eventlog.add("log", f"WOT pull {n}: saving to {path.name}")
        elif ev == "rearm":
            self._close_pull()

    def _close_pull(self):
        if self.pull_writer:
            self.pull_writer.close()
            self.status.setText(f"Pull saved: {self.pull_writer.f.name}")
            self.pull_writer = None

    def _watch_wideband(self, ok: bool):
        from . import eventlog
        now = time.monotonic()
        if ok:
            self._wb_missing_since = None
            if self._wb_down:
                self._wb_down = False
                eventlog.add("wideband", "Wideband readings back")
            return
        if self._wb_missing_since is None:
            self._wb_missing_since = now
        elif not self._wb_down and now - self._wb_missing_since > 2.0:
            self._wb_down = True
            eventlog.add("wideband", "Wideband dropout: no reading for 2 s")
            self.banner.setText("⚠  Wideband dropout: no AFR reading. Trying to reopen it.")
            self.banner.show()
            self.banner_timer.start(6000)
        if self._wb_down and self.wb is not None and not self.wb.alive and now - self._wb_missing_since > 5.0:
            self._wb_missing_since = now      # try again in 5 s if this fails
            port = self.wb.port
            try:
                self.wb.close()
            except Exception:       # the dropped adapter may refuse to close; the reopen just below reports its own failure
                pass
            from ..logger.wideband import WidebandReader
            try:
                self.wb = WidebandReader(_settings().value("wb_port", "") or port, _settings().value("wb_kind", "aem"))
                eventlog.add("connect", "Wideband reopened")
            except Exception as e:
                eventlog.add("wideband", f"Couldn't reopen the wideband: {e}")

    def _fill_profiles(self):
        self.profile.clear()
        self.profile.addItem("Channels: custom", None)
        from ..logger.rolling import PROFILES
        s = _settings()
        saved = {k[len("profiles/"):]: str_list(s.value(k)) for k in s.allKeys() if k.startswith("profiles/")}
        for name, chans in {**PROFILES, **saved}.items():
            self.profile.addItem(f"Profile: {name}", chans)
        self.profile.addItem("Save current channels as a profile...", "save")
        cur = self._chosen()
        for i in range(self.profile.count()):
            if self.profile.itemData(i) == cur:
                self.profile.setCurrentIndex(i)

    def _pick_profile(self, i: int):
        data = self.profile.itemData(i)
        if data == "save":
            from PySide6.QtWidgets import QInputDialog
            name, ok = QInputDialog.getText(self, "Channel profile", "Name for the current channel set:")
            if ok and name.strip():
                _settings().setValue(f"profiles/{name.strip()}", self._chosen())
            self._fill_profiles()
            return
        if data:
            self.set_profile(data)

    def set_profile(self, chans: list[str]):
        _settings().setValue("channels", ",".join(chans))
        self.status.setText(f"Channel profile set ({len(chans)} channels); it applies at the next Start.")

    def show_hits(self, table: str, point: int) -> list[int]:
        """Mark the replayed samples where the ECU used this curve point the most."""
        if not self.rows or not self.cal or table not in self.cal.by_name:
            return []
        from ..cal import cursor
        t = self.cal.by_name[table]
        hits = cursor.point_hits(t, self.rows, point)
        self.hitbar.set_hits(hits)
        self._hits = hits
        self.next_hit.setEnabled(bool(hits))
        if hits:
            span = [self.rows[i].get("t", i) for i in (hits[0], hits[-1])]
            self.hits_label.setText(f"{len(hits)} samples used point {point + 1} of {table} the most "
                                    f"(t {span[0]:.1f} to {span[1]:.1f} s). Next hit jumps to them.")
        else:
            self.hits_label.setText(f"No samples in this log used point {point + 1} of {table}.")
        return hits

    def _next_hit(self):
        hits = getattr(self, "_hits", [])
        if hits:
            cur = self.slider.value()
            self.slider.setValue(next((i for i in hits if i > cur), hits[0]))

    def _range(self, r):
        from .livedata import STORE
        STORE.set_range(r)
        if r:
            a, b = (self.rows[i].get("t", i) for i in r)
            self.hits_label.setText(f"Range t {a:.1f} to {b:.1f} s ({r[1] - r[0] + 1} samples): Run replayed log "
                                    "(Fuel, Boost, Knock) and the editor's log scatter use only this part.")
        else:
            self.hits_label.setText("Range cleared: the whole log is used.")


# ---------------------------------------------------------------- Analyze

class AnalyzeTab(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        b = QPushButton("Open log...")
        b.clicked.connect(self.open_log)
        self.label = QLabel("Open a suite log or any CSV with RPM, MAP and AFR columns.")
        row.addWidget(b)
        row.addWidget(self.label)
        row.addStretch(1)
        lay.addLayout(row)
        split = QSplitter(Qt.Vertical)
        self.summary = QPlainTextEdit(readOnly=True)
        self.summary.setMaximumHeight(140)
        self.grid = GridView("{:.1f}", "Mean AFR")
        self.dyno = DynoView()
        views = QTabWidget()
        views.addTab(self.grid, "AFR by rpm and boost")
        views.addTab(self.dyno, "Dyno")
        from .loganalysis import HistogramPanel, LogCompare
        self.hist = HistogramPanel()
        self.compare = LogCompare()
        views.addTab(self.hist, "Histogram")
        views.addTab(self.compare, "Compare logs")
        self.views = views
        split.addWidget(self.summary)
        split.addWidget(views)
        lay.addWidget(split)

    def open_log(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open log", "", "Logs (*.csv *.mpl);;All files (*)")
        if path:
            self.load(path)

    def load(self, path: str):
        try:
            header, rows = load_log(path)
        except Exception as e:
            QMessageBox.critical(self, "Couldn't read log", str(e))
            return
        rep = analyze(rows)
        self.dyno.set_rows(rows)
        self.hist.set_rows(rows)
        self.compare.set_rows(rows, path)
        self.label.setText(f"{Path(path).name}  ·  {rep.samples} samples")
        self.summary.setPlainText("\n".join(format_report(rep).split("\n\n")[0:1]))
        used_i = sorted({i for i, _ in rep.cells})
        used_j = sorted({j for _, j in rep.cells}, reverse=True)
        if not used_i:
            self.grid.clear()
            return
        ri = {i: k for k, i in enumerate(used_i)}
        cj = {j: k for k, j in enumerate(used_j)}
        vals, tips = {}, {}
        for (i, j), c in rep.cells.items():
            if c.afr_mean is None:
                continue
            vals[(ri[i], cj[j])] = c.afr_mean
            tips[(ri[i], cj[j])] = (f"{c.n} samples, AFR {c.afr_min:.1f} to {c.afr_max:.1f}, "
                                    f"knock up to {c.knock_max:.1f}°")
        z = [[vals.get((r, c)) for c in range(len(used_j))] for r in range(len(used_i))]
        self.grid.set_grid([f"{rep.rpm_bins[i]:.0f} rpm" for i in used_i],
                           [f"{rep.boost_bins[j]:+.0f} psi" for j in used_j], z, tips)


# ---------------------------------------------------------------- dialogs

class SettingsDialog(QDialog):
    KEYS = (("asm", "Firmware ASM", "Assembly (*.asm)"), ("asx", "ASxxxx folder (as6811, aslink)", None),
            ("out", "Build output folder", None))

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(620)
        s = _settings()
        form = QFormLayout(self)
        self.edits = {}
        for key, label, filt in self.KEYS:
            e = QLineEdit(s.value(key, ""))
            b = QPushButton("Browse...")
            b.clicked.connect(lambda _=False, e=e, filt=filt, label=label: self._browse(e, filt, label))
            row = QHBoxLayout()
            row.addWidget(e)
            row.addWidget(b)
            form.addRow(label, row)
            self.edits[key] = e
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def _browse(self, edit, filt, label):
        if filt:
            p, _ = QFileDialog.getOpenFileName(self, label, edit.text(), filt)
        else:
            p = QFileDialog.getExistingDirectory(self, label, edit.text())
        if p:
            edit.setText(p)

    def _save(self):
        s = _settings()
        for k, e in self.edits.items():
            s.setValue(k, e.text().strip())
        self.accept()


class CompareDialog(QDialog):
    jump = Signal(str)

    def __init__(self, parent, a: CalFile, b: CalFile):
        super().__init__(parent)
        self.setWindowTitle(f"Compare: {a.path.name}  vs  {b.path.name}")
        self.resize(1000, 600)
        rows = diff(a, b)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"{len(rows)} table(s) differ. Double-click a row to open it."))
        t = QTableWidget(len(rows), 4)
        t.setHorizontalHeaderLabels(["Table", "This tune", "Other tune", "Status"])
        t.setEditTriggers(QTableWidget.NoEditTriggers)
        for i, r in enumerate(rows):
            for j, v in enumerate((r.cname, r.a, r.b, r.status)):
                it = QTableWidgetItem(v)
                it.setToolTip(f"{r.lname}\n{v}")
                t.setItem(i, j, it)
        t.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        t.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        t.cellDoubleClicked.connect(lambda i, _j: self.jump.emit(rows[i].cname))
        lay.addWidget(t)


class _PortPump(QObject):
    done = Signal(object, object)    # (roles before the scan, Scan)


class _BuildPump(QObject):
    done = Signal(object, str)


# ---------------------------------------------------------------- window

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.resize(1240, 800)
        self.settings = _settings()
        self.tune = TuneTab()
        self.log = LogTab(lambda: self.settings.value("asm", ""))
        self.analyze = AnalyzeTab()
        self.tabs = QTabWidget()
        self.tabs.addTab(self.tune, "Tune")
        self.tabs.addTab(self.log, "Log")
        self.tabs.addTab(self.analyze, "Analyze")
        self.emu = EmulatorTab(lambda: self.settings.value("asm", ""), lambda: self.tune.cal)
        self.tabs.addTab(self.emu, "Emulator")
        self.setCentralWidget(self.tabs)

        self.findings = QListWidget()
        self.findings.itemActivated.connect(self._jump_finding)
        self.findings.itemClicked.connect(self._jump_finding)
        self.findings.currentRowChanged.connect(self._finding_selected)
        self.fixes: list = []
        dw = QWidget()
        dl = QVBoxLayout(dw)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.addWidget(self.findings)
        fr = QHBoxLayout()
        self.fix_btn = QPushButton("Fix")
        self.fix_btn.setEnabled(False)
        self.fix_btn.setToolTip("Click a finding; if there is a safe standard fix it shows here (one undo step)")
        self.fix_btn.clicked.connect(self.fix_finding)
        self.fix_note = QLabel("Click a finding to open its table. 🔧 marks one with a one-click fix.")
        self.fix_note.setStyleSheet("color: gray")
        fr.addWidget(self.fix_btn)
        fr.addWidget(self.fix_note, 1)
        dl.addLayout(fr)
        self.dock = QDockWidget("Safety checks", self)
        self.dock.setObjectName("safety_dock")
        self.dock.setWidget(dw)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.dock)
        self.undo_panel = ui10.HistoryPanel()
        self.undo_panel.jumped.connect(lambda: (self.tune.refresh_all(), self._title()))
        self.undo_dock = QDockWidget("Undo history", self)
        self.undo_dock.setObjectName("undo_dock")
        self.undo_dock.setWidget(self.undo_panel)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.undo_dock)
        self.tabifyDockWidget(self.dock, self.undo_dock)
        from .eventlog import EventPanel
        from .helppane import HelpPane
        self.events = EventPanel()
        self.event_dock = QDockWidget("Event log", self)
        self.event_dock.setObjectName("event_dock")
        self.event_dock.setWidget(self.events)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.event_dock)
        self.tabifyDockWidget(self.dock, self.event_dock)
        self.help = HelpPane(lambda: self.settings.value("asm", ""))
        self.help.jump.connect(self.tune.show_table)
        self.help_dock = QDockWidget("Help", self)
        self.help_dock.setObjectName("help_dock")
        self.help_dock.setWidget(self.help)
        self.addDockWidget(Qt.RightDockWidgetArea, self.help_dock)
        self.help_dock.hide()
        self.tune.table_shown.connect(lambda n: self.help.show_table(self.tune.cal, n, self.tune.notes.get(n, "")))
        self.tune.point_selected.connect(self.log.show_hits)
        self.dock.raise_()
        self.tune.edited.connect(self.undo_panel.refresh)
        self.palette_box = ui10.CommandPalette(self, self.commands)
        self.log.notes_getter = lambda: dict(self.tune.notes)
        self.log.known_good_getter = self._is_known_good
        self.analyze.compare.compare_tunes.connect(self._compare_pair)
        self._live_dock()
        self.log_win = None
        self.tune.findings_changed.connect(self._show_findings)
        self.tune.edited.connect(self._title)
        for panel in (self.log.autotune, self.log.boost, self.log.knock):
            panel.applied.connect(self.tune.refresh_all)
        self.log.autotune.before_apply = lambda: self._restore_point("Before auto tune", confirm=True)
        self.log.watchdog.alarm.connect(lambda a: __import__("tsmec.app.eventlog", fromlist=["x"]).add(
            "alarm", a.message))
        self.log.sample_seen.connect(self.tune.set_live)
        self.log.watchdog.panic.connect(self.ostrich_panic)
        self.trace_map = None
        self.trace_timer = QTimer(self)
        self.trace_timer.timeout.connect(self._trace_tick)
        self.panicked = False
        self.on_b = False
        self.tune.edited.connect(lambda: self.ostrich_push(manual=False))
        # the only way this window reaches the Ostrich or a One ROM. The worker is the
        # default; explicit false values keep the legacy synchronous path (S7 slice 7).
        self._threaded = _hw_threaded_enabled(os.environ.get(HW_THREADED_ENV))
        if self._threaded:
            from ..hw.threaded import ThreadedExecutor
            executor = ThreadedExecutor()
            self.hw = HardwareService(self, executor=executor)
            executor.link_lost.connect(self._hw_link_lost)
            self.hw.busy_changed.connect(self._hw_busy_changed)
            self.hw.idle.connect(self._hw_idle)
            self.hw.progress.connect(self._hw_progressed)
            self.hw.result.connect(self._hw_ticket_result)
            self.hw.failed.connect(self._hw_ticket_failed)
            app = QApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self._hw_about_to_quit)
            # A worker QThread still running at exit aborts the process (design 8.5, 8.7). closeEvent joins it, but a
            # window that is never closed (QApplication.quit(), deleteLater(), a script that just ends) would not:
            # join it at exit as well. The complete protocol is slice 6 (open question 9).
            atexit.register(executor.shutdown, HW_SHUTDOWN_MS)
        else:
            self.hw = HardwareService(self)
        self._hw_info_now = None             # threaded: the DeviceInfo of the Connected result, None when not connected
        self._hw_gen = 0                     # bumped by connect, bind and disconnect: older results are stale
        self._hw_session = 0                 # threaded: the worker session of the current connection, 0 when none
        self._hw_asks: list[_SwitchAsk] = []  # threaded: bank switches submitted and not answered yet (Resume and A/B wait for them)
        self._panic_boxed: set[int] = set()  # threaded: the connections (worker sessions) whose lost PANIC has been put in a box
        self._bank_checked = False           # threaded: the verdicts in _bank_bad are the ones of the current bind's bank check
        self._last_polled = None             # threaded: coalesced trace polls all get one TraceHits; it is applied once
        self._poll_out = None                # threaded: the bind generation of the trace poll asked for and not answered yet
        self._told_failure = None            # threaded: the last failure a switch's waiters were told about (they share one object)
        self._told_boxed = False             # threaded: that failure has had its box
        self._connects_pending = 0           # threaded: Connect tickets not yet delivered (the worker may be opening a port)
        self._hw_off_actions: list = []      # threaded: the menu actions switched off until slice 5
        self._hw_scans = 0                   # threaded: pick-port ScanPorts running on the worker (the 5 s scan must not probe)
        self._last_pushed = None             # threaded: coalesced waiters all get one Pushed; handle it once
        self._close_after_commit = False     # threaded: a refused close is retried after OneRomCommit resolves
        self._hw_busy = False                # threaded: the worker has an operation in flight or waiting
        self._hw_busy_label = ""
        self._hw_busy_command = ""
        self._hw_busy_cancellable = False
        self._hw_busy_since = None
        self._hw_busy_ticket = None
        self._close_abandoning = False
        self._close_abandon_failure = None
        self._hw_stopped = False
        self.live: ImageView | None = None   # what the device was last known to hold, against the open tune
        self.ost_label = QLabel("Ostrich: not connected")
        self.tuning_badge = ui9.Badge("TUNING MODE ON", "Adaptive learning is off (Tools > Tuning mode). "
                                      "Turn it off before the final build.")
        self.ecu_light = ui9.Light("ECU")
        self.wb_light = ui9.Light("Wideband")
        self.ost_light = ui9.Light("Ostrich")
        self.ost_light.clicked.connect(lambda: self.ostrich_menu.popup(self.ost_light.mapToGlobal(
            self.ost_light.rect().topLeft())))
        self.health = QPushButton("Safety checks")
        self.health.setFlat(True)
        self.health.setToolTip("Show or hide the safety checks")
        self.health.clicked.connect(self.toggle_checks)
        for wdg in (self.health, self.tuning_badge, self.ecu_light, self.wb_light, self.ost_light, self.ost_label):
            self.statusBar().addPermanentWidget(wdg)
        if self._threaded:
            self.hw_busy = HardwareBusyWidget(self)
            self.hw_busy_widget = self.hw_busy       # public descriptive alias used by GUI tests and integrations
            self.hw_busy.abandon_requested.connect(self._hw_abandon)
            self.statusBar().addPermanentWidget(self.hw_busy)
        self.lights_timer = QTimer(self)
        self.lights_timer.timeout.connect(self.update_lights)
        self.lights_timer.start(1000)
        self._port_pump = _PortPump()
        self._port_pump.done.connect(self._ports_found)
        self._port_busy = False
        self._port_tried: set[str] = set()
        self._ost_port = ""
        self._connecting = False
        self.port_timer = QTimer(self)
        self.port_timer.timeout.connect(self.scan_ports)

        self._menus()
        self._hw_conflicting_actions = [
            self.ost_connect_act, self.ost_connect_other_act, self.ost_one_connect_act,
            self.ost_compare_act, self.ost_banks_act, self.ost_copy_act,
            self.ost_write_act, self.ost_read_act, self.ost_commit_act,
        ]
        if os.environ.get("TSMEC_PORTWATCH", "1") != "0":   # tests turn it off: no real ports opened
            self.set_auto_ports(self.ports_act.isChecked())
        self._restore_window()
        self.show_start_page()
        self.update_lights()
        self.statusBar().showMessage("No calibration open")
        self._build_pump = _BuildPump()
        self._build_pump.done.connect(self._build_done)
        last = self.settings.value("last_cal")
        if last and Path(last).exists():
            self._load(last)

    def _menus(self):
        # toolbar icon and the short label shown beside it (app/icons.py draws them)
        icons = {"Open calibration...": ("open", "Open"), "Save": ("save", "Save"),
                 "Compare with...": ("compare", "Compare"), "Verify BIN...": ("verify", "Verify BIN"),
                 "Fuel calculator...": ("calculator", "Fuel calc"), "Build BIN": ("build", "Build BIN")}
        self._icon_acts = []

        def act(menu, text, fn, key=None, tb=False):
            a = QAction(text, self)
            a.triggered.connect(lambda *_a, t=text: crash.crumb(f"menu: {t}"))
            a.triggered.connect(fn)
            if key:
                a.setShortcut(QKeySequence(key))
            if text in icons:
                a.setIcon(app_icons.icon(icons[text][0]))
                a.setIconText(icons[text][1])
                self._icon_acts.append((a, icons[text][0]))
            menu.addAction(a)
            if tb:
                self.toolbar.addAction(a)
                a.setToolTip(text.rstrip(".") + (f"  ({a.shortcut().toString()})" if key else ""))
            return a
        self.toolbar = self.addToolBar("Main")
        self.toolbar.setObjectName("main_toolbar")
        self.toolbar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)   # an icon alone was easy to misread
        m = self.menuBar().addMenu("&File")
        act(m, "Open calibration...", self.open_cal, QKeySequence.Open, tb=True)
        act(m, "Save", self.save, QKeySequence.Save, tb=True)
        act(m, "Save as...", self.save_as, QKeySequence.SaveAs)
        act(m, "Open BIN with a tune as template...", self.open_bin)
        m.addSeparator()
        act(m, "Compare with...", self.compare, tb=True)
        act(m, "History (snapshots)...", self.history)
        act(m, "Copy tables from another tune...", self.copy_tables)
        m.addSeparator()
        act(m, "Mark as known good (ran fine on the car)...", self._menu_known_good)
        act(m, "Revert to known good", self.revert_known_good)
        act(m, "Verify BIN...", self.verify_bin, tb=True)
        m.addSeparator()
        act(m, "Settings...", lambda: SettingsDialog(self).exec())
        act(m, "Setup assistant...", self.setup_assistant)
        act(m, "Quit", self.close, QKeySequence.Quit)
        m = self.menuBar().addMenu("&Edit")
        act(m, "Undo", lambda: self.tune.undo(), QKeySequence.Undo)
        act(m, "Redo", lambda: self.tune.undo(redo=True), QKeySequence.Redo)
        m.addSeparator()
        act(m, "Find table", self.find_table, QKeySequence.Find)
        act(m, "Command palette...", self.command_palette, "Ctrl+K")
        m = self.menuBar().addMenu("&Go")
        act(m, "Back", lambda: self.tune.back(-1), "Alt+Left")
        act(m, "Forward", lambda: self.tune.back(1), "Alt+Right")
        m.addSeparator()
        act(m, "Add / remove favourite", self.toggle_favourite, "Ctrl+D")
        self.fav_menu = m.addMenu("Favourites")
        self.fav_menu.aboutToShow.connect(lambda: self._fill_go(self.fav_menu, TuneTab.favourites()))
        self.recent_menu = m.addMenu("Recent tables")
        self.recent_menu.aboutToShow.connect(
            lambda: self._fill_go(self.recent_menu, str_list(self.settings.value("recent_tables"))))
        m.addSeparator()
        act(m, "Open current table beside (pin)", self.pin_current, "Ctrl+P")
        act(m, "Show only changed tables", lambda: self.tune.changed_only.toggle(), "Ctrl+Shift+D")
        fm = m.addMenu("Follow the ECU")
        from PySide6.QtGui import QActionGroup as _AG
        fg = _AG(self)
        self.follow_acts = {}
        for key, label in (("off", "Off"), ("fuel", "Fuel table in use"), ("spark", "Spark table in use")):
            a = fm.addAction(label)
            a.setCheckable(True)
            a.setChecked(key == "off")
            a.triggered.connect(lambda _=False, k=key: self.set_follow(k))
            fg.addAction(a)
            self.follow_acts[key] = a
        m = self.menuBar().addMenu("&View")
        act(m, "Reset window layout", self.reset_window_layout)
        tm = m.addMenu("Theme")
        from PySide6.QtGui import QActionGroup
        grp = QActionGroup(self)
        cur = self.settings.value(ui9.THEME_KEY, "system")
        for key, label in ui9.THEME_LABELS.items():
            a = tm.addAction(label)
            a.setCheckable(True)
            a.setChecked(key == cur)
            a.triggered.connect(lambda _=False, k=key: self.set_theme(k))
            grp.addAction(a)
        act(m, "Units...", self.units_dialog)
        self.heat_act = act(m, "Heat colours in tables", self.set_heat)
        self.heat_act.setCheckable(True)
        self.heat_act.setChecked(widgets.HEAT)
        act(m, "Reset dashboard", lambda: (self.log.dash.reset(), self.log.dash.save(self.settings)))
        self.value_act = act(m, "Value column in the table list", self.show_values)
        self.value_act.setCheckable(True)
        m.addSeparator()
        self.advanced_act = act(m, "Advanced mode (all tables and expert tools)", self.set_advanced)
        self.advanced_act.setCheckable(True)
        self.advanced_act.setChecked(self.settings.value("ui/advanced", True) not in (False, "false"))
        self.review_act = act(m, "Review changes before saving", lambda on: self.settings.setValue("ui/review_save", on))
        self.review_act.setCheckable(True)
        self.review_act.setChecked(self.settings.value("ui/review_save", True) not in (False, "false"))
        act(m, "Log in its own window", self.popout_log, "Ctrl+Shift+L")
        m.addSeparator()
        act(m, "Show safety checks", lambda: (self.dock.show(), self.dock.raise_()))
        act(m, "Show undo history", lambda: (self.undo_dock.show(), self.undo_dock.raise_()))
        act(m, "Show event log", lambda: (self.event_dock.show(), self.event_dock.raise_()))
        act(m, "Show help pane (follows the selected table)",
            lambda: (self.help_dock.show(), self.help_dock.raise_()), "F1")
        act(m, "Show live gauges", lambda: (self.live_dock.show(), self.live_dock.raise_()))
        m.addSeparator()
        from PySide6.QtGui import QActionGroup
        self.ws_group = QActionGroup(self)
        self.ws_acts = {}
        for i, (key, label, tip) in enumerate((
                ("tune", "Tune", "Table list and editor, nothing else"),
                ("live", "Live", "Editor beside live gauges; the editor follows the table the ECU is using"),
                ("review", "Review", "Changed tables only, with safety checks and undo history"))):
            a = act(m, f"Workspace: {label}", lambda _=False, k=key: self.set_workspace(k), f"Ctrl+{i + 1}")
            a.setCheckable(True)
            a.setToolTip(f"{label} workspace (Ctrl+{i + 1}): {tip}")
            a.setIconText(label)
            self.ws_group.addAction(a)
            self.ws_acts[key] = a
        m = self.menuBar().addMenu("&Tools")
        act(m, "Fuel calculator...", self.fuel_calc, tb=True)
        act(m, "Drivetrain: gears and tire size...", self.drivetrain)
        act(m, "Change injectors...", lambda: self._convert("injectors"))
        act(m, "Change MAP sensor...", lambda: self._convert("map"))
        act(m, "Revision notes...", self.notes)
        act(m, "Fault codes...", self.fault_codes)
        act(m, "Hardware check (logger, Ostrich)...", self.hardware_check)
        act(m, "Actuator tests and clear codes...", self.actuator_tests)
        self.tuning_act = act(m, "Tuning mode (adaptives off)", self.tuning_mode)
        self.tuning_act.setCheckable(True)
        act(m, "Pump shot calculator...", self.pump_shot)
        act(m, "Wideband to narrowband...", self.narrowband)
        m.addSeparator()
        act(m, "Log channels...", self.log.pick_channels)
        act(m, "Serial wideband...", lambda: WidebandDialog(self).exec())
        from .. import portwatch
        self.ports_act = act(m, "Find devices automatically (every 5 s)", self.set_auto_ports)
        self.ports_act.setCheckable(True)
        self.ports_act.setChecked(str(self.settings.value(portwatch.AUTO_KEY, True)).lower() in ("true", "1"))
        act(m, "Find devices now", lambda: self.scan_ports(force=True))
        act(m, "Replay a log...", lambda: (self.tabs.setCurrentWidget(self.log), self.log.open_replay()))
        m = self.menuBar().addMenu("&Ostrich")
        self.ostrich_menu = m
        self.ost_connect_act = act(m, "Connect", lambda: self.ostrich_connect())
        self.ost_connect_other_act = act(m, "Connect on another port...", lambda: self.ostrich_connect(pick=True))
        self.ost_one_connect_act = act(m, "Connect a One ROM (USB)", self.onerom_connect)
        self.live_act = act(m, "Live update on every edit", lambda on: self.settings.setValue(LIVE_KEY, bool(on)))
        self.live_act.setCheckable(True)
        self.live_act.setChecked(str(self.settings.value(LIVE_KEY, True)).lower() in ("true", "1"))   # as left last time
        act(m, "Send changes now", lambda: self.ostrich_push(manual=True), "Ctrl+U")
        self.ost_compare_act = act(m, "Compare with the open tune", self.ostrich_compare)
        self.trace_act = act(m, "Show where the ECU is reading (trace)", self.ostrich_trace)
        self.trace_act.setCheckable(True)
        m.addSeparator()
        self.ost_banks_act = act(m, "Banks...", self.ostrich_banks)
        panic = act(m, "PANIC: switch the car to the safe bank", self._menu_panic, "F12")
        self.panic_act = panic
        self.resume_act = act(m, "Back to the working bank", self.ostrich_resume)
        self.ab_act = act(m, "A/B: swap the car between the working bank and bank B", self.ostrich_ab, "F9")
        self.ost_copy_act = act(m, "Copy the working bank to bank B...", self._menu_copy_b)
        m.addSeparator()
        self.ost_write_act = act(m, "Write BIN to Ostrich...", self.ostrich_write_bin)
        self.ost_read_act = act(m, "Read BIN from Ostrich...", self.ostrich_read_bin)
        self.ost_commit_act = act(m, "One ROM: save live changes to its flash (key off)...", self.onerom_commit)
        m.addSeparator()
        self.disconnect_act = act(m, "Disconnect", self._disconnect_action)
        m = self.menuBar().addMenu("&Build")
        act(m, "Build BIN", lambda: self.build(), "Ctrl+B", tb=True)
        m = self.menuBar().addMenu("&Help")
        act(m, "Open reports folder (hardware checks, crash reports)",
            lambda: ui12.open_folder(__import__("tsmec.hwcheck", fromlist=["x"]).reports_dir()))
        self.toolbar.addSeparator()
        for a in self.ws_acts.values():
            self.toolbar.addAction(a)
            self.toolbar.widgetForAction(a).setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.toolbar.addSeparator()
        self.toolbar.addAction(panic)
        self._style_panic(panic)

    def _style_panic(self, panic):
        pb = self.toolbar.widgetForAction(panic)
        if pb is None:
            return
        pb.setToolButtonStyle(Qt.ToolButtonTextOnly)
        pb.setText("PANIC (F12)")
        pb.setStyleSheet(f"background:{theme.colors()['bad']};color:white;font-weight:bold;padding:2px 10px;"
                         "border-radius:3px")
        pb.setToolTip("Switch the car to the Ostrich's safe bank now (F12)")

    # ----- usability: navigation, view options, status lights, setup -----
    def find_table(self):
        self.tabs.setCurrentWidget(self.tune)
        self.tune.search.setFocus()
        self.tune.search.selectAll()

    def _fill_go(self, menu, keys: list[str]):
        menu.clear()
        cal = self.tune.cal
        keys = [k for k in keys if cal and k in cal.by_name]
        if not keys:
            a = menu.addAction("(none yet)" if cal else "(open a tune first)")
            a.setEnabled(False)
            return
        for k in keys:
            a = menu.addAction(f"{names.display_name(cal.by_name[k])}  ({k})")
            a.triggered.connect(lambda _=False, k=k: (self.tabs.setCurrentWidget(self.tune), self.tune.go(k)))

    def toggle_favourite(self):
        cur = self.tune.current()
        if cur and self.tune.cal and cur in self.tune.cal.by_name:
            self.tune.toggle_favourite(cur)
            on = cur in TuneTab.favourites()
            self.statusBar().showMessage(f"{cur} {'added to' if on else 'removed from'} favourites", 4000)

    def pin_current(self):
        cur = self.tune.current()
        if cur and self.tune.cal and cur in self.tune.cal.by_name:
            self.tune.pin(cur)

    def set_theme(self, mode: str):
        self.settings.setValue(ui9.THEME_KEY, mode)
        theme.apply(QApplication.instance(), mode)
        for a, name in getattr(self, "_icon_acts", []):
            a.setIcon(app_icons.icon(name))      # redrawn in the new text colour
        if self.tune.cal:
            self._reopen()
        self.update_lights()

    def set_heat(self, on: bool):
        widgets.HEAT = bool(on)
        self.settings.setValue("ui/heat", bool(on))
        if self.tune.cal:
            self._reopen()

    def units_dialog(self):
        dlg = ui9.UnitsDialog(self, self.settings)
        if dlg.exec() == QDialog.Accepted:
            self.apply_units()

    def apply_units(self):
        from ..cal import units
        widgets.UNITS = units.load(self.settings)
        if self.tune.cal:
            self._reopen()

    def _reopen(self):
        """Rebuild the open editors (after a units, theme or colour change) without marking the tune edited."""
        dirty = self.tune.dirty
        self.tune.refresh_all()
        self.tune.dirty = dirty
        self._title()

    # ----- streamlining: palette, advanced mode, pop-out log, window memory, review -----
    def commands(self) -> list:
        tune = self.tune

        def go(key):
            self.tabs.setCurrentWidget(self.tune)
            tune.go(key)
        cmds = ui10.table_commands(tune.cal, go)
        if tune.cal:
            cmds += [ui10.Command(title, kind, lambda k=key: go(k)) for title, kind, key in tune.nav_items()]
        menu = ui10.menu_commands(self.menuBar())
        for c in menu:
            if c.action in self._hw_off_actions:       # threaded: the palette lists them; running one must say why
                what = c.action.text().replace("&", "")
                c.run = partial(self._hw_unsupported, f'"{what}"')
        cmds += menu
        cmds += [ui10.Command(f"Tab > {self.tabs.tabText(i)}", "Action", lambda i=i: self.tabs.setCurrentIndex(i))
                 for i in range(self.tabs.count()) if self.tabs.isTabVisible(i)]
        return cmds

    # ----- layout: status badge, workspaces, live dock, follow, start page -----
    def toggle_checks(self):
        if self.dock.isVisible() and not self.dock.visibleRegion().isEmpty():
            self.dock.hide()
        else:
            self.dock.show()
            self.dock.raise_()

    def show_values(self, on: bool):
        self.settings.setValue("ui/value_col", bool(on))
        self.tune.tree.setColumnHidden(2, not on)

    def _live_dock(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 0, 4, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("Follow the ECU:"))
        self.follow_box = QComboBox()
        for key, label in (("off", "Off"), ("fuel", "Fuel table in use"), ("spark", "Spark table in use")):
            self.follow_box.addItem(label, key)
        self.follow_box.setToolTip("While logging or replaying, open the table the ECU is reading now "
                                   "(closed / part / full throttle from TPS) with the live cursor on it")
        self.follow_box.currentIndexChanged.connect(lambda i: self.set_follow(self.follow_box.itemData(i)))
        row.addWidget(self.follow_box)
        go_log = QPushButton("Start / stop logging")
        go_log.clicked.connect(self.log.toggle)
        row.addWidget(go_log)
        row.addStretch(1)
        lay.addLayout(row)
        self.live_dash = Dashboard(key="dashboard/live")
        self.live_dash.set_channels(self.log.GAUGES + self.log.EXTRA)
        self.live_dash.load(self.settings)
        self.live_dash.changed.connect(lambda: self.live_dash.save(self.settings))
        lay.addWidget(self.live_dash)
        self.live_dock = QDockWidget("Live", self)
        self.live_dock.setObjectName("live_dock")
        self.live_dock.setWidget(w)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.live_dock)
        self.log.sample_seen.connect(self._live_values)

    def _live_values(self, vals: dict):
        if self.live_dock.isVisible():
            d = LogTab._derived(vals)
            self.live_dash.set_values({**vals, **{k: v for k, v in d.items() if v is not None}})

    def set_follow(self, kind: str):
        kind = kind if kind in ("fuel", "spark") else "off"
        self.tune.set_follow(kind)
        i = self.follow_box.findData(kind)
        if self.follow_box.currentIndex() != i:
            self.follow_box.setCurrentIndex(i)
        if kind in self.follow_acts:
            self.follow_acts[kind].setChecked(True)

    def set_workspace(self, name: str):
        """Tune: list and editor only. Live: editor beside gauges, following the ECU. Review: what changed."""
        self.tabs.setCurrentWidget(self.tune)
        if name == "tune":
            for d in (self.live_dock, self.undo_dock):
                d.hide()
            self.tune.changed_only.setChecked(False)
        elif name == "live":
            self.undo_dock.hide()
            self.live_dock.show()
            self.live_dock.raise_()
            if self.tune.follow == "off":
                self.set_follow("fuel")
            self.tune.changed_only.setChecked(False)
        elif name == "review":
            self.live_dock.hide()
            self.dock.show()
            self.undo_dock.show()
            self.undo_dock.raise_()
            if self.tune.cal:
                self.tune.changed_only.setChecked(True)
        if name in self.ws_acts:
            self.ws_acts[name].setChecked(True)
        self.settings.setValue("ui/workspace", name)

    def show_start_page(self):
        if self.tune.cal:
            return
        page = ui11.StartPage(str_list(self.settings.value("recent_cals")), self.settings.value("last_log", ""), [
            ("Open a tune...", "An MP Tuner .mpt or .tpl file", self.open_cal),
            ("Open a BIN with a tune as template...", "Read a chip image into a copy of a tune", self.open_bin),
            ("Replay a log...", "Gauges and charts from a saved log",
             lambda: (self.tabs.setCurrentWidget(self.log), self.log.open_replay())),
            ("Setup assistant...", "Firmware ASM, ports, units and theme", self.setup_assistant),
        ])
        page.open_path.connect(self._load)
        page.replay_path.connect(lambda p: (self.tabs.setCurrentWidget(self.log), self.log.replay(p)))
        self.start_page = page
        self.tune.editor.setWidget(page)

    def command_palette(self):
        self.palette_box.open_palette()

    def set_advanced(self, on: bool):
        self.settings.setValue("ui/advanced", bool(on))
        self.tune.set_simple(not on)
        i = self.tabs.indexOf(self.emu)
        if i >= 0:
            self.tabs.setTabVisible(i, bool(on))
        self.statusBar().showMessage("Advanced mode: every table and tool" if on else
                                     "Simple mode: unused tables and the emulator are hidden (View > Advanced mode)",
                                     5000)

    def popout_log(self):
        if self.log_win:
            self.log_win.raise_()
            self.log_win.activateWindow()
            return
        self.tabs.removeTab(self.tabs.indexOf(self.log))
        self.log_win = ui10.PopOut(f"{APP_NAME}: Log", self.log)
        self.log_win.closed.connect(self._log_back)
        g = self.settings.value("ui/log_geometry")
        if g:
            self.log_win.restoreGeometry(g)
        self.log_win.show()

    def _log_back(self, w):
        self.settings.setValue("ui/log_geometry", self.log_win.saveGeometry())
        self.tabs.insertTab(1, w, "Log")
        w.show()
        self.log_win = None

    def _restore_window(self):
        s = self.settings
        if s.value("ui/geometry"):
            self.restoreGeometry(s.value("ui/geometry"))
        if s.value("ui/state"):
            self.restoreState(s.value("ui/state"))
        else:   # first start: a clean window; the status-bar badge opens the checks
            for d in (self.dock, self.undo_dock, self.live_dock):
                d.hide()
        self.value_act.setChecked(s.value("ui/value_col", False) in (True, "true"))
        self.show_values(self.value_act.isChecked())
        if s.value("ui/tune_split"):
            self.tune.split.restoreState(s.value("ui/tune_split"))
        self._restore_pending = True
        self.set_advanced(self.advanced_act.isChecked())
        self.statusBar().clearMessage()

    def _restore_tune_view(self):
        """Once per start: reopen the pinned tables and the table you had open last time."""
        if not getattr(self, "_restore_pending", False):
            return
        self._restore_pending = False
        s = self.settings
        if s.value("ui/last_cal_path") != str(self.tune.cal.path):
            return
        for n in str_list(s.value("ui/pinned")):
            self.tune.pin(n)
        last = s.value("ui/last_table")
        if last:
            self.tune.go(last)

    def reset_window_layout(self):
        """Default size, docks hidden, and nothing saved until the next close."""
        reset_layout()
        for d in (self.dock, self.undo_dock, self.live_dock):
            d.setFloating(False)
            d.hide()
        self.showNormal()
        self.resize(1280, 800)
        self.statusBar().showMessage("Window layout reset. Reopen panels from the View menu.", 6000)

    def _save_window(self):
        s = self.settings
        s.setValue("ui/geometry", self.saveGeometry())
        s.setValue("ui/state", self.saveState())
        s.setValue("ui/tune_split", self.tune.split.saveState())
        if self.tune.cal:
            s.setValue("ui/last_cal_path", str(self.tune.cal.path))
            s.setValue("ui/pinned", [self.tune.pinned.tabText(i) for i in range(self.tune.pinned.count())])
            s.setValue("ui/last_table", self.tune.current() or "")

    def review_before_save(self) -> bool:
        """Show what's about to be saved. False if the user cancels."""
        tune = self.tune
        if not self.review_act.isChecked() or not tune.saved or not tune.changed_tables():
            return True
        dlg = ui10.ReviewDialog(self, tune.saved, tune.cal, meta.revision_notes(tune.cal) is not None)
        dlg.revert.connect(tune._revert)
        if dlg.exec() != QDialog.Accepted:
            return False
        self.apply_review(dlg)
        return True

    def apply_review(self, dlg):
        if dlg.dont.isChecked():
            self.review_act.setChecked(False)
            self.settings.setValue("ui/review_save", False)
        note = dlg.note.toPlainText().strip()
        if note and dlg.note.isEnabled():
            old = (meta.revision_notes(self.tune.cal) or "").rstrip()
            meta.set_revision_notes(self.tune.cal, (old + "\n" if old else "") + f"{datetime.now():%Y-%m-%d}: {note}")

    # ----- hardware readiness -----
    def hardware_check(self):
        ports = [self.log.port.itemText(i) for i in range(self.log.port.count())]
        chans = None
        asm = self.settings.value("asm", "")
        if asm and Path(asm).exists():
            try:
                chans = load_channels(asm, self.tune.cal.map_bar if self.tune.cal else 2.0)
            except Exception:
                chans = None
        found = {"logger": self.settings.value("log_port", ""), "ostrich": self.settings.value("ost_port", "")}
        self._hw_check_open = True       # the background scan mustn't probe the port under test
        try:
            ui12.HardwareCheckDialog(self, ports, self.tune.cal, chans, found).exec()
        finally:
            self._hw_check_open = False

    def actuator_tests(self):
        from . import ui13
        ports = [self.log.port.itemText(i) for i in range(self.log.port.count())]
        busy = "Stop logging first: the DRB link and the hi-speed logger share the cable." if self.log.src else ""
        self.actuator_dlg = ui13.ActuatorDialog(self, ports, busy)
        self.actuator_dlg.show()

    def known_good(self):
        from ..cal import knowngood
        return knowngood.load(self.tune.cal.path) if self.tune.cal else None

    def _is_known_good(self) -> bool:
        kg = self.known_good()
        return bool(kg) and not diff(kg[0], self.tune.cal)

    # Menu slots. A QAction's triggered(bool) would land in these methods' first optional argument: the
    # checked flag (False) arrived as note=False, reason=False and, worst, confirm=False (no question asked).
    def _menu_known_good(self):
        self.mark_known_good()

    def _menu_panic(self):
        self.ostrich_panic()

    def _menu_copy_b(self):
        self.ostrich_copy_b()

    def mark_known_good(self, note: str | None = None):
        from ..cal import knowngood
        if not self.tune.cal:
            return
        if note is None:
            from PySide6.QtWidgets import QInputDialog
            note, ok = QInputDialog.getText(self, "Mark as known good",
                                            "What ran fine? (e.g. 3 WOT pulls to 18 psi, no knock)")
            if not ok:
                return
        info = knowngood.mark(self.tune.cal, note)
        self.statusBar().showMessage(f"Marked as known good ({info['marked']}). Pre-flight and Revert to known "
                                     "good now compare against this version.", 6000)

    def revert_known_good(self):
        from ..cal import transfer
        kg = self.known_good()
        if not kg:
            QMessageBox.information(self, "Known good", "No known-good version yet: File > Mark as known good "
                                    "after a run that went well.")
            return
        names_ = [d.cname for d in diff(kg[0], self.tune.cal) if d.status == "changed"]
        if not names_:
            self.statusBar().showMessage("Already the same as the known-good version", 4000)
            return
        transfer.copy_tables(kg[0], self.tune.cal, names_, respect_locks=False)
        self._whole_change(f"Reverted {len(names_)} table(s) to the known-good version "
                           f"({kg[1].get('marked', '?')}); Ctrl+Z to undo")

    def preflight(self, action: str, image: bytes | None = None) -> bool:
        """The pre-flight screen; True to go ahead."""
        kg = self.known_good()
        if kg:
            base, label = kg[0], f"the known-good tune ({kg[1].get('marked', '?')})"
        else:
            base, label = self.tune.saved, "the saved file"
        return ui12.PreflightDialog(self, action, self.tune.cal, base, label, image).exec() == QDialog.Accepted

    def _compare_pair(self, a, b):
        dlg = CompareDialog(self, a, b)
        dlg.exec()

    def setup_assistant(self) -> bool:
        ports = [self.log.port.itemText(i) for i in range(self.log.port.count())]
        dlg = ui9.SetupDialog(self, self.settings, ports)
        if dlg.exec() != QDialog.Accepted:
            return False
        theme.apply(QApplication.instance(), self.settings.value(ui9.THEME_KEY, "system"))
        self.log.refresh_ports()
        self.apply_units()
        return True

    def update_lights(self):
        """Status bar: is the ECU streaming, is the wideband reading, Ostrich state, tuning mode."""
        log = self.log
        age = time.monotonic() - log.last_seen if log.last_seen else None
        if log.src and age is not None and age < 2:
            self.ecu_light.set("good", "ECU", f"Logging: last sample {age:.1f} s ago")
        elif log.src:
            self.ecu_light.set("warn", "ECU", "Logging started but no data in the last 2 s")
        else:
            self.ecu_light.set("off", "ECU", "Not logging (Log tab > Start)")
        wb = self.settings.value("wb_port", "")
        if log.wb and log.last_vals.get("WBAFR") is not None:
            self.wb_light.set("good", "Wideband", f"Wideband reading {log.last_vals['WBAFR']:.2f} AFR")
        elif log.wb:
            self.wb_light.set("warn", "Wideband", "Wideband port open but no reading yet")
        else:
            self.wb_light.set("off", "Wideband", f"Wideband on {wb}, not running" if wb
                              else "No serial wideband set (Tools > Serial wideband)")
        if not self._hw_connected():
            found = self.settings.value("ost_port", "")
            self.ost_light.set("off", "Ostrich", f"Ostrich found on {found}, not connected (Ostrich > Connect)"
                               if found else "Ostrich not connected. Click for the Ostrich menu")
        elif self.panicked:
            self.ost_light.set("bad", "Ostrich", "PANIC: the car is on the safe bank. Click for the Ostrich menu")
        elif self.live and not self.live.in_sync():
            self.ost_light.set("warn", "Ostrich", "Changes not sent to the Ostrich yet. Click for the Ostrich menu")
        else:
            self.ost_light.set("good", "Ostrich", "Ostrich connected and in sync. Click for the Ostrich menu")
        if (self._threaded and self._hw_busy and self._hw_busy_since is not None
                and self._hw_connected() and time.monotonic() - self._hw_busy_since >= 2.0):
            age = int(time.monotonic() - self._hw_busy_since)
            self.ost_light.set("warn", "Ostrich", f"{self._hw_busy_label} not answering, operation running for {age} s")
        on = False
        if self.tune.cal:
            from ..cal import tuningmode
            try:
                on = tuningmode.is_enabled(self.tune.cal)
            except (KeyError, ValueError):
                on = False
        self.tuning_badge.show_as(on)

    def _whole_change(self, title: str = ""):
        self.tune.refresh_all()
        self._title()
        if title:
            self.statusBar().showMessage(title, 8000)

    def fault_codes(self):
        cal, asm = self.tune.cal, self.settings.value("asm", "")
        if not cal:
            return
        if not asm or not Path(asm).exists():
            QMessageBox.information(self, "Fault codes", "Set the firmware ASM in File > Settings: the code "
                                    "table and fault list come from it.")
            return
        from .tools7 import FaultsDialog
        rows = self.log.rows
        dlg = FaultsDialog(self, cal, asm, rows[self.log.slider.value()] if rows else self.log.last_vals)
        dlg.exec()
        if dlg.changed:
            self._whole_change("Fault masks changed")

    def tuning_mode(self, on: bool):
        from ..cal import tuningmode
        cal = self.tune.cal
        if not cal:
            self.tuning_act.setChecked(False)
            return
        try:
            if on and not tuningmode.is_enabled(cal):
                done = tuningmode.enable(cal)
                msg = "Tuning mode on (one undo step): " + "; ".join(f"{s.table} {s.effect}" for s in done)
            elif not on and tuningmode.is_enabled(cal):
                tuningmode.disable(cal)
                msg = "Tuning mode off: the adaptive settings are back to what they were"
            else:
                return
        except (KeyError, ValueError) as e:
            QMessageBox.warning(self, "Tuning mode", str(e))
            self.tuning_act.setChecked(tuningmode.is_enabled(cal))
            return
        if on:
            msg += ". The old values are saved in the tune: turn tuning mode off before the final build"
        self._whole_change(msg)

    def pump_shot(self):
        if self.tune.cal:
            from .tools7 import PumpShotDialog
            PumpShotDialog(self, self.tune.cal).exec()

    def narrowband(self):
        if self.tune.cal:
            from .tools7 import NarrowbandDialog
            dlg = NarrowbandDialog(self, self.tune.cal)
            dlg.exec()
            if dlg.changed:
                self._whole_change("AFR2NB moved")

    def copy_tables(self):
        if not self.tune.cal:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Copy tables from", "", "Calibrations (*.mpt *.tpl)")
        if not path:
            return
        from .tools7 import CopyTablesDialog, show_text
        try:
            src = CalFile.load(Path(path))
        except Exception as e:
            QMessageBox.critical(self, "Couldn't open", str(e))
            return
        dlg = CopyTablesDialog(self, src, self.tune.cal)
        if dlg.exec() and dlg.report:
            self.tune.dirty = True
            self.tune.refresh_all()
            self.tune.recheck()
            self._title()
            show_text(self, "Copied (one undo step)", "\n".join(f"{n}: {r}" for n, r in dlg.report))

    def _title(self):
        cal = self.tune.cal
        name = cal.path.name if cal else ""
        self.setWindowTitle(f"{name}{' *' if self.tune.dirty else ''} — {APP_NAME} {__version__}")

    # ----- file -----
    def open_cal(self):
        if not self._maybe_save():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open calibration", "", "Calibration (*.mpt *.tpl);;All files (*)")
        if path:
            self._load(path)

    def _load(self, path: str):
        try:
            self.tune.load(path)
        except Exception as e:  # show, don't crash, on a malformed file
            QMessageBox.critical(self, "Couldn't open", str(e))
            if str(self.settings.value("last_cal") or "") == path:
                self.settings.remove("last_cal")         # don't retry a file that won't load on every start
            recent = [p for p in str_list(self.settings.value("recent_cals")) if p != path]
            self.settings.setValue("recent_cals", recent)
            return
        crash.crumb(f"opened tune {Path(path).name}")
        self.settings.setValue("last_cal", path)
        recent = [p for p in str_list(self.settings.value("recent_cals")) if p != path]
        self.settings.setValue("recent_cals", [path] + recent[:7])
        self._loaded()

    def _loaded(self):
        cal = self.tune.cal
        model = meta.describe_model(cal)
        self.statusBar().showMessage(f"{cal.path.name}  ·  {len(cal.tables)} tables  ·  {cal.map_bar:g}-bar MAP  ·  "
                                     f"{cal.header.get('mpinjsize', '?')} lb/hr" + (f"  ·  {model}" if model else ""))
        self.log.set_cal(cal)
        self.analyze.hist.set_cal(cal)
        from ..cal import tuningmode
        self.tuning_act.setChecked(tuningmode.is_enabled(cal))
        self.undo_panel.set_cal(cal)
        self._title()
        if self._hw_connected():
            self._bind_ostrich()
        self._restore_tune_view()

    def _template(self, title: str) -> str | None:
        """The open tune, or ask for one, to read a BIN with."""
        if self.tune.cal and not self.tune.dirty:
            r = QMessageBox.question(self, title, f"Use {self.tune.cal.path.name} as the template?\n\nThe template "
                                     "supplies the table layout and names, so it has to match the BIN's firmware.",
                                     QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return None
            if r == QMessageBox.Yes:
                return str(self.tune.cal.path)
        path, _ = QFileDialog.getOpenFileName(self, "Template tune for this BIN", "",
                                              "Calibration (*.mpt *.tpl);;All files (*)")
        return path or None

    def open_bin(self):
        if not self._maybe_save():
            return
        bin_path, _ = QFileDialog.getOpenFileName(self, "Open BIN", "", "ROM image (*.bin);;All files (*)")
        if not bin_path:
            return
        tmpl = self._template("Open BIN")
        if not tmpl:
            return
        try:
            cal, notes = binimage.load(tmpl, bin_path)
        except Exception as e:
            QMessageBox.critical(self, "Couldn't read BIN", str(e))
            return
        self.tune.set_cal(cal, dirty=True)
        self._loaded()
        QMessageBox.information(self, Path(bin_path).name, "\n".join(notes) + f"\n\nSave writes {cal.path.name}; "
                                "use Save as to pick another name.")

    # ----- finding devices -----
    def set_auto_ports(self, on: bool):
        from .. import portwatch
        self.settings.setValue(portwatch.AUTO_KEY, bool(on))
        if on:
            self.port_timer.start(portwatch.INTERVAL_MS)
            QTimer.singleShot(0, self.scan_ports)
        else:
            self.port_timer.stop()

    @property
    def ostrich_dev(self):
        """The open device. Kept for tests and old callers; this window goes through `self.hw`. None while the
        hardware worker thread is in use: the device belongs to that thread, and handing it out would invite I/O
        on the GUI thread (use `self._hw_info()` for what the window may know)."""
        return None if self._threaded else self.hw.device

    @ostrich_dev.setter
    def ostrich_dev(self, dev):
        if self._threaded:
            raise RuntimeError("the device belongs to the hardware worker thread (TSMEC_HW_THREADED)")
        self.hw.device = dev

    def _hw_connected(self) -> bool:
        return self._hw_info_now is not None if self._threaded else self.hw.connected

    @property
    def _hw_switching(self) -> int:
        """Threaded: how many bank switches were asked for and not answered yet."""
        return len(self._hw_asks)

    def _hw_commit_inflight(self) -> bool:
        """Threaded: a One ROM flash commit owns the worker until its restart/read-back is complete."""
        if not self._threaded:
            return False
        worker = self.hw.executor.worker
        if worker is None:
            return False
        if isinstance(worker.inflight(), HW.OneRomCommit):
            return True
        return any(isinstance(entry.cmd, HW.OneRomCommit) for entry in worker.queue.queued())

    def _hw_refresh_uncommitted(self, value) -> None:
        """Refresh the GUI-owned immutable device facts after a worker changes One ROM flash state."""
        if self._threaded and self._hw_info_now is not None:
            self._hw_info_now = replace(self._hw_info_now, uncommitted=bool(value))

    def _hw_info(self):
        """The connected device's `DeviceInfo`, None when not connected. Threaded: the copy from the Connected
        result, never a read of the worker's device."""
        return self._hw_info_now if self._threaded else self.hw.info()

    def _hw_unsupported(self, what: str) -> bool:
        """Compatibility hook retained for callers from the slice-4 experimental path."""
        return False

    @staticmethod
    def _hw_display_label(command: str) -> str:
        labels = {
            "Connect": "Connecting",
            "ConnectOneRom": "Connecting One ROM",
            "Bind": "Reading the connected ROM",
            "Push": "Sending live changes",
            "ReadRom": "Reading BIN",
            "WriteRom": "Writing BIN",
            "CheckBanks": "Checking banks",
            "GetBanks": "Reading banks",
            "ReadBank": "Reading bank",
            "WriteBank": "Writing bank",
            "CopyBank": "Copying bank",
            "OneRomCommit": "One ROM: saving to flash, keep the key off",
            "SetEmulationBank": "Switching emulation bank",
            "TraceStart": "Starting trace",
            "TraceStop": "Stopping trace",
            "TracePoll": "Reading trace",
            "Disconnect": "Disconnecting",
        }
        return labels.get(command, command or "Hardware operation")

    def _hw_sync_actions(self) -> None:
        """Apply the one busy gate. Safety actions are deliberately not in this list."""
        if not self._threaded:
            return
        enabled = not self._hw_busy
        for action in getattr(self, "_hw_conflicting_actions", ()):
            action.setEnabled(enabled)
        if self._hw_busy and self._hw_busy_cancellable:
            self.disconnect_act.setText("Disconnect (abandon)")
        else:
            self.disconnect_act.setText("Disconnect")

    def _hw_busy_changed(self, busy: bool, command: str, cancellable: bool) -> None:
        if not self._threaded:
            return
        if busy:
            self._hw_busy = True
            self._hw_busy_command = command
            self._hw_busy_label = self._hw_display_label(command)
            self._hw_busy_cancellable = bool(cancellable)
            self._hw_busy_since = time.monotonic()
            self._hw_busy_ticket = None
            self.hw_busy.set_busy(self._hw_busy_label, self._hw_busy_cancellable)
        elif not self.hw.executor.busy:
            # The worker emits this just before queue.done().  `_hw_idle` is the
            # authoritative clear, so a queued next command cannot flicker idle.
            self._hw_idle()
        self._hw_sync_actions()
        self.update_lights()

    def _hw_idle(self) -> None:
        if not self._threaded:
            return
        self._hw_busy = False
        self._hw_busy_command = ""
        self._hw_busy_label = ""
        self._hw_busy_cancellable = False
        self._hw_busy_since = None
        self._hw_busy_ticket = None
        self.hw_busy.clear()
        self._hw_sync_actions()
        self.update_lights()

    def _hw_maybe_idle_after_ticket(self, ticket=None) -> None:
        """Clear a completed busy view only for the current, settled operation.

        Worker result signals are delivered before ``queue.done``.  Looking only
        at the waiting lists therefore mistakes a result for an idle worker when
        another operation is already in flight.  Keep the worker's busy state
        authoritative, then reject a late result from another session or
        progress generation before touching the action gate.
        """
        worker = self.hw.executor.worker
        if worker is None or worker.queue.busy:
            return
        if ticket is not None:
            executor = self.hw.executor
            if (getattr(ticket, "session", None) != executor.current_session
                    or getattr(ticket, "progress_generation", None) != executor.progress_generation):
                return
            inflight_tickets = getattr(worker, "inflight_tickets", None)
            current = inflight_tickets() if inflight_tickets is not None else ()
            if current and ticket not in current:
                return
        self._hw_idle()

    def _hw_ticket_result(self, ticket) -> None:
        if self._threaded:
            self._hw_busy_ticket = ticket
            self._hw_maybe_idle_after_ticket(ticket)

    def _hw_ticket_failed(self, ticket) -> None:
        if self._threaded:
            self._hw_busy_ticket = ticket
            self._hw_maybe_idle_after_ticket(ticket)

    def _hw_inflight_cmd(self):
        if not self._threaded:
            return None
        worker = self.hw.executor.worker
        return None if worker is None else worker.inflight()

    def _hw_abandon(self) -> bool:
        """The only user-facing abandon route. It is available only for a cancellable command."""
        if not self._threaded or not self._hw_busy or not self._hw_busy_cancellable:
            return False
        if self._hw_commit_inflight():
            return False
        if self.hw.executor.abort():
            self.statusBar().showMessage("Abandon requested; disconnecting from the hardware", 15000)
            return True
        self.statusBar().showMessage("This hardware operation cannot be abandoned now", 8000)
        return False

    def _disconnect_action(self) -> None:
        if self._threaded and self._hw_busy and self._hw_busy_cancellable:
            if self._hw_abandon():
                return
        self.ostrich_disconnect()

    def _hw_wait_idle(self, timeout_ms: int) -> bool:
        """Wait in a bounded Qt loop so queued worker results and repaint still run."""
        if not self._threaded or not self.hw.executor.busy:
            return True
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)

        def done(*_args):
            if not self.hw.executor.busy:
                loop.quit()

        self.hw.executor.idle.connect(done)
        timer.timeout.connect(loop.quit)
        timer.start(timeout_ms)
        try:
            loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        finally:
            timer.stop()
            self.hw.executor.idle.disconnect(done)
        return not self.hw.executor.busy

    @staticmethod
    def _hw_may_mix(cmd) -> bool:
        return isinstance(cmd, (HW.Push, HW.WriteRom, HW.WriteBank, HW.CopyBank))

    def _hw_show_mixed_close_warning(self, failure=None) -> None:
        message = getattr(failure, "message", "") if failure is not None else ""
        if not message:
            message = "The hardware write was abandoned."
        if S6_MIXED_ROM_NOTE not in message:
            message += "\n\n" + S6_MIXED_ROM_NOTE
        QMessageBox.warning(self, "Ostrich write abandoned", message)

    def _hw_close_policy(self) -> bool:
        """Apply the close contract without ever interrupting OneRomCommit."""
        if not self._threaded or not self.hw.executor.busy:
            return True
        if self._hw_commit_inflight():
            return False
        command = self._hw_inflight_cmd()
        self._close_abandoning = True
        self._close_abandon_failure = None
        abandoned = False
        try:
            if self._hw_wait_idle(HW_CLOSE_WAIT_MS):
                failure = self._close_abandon_failure
                if failure is not None and failure.mixed and self._hw_may_mix(command):
                    self._hw_show_mixed_close_warning(failure)
                return True
            command = command or self._hw_inflight_cmd()
            if command is None or not HWQ.is_cancellable(command):
                self.statusBar().showMessage("Hardware is still busy; closing was cancelled. Wait for it to settle.",
                                             15000)
                return False
            abandoned = self.hw.executor.abort()
            if not abandoned:
                self.statusBar().showMessage("This hardware operation could not be abandoned; closing was cancelled.",
                                             15000)
                return False
            # An abort is a request, not a join.  Windows serial cancellation
            # can return before the driver's read has unwound, so never accept
            # close or destroy the QThread until the worker is actually idle.
            if not self._hw_wait_idle(HW_CLOSE_WAIT_MS):
                self.statusBar().showMessage("Hardware is still busy; closing was cancelled. Wait for it to settle.",
                                             15000)
                return False
            failure = self._close_abandon_failure
            if abandoned and self._hw_may_mix(command):
                self._hw_show_mixed_close_warning(failure)
            elif failure is not None and failure.mixed and self._hw_may_mix(command):
                self._hw_show_mixed_close_warning(failure)
            return True
        finally:
            self._close_abandoning = False

    def _hw_wait_until_settled(self) -> None:
        """Keep a quit-time nested loop alive until the worker really goes idle."""
        wait_ms = max(1, HW_CLOSE_WAIT_MS)
        while self.hw.executor.busy:
            self._hw_wait_idle(wait_ms)

    def _hw_about_to_quit(self) -> None:
        if not self._threaded or self._hw_stopped:
            return
        if self._hw_commit_inflight():
            # There is no QCloseEvent to ignore for QApplication.quit(). Keep
            # the event loop nested until the uncancellable flash settles. The
            # driver has its own operation timeout; returning early would let
            # Qt destroy a QThread that may still be programming the board.
            self.statusBar().showMessage("Cannot quit while the One ROM is saving to flash; wait for it to finish.",
                                         15000)
            self._hw_wait_until_settled()
            self._hw_stop()
            return
        # QApplication.quit() and last-window shutdown do not reliably call
        # closeEvent. Apply the same abandon-and-join policy here instead of
        # parking a live cancellable worker at interpreter exit. If a delayed
        # cancellation outlives the close bound, keep the quit loop nested
        # until the worker settles rather than destroying its QThread.
        if not self._hw_close_policy():
            self._close_abandoning = True
            try:
                self._hw_wait_until_settled()
            finally:
                self._close_abandoning = False
        self._hw_stop()

    def _hw_progressed(self, ticket, done: int, total: int, text: str) -> None:
        """Keep the latest worker progress and render it in the threaded busy widget."""
        # ThreadedExecutor owns the session and generation stale-result guard.
        # This slot only renders already-authorized GUI-thread progress.
        self._last_hw_progress = (ticket, done, total, text, threading.get_ident())
        if self._threaded and self._hw_busy:
            shown = f"{self._hw_busy_label}: {text}" if text else self._hw_busy_label
            self.hw_busy.set_progress(done, total, shown)

    def _busy_ports(self) -> dict[str, str]:
        """Links open right now: their roles don't move and their ports are never probed."""
        busy = {}
        if self._hw_connected() and self._ost_port:
            busy["ost"] = self._ost_port
        if self.log.src and self.log.port.currentText() != SIM:
            busy["log"] = self.log.port.currentText()
        if self.log.wb:
            busy["wb"] = self.settings.value("wb_port", "")
        return busy

    def scan_ports(self, force: bool = False, wait: bool = False):
        """Look for the Ostrich, logger and wideband adapters in a worker thread (wait=True: here)."""
        from .. import portwatch
        if self._port_busy:
            return
        if force:
            self._port_tried = set()
        if getattr(self, "_hw_check_open", False):
            return
        roles, busy, tried = portwatch.load(self.settings), self._busy_ports(), set(self._port_tried)

        def checked_probe(dev):  # checked again at probe time: a connect may have started since
            if self._hw_connected() or getattr(self, "_hw_check_open", False) or self._connecting or self._hw_scans:
                return None
            return portwatch.probe_ostrich(dev)
        probe = None if self._hw_connected() else checked_probe

        def run():
            try:
                scan = portwatch.resolve(portwatch.comports(), roles, probe, busy, tried)
            except Exception:
                scan = None
            self._port_pump.done.emit(roles, scan)
        self._port_busy = True
        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    def _ports_found(self, before, scan):
        from .. import portwatch
        from . import eventlog
        self._port_busy = False
        if scan is None:
            return
        self._port_tried = scan.tried
        now = portwatch.load(self.settings)
        news = []
        for role in scan.changed:
            if now[role] != before[role]:
                continue            # changed by hand while the scan ran: the user's choice wins
            r = scan.roles[role]
            portwatch.store(self.settings, role, r)
            if r.port and r.port != before[role].port:
                news.append(portwatch.describe(role, r))
            elif not r.port and before[role].port:
                news.append(f"{portwatch.LABELS[role]} unplugged ({before[role].port})")
        if any(r in scan.changed for r in ("log", "wb")):
            self.log.refresh_ports()
        for n in news:
            eventlog.add("connect", n)
        if news:
            self.statusBar().showMessage("; ".join(news), 8000)
        self.update_lights()

    # ----- Ostrich -----
    def ostrich_connect(self, pick: bool = False):
        """Connect to the Ostrich auto-detect found; the port list only if it isn't there (or pick=True)."""
        from .. import portwatch
        if self._hw_connected():
            self.ostrich_disconnect()
        if not pick:
            found = portwatch.load(self.settings)["ost"].port
            if found and found in {p.device for p in portwatch.comports()} and self._ostrich_open(found, quiet=True):
                return
        self._ostrich_pick_port()

    def _ostrich_pick_port(self):
        """The port list dialog: probe the likely ports, offer them and the simulator, connect to the choice."""
        from PySide6.QtWidgets import QInputDialog
        last, last_serial = self.settings.value("ost_port", ""), self.settings.value("ost_serial", "")
        skip = [x for x in (self.settings.value("log_port", ""), self.settings.value("wb_port", ""),
                            *self._busy_ports().values()) if x]
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self._hw_scans += 1         # threaded: the worker runs this inside a nested event loop, where the 5 s scan can fire
        try:
            # never opens the logger or wideband ports
            found = self.hw.run_blocking(HW.ScanPorts(last, last_serial, tuple(skip))).found
        finally:
            self._hw_scans -= 1
            QApplication.restoreOverrideCursor()
        items = [f"{p}  (Ostrich {v})" for p, v in found]
        try:
            from serial.tools import list_ports
            items += [p.device for p in list_ports.comports() if p.device not in {f[0] for f in found}]
        except ImportError:
            pass
        items.append("Simulated Ostrich (try it without hardware)")
        choice, ok = QInputDialog.getItem(self, "Connect Ostrich", "Port (921600 baud):", items, 0, False)
        if not ok:
            return
        self._ostrich_open("" if choice.startswith("Simulated") else choice.split()[0])

    def _ostrich_open(self, port: str, quiet: bool = False) -> bool:
        """Open the Ostrich on `port` ("" = simulated). quiet: no error box (the caller falls back to the list).
        Threaded: only starts the connect and returns True; the outcome arrives in `_connected` / `_connect_failed`."""
        if self._threaded:
            return self._ostrich_open_async(port, quiet)
        self._connecting = True
        try:
            return self._ostrich_open_inner(port, quiet)
        finally:
            self._connecting = False

    def _ostrich_open_async(self, port: str, quiet: bool) -> bool:
        self.ostrich_disconnect()
        try:
            img = None
            if not port:
                from ..ostrich import demo_image
                img = demo_image(self.tune.cal) if self.tune.cal else None
        except Exception as e:
            if not quiet:
                QMessageBox.critical(self, "Ostrich", f"Couldn't connect: {e}")
            return False
        self._hw_gen += 1
        self._connects_pending += 1
        self._connecting = True         # until the result is delivered: the 5 s port scan must not probe a port the worker is opening
        self.hw.submit(HW.Connect(port, img), on_result=partial(self._connected, self._hw_gen, port),
                       on_failure=partial(self._connect_failed, self._hw_gen, quiet))
        self._hw_session = self.hw.executor.current_session     # a `link_lost` of any other session is not this link's
        return True

    def _connect_settled(self):
        self._connects_pending -= 1
        self._connecting = self._connects_pending > 0

    def _onerom_open_async(self):
        """Threaded: open a One ROM on the worker, then use the same bind/result guards as Ostrich."""
        self.ostrich_disconnect()
        self._hw_gen += 1
        gen = self._hw_gen
        self._connects_pending += 1
        self._connecting = True
        self.hw.submit(HW.ConnectOneRom(), on_result=partial(self._onerom_connected, gen),
                       on_failure=partial(self._onerom_connect_failed, gen))
        self._hw_session = self.hw.executor.current_session
        return True

    def _onerom_connected(self, gen: int, result):
        self._connect_settled()
        if gen != self._hw_gen:
            return
        self._hw_info_now = result.info
        self._ost_port = ""
        self.ost_label.setText(f"{result.info.name} {result.info.version}: connected")
        from . import eventlog
        from .keepawake import AWAKE
        eventlog.add("connect", f"One ROM {result.info.version} connected over USB")
        AWAKE.hold("ostrich")
        if self.tune.cal:
            self._bind_ostrich()

    def _onerom_connect_failed(self, gen: int, failure):
        self._connect_settled()
        if gen != self._hw_gen or failure.kind in _REFUSAL_KINDS:
            return
        QMessageBox.critical(self, "One ROM", f"Couldn't connect: {failure}")

    def _connected(self, gen: int, port: str, result):
        self._connect_settled()
        if gen != self._hw_gen:         # a disconnect or a newer connect overtook it; that one closes this link
            return
        self._hw_info_now = result.info
        self._ost_port = port
        if port:
            self._remember_ostrich(port)
        self.ost_label.setText(f"Ostrich {result.info.version}: connected")
        from . import eventlog
        from .keepawake import AWAKE
        eventlog.add("connect", f"Ostrich {result.info.version} connected on {port or 'the simulator'}")
        AWAKE.hold("ostrich")
        if self.tune.cal:
            self._bind_ostrich()

    def _connect_failed(self, gen: int, quiet: bool, failure):
        self._connect_settled()
        if gen != self._hw_gen or failure.kind in _REFUSAL_KINDS:
            return
        if quiet:
            self._ostrich_pick_port()   # the auto-detected port did not answer: offer the list
        else:
            QMessageBox.critical(self, "Ostrich", f"Couldn't connect: {failure}")

    def _ostrich_open_inner(self, port: str, quiet: bool) -> bool:
        self.ostrich_disconnect()
        try:
            img = None
            if not port:
                from ..ostrich import demo_image
                img = demo_image(self.tune.cal) if self.tune.cal else None
            ver = self.hw.run_blocking(HW.Connect(port, img)).info.version
        except Exception as e:
            if not quiet:
                QMessageBox.critical(self, "Ostrich", f"Couldn't connect: {e}")
            return False
        self._ost_port = port
        if port:
            self._remember_ostrich(port)
        self.ost_label.setText(f"Ostrich {ver}: connected")
        from . import eventlog
        from .keepawake import AWAKE
        eventlog.add("connect", f"Ostrich {ver} connected on {port or 'the simulator'}")
        AWAKE.hold("ostrich")
        if self.tune.cal:
            self._bind_ostrich()
        return True

    def _remember_ostrich(self, port: str):
        """So auto-detect follows this USB adapter, even when it comes back under a new name."""
        from .. import portwatch
        portwatch.confirm(self.settings, "ost", port)

    def _banks(self) -> tuple[int, int]:
        return int(self.settings.value("ost_work", 0)), int(self.settings.value("ost_safe", 1))

    def _bind_ostrich(self, ask: bool = True):
        if self._threaded:
            return self._bind_async(ask)
        from ..cal.cursor import TraceMap
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                bound = self.hw.run_blocking(HW.Bind(self._banks()[0]))     # edits always go to the working bank
                self.live = ImageView(self.tune.cal, bound.image)
                self.trace_map = TraceMap(self.tune.cal)
            finally:
                QApplication.restoreOverrideCursor()
        except Exception as e:
            self._ostrich_failed(e)
            return
        self._after_bind(ask)

    def _bind_async(self, ask: bool):
        """Threaded: read the ROM on the worker. The old image and tune are dropped at once, so an edit made
        meanwhile submits no push (it would diff the wrong tune); `_bound` sets the new baseline."""
        self._hw_gen += 1
        self.live = None
        self._bank_checked = False      # whatever _bank_bad holds is not a verdict about this tune's reference image
        self._ost_values()
        self._ost_status("reading the ROM")
        self.hw.submit(HW.Bind(self._banks()[0]), on_result=partial(self._bound, self._hw_gen, ask),
                       on_failure=partial(self._hw_failed, self._hw_gen))

    def _bound(self, gen: int, ask: bool, result):
        if gen != self._hw_gen or self._hw_info_now is None or not self.tune.cal:
            return                      # a tune load, disconnect or newer bind overtook it
        from ..cal.cursor import TraceMap
        try:
            self.live = ImageView(self.tune.cal, result.image)
            self.trace_map = TraceMap(self.tune.cal)
        except Exception as e:
            self._ostrich_failed(e, disconnect_first=True)
            return
        self._after_bind(ask)

    def _after_bind(self, ask: bool):
        bad = self.live.layout_mismatches() if self.live.firmware_ok() else []
        if not self.live.firmware_ok():
            QMessageBox.warning(self, "Ostrich", "The Ostrich doesn't hold a working T-SMEC program (blank, or its "
                                "checksum is bad). Write a full BIN built from this tune first: Ostrich > Write BIN.")
        elif bad:
            QMessageBox.warning(self, "Ostrich", "The open tune is laid out differently from what the Ostrich holds "
                                f"({', '.join(bad[:5])}{', ...' if len(bad) > 5 else ''}): it's for another firmware "
                                "build. Live updates won't send anything, since every byte after those tables would "
                                "land at the wrong address. Open the matching tune, or write a BIN built from this one.")
        elif not self.live.in_sync() and ask:
            self.compare_on_connect()
        if self._threaded:          # the bank check is two bank reads: on the worker, the verdicts arrive later
            self._check_banks_async()
        else:
            self.check_banks()
        self._ost_values()
        self._ost_status()

    def check_banks(self) -> dict[int, str | None]:
        """Read the safe bank and bank B and remember whether the car could run them (PANIC and F9 switch
        to them without asking). Warns once per problem."""
        from ..cal import binimage
        self._bank_bad = {}
        info = self._hw_info()
        if info is None or not self.live or not info.has_banks:
            return self._bank_bad
        work, safe = self._banks()
        cal_len = len(binimage.cal_bytes(self.tune.cal)) if self.tune.cal else 0
        banks = tuple(sorted({safe, self._bank_b()} - {work}))
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            res = self.hw.run_blocking(HW.CheckBanks(banks, bytes(self.live.image), cal_len))
        finally:
            QApplication.restoreOverrideCursor()
        return self._apply_bank_verdicts(res, banks, safe)

    def _check_banks_async(self):
        """Threaded: the bank check of `check_banks`, on the worker. The verdicts replace `_bank_bad` when they
        arrive; until then the last ones stand, and a bank nobody has checked is allowed (as an unread one is)."""
        from ..cal import binimage
        info = self._hw_info()
        if info is None or not self.live or not info.has_banks:
            self._bank_bad = {}
            self._bank_checked = True       # nothing to check, so nothing to wait for
            return
        work, safe = self._banks()
        cal_len = len(binimage.cal_bytes(self.tune.cal)) if self.tune.cal else 0
        banks = tuple(sorted({safe, self._bank_b()} - {work}))
        self.hw.submit(HW.CheckBanks(banks, bytes(self.live.image), cal_len),
                       on_result=partial(self._banks_checked, self._hw_gen, banks, safe),
                       on_failure=partial(self._hw_failed, self._hw_gen))

    def _banks_checked(self, gen: int, banks: tuple, safe: int, res):
        if gen != self._hw_gen:     # a newer bind or a disconnect overtook it (a newer bind checks again)
            return
        self._bank_bad = {}
        self._apply_bank_verdicts(res, banks, safe, threaded=True)
        self._bank_checked = True

    def _apply_bank_verdicts(self, res, banks: tuple, safe: int, threaded: bool = False) -> dict[int, str | None]:
        for n in banks:
            self._bank_bad[n] = res.verdicts[n]      # None when unread: switching stays allowed
            if n in res.errors:
                from . import eventlog
                eventlog.add("fault", f"Couldn't read Ostrich bank {n} to check it: {res.errors[n]}")
        probs = [f"bank {n} ({'safe' if n == safe else 'B'}): {why}" for n, why in self._bank_bad.items() if why]
        if probs:
            from . import eventlog
            eventlog.add("fault", "Bank check: " + "; ".join(probs))
            QMessageBox.warning(self, "Ostrich", "The car couldn't run these banks, so PANIC / F9 won't switch to "
                                "them until they're fixed:\n\n" + "\n".join(probs) + "\n\n"
                                + (_BANKS_OFF + "copy the working bank into them (Ostrich > Banks)." if threaded else
                                   "Copy the working bank into them (Ostrich > Banks)."))
        return self._bank_bad

    def _bank_refused(self, n: int, what: str, quiet: bool) -> bool:
        why = getattr(self, "_bank_bad", {}).get(n)
        if not why:
            return False
        try:                 # it may have been fixed since the check (Banks dialog, another program)
            from ..cal import binimage
            cal_len = len(binimage.cal_bytes(self.tune.cal)) if self.tune.cal else 0
            res = self.hw.run_blocking(HW.CheckBanks((n,), bytes(self.live.image) if self.live else None, cal_len))
            if n not in res.errors:
                why = res.verdicts[n]
        except Exception:       # re-check failed (read error): keep the verdict from the earlier check
            pass
        self._bank_bad[n] = why
        if not why:
            return False
        self._bank_refusal(n, what, why, quiet)
        return True

    def _bank_refusal(self, n: int, what: str, why: str, quiet: bool, threaded: bool = False, announce: bool = True):
        """Say that the switch to bank `n` was not done because the car could not run it. `threaded` (the callers
        that only run with the flag on): Banks is switched off then, so the way to fix the bank is another one.
        `announce` False: the log line and the status line have been given, only the box is still to be shown."""
        from . import eventlog
        if announce:
            eventlog.add("alarm", f"{what} NOT done: bank {n} can't run ({why})")
            self.statusBar().showMessage(f"{what} not done: bank {n} {why}. "
                                         + (_BANKS_OFF_SHORT + "fix it in Ostrich > Banks." if threaded else
                                            "Fix it in Ostrich > Banks."), 15000)
        if not quiet:
            QMessageBox.critical(self, "Ostrich", f"{what} not done: bank {n} can't run ({why}). "
                                 + (_BANKS_OFF + "copy the working bank into it (Ostrich > Banks)." if threaded else
                                    "Copy the working bank into it (Ostrich > Banks) first."))

    def _ost_values(self):
        """Refresh what the Ostrich holds, per table, for the "where does this edit live" marks."""
        from ..cal import editstate
        self.tune.ost_values = editstate.image_values(self.tune.cal, bytes(self.live.image)) if self.live else None
        self.tune.mark_changes()

    def ostrich_compare(self) -> list[str] | None:
        """Read the Ostrich again (read-only) and compare it with the open tune, table by table."""
        from ..cal import editstate
        from ..ostrich import ROM_SIZE
        if not self.live:
            QMessageBox.information(self, "Ostrich", "Open a tune and connect the Ostrich first.")
            return None
        gen = self._hw_gen
        if not self._threaded:
            QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            image = self.hw.run_blocking(HW.ReadRom(self._banks()[0], ROM_SIZE, refresh=True)).image
        except Exception as e:
            if not self._threaded:
                QApplication.restoreOverrideCursor()
            self._ostrich_failed(e, disconnect_first=self._threaded)
            return None
        if not self._threaded:
            QApplication.restoreOverrideCursor()
        if gen != self._hw_gen or self.live is None:
            return None
        self.live.image = bytearray(image)
        names = sorted(editstate.differing(self.tune.cal, editstate.image_values(self.tune.cal, bytes(self.live.image))))
        self._ost_values()
        self._ost_status()
        from . import eventlog
        eventlog.add("ostrich", "Compared with the open tune: " + (f"{len(names)} table(s) differ" if names else "match"))
        if names:
            self.compare_on_connect()
        else:
            QMessageBox.information(self, "Ostrich", f"The Ostrich matches {self.tune.cal.path.name}: every table is "
                                    "the same" + ("." if self.live.in_sync() else
                                                  ", only the checksum fix-up byte differs (Send changes fixes it)."))
        return names

    def compare_on_connect(self, choices: dict[str, str] | None = None) -> dict[str, str] | None:
        """The Ostrich differs from the tune: per table, keep the tune's values (upload) or take the
        Ostrich's. With `choices` given, no dialog."""
        from ..cal import editstate
        from . import eventlog
        cal = self.tune.cal
        ost = editstate.image_values(cal, bytes(self.live.image))
        names = sorted(editstate.differing(cal, ost))
        if names and choices is None:
            from .ui15 import OstrichCompareDialog
            dlg = OstrichCompareDialog(self, cal, ost, names)
            if dlg.exec() != QDialog.Accepted:
                return None
            choices = dlg.choices()
        choices = choices or {}
        take = [n for n in names if choices.get(n) == "take"]
        if take:
            if not self._restore_point("Before taking tables from the Ostrich", confirm=True):
                return None
            editstate.take(cal, ost, take)
            self.tune.refresh_all()
            eventlog.add("ostrich", f"Took {len(take)} table(s) from the Ostrich: {', '.join(take[:8])}")
        if any(choices.get(n) == "upload" for n in names):
            self.ostrich_push(manual=True)
        self._ost_values()
        return choices

    def _ost_status(self, extra: str = ""):
        info = self._hw_info()
        if info is None:
            self.ost_label.setText("Ostrich: not connected")
            return
        state = "no tune open" if not self.live else ("in sync" if self.live.in_sync() else "changes not sent")
        mode = "live" if self.live_act.isChecked() else "manual"
        if self.on_b:
            state = f"A/B: car on bank B ({self._bank_b()}); edits go to bank {self._banks()[0]}"
        if self.panicked:
            state = f"PANIC, car on safe bank {self._banks()[1]}; edits go to bank {self._banks()[0]}"
        if info.uncommitted:
            state += "; live only, not saved to its flash (key off, then One ROM: save)"
        self.ost_label.setText(f"{info.name} {info.version}: {state}, {mode}" + (f"  ·  {extra}" if extra else ""))
        self.ost_label.setStyleSheet("color:#d64545;font-weight:bold" if self.panicked else "")

    def _no_banks(self, what: str, quiet: bool = False) -> bool:
        """True (and says so) when the connected emulator has no banks: a One ROM serves one image."""
        dev = self._hw_info()
        if dev is None or dev.has_banks:
            return False
        from . import eventlog
        eventlog.add("alarm" if what == "PANIC" else "ostrich", f"{what} not available: a {dev.name} has no banks")
        if quiet:
            self.statusBar().showMessage(f"{what} not done: a {dev.name} has no safe bank to switch to", 15000)
        else:
            QMessageBox.information(self, dev.name, f"{what} needs banks, and a {dev.name} serves a single image "
                                    "(picked by jumpers at power-up).")
        return True

    def onerom_connect(self):
        """Connect a One ROM over USB through the `onerom` tool; it then works like the Ostrich (live
        updates, compare, read-back verify), without banks or trace."""
        if self._threaded:
            return self._onerom_open_async()
        self.ostrich_disconnect()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            ver = self.hw.run_blocking(HW.ConnectOneRom()).info.version
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "One ROM", f"Couldn't connect: {e}")
            return False
        QApplication.restoreOverrideCursor()
        from . import eventlog
        from .keepawake import AWAKE
        eventlog.add("connect", f"One ROM {ver} connected over USB")
        AWAKE.hold("ostrich")
        self._ost_status("connected")
        if self.tune.cal:
            self._bind_ostrich()
        return True

    def onerom_commit(self):
        """Save what the One ROM serves now to its flash, so it survives a key-off. It restarts while
        doing so (the ECU sees no ROM for a moment), so the key has to be off."""
        info = self._hw_info()
        if info is None or info.has_banks:
            QMessageBox.information(self, "One ROM", "Connect a One ROM first (Ostrich > Connect a One ROM).")
            return
        from ..ostrich import bank_problem
        gen, session = self._hw_gen, self._hw_session
        try:
            img = self.hw.run_blocking(HW.ReadRom()).image
        except Exception as e:
            self._ostrich_failed(e, disconnect_first=self._threaded)
            return
        if gen != self._hw_gen or session != self._hw_session or self._hw_info() is None:
            self.statusBar().showMessage("One ROM save cancelled: the connection or tune changed", 8000)
            return
        why = bank_problem(img)
        if why:
            QMessageBox.warning(self, "One ROM", f"Not saved: the image it serves can't run ({why}).")
            return
        if QMessageBox.question(self, "One ROM", "Turn the key OFF first.\n\nThe One ROM restarts while it saves, "
                                "so the ECU sees no ROM for a moment. Save the image it serves now to its flash?") \
                != QMessageBox.Yes:
            return
        # The modal question is a real second phase. Do not commit a stale proposal after a tune load,
        # disconnect, or reconnect was serviced by the nested GUI event loop.
        if gen != self._hw_gen or session != self._hw_session or self._hw_info() is None:
            self.statusBar().showMessage("One ROM save cancelled: the connection or tune changed", 8000)
            return
        if not self._threaded:
            QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            committed = self.hw.run_blocking(HW.OneRomCommit(img))     # saved, back up and serving, read back
        except Exception as e:
            if not self._threaded:
                QApplication.restoreOverrideCursor()
            self._retry_close_after_commit()
            self._ostrich_failed(e, disconnect_first=self._threaded)
            return
        if not self._threaded:
            QApplication.restoreOverrideCursor()
        self._retry_close_after_commit()
        ok = committed.ok
        if gen != self._hw_gen or session != self._hw_session:
            return
        self._hw_refresh_uncommitted(committed.uncommitted)
        from . import eventlog
        eventlog.add("write", "One ROM: live image saved to its flash" + ("" if ok else " (read-back differs!)"))
        if not ok:
            QMessageBox.critical(self, "One ROM", "Saved, but what it serves now differs from what was saved. "
                                 "Don't start the car; compare it with the tune (Ostrich > Compare).")
        self._ost_status("saved to flash" if ok else "read-back differs")

    def ostrich_banks(self):
        if self._no_banks("Banks"):
            return
        if not self._hw_connected():
            QMessageBox.information(self, "Ostrich", "Connect the Ostrich first.")
            return
        if BanksDialog(self, self.hw).exec() == QDialog.Accepted and self.tune.cal:
            self._bind_ostrich()

    def ostrich_panic(self, reason: str = ""):
        if not self._hw_connected():
            if self._threaded and self._connects_pending and self._hw_session:
                self._panic_while_connecting(reason)        # a connect is in flight: there is nothing to switch yet
                return
            if not reason:
                QMessageBox.information(self, "Ostrich", "Connect the Ostrich first.")
            return
        if self._no_banks("PANIC", quiet=bool(reason)):
            return
        safe = self._banks()[1]
        if self._threaded:      # first in the queue, and the safe bank is re-checked on the worker in the same command
            self._switch_async(safe, "PANIC", bool(reason), partial(self._panicked, safe, reason), panic=True, reason=reason)
            return
        if self._bank_refused(safe, "PANIC", quiet=bool(reason)):
            return
        self.hw.submit(HW.SetEmulationBank(safe), on_result=partial(self._panicked, safe, reason),
                       on_failure=self._ostrich_failed)

    # ----- threaded bank switches (S7 slice 4b) -----
    def _panic_while_connecting(self, reason: str):
        """Threaded: PANIC was asked for while a connect is still in flight (a reconnect after a cable pull, say). The
        window is live during it, so the request is real; there is no link to send it on. Say so: the log, the status
        line, and for the watchdog the box (once per connect); a person who pressed F12 gets a box of their own."""
        ask = _SwitchAsk(self._banks()[1], "PANIC", bool(reason), True, self._hw_session, reason)
        self._switch_not_done(ask, "the Ostrich is still connecting, so nothing could be sent")
        if not reason:
            QMessageBox.information(self, "Ostrich", "PANIC was not done: the Ostrich is still connecting.\n\nTry again "
                                    "when it is connected.")

    def _bank_check(self, n: int):
        """The precondition the worker runs before it switches the car to bank `n`, or None. Once the bank check of the
        current bind has answered, only a bank whose verdict is a problem is read again, so the happy path reads
        nothing (as `_bank_refused` always did). Until it has answered (a PANIC between a bind and the verdict, which
        inline mode never sees: it has the verdict when it binds) there is no verdict, so every switch onto a bank
        carries the check and the worker reads the bank first."""
        if not self.live or not self.tune.cal:    # no bound image/reference: there is no bank verdict to protect; preserve the no-tune path
            return None
        why = getattr(self, "_bank_bad", {}).get(n)
        if not why and self._bank_checked:
            return None
        why = why or ""
        from ..cal import binimage
        try:
            cal_len = len(binimage.cal_bytes(self.tune.cal)) if self.tune.cal else 0
        except Exception:       # F4: a missing reference still gets a worker-side read and a refusal if it is blank/bad
            return HW.BankCheck(None, 0, why)
        return HW.BankCheck(bytes(self.live.image) if self.live else None, cal_len, why)

    def _switch_async(self, bank: int, what: str, quiet: bool, done, check: bool = True, panic: bool = False,
                      reason: str = ""):
        """Threaded: ask the worker to switch the car to `bank` (URGENT: ahead of every queued command, behind only
        the one in flight). `done(result)` runs on the GUI thread when it was done, unless the link changed first.
        `panic` marks the safety switch: the queue never lets another switch replace or overtake it."""
        chk = self._bank_check(bank) if check else None
        cmd = HW.SetEmulationBank(bank, chk, panic)
        ask = _SwitchAsk(bank, what, quiet, panic, self._hw_session, reason)
        self._hw_asks.append(ask)
        self._hw_sync_switch_actions()
        waits = panic and self.hw.executor.busy
        ticket = self.hw.submit(cmd, on_result=partial(self._switched, ask, cmd.check is not None, done),
                                on_failure=partial(self._switch_failed, ask))
        if waits and not ticket.done:       # it goes first, but not before the op in flight: say so, it can be seconds
            self.statusBar().showMessage("PANIC queued, waiting for the running operation", 15000)

    def _switch_settled(self, ask: _SwitchAsk):
        if ask in self._hw_asks:
            self._hw_asks.remove(ask)
        self._hw_sync_switch_actions()

    def _switch_covered(self, ask: _SwitchAsk) -> bool:
        """A switch that the queue replaced with a newer one is covered while a newer request of the same connection is
        still waiting: that one reports for it. A PANIC is covered only by a later PANIC."""
        if ask not in self._hw_asks:
            return False
        later = self._hw_asks[self._hw_asks.index(ask) + 1:]
        return any(a.session == ask.session and (a.panic or not ask.panic) for a in later)

    def _hw_sync_switch_actions(self):
        """A second switch would replace one still waiting in the queue ("last intent wins"), so Back to the working
        bank and A/B stay off until every switch has been answered. PANIC never waits."""
        free = not self._hw_switching
        self.resume_act.setEnabled(free)
        self.ab_act.setEnabled(free)

    def _hw_switch_busy(self, what: str) -> bool:
        """Said by the handlers of the actions switched off above, for a caller that is not the menu (palette, script)."""
        if not self._hw_switching:
            return False
        from . import eventlog
        msg = f"{what} not done: a bank switch is still waiting for the Ostrich"
        eventlog.add("ostrich", msg)
        self.statusBar().showMessage(msg, 15000)
        return True

    def _switched(self, ask: _SwitchAsk, checked: bool, done, result):
        self._switch_settled(ask)
        if ask.session != self._hw_session:     # disconnected (or reconnected) since: this is not the link it was meant for
            if ask.panic:                       # but the car WAS switched: a PANIC that ran is never unreported
                self._switch_report(f"{ask.what}: the car WAS switched to safe bank {ask.bank}"
                                    + (f" ({ask.reason})" if ask.reason else "")
                                    + ", but the connection to the Ostrich was closed before the answer arrived "
                                    "(the window no longer shows that link)")
            return
        if checked:
            self._bank_bad[ask.bank] = None     # read again on the worker and found able to run
        done(result)

    def _switch_failed(self, ask: _SwitchAsk, failure):
        covered = self._switch_covered(ask)
        self._switch_settled(ask)
        # The waiters of one queue entry (two F12 presses, two watchdog alarms) are told one outcome: report it once.
        # A command that never ran is told to each waiter with a failure of its own, so for those the later waiter of
        # the same connection speaks for the earlier ones (`covered`); a failure that came from the device is one
        # object shared by the entry's waiters (`_told_failure`).
        if failure.kind in _REFUSAL_KINDS:  # Cancelled, Superseded, Closed: it never ran
            if covered:
                return
            if failure.kind == "Cancelled":     # the link was lost before it ran; the box for the loss does not say so
                self._switch_not_done(ask, "the link to the Ostrich was lost before it could be sent", box=False)
            elif ask.panic:                     # not replaced by a newer PANIC that will speak for it: a disconnect took it
                self._switch_not_done(ask, "the connection to the Ostrich was closed (a disconnect or a reconnect) before it "
                                      "could be sent", box=failure.kind != "Closed")
            return
        first = failure is not self._told_failure
        if first:
            self._told_failure, self._told_boxed = failure, False
        if ask.session != self._hw_session:     # it ran, and failed, on a link the window has dropped
            if ask.panic and first:
                why = (f"bank {ask.bank} can't run ({failure.message})" if failure.kind == "BankRefused"
                       else f"it failed ({failure.message})")
                self._switch_not_done(ask, f"{why}; the connection to the Ostrich had been closed since it was asked for")
            return
        if failure.kind == "BankRefused":   # the worker read the bank again and the car could not run it
            self._bank_bad[ask.bank] = failure.message
            if first or (not ask.quiet and not self._told_boxed):   # (a person merged into the watchdog's: the box is theirs)
                self._told_boxed = self._told_boxed or not ask.quiet
                self._bank_refusal(ask.bank, ask.what, failure.message, ask.quiet, threaded=True, announce=first)
            return
        if first:
            self._ostrich_failed(failure, disconnect_first=True)

    def _switch_report(self, msg: str):
        """An alarm line and a status line: for a PANIC that did not happen (or did, unseen), silence is the one wrong answer."""
        from . import eventlog
        eventlog.add("alarm", msg)
        self.statusBar().showMessage(msg, 15000)

    def _switch_not_done(self, ask: _SwitchAsk, why: str, box: bool = True):
        """A bank switch that was asked for did not happen: say so. The watchdog's PANIC (nobody asked for it at the
        keyboard) also gets one critical box per connection: a drive can raise the same alarm many times and a modal box
        for each would be worse than the problem. `box=False` where the loss of the link already has its box."""
        self._switch_report(f"{ask.what} NOT done: {why}")
        if box and ask.panic and ask.quiet and ask.session not in self._panic_boxed:
            self._panic_boxed.add(ask.session)      # before the box: it is modal, and more of these arrive while it is open
            QMessageBox.critical(self, "Ostrich", "PANIC was NOT done.\n\nThe watchdog asked to switch the car to the safe bank "
                                 f"({ask.reason}), but {why}.\n\nThe car may still be on the bank it was on. Check it, and "
                                 "switch it yourself if it must go to the safe bank.\n\nThis message appears once per "
                                 "connection; the event log notes every request.")

    def _panicked(self, safe: int, reason: str, _result):
        self.panicked = True
        from . import eventlog
        eventlog.add("alarm", f"PANIC: car switched to safe bank {safe}" + (f" ({reason})" if reason else ""))
        self._ost_status(reason)
        self.statusBar().showMessage(f"PANIC: the car is running safe bank {safe}"
                                     + (f" ({reason})" if reason else ""), 15000)

    def ostrich_resume(self):
        if not self._hw_connected() or self._no_banks("Back to the working bank"):
            return
        if self._threaded:
            if not self._hw_switch_busy("Back to the working bank"):
                self._switch_async(self._banks()[0], "Back to the working bank", False, self._resumed, check=False)
            return
        self.hw.submit(HW.SetEmulationBank(self._banks()[0]), on_result=self._resumed, on_failure=self._ostrich_failed)

    def _resumed(self, _result):
        self.panicked = False
        self.on_b = False
        from . import eventlog
        eventlog.add("ostrich", "Car back on the working bank")
        self._ost_status("back on the working bank")

    def _bank_b(self) -> int:
        return int(self.settings.value("ost_b", 2))

    def ostrich_ab(self):
        """Swap the car between the working bank (A) and bank B, to feel the difference back to back."""
        if not self._hw_connected():
            QMessageBox.information(self, "Ostrich", "Connect the Ostrich first.")
            return
        if self._no_banks("A/B swap"):
            return
        work, b = self._banks()[0], self._bank_b()
        to_b = not self.on_b
        if self._threaded:
            if not self._hw_switch_busy("A/B swap"):
                self._switch_async(b if to_b else work, "A/B swap", False, partial(self._swapped, to_b, b, work), check=to_b)
            return
        if to_b and self._bank_refused(b, "A/B swap", quiet=False):
            return
        self.hw.submit(HW.SetEmulationBank(b if to_b else work), on_result=partial(self._swapped, to_b, b, work),
                       on_failure=self._ostrich_failed)

    def _swapped(self, to_b: bool, b: int, work: int, _result):
        self.on_b, self.panicked = to_b, False
        from . import eventlog
        eventlog.add("ostrich", f"A/B: car on {'bank B (' + str(b) + ')' if to_b else 'the working bank (' + str(work) + ')'}")
        self._ost_status(f"car on bank B ({b}): F9 swaps back" if to_b else "car on the working bank (A)")

    def ostrich_copy_b(self, confirm: bool = True):
        """Copy the working bank to bank B, so B keeps this version while you change A."""
        if self._no_banks("Copy to bank B"):
            return
        if not self._hw_connected():
            QMessageBox.information(self, "Ostrich", "Connect the Ostrich first.")
            return
        work, b = self._banks()[0], self._bank_b()
        if b in self._banks():
            QMessageBox.warning(self, "Ostrich", f"Bank B ({b}) is also the working or safe bank: pick another "
                                "in Ostrich > Banks.")
            return
        if self.on_b:
            QMessageBox.warning(self, "Ostrich", f"The car is running bank B ({b}) right now. Swap back to the "
                                "working bank first (F9), then copy.")
            return
        if confirm and QMessageBox.question(self, "Ostrich", f"Copy the working bank ({work}) to bank B ({b})? "
                                            "Bank B's contents are replaced.") != QMessageBox.Yes:
            return
        gen, session = self._hw_gen, self._hw_session
        if self.live:
            self.ostrich_push(manual=True)      # B gets what the tune holds now
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.hw.run_blocking(HW.CopyBank(work, b, forbid_running_bank=self._threaded))
        except Exception as e:
            QApplication.restoreOverrideCursor()
            failure = getattr(e, "failure", None)
            if failure is not None and failure.kind == "BankRefused":
                QMessageBox.warning(self, "Banks", f"Copy not done: {failure.message}.")
            else:
                self._ostrich_failed(e, disconnect_first=self._threaded)
            return
        QApplication.restoreOverrideCursor()
        if gen != self._hw_gen or session != self._hw_session:
            return
        getattr(self, "_bank_bad", {}).pop(b, None)     # verified copy of the working bank
        self._restore_point(f"Copied to Ostrich bank B ({b})")
        from . import eventlog
        eventlog.add("write", f"Copied the working bank ({work}) to bank B ({b})")
        self.statusBar().showMessage(f"Bank B ({b}) now holds this version. F9 swaps the car between A and B.", 8000)

    def ostrich_trace(self, on: bool):
        info = self._hw_info()
        if on and info is not None and not info.can_trace:
            self.trace_act.setChecked(False)
            QMessageBox.information(self, info.name, f"A {info.name} can't show where the "
                                    "ECU is reading; the trace needs an Ostrich.")
            return
        if info is None or not self.trace_map:
            self.trace_act.setChecked(False)
            if on:
                QMessageBox.information(self, "Ostrich", "Connect the Ostrich with a tune open first.")
            return
        if self._threaded:
            self._trace_async(on)
            return
        if on:
            self.hw.submit(HW.TraceStart(self.trace_map.lo, self.trace_map.hi),
                           on_result=lambda _r: self.trace_timer.start(200), on_failure=self._trace_failed)
        else:
            self.trace_timer.stop()
            self.hw.submit(HW.TraceStop(), on_result=lambda _r: self.tune.set_trace({}), on_failure=self._trace_failed)

    def _trace_failed(self, failure):
        self.trace_timer.stop()
        self.trace_act.setChecked(False)
        self._ostrich_failed(failure)     # disconnects, which also clears the trace

    def _trace_tick(self):
        if self._threaded:
            gen = self._hw_gen
            if self._poll_out == gen:       # the last poll has not come back: a worker that is busy gets one, not one per tick
                return
            self._poll_out = gen
            self.hw.submit(HW.TracePoll(), on_result=partial(self._trace_polled, gen),
                           on_failure=partial(self._trace_poll_failed, gen))
            return
        self.hw.submit(HW.TracePoll(), on_result=self._trace_hits, on_failure=self._trace_failed)

    # ----- threaded trace (S7 slice 4b) -----
    def _trace_async(self, on: bool):
        """Threaded: TraceStart / TraceStop on the worker. The menu item stays off until the answer is in, so a quick
        second click cannot queue a start behind a start (the queue lets a TraceStop cancel a queued TraceStart, and
        the Ostrich would then be started twice). The 200 ms polls start when the answer to the start is."""
        session = self._hw_session
        self.trace_act.setEnabled(False)
        if on:
            self.hw.submit(HW.TraceStart(self.trace_map.lo, self.trace_map.hi),
                           on_result=partial(self._trace_started, session), on_failure=partial(self._trace_cmd_failed, session))
        else:
            self.trace_timer.stop()
            self.hw.submit(HW.TraceStop(), on_result=partial(self._trace_stopped, session),
                           on_failure=partial(self._trace_cmd_failed, session))

    def _trace_started(self, session: int, _result):
        self.trace_act.setEnabled(True)
        if session != self._hw_session or not self.trace_act.isChecked():
            return      # disconnected since, or switched off again before the Ostrich answered: no polls
        self.trace_timer.start(200)

    def _trace_stopped(self, session: int, _result):
        self.trace_act.setEnabled(True)
        if session != self._hw_session:
            return
        self.tune.set_trace({})

    def _trace_cmd_failed(self, session: int, failure):
        self.trace_act.setEnabled(True)
        if session != self._hw_session:
            return
        if failure.kind in _BUSY_KINDS:     # refused for a full queue: the Ostrich was not asked
            self.trace_act.setChecked(False)
            self.statusBar().showMessage(failure.message, 8000)
            return
        self._trace_dead(failure)

    def _trace_polled(self, gen: int, result):
        """A poll's answer. Dropped when a disconnect or a new bind overtook it, when the trace was switched off
        meanwhile, and when it is the one answer that every poll merged into the queued one hears (the queue still
        merges polls; the window asks for one at a time since review finding F7, so this is a second line)."""
        if self._poll_out == gen:
            self._poll_out = None
        if gen != self._hw_gen or not self.trace_timer.isActive() or result is self._last_polled:
            return
        self._last_polled = result
        self._trace_hits(result)

    def _trace_poll_failed(self, gen: int, failure):
        if self._poll_out == gen:           # whatever became of it, it is not outstanding any more
            self._poll_out = None
        if gen != self._hw_gen:
            return
        self._trace_dead(failure)

    def _trace_dead(self, failure):
        """A trace command failed. A poll that never ran (dropped for other work, replaced, session ended) is not a
        fault; anything else ends the link, as it does when not threaded."""
        if failure.kind in _REFUSAL_KINDS or failure.kind in _BUSY_KINDS:
            return
        self.trace_timer.stop()
        self.trace_act.setChecked(False)
        self._ostrich_failed(failure, disconnect_first=True)

    def _trace_hits(self, result):
        if result.hits:
            self.tune.set_trace(self.trace_map.active(list(result.hits)))

    def ostrich_push(self, manual: bool):
        if not self.live or (not manual and not self.live_act.isChecked()):
            if self.live:
                self._ost_status()
            return
        try:
            cmd = HW.Push(binimage.cal_bytes(self.live.cal), self.live.probes, manual)
        except Exception as e:       # an unencodable datum used to surface from push() into _ostrich_failed
            self._ostrich_failed(e, disconnect_first=self._threaded)
            return
        gen = self._hw_gen
        self.hw.submit(cmd, on_result=partial(self._pushed, manual, gen), on_failure=partial(self._hw_failed, gen))

    def _pushed(self, manual: bool, gen: int, result):
        if gen != self._hw_gen or self.live is None or result is self._last_pushed:
            return          # a tune load or disconnect overtook it, or a coalesced waiter of a result already handled
        self._last_pushed = result
        n = result.sent
        self.live.image = bytearray(result.image)
        if hasattr(result, "uncommitted"):
            self._hw_refresh_uncommitted(result.uncommitted)
        if n:
            self._ost_values()
            from . import eventlog
            eventlog.add("write", f"Sent {n} byte(s) of calibration to the Ostrich"
                         + ("" if manual else " (live update)"))
        self._ost_status(f"sent {n} byte(s)" if n else "")

    def _hw_failed(self, gen: int, failure):
        """A command failed. Results for an older link or tune are dropped; a command that never ran (superseded,
        cancelled with its session, refused at shutdown) is not the device's fault."""
        if self._close_abandoning:
            self._close_abandon_failure = failure
            return
        if gen != self._hw_gen:
            return
        self._hw_idle()
        if failure.kind in _REFUSAL_KINDS:
            return
        if failure.kind in _BUSY_KINDS:
            self.statusBar().showMessage(failure.message, 8000)
            return
        self._ostrich_failed(failure, disconnect_first=True)

    def _hw_link_lost(self, session, failure, disconnected):
        """The worker closed the device after a fatal failure whose ticket nobody was left to hear (or an abort).
        The ticket that failed reports the same event, and the window drops the link when it does (below): a relay
        for a session that is not the current connection is the echo of one already reported, or an older link's."""
        if session != self._hw_session:
            return
        if self._close_abandoning:
            self._close_abandon_failure = failure
            return
        self._hw_idle()
        self._ostrich_failed(failure, disconnect_first=True)

    def _ostrich_failed(self, e, disconnect_first: bool = False):
        """Log it, tell the user, drop the link. `disconnect_first` (threaded only): the box is modal and the
        worker's signals keep arriving while it is open, the other waiters of this failure and its link_lost
        relay. They must find the window already disconnected (older generation, no current session), or each
        would open a box of its own."""
        from . import eventlog
        eventlog.add("fault", f"Ostrich error: {e}")
        if disconnect_first:
            self.ostrich_disconnect()
        QMessageBox.critical(self, "Ostrich", f"Ostrich error: {e}\n\nLive updates are off until you reconnect.")
        if not disconnect_first:
            self.ostrich_disconnect()

    def ostrich_write_bin(self):
        if not self._hw_connected():
            QMessageBox.information(self, "Ostrich", "Connect the Ostrich first.")
            return
        path, _ = QFileDialog.getOpenFileName(self, "Write BIN to Ostrich", "", "ROM image (*.bin);;All files (*)")
        if not path:
            return
        img = Path(path).read_bytes()
        if len(img) != 0x8000:
            QMessageBox.warning(self, "Ostrich", f"Expected a 32K BIN, got {len(img)} bytes.")
            return
        work = self._banks()[0]
        if not self.preflight(f"Write to Ostrich bank {work}", img):
            return
        gen = self._hw_gen
        if not self._threaded:
            QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.hw.run_blocking(HW.WriteRom(img, work, forbid_running_bank=False))
        except Exception as e:
            if not self._threaded:
                QApplication.restoreOverrideCursor()
            self._ostrich_failed(e, disconnect_first=self._threaded)
            return
        if not self._threaded:
            QApplication.restoreOverrideCursor()
        if gen != self._hw_gen:
            return
        self.statusBar().showMessage(f"Wrote and verified {Path(path).name} on the Ostrich", 6000)
        from . import eventlog
        eventlog.add("write", f"Wrote and verified {Path(path).name} on the Ostrich")
        if self.tune.cal:
            from ..cal import editstate
            self._restore_point(f"Wrote {Path(path).name} to the Ostrich")
            editstate.record_bin(self.tune.cal, editstate.image_values(self.tune.cal, img),
                                 f"Wrote {Path(path).name} to the Ostrich")
            self.tune.bin_values = editstate.image_values(self.tune.cal, img)
            self._bind_ostrich()

    def ostrich_read_bin(self):
        if not self._hw_connected():
            QMessageBox.information(self, "Ostrich", "Connect the Ostrich first.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save Ostrich ROM as", "ostrich.bin", "ROM image (*.bin)")
        if not path:
            return
        gen = self._hw_gen
        try:
            img = self.hw.run_blocking(HW.ReadRom(self._banks()[0])).image
        except Exception as e:
            self._ostrich_failed(e, disconnect_first=self._threaded)
            return
        if gen != self._hw_gen:
            return
        try:
            atomic_write(path, img)
        except OSError as e:
            QMessageBox.critical(self, "Couldn't save", str(e))
            return
        self.statusBar().showMessage(f"Saved {Path(path).name}; checksum {'OK' if checksum.is_valid(img) else 'BAD'}",
                                     6000)

    def ostrich_disconnect(self):
        self.trace_timer.stop()
        self.trace_act.setChecked(False)
        self.tune.set_trace({})
        self.panicked = False
        if self._threaded:
            self._hw_gen += 1       # every result still in flight is stale
            self._hw_session = 0
            self._bank_bad = {}     # whatever the next device holds is not what this one did
            self._bank_checked = False
            if self._hw_info_now is not None or self._connects_pending:
                self._hw_info_now = None
                self.hw.submit(HW.Disconnect(), on_result=self._disconnected)    # also drops a queued Connect
        elif self._hw_connected():
            self._disconnected(self.hw.run_blocking(HW.Disconnect()))   # stops any trace, closes the link, drops the device
        from .keepawake import AWAKE
        AWAKE.release("ostrich")
        self._ost_port = ""
        self.live = None
        self.on_b = False
        if self.tune.ost_values is not None:
            self.tune.ost_values = None
            self.tune.mark_changes()
        self._ost_status()

    def _disconnected(self, gone):
        """The device is closed: log it. (Only logs: the window's own state was reset when the disconnect started,
        and a newer connection may already own it.)"""
        from . import eventlog
        name = gone.name
        if not gone.was_open and self._threaded:
            return
        eventlog.add("connect", f"{name} disconnected")
        if gone.uncommitted:
            eventlog.add("alarm", f"{name} disconnected with live changes not saved to its flash: they are "
                         "lost at the next key-off")
            self.statusBar().showMessage(f"The {name} still has live changes that aren't saved to its flash: "
                                         "they're lost at the next key-off. Reconnect and save (key off).", 20000)

    # ----- tools -----
    def _after_tool(self, warnings: list[str] | None, what: str):
        if warnings is None:
            return
        self.tune.refresh_all()
        self._loaded()
        msg = f"{what} done. It is one undo step (Ctrl+Z)."
        if warnings:
            msg += "\n\nWarnings:\n" + "\n".join(dict.fromkeys(warnings))
        QMessageBox.information(self, what, msg)

    def _convert(self, which: str):
        from .dialogs import injector_dialog, map_sensor_dialog
        if not self.tune.cal:
            return
        try:
            if which == "map":
                self._after_tool(map_sensor_dialog(self, self.tune.cal), "MAP sensor change")
            else:
                self._after_tool(injector_dialog(self, self.tune.cal), "Injector change")
        except ValueError as e:
            QMessageBox.warning(self, "Couldn't convert", str(e))

    def drivetrain(self):
        from .drivetrain import DrivetrainDialog
        from .livedata import STORE
        dlg = DrivetrainDialog(self, self.settings, self.tune.cal, STORE.rows())
        dlg.exec()
        if dlg.written:
            self.tune.refresh_all()

    def fuel_calc(self):
        from .dialogs import FuelDialog
        if not self.tune.cal:
            return
        try:
            dlg = FuelDialog(self, self.tune.cal)
        except ValueError as e:
            QMessageBox.warning(self, "Fuel calculator", str(e))
            return
        dlg.exec()
        if dlg.changed:
            self.tune.refresh_all()

    def notes(self):
        from .dialogs import notes_dialog
        if self.tune.cal and notes_dialog(self, self.tune.cal):
            self.tune.dirty = True
            self._title()

    def history(self):
        if not self.tune.cal:
            return
        dlg = HistoryDialog(self, self.tune.cal)
        dlg.restored.connect(self.tune.refresh_all)
        dlg.compare.connect(self._compare_with)
        dlg.exec()

    def _after_build(self, bin_path: Path):
        """A BIN was built: remember its values (the "◇ not in the last BIN" marks) and keep a restore point."""
        from ..cal import editstate
        cal = self.tune.cal
        if not cal:
            return
        try:
            img = bin_path.read_bytes()
        except OSError:
            return
        vals = editstate.image_values(cal, img)
        editstate.record_bin(cal, vals, f"Built {bin_path.name}")
        self.tune.bin_values = vals
        self._restore_point(f"Built {bin_path.name}")
        self.tune.mark_changes()

    def _restore_point(self, note: str, confirm: bool = False) -> bool:
        """An automatic snapshot (File > History) before or after something big. False when it could not be
        taken (the user is told in the status bar); with `confirm` they are also asked whether to carry on
        without the safety net, and True then means they chose to. True when saved or nothing to snapshot."""
        from ..cal import history
        cal = self.tune.cal
        if not cal or not cal.path:
            return True
        try:
            history.save(cal, note)
            return True
        except OSError as e:
            err = e
        msg = f"No restore point taken ({note}): {err}"
        self.statusBar().showMessage(msg, 15000)
        from . import eventlog
        eventlog.add("alarm", msg)
        if not confirm:
            return False
        return QMessageBox.question(
            self, "No restore point",
            f"{note}: a restore point could not be saved ({err}).\n\nIf you carry on, File > History will not "
            "hold the tune as it is now, so this step cannot be rolled back from there.\n\n"
            "Continue without a restore point?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _snapshot(self):
        from ..cal import history
        try:
            history.save(self.tune.cal)
        except OSError as e:  # read-only folder: saving still worked
            self.statusBar().showMessage(f"Saved, but no snapshot: {e}", 6000)

    def _write_tune(self, path=None) -> bool:
        """Write the tune, keeping a History copy of the file it replaces. False (after telling the user) when
        the write fails; the edits stay open and dirty."""
        from ..cal import history
        cal = self.tune.cal
        target = Path(path or cal.path)
        try:
            history.save_disk(target)      # the bytes on disk now, before they are overwritten
        except OSError:
            pass                           # no snapshot folder: the save itself is what matters
        try:
            cal.save(path)
        except (OSError, UnicodeError) as e:
            QMessageBox.critical(self, "Couldn't save", f"{target.name} was not saved: {e}\n\nYour edits are still "
                                 "open. Free some space or fix the folder's permissions, or use Save as to pick "
                                 "another place.")
            return False
        return True

    def save(self) -> bool:
        """Save the open tune. True when it is on disk (or there was nothing to save); False when the review
        was cancelled or the write failed, so callers must not carry on as if it were saved."""
        if not self.tune.cal:
            return True
        if not self.review_before_save():
            return False
        if not self._write_tune():
            return False
        self._snapshot()
        self.tune.dirty = False
        self.tune.mark_saved()
        self.statusBar().showMessage(f"Saved {self.tune.cal.path.name}", 4000)
        self._title()
        return True

    def save_as(self):
        if not self.tune.cal:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save calibration as", str(self.tune.cal.path), "Calibration (*.mpt *.tpl)")
        if path:
            if not self._write_tune(path):
                return
            self.tune.cal.path = Path(path)
            self._snapshot()
            self.tune.dirty = False
            self.tune.mark_saved()
            self.settings.setValue("last_cal", path)
            self._title()

    def _maybe_save(self) -> bool:
        if not self.tune.dirty:
            return True
        r = QMessageBox.question(self, "Unsaved changes", "Save changes to the calibration?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Cancel:
            return False
        if r == QMessageBox.Save:
            return self.save()
        return True

    def compare(self):
        if not self.tune.cal:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Compare with", str(self.tune.cal.path.parent),
                                              "Calibration or BIN (*.mpt *.tpl *.bin);;All files (*)")
        if not path:
            return
        try:
            if path.lower().endswith(".bin"):  # read with this tune's layout
                other, _ = binimage.load(self.tune.cal.path, path)
                other.path = Path(path)
            else:
                other = CalFile.load(path)
        except Exception as e:
            QMessageBox.critical(self, "Couldn't open", str(e))
            return
        self._compare_with(other)

    def _compare_with(self, other: CalFile):
        dlg = CompareDialog(self, self.tune.cal, other)
        dlg.jump.connect(lambda n: (self.tabs.setCurrentWidget(self.tune), self.tune.show_table(n)))
        dlg.show()

    def verify_bin(self):
        path, _ = QFileDialog.getOpenFileName(self, "Verify BIN", "", "ROM image (*.bin);;All files (*)")
        if not path:
            return
        img = Path(path).read_bytes()
        try:
            lines = [f"Checksum: {'OK' if checksum.is_valid(img) else 'BAD (fault 53 on the car)'}",
                     f"Reset vector: {checksum.reset_vector(img):#06x} "
                     + ("OK" if checksum.reset_ok(img) else "not in ROM: this image won't start")]
        except ValueError as e:
            QMessageBox.warning(self, "Verify BIN", str(e))
            return
        lines += [f"{s.id}: {st} — {s.meaning}" for s, st in signatures.scan(img)]
        QMessageBox.information(self, Path(path).name, "\n".join(lines))

    # ----- build -----
    def build(self, force: bool = False):
        if not self.tune.cal:
            return
        asm = self.settings.value("asm", "")
        if not asm or not Path(asm).exists():
            QMessageBox.information(self, "Build", "Set the firmware ASM (and the ASxxxx folder) in File > Settings first.")
            SettingsDialog(self).exec()
            return
        if not self.preflight("Build BIN"):
            return
        if self.tune.dirty and not self.save():
            return        # cancelled review or failed write: never build from a tune that isn't on disk
        out = self.settings.value("out", "") or str(self.tune.cal.path.parent / "build")
        asx = self.settings.value("asx", "") or None
        cal_path = self.tune.cal.path
        self.statusBar().showMessage("Building...")
        pump = self._build_pump

        def run():
            from ..build.pipeline import BuildError, build
            try:
                rec = build(Path(asm), cal_path, Path(out), Path(asx) if asx else None, force)
                pump.done.emit(rec, out)
            except BuildError as e:
                pump.done.emit(e, out)
            except Exception as e:  # tool crash, disk full: report, don't kill the app
                pump.done.emit(e, out)
        threading.Thread(target=run, daemon=True).start()

    def _build_done(self, result, out):
        from ..build.pipeline import BuildError
        if isinstance(result, BuildError) and str(result).startswith("Safety check failed"):
            self.statusBar().showMessage("Build stopped by safety checks", 5000)
            r = QMessageBox.warning(self, "Build stopped", f"{result}\n\nBuild anyway?",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r == QMessageBox.Yes:
                self.build(force=True)
            return
        if isinstance(result, Exception):
            self.statusBar().showMessage("Build failed", 5000)
            from . import eventlog
            eventlog.add("build", f"Build failed: {result}")
            QMessageBox.critical(self, "Build failed", str(result))
            return
        self.statusBar().showMessage(f"Built {out}/smec.bin", 6000)
        from . import eventlog
        eventlog.add("build", f"Built {out}/smec.bin, checksum {'OK' if result.checksum_ok else 'BAD'}")
        self._after_build(Path(out) / "smec.bin")
        QMessageBox.information(self, "Build done",
                                f"{out}/smec.bin\nSHA-256 {result.bin_sha256[:16]}…\n"
                                f"Checksum {'OK' if result.checksum_ok else 'BAD'}\n"
                                f"{len(result.findings)} safety finding(s) recorded in build.json")

    # ----- findings -----
    def _jump_finding(self, it):
        self.tabs.setCurrentWidget(self.tune)
        self.tune.show_table(it.data(Qt.UserRole))

    def _show_findings(self, findings):
        from ..checks.fixes import fix_for
        self.findings.clear()
        self.fixes = []   # rebuilt every run: a Fix holds the values it will write
        for f in findings:
            icon = "⛔" if f.severity == ERROR else "⚠"
            try:
                fix = fix_for(self.tune.cal, f)
            except Exception:   # a fix that can't be worked out is just not offered
                fix = None
            it = QListWidgetItem(f"{icon}  {f.message}" + ("   🔧" if fix else ""))
            it.setData(Qt.UserRole, f.table)
            if fix:
                it.setToolTip(f"One-click fix: {fix.label}")
            self.findings.addItem(it)
            self.fixes.append(fix)
        self._finding_selected(self.findings.currentRow())
        errors = sum(f.severity == ERROR for f in findings)
        warns = len(findings) - errors
        c = theme.colors()
        if findings:
            self.health.setText(f"⛔ {errors}   ⚠ {warns}" if errors else f"⚠ {warns}")
            self.health.setStyleSheet(f"color:{c['bad'] if errors else c['warn']};font-weight:bold;padding:0 6px")
        else:
            self.health.setText("✓ Safety checks")
            self.health.setStyleSheet(f"color:{c['good']};padding:0 6px")
        self.dock.setWindowTitle(f"Safety checks — {errors} error(s), {len(findings) - errors} warning(s)")

    def _finding_selected(self, row: int):
        fix = self.fixes[row] if 0 <= row < len(self.fixes) else None
        self.fix_btn.setEnabled(fix is not None)
        self.fix_btn.setText(f"Fix: {fix.label}" if fix else "Fix")

    def fix_finding(self):
        row = self.findings.currentRow()
        fix = self.fixes[row] if 0 <= row < len(self.fixes) else None
        if not fix or not self.tune.cal:
            return
        fix.apply(self.tune.cal)
        self._whole_change(f"{fix.label} (Ctrl+Z to undo)")

    def _retry_close_after_commit(self) -> None:
        if self._close_after_commit:
            self._close_after_commit = False
            QTimer.singleShot(0, self.close)

    def closeEvent(self, ev):
        if self._threaded and self._hw_commit_inflight():
            first = not self._close_after_commit
            self._close_after_commit = True
            ev.ignore()
            if first:
                QMessageBox.warning(self, "One ROM", "The One ROM is saving to its flash. Closing now could damage it. "
                                    "Wait for it to finish.")
            return
        try:
            if not self._maybe_save():
                ev.ignore()
                return
            if self._threaded and not self._hw_close_policy():
                ev.ignore()
                return
            self._save_window()
            if self.log_win:
                self.log_win.close()
            if self.log.src or self.log.writer:
                if self.log.src:
                    self.log.src.close()
                self.log._retry = None
                self.log._gen += 1          # the reader's late "stopped" must not finish it twice
                self.log._finish_stop()     # close the recording and write its pull pack now
            self.ostrich_disconnect()
        finally:
            # Whatever failed above, a window that is going away must not leave the worker running: an unjoined
            # QThread aborts the process at exit. (An event that stays ignored keeps the window; and the link.)
            if self._threaded and ev.isAccepted():
                self._hw_stop()
        ev.accept()

    def _hw_stop(self) -> bool:
        """Threaded: stop and join the worker. The executor delivers nothing after this, so a Connect still in
        flight will never settle: it no longer counts as pending."""
        if self._hw_stopped:
            return True
        joined = self.hw.shutdown(HW_SHUTDOWN_MS)
        if not joined:
            # A timed-out join parks the worker in the executor's orphan guard.
            # Keep the UI busy and the QThread alive; clearing either would let
            # a later close or interpreter teardown destroy a live worker.
            return False
        self._connects_pending, self._connecting = 0, False
        self._hw_idle()
        self._hw_stopped = True
        try:
            atexit.unregister(self.hw.executor.shutdown)    # nothing left for the exit hook to do
        except ValueError:
            pass
        return True


def apply_preferences(app) -> None:
    """Theme, units and heat colours from the saved settings (before any window is built)."""
    from ..cal import units
    s = _settings()
    theme.apply(app, s.value(ui9.THEME_KEY, "system"))
    widgets.UNITS = units.load(s)
    widgets.HEAT = str(s.value("ui/heat", True)).lower() not in ("false", "0")


LAYOUT_KEYS = ("ui/geometry", "ui/state", "ui/tune_split")


def reset_layout() -> None:
    """Forget the saved window size and dock arrangement. A saved state that doesn't fit the screen can
    leave Qt's dock animation re-laying out forever (100% CPU, seen on Wayland)."""
    s = _settings()
    for k in LAYOUT_KEYS:
        s.remove(k)
    s.sync()


def run(argv: list[str] | None = None) -> int:
    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("pentatune")         # Wayland matches the window to pentatune.desktop
    app.setWindowIcon(app_icons.app_icon())
    apply_preferences(app)
    w = MainWindow()
    crash.install(lambda: w)
    args = (argv or sys.argv)[1:]
    if args and Path(args[-1]).suffix.lower() in (".mpt", ".tpl"):
        w._load(args[-1])
    w.show()
    if not _settings().value(ui9.SETUP_KEY, False):
        QTimer.singleShot(0, w.setup_assistant)   # first run only; also under File > Setup assistant
    return app.exec()


if __name__ == "__main__":
    sys.exit(run())
