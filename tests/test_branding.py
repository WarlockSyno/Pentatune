"""Pentatune branding: the bundled icon loads at every size, and the reports folder survives the rename."""
from PySide6.QtWidgets import QApplication

from pathlib import Path

from tsmec import hwcheck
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


def test_reports_folder_migrates_the_old_one(tmp_path, monkeypatch):
    """The pre-data-root home folders are moved into the new reports folder once (ticket 31)."""
    monkeypatch.delenv("TSMEC_REPORTS", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    old = tmp_path / "T-SMEC Suite reports"
    old.mkdir()
    (old / "logger-check.txt").write_text("x", encoding="utf-8")
    assert hwcheck.reports_dir() == tmp_path / ".local" / "share" / "pentatune" / "reports"
    assert (hwcheck.reports_dir() / "logger-check.txt").exists()
    assert not any(old.iterdir())
