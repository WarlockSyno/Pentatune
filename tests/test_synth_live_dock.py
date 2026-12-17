"""The Live gauge dock must keep updating while samples arrive (replay or live)."""
from __future__ import annotations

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
    w.review_act.setChecked(False)
    yield w, app
    w.tune.dirty = False
    w.close()


def test_live_dock_updates_from_a_sample_without_error(window):
    w, app = window
    w.show()
    w.live_dock.show()
    app.processEvents()
    assert w.live_dock.isVisible()
    seen = {}
    w.live_dash.set_values = lambda vals: seen.update(vals)
    # a sample as the Log tab emits it: MAP and BARO make the derived BOOST channel
    w._live_values({"RPM": 3000.0, "MAP": 20.0, "BARO": 14.5, "TPSV": 2.0})
    assert seen["RPM"] == 3000.0
    assert seen["BOOST"] == pytest.approx(5.5)
