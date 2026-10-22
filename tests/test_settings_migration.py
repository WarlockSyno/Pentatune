"""#24: settings live under Pentatune/Pentatune; old tsmec/suite keys are copied once, never touched."""
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings


@pytest.fixture
def ini_scope(tmp_path, monkeypatch):
    """The app's QSettings as .ini files under tmp_path instead of the real registry / ~/.config."""
    from tsmec.app import settings
    monkeypatch.delenv("TSMEC_SETTINGS", raising=False)
    monkeypatch.setattr(settings, "FORMAT", QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path))
    return tmp_path


def _old(tmp_path):
    s = QSettings(QSettings.IniFormat, QSettings.UserScope, "tsmec", "suite")
    assert Path(s.fileName()).resolve().is_relative_to(tmp_path.resolve())   # never the real user settings
    s.setValue("wb_port", "COM7")
    s.setValue("units/temp", "C")
    s.sync()
    return s.fileName()


def test_first_run_copies_old_keys_and_leaves_the_old_store_alone(ini_scope):
    from tsmec.app.settings import open_settings
    old_file = _old(ini_scope)
    before = open(old_file, "rb").read()
    s = open_settings()
    assert s.fileName().replace("\\", "/").endswith("Pentatune/Pentatune.ini")
    assert s.value("wb_port") == "COM7" and s.value("units/temp") == "C"
    assert open(old_file, "rb").read() == before


def test_copy_happens_only_while_the_new_store_is_empty(ini_scope):
    from tsmec.app.settings import open_settings
    _old(ini_scope)
    s = open_settings()
    s.setValue("wb_port", "COM9")
    s.sync()
    old = QSettings(QSettings.IniFormat, QSettings.UserScope, "tsmec", "suite")
    old.setValue("fresh_old_key", 1)
    old.sync()
    s2 = open_settings()
    assert s2.value("wb_port") == "COM9" and not s2.contains("fresh_old_key")


def test_no_old_store_means_an_empty_new_one(ini_scope):
    from tsmec.app.settings import open_settings
    assert open_settings().allKeys() == []


def test_env_override_wins_and_never_migrates(ini_scope, monkeypatch):
    from tsmec.app.settings import open_settings
    _old(ini_scope)
    override = ini_scope / "override.ini"
    monkeypatch.setenv("TSMEC_SETTINGS", str(override))
    s = open_settings()
    assert Path(s.fileName()).resolve() == Path(override).resolve() and s.allKeys() == []


def test_both_modules_use_it(ini_scope):
    from tsmec.app import main, panels
    _old(ini_scope)
    for mod in (main, panels):
        st = mod._settings()
        assert st.fileName().replace("\\", "/").endswith("Pentatune/Pentatune.ini")
        assert st.value("wb_port") == "COM7"
