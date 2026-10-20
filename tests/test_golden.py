"""Golden-set byte-identity check, the gate from playbook task P1-T1.

The four archived calibrations, their BINs and the car's BIN are third-party
files and are not published, so everything that needs them skips unless
`TSMEC_GOLDEN` points at a folder holding the archived `*.mpt`/`*.bin` pairs:

    TSMEC_GOLDEN=/path/to/_reference pytest -q tests/test_golden.py

The mask tests and the skip tests need no fixtures. The ASxxxx parity test also
skips here: ASxxxx V5 is not installed, so that criterion is [unverified].
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import FIX

import tsmec
from tsmec.build import golden, pipeline

SRC = Path(tsmec.__file__).resolve().parents[1]
FIRMWARE = FIX / "T-SMEC_v19.asm"
GOLDEN_DIR = Path(os.environ["TSMEC_GOLDEN"]).expanduser() if os.environ.get("TSMEC_GOLDEN") else None

needs_golden = pytest.mark.skipif(GOLDEN_DIR is None or not GOLDEN_DIR.is_dir(),
                                  reason="TSMEC_GOLDEN not set: the archived golden set is private")
needs_firmware = pytest.mark.skipif(not FIRMWARE.is_file(), reason="T-SMEC_v19.asm not in fixtures")

REFERENCE = bytes((i * 31 + 7) & 0xFF for i in range(0x8000))
PLANT = 0x9000 + 0x21  # inside the code area, well away from either masked byte


def _cli(*args, env=None, cwd=None):
    """Run the check as a subprocess, against this tree's `src`, without ambient fixture env."""
    e = {k: v for k, v in os.environ.items() if k not in ("TSMEC_GOLDEN", "TSMEC_FIXTURES")}
    e["PYTHONPATH"] = os.pathsep.join(p for p in (str(SRC), e.get("PYTHONPATH", "")) if p)
    e.update(env or {})
    return subprocess.run([sys.executable, "-m", "tsmec.build.golden", *args],
                          capture_output=True, text=True, env=e, cwd=str(cwd or SRC.parent))


def _pair():
    """The first archived pair, sorted by name (22 ATX first)."""
    found = golden.discover(GOLDEN_DIR, FIX)
    assert found.pairs, found.skipped
    return found.pairs[0]


# ---------------------------------------------------------------- the five, today

@needs_golden
@needs_firmware
def test_all_five_golden_images_are_byte_identical():
    report = golden.check(asm=FIRMWARE, assembler="python")
    assert len(report.results) == 5, report.text()
    assert not report.failed and not report.errors, report.text()
    assert [r.status for r in report.results] == ["pass"] * 5, report.text()
    names = [r.name for r in report.results]
    assert len([n for n in names if n.startswith("T-SMEC_")]) == 4, names
    assert "car_3bar" in names
    assert report.exit_code == 0


@needs_golden
@needs_firmware
def test_report_names_all_five_and_the_masked_bytes():
    text = golden.check(asm=FIRMWARE, assembler="python").text()
    for pair in golden.discover(GOLDEN_DIR, FIX).pairs:
        assert pair.name in text
    assert "5 of 5 identical" in text
    assert "0x800c" in text and "0xff50" in text


@needs_golden
@needs_firmware
def test_only_the_two_checksum_bytes_differ_in_the_assembled_images():
    """The measured baseline: archived pairs differ at both masked bytes, the car at 0xFF50 only."""
    report = golden.check(asm=FIRMWARE, assembler="python")
    for r in report.results:
        if r.name == "car_3bar":
            assert r.masked_hits == [golden.MP_TUNER_FIX], r.masked_hits
        else:
            assert r.masked_hits == [golden.CHKFIX, golden.MP_TUNER_FIX], r.masked_hits


# ---------------------------------------------------------------- planted changes

@needs_golden
@needs_firmware
def test_planted_byte_in_a_copy_of_the_assembled_image_is_reported():
    pair = _pair()
    image, symbols = golden.assemble_pair(pair, FIRMWARE)
    planted = bytearray(image)
    planted[PLANT - 0x8000] ^= 0xFF  # one byte, in a temp copy, never in the source
    ref = pair.ref.read_bytes()
    diffs = golden.compare_images(bytes(planted), ref, symbols)
    assert len(diffs) == 1, [d.text() for d in diffs]
    d = diffs[0]
    assert d.address == PLANT
    assert d.expected == ref[PLANT - 0x8000] and d.got == planted[PLANT - 0x8000]
    label, offset = golden.nearest_label(symbols, PLANT)
    assert d.label == label and d.offset == offset
    assert d.label, "a code address must have a label at or below it"
    assert symbols[d.label] + d.offset == PLANT
    assert f"{PLANT:#06x}" in d.text() and label in d.text()


@needs_golden
@needs_firmware
def test_cli_exits_non_zero_on_a_planted_change(tmp_path):
    pair = _pair()
    refdir, empty = tmp_path / "ref", tmp_path / "no-fixtures"
    refdir.mkdir()
    empty.mkdir()
    shutil.copy(pair.cal, refdir / pair.cal.name)
    image, symbols = golden.assemble_pair(pair, FIRMWARE)
    ref = bytearray(pair.ref.read_bytes())
    ref[PLANT - 0x8000] ^= 0xFF
    (refdir / pair.ref.name).write_bytes(bytes(ref))

    run = _cli("--golden", str(refdir), "--fixtures", str(empty), "--asm", str(FIRMWARE))
    assert run.returncode == 1, run.stdout + run.stderr
    assert f"{PLANT:#06x}" in run.stdout
    assert "expected" in run.stdout and "got" in run.stdout
    label, offset = golden.nearest_label(symbols, PLANT)
    assert f"{label}+{offset:#04x}" in run.stdout
    assert "FAIL" in run.stdout


@needs_golden
@needs_firmware
def test_cli_exit_zero_when_only_the_checksum_bytes_differ(tmp_path):
    """A reference that differs at 0x800C and 0xFF50 and nowhere else still passes."""
    pair = _pair()
    refdir, empty = tmp_path / "ref", tmp_path / "no-fixtures"
    refdir.mkdir()
    empty.mkdir()
    image, _ = golden.assemble_pair(pair, FIRMWARE)
    ref = bytearray(image)
    for addr in golden.MASKED:
        ref[addr - 0x8000] ^= 0xFF  # forced to differ at both, masked anyway
    (refdir / pair.cal.name).write_bytes(pair.cal.read_bytes())
    (refdir / pair.ref.name).write_bytes(bytes(ref))

    run = _cli("--golden", str(refdir), "--fixtures", str(empty), "--asm", str(FIRMWARE))
    assert run.returncode == 0, run.stdout + run.stderr
    assert "pass" in run.stdout and "1 of 1 identical" in run.stdout


# ---------------------------------------------------------------- mask exactness

def test_masks_exactly_the_two_checksum_bytes_the_playbook_names():
    assert golden.MASKED == (0x800C, 0xFF50)
    image = bytearray(REFERENCE)
    for addr in golden.MASKED:
        image[addr - 0x8000] ^= 0xFF
    assert golden.compare_images(bytes(image), REFERENCE) == []
    assert golden.masked_differences(bytes(image), REFERENCE) == [0x800C, 0xFF50]


@pytest.mark.parametrize("address", [0x8000, 0x800B, 0x800D, 0x9000, 0xFF4F, 0xFF51, 0xFFFE, 0xFFFF])
def test_no_other_byte_is_ever_masked(address):
    image = bytearray(REFERENCE)
    image[address - 0x8000] ^= 0x01
    diffs = golden.compare_images(bytes(image), REFERENCE)
    assert [(d.address, d.expected, d.got) for d in diffs] == [
        (address, REFERENCE[address - 0x8000], image[address - 0x8000])]


def test_last_image_byte_at_offset_0x7fff_is_compared():
    """Image offset 0x7FFF is address 0xFFFF, top of the reset vector, and is not masked."""
    assert 0x7FFF not in golden.MASKED  # no such address exists in a 0x8000-based image
    image = bytearray(REFERENCE)
    image[0x7FFF] ^= 0xFF
    assert [d.address for d in golden.compare_images(bytes(image), REFERENCE)] == [0xFFFF]  # 0x8000 + 0x7FFF


def test_nearest_label_is_the_greatest_address_at_or_below_with_an_offset():
    symbols = {"Ram": 0x0040, "DataOrg": 0x8000, "CodeOrg": 0x9000, "Alpha": 0x9000}
    assert golden.nearest_label(symbols, 0x8000) == ("DataOrg", 0)
    assert golden.nearest_label(symbols, 0x9010) == ("Alpha", 0x10)  # tie: first name wins
    assert golden.nearest_label(symbols, 0x8FFF) == ("DataOrg", 0xFFF)  # RAM equates are not labels here
    assert golden.nearest_label({}, 0x9000) == ("", 0)


# ---------------------------------------------------------------- skipping, never failing

def test_skips_cleanly_when_golden_dir_is_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("TSMEC_GOLDEN", raising=False)
    report = golden.check(fixtures=tmp_path, asm=FIRMWARE)
    assert report.results and all(r.status == "skip" for r in report.results)
    assert report.ok and report.exit_code == 0
    assert "skipped" in report.text() and "TSMEC_GOLDEN" in report.text()


def test_missing_directory_and_missing_files_skip_not_fail(tmp_path):
    refdir = tmp_path / "ref"
    refdir.mkdir()
    (refdir / "T-SMEC_22_ATX_S-II.mpt").write_bytes(b";cal\n")  # no BIN beside it
    report = golden.check(golden_dir=refdir, fixtures=tmp_path / "absent",
                          asm=tmp_path / "absent" / "T-SMEC_v19.asm")
    assert report.ok and report.exit_code == 0
    assert report.results and all(r.status == "skip" for r in report.results)
    assert any("no T-SMEC_22_ATX_S-II.bin" in r.detail for r in report.results)
    assert any("not in" in r.detail for r in report.results)


def test_cli_skips_with_exit_zero_when_golden_is_unset(tmp_path):
    run = _cli("--fixtures", str(tmp_path))
    assert run.returncode == 0, run.stdout + run.stderr
    assert "skipped" in run.stdout.lower() and "TSMEC_GOLDEN" in run.stdout


def test_cli_skips_with_exit_zero_when_the_folder_is_missing(tmp_path):
    run = _cli("--golden", str(tmp_path / "nowhere"), "--fixtures", str(tmp_path))
    assert run.returncode == 0, run.stdout + run.stderr
    assert "not a directory" in run.stdout


# ---------------------------------------------------------------- assembler parity

@needs_golden
@needs_firmware
@pytest.mark.skipif(not pipeline.asxxxx_available(), reason="ASxxxx V5 not installed: parity [unverified]")
def test_asxxxx_builds_the_same_five_images():
    """Both assemblers have to produce the same image for every pair, not just pass."""
    found = golden.discover(GOLDEN_DIR, FIX)
    assert len(found.pairs) == 5, found.skipped
    for pair in found.pairs:
        py_image, py_symbols = golden.assemble_pair(pair, FIRMWARE, "python")
        asx_image, _ = golden.assemble_pair(pair, FIRMWARE, "asxxxx")
        assert golden.compare_images(py_image, asx_image, py_symbols) == [], pair.name
        assert golden.check_pair(pair, FIRMWARE, "asxxxx").status == "pass", pair.name
