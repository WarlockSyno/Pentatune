"""Pentatune branding: the bundled icon loads at every size, and the reports folder survives the rename."""
from PySide6.QtWidgets import QApplication

from pathlib import Path

from tsmec import appdata, hwcheck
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
    """The pre-data-root home folders are moved into the new reports folder once (ticket 31).

    Every variable the data root can come from is redirected, so the test means the same thing
    on Linux (XDG_DATA_HOME / ~/.local/share), macOS (HOME) and Windows (LOCALAPPDATA)."""
    monkeypatch.delenv("TSMEC_REPORTS", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    old = tmp_path / "T-SMEC Suite reports"
    old.mkdir()
    (old / "logger-check.txt").write_text("x", encoding="utf-8")
    new = appdata.reports_path()
    assert tmp_path in new.parents                 # the new folder is inside the sandbox, not the real profile
    assert hwcheck.reports_dir() == new
    assert (new / "logger-check.txt").exists()
    assert not any(old.iterdir())
