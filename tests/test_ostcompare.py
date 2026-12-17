"""Round 15 widgets: the replay hit bar (click/drag/double-click semantics) and the
Ostrich compare-on-connect dialog (per-table keep-or-take choices)."""
import pytest


pytest.importorskip("PySide6")


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class _Ev:
    def __init__(self, x):
        from PySide6.QtCore import QPointF
        self._p = QPointF(x, 10.0)

    def position(self):
        return self._p


def test_hit_bar_maps_x_to_rows_and_clears_on_new_rows(qapp):
    from tsmec.app.ostcompare import HitBar
    bar = HitBar()
    bar.resize(1000, 20)
    bar.set_rows(1000)
    assert bar._row(250.0) == 250 and bar._row(-9.0) == 0 and bar._row(999.9) == 999
    bar.set_hits([10, 20])
    bar.set_range((10, 50))
    bar.set_rows(500)                          # new log: everything resets
    assert bar.hits == [] and bar.range is None
    assert bar._row(999.0) == 499 and bar._row(250.0) == 125   # rows now compress into 500


def test_hit_bar_click_jumps_and_keeps_the_old_range(qapp):
    from tsmec.app.ostcompare import HitBar
    bar = HitBar()
    bar.resize(1000, 20)
    bar.set_rows(1000)
    bar.set_range((100, 400))
    jumps, ranges = [], []
    bar.jump.connect(jumps.append)
    bar.range_changed.connect(ranges.append)
    bar.mousePressEvent(_Ev(700.4))
    bar.mouseReleaseEvent(_Ev(702.0))          # two rows apart: under the drag threshold
    assert jumps == [700] and ranges == [] and bar.range == (100, 400)


def test_hit_bar_drag_selects_a_range_without_jumping(qapp):
    from tsmec.app.ostcompare import HitBar
    bar = HitBar()
    bar.resize(1000, 20)
    bar.set_rows(1000)
    jumps, ranges = [], []
    bar.jump.connect(jumps.append)
    bar.range_changed.connect(ranges.append)
    bar.mousePressEvent(_Ev(700.0))
    bar.mouseMoveEvent(_Ev(300.0))
    bar.mouseReleaseEvent(_Ev(300.0))          # backwards drag: stored sorted
    assert ranges == [(300, 700)] and bar.range == (300, 700) and jumps == []


def test_hit_bar_double_click_clears_the_range(qapp):
    from tsmec.app.ostcompare import HitBar
    bar = HitBar()
    bar.resize(1000, 20)
    bar.set_rows(1000)
    bar.set_range((10, 20))
    ranges = []
    bar.range_changed.connect(ranges.append)
    bar.mouseDoubleClickEvent(_Ev(500.0))
    assert ranges[-1] is None and bar.range is None


@pytest.mark.synth_twin("test_synth_ostcompare_reconcile.py::test_old_and_new_values_shown_per_row",
                         "test_synth_ostcompare_reconcile.py::test_apply_needs_every_row_resolved_and_button_names_action")
def test_ostrich_compare_counts_diffs_and_returns_per_table_choices(qapp, car_mpt):
    from tsmec.app.ostcompare import OstrichCompareDialog
    from tsmec.cal.parser import CalFile
    cal = CalFile.load(car_mpt)
    names = ["MPSHFT", "GOVNER"]
    ost = {n: [d.value for d in cal.by_name[n].data] for n in names}
    ost["MPSHFT"][0] += 1
    ost["GOVNER"] = [v + 1 for v in ost["GOVNER"]]
    dlg = OstrichCompareDialog(None, cal, ost, names)
    # the Cells column is the number of differing cells, computed here independently
    for r, n in enumerate(names):
        want = sum(1 for d, v in zip(cal.by_name[n].data, ost[n]) if d.value != v)
        assert dlg.grid.item(r, 2).text() == str(want)
    assert dlg.choices() == {}                                # starts unresolved (ticket 39)
    dlg.set_all("upload")
    assert set(dlg.choices().values()) == {"upload"}
    dlg.set_all("take")
    assert dlg.choices() == {"MPSHFT": "take", "GOVNER": "take"}
    dlg.boxes["GOVNER"].setCurrentIndex(dlg.boxes["GOVNER"].findData("upload"))   # one table back to keep-tune
    assert dlg.choices() == {"MPSHFT": "take", "GOVNER": "upload"}
    assert dlg.grid.item(0, 0).text() == "MPSHFT"             # rows are the named tables, in order
    assert dlg.grid.rowCount() == 2
