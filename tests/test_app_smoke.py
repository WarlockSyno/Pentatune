import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def window(tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "settings"))
    app = QApplication.instance() or QApplication([])
    from tsmec.app.main import MainWindow
    w = MainWindow()
    w.review_act.setChecked(False)     # the review dialog is modal; tested on its own
    yield w, app
    w.tune.dirty = False
    w.close()


@pytest.mark.synth_twin("test_synth_app.py::test_opens_tune_and_flags_the_planted_faults", "test_synth_app.py::test_every_kind_of_table_opens_an_editor")
def test_opens_tune_and_flags_issues(window, car_mpt):
    w, app = window
    w._load(str(car_mpt))
    assert w.findings.count() >= 3
    for name in ("WSGRPM", "OPTN1", "MAPIDL", "SPKFRC", "MPSHFT"):
        w.tune.show_table(name)
        app.processEvents()


@pytest.mark.synth_twin("test_synth_app.py::test_edit_then_undo_restores_value_and_clears_the_finding")
def test_edit_then_undo_restores_value(window, car_mpt):
    w, app = window
    w._load(str(car_mpt))
    cal = w.tune.cal
    t = cal.by_name["MPSHFT"]
    before = t.data[0].value
    with cal.edit("test"):
        cal.set_raw(t, 0, t.yaxis.to_raw(24.0))
    w.tune._changed("MPSHFT")
    errors = [w.findings.item(i).text() for i in range(w.findings.count())]
    assert not any("MPSHFT" in e for e in errors)
    w.tune.undo()
    assert t.data[0].value == before


def test_analyze_tab_loads_a_log(window, tmp_path):
    w, app = window
    p = tmp_path / "log.csv"
    p.write_text("RPM,MAP,AFRatio,TPSV\n3000,30,12.0,4.5\n3500,32,11.8,4.5\n800,10,14.7,0.6\n")
    w.analyze.load(str(p))
    assert w.analyze.grid.heat.rowCount() == 3


def test_parity_editors_open(window, car_mpt):
    w, app = window
    w._load(str(car_mpt))
    for name in ("PTTIME", "FTTIME", "PRIRMP", "SECRMP", "MDLCDE"):
        w.tune.show_table(name)
        app.processEvents()
        from PySide6.QtWidgets import QLabel
        texts = [l.text() for l in w.tune.editor.widget().findChildren(QLabel)]
        assert not any("not decoded" in t for t in texts), name
        if name in ("PTTIME", "FTTIME"):   # pin the computed-view note wording
            assert any(t.startswith("Computed from GOVNER") for t in texts), name
            assert not any(t.startswith("Calculated from") for t in texts), name


@pytest.mark.synth_twin("test_synth_app.py::test_fuel_dialog_applies_targets_and_undoes")
def test_fuel_dialog_applies_targets(window, car_mpt):
    from tsmec.app.dialogs import FuelDialog
    w, app = window
    w._load(str(car_mpt))
    cal = w.tune.cal
    before = [d.value for d in cal.by_name["WOTTBL"].data]
    dlg = FuelDialog(w, cal)
    dlg.which.setCurrentIndex(2)
    dlg.f_from.setValue(20)
    dlg.f_to.setValue(60)
    dlg.f_afr.setValue(11.0)
    dlg._fill()
    dlg._apply()
    assert dlg.changed
    assert [d.value for d in cal.by_name["WOTTBL"].data] != before
    w.tune.refresh_all()
    w.tune.undo()
    assert [d.value for d in cal.by_name["WOTTBL"].data] == before


def test_log_replay(window, tmp_path):
    w, app = window
    p = tmp_path / "run.csv"
    p.write_text("t,RPM,MAP,AFRatio,TPSV\n" + "".join(f"{i / 20},{2000 + i * 20},{14 + i * 0.1},12.5,4.5\n"
                                                         for i in range(100)))
    w.log.replay(str(p))
    assert w.log.slider.maximum() == 99
    w.log.slider.setValue(50)
    app.processEvents()
    assert w.log.gauges["RPM"].value == pytest.approx(3000)
    assert w.log.gauges["BOOST"].value == pytest.approx(14 + 5.0 - 14.7)


def test_3d_toggle_and_autotune_from_replay(window, car_mpt, tmp_path):
    w, app = window
    w._load(str(car_mpt))
    w.tune.show_table("FTTIME")
    app.processEvents()
    from tsmec.app.widgets import GridView
    gv = w.tune.editor.widget().findChildren(GridView)[0]
    gv.b3.click()
    app.processEvents()
    assert gv.stack.currentIndex() == 1
    gv.surface.grab()  # paints without error
    gv.b2.click()
    p = tmp_path / "run.csv"
    p.write_text("t,RPM,MAP,AFRatio,TPSV,COOL\n" + "".join(f"{i / 20},3000,25.0,13.5,2.0,190\n" for i in range(60)))
    w.log.replay(str(p))
    w.log._autotune_log()
    assert w.log.autotune.at.used > 40
    assert w.log.autotune.apply_btn.isEnabled()
    w.log.autotune.apply()
    assert w.tune.dirty


def test_ostrich_live_update_from_the_app(window, car_mpt):
    from tsmec.ostrich import Ostrich, SimulatedOstrich
    from conftest import FIX
    w, app = window
    w._load(str(car_mpt))
    sim = SimulatedOstrich((FIX / "car_3bar.bin").read_bytes())
    w.ostrich_dev = Ostrich(sim)
    w.ostrich_dev.detect()
    w._bind_ostrich()
    assert w.live.in_sync()
    w.live_act.trigger()                      # ticket 37: arm live updates for this connection
    cal = w.tune.cal
    t = cal.by_name["MPSHFT"]
    with cal.edit("test"):
        cal.set_raw(t, 0, t.yaxis.to_raw(24.0))
    w.tune._changed("MPSHFT")                 # the editor's signal path
    assert sim.mem[int(t.tags["mptbladdr"], 16)] == t.data[0].value
    assert "in sync" in w.ost_label.text()
    w.tune.undo()
    assert bytes(sim.mem[0x8000:]) == (FIX / "car_3bar.bin").read_bytes()


def test_table_cursor_follows_replay_and_trace(window, car_mpt, tmp_path):
    from tsmec.ostrich import Ostrich, SimulatedOstrich, cal_layout
    from conftest import FIX
    w, app = window
    w._load(str(car_mpt))
    w.tune.show_table("GOVNER")
    log = tmp_path / "l.csv"
    log.write_text("RPM,MAP,TPSV\n3000,20,1.5\n3100,20,1.5\n")
    w.log.replay(str(log))
    app.processEvents()
    ed = w.tune.ed
    assert ed._plot.cursor_x == 3000 and "3000" in ed.where.text()
    sim = SimulatedOstrich((FIX / "car_3bar.bin").read_bytes())
    w.ostrich_dev = Ostrich(sim)
    w.ostrich_dev.detect()
    w._bind_ostrich()
    w.trace_act.setChecked(True)
    w.ostrich_trace(True)
    t = w.tune.cal.by_name["GOVNER"]
    addr = {id(d): a for a, d in cal_layout(w.tune.cal)}
    sim.hits += [addr[id(t.data[1 + 4 * 2 + 2])]] * 16  # point 3's slope, one full packet
    w._trace_tick()
    assert ed._plot.active == 2 and "point 3" in ed.where.text()
    w.ostrich_trace(False)
    assert w.ostrich_dev.detect() == "20.09"


def test_panic_switches_to_safe_bank(window, car_mpt):
    from tsmec.ostrich import Ostrich, SimulatedOstrich
    from conftest import FIX
    w, app = window
    w._load(str(car_mpt))
    sim = SimulatedOstrich((FIX / "car_3bar.bin").read_bytes())
    w.ostrich_dev = Ostrich(sim)
    w.ostrich_dev.detect()
    w._bind_ostrich()
    w.ostrich_dev.copy_bank(0, 1)
    assert sim.banks[1] == sim.banks[0]
    w.log.watchdog.auto_panic.setChecked(True)
    w.log.watchdog.beep.setChecked(False)
    hot = {"MAP": 14.7 + 40, "BARO": 14.7}
    for i in range(3):
        w.log._on_sample(i * 0.1, dict(hot))
    assert sim.emu == 1 and "PANIC" in w.ost_label.text()
    assert w.log.watchdog.list.count() == 1 and w.log.banner.text().startswith("⚠")
    w.ostrich_resume()
    assert sim.emu == 0 and "PANIC" not in w.ost_label.text()


def test_boost_knock_dyno_and_history(window, car_mpt, tmp_path):
    w, app = window
    w._load(str(car_mpt))
    cal = w.tune.cal
    tgt = w.log.boost.tool.points[2].target_psi
    rows = ["t,RPM,MAP,BARO,TPSV,BSTT,VEHSPD,RT1,InjPW"]
    for i in range(60):
        rows.append(f"{i * 0.05:.2f},{3500 + 40 * i},{14.7 + tgt - 2:.2f},14.7,4.6,{tgt:.2f},{30 + i * 0.4:.1f},"
                    f"{2.5 if i % 10 == 0 else 0},9")
    log = tmp_path / "pull.csv"
    log.write_text("\n".join(rows) + "\n")
    w.log.replay(str(log))
    w.log._tune_log(w.log.boost)
    assert w.log.boost.apply_btn.isEnabled()
    w.log.boost.apply()
    assert cal.undo_stack[-1][0] == "DCWOT wastegate auto tune"
    w.log._tune_log(w.log.knock)
    assert w.log.knock.table.rowCount() == 1
    w.log.knock.apply()
    assert cal.undo_stack[-1][0] == "Timing pulled for knock"
    w.analyze.load(str(log))
    assert w.analyze.dyno.pull.count() == 1 and "whp" in w.analyze.dyno.text.text()
    assert "injector duty" in w.analyze.dyno.text.text()
    w.save()
    from tsmec.cal import history
    # the first save keeps the file it replaced as well as the new content; Boost and Knock each
    # also kept a restore point before their apply (ticket 40)
    notes = [s.note for s in history.snapshots(cal.path)]
    assert len(notes) == 4
    assert "Before boost auto tune" in notes and "Before knock auto tune" in notes
    from tsmec.app.panels import HistoryDialog
    dlg = HistoryDialog(w, cal)
    assert dlg.list.count() == 4


def test_emulator_tab_spark_check(window, car_mpt):
    from conftest import FIX
    w, app = window
    if not (FIX / "T-SMEC_v19.asm").exists():
        pytest.skip("firmware ASM not in fixtures")
    w.settings.setValue("asm", str(FIX / "T-SMEC_v19.asm"))
    w._load(str(car_mpt))
    assert w.emu.load()
    w.emu.spark()
    assert "agree at all" in w.emu.spark_msg.text()
    w.emu.run()
    assert "CalculatedSparkAdvance = " in w.emu.out.toPlainText()


def test_computed_views_in_tree(window, car_mpt):
    from PySide6.QtCore import Qt
    from tsmec.app.views import ViewEditor
    w, app = window
    (car_mpt.parent / "views.yaml").write_text(
        "- id: mine\n  name: Mine\n  x: {min: 0, max: 4000, interval: 1000}\n  y: {min: 0, max: 10, interval: 5}\n"
        "  expression: GOVNER[x] + y\n")
    w._load(str(car_mpt))
    root = w.tune.tree.topLevelItem(0)
    assert root.text(0) == "Computed views"
    ids = []
    for i in range(root.childCount()):
        g = root.child(i)
        ids += [g.child(j).data(0, Qt.UserRole) for j in range(g.childCount())]
    assert "view:timing_full" in ids and "view:mine" in ids
    w.tune._open_view("mine")
    ed = w.tune.editor.widget()
    assert isinstance(ed, ViewEditor) and ed.grid.heat.rowCount() == 3
    ed.jump.emit("GOVNER")
    assert w.tune.current() == "GOVNER"


@pytest.mark.synth_twin("test_synth_app_tools.py::test_table_tools_and_overlay")
def test_table_tools_and_overlay(window, car_mpt):
    from PySide6.QtCore import QItemSelectionModel
    from tsmec.app.celltools import CellTools
    from tsmec.app.widgets import CurvePlot, TableEditor
    from tsmec.cal import curves
    w, app = window
    w._load(str(car_mpt))
    cal = w.tune.cal
    ed = TableEditor(cal, cal.by_name["WOTTBL"])
    from PySide6.QtWidgets import QComboBox, QTableWidget
    from tsmec.cal import tabletools
    over = ed.findChild(QComboBox)
    labels = [over.itemText(i) for i in range(over.count())]
    assert "Fuel for target AFR" in labels and "Saved version" in labels
    over.setCurrentIndex(labels.index("Fuel for target AFR"))
    assert len(ed.findChild(CurvePlot).overlays[0][1]) >= 3
    grid = ed.findChild(QTableWidget)
    before = [y for _, y in curves.points(cal.by_name["WOTTBL"])]
    sel = grid.selectionModel()
    for r in (1, 2, 3):
        sel.select(grid.model().index(r, 1), QItemSelectionModel.Select)
    tools = ed.findChild(CellTools)
    tools._run(lambda c, t, idx: tabletools.scale(c, t, idx, percent=10))
    after = [y for _, y in curves.points(cal.by_name["WOTTBL"])]
    assert after[0] == before[0] and all(a > b for a, b in zip(after[1:4], before[1:4]))
    assert grid.item(1, 1).text() != ""
    cal.undo()
    assert [y for _, y in curves.points(cal.by_name["WOTTBL"])] == before


def test_histogram_compare_and_markers(window, car_mpt, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    w, app = window
    w._load(str(car_mpt))
    p = tmp_path / "pull.csv"
    lines = ["t,RPM,MAP,AFRatio,TPSV,COOL"]
    for i in range(200):
        lines.append(f"{i * 0.05:.2f},{2000 + i * 20},{15 + i * 0.05:.2f},{12.0 if i % 2 else 12.4},4.6,190")
    p.write_text("\n".join(lines) + "\n")
    a = w.analyze
    a.load(str(p))
    h = a.hist
    h.x.setCurrentText("MAP")
    h.v.setCurrentText("AFRatio")
    h.xb.setCurrentIndex(h.xb.findData("WOTTBL"))
    h.hits.setValue(3)
    h.filter.setText("COOL > 170 and RPM > 2500")
    h.corr.setChecked(True)
    h.build()
    assert "pass the filter" in h.info.text()
    assert any(v is not None for v in h.out[0])          # % corrections against the WOT targets
    c = a.compare
    c.load_b(str(p))
    c.offset.setValue(0.5)
    c.range_stats(2.0, 4.0)
    assert "pull.csv" in c.stats.text() and "RPM" in c.stats.text()   # file names, not This/Second log
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("first boost", True)))
    w.log.replay(str(p))
    w.log.slider.setValue(40)
    w.log.add_marker()
    assert w.log.marks.count() == 2 and "first boost" in w.log.marks.itemText(1)
    c.set_rows(c.a, str(p))
    assert c.plot.marks and c.plot.marks[0][1] == "first boost"


def test_feature_pages_faults_and_tuning_mode(window, car_mpt):
    from PySide6.QtCore import Qt
    from tsmec.app.tunetools import FaultsDialog, NarrowbandDialog, PumpShotDialog
    from tsmec.cal import tuningmode
    w, app = window
    w._load(str(car_mpt))
    cal = w.tune.cal
    # a feature page opens from the tree and its tables jump
    root = next(w.tune.tree.topLevelItem(i) for i in range(w.tune.tree.topLevelItemCount())
                if w.tune.tree.topLevelItem(i).text(0) == "Firmware features")
    assert root.childCount() >= 5
    keys = [root.child(i).data(0, Qt.UserRole) for i in range(root.childCount())]
    assert "feature:launch" in keys
    w.tune.tree.setCurrentItem(root.child(keys.index("feature:launch")))
    app.processEvents()
    from PySide6.QtWidgets import QLabel
    page = w.tune.editor.widget()
    assert any("Launch control" in lab.text() for lab in page.findChildren(QLabel))
    # tuning mode round trip
    w.tuning_mode(True)
    assert "saved in the tune" in w.statusBar().currentMessage()
    assert tuningmode.is_enabled(cal) and cal.raw("ARMPIC") == 0xFF
    w.tuning_mode(False)
    assert not tuningmode.is_enabled(cal)
    # dialogs build without a live ECU
    asm = w.settings.value("asm", "")
    if asm:
        FaultsDialog(w, cal, asm)
    PumpShotDialog(w, cal)
    nb = NarrowbandDialog(w, cal)
    assert "AFR" in nb.now.text()


@pytest.mark.synth_twin("test_synth_app_tools.py::test_changes_navigation_and_pinning")
def test_changes_navigation_and_pinning(window, car_mpt):
    from PySide6.QtWidgets import QTableWidget
    from tsmec.app.widgets import TableEditor
    from tsmec.cal import tabletools
    w, app = window
    w._load(str(car_mpt))
    tune, cal = w.tune, w.tune.cal
    assert tune.changed_tables() == []
    tabletools.nudge(cal, cal.by_name["WOTTBL"], [2], 3)
    tune.refresh_all()
    assert tune.changed_tables() == ["WOTTBL"] and tune.items["WOTTBL"].font(0).bold()
    assert "(1)" in tune.changed_only.text()
    tune.changed_only.setChecked(True)
    assert not tune.items["WOTTBL"].isHidden() and tune.items["GOVNER"].isHidden()
    tune.changed_only.setChecked(False)
    ed = TableEditor(cal, cal.by_name["WOTTBL"], tune.saved)
    assert ed.changed_cells() == [2]
    grid = ed.findChild(QTableWidget)
    assert grid.item(2, 1).font().bold() and "Saved value" in grid.item(2, 1).toolTip()
    assert not grid.item(1, 1).font().bold()
    w.save()
    assert tune.changed_tables() == []
    # back / forward and recent
    for name in ("GOVNER", "WOTTBL", "MPSHFT"):
        tune.go(name)
    tune.back(-1)
    assert tune.current() == "WOTTBL"
    tune.back(-1)
    assert tune.current() == "GOVNER"
    tune.back(1)
    assert tune.current() == "WOTTBL"
    assert list(w.settings.value("recent_tables"))[:2] == ["MPSHFT", "WOTTBL"]   # back/forward don't reorder recent
    w.toggle_favourite()
    assert tune.favourites() == ["WOTTBL"]   # one item: QSettings hands back a plain string
    w._fill_go(w.fav_menu, tune.favourites())
    assert any("WOTTBL" in a.text() for a in w.fav_menu.actions())
    w.pin_current()
    assert tune.pinned.count() == 1 and tune.pinned.tabText(0) == "WOTTBL" and not tune.pinned.isHidden()
    w.find_table()


def test_nudge_units_and_heat(window, car_mpt):
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QDoubleSpinBox, QTableWidget
    from tsmec.app import widgets
    from tsmec.app.celltools import CellTools
    from tsmec.cal import curves, units
    w, app = window
    w._load(str(car_mpt))
    cal = w.tune.cal
    ed = widgets.TableEditor(cal, cal.by_name["WOTTBL"])
    grid = ed.findChild(QTableWidget)
    grid.selectionModel().select(grid.model().index(3, 1), QItemSelectionModel.Select)
    before = curves.points(cal.by_name["WOTTBL"])[3][1]
    tools = ed.findChild(CellTools)
    assert any(a and a.text() == "Smooth" for a in tools.actions_)
    tools.nudge(1)
    assert curves.points(cal.by_name["WOTTBL"])[3][1] == before + 1
    assert grid.item(3, 1).background().color().alpha() == 255   # heat colour on
    try:
        widgets.UNITS = units.PRESETS["Metric"]
        ed = widgets.TableEditor(cal, cal.by_name["IDLTMP"])
        spin = ed.findChild(QDoubleSpinBox)
        assert "°C" in spin.suffix()
        f = cal.by_name["IDLTMP"].yaxis.to_eng(cal.by_name["IDLTMP"].data[0].value)
        assert abs(spin.value() - (f - 32) / 1.8) < 0.01
        ed = widgets.TableEditor(cal, cal.by_name["PNIDLE"])
        assert "°C" in ed.findChild(QTableWidget).horizontalHeaderItem(0).text()
    finally:
        widgets.UNITS = units.Prefs()


@pytest.mark.synth_twin("test_synth_app_tools.py::test_fix_button_lights_setup_and_theme")
def test_fix_button_lights_setup_and_theme(window, car_mpt):
    from tsmec.app import theme, chrome
    w, app = window
    w._load(str(car_mpt))
    rows = [i for i, f in enumerate(w.fixes) if f]
    assert rows, "the car tune has a fan hysteresis finding with a fix"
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
    dlg.asm.setText("/tmp/x.asm")
    dlg.theme.setCurrentIndex(dlg.theme.findData("dark"))
    dlg.units["temperature"].setCurrentIndex(dlg.units["temperature"].findData("C"))
    dlg.save()
    assert w.settings.value("setup_done") and w.settings.value("asm") == "/tmp/x.asm"
    assert w.settings.value("units/temperature") == "C" and w.settings.value("ui/theme") == "dark"
    try:
        w.set_theme("dark")
        assert theme.resolve(None) == "dark"
    finally:
        w.set_theme("light")
    w.set_heat(False)
    w.set_heat(True)


@pytest.mark.synth_twin("test_synth_app_tools.py::test_palette_maths_drag_and_history")
def test_palette_maths_drag_and_history(window, car_mpt):
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QTableWidget
    from tsmec.app import commands
    from tsmec.app.celltools import CellTools
    from tsmec.app.widgets import CurvePlot, TableEditor
    from tsmec.cal import curves
    w, app = window
    w._load(str(car_mpt))
    cal = w.tune.cal
    cmds = w.commands()
    kinds = {c.kind for c in cmds}
    assert {"Table", "Feature", "Action"} <= kinds, [(w.tune.tree.topLevelItem(i).text(0), w.tune.tree.topLevelItem(i).childCount()) for i in range(3)]
    hit = commands.match(cmds, "tmphld")[0]
    assert hit.kind == "Table" and hit.title.startswith("TMPHLD")
    assert any("Theme" in c.title for c in commands.match(cmds, "dark"))
    assert commands.match(cmds, "launch")[0].kind in ("Feature", "Table")
    w.command_palette()
    w.palette_box.edit.setText("wottbl")
    w.palette_box.run_current()
    assert w.tune.current() == "WOTTBL" and w.palette_box.isHidden()
    # maths: in the bar and typed into a cell
    ed = TableEditor(cal, cal.by_name["WOTTBL"])
    grid = ed.findChild(QTableWidget)
    for r in (2, 3):
        grid.selectionModel().select(grid.model().index(r, 1), QItemSelectionModel.Select)
    before = [y for _, y in curves.points(cal.by_name["WOTTBL"])]
    ed.findChild(CellTools).maths("+10")
    mid = [y for _, y in curves.points(cal.by_name["WOTTBL"])]
    assert mid[1] == before[1] and mid[2] > before[2] and mid[3] > before[3]
    grid.item(2, 1).setText("=2000")      # typed into a cell: applies to the selection
    after = [y for _, y in curves.points(cal.by_name["WOTTBL"])]
    assert after[2] == after[3] and abs(cal.by_name["WOTTBL"].yaxis.to_eng(after[2], 0xFFFF) - 2000) < 1
    # drag a point on the plot
    plot = ed.findChild(CurvePlot)
    assert plot.editable
    plot.resize(400, 300)
    plot.grab()                           # paints, so the scale is known
    plot.point_dragged.emit(1, 2600.0)
    assert abs(cal.by_name["WOTTBL"].yaxis.to_eng(curves.points(cal.by_name["WOTTBL"])[1][1], 0xFFFF) - 2600) < 1
    # history panel: jump back to the start and forward again
    w.undo_panel.refresh()
    n = len(cal.undo_stack)
    assert n >= 3 and w.undo_panel.list.count() == n + 1
    w.undo_panel.go_to(0)
    assert [y for _, y in curves.points(cal.by_name["WOTTBL"])] == before
    assert "(undone)" in w.undo_panel.list.item(1).text()
    w.undo_panel.go_to(n)
    assert len(cal.undo_stack) == n


def test_review_simple_popout_and_window_memory(window, car_mpt):
    from PySide6.QtWidgets import QTreeWidgetItem
    from tsmec.app import commands
    from tsmec.cal import meta, tabletools
    w, app = window
    w._load(str(car_mpt))
    tune, cal = w.tune, w.tune.cal
    tabletools.nudge(cal, cal.by_name["WOTTBL"], [2], 5)
    tune.refresh_all()
    dlg = commands.ReviewDialog(w, tune.saved, cal, meta.revision_notes(cal) is not None)
    assert dlg.grid.rowCount() == 1 and dlg.grid.item(0, 0).text().startswith("WOTTBL")
    dlg.revert.connect(tune._revert)
    dlg.grid.cellWidget(0, 3).click()
    assert dlg.grid.rowCount() == 0 and tune.changed_tables() == []
    if meta.revision_notes(cal) is not None:
        dlg.note.setPlainText("leaned WOT 2%")
        w.apply_review(dlg)
        assert "leaned WOT 2%" in meta.revision_notes(cal)
    # simple mode hides unused tables and the emulator
    unused = next(n for n, it in tune.items.items() if "(unused)" in it.text(1))
    w.set_advanced(False)
    assert tune.items[unused].isHidden() and not w.tabs.isTabVisible(w.tabs.indexOf(w.emu))
    tune.search.setText(unused.lower())          # an exact search still finds it
    assert not tune.items[unused].isHidden()
    tune.search.setText("")
    w.set_advanced(True)
    assert not tune.items[unused].isHidden()
    # log pops out and comes back
    w.popout_log()
    assert w.tabs.indexOf(w.log) == -1 and w.log_win is not None
    w.log_win.close()
    assert w.tabs.indexOf(w.log) == 1 and w.log_win is None
    # window memory
    tune.go("GOVNER")
    tune.pin("WOTTBL")
    w._save_window()
    assert w.settings.value("ui/last_table") == "GOVNER"
    tune.go("MPSHFT")
    w._restore_pending = True
    while tune.pinned.count():
        tune._unpin(0)
    w._restore_tune_view()
    assert tune.current() == "GOVNER" and tune.pinned.tabText(0) == "WOTTBL"
    assert isinstance(tune.tree.topLevelItem(0), QTreeWidgetItem)


def test_layout_round11(window, car_mpt):
    import json
    from PySide6.QtWidgets import QLabel
    from tsmec.app import startpage
    from tsmec.cal import tablenotes
    from tsmec.cal.cursor import follow_table
    w, app = window
    # start page before a tune is open
    assert isinstance(w.tune.editor.widget(), startpage.StartPage)
    w.start_page.open_path.emit(str(car_mpt))
    tune, cal = w.tune, w.tune.cal
    assert cal is not None and str(car_mpt) in list(w.settings.value("recent_cals") or [])
    # slim tree: value column hidden, value in the tooltip
    assert tune.tree.isColumnHidden(2) and "Now:" in tune.items["WOTTBL"].toolTip(0)
    w.show_values(True)
    assert not tune.tree.isColumnHidden(2)
    w.show_values(False)
    # compact header: first sentence plus a "more" link
    tune.go("WOTTBL")
    assert "more" in tune.ed.desc.text() and "ceiling" not in tune.ed.desc.text()
    tune.ed.desc.linkActivated.emit("more")
    assert "ceiling" in tune.ed.desc.text()
    # notes
    tune.set_note("WOTTBL", "leaned 2% after the pull")
    assert json.loads(tablenotes.path_for(car_mpt).read_text())["WOTTBL"] == "leaned 2% after the pull"
    assert "📝" in tune.items["WOTTBL"].text(0)
    assert any("leaned 2%" in lab.text() for lab in tune.ed.findChildren(QLabel))
    tune.set_note("WOTTBL", "")
    assert not tablenotes.path_for(car_mpt).exists() and "📝" not in tune.items["WOTTBL"].text(0)
    # safety badge
    assert "⛔" in w.health.text() or "⚠" in w.health.text()
    # follow mode
    assert follow_table(cal, {"TPSV": 4.6}, "fuel") == "WOTTBL"
    assert follow_table(cal, {"TPSV": 2.0}, "fuel") == "MAPTBL"
    assert follow_table(cal, {"TPSV": 0.5}, "spark") == "HOTMAP"
    assert follow_table(cal, {}, "fuel") is None
    w.set_follow("fuel")
    w.live_dock.show()
    assert tune.follow == "fuel" and not w.live_dock.isHidden()
    tune.go("GOVNER")
    tune.set_live({"TPSV": 4.6, "MAP": 30, "RPM": 5000})
    assert tune.current() == "WOTTBL"
    tune.set_live({"TPSV": 2.0, "MAP": 12, "RPM": 3000})
    assert tune.current() == "MAPTBL"
    w.set_follow("off")
    tune.set_live({"TPSV": 4.6, "MAP": 30, "RPM": 5000})
    assert tune.current() == "MAPTBL"
    # changed-only box shows changed tables; the undo dock is reachable on its own
    w.undo_dock.show()
    tune.changed_only.setChecked(True)
    assert tune.changed_only.isChecked() and not w.undo_dock.isHidden()
    tune.changed_only.setChecked(False)
    w.live_dock.hide()
    assert not tune.changed_only.isChecked() and w.live_dock.isHidden()


def test_hardware_readiness_gui(window, car_mpt, tmp_path, monkeypatch):
    from tsmec.analysis import pullpack
    from tsmec.app import hwdialogs
    from tsmec.cal import tabletools
    monkeypatch.setenv("TSMEC_REPORTS", str(tmp_path / "reports"))
    w, app = window
    w._load(str(car_mpt))
    cal = w.tune.cal
    dlg = hwdialogs.HardwareCheckDialog(w, ["COM3"], cal)
    dlg.port.setCurrentText(hwdialogs.SIM_LOGGER)
    rep = dlg.run()
    assert rep.ok and dlg.saved_to.exists() and "All steps passed" in dlg.result.text()
    dlg.what.setCurrentIndex(1)
    dlg.port.setCurrentText(hwdialogs.SIM_OSTRICH)
    assert dlg.run().ok and dlg.steps.count() == 7
    dlg.port.setCurrentText("/dev/does-not-exist")
    assert dlg.run().failed.name == "Open the port" and "Stopped at" in dlg.result.text()
    # known good, revert, pre-flight
    w.mark_known_good("ran fine")
    assert w._is_known_good()
    tabletools.nudge(cal, cal.by_name["WOTTBL"], [2], 5)
    w.tune.refresh_all()
    assert not w._is_known_good()
    kg = w.known_good()
    pf = hwdialogs.PreflightDialog(w, "Build BIN", cal, kg[0], "the known-good tune", None)
    assert pf.grid.rowCount() == 1 and "safety errors" in pf.problems and "anyway" in pf.go.text()
    from tsmec.ostrich import demo_image
    pf = hwdialogs.PreflightDialog(w, "Write to Ostrich", cal, kg[0], "the known-good tune", demo_image(cal))
    assert "checksum" not in pf.problems
    pf = hwdialogs.PreflightDialog(w, "Write to Ostrich", cal, kg[0], "x", bytes(0x8000))
    assert "reset vector" in pf.problems
    w.revert_known_good()
    assert w._is_known_good()
    # pull packs make "Compare tunes" available
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    for p in (a, b):
        p.write_text("t,RPM,MAP\n0,1000,10\n0.05,1100,11\n")
    pullpack.write(a, cal, {})
    tabletools.nudge(cal, cal.by_name["WOTTBL"], [2], 5)
    pullpack.write(b, cal, {})
    got = []
    w.analyze.compare.compare_tunes.disconnect()
    w.analyze.compare.compare_tunes.connect(lambda x, y: got.append((x, y)))
    w.analyze.compare.set_rows([{"t": 0, "RPM": 1000}], str(a))
    assert not w.analyze.compare.tunes_btn.isEnabled()
    w.analyze.compare.load_b(str(b))
    assert w.analyze.compare.tunes_btn.isEnabled()
    w.analyze.compare.tunes_btn.click()
    assert got and got[0][0].text() != got[0][1].text()
