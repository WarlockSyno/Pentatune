#!/usr/bin/env python3
"""Release consistency checks. Standard library only; no network. Used by .github/workflows/release.yml.

    release_check.py version [--tag vX.Y.Z] [--lenient]
                                        print the version; exit 1 listing every disagreement;
                                        --lenient (manual branch runs) checks only that
                                        __version__ exists
    release_check.py notes VERSION            print the CHANGELOG section for VERSION (release notes)
    release_check.py assets DIR VERSION       exit 1 if any of the five expected release files is missing

The version lives in one place, `__version__` in src/tsmec/__init__.py (pyproject.toml reads it).
`version` checks that the AppStream metainfo `<release>` and a `## [VERSION]` CHANGELOG heading agree
with it and, given --tag, that the tag is "v" plus that version.
"""
from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METAINFO = Path("packaging/linux/io.github.WarlockSyno.Pentatune.metainfo.xml")


def source_version(root: Path) -> str | None:
    text = (root / "src" / "tsmec" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", text, re.M)
    return m.group(1) if m else None


def metainfo_version(root: Path) -> str | None:
    """The newest (first) `<release>` in the metainfo."""
    try:
        rel = ET.parse(root / METAINFO).getroot().find("./releases/release")
    except (OSError, ET.ParseError) as e:
        print(f"::error::cannot read {METAINFO.as_posix()}: {e}")
        return None
    return rel.get("version") if rel is not None else None


def _section(root: Path, version: str) -> str | None:
    """Body of the `## [VERSION]` CHANGELOG section, or None when there is no such heading."""
    lines = (root / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
    head = re.compile(r"^## \[" + re.escape(version) + r"\](\s|$)")
    for i, line in enumerate(lines):
        if head.match(line):
            body = []
            for nxt in lines[i + 1:]:
                if nxt.startswith("## "):
                    break
                body.append(nxt)
            return "\n".join(body).strip("\n")
    return None


def changelog_heading_count(root: Path, version: str) -> int:
    """How many `## [VERSION]` headings the CHANGELOG carries (0, 1, or more than one)."""
    lines = (root / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
    head = re.compile(r"^## \[" + re.escape(version) + r"\](\s|$)")
    return sum(1 for line in lines if head.match(line))


def changelog_notes(root: Path, version: str) -> str | None:
    """Release notes for VERSION, or None when the section is missing or empty."""
    body = _section(root, version)
    return body + "\n" if body and body.strip() else None


def check_version(root: Path, tag: str | None = None, lenient: bool = False) -> tuple[str | None, list[str]]:
    errors: list[str] = []
    version = source_version(root)
    if not version:
        return None, ["no __version__ in src/tsmec/__init__.py"]
    if lenient and tag is None:
        # a manual branch run: no tag to agree with, and the metainfo/CHANGELOG may be mid-bump
        return version, []
    meta = metainfo_version(root)
    if meta != version:
        errors.append(f"metainfo <release> is {meta!r} but __version__ is {version!r} ({METAINFO.as_posix()})")
    if _section(root, version) is None:
        errors.append(f"CHANGELOG.md has no '## [{version}]' heading")
    n = changelog_heading_count(root, version)
    if n > 1:
        errors.append(f"CHANGELOG.md has {n} '## [{version}]' headings; merge them so the release notes are unambiguous")
    if tag is not None and tag != f"v{version}":
        errors.append(f"tag {tag} does not match __version__ {version} (expected v{version})")
    return version, errors


def expected_assets(version: str) -> list[str]:
    return [
        f"Pentatune-{version}-windows-setup.exe",
        f"Pentatune-{version}-windows-portable.zip",
        f"Pentatune-{version}-x86_64.AppImage",
        f"Pentatune-{version}-x86_64.flatpak",
        "SHA256SUMS.txt",
    ]


def missing_assets(directory: Path, version: str) -> list[str]:
    """Expected files that are absent or empty, sorted."""
    return sorted(n for n in expected_assets(version)
                  if not (directory / n).is_file() or (directory / n).stat().st_size == 0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("version")
    v.add_argument("--tag")
    v.add_argument("--lenient", action="store_true",
                   help="manual branch run: check only __version__; skip the metainfo and CHANGELOG agreement")
    n = sub.add_parser("notes")
    n.add_argument("version")
    a = sub.add_parser("assets")
    a.add_argument("directory", type=Path)
    a.add_argument("version")
    args = ap.parse_args(argv)

    if args.cmd == "version":
        version, errors = check_version(args.root, args.tag, lenient=args.lenient)
        for e in errors:
            print(f"::error::{e}", file=sys.stderr)
        if errors:
            return 1
        print(version)
        return 0
    if args.cmd == "notes":
        n = changelog_heading_count(args.root, args.version)
        if n > 1:
            print(f"::error::CHANGELOG.md has {n} '## [{args.version}]' headings; merge them into one",
                  file=sys.stderr)
            return 1
        notes = changelog_notes(args.root, args.version)
        if notes is None:
            print(f"::error::CHANGELOG.md has no non-empty '## [{args.version}]' section", file=sys.stderr)
            return 1
        sys.stdout.write(notes)
        return 0
    missing = missing_assets(args.directory, args.version)
    for name in missing:
        print(f"::error::release asset missing or empty: {name}", file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
