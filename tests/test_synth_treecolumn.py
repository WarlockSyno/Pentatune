"""The tree's middle column header reads "Description" (windows-smoke-2026-12 #18), not the old
"What it is" label. Synthetic tune, offscreen Qt."""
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


def test_tree_middle_column_header_is_description(window, synth_lf):
    w, app = window
    w._load(str(synth_lf))
    headers = [w.tune.tree.headerItem().text(i) for i in range(w.tune.tree.columnCount())]
    assert headers == ["Table", "Description", "Value"]
