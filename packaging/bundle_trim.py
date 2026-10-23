"""Which Qt files the PyInstaller bundle drops (#21). Read by packaging/tsmec.spec; unit-tested in tests/test_bundle_trim.py.

The app imports only QtCore, QtGui and QtWidgets (plus the QtSvg and QtDBus libraries that Qt's own image,
icon-engine and platform-theme plugins load). PyInstaller's PySide6 hook still collects whole plugin folders
and the libraries they pull in; this removes the pieces nothing can load. Everything is matched on the
destination path inside the bundle, lower-cased with "/" separators, so the same data covers Linux
(PySide6/Qt/lib/libQt6Quick.so.6), Windows (PySide6/Qt6Quick.dll) and macOS names.

What is NEVER dropped (so the lists below must not name it): the platform plugins xcb, wayland (and its
shell, decoration and graphics-integration plugins), offscreen, minimal, windows and cocoa; the platform
themes (gtk3, xdg desktop portal); the input contexts (compose, ibus); the imageformats and iconengines
(svg is used by the app's icons); styles; Qt6Core, Gui, Widgets, DBus, Svg, XcbQpa, WaylandClient and
Qt6OpenGL (the wayland EGL plugins link it).

Windows only: opengl32sw.dll (Mesa software OpenGL, 20.6 MB), which PyInstaller's PySide6 hook collects
unconditionally; the app never creates an OpenGL context (#37).

Add an entry with its reason; a name here must not be one the GUI needs.
"""
from __future__ import annotations

import re

# Qt modules whose libraries (and PySide6 extension module) are dropped. A name also covers its relatives
# by prefix (Qml -> QmlModels, QmlMeta, QmlWorkerScript; Pdf -> PdfWidgets; Quick -> QuickWidgets).
EXCLUDED_QT_MODULES: dict[str, str] = {
    "Quick": "QtQuick is not imported; only the virtual keyboard plugin loads it",
    "Qml": "QtQml is not imported; only Quick and the virtual keyboard load it",
    "Pdf": "QtPdf is not imported; only the qpdf image plugin loads it",
    "VirtualKeyboard": "the on-screen keyboard plugin; a desktop app uses the system input method",
    "Network": "QtNetwork is not imported; only Qml/Pdf/Quick, the tls and networkinformation plugins and vnc load it",
    "EglFSDeviceIntegration": "support library of the eglfs platform plugin, which is dropped",
    "EglFsKmsSupport": "support library of the eglfs platform plugin, which is dropped",
}

# plugin folder -> {plugin stem (file name without "lib" and extension): reason}; "*" drops the whole folder.
EXCLUDED_PLUGINS: dict[str, dict[str, str]] = {
    "platforms": {
        "qeglfs": "embedded Linux (no X11/Wayland) platform",
        "qlinuxfb": "embedded Linux framebuffer platform",
        "qminimalegl": "test platform, needs the EGL stack",
        "qvkkhrdisplay": "Vulkan direct-to-display platform for embedded boards",
        "qvnc": "VNC server platform",
    },
    "egldeviceintegrations": {"*": "only loaded by the eglfs platform"},
    "generic": {"*": "evdev/tuio input for eglfs and linuxfb; xcb and wayland read input themselves"},
    "networkinformation": {"*": "only loaded by QtNetwork"},
    "tls": {"*": "only loaded by QtNetwork"},
    "platforminputcontexts": {"qtvirtualkeyboardplugin": "the Qt Virtual Keyboard"},
    "imageformats": {"qpdf": "PDF rendering plugin, needs QtPdf"},
}

# Single files (matched on the file name, lower-cased) that nothing in the app loads.
EXCLUDED_FILES: dict[str, str] = {
    "opengl32sw.dll": "Mesa software OpenGL for Qt on Windows (20.6 MB), loaded only when a QOpenGLContext or QRhi is created; "
                      "the app is QtWidgets over the raster backing store and draws its 3D view with QPainter (#37)",
}

TRANSLATIONS = "Qt's own .qm catalogs (qt_*.qm, qtbase_*.qm): the app never installs a QTranslator, so Qt never loads them"

_LIB_EXT = r"(?:so(?:\.\d+)*|dll|dylib)"
_MODULES = "|".join(sorted((m.lower() for m in EXCLUDED_QT_MODULES), key=len, reverse=True))
_QT_LIB = re.compile(rf"^(?:lib)?qt6(?:{_MODULES})\w*\.{_LIB_EXT}$")
# PySide6's own extension modules: QtNetwork.abi3.so, QtNetwork.pyd, QtNetwork.cpython-313-x86_64-linux-gnu.so
_QT_PYMOD = re.compile(rf"^pyside6/qt(?:{_MODULES})\w*\.(?:abi3\.so|pyd|[\w.-]+\.so)$")
_PLUGIN = re.compile(r"(?:^|/)plugins/([^/]+)/([^/]+)$")
_TRANSLATION = re.compile(r"^pyside6/(?:.+/)?translations/[^/]+\.qm$")


def _norm(dest: str) -> str:
    return str(dest).replace("\\", "/").lower()


def _stem(basename: str) -> str:
    base = basename[3:] if basename.startswith("lib") else basename
    return base.split(".", 1)[0]


def is_excluded(dest: str) -> bool:
    """True when the bundle entry named `dest` (its destination path) is dropped."""
    d = _norm(dest)
    base = d.rsplit("/", 1)[-1]
    if base in EXCLUDED_FILES:
        return True
    if _QT_LIB.match(base) or _QT_PYMOD.match(d):
        return True
    if _TRANSLATION.match(d):
        return True
    m = _PLUGIN.search(d)
    if m:
        rules = EXCLUDED_PLUGINS.get(m.group(1))
        if rules and ("*" in rules or _stem(m.group(2)) in rules):
            return True
    return False


def trim(toc):
    """The PyInstaller TOC entries ((dest, source, typecode) tuples) without the excluded ones, in order."""
    return [entry for entry in toc if not is_excluded(entry[0])]
