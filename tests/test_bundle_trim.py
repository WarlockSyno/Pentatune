"""Bundle trim (#21): which Qt files are dropped from the PyInstaller bundle and which must always stay.

Pure name matching (no build, no Qt). Linux, Windows and macOS file names are checked because the spec runs on
each OS; none of the Windows or macOS behaviour is run here.
"""
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("bundle_trim", ROOT / "packaging" / "bundle_trim.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bt = _load()

# (as PyInstaller names them: the destination path inside the bundle)
DROPPED = [
    # Linux (PySide6 wheel layout: PySide6/Qt/lib, PySide6/Qt/plugins, PySide6/Qt/translations)
    "PySide6/Qt/lib/libQt6Quick.so.6", "PySide6/Qt/lib/libQt6Qml.so.6", "PySide6/Qt/lib/libQt6QmlModels.so.6",
    "PySide6/Qt/lib/libQt6QmlMeta.so.6", "PySide6/Qt/lib/libQt6QmlWorkerScript.so.6",
    "PySide6/Qt/lib/libQt6Pdf.so.6", "PySide6/Qt/lib/libQt6Quick.dylib", "PySide6/Qt/lib/libQt6VirtualKeyboard.so.6",
    "PySide6/Qt/lib/libQt6VirtualKeyboardQml.so.6", "PySide6/Qt/lib/libQt6Network.so.6",
    "PySide6/Qt/lib/libQt6EglFSDeviceIntegration.so.6", "PySide6/Qt/lib/libQt6EglFsKmsSupport.so.6",
    "PySide6/QtNetwork.abi3.so",
    "PySide6/Qt/plugins/platforms/libqeglfs.so", "PySide6/Qt/plugins/platforms/libqlinuxfb.so",
    "PySide6/Qt/plugins/platforms/libqminimalegl.so", "PySide6/Qt/plugins/platforms/libqvkkhrdisplay.so",
    "PySide6/Qt/plugins/platforms/libqvnc.so",
    "PySide6/Qt/plugins/egldeviceintegrations/libqeglfs-kms-egldevice-integration.so",
    "PySide6/Qt/plugins/generic/libqevdevtouchplugin.so",
    "PySide6/Qt/plugins/networkinformation/libqglib.so", "PySide6/Qt/plugins/tls/libqopensslbackend.so",
    "PySide6/Qt/plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so",
    "PySide6/Qt/plugins/imageformats/libqpdf.so",
    "PySide6/Qt/translations/qt_de.qm", "PySide6/Qt/translations/qtbase_fr.qm",
    # Windows (PySide6 wheel layout: DLLs in PySide6/, plugins in PySide6/plugins, translations in PySide6/translations)
    "PySide6/Qt6Quick.dll", "PySide6/Qt6Qml.dll", "PySide6/Qt6Pdf.dll", "PySide6/Qt6VirtualKeyboard.dll",
    "PySide6/Qt6Network.dll", "PySide6\\Qt6Quick.dll", "PySide6/QtNetwork.pyd",
    "PySide6/plugins/imageformats/qpdf.dll", "PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll",
    "PySide6/plugins/tls/qschannelbackend.dll", "PySide6/plugins/networkinformation/qnetworklistmanager.dll",
    "PySide6/translations/qt_es.qm",
    "PySide6/opengl32sw.dll", "PySide6\\OpenGL32SW.DLL",   # Mesa software OpenGL, 20.6 MB (#37)
]

KEPT = [
    # Linux: every platform the GUI may start on, the themes, input contexts, image and icon plugins
    "PySide6/Qt/plugins/platforms/libqxcb.so", "PySide6/Qt/plugins/platforms/libqwayland.so",
    "PySide6/Qt/plugins/platforms/libqoffscreen.so", "PySide6/Qt/plugins/platforms/libqminimal.so",
    "PySide6/Qt/plugins/wayland-shell-integration/libxdg-shell.so",
    "PySide6/Qt/plugins/wayland-decoration-client/libbradient.so",
    "PySide6/Qt/plugins/wayland-graphics-integration-client/libqt-plugin-wayland-egl.so",
    "PySide6/Qt/plugins/xcbglintegrations/libqxcb-glx-integration.so",
    "PySide6/Qt/plugins/platformthemes/libqgtk3.so", "PySide6/Qt/plugins/platformthemes/libqxdgdesktopportal.so",
    "PySide6/Qt/plugins/platforminputcontexts/libcomposeplatforminputcontextplugin.so",
    "PySide6/Qt/plugins/platforminputcontexts/libibusplatforminputcontextplugin.so",
    "PySide6/Qt/plugins/imageformats/libqsvg.so", "PySide6/Qt/plugins/imageformats/libqjpeg.so",
    "PySide6/Qt/plugins/iconengines/libqsvgicon.so",
    "PySide6/Qt/lib/libQt6Core.so.6", "PySide6/Qt/lib/libQt6Gui.so.6", "PySide6/Qt/lib/libQt6Widgets.so.6",
    "PySide6/Qt/lib/libQt6DBus.so.6", "PySide6/Qt/lib/libQt6Svg.so.6", "PySide6/Qt/lib/libQt6XcbQpa.so.6",
    "PySide6/Qt/lib/libQt6WaylandClient.so.6", "PySide6/Qt/lib/libQt6WlShellIntegration.so.6",
    "PySide6/Qt/lib/libQt6OpenGL.so.6",  # the wayland EGL plugins link it
    "PySide6/Qt/lib/libicudata.so.73", "PySide6/QtCore.abi3.so", "PySide6/QtGui.abi3.so",
    "PySide6/QtWidgets.abi3.so", "PySide6/QtDBus.abi3.so", "PySide6/libpyside6.abi3.so.6.12",
    # Windows
    "PySide6/plugins/platforms/qwindows.dll", "PySide6/plugins/platforms/qoffscreen.dll",
    "PySide6/plugins/platforms/qminimal.dll", "PySide6/plugins/styles/qmodernwindowsstyle.dll",
    "PySide6/plugins/imageformats/qsvg.dll", "PySide6/plugins/imageformats/qjpeg.dll",
    "PySide6/plugins/iconengines/qsvgicon.dll",
    "PySide6/Qt6Core.dll", "PySide6/Qt6Gui.dll", "PySide6/Qt6Widgets.dll", "PySide6/Qt6Svg.dll",
    "PySide6/Qt6OpenGL.dll", "PySide6/QtCore.pyd", "PySide6/QtGui.pyd", "PySide6/QtWidgets.pyd",
    "PySide6/d3dcompiler_47.dll",   # not in the PySide6 6.12 wheel, so never bundled; kept if an older wheel ships it
    # macOS (not built today, but a spec run there must not lose cocoa)
    "PySide6/Qt/plugins/platforms/libqcocoa.dylib",
    # the app's own files and everything that is not Qt
    "tsmec/app/assets/pentatune.svg", "licenses/LICENSE", "libpython3.13.so.1.0", "libcrypto.so.3",
    "yaml/_yaml.cpython-313-x86_64-linux-gnu.so", "base_library.zip",
    # names that merely resemble an excluded one
    "PySide6/Qt/plugins/platforms/libqxcb.so.1", "PySide6/Qt/lib/libQt6Core.so.6",
    "tsmec/app/assets/network.svg", "tsmec/translations/de.qm", "some/other/translations/qt_de.qm",
]


@pytest.mark.parametrize("dest", DROPPED)
def test_unused_qt_pieces_are_dropped(dest):
    assert bt.is_excluded(dest), dest


@pytest.mark.parametrize("dest", KEPT)
def test_everything_the_gui_needs_is_kept(dest):
    assert not bt.is_excluded(dest), dest


def test_trim_filters_pyinstaller_toc_entries_and_keeps_order():
    toc = [("PySide6/Qt/lib/libQt6Quick.so.6", "/x/libQt6Quick.so.6", "BINARY"),
           ("PySide6/Qt/lib/libQt6Core.so.6", "/x/libQt6Core.so.6", "BINARY"),
           ("PySide6/Qt/translations/qt_de.qm", "/x/qt_de.qm", "DATA"),
           ("tsmec/app/assets/pentatune.svg", "/x/pentatune.svg", "DATA")]
    out = bt.trim(toc)
    assert [e[0] for e in out] == ["PySide6/Qt/lib/libQt6Core.so.6", "tsmec/app/assets/pentatune.svg"]


def test_the_exclusions_are_data_not_code():
    # the lists a maintainer edits are plain module-level data, one reason per entry
    assert bt.EXCLUDED_QT_MODULES and bt.EXCLUDED_PLUGINS
    for reason in list(bt.EXCLUDED_QT_MODULES.values()) + [r for d in bt.EXCLUDED_PLUGINS.values() for r in d.values()]:
        assert isinstance(reason, str) and reason


def test_no_platform_the_gui_runs_on_is_in_the_exclusion_data():
    names = {n for d in bt.EXCLUDED_PLUGINS.values() for n in d}
    for needed in ("xcb", "wayland", "offscreen", "minimal", "windows", "cocoa"):
        assert needed not in names


def test_spec_applies_the_trim_to_binaries_and_datas():
    spec = (ROOT / "packaging" / "tsmec.spec").read_text(encoding="utf-8")
    assert "bundle_trim" in spec
    assert re.search(r"a\.binaries\s*=\s*\w+\.trim\(a\.binaries\)", spec)
    assert re.search(r"a\.datas\s*=\s*\w+\.trim\(a\.datas\)", spec)
    # trimmed before the EXEs and COLLECT read them
    assert spec.index("a.binaries =") < spec.index("COLLECT(")


def test_src_imports_only_the_qt_modules_the_trim_keeps():
    # if src starts using a module the trim removes, this fails before a release build does
    used = set()
    for py in (ROOT / "src").rglob("*.py"):
        used |= set(re.findall(r"PySide6\.(Qt\w+)", py.read_text(encoding="utf-8")))
    dropped_py = {"Qt" + k for k in bt.EXCLUDED_QT_MODULES}
    assert used, "found no PySide6 imports in src"
    assert not used & dropped_py, used & dropped_py


# Qt-related entries of the real Windows CI bundle (main run 39873767649, PySide6 6.12.0, after the #21 trim):
# every one of them must survive the trim, except the software OpenGL that #37 removed.
WINDOWS_ARTIFACT_QT = [
    "_internal/PySide6/Qt6Core.dll", "_internal/PySide6/Qt6Gui.dll", "_internal/PySide6/Qt6Widgets.dll",
    "_internal/PySide6/Qt6Svg.dll", "_internal/PySide6/Qt6OpenGL.dll", "_internal/PySide6/QtCore.pyd",
    "_internal/PySide6/QtGui.pyd", "_internal/PySide6/QtWidgets.pyd", "_internal/PySide6/pyside6.abi3.dll",
    "_internal/shiboken6/shiboken6.abi3.dll", "_internal/PySide6/plugins/platforms/qwindows.dll",
    "_internal/PySide6/plugins/platforms/qdirect2d.dll", "_internal/PySide6/plugins/platforms/qoffscreen.dll",
    "_internal/PySide6/plugins/platforms/qminimal.dll", "_internal/PySide6/plugins/styles/qmodernwindowsstyle.dll",
    "_internal/PySide6/plugins/iconengines/qsvgicon.dll", "_internal/PySide6/plugins/imageformats/qsvg.dll",
    "_internal/PySide6/plugins/imageformats/qjpeg.dll", "_internal/PySide6/plugins/imageformats/qtiff.dll",
    "_internal/PySide6/plugins/imageformats/qwebp.dll", "_internal/PySide6/MSVCP140.dll", "_internal/libssl-3-x64.dll",
]


@pytest.mark.parametrize("dest", WINDOWS_ARTIFACT_QT)
def test_the_real_windows_bundle_keeps_what_it_runs_on(dest):
    assert not bt.is_excluded(dest), dest


def test_the_software_opengl_is_dropped_by_file_name_wherever_it_sits():
    assert bt.EXCLUDED_FILES and all(isinstance(r, str) and r for r in bt.EXCLUDED_FILES.values())
    assert bt.is_excluded("_internal/PySide6/opengl32sw.dll")
    assert not bt.is_excluded("_internal/PySide6/opengl32.dll.txt")


def test_src_never_asks_for_an_opengl_context():
    # opengl32sw.dll is only loaded when Qt creates a GL context or a QRhi; the 3D view is drawn with QPainter
    pattern = re.compile(r"QtOpenGL|QOpenGL|QRhi|QSurfaceFormat|UseSoftwareOpenGL|UseOpenGLES|QT_OPENGL|QT_QUICK_BACKEND")
    hits = [str(py.relative_to(ROOT)) for py in (ROOT / "src").rglob("*.py")
            if pattern.search(py.read_text(encoding="utf-8"))]
    assert not hits, hits
