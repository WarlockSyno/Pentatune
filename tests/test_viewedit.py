"""Editing computed views back into their curves (cal.viewedit, app.views.ViewEditDialog)."""
import random

import pytest

from tsmec.cal import viewedit as VE
from tsmec.cal import views as V
from tsmec.cal.parser import CalFile


def _view(vid):
    return next(v for v in V.builtin() if v.id == vid)


def _grid(cal, view):
    return V.Evaluator(cal).grid(view)


def test_single_cell_duty_edit_is_exact_and_one_undo_step(car_mpt):
    cal, view = CalFile.load(car_mpt), _view("wg_duty_t1")
    g = _grid(cal, view)
    req = VE.requests_from_op(g, [(5, 6)], ("add", 2))
    opts = VE.options(cal, view, req)
    best = opts[0]
    assert best.tables == ["DCWOT"] and best.miss == 0
    VE.apply(cal, best.result)
    after = _grid(cal, view)
    assert after[5][6] == pytest.approx(req[(5, 6)])
    assert after == best.result.after            # the preview showed exactly what was written
    cal.undo()
    assert _grid(cal, view) == g


def test_preview_is_honest_and_nothing_outside_moves(car_mpt):
    """For random edits and every option: applying gives exactly the previewed grid, and every cell
    the preview says won't move doesn't."""
    view = _view("timing_full")
    rnd = random.Random(7)
    base = CalFile.load(car_mpt)
    g = _grid(base, view)
    for _ in range(4):
        r, c = rnd.randrange(len(g)), rnd.randrange(len(g[0]))
        req = VE.requests_from_op(g, [(r, c)], ("add", rnd.choice([-2, -1, 1, 2])))
        for o in VE.options(base, view, req):
            cal = CalFile.load(car_mpt)
            VE.apply(cal, o.result)
            after = _grid(cal, view)
            assert after == o.result.after
            moved = o.result.moved()
            for rr, row in enumerate(after):
                for cc, v in enumerate(row):
                    if (rr, cc) not in moved:
                        assert v == pytest.approx(g[rr][cc])


def test_one_cell_moves_only_the_points_around_it(car_mpt):
    cal, view = CalFile.load(car_mpt), _view("timing_full")
    g = _grid(cal, view)
    xs = view.x.values
    col = xs.index(3000.0)
    r = VE.solve(cal, view, VE.requests_from_op(g, [(10, col)], ("add", 2)), ["GOVNER"])
    gx = [x for x, _ in V.curve_points(cal.by_name["GOVNER"])]
    lo = max(x for x in gx if x <= 3000)
    hi = min(x for x in gx if x > 3000)
    assert r.changes and all(ch.x in (lo, hi) for ch in r.changes)
    assert abs(r.achieved((10, col)) - g[10][col] - 2) <= 0.25     # within half a GOVNER count


def test_rows_fit_and_options_rank(car_mpt):
    cal, view = CalFile.load(car_mpt), _view("wg_duty_t1")
    g = _grid(cal, view)
    row = [(4, c) for c in range(len(g[0]))]
    opts = VE.options(cal, view, VE.requests_from_op(g, row, ("add", 1)))
    assert opts[0].tables == ["DCWOT"] and opts[0].miss == 0            # a boost row is DCWOT's job
    assert {o.label for o in opts} >= {"Change DCWOT", "Change DCWADJ", "Change all of them together"}
    assert all(a.score <= b.score for a, b in zip(opts, opts[1:]))


def test_locked_or_unreachable(car_mpt):
    cal, view = CalFile.load(car_mpt), _view("wg_duty_t1")
    g = _grid(cal, view)
    r = VE.solve(cal, view, VE.requests_from_op(g, [(0, 0)], ("add", 1)), [])
    assert not r.changes and r.notes


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_view_editor_preview_and_apply(qapp, car_mpt):
    from tsmec.app.views import ViewEditor
    cal, view = CalFile.load(car_mpt), _view("wg_duty_t1")
    ed = ViewEditor(cal, view, V.Evaluator(cal))
    assert ed.preview([], "+2", show=False) is None and "Select" in ed.msg.text()
    assert ed.preview([(5, 6)], "bogus", show=False) is None
    seen = []
    ed.applied.connect(lambda: seen.append(1))
    dlg = ed.preview([(5, 6)], "+2", show=False)
    assert dlg.list.count() == len(dlg.opts) >= 2 and dlg.points.count() >= 1
    assert dlg.grid.item(5, 6).font().bold()
    dlg.list.setCurrentRow(1)
    chosen = dlg.current
    dlg.apply()
    assert seen == [1] and _grid(cal, view) == chosen.result.after


def test_preview_button_and_3d_selection(qapp, car_mpt, monkeypatch):
    from PySide6.QtWidgets import QPushButton
    from tsmec.app import views as AV
    cal = CalFile.load(car_mpt)
    ed = AV.ViewEditor(cal, _view("wg_duty_t1"), V.Evaluator(cal))
    monkeypatch.setattr(AV.ViewEditDialog, "open", lambda self: None)   # never a modal in tests
    # the Preview button used to pass clicked(False) in as the cells: "Select one or more cells first."
    ed.grid.heat.setCurrentCell(3, 3)
    ed.op.setText("+1")
    next(b for b in ed.findChildren(QPushButton) if b.text().startswith("Preview")).click()
    assert ed.dialog is not None and ed.msg.text() == ""
    # 3D: clicking a drawn point selects that cell in the shared selection; Ctrl+click adds one
    g = ed.grid
    g.set_mode("3d")
    g.resize(900, 700)
    s = g.surface
    s.resize(900, 600)
    s.grab()                                       # paint once so points can be picked
    n = g.heat.rowCount()
    q, _ = s._proj(2, 1, s.z[1][2])
    assert s.point_at(q) == (1, 2)
    s.clicked.emit(1, 2, False)
    assert ed.selected_cells() == [(n - 2, 2)]
    s.clicked.emit(0, 0, True)
    assert ed.selected_cells() == sorted([(n - 2, 2), (n - 1, 0)])
    assert s.selected == {(1, 2), (0, 0)}
    s.clicked.emit(0, 0, True)                     # Ctrl+click again: off
    assert ed.selected_cells() == [(n - 2, 2)]
    g.set_mode("2d")
