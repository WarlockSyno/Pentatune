"""Pentatune branding: the bundled icon loads at every size, and the reports folder survives the rename."""
from PySide6.QtWidgets import QApplication

from tsmec import APP_NAME, hwcheck
from tsmec.app import icons


def test_app_icon_has_every_size():
    QApplication.instance() or QApplication([])
    ic = icons.app_icon()
    assert not ic.isNull()
    for s in (16, 32, 48, 256):
        pm = ic.pixmap(s, s)
        assert not pm.isNull() and pm.width() == s
        img = pm.toImage()
        assert img.pixelColor(s // 2, s // 2).alpha() > 0       # drawn, not an empty pixmap


def test_reports_folder_keeps_the_old_one(tmp_path, monkeypatch):
    monkeypatch.delenv("TSMEC_REPORTS", raising=False)
    monkeypatch.setattr(hwcheck.Path, "home", lambda: tmp_path)
    assert hwcheck.reports_dir() == tmp_path / f"{APP_NAME} reports"
    (tmp_path / "T-SMEC Suite reports").mkdir()
    assert hwcheck.reports_dir() == tmp_path / "T-SMEC Suite reports"
