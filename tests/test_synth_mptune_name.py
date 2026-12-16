"""Drift guard for the companion product name.

The correct name of the companion tuning program is "MPTune" (owner, ticket 32).
This test keeps the old spellings ("MP Tuner", "MP Tune ", "MP-Tuner", "MPTuner")
from creeping back into any tracked text file. Format-parsed strings, the
;mp... / ;MPScan; tags and MPTune-written header lines the suite compares
byte for byte are exempt via ALLOWLIST, one reason per entry.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[1]

# Old spellings that must not reappear outside ALLOWLIST.
PATTERNS = ("MP Tuner", "MP Tune", "MP-Tuner", "MPTuner")

# Files that legitimately still contain an old spelling. Empty at the time of
# ticket 32: nothing needed an exemption (CHANGELOG has no old spellings; the
# released sections never mentioned the product). To allow one, add:
#   "path/relative/to/repo/root": "why this occurrence must stay",
ALLOWLIST: dict[str, str] = {}

BINARY_SUFFIX = re.compile(
    r"\.(png|jpg|jpeg|gif|ico|icns|bin|mpt|tpl|pdf|zip|whl|so|pyc|xcf|ttf|woff2?)$", re.I
)
SKIP_DIRS = {".git", ".scratch", "__pycache__"}
# This file defines the patterns above; skip itself.
SELF = PurePosixPath("tests/test_synth_mptune_name.py")


def _tracked_text_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    files = []
    for rel in out:
        p = PurePosixPath(rel)
        if p == SELF:
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if BINARY_SUFFIX.fullmatch(p.suffix):
            continue
        files.append(rel)
    return files


def test_no_old_product_name_spellings() -> None:
    offenders: list[str] = []
    for rel in _tracked_text_files():
        text = (REPO_ROOT / rel).read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            hit = next((pat for pat in PATTERNS if pat in line), None)
            if hit is not None:
                offenders.append(f"{rel}:{lineno}: {hit!r}: {line.strip()[:120]}")
    if offenders:
        allowed = {r for r in ALLOWLIST}
        unexpected = [o for o in offenders if o.split(":", 1)[0] not in allowed]
        assert not unexpected, (
            f"{len(unexpected)} line(s) still use the old product name"
            " (want: MPTune); fix or add an ALLOWLIST entry with a reason:\n"
            + "\n".join(unexpected)
        )
