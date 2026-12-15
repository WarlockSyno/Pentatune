"""The 'Changed only (n)' checkbox must not resize the search box (windows-smoke-2026-12 #19):
with the Tune tab shown at a fixed width, the search field keeps the same width whether 0, 9
or 99 tables differ from the saved file, and the count stays visible. Synthetic tune, offscreen Qt."""
import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

WIDTH = 900   # the Tune tab is shown at a fixed width, with the table tree pane given room


@pytest.fixture
def tune(tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "settings"))
    app = QApplication.instance() or QApplication([])
    import synth
    from tsmec.app.tunetab import TuneTab
    from tsmec.cal.parser import CalFile

    t = TuneTab()
    t.set_cal(CalFile.load(str(synth.write_synth_mpt(tmp_path / "synth.mpt", synth.LF))))
    t.resize(WIDTH, 600)
    t.show()
    t.split.setSizes([600, 200, 0])   # a realistic tree pane: wide enough for the search to shrink
    app.processEvents()
    yield t, app
    t.hide()
    t.deleteLater()


def _show_n_changed(t, app, monkeypatch, n):
    """Run the real mark_changes() path with the given changed-table count (99 exceeds the synthetic
    tune's table count, so the count is stubbed rather than building 99 tables)."""
    monkeypatch.setattr(t, "changed_tables", lambda: [f"T{i}" for i in range(n)])
    t.mark_changes()
    t.left_panel.layout().activate()
    app.processEvents()
    return t.search.width(), t.changed_only.width(), t.changed_only.text()


def test_search_box_width_is_stable_across_changed_counts(tune, monkeypatch):
    t, app = tune
    widths = {}
    for n in (0, 9, 99):
        widths[n] = _show_n_changed(t, app, monkeypatch, n)
    search = {n: w[0] for n, w in widths.items()}
    assert search[0] == search[9] == search[99], widths
    # the count stays visible in the checkbox label (no count at 0, as before)
    assert widths[0][2] == "Changed only"
    assert widths[9][2] == "Changed only (9)"
    assert widths[99][2] == "Changed only (99)"
