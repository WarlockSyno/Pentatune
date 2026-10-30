"""Where the app keeps its QSettings: Pentatune/Pentatune, with a one-time copy of the old tsmec/suite keys."""
from __future__ import annotations

import os

from PySide6.QtCore import QSettings

ORG = APP = "Pentatune"
OLD_ORG, OLD_APP = "tsmec", "suite"      # the names before the rename; read once, never written or deleted
FORMAT = QSettings.NativeFormat          # registry on Windows; tests switch it to .ini files under a tmp path


def migrate(new: QSettings, old: QSettings) -> int:
    """Copy every key of `old` into `new`, but only while `new` has no keys at all. `old` is left untouched.
    Returns the number of keys copied."""
    if new.allKeys():
        return 0
    keys = old.allKeys()
    for k in keys:
        new.setValue(k, old.value(k))
    if keys:
        new.sync()
    return len(keys)


def open_settings() -> QSettings:
    """TSMEC_SETTINGS (an .ini file, used by tests) wins and is never migrated into; otherwise the
    Pentatune/Pentatune store (registry on Windows, ~/.config/Pentatune/Pentatune.conf on Linux)."""
    path = os.environ.get("TSMEC_SETTINGS")
    if path:
        return QSettings(path, QSettings.IniFormat)
    new = QSettings(FORMAT, QSettings.UserScope, ORG, APP)
    migrate(new, QSettings(FORMAT, QSettings.UserScope, OLD_ORG, OLD_APP))
    return new


def _settings() -> QSettings:
    from .settings import open_settings     # TSMEC_SETTINGS (.ini, tests) or Pentatune/Pentatune
    return open_settings()


def str_list(v) -> list[str]:
    """A QSettings list value: a one-item list comes back as a plain string, and none as None."""
    if not v:
        return []
    return [v] if isinstance(v, str) else [str(x) for x in v]
