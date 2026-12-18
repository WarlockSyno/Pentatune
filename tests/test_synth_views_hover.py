"""The hover card on computed views (windows-smoke-2026-12 #51): a frameless, click-through card
that follows the cursor over the 2D grid and the 3D surface, showing the hovered cell's axis
coordinates, the final computed value and a per-source-table breakdown. Synthetic tune, offscreen
Qt; the formatting core is a pure function."""
import os

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("yaml")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from tsmec.app import views as AV
from tsmec.cal import views as V
from tsmec.cal.parser import CalFile


def _view(expression="clamp(MAPTBL[y] + MPSHFT * 0, 0, 900)"):
    return V.parse_views(f"""
- id: hov
  name: Hover test
  x: {{label: MAP, min: 20, max: 100, interval: 40, unit: psi}}
  y: {{label: RPM, min: 0, max: 8000, interval: 4000, unit: rpm}}
  expression: {expression}
  unit: ms
""")[0]


# ----- the pure formatting core ---------------------------------------------------------------

def test_format_hover_lists_the_breakdown():
    title, lines = AV.format_hover(("MAP 60 psi · RPM 4000 rpm", "700.00 ms"),
                                   [("MAPTBL[60]", "650.00", None), ("MPSHFT", "13.70", "overboost fuel cut")])
    assert title == "MAP 60 psi · RPM 4000 rpm"
    assert lines == ["700.00 ms", "MAPTBL[60] = 650.00", "MPSHFT = 13.70 — overboost fuel cut"]


def test_format_hover_with_no_contributions_is_honest():
    title, lines = AV.format_hover(("RPM 0 rpm · Boost 0 psi", "0.00 deg"), [])
    assert title and lines == ["0.00 deg"]


def test_cell_notes_flag_a_clamp_that_bites(synth_lf):
    cal = CalFile.load(synth_lf)
    ev = V.Evaluator(cal)
    _, _, quiet = ev.cell_notes(_view(), 60, 4000)          # the clamp is far away here
    assert quiet == []
    _, _, notes = ev.cell_notes(_view("clamp(MAPTBL[y], 0, 0.1)"), 60, 4000)
    assert notes and "clamp" in notes[0].lower()


# ----- the card over the grid ------------------------------------------------------------------

@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def ed(qapp, synth_lf):
    editor = AV.ViewEditor(CalFile.load(synth_lf), _view(), V.Evaluator(CalFile.load(synth_lf)))
    editor.resize(900, 700)
    editor.show()
    qapp.processEvents()
    yield editor, qapp
    editor.hide()
    editor.deleteLater()


def _hover(widget, pos, qapp):
    ev = QMouseEvent(QEvent.MouseMove, QPointF(pos), QPointF(widget.mapToGlobal(pos)),
                     Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, ev)
    qapp.processEvents()


def _cell_pos(grid, r, c):
    return grid.heat.visualItemRect(grid.heat.item(r, c)).center()


def test_card_shows_coords_value_and_breakdown(ed):
    editor, qapp = ed
    g = editor.grid
    _hover(g.heat.viewport(), _cell_pos(g, 1, 1), qapp)
    assert g.card.isVisible()
    assert "MAP" in g.card.title.text() and "RPM" in g.card.title.text()
    assert "ms" in g.card.body.text()
    assert "MAPTBL" in g.card.body.text() and "MPSHFT" in g.card.body.text()


def test_card_never_takes_clicks_or_focus(ed):
    editor, qapp = ed
    g = editor.grid
    _hover(g.heat.viewport(), _cell_pos(g, 0, 0), qapp)
    assert g.card.isVisible()
    assert g.card.testAttribute(Qt.WA_TransparentForMouseEvents)
    assert g.card.testAttribute(Qt.WA_ShowWithoutActivating)
    assert not g.card.hasFocus()
    # a click still reaches the grid under the card
    press = QMouseEvent(QEvent.MouseButtonPress, QPointF(_cell_pos(g, 0, 0)),
                        QPointF(g.heat.viewport().mapToGlobal(_cell_pos(g, 0, 0))),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(g.heat.viewport(), press)
    qapp.processEvents()
    assert g.heat.item(0, 0).isSelected()
    assert g.card.isVisible()          # the card did not eat the click or disappear


def test_card_updates_only_when_the_cell_changes(ed):
    editor, qapp = ed
    g = editor.grid
    calls = []
    g.hover_provider = lambda r, c: calls.append((r, c)) or ("t", ["l"])
    _hover(g.heat.viewport(), _cell_pos(g, 1, 1), qapp)
    n = len(calls)
    _hover(g.heat.viewport(), _cell_pos(g, 1, 1) + QPoint(1, 1), qapp)    # same cell, sub-pixel move
    assert len(calls) == n
    _hover(g.heat.viewport(), _cell_pos(g, 0, 2), qapp)
    assert len(calls) == n + 1 and calls[-1] == (0, 2)
    g.hover_provider = editor._hover_card                                  # real content follows the cell
    _hover(g.heat.viewport(), _cell_pos(g, 0, 0), qapp)                    # a move to a new cell refreshes it
    assert "RPM 8000" in g.card.title.text()


def test_card_hides_on_leave(ed):
    editor, qapp = ed
    g = editor.grid
    _hover(g.heat.viewport(), _cell_pos(g, 1, 1), qapp)
    assert g.card.isVisible()
    QApplication.sendEvent(g.heat.viewport(), QEvent(QEvent.Leave))
    qapp.processEvents()
    assert not g.card.isVisible()


def test_card_follows_the_3d_surface(ed):
    editor, qapp = ed
    g = editor.grid
    g.set_mode("3d")
    g.surface.resize(800, 600)
    g.surface.grab()                                   # paint once so points can be picked
    q, _ = g.surface._proj(1, 1, g.surface.z[1][1])
    _hover(g.surface, q.toPoint(), qapp)
    assert g.card.isVisible()
    assert "MAPTBL" in g.card.body.text()
    QApplication.sendEvent(g.surface, QEvent(QEvent.Leave))
    qapp.processEvents()
    assert not g.card.isVisible()


def _gap_pos(grid, r, c):
    """The centre of a cell that has no item (a gap), from the table's viewport geometry."""
    return QPoint(grid.heat.columnViewportPosition(c) + grid.heat.columnWidth(c) // 2,
                  grid.heat.rowViewportPosition(r) + grid.heat.rowHeight(r) // 2)


def test_card_shows_a_no_data_line_over_gaps(qapp):
    from tsmec.app.widgets import GridView
    g = GridView()
    g.resize(600, 500)
    g.show()
    qapp.processEvents()
    g.set_grid(["y1", "y0"], ["x0", "x1", "x2"], [[1.0, None, 3.0], [4.0, 5.0, 6.0]])   # (0, 1) is a gap
    g.hover_provider = lambda r, c: None if (r, c) == (0, 1) else (f"cell {r},{c}", ["v"])
    _hover(g.heat.viewport(), _cell_pos(g, 1, 2), qapp)
    assert g.card.isVisible() and "cell 1,2" in g.card.title.text()
    _hover(g.heat.viewport(), _gap_pos(g, 0, 1), qapp)
    assert g.card.isVisible()
    assert "No data" in g.card.title.text() or "No data" in g.card.body.text()
    g.hide()
    g.deleteLater()
