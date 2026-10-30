"""One version, many places: __version__, pyproject, the metainfo, the CHANGELOG, the release assets.

No network, no private fixtures. scripts/release_check.py is the same code the release workflow runs.
"""
import importlib.util
import re
import sys
from pathlib import Path

import pytest

import tsmec

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("release_check", ROOT / "scripts" / "release_check.py")
RC = importlib.util.module_from_spec(_spec)
sys.modules["release_check"] = RC
_spec.loader.exec_module(RC)

METAINFO = ROOT / "packaging" / "linux" / "io.github.WarlockSyno.Pentatune.metainfo.xml"


def _tree(tmp_path, *, init="0.2.0", release="0.2.0", changelog="## [Unreleased]\n\n## [0.2.0] - 2026-11-01\n"):
    (tmp_path / "src" / "tsmec").mkdir(parents=True)
    (tmp_path / "src" / "tsmec" / "__init__.py").write_text(f'APP_NAME = "x"\n__version__ = "{init}"\n')
    meta = tmp_path / "packaging" / "linux"
    meta.mkdir(parents=True)
    (meta / "io.github.WarlockSyno.Pentatune.metainfo.xml").write_text(
        f'<component><releases><release version="{release}" date="2026-11-01"/>'
        '<release version="0.0.1" date="2026-01-01"/></releases></component>')
    (tmp_path / "CHANGELOG.md").write_text(changelog)
    return tmp_path


def test_pyproject_takes_its_version_from_the_package():
    tomllib = pytest.importorskip("tomllib")          # stdlib from 3.11
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "version" not in data["project"], "version must not be hand-edited in pyproject.toml"
    assert "version" in data["project"]["dynamic"]
    assert data["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "tsmec.__version__"}


def test_package_version_matches_the_metainfo_release():
    m = re.search(r'<release version="([^"]+)"', METAINFO.read_text(encoding="utf-8"))
    assert m and m.group(1) == tsmec.__version__


def test_real_tree_has_no_version_disagreement_other_than_the_changelog_heading():
    version, errors = RC.check_version(ROOT)
    assert version == tsmec.__version__
    assert [e for e in errors if "CHANGELOG" not in e] == []


def test_consistent_tree_passes(tmp_path):
    assert RC.check_version(_tree(tmp_path), tag="v0.2.0") == ("0.2.0", [])


def test_metainfo_mismatch_is_reported(tmp_path):
    _, errors = RC.check_version(_tree(tmp_path, release="0.1.9"))
    assert len(errors) == 1 and "metainfo" in errors[0] and "0.1.9" in errors[0]


def test_missing_changelog_heading_is_reported(tmp_path):
    _, errors = RC.check_version(_tree(tmp_path, changelog="## [Unreleased]\n\n## [0.1.0] - 2026-10-09\n"))
    assert len(errors) == 1 and "CHANGELOG" in errors[0]


def test_tag_must_be_v_plus_the_version(tmp_path):
    _, errors = RC.check_version(_tree(tmp_path), tag="v0.2.1")
    assert len(errors) == 1 and "v0.2.1" in errors[0]


def test_every_disagreement_is_listed_at_once(tmp_path):
    _, errors = RC.check_version(_tree(tmp_path, release="9.9.9", changelog=""), tag="v1.0.0")
    assert len(errors) == 3


def test_release_notes_are_the_changelog_section_for_the_version(tmp_path):
    log = ("# Changelog\n\n## [Unreleased]\n\n- later\n\n## [0.2.0] - 2026-11-01\n\n### Added\n- one\n- two\n\n"
           "## [0.1.0] - 2026-10-09\n\n- old\n")
    notes = RC.changelog_notes(_tree(tmp_path, changelog=log), "0.2.0")
    assert notes == "### Added\n- one\n- two\n"


def test_release_notes_for_a_missing_or_empty_section_are_refused(tmp_path):
    root = _tree(tmp_path)
    assert RC.changelog_notes(root, "0.2.0") is None            # heading, no body
    assert RC.changelog_notes(root, "7.7.7") is None            # no heading


def test_all_five_assets_are_required(tmp_path):
    names = RC.expected_assets("0.2.0")
    assert len(names) == 5 and len(set(names)) == 5
    assert "SHA256SUMS.txt" in names and "Pentatune-0.2.0-x86_64.AppImage" in names
    assert RC.missing_assets(tmp_path, "0.2.0") == sorted(names)
    for n in names[:-1]:
        (tmp_path / n).write_text("x")
    assert RC.missing_assets(tmp_path, "0.2.0") == [names[-1]]
    (tmp_path / names[-1]).write_text("x")
    assert RC.missing_assets(tmp_path, "0.2.0") == []


def test_an_empty_asset_counts_as_missing(tmp_path):
    for n in RC.expected_assets("1.0.0"):
        (tmp_path / n).write_text("x")
    (tmp_path / "SHA256SUMS.txt").write_text("")
    assert RC.missing_assets(tmp_path, "1.0.0") == ["SHA256SUMS.txt"]


def test_cli_exit_codes(tmp_path, capsys):
    root = str(_tree(tmp_path))
    assert RC.main(["--root", root, "version", "--tag", "v0.2.0"]) == 0
    assert capsys.readouterr().out.strip() == "0.2.0"
    assert RC.main(["--root", root, "version", "--tag", "v0.9.0"]) == 1
    assert RC.main(["--root", root, "assets", str(tmp_path / "none"), "0.2.0"]) == 1


def test_missing_or_malformed_metainfo_is_an_error_not_a_traceback(tmp_path, capsys):
    _tree(tmp_path)
    meta = tmp_path / "packaging" / "linux" / "io.github.WarlockSyno.Pentatune.metainfo.xml"
    meta.write_text("<component><releases>")          # not well-formed
    assert RC.metainfo_version(tmp_path) is None
    assert "::error::cannot read" in capsys.readouterr().out
    meta.unlink()
    assert RC.metainfo_version(tmp_path) is None
    _version, errors = RC.check_version(tmp_path)
    assert any("metainfo" in e for e in errors)


def test_duplicate_changelog_heading_is_refused(tmp_path):
    dup = ("## [Unreleased]\n\n## [0.2.0] - 2026-11-01\n\n### Added\n- one\n\n"
           "## [0.2.0] - 2026-10-01\n\n- two\n")
    root = _tree(tmp_path, changelog=dup)
    assert RC.changelog_heading_count(root, "0.2.0") == 2
    _version, errors = RC.check_version(root)
    assert len(errors) == 1 and "CHANGELOG" in errors[0] and "2" in errors[0]
    assert RC.main(["--root", str(root), "notes", "0.2.0"]) == 1


def test_single_changelog_heading_passes_the_duplicate_guard(tmp_path):
    root = _tree(tmp_path)
    assert RC.changelog_heading_count(root, "0.2.0") == 1
    assert RC.check_version(root, tag="v0.2.0") == ("0.2.0", [])


def test_lenient_version_check_skips_metainfo_and_changelog(tmp_path):
    root = _tree(tmp_path, release="0.1.9", changelog="## [Unreleased]\n")
    # a manual branch run mid-version-bump: only __version__ itself is checked
    assert RC.check_version(root, lenient=True) == ("0.2.0", [])
    # an explicit tag forces the strict path even with --lenient
    _version, errors = RC.check_version(root, lenient=True, tag="v0.2.0")
    assert errors and any("metainfo" in e for e in errors) and any("CHANGELOG" in e for e in errors)
