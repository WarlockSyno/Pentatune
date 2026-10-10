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
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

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


def _assemble_asxxxx(out_dir: Path, asx_dir: Path | None) -> bytes:
    run = lambda *a: subprocess.run(a, cwd=out_dir, capture_output=True, text=True)
    r = run(_tool("as6811", asx_dir), "-z", "-l", "-o", "-s", "smec.asm")
    errs = [l for l in (r.stdout + r.stderr).splitlines() if "error" in l.lower() or l.lstrip().startswith("<")]
    if errs:
        raise BuildError("Assembler errors:\n" + "\n".join(errs[:20]))
    r = run(_tool("aslink", asx_dir), "-n", "-s", "-m", "-u", "smec.rel")
    (out_dir / "link.log").write_text(r.stdout + r.stderr)
    image = s19_to_image(out_dir / "smec.s19")
    used = s19_addresses(out_dir / "smec.s19")
    return image, (checksum.MP_TUNER_FIX if checksum.MP_TUNER_FIX not in used
                   else chkfix_address(out_dir / "smec.lst"))


def _assemble_python(out_dir: Path) -> bytes:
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
