# PyInstaller spec: one-folder build of the desktop app for Windows or Linux.
# Run on the target OS:  pyinstaller packaging/tsmec.spec --noconfirm
# Output: dist/pentatune/ (zip it; no install needed, runs from a USB stick).
from pathlib import Path

root = Path(SPECPATH).parent

a = Analysis(
    [str(root / "packaging" / "launch.py")],
    pathex=[str(root / "src")],
    datas=[(str(root / "src" / "tsmec" / "app" / "assets"), "tsmec/app/assets")],
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtQuick", "PySide6.Qt3DCore"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="pentatune", console=False,
          icon=str(root / "packaging" / "pentatune.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="pentatune")
