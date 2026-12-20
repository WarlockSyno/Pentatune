#!/usr/bin/env python3
"""Extract the golden-set fixtures for the non-v19 platforms from the public turbonator-wiki archive.

    python scripts/fetch_golden_archive.py                       # find the zips, extract next to the other fixtures
    python scripts/fetch_golden_archive.py --source /path/to/media_attic --dest /path/to/archive
    python scripts/fetch_golden_archive.py --list                # what it would do; touches nothing

Nothing is downloaded: the zips are already in a local clone of the wiki
(`turbonator-wiki/wiki/data/media_attic/*.zip`). The source folder is, in order: `--source`, `$TSMEC_ARCHIVE_ZIPS`,
or a `turbonator-wiki/wiki/data/media_attic` folder found beside this repo or any folder above it.

The destination is `$TSMEC_ARCHIVE_FIXTURES`, else `<fixtures>/archive` (`<fixtures>` is `$TSMEC_FIXTURES` or the
repo's git-ignored `tests/fixtures`), i.e. `golden_sets.archive_dir()`. Layout: `<dest>/<set folder>/<file>`.

What it guarantees:
  * the zips and every extracted file are checked against the SHA-256 pinned in `src/tsmec/build/golden_sets.py`;
    a zip that does not match extracts nothing, a member that does not match is not written;
  * only the files a golden set reads are extracted (the zips hold more: unused tunes, MPTune project files);
  * `<dest>/.gitignore` holding `*` is written BEFORE any file, and `git check-ignore` must confirm the
    destination is ignored (when it sits in a repo) before the first file is written, so a fetch can never
    leave third-party firmware, tunes or BINs where `git add` could pick them up (AGENTS.md, non-negotiable
    2). The files never go in the repository, only their hashes do.

Re-running is safe: files that already match their pin are left alone. Exit 0 on success, 2 on any failure.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from tsmec.build import golden_sets  # noqa: E402  (dependency-free module, see its docstring)

WIKI_SUBPATH = Path("turbonator-wiki") / "wiki" / "data" / "media_attic"


class FetchError(RuntimeError):
    pass


def find_source(explicit: str | None, env: dict[str, str] | None = None, start: Path = ROOT) -> Path:
    """The folder holding the zips: `--source`, `$TSMEC_ARCHIVE_ZIPS`, or the wiki clone beside `start` or above it."""
    env = os.environ if env is None else env
    chosen = explicit or env.get(golden_sets.ARCHIVE_ZIPS_ENV)
    if chosen:
        p = Path(chosen).expanduser()
        if not p.is_dir():
            raise FetchError(f"source folder {p} does not exist")
        return p
    for parent in (start, *start.parents):
        if (parent / WIKI_SUBPATH).is_dir():
            return parent / WIKI_SUBPATH
    raise FetchError(f"no {WIKI_SUBPATH} folder found beside or above {start}; pass --source or set "
                     f"{golden_sets.ARCHIVE_ZIPS_ENV}")


def find_zip(source: Path, src: golden_sets.SourceZip) -> Path:
    hits = sorted(source.glob(src.glob))
    if not hits:
        raise FetchError(f"no zip matching {src.glob} in {source} (expected {src.origin})")
    if len(hits) > 1:
        raise FetchError(f"{len(hits)} zips match {src.glob} in {source}: {', '.join(h.name for h in hits)}")
    return hits[0]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_says_ignored(path: Path) -> bool | None:
    """True/False from `git check-ignore`, None when git is absent or `path` is not in a repository."""
    try:
        r = subprocess.run(["git", "-C", str(path.parent), "check-ignore", "-q", "--", path.name],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {0: True, 1: False}.get(r.returncode)


def zips_to_fetch() -> dict[str, tuple[golden_sets.SourceZip, list[tuple[str, str]]]]:
    """dirname -> (the zip, [(file, sha256)]) over every archive set; a folder shared by two sets is merged."""
    out: dict[str, tuple[golden_sets.SourceZip, list[tuple[str, str]]]] = {}
    for gset in golden_sets.archive_sets():
        assert gset.zip is not None
        _, files = out.setdefault(gset.zip.dirname, (gset.zip, []))
        files.extend(f for f in gset.files() if f not in files)
    return out


def fetch(source: Path, dest: Path, log=print) -> int:
    """Extract every pinned file; returns how many were written (the rest were already correct)."""
    dest.mkdir(parents=True, exist_ok=True)
    guard = dest / ".gitignore"
    if not guard.is_file() or guard.read_text() != "*\n":
        guard.write_text("*\n")      # first, before any third-party byte lands here
    if git_says_ignored(dest / "_probe") is False:   # asked before any file lands, not after
        raise FetchError(f"git does NOT ignore {dest}: refusing to put third-party files where they could be "
                         f"committed; pick a destination git ignores (the default is one)")
    written = 0
    for dirname, (src, files) in zips_to_fetch().items():
        zpath = find_zip(source, src)
        got = sha256_file(zpath)
        if got != src.sha256:
            raise FetchError(f"{zpath.name}: SHA-256 {got} does not match the pinned {src.sha256}; nothing "
                             f"extracted from it (a re-uploaded zip needs its pin reviewed in golden_sets.py)")
        folder = dest / dirname
        folder.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zpath) as zf:
            names = set(zf.namelist())
            for name, want in files:
                if Path(name).name != name:
                    raise FetchError(f"{name!r}: a golden file name must not contain a path")
                target = folder / name
                if target.is_file() and sha256_file(target) == want:
                    continue
                if name not in names:
                    raise FetchError(f"{zpath.name} has no member {name}")
                data = zf.read(name)
                if hashlib.sha256(data).hexdigest() != want:
                    raise FetchError(f"{zpath.name}:{name} does not match its pinned SHA-256; not written")
                target.write_bytes(data)
                written += 1
        log(f"  {dirname}: {len(files)} file(s) verified from {zpath.name}")
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="\n".join(__doc__.splitlines()[2:]))
    ap.add_argument("--source", help=f"folder holding the zips (default: ${golden_sets.ARCHIVE_ZIPS_ENV} or the "
                                     f"turbonator-wiki clone beside the repo)")
    ap.add_argument("--dest", help=f"folder to extract into (default: ${golden_sets.ARCHIVE_ENV} or "
                                   f"<fixtures>/archive)")
    ap.add_argument("--list", action="store_true", help="show what would be fetched and where, change nothing")
    args = ap.parse_args(argv)
    dest = Path(args.dest).expanduser() if args.dest else golden_sets.archive_dir()
    try:
        source = find_source(args.source)
        if args.list:
            print(f"source: {source}\ndest:   {dest}")
            for dirname, (src, files) in zips_to_fetch().items():
                state = "present" if all((dest / dirname / n).is_file() for n, _ in files) else "to extract"
                print(f"  {dirname:<10} {len(files):>2} file(s) from {src.glob}  sha256 {src.sha256[:12]}  [{state}]")
            return 0
        print(f"source: {source}\ndest:   {dest}")
        n = fetch(source, dest)
    except FetchError as e:
        print(f"fetch_golden_archive: {e}", file=sys.stderr)
        return 2
    print(f"done: {n} file(s) written; the golden sets for "
          f"{', '.join(g.platform for g in golden_sets.archive_sets())} can run "
          f"(python -m tsmec.build.golden --platform all)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
