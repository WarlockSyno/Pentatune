"""GUI tours on the synthetic tune (tests/synth.py): fix button, setup dialog and theme, overlays and cell tools,
change tracking and pinning, command palette, cell maths and history panel. Runs without the private fixtures
(offscreen Qt); tests/test_app_smoke.py has the wider tour on the car's tune, including the parts that need its
BIN (Ostrich simulator), the ASM, or the real timing and wastegate tables.
The synthetic fuel curve WOTTBL has three points (rows 0..2); its y axis is pulsewidth in ms, 0.001 per count."""
import pytest

pytest.importorskip("PySide6")

import test_synth_app  # noqa: E402

window = test_synth_app.window      # the GUI fixture


def _ys(cal, name="WOTTBL"):
    from tsmec.cal import curves
    return [y for _, y in curves.points(cal.by_name[name])]


def test_fix_button_lights_setup_and_theme(window, synth_lf):
    from tsmec.app import theme, chrome
    w, app = window
    w._load(str(synth_lf))
    rows = [i for i, f in enumerate(w.fixes) if f]
    assert len(rows) == 1, "the synthetic tune has one finding with a fix (fan hysteresis)"
    n = w.findings.count()
    label = w.fixes[rows[0]].label
    w.findings.setCurrentRow(rows[0])
    assert w.fix_btn.isEnabled() and label in w.fix_btn.text()
    w.fix_finding()
    assert w.findings.count() == n - 1
    w.tune.undo()
    assert w.findings.count() == n
    w.update_lights()
    assert w.ecu_light.state == "off" and w.ost_light.state == "off"
    assert w.tuning_badge.isHidden()
    w.tuning_mode(True)
    w.update_lights()
    assert not w.tuning_badge.isHidden()
    dlg = chrome.SetupDialog(w, w.settings, ["(simulated)"])
    dlg.asm.setText("x.asm")
    dlg.theme.setCurrentIndex(dlg.theme.findData("dark"))
    dlg.units["temperature"].setCurrentIndex(dlg.units["temperature"].findData("C"))
    dlg.save()
    assert w.settings.value("setup_done") and w.settings.value("asm") == "x.asm"
    assert w.settings.value("units/temperature") == "C" and w.settings.value("ui/theme") == "dark"
    try:
        w.set_theme("dark")
        assert theme.resolve(None) == "dark"
    finally:
        w.set_theme("light")
    w.set_heat(False)
    w.set_heat(True)


def test_table_tools_and_overlay(window, synth_lf):
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QComboBox, QTableWidget
    from tsmec.app.celltools import CellTools
    from tsmec.app.widgets import CurvePlot, TableEditor
    from tsmec.cal import tabletools
    w, app = window
    w._load(str(synth_lf))
    cal = w.tune.cal
    ed = TableEditor(cal, cal.by_name["WOTTBL"])
    over = ed.findChild(QComboBox)
    labels = [over.itemText(i) for i in range(over.count())]
    assert "Fuel for target AFR" in labels and "Saved version" in labels
    over.setCurrentIndex(labels.index("Fuel for target AFR"))
    assert len(ed.findChild(CurvePlot).overlays[0][1]) == 3          # one overlay value per point
    grid = ed.findChild(QTableWidget)
    before = _ys(cal)                                                # 500, 800, 1200
    for r in (1, 2):
        grid.selectionModel().select(grid.model().index(r, 1), QItemSelectionModel.Select)
    tools = ed.findChild(CellTools)
    tools._run(lambda c, t, idx: tabletools.scale(c, t, idx, percent=10))
    after = _ys(cal)
    assert after[0] == before[0] and abs(after[1] - 880) <= 1 and abs(after[2] - 1320) <= 1
    assert grid.item(1, 1).text() != ""
    cal.undo()
    assert _ys(cal) == before


def test_changes_navigation_and_pinning(window, synth_lf):
    from PySide6.QtWidgets import QTableWidget
    from tsmec.app.widgets import TableEditor
    from tsmec.cal import tabletools
    w, app = window
    w._load(str(synth_lf))
    tune, cal = w.tune, w.tune.cal
    assert tune.changed_tables() == []
    tabletools.nudge(cal, cal.by_name["WOTTBL"], [2], 3)
    tune.refresh_all()
    assert tune.changed_tables() == ["WOTTBL"] and tune.items["WOTTBL"].font(0).bold()
    assert "(1)" in tune.changed_only.text()
    tune.changed_only.setChecked(True)
    assert not tune.items["WOTTBL"].isHidden() and tune.items["WSGRPM"].isHidden()
    tune.changed_only.setChecked(False)
    ed = TableEditor(cal, cal.by_name["WOTTBL"], tune.saved)
    assert ed.changed_cells() == [2]
    grid = ed.findChild(QTableWidget)
    assert grid.item(2, 1).font().bold() and "Saved value" in grid.item(2, 1).toolTip()
    assert not grid.item(1, 1).font().bold()
    w.save()
    assert tune.changed_tables() == []
    # back / forward and recent
    for name in ("WSGRPM", "WOTTBL", "MPSHFT"):
        tune.go(name)
    tune.back(-1)
    assert tune.current() == "WOTTBL"
    tune.back(-1)
    assert tune.current() == "WSGRPM"
    tune.back(1)
    assert tune.current() == "WOTTBL"
    assert list(w.settings.value("recent_tables"))[:2] == ["MPSHFT", "WOTTBL"]   # back/forward don't reorder recent
    w.toggle_favourite()
    assert tune.favourites() == ["WOTTBL"]   # one item: QSettings hands back a plain string
    w._fill_go(w.fav_menu, tune.favourites())
    assert any("WOTTBL" in a.text() for a in w.fav_menu.actions())
    w.pin_current()
    assert tune.pinned.count() == 1 and tune.pinned.tabText(0) == "WOTTBL" and not tune.pinned.isHidden()


def test_palette_maths_drag_and_history(window, synth_lf):
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QTableWidget
    from tsmec.app import commands
    from tsmec.app.celltools import CellTools
    from tsmec.app.widgets import CurvePlot, TableEditor
    w, app = window
    w._load(str(synth_lf))
    cal = w.tune.cal
    cmds = w.commands()
    assert {"Table", "Action"} <= {c.kind for c in cmds}
    hit = commands.match(cmds, "fantmp1")[0]
    assert hit.kind == "Table" and hit.title.startswith("FANTMP1")
    assert any("Theme" in c.title for c in commands.match(cmds, "dark"))
    w.command_palette()
    w.palette_box.edit.setText("wottbl")
    w.palette_box.run_current()
    assert w.tune.current() == "WOTTBL" and w.palette_box.isHidden()
    # maths: in the bar and typed into a cell
    ed = TableEditor(cal, cal.by_name["WOTTBL"])
    grid = ed.findChild(QTableWidget)
    for r in (1, 2):
        grid.selectionModel().select(grid.model().index(r, 1), QItemSelectionModel.Select)
    before = _ys(cal)                                                # 500, 800, 1200
    ed.findChild(CellTools).maths("+0.1")                            # +0.1 ms = +100 counts
    mid = _ys(cal)
    assert mid[0] == before[0] and abs(mid[1] - 900) <= 1 and abs(mid[2] - 1300) <= 1
    grid.item(1, 1).setText("=2.0")      # typed into a cell: applies to the selection
    after = _ys(cal)
    assert after[1] == after[2] and abs(after[1] - 2000) <= 1
    # drag a point on the plot
    plot = ed.findChild(CurvePlot)
    assert plot.editable
    plot.resize(400, 300)
    plot.grab()                           # paints, so the scale is known
    plot.point_dragged.emit(0, 2.6)
    assert abs(_ys(cal)[0] - 2600) <= 1
    # history panel: jump back to the start and forward again
    w.undo_panel.refresh()
    n = len(cal.undo_stack)
    assert n == 3 and w.undo_panel.list.count() == n + 1
    w.undo_panel.go_to(0)
    assert _ys(cal) == before
    assert "(undone)" in w.undo_panel.list.item(1).text()
    w.undo_panel.go_to(n)
    assert len(cal.undo_stack) == n and abs(_ys(cal)[0] - 2600) <= 1
