"""One-command build: assemble, link, merge, checksum, check, record.

Python port of smec_tools/build.sh so it runs the same on Windows and Linux.
Uses the ASxxxx V5 tools (as6811, aslink) when they are on PATH or in a
folder passed as `asx_dir`. Without them it falls back to the built-in Python
assembler (asm6811.py), which reproduces the MP Tuner build byte for byte.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .. import proc
from ..cal.parser import CalFile
from ..checks.rules import ERROR, run_all
from . import asm6811, checksum
from .s19 import s19_addresses, s19_to_image


class BuildError(RuntimeError):
    pass


@dataclass
class BuildRecord:
    asm: str
    cal: str
    asm_sha256: str
    cal_sha256: str
    bin_sha256: str = ""
    built_at: str = ""
    findings: list[dict] = field(default_factory=list)
    checksum_ok: bool = False
    assembler: str = ""  # "asxxxx" or "python"
    fix_address: str = ""  # where the checksum correction went: 0xFF50 like MP Tuner, or CHKFIX


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _tool(name: str, asx_dir: Path | None) -> str:
    if asx_dir:
        for cand in (asx_dir / name, asx_dir / f"{name}.exe"):
            if cand.exists():
                return str(cand)
    found = shutil.which(name)
    if not found:
        raise BuildError(f"{name} not found. Install ASxxxx V5 or set the assembler folder in Settings.")
    return found


def chkfix_address(listing: Path) -> int:
    for line in listing.read_text(encoding="latin-1").splitlines():
        m = re.match(r"^\s+([0-9A-F]{4})\s.*?\s\d+\s+CHKFIX_\w*:", line)
        if m:
            return int(m.group(1), 16)
    raise BuildError("CHKFIX label not found in the listing")


def asxxxx_available(asx_dir: Path | None = None) -> bool:
    return asx_dir is not None or shutil.which("as6811") is not None


def _asx_diagnostics(text: str) -> tuple[list[str], list[str]]:
    """The `?ASxxxx-` / `?ASlink-` marker lines of a tool's output as (errors, warnings)."""
    marks = [l.strip() for l in text.splitlines() if l.lstrip().startswith("?AS")]
    return [l for l in marks if "-Error" in l], [l for l in marks if "-Warning" in l]


def _asx_failed(returncode: int, text: str) -> bool:
    """Did an ASxxxx tool fail? Judged by its diagnostics, not the exit code alone: aslink exits 2 for
    a run that only printed `?ASlink-Warning-` lines (measured with V5.50) and still writes its output.
    Any error line fails, and so does an `Undefined` warning (the S19 then carries a jump to $0000); a
    nonzero exit passes only when it came with other warnings and no errors."""
    errors, warnings = _asx_diagnostics(text)
    if errors:
        return True
    if any("undefined" in w.lower() for w in warnings):
        return True         # an undefined global links to a jump to $0000: never ship that image
    return returncode != 0 and not warnings


_STALE_OUTPUTS = ("smec.rel", "smec.s19", "smec.lst", "smec.map", "smec.sym", "link.log")


def _assemble_asxxxx(out_dir: Path, asx_dir: Path | None) -> tuple[bytes, int]:
    """Assemble and link with ASxxxx. Stale outputs from an earlier build are deleted first (an
    undeletable one is a BuildError), and either tool failing, or an S19 that is missing or older than the
    source, is an error: a failed link must never hand back the previous image. A run that only printed
    warnings counts as a success even when the tool exits nonzero (see `_asx_failed`). The S19-older-than-
    source check is kept as a cheap second guard in case an output ever survives the cleanup."""
    for stale in _STALE_OUTPUTS:
        try:
            (out_dir / stale).unlink(missing_ok=True)
        except OSError as e:
            raise BuildError(f"Cannot remove the old {stale} in {out_dir} ({e.strerror or e}); "
                             "is the build folder read-only? Nothing was built.") from e
    r = proc.run_tool([_tool("as6811", asx_dir), "-z", "-l", "-o", "-s", "smec.asm"], cwd=out_dir)
    text = (r.stdout or "") + (r.stderr or "")
    errs = [l for l in text.splitlines() if "error" in l.lower() or l.lstrip().startswith("<")]
    if errs or _asx_failed(r.returncode, text):
        raise BuildError(f"Assembler errors (as6811 exit code {r.returncode}):\n" + "\n".join(errs[:20] or text.splitlines()[-20:]))
    r = proc.run_tool([_tool("aslink", asx_dir), "-n", "-s", "-m", "-u", "smec.rel"], cwd=out_dir)
    text = (r.stdout or "") + (r.stderr or "")
    (out_dir / "link.log").write_text(text, encoding="utf-8")
    if _asx_failed(r.returncode, text):
        raise BuildError(f"Linker failed (aslink exit code {r.returncode}):\n" + "\n".join(text.splitlines()[-20:]))
    s19, asm = out_dir / "smec.s19", out_dir / "smec.asm"
    if not s19.exists():
        raise BuildError("The linker produced no smec.s19 (see link.log); nothing was built.")
    if s19.stat().st_mtime < asm.stat().st_mtime:
        raise BuildError("smec.s19 is older than smec.asm, so it is not from this build; nothing was built.")
    image = s19_to_image(s19)
    used = s19_addresses(s19)
    return image, (checksum.MP_TUNER_FIX if checksum.MP_TUNER_FIX not in used
                   else chkfix_address(out_dir / "smec.lst"))


def _assemble_python(out_dir: Path) -> tuple[bytes, int]:
    try:
        res = asm6811.assemble(out_dir / "smec.asm", out_dir / "cal.mpt")
        chk = res.chkfix_address()
    except asm6811.AsmError as e:
        raise BuildError(f"Assembler errors:\n{e}") from None
    (out_dir / "smec.lst").write_text(res.listing_text(), encoding="latin-1")
    (out_dir / "smec.sym.json").write_text(json.dumps(res.symbols, indent=1, sort_keys=True))
    return res.image, (checksum.MP_TUNER_FIX if checksum.MP_TUNER_FIX not in res.used else chk)


def build(asm: Path, cal: Path, out_dir: Path, asx_dir: Path | None = None, force: bool = False,
          assembler: str = "auto") -> BuildRecord:
    """assembler: "auto" (ASxxxx if available, else Python), "asxxxx" or "python"."""
    asm, cal, out_dir = Path(asm), Path(cal), Path(out_dir)
    asx_dir = Path(asx_dir) if asx_dir else None
    if assembler == "auto":
        assembler = "asxxxx" if asxxxx_available(asx_dir) else "python"
    if assembler not in ("asxxxx", "python"):
        raise BuildError(f"unknown assembler {assembler!r}")
    rec = BuildRecord(str(asm), str(cal), _sha(asm), _sha(cal))

    findings = run_all(CalFile.load(cal))
    rec.findings = [asdict(f) for f in findings]
    if any(f.severity == ERROR for f in findings) and not force:
        raise BuildError("Safety check failed: " + "; ".join(f.message for f in findings if f.severity == ERROR))

    out_dir.mkdir(parents=True, exist_ok=True)
    src = asm.read_bytes().decode("latin-1").replace("\r", "")
    src = re.sub(r"(?m)^\.define CalDataFile .*$", ".define CalDataFile /cal.mpt/", src)
    (out_dir / "smec.asm").write_text(src, encoding="latin-1")
    (out_dir / "cal.mpt").write_text(cal.read_bytes().decode("latin-1").replace("\r", ""), encoding="latin-1")

    rec.assembler = assembler
    image, fix_at = _assemble_asxxxx(out_dir, asx_dir) if assembler == "asxxxx" else _assemble_python(out_dir)
    image = checksum.fix(image, fix_at)
    rec.fix_address = f"{fix_at:#06x}"
    rec.checksum_ok = checksum.is_valid(image)
    (out_dir / "smec.bin").write_bytes(image)

    rec.bin_sha256 = hashlib.sha256(image).hexdigest()
    rec.built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (out_dir / "build.json").write_text(json.dumps(asdict(rec), indent=2))
    return rec
