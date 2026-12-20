"""scripts/fetch_golden_archive.py: pinned extraction of the archive fixtures into a git-ignored folder.

All synthetic: invented zips in tmp_path and a monkeypatched registry, so no third-party bytes are involved and
CI runs every test. The real zips are exercised by hand (docs/golden-sets.md) and by the archive-backed tests in
tests/test_golden_platforms.py, which only pass once the real extraction has produced the pinned files.
"""
import hashlib
import importlib.util
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from tsmec.build import golden_sets
from tsmec.build.golden_sets import GoldenImage, GoldenSet, SourceZip

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "fetch_golden_archive.py"
_spec = importlib.util.spec_from_file_location("fetch_golden_archive", SCRIPT)
F = importlib.util.module_from_spec(_spec)
sys.modules["fetch_golden_archive"] = F
_spec.loader.exec_module(F)

FILES = {"fw.asm": b"; synthetic firmware\n", "tune.mpt": b";mpver 2.00\n", "tune.bin": bytes(range(256)) * 4,
         "unused.tpl": b"not in any golden set\n"}


def _sha(b):
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A source folder with one synthetic zip (timestamped name, like the wiki's) and a registry that pins it."""
    src = tmp_path / "media_attic"
    src.mkdir()
    zpath = src / "synth.1422378003.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        for name, data in FILES.items():
            zf.writestr(name, data)
    gset = GoldenSet("synth-set", "synthetic", golden_sets.RELEASED_BIN, zip=SourceZip("synth", "synth.*.zip", _sha(zpath.read_bytes()), "test"),
                     firmware="fw.asm", firmware_sha256=_sha(FILES["fw.asm"]),
                     images=(GoldenImage("tune.mpt", _sha(FILES["tune.mpt"]), "tune.bin", _sha(FILES["tune.bin"])),))
    monkeypatch.setattr(golden_sets, "GOLDEN_SETS", (golden_sets.GOLDEN_SETS[0], gset))
    return tmp_path, src, tmp_path / "dest", zpath


def test_extracts_only_the_pinned_files_and_guards_the_folder_before_any_of_them(world):
    _, src, dest, _ = world
    log = []
    assert F.fetch(src, dest, log.append) == 3
    assert (dest / ".gitignore").read_text() == "*\n"
    assert sorted(p.name for p in (dest / "synth").iterdir()) == ["fw.asm", "tune.bin", "tune.mpt"]   # unused.tpl stays in the zip
    assert (dest / "synth" / "tune.bin").read_bytes() == FILES["tune.bin"]
    assert log == ["  synth: 3 file(s) verified from synth.1422378003.zip"]
    assert F.fetch(src, dest, log.append) == 0                   # idempotent: nothing rewritten


def test_a_stale_or_edited_file_is_replaced_by_the_pinned_one(world):
    _, src, dest, _ = world
    F.fetch(src, dest, lambda *_: None)
    (dest / "synth" / "tune.mpt").write_bytes(b"edited")
    assert F.fetch(src, dest, lambda *_: None) == 1
    assert (dest / "synth" / "tune.mpt").read_bytes() == FILES["tune.mpt"]


def test_a_zip_that_does_not_match_its_pin_extracts_nothing(world):
    _, src, dest, zpath = world
    with zipfile.ZipFile(zpath, "a") as zf:
        zf.writestr("extra.txt", b"re-uploaded")
    with pytest.raises(F.FetchError, match="does not match the pinned"):
        F.fetch(src, dest, lambda *_: None)
    assert not (dest / "synth").exists()                         # refused before the folder was even made


def test_a_member_that_does_not_match_its_pin_is_not_written(world, monkeypatch):
    _, src, dest, _ = world
    bad = GoldenSet("synth-set", "synthetic", golden_sets.RELEASED_BIN, zip=golden_sets.GOLDEN_SETS[1].zip,
                    firmware="fw.asm", firmware_sha256="0" * 64, images=())
    monkeypatch.setattr(golden_sets, "GOLDEN_SETS", (golden_sets.GOLDEN_SETS[0], bad))
    with pytest.raises(F.FetchError, match="fw.asm does not match its pinned SHA-256; not written"):
        F.fetch(src, dest, lambda *_: None)
    assert not (dest / "synth" / "fw.asm").exists()


def test_a_missing_member_and_a_path_in_a_file_name_are_errors(world, monkeypatch):
    _, src, dest, _ = world
    gone = GoldenSet("synth-set", "synthetic", golden_sets.RELEASED_BIN, zip=golden_sets.GOLDEN_SETS[1].zip,
                     firmware="gone.asm", firmware_sha256=_sha(b"x"), images=())
    monkeypatch.setattr(golden_sets, "GOLDEN_SETS", (golden_sets.GOLDEN_SETS[0], gone))
    with pytest.raises(F.FetchError, match="no member gone.asm"):
        F.fetch(src, dest, lambda *_: None)
    sneaky = GoldenSet("synth-set", "synthetic", golden_sets.RELEASED_BIN, zip=golden_sets.GOLDEN_SETS[1].zip,
                       firmware="../escape.asm", firmware_sha256=_sha(b"x"), images=())
    monkeypatch.setattr(golden_sets, "GOLDEN_SETS", (golden_sets.GOLDEN_SETS[0], sneaky))
    with pytest.raises(F.FetchError, match="must not contain a path"):
        F.fetch(src, dest, lambda *_: None)
    assert not (dest.parent / "escape.asm").exists()


def test_find_zip_wants_exactly_one_match(world):
    _, src, _, zpath = world
    spec = golden_sets.GOLDEN_SETS[1].zip
    assert F.find_zip(src, spec) == zpath
    (src / "synth.99.zip").write_bytes(b"")
    with pytest.raises(F.FetchError, match="2 zips match"):
        F.find_zip(src, spec)
    zpath.unlink()
    (src / "synth.99.zip").unlink()
    with pytest.raises(F.FetchError, match="no zip matching synth"):
        F.find_zip(src, spec)


def test_find_source_order_explicit_then_env_then_the_wiki_clone_above(tmp_path):
    wiki = tmp_path / "cars" / "turbonator-wiki" / "wiki" / "data" / "media_attic"
    wiki.mkdir(parents=True)
    repo = tmp_path / "cars" / "pentatune" / ".wt" / "lane"
    repo.mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    assert F.find_source(str(other), {}, repo) == other
    assert F.find_source(None, {"TSMEC_ARCHIVE_ZIPS": str(other)}, repo) == other
    assert F.find_source(None, {}, repo) == wiki
    with pytest.raises(F.FetchError, match="does not exist"):
        F.find_source(str(tmp_path / "nope"), {}, repo)
    with pytest.raises(F.FetchError, match="no turbonator-wiki"):
        F.find_source(None, {}, other)


def _git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_extracted_files_are_invisible_to_git_inside_a_repository(world):
    tmp, src, _, _ = world
    repo = tmp / "repo"
    repo.mkdir()
    assert _git("init", "-q", cwd=repo).returncode == 0
    dest = repo / "tests" / "fixtures" / "archive"
    assert F.fetch(src, dest, lambda *_: None) == 3
    status = _git("status", "--porcelain", "-uall", cwd=repo)
    assert status.returncode == 0 and status.stdout.strip() == "", status.stdout     # nothing a `git add .` could stage
    assert _git("check-ignore", "-q", "tests/fixtures/archive/synth/tune.bin", cwd=repo).returncode == 0


def test_refuses_to_write_anything_when_git_says_the_destination_is_not_ignored(world, monkeypatch):
    _, src, dest, _ = world
    monkeypatch.setattr(F, "git_says_ignored", lambda path: False)
    with pytest.raises(F.FetchError, match="git does NOT ignore"):
        F.fetch(src, dest, lambda *_: None)
    assert not (dest / "synth").exists()


def test_git_says_ignored_is_none_outside_a_repository_or_without_git(tmp_path, monkeypatch):
    if shutil.which("git"):
        assert F.git_says_ignored(tmp_path / "x") in (None, False)    # a bare temp folder: not a repo (or one above it)
    monkeypatch.setattr(F.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("git")))
    assert F.git_says_ignored(tmp_path / "x") is None


def test_main_list_touches_nothing_and_main_reports_failures_as_exit_2(world, capsys):
    _, src, dest, _ = world
    assert F.main(["--source", str(src), "--dest", str(dest), "--list"]) == 0
    out = capsys.readouterr().out
    assert "synth" in out and "[to extract]" in out and not dest.exists()
    assert F.main(["--source", str(src), "--dest", str(dest)]) == 0
    assert "done: 3 file(s) written" in capsys.readouterr().out
    assert F.main(["--source", str(src / "nope"), "--dest", str(dest)]) == 2
    assert "fetch_golden_archive:" in capsys.readouterr().err


def test_the_real_registry_pins_four_distinct_zip_folders():
    sets = {g.platform: g.zip for g in golden_sets.archive_sets()}
    assert sorted(z.dirname for z in sets.values()) == ["t-glhsv1", "t-sbec_v3", "t-t3_iiv1", "t-t3v1"]
    plan = F.zips_to_fetch()
    assert sum(len(files) for _, files in plan.values()) == 5 + 5 + 10 + 3


def test_nothing_extracted_in_this_checkout_is_tracked_or_visible_to_git():
    """The guard against a hand-made extraction (unzip straight into tests/fixtures/archive, no .gitignore): any file
    under the archive folder that git would stage, or already tracks, is a leak of third-party files (AGENTS.md rule 2).
    Passes vacuously when the folder is absent, outside a repository or git is missing: there is then nothing to leak."""
    archive = golden_sets.archive_dir()
    if not archive.is_dir() or shutil.which("git") is None:
        return
    untracked = subprocess.run(["git", "-C", str(archive), "ls-files", "--others", "--exclude-standard"],
                               capture_output=True, text=True)
    tracked = subprocess.run(["git", "-C", str(archive), "ls-files"], capture_output=True, text=True)
    if untracked.returncode != 0:                                 # not inside a repository
        return
    assert untracked.stdout.strip() == "", f"git would stage third-party files: {untracked.stdout.splitlines()[:5]}"
    assert tracked.stdout.strip() == "", f"third-party files are tracked: {tracked.stdout.splitlines()[:5]}"
