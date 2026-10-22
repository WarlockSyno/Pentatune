"""Licence files must ride in every package recipe (a parse of the recipes: none of them is run here)."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("gen_third_party_licenses",
                                               ROOT / "scripts" / "gen_third_party_licenses.py")
GEN = importlib.util.module_from_spec(_spec)
sys.modules["gen_third_party_licenses"] = GEN
_spec.loader.exec_module(GEN)


def _text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_pyinstaller_spec_bundles_the_licence_files():
    spec = _text("packaging/tsmec.spec")
    assert '"LICENSE"' in spec and '"NOTICE"' in spec and "THIRD_PARTY_LICENSES.txt" in spec


def test_spec_writes_the_generated_licences_next_to_the_workpath_not_into_the_repo():
    spec = _text("packaging/tsmec.spec")
    assert 'Path(workpath).parent / "licenses"' in spec
    assert 'root / "build"' not in spec          # #38: a --workpath build left an untracked build/licenses in the repo
    # the default workpath is ./build/tsmec, so the default location the installer and recipes read is unchanged
    assert "build\\licenses" in _text("packaging/windows/pentatune.iss")
    assert "build/licenses" in _text("packaging/linux/build-appimage.sh")


def test_inno_installer_installs_the_licence_files():
    iss = _text("packaging/windows/pentatune.iss")
    for name in ("LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.txt"):
        assert name in iss.split("[Files]", 1)[1]


def test_appimage_and_flatpak_recipes_install_the_licence_files():
    appimage = _text("packaging/linux/build-appimage.sh")
    flatpak = _text("packaging/linux/build-flatpak.sh")
    manifest = _text("packaging/linux/io.github.WarlockSyno.Pentatune.yml")
    for name in ("LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.txt"):
        assert name in appimage and name in flatpak and name in manifest


class _Dist:
    def __init__(self, name, version, meta, files=()):
        self.metadata = {"Name": name, "Version": version, **meta}
        self.version = version
        self.files = list(files)

    def read_text(self, _name):
        return None


def test_report_lists_installed_distributions_and_points_at_upstream():
    dists = {"PySide6": _Dist("PySide6", "6.99", {"License": "LGPL-ish", "Home-page": "https://example.invalid/pyside"})}

    def lookup(name):
        if name not in dists:
            raise GEN.metadata.PackageNotFoundError(name)
        return dists[name]

    text = GEN.render(GEN.collect(lookup), "3.99.0 (test)")
    assert "PySide6 6.99" in text and "LGPL-ish" in text
    assert "not installed" in text                       # the other distributions were not found
    assert "https://www.qt.io/licensing" in text and "docs.python.org/3/license.html" in text
    assert "3.99.0 (test)" in text
    assert "\u2014" not in text                           # no em-dashes


def test_report_for_this_environment_names_qt_and_python():
    text = GEN.render(GEN.collect(), sys.version.split()[0])
    assert "PySide6" in text and "Python" in text
