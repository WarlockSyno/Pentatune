# PyInstaller spec: one-folder build of the desktop app for Windows or Linux.
# Run on the target OS:  pyinstaller packaging/tsmec.spec --noconfirm
# Output: dist/pentatune/ (zip it; no install needed, runs from a USB stick).
from pathlib import Path

import importlib.util

root = Path(SPECPATH).parent

# THIRD_PARTY_LICENSES.txt is generated from the installed package metadata (see the script), into
# build/licenses/, which the installer and the AppImage/Flatpak recipes also read.
_gen_spec = importlib.util.spec_from_file_location(
    "gen_third_party_licenses", root / "scripts" / "gen_third_party_licenses.py")
_gen = importlib.util.module_from_spec(_gen_spec)
_gen_spec.loader.exec_module(_gen)
third_party = _gen.write(root / "build" / "licenses" / "THIRD_PARTY_LICENSES.txt")

a = Analysis(
    [str(root / "packaging" / "launch.py")],
    pathex=[str(root / "src")],
    datas=[
        (str(root / "src" / "tsmec" / "app" / "assets"), "tsmec/app/assets"),
        (str(root / "LICENSE"), "licenses"),
        (str(root / "NOTICE"), "licenses"),
        (str(third_party), "licenses"),
    ],
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtQuick", "PySide6.Qt3DCore"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="pentatune", console=False,
          icon=str(root / "packaging" / "pentatune.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="pentatune")
