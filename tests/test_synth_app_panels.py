"""Ticket 40 on the synthetic tune (tests/synth.py): the Boost and Knock auto-tune panels
never leave "Apply to tune" enabled while the tool is unavailable, Boost/Knock apply takes
the same restore point Fuel does, and each panel names the channels and conditions it needs
before any sample exists. Runs without the private fixtures (offscreen Qt).

The default synthetic tune has no DCWOT / T2DCWOT / WOTMAP / HOTMAP tables, which is exactly
the "tool unavailable" state; _boost_synth() adds them so the apply path can be exercised.
"""
import pytest

pytest.importorskip("PySide6")

import synth
import test_synth_app  # noqa: E402

window = test_synth_app.window      # the GUI fixture


def _boost_synth(tmp_path, turbo2: bool = False):
    tables = synth.default_tables() + [
        synth.byte_curve("T2DCWOT" if turbo2 else "DCWOT", [(60, 40), (100, 60), (140, 80)],
                         lname="Wastegate duty",
                         xaxis="Boost 0 25.5 psi", yaxis="Duty 0 100 %", extra={"mpmapaxis": "y"}),
        synth.byte_curve("WOTMAP", [(40, 100), (80, 90), (120, 80)], lname="Spark at WOT",
                         xaxis="MAP 0 29.4 psi", yaxis="Spark 0 25.5 deg", extra={"mpmapaxis": "x"}),
        synth.byte_curve("HOTMAP", [(40, 100), (80, 95), (120, 90)], lname="Spark part throttle",
                         xaxis="MAP 0 29.4 psi", yaxis="Spark 0 25.5 deg", extra={"mpmapaxis": "x"}),
    ]
    return synth.write_synth_mpt(tmp_path / "boost.mpt", synth.LF, tables=tables)


def _duty(cal):
    from tsmec.cal import curves
    return [y for _, y in curves.points(cal.by_name["DCWOT"])]


# --- Apply disabled with a reason while the required table is missing -----------------------

def test_boost_and_knock_apply_are_disabled_while_their_table_is_missing(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    app.processEvents()
    for panel, table in ((w.log.boost, "DCWOT"), (w.log.knock, "WOTMAP")):
        assert not panel.apply_btn.isEnabled(), panel.status.text()
        assert table in panel.status.text()
        assert table in panel.apply_btn.toolTip()
        n = len(panel.status.text())
        panel.apply()                     # stays a no-op, and says nothing new
        app.processEvents()
        assert not panel.apply_btn.isEnabled()
        assert len(panel.status.text()) == n


def test_boost_apply_reenables_on_the_turbo_2_table_when_it_exists(window, tmp_path):
    w, app = window
    w._load(str(_boost_synth(tmp_path, turbo2=True)))
    app.processEvents()
    boost = w.log.boost
    assert not boost.apply_btn.isEnabled()        # turbo 1's DCWOT is missing
    assert "DCWOT" in boost.status.text()
    boost.which.setCurrentIndex(1)        # Turbo 2 (T2DCWOT): the table this tune does have
    app.processEvents()
    assert boost.tool is not None
    assert "T2DCWOT" in boost.needs.text()
    boost.refresh()
    assert not boost.apply_btn.isEnabled()        # no samples yet
    for _ in range(16):
        boost.feed({"MAP": 18.7, "BSTT": 6.0, "TPSV": 4.5, "RPM": 4000}, live=False)
    boost.refresh()
    assert boost.apply_btn.isEnabled()


# --- the zero-state readiness line ----------------------------------------------------------

def test_panels_list_the_channels_they_need_before_any_sample(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    app.processEvents()
    for ch in ("MAP", "TPSV", "COOL", "RPM", "AFR"):
        assert ch in w.log.autotune.needs.text(), ch
    for ch in ("DCWOT", "MAP", "BSTT", "TPSV", "RPM", "full throttle"):
        assert ch in w.log.boost.needs.text(), ch
    for ch in ("WOTMAP", "HOTMAP", "RT1", "MAP", "TPSV"):
        assert ch in w.log.knock.needs.text(), ch


# --- Boost and Knock apply take a restore point, in one undo step ---------------------------

def test_boost_apply_takes_a_restore_point_and_is_one_undo_step(window, tmp_path):
    from tsmec.cal import history
    w, app = window
    w._load(str(_boost_synth(tmp_path)))
    app.processEvents()
    boost = w.log.boost
    for _ in range(16):
        boost.feed({"MAP": 18.7, "BSTT": 6.0, "TPSV": 4.5, "RPM": 4000}, live=False)
    boost.refresh()
    before = _duty(w.tune.cal)
    calls = []
    real = boost.before_apply
    boost.before_apply = lambda: (calls.append(1), real())[1]
    boost.apply()
    app.processEvents()
    assert calls == [1]                           # the main window's hook ran
    notes = [s.note for s in history.snapshots(w.tune.cal.path)]
    assert "Before boost auto tune" in notes
    assert _duty(w.tune.cal) != before
    w.tune.cal.undo()
    assert _duty(w.tune.cal) == before


def test_knock_apply_takes_a_restore_point_and_is_one_undo_step(window, tmp_path):
    from tsmec.cal import curves, history
    w, app = window
    w._load(str(_boost_synth(tmp_path)))
    app.processEvents()
    knock = w.log.knock
    for _ in range(3):
        knock.feed({"RT1": 3.0, "MAP": 20.0, "TPSV": 4.5, "RPM": 5000}, live=False)
    knock.refresh()
    assert knock.apply_btn.isEnabled()
    before = [y for _, y in curves.points(w.tune.cal.by_name["WOTMAP"])]
    calls = []
    real = knock.before_apply
    knock.before_apply = lambda: (calls.append(1), real())[1]
    knock.apply()
    app.processEvents()
    assert calls == [1]
    notes = [s.note for s in history.snapshots(w.tune.cal.path)]
    assert "Before knock auto tune" in notes
    assert [y for _, y in curves.points(w.tune.cal.by_name["WOTMAP"])] != before
    w.tune.cal.undo()
    assert [y for _, y in curves.points(w.tune.cal.by_name["WOTMAP"])] == before


def test_knock_without_a_restore_point_does_not_apply(window, tmp_path):
    from tsmec.cal import curves
    w, app = window
    w._load(str(_boost_synth(tmp_path)))
    app.processEvents()
    knock = w.log.knock
    for _ in range(3):
        knock.feed({"RT1": 3.0, "MAP": 20.0, "TPSV": 4.5, "RPM": 5000}, live=False)
    knock.refresh()
    before = [y for _, y in curves.points(w.tune.cal.by_name["WOTMAP"])]
    knock.before_apply = lambda: False            # the user declined to go on without one
    knock.apply()
    app.processEvents()
    assert [y for _, y in curves.points(w.tune.cal.by_name["WOTMAP"])] == before


# --- Fuel regression: the apply path keeps its restore point and one undo step --------------

def test_fuel_apply_keeps_a_restore_point_and_one_undo_step(window, synth_lf):
    from tsmec.cal import curves
    w, app = window
    w._load(str(synth_lf))
    fuel = w.log.autotune
    rows = [{"t": i * 0.5, "RPM": 3000, "MAP": 30.0, "TPSV": 2.0, "AFRatio": 12.0, "COOL": 190}
            for i in range(100)]
    fuel.run_rows(rows)
    app.processEvents()
    assert fuel.apply_btn.isEnabled()
    before = [y for _, y in curves.points(w.tune.cal.by_name["MAPTBL"])]
    calls = []
    real = fuel.before_apply
    fuel.before_apply = lambda: (calls.append(1), real())[1]
    fuel.apply()
    app.processEvents()
    assert calls == [1]
    assert [y for _, y in curves.points(w.tune.cal.by_name["MAPTBL"])] != before
    w.tune.cal.undo()
    assert [y for _, y in curves.points(w.tune.cal.by_name["MAPTBL"])] == before
