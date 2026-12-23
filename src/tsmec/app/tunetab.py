"""The Tune tab: the table editor, the adaptive-learning panel and the small tune dialogs."""
from __future__ import annotations

from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QPushButton,
                               QScrollArea, QSplitter, QStyle, QTabWidget, QTableWidget, QTableWidgetItem,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..cal import meta, names
from ..cal.descstore import CAP as DESC_CAP
from ..cal.descstore import clean as clean_description
from ..cal.descstore import (load_overrides, reset_override, save_override)
from ..cal.diff import describe, diff
from ..cal.parser import CalFile
from ..checks.rules import run_all
from . import crash, theme
from .settings import _settings, str_list
from .widgets import TableEditor

# ---------------------------------------------------------------- Tune

# The MPTune-era calculated-tables group (ticket 54): matched on the group's SOURCE PATH component,
# exactly as the file writes it (";mpgroupstart Calculated_Tables\", often "99_-_Calculated_Tables\"
# on the tables), never on the English display string.
CALCULATED_TABLES_PATH = "Calculated_Tables"


def is_calculated_group_path(component: str) -> bool:
    """True when a group path component is (or ends with) the calculated-tables group."""
    norm = component.replace(" ", "_").lower()
    return norm == CALCULATED_TABLES_PATH.lower() or norm.endswith("_" + CALCULATED_TABLES_PATH.lower())


class GroupDescriptionDialog(QDialog):
    """A small editor for a group's description (#47): live character counter against the cap,
    Save disabled past it, Cancel/Esc leaves everything alone. The text is stored OUTSIDE the
    tune by the caller; this dialog only edits and counts."""
    def __init__(self, parent, text: str, gpath: str):
        super().__init__(parent)
        self.setWindowTitle("Edit group description")
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        hint = QLabel("Shown on the card for this group. Saved next to your tune, not in it.")
        hint.setWordWrap(True)
        hint.setToolTip(gpath)                  # the full group path; the label wraps
        lay.addWidget(hint)
        self.edit = QPlainTextEdit(clean_description(text))
        self.edit.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        lay.addWidget(self.edit)
        self.counter = QLabel()
        lay.addWidget(self.counter)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.save_btn = buttons.button(QDialogButtonBox.Save)
        lay.addWidget(buttons)
        self.edit.textChanged.connect(self._update_counter)
        self._update_counter()

    def text(self) -> str:
        return self.edit.toPlainText()

    def _update_counter(self):
        n = len(self.text())
        self.counter.setText(f"{n} / {DESC_CAP} characters")
        self.save_btn.setEnabled(n <= DESC_CAP)


class TuneTab(QWidget):
    findings_changed = Signal(list)
    edited = Signal()
    dirty_changed = Signal()             # undo/redo moved the tune to or from the saved file's state (title follows)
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
        self.left_panel = left
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit(placeholderText="Search tables (short name, name or description; finds the "
                                                "hidden calculated tables too)  Ctrl+F")
        self.search.textChanged.connect(self._filter)
        self.changed_only = QCheckBox("Changed only")
        self.changed_only.setToolTip("Show only tables that differ from the saved file")
        # reserve room for the widest label up front (windows-smoke #19): the "(n)" count added at
        # mark_changes() must grow into this space instead of squeezing the search field beside it
        fm = QFontMetrics(self.changed_only.font())
        st = self.changed_only.style()
        self.changed_only.setMinimumWidth(st.pixelMetric(QStyle.PM_IndicatorWidth)
                                          + st.pixelMetric(QStyle.PM_LayoutHorizontalSpacing)
                                          + fm.horizontalAdvance("Changed only (999)") + 8)
        self.changed_only.toggled.connect(lambda _: self._filter(self.search.text()))
        srow = QHBoxLayout()
        srow.addWidget(self.search, 1)
        srow.addWidget(self.changed_only)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Table", "Description", "Value"])
        self.tree.setColumnWidth(0, 150)
        self.tree.setColumnWidth(1, 220)
        self.tree.setColumnWidth(2, 260)
        self.tree.setColumnHidden(2, True)     # View > Value column; the value is in each tooltip
        self.tree.currentItemChanged.connect(self._select)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        f2 = QShortcut(QKeySequence(Qt.Key_F2), self.tree)   # F2 on a view row: edit that view (#53)
        f2.setContext(Qt.WidgetWithChildrenShortcut)
        f2.activated.connect(self._edit_current_view)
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
        self._calc_names: set[str] = set()   # tables under the calculated-tables group (#54)
        self.desc_overrides: dict[str, str] = {}   # group-description overrides (#47), outside the tune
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

    def unload(self):
        """Back to the exact no-tune state (File > Close calibration): empty tree, no pins, no
        history, no saved baseline. set_cal cannot take None (notes/locks read cal.path), so this
        is the explicit inverse of a load; the main window puts the start page back in the editor
        right after."""
        self.cal = None
        self.dirty = False
        self.saved = None
        self.notes = {}
        self.history, self.hpos = [], -1
        self._navigating = False
        self.follow = "off"
        self.ost_values = None
        self.bin_values = None
        self.groups = {}
        self.desc_overrides = {}
        self._calc_names = set()
        while self.pinned.count():
            self._unpin(0)
        self.tree.clear()
        self.items.clear()
        self.search.clear()
        self.changed_only.setChecked(False)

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
        self.desc_overrides = load_overrides(cal.path)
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
                    groups[key].setData(0, Qt.UserRole + 2, gpath)   # the override key (#47)
                    desc = meta.effective_group_description(gpath, self.groups, self.desc_overrides)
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
        self._calc_names = {t.cname for t in self.cal.tables
                            if any(is_calculated_group_path(c) for c in t.path)}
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
        root.setData(0, Qt.UserRole, "views:parent")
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
        if err:      # views.yaml can't be read: keep the built-ins, show the problem on the branch
            root.setText(1, "views.yaml error")
            root.setToolTip(0, root.toolTip(0) + "\n" + err)
            root.setForeground(0, QBrush(QColor("#d64545")))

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
        from .tunetools import FeaturePage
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
        m = self._tree_menu_for(self.tree.itemAt(pos))
        if m:
            m.exec(self.tree.viewport().mapToGlobal(pos))

    def _tree_menu_for(self, it):
        """The context menu for a tree item, built but not executed (None when nothing applies)."""
        from PySide6.QtWidgets import QMenu
        key = it and it.data(0, Qt.UserRole)
        m = QMenu(self)
        m.setToolTipsVisible(True)
        if key == "views:parent":
            from ..cal import views as V
            has = V.views_file(self.cal).exists()
            m.addAction("Edit my views..." if has else "Create my views...", self.edit_views_file)
            m.addAction("Refresh views", lambda: self.set_cal(self.cal, self.dirty))
        elif isinstance(key, str) and key.startswith("view:"):
            v = next((v for v in self.views if v.id == key[5:]), None)
            if v:
                if v.source != "built-in":
                    m.addAction("Edit this view...", self.edit_views_file)
                m.addAction("Duplicate view...", lambda: self.duplicate_view(v))
                if v.source != "built-in":
                    m.addAction("Delete view", lambda: self.delete_view(v))
        elif key in self.items:
            fav = key in self.favourites()
            m.addAction("Remove from favourites" if fav else "Add to favourites", lambda: self.toggle_favourite(key))
            m.addAction("Open beside (pin)", lambda: self.pin(key))
            m.addAction("Edit note..." if self.notes.get(key) else "Add note...", lambda: self.edit_note(key))
            if key in self.changed_tables() and self.saved and key in self.saved.by_name:
                m.addAction("Revert to saved", lambda: self._revert(key))
        if self._calc_names:
            a = m.addAction("Show the tune's calculated-tables group")
            a.setCheckable(True)
            a.setChecked(self.show_calculated)
            a.setToolTip("The MPTune-era calculated tables stay out of the tree by default: the Computed "
                         "views branch already shows the same numbers assembled. Searching the tables "
                         "still finds them while the group is hidden.")
            a.toggled.connect(self.set_show_calculated)
        return m if not m.isEmpty() else None

    # ----- the calculated-tables group (ticket 54) -----
    @property
    def show_calculated(self) -> bool:
        """Whether the tune's calculated-tables group is shown in the tree (remembered app-wide)."""
        return str(_settings().value("show_calculated_group", "false")).lower() in ("true", "1")

    def set_show_calculated(self, on: bool):
        _settings().setValue("show_calculated_group", bool(on))
        self._filter(self.search.text())

    # ----- the views.yaml editor (ticket 53) -----
    def edit_views_file(self):
        """Open the views.yaml editor (context menu, F2 on a view row, or the link on a view page)."""
        from .views import ViewsFileDialog
        if ViewsFileDialog(self, self.cal).exec() == QDialog.Accepted:
            self.set_cal(self.cal, self.dirty)      # reload the views and rebuild the tree

    def _edit_current_view(self):
        key = self.current()
        if key and key.startswith("view:"):
            self.edit_views_file()

    @staticmethod
    def _read_view_entries(path) -> list:
        import yaml
        if not path.exists():
            return []
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception:
            data = None
        return data if isinstance(data, list) else []

    def duplicate_view(self, v):
        """A copy of `v`, written safely into views.yaml next to the tune (creating it if needed)."""
        import re
        import yaml
        from PySide6.QtWidgets import QInputDialog
        from ..cal import views as V
        from ..fsutil import atomic_write
        name, ok = QInputDialog.getText(self, "Duplicate view", "Name for the copy:", text=f"{v.name} copy")
        if not ok or not name.strip():
            return
        name = name.strip()
        path = V.views_file(self.cal)
        entries = self._read_view_entries(path)
        base = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_").lower() or "view"
        taken = {str(e.get("id", "")).lower() for e in entries if isinstance(e, dict)} \
            | {x.id.lower() for x in self.views}
        vid, k = base, 2
        while vid.lower() in taken:
            vid, k = f"{base}{k}", k + 1
        entry = {"id": vid, "name": name, "group": v.group, "expression": v.expression, "unit": v.unit,
                 "x": {"label": v.x.label, "min": v.x.lo, "max": v.x.hi, "interval": v.x.step, "unit": v.x.unit},
                 "y": {"label": v.y.label, "min": v.y.lo, "max": v.y.hi, "interval": v.y.step, "unit": v.y.unit}}
        if v.note:
            entry["note"] = v.note
        entries.append(entry)
        text = yaml.safe_dump(entries, sort_keys=False, allow_unicode=True)
        V.parse_views(text, path.name)      # safe rewrite: refuse to save what we can't read back
        atomic_write(path, text)
        self.set_cal(self.cal, self.dirty)

    def delete_view(self, v):
        """Remove `v` from views.yaml next to the tune (safe rewrite, tree refreshed)."""
        import yaml
        from ..cal import views as V
        from ..fsutil import atomic_write
        path = V.views_file(self.cal)
        if not path.exists():
            return
        ask = QMessageBox.question(self, "Delete view",
                                   f'Delete the view "{v.name}" from {path.name}? This rewrites the file.')
        if ask != QMessageBox.Yes:
            return
        entries = [e for e in self._read_view_entries(path)
                   if not (isinstance(e, dict) and str(e.get("id", "")) == v.id)]
        text = yaml.safe_dump(entries, sort_keys=False, allow_unicode=True)
        V.parse_views(text, path.name)
        atomic_write(path, text)
        self.set_cal(self.cal, self.dirty)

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
                                                 "Kept beside the tune in a .notes.json file (MPTune never sees it):",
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
        if name and not str(name).startswith("views:"):
            self._remember(name)
        if name and name.startswith("view:"):
            self._open_view(name[5:])
        elif name and name.startswith("feature:"):
            self._open_feature(name[8:])
        elif name and not name.startswith("views:"):
            self._open_editor(name)
        elif cur and not name:
            self._open_group(cur)
        # else: a "views:" key that names no view - only the "Computed views" ROOT carries one
        # ("views:parent", windows-smoke #60). It is a category header, not a destination: other
        # containers (group rows, no UserRole key) open their overview card, but the root has no
        # card of its own, so selecting it is a no-op - it must never reach _open_editor.

    def _open_group(self, cur):
        """A group (folder) node: an overview card, not a dead end (windows-smoke #43). The card is
        the destination - nothing auto-opens; each child table is a link that opens it exactly as
        clicking it in the tree would (selection, help pane, dirty-state behaviour all shared)."""
        desc = cur.data(0, Qt.UserRole + 1) or "No description for this group."
        kids = [cur.child(i) for i in range(cur.childCount())]
        tables = [k for k in kids if k.data(0, Qt.UserRole) in self.items]
        subgroups = [k.text(0) for k in kids if k.data(0, Qt.UserRole) is None]
        body = [f"<b>{escape(cur.text(0))}</b>", f"<p>{escape(desc)}</p>"]
        if tables:
            links = " &middot; ".join(
                f'<a href="{escape(k.data(0, Qt.UserRole))}" title="{escape(k.text(1))}">'
                f'{escape(k.data(0, Qt.UserRole))}</a>' for k in tables)
            body.append(f"<p>Tables in this group (click to open): {links}</p>")
        else:
            body.append("<p>This group has no tables of its own.</p>")
        if subgroups:
            body.append("<p>Sub-groups: " + escape(", ".join(subgroups)) + "</p>")
        lab = QLabel("".join(body))
        lab.setWordWrap(True)
        lab.setAlignment(Qt.AlignTop)
        lab.setToolTip(desc)                    # full description; the card itself wraps and caps
        lab.setMaximumWidth(640)
        lab.setTextInteractionFlags(Qt.TextBrowserInteraction)
        lab.linkActivated.connect(self.show_table)
        wrap = QWidget()                        # the card plus its description affordances (#47)
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(lab)
        row = QHBoxLayout()
        edit_btn = QPushButton("Edit description...")
        edit_btn.setToolTip("Rewrite this group's description. Saved next to the tune, never in it.")
        edit_btn.clicked.connect(lambda: self._edit_group_description(cur))
        row.addWidget(edit_btn)
        reset_btn = QPushButton("Reset to the tune's text")
        reset_btn.setToolTip("Drop your saved description: the tune's own description shows again.")
        reset_btn.setVisible(bool(cur.data(0, Qt.UserRole + 2) in getattr(self, "desc_overrides", {})))
        reset_btn.clicked.connect(lambda: self._reset_group_description(cur))
        row.addWidget(reset_btn)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        self.editor.setWidget(wrap)
        self.ed = None

    def _desc_key(self, cur) -> str:
        """The canonical group path used as the override key (set on every group node in set_cal)."""
        return cur.data(0, Qt.UserRole + 2) or ""

    def _apply_group_description(self, cur, text: str):
        """Save a cleaned description OUTSIDE the tune (<tune>.descriptions.yaml) and refresh the
        card and the tree row. The .mpt itself is never written, and the dirty marker is untouched
        (nothing in the tune changed)."""
        if not self.cal:
            return
        key = self._desc_key(cur)
        text = save_override(self.cal.path, key, text)
        self.desc_overrides[key] = text
        cur.setData(0, Qt.UserRole + 1, text)
        cur.setToolTip(0, text)
        self._open_group(cur)

    def _reset_group_description(self, cur):
        """Remove the override (both stores): the tune's own description is the default again."""
        if not self.cal:
            return
        key = self._desc_key(cur)
        reset_override(self.cal.path, key)
        self.desc_overrides.pop(key, None)
        desc = meta.effective_group_description(key, self.groups)
        cur.setData(0, Qt.UserRole + 1, desc or None)
        cur.setToolTip(0, desc)
        self._open_group(cur)

    def _edit_group_description(self, cur):
        """The small description editor (pencil on the group card): live counter against the cap,
        Save/Cancel; Cancel and Esc leave everything alone."""
        if not self.cal:
            return
        key = self._desc_key(cur)
        dlg = GroupDescriptionDialog(self, self.desc_overrides.get(key, cur.data(0, Qt.UserRole + 1) or ""),
                                     key)
        if dlg.exec() != QDialog.Accepted:
            return
        self._apply_group_description(cur, dlg.text())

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
            ed.edit_requested.connect(self.edit_views_file)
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
        self.sync_dirty()
        if name in self.items:
            self._set_summary(name)
        self.recheck()
        self.mark_changes()
        self.edited.emit()

    def sync_dirty(self) -> bool:
        """"Edited" means "differs from the file on disk", not "something was ever changed": undo back to the saved
        state (or an edit that restores the old value) is clean again. A tune with no file to compare to (a BIN
        read through a template, not yet saved) stays edited."""
        if self.cal is not None and self.saved is not None:
            self.dirty = self.cal.text() != self.saved.text()
        else:
            self.dirty = True
        return self.dirty

    def undo(self, redo: bool = False):
        if not self.cal:
            return
        names = self.cal.redo() if redo else self.cal.undo()
        if not names:
            return
        self.refresh_all()
        self.sync_dirty()
        self.dirty_changed.emit()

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
            if hit and not self.show_calculated and n in self._calc_names and not text:
                hit = False      # hidden calculated-tables group (#54); typing a search still finds these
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
        self.apply_btn.setEnabled(False)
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
        self.needs = QLabel("Needs a log with MAP, AFR (the serial wideband's WBAFR wins), TPSV, COOL and RPM; "
                            "samples count only with the engine warm and the throttle steady — samples skip as "
                            "engine cold, not running, or throttle moving before then.")
        self.needs.setWordWrap(True)
        lay.addWidget(self.needs)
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
        self.at.reset()       # a run reports the log alone, not the samples collected before it (#07)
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
            why = f"Auto tune unavailable for this calibration: {e}"
            self.status.setText(why)
            self.apply_btn.setEnabled(False)
            self.apply_btn.setToolTip(f"Disabled: {why}")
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


# ---------------------------------------------------------------- dialogs

class SettingsDialog(QDialog):
    KEYS = (
        ("asm", "Firmware ASM", "Assembly (*.asm)", "e.g. T-SMEC_v19.asm",
         "Needed for live logging (channel addresses), fault code lookup, the emulator, and building a BIN."),
        ("asx", "ASxxxx folder (optional)", None, "Leave blank to use the built-in assembler",
         "Optional: Pentatune has a built-in 68HC11 assembler. Only set this if you prefer external as6811/aslink."),
        ("out", "Build output folder (optional)", None, "Leave blank to build into a 'build' folder next to your tune",
         "Where Build BIN writes smec.bin and build.json."),
    )

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(640)
        s = _settings()
        form = QFormLayout(self)
        self.edits = {}
        for key, label, filt, placeholder, note in self.KEYS:
            e = QLineEdit(s.value(key, ""))
            e.setPlaceholderText(placeholder)
            b = QPushButton("Browse...")
            b.clicked.connect(lambda _=False, e=e, filt=filt, label=label: self._browse(e, filt, label))
            row = QHBoxLayout()
            row.addWidget(e)
            row.addWidget(b)
            form.addRow(label, row)
            hint = QLabel(note)
            hint.setStyleSheet("color: gray")
            hint.setWordWrap(True)
            form.addRow("", hint)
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
