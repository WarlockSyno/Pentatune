# PyInstaller spec: one-folder build of the desktop app for Windows or Linux.
# Run on the target OS:  pyinstaller packaging/tsmec.spec --noconfirm
# Output: dist/pentatune/ (zip it; no install needed, runs from a USB stick). It holds two executables
# from one Analysis: pentatune (windowed on Windows: the GUI) and pentatune-cli (a console program, so
# `pentatune-cli check tune.mpt` prints in a terminal; the windowed exe cannot). Both share the libraries.
from pathlib import Path

import importlib.util

root = Path(SPECPATH).parent

# THIRD_PARTY_LICENSES.txt is generated from the installed package metadata (see the script), into a "licenses"
# folder next to PyInstaller's own work folder (`workpath` is <--workpath>/tsmec). With the default workpath that is
# build/licenses, which the installer and the AppImage/Flatpak recipes read; with --workpath it follows, so a build
# into a temp folder leaves nothing untracked in the repo (#38).
_gen_spec = importlib.util.spec_from_file_location(
    "gen_third_party_licenses", root / "scripts" / "gen_third_party_licenses.py")
_gen = importlib.util.module_from_spec(_gen_spec)
_gen_spec.loader.exec_module(_gen)
third_party = _gen.write(Path(workpath).parent / "licenses" / "THIRD_PARTY_LICENSES.txt")

# Drops the Qt libraries, plugins and translations the app can never load (see packaging/bundle_trim.py).
_trim_spec = importlib.util.spec_from_file_location("bundle_trim", root / "packaging" / "bundle_trim.py")
bundle_trim = importlib.util.module_from_spec(_trim_spec)
_trim_spec.loader.exec_module(bundle_trim)

a = Analysis(
    [str(root / "packaging" / "launch.py")],
    pathex=[str(root / "src")],
    datas=[
        (str(root / "src" / "tsmec" / "app" / "assets"), "tsmec/app/assets"),
        (str(root / "docs" / "user-guide.md"), "tsmec/app/assets"),
        (str(root / "LICENSE"), "licenses"),
        (str(root / "NOTICE"), "licenses"),
        (str(third_party), "licenses"),
    ],
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtQuick", "PySide6.Qt3DCore"],
)
a.binaries = bundle_trim.trim(a.binaries)
a.datas = bundle_trim.trim(a.datas)

pyz = PYZ(a.pure)
icon = str(root / "packaging" / "pentatune.ico")
# console=False is the Windows GUI subsystem; on Linux the flag changes nothing (both print to the terminal).
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="pentatune", console=False, icon=icon)
cli_exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="pentatune-cli", console=True, icon=icon)
coll = COLLECT(exe, cli_exe, a.binaries, a.datas, name="pentatune")
