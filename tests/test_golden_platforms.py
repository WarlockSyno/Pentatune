"""Platform-keyed golden sets (ticket 06): the registry, the non-v19 harness, the CLI and the real archive.

Three layers, so CI (which never has the private files) still runs the logic:

* synthetic: an invented firmware and tune written to tmp_path, with a registry entry whose pins are
  computed on the spot. Covers every branch of `golden_platforms` with no third-party bytes at all.
* registry/CLI: shape of `golden_sets.GOLDEN_SETS`, path resolution, skip behaviour, exit codes.
* real archive: needs the extracted turbonator-wiki zips (`python scripts/fetch_golden_archive.py`, folder
  `golden_sets.archive_dir()`); skips with the reason when they are absent.
"""
import dataclasses
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import tsmec
from tsmec.build import asm6811, checksum, golden, golden_platforms, golden_sets
from tsmec.build.golden_sets import GoldenImage, GoldenSet, SourceZip

SRC = Path(tsmec.__file__).resolve().parents[1]
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- synthetic firmware

FIRMWARE = """\t.title synthetic
\t.area ROM (ABS)
\t.define CalDataFile /placeholder.mpt/
\t.org 0x8000
ENDIT1_PNPrefix:
\t.word 0x1234
ENDITM_ECUID:
\t.byte 0x56, 0x78
\tchem2 title Synthetic
\t.chem 3 n A in_desc 0 65535
\t.org 0x8100
CHKFIX_ChecksumFixupValue:
\t.byte 0x33
start:\tnop
\tbra start
\t.include /CalDataFile/
\t.org 0xFFFE
\t.word RESET
"""
TUNE = "\t.org 0x9000\nTABLE:\t.byte 0x01, 0x02, 0x03\nRESET:\tnop\n\tbra RESET\n"


def _build(tmp_path, kind=golden_sets.RELEASED_BIN, firmware=FIRMWARE, tune=TUNE, checksum_model=golden_sets.MODEL_V19,
          ecuid_target=0x8003, quirks=("chem",), ref_edit=None, pin_ref=True):
    """Write the synthetic archive folder and return (gset, archive_root)."""
    root = tmp_path / "archive"
    folder = root / "synth"
    folder.mkdir(parents=True)
    (folder / "fw.asm").write_bytes(firmware.encode())      # bytes: write_text would translate newlines on Windows
    (folder / "tune.mpt").write_bytes(tune.encode())
    ref_name = ref_sha = None
    if kind == golden_sets.RELEASED_BIN:
        res = asm6811.assemble(folder / "fw.asm", folder / "tune.mpt", quirks=quirks)
        image = bytearray(res.image)
        image[0xFF50 - 0x8000] = 0xAB                       # MPTune's correction byte
        image[0x8100 - 0x8000] = 0x44                       # the CHKFIX byte
        if ref_edit:
            ref_edit(image)
        (folder / "tune.bin").write_bytes(bytes(image))
        ref_name, ref_sha = "tune.bin", _sha(bytes(image))
    gset = GoldenSet(
        platform="synth-" + kind, title="synthetic", kind=kind, gap="a synthetic gap",
        zip=SourceZip("synth", "synth.*.zip", "0" * 64, "nowhere"),
        firmware="fw.asm", firmware_sha256=_sha(firmware.encode()),
        images=(GoldenImage("tune.mpt", _sha(tune.encode()), ref_name, ref_sha),),
        quirks=quirks, checksum=checksum_model, ecuid_target=ecuid_target)
    return gset, root


def test_released_bin_set_passes_with_both_masked_bytes_differing(tmp_path):
    gset, root = _build(tmp_path)
    report = golden_platforms.check_set(gset, root)
    assert [r.status for r in report.results] == ["pass"], report.text()
    r = report.results[0]
    assert r.masked_hits == [0x8100, 0xFF50]                 # CHKFIX read from the symbol table, plus 0xFF50
    assert report.exit_code == 0
    text = report.text()
    assert "1 of 1 identical to the released BIN" in text and "0xff50" in text and "a synthetic gap" in text
    assert "golden set [synth-released-bin]" in text and "quirks: chem" in text


def test_released_bin_difference_outside_the_mask_fails_by_address_and_label(tmp_path):
    def plant(image):
        image[0x9001 - 0x8000] ^= 0xFF
    gset, root = _build(tmp_path, ref_edit=plant)
    report = golden_platforms.check_set(gset, root)
    assert report.exit_code == 1 and [r.status for r in report.results] == ["fail"]
    (d,) = report.results[0].differences
    assert d.address == 0x9001 and d.label == "TABLE" and d.offset == 1
    assert "0x9001" in report.text() and "TABLE+0x01" in report.text()


def test_a_difference_at_the_masked_bytes_alone_is_not_a_failure(tmp_path):
    gset, root = _build(tmp_path, ref_edit=lambda im: im.__setitem__(0xFF50 - 0x8000, 0x00))
    assert golden_platforms.check_set(gset, root).exit_code == 0


def test_a_released_bin_without_a_chkfix_symbol_cannot_name_its_masked_byte(tmp_path):
    gset, root = _build(tmp_path, firmware=FIRMWARE.replace("CHKFIX_ChecksumFixupValue", "OTHER_Value"))
    report = golden_platforms.check_set(gset, root)
    assert report.exit_code == 2 and "no CHKFIX_* symbol" in report.results[0].detail


def test_an_edited_calibration_is_drift_and_exit_2_before_anything_is_assembled(tmp_path):
    gset, root = _build(tmp_path)
    (root / "synth" / "tune.mpt").write_bytes((TUNE + "; edited\n").encode())
    report = golden_platforms.check_set(gset, root)
    assert report.exit_code == 2
    assert "fixture drift" in report.results[0].detail and "tune.mpt" in report.results[0].detail
    assert "ERROR" not in report.text() and "error" in report.text()


def test_an_edited_released_bin_is_drift_too(tmp_path):
    gset, root = _build(tmp_path)
    data = bytearray((root / "synth" / "tune.bin").read_bytes())
    data[5] ^= 1
    (root / "synth" / "tune.bin").write_bytes(bytes(data))
    detail = golden_platforms.check_set(gset, root).results[0].detail
    assert "tune.bin" in detail and "fixture drift" in detail


def test_missing_file_skips_the_whole_set_and_exits_zero(tmp_path):
    gset, root = _build(tmp_path)
    (root / "synth" / "tune.bin").unlink()
    report = golden_platforms.check_set(gset, root)
    assert [r.status for r in report.results] == ["skip"] and report.exit_code == 0
    assert "1 file(s) missing" in report.text() and "tune.bin" in report.text()
    assert "fetch_golden_archive.py" in report.text()
    empty = golden_platforms.check_set(gset, tmp_path / "nothing-here")
    assert [r.status for r in empty.results] == ["skip"] and empty.exit_code == 0


def test_assembly_error_is_exit_2_not_a_pass(tmp_path):
    gset, root = _build(tmp_path)                            # built with the chem quirk ...
    report = golden_platforms.check_set(dataclasses.replace(gset, quirks=()), root)   # ... checked without it
    assert report.exit_code == 2 and "chem2" in report.results[0].detail


def test_only_the_python_assembler_and_only_non_legacy_sets(tmp_path):
    gset, root = _build(tmp_path)
    with pytest.raises(golden.GoldenError, match="built-in assembler only"):
        golden_platforms.check_set(gset, root, assembler="asxxxx")
    with pytest.raises(golden.GoldenError, match="golden.check"):
        golden_platforms.check_set(golden_sets.get(golden_sets.V19), root)
    with pytest.raises(KeyError, match="no golden set for platform 'nope'"):
        golden_platforms.check_set("nope", root)


# ---- consistency sets

def _consistency(tmp_path, **kw):
    gset, root = _build(tmp_path, kind=golden_sets.CONSISTENCY, **kw)
    return gset, golden_platforms.check_set(gset, root)


def test_consistency_set_passes_and_says_what_it_checked(tmp_path):
    gset, report = _consistency(tmp_path)
    assert [r.status for r in report.results] == ["pass"], report.text()
    notes = "; ".join(report.results[0].notes)
    assert "reset 0x9003" in notes and "deterministic" in notes and "correction at 0xff50" in notes
    assert "1 of 1 consistent" in report.text() and "a synthetic gap" in report.text()
    assert "identical" not in report.text()                  # a consistency pass never claims byte identity


def test_consistency_without_the_v19_model_says_the_checksum_was_not_checked(tmp_path):
    _, report = _consistency(tmp_path, checksum_model=golden_sets.NOT_APPLICABLE, ecuid_target=None)
    assert report.exit_code == 0 and "checksum not checked" in "; ".join(report.results[0].notes)


def test_consistency_fails_on_a_reset_vector_outside_the_rom(tmp_path):
    _, report = _consistency(tmp_path, firmware=FIRMWARE.replace(".word RESET", ".word 0x1000"))
    assert report.exit_code == 1 and "reset vector 0x1000 is not inside the ROM" in report.results[0].detail
    assert "FAIL" in report.text() and "reset vector" in report.text()


def test_consistency_fails_when_the_pinned_ecuid_byte_moves(tmp_path):
    _, report = _consistency(tmp_path, ecuid_target=0x8005)
    assert report.exit_code == 1
    assert "ENDITM_ECUID+1) is 0x8003, pinned 0x8005" in report.results[0].detail


def test_consistency_fails_without_an_ecuid_symbol_when_the_model_is_claimed(tmp_path):
    _, report = _consistency(tmp_path, firmware=FIRMWARE.replace("ENDITM_ECUID", "OTHER_ID"))
    assert report.exit_code == 1 and "no ENDITM_ECUID symbol" in report.results[0].detail


def test_consistency_fails_when_0xff50_is_taken_and_there_is_no_chkfix(tmp_path):
    fw = FIRMWARE.replace("CHKFIX_ChecksumFixupValue", "OTHER_Value").replace(
        "\t.org 0xFFFE", "\t.org 0xFF50\n\t.byte 0x00\n\t.org 0xFFFE")
    _, report = _consistency(tmp_path, firmware=fw)
    assert report.exit_code == 1 and "0xff50 is occupied" in report.results[0].detail


def test_consistency_falls_back_to_chkfix_when_0xff50_is_taken(tmp_path):
    fw = FIRMWARE.replace("\t.org 0xFFFE", "\t.org 0xFF50\n\t.byte 0x00\n\t.org 0xFFFE")
    _, report = _consistency(tmp_path, firmware=fw)
    assert report.exit_code == 0 and "correction at 0x8100" in "; ".join(report.results[0].notes)


def test_consistency_fails_on_bytes_assembled_below_the_rom(tmp_path):
    _, report = _consistency(tmp_path, firmware=FIRMWARE.replace("\t.org 0xFFFE", "\t.org 0x7000\n\t.byte 1\n\t.org 0xFFFE"))
    assert report.exit_code == 1 and "1 byte(s) assembled below 0x8000" in report.results[0].detail


# ---------------------------------------------------------------- the registry

def test_the_registry_has_v19_first_and_exactly_the_planned_sets():
    assert golden_sets.platforms() == ("tsmec-v19", "tt3-v1", "tt3ii-v1", "tsbec-v3", "tglhs-v1")
    assert golden_sets.GOLDEN_SETS[0].legacy and golden_sets.get("tsmec-v19").platform == golden_sets.V19
    assert [s.platform for s in golden_sets.archive_sets()] == ["tt3-v1", "tt3ii-v1", "tsbec-v3", "tglhs-v1"]
    with pytest.raises(KeyError, match="known: tsmec-v19"):
        golden_sets.get("nope")


@pytest.mark.parametrize("gset", golden_sets.archive_sets(), ids=lambda s: s.platform)
def test_every_archive_set_is_fully_pinned_and_honest_about_its_evidence(gset):
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", gset.platform)       # ticket 01's Platform.id convention
    assert gset.zip and HEX64.match(gset.zip.sha256) and gset.zip.glob.endswith(".zip")
    assert gset.firmware and HEX64.match(gset.firmware_sha256) and gset.images and gset.gap
    names = [n for n, _ in gset.files()]
    assert len(names) == len(set(names)) and all(Path(n).name == n for n in names)
    assert all(HEX64.match(h) for _, h in gset.files())
    assert set(gset.quirks) <= set(asm6811.QUIRKS)
    if gset.kind == golden_sets.RELEASED_BIN:
        assert all(im.ref and im.ref_sha256 for im in gset.images)       # a real cross-check exists per image
        assert all(im.cal.endswith(".mpt") and im.ref.endswith(".bin") for im in gset.images)
    else:
        assert gset.kind == golden_sets.CONSISTENCY
        assert not any(im.ref or im.ref_sha256 for im in gset.images)
        assert "NO released BIN" in gset.gap                              # the gap is written down, per set
    assert (gset.checksum == golden_sets.MODEL_V19) == (gset.ecuid_target is not None)


def test_the_documented_inventory_of_the_archive_sets():
    got = {s.platform: (s.kind, len(s.images)) for s in golden_sets.archive_sets()}
    assert got == {"tt3-v1": ("released-bin", 2), "tt3ii-v1": ("released-bin", 2),
                   "tsbec-v3": ("consistency", 9), "tglhs-v1": ("consistency", 2)}


def test_archive_dir_resolution_order(tmp_path):
    assert golden_sets.archive_dir({}) == SRC.parent / "tests" / "fixtures" / "archive"
    assert golden_sets.archive_dir({"TSMEC_FIXTURES": str(tmp_path)}) == tmp_path / "archive"
    both = {"TSMEC_FIXTURES": str(tmp_path), "TSMEC_ARCHIVE_FIXTURES": str(tmp_path / "elsewhere")}
    assert golden_sets.archive_dir(both) == tmp_path / "elsewhere"


def test_skip_reason_names_the_missing_files_and_the_fetch_script(tmp_path):
    env = {"TSMEC_ARCHIVE_FIXTURES": str(tmp_path)}
    gset = golden_sets.get("tsbec-v3")
    why = golden_sets.skip_reason(gset, env)
    assert "T-SBEC_v3.asm" in why and "(+7 more)" in why and "fetch_golden_archive.py" in why
    folder = tmp_path / gset.dirname
    folder.mkdir()
    for name, _ in gset.files():
        (folder / name).write_text("x")
    assert golden_sets.skip_reason(gset, env) is None and golden_sets.missing_files(gset, tmp_path) == []
    assert golden_sets.skip_reason(golden_sets.get("tsmec-v19"), env) is None


# ---------------------------------------------------------------- the CLI

def _cli(*args, env=None):
    e = {k: v for k, v in os.environ.items() if k not in ("TSMEC_GOLDEN", "TSMEC_FIXTURES", "TSMEC_ARCHIVE_FIXTURES")}
    e["PYTHONPATH"] = os.pathsep.join(p for p in (str(SRC), e.get("PYTHONPATH", "")) if p)
    e.update(env or {})
    return subprocess.run([sys.executable, "-m", "tsmec.build.golden", *args], capture_output=True, text=True,
                          env=e, cwd=str(SRC.parent))


def test_list_platforms_names_every_set_and_its_kind(tmp_path):
    out = _cli("--list-platforms", env={"TSMEC_FIXTURES": str(tmp_path)})
    assert out.returncode == 0, out.stderr
    for gset in golden_sets.GOLDEN_SETS:
        assert gset.platform in out.stdout and gset.kind in out.stdout
    assert "fixture file(s) missing" in out.stdout


def test_a_platform_set_with_no_archive_is_skipped_with_exit_zero(tmp_path):
    out = _cli("--platform", "tsbec-v3", env={"TSMEC_FIXTURES": str(tmp_path)})
    assert out.returncode == 0, out.stdout + out.stderr
    assert "golden set [tsbec-v3]" in out.stdout and "skipped" in out.stdout and "fetch_golden_archive.py" in out.stdout
    assert "consistent" not in out.stdout                                # never reads like a pass


def test_all_with_nothing_present_skips_every_set(tmp_path):
    out = _cli("--platform", "all", env={"TSMEC_FIXTURES": str(tmp_path)})
    assert out.returncode == 0, out.stdout + out.stderr
    assert out.stdout.count("skipped") == 5                              # v19 and the four archive sets
    assert not re.search(r"\bpass\b|\bidentical\b", out.stdout.replace("byte-identical", ""))


def test_unknown_platform_and_wrong_assembler_are_usage_errors():
    out = _cli("--platform", "nope")
    assert out.returncode == 2 and "unknown platform 'nope'" in out.stdout and "tt3-v1" in out.stdout
    out = _cli("--platform", "tt3-v1", "--assembler", "asxxxx")
    assert out.returncode == 2 and "tsmec-v19 only" in out.stdout


def test_without_a_platform_the_v19_gate_runs_exactly_as_before(tmp_path):
    plain = _cli(env={"TSMEC_FIXTURES": str(tmp_path)})
    named = _cli("--platform", "tsmec-v19", env={"TSMEC_FIXTURES": str(tmp_path)})
    assert plain.returncode == named.returncode == 0
    assert plain.stdout == named.stdout and plain.stdout.startswith("golden set: skipped")
    assert "TSMEC_GOLDEN is not set" in plain.stdout


def test_main_in_process_lists_rejects_and_skips(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TSMEC_FIXTURES", str(tmp_path))
    monkeypatch.delenv("TSMEC_ARCHIVE_FIXTURES", raising=False)
    monkeypatch.delenv("TSMEC_GOLDEN", raising=False)
    assert golden.main(["--list-platforms"]) == 0
    listing = capsys.readouterr().out
    assert all(p in listing for p in golden_sets.platforms()) and "9 image(s), 10 of 10 fixture file(s) missing" in listing
    assert golden.main(["--platform", "nope"]) == 2 and "unknown platform" in capsys.readouterr().out
    assert golden.main(["--platform", "tt3-v1", "--assembler", "auto"]) == 2 and "tsmec-v19 only" in capsys.readouterr().out
    assert golden.main(["--platform", "tt3-v1", "--archive", str(tmp_path / "none")]) == 0
    skipped = capsys.readouterr().out
    assert "golden set [tt3-v1]" in skipped and "skipped:" in skipped


def test_all_runs_v19_then_each_set_and_returns_the_worst_code(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("TSMEC_GOLDEN", raising=False)
    good, root = _build(tmp_path / "g")
    bad, bad_root = _build(tmp_path / "b", ref_edit=lambda im: im.__setitem__(0x9001 - 0x8000, 0x77))
    # one archive folder for both: the second synthetic set reuses 'synth' under its own root, so run them apart
    monkeypatch.setattr(golden_sets, "GOLDEN_SETS", (golden_sets.GOLDEN_SETS[0], good))
    assert golden.main(["--platform", "all", "--archive", str(root), "--fixtures", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert out.index("golden set: skipped") < out.index("golden set [synth-released-bin]")
    monkeypatch.setattr(golden_sets, "GOLDEN_SETS", (golden_sets.GOLDEN_SETS[0], bad))
    assert golden.main(["--platform", "synth-released-bin", "--archive", str(bad_root)]) == 1
    capsys.readouterr()


def test_a_set_that_cannot_run_prints_why_and_exits_2(tmp_path, monkeypatch, capsys):
    gset, root = _build(tmp_path)
    monkeypatch.setattr(golden_sets, "GOLDEN_SETS", (golden_sets.GOLDEN_SETS[0], gset))

    def boom(*args, **kwargs):
        raise golden.GoldenError("boom")
    monkeypatch.setattr(golden_platforms, "check_set", boom)
    assert golden.main(["--platform", gset.platform, "--archive", str(root)]) == 2
    assert "could not run: boom" in capsys.readouterr().out


# ---------------------------------------------------------------- the real archive (skips without it)

ARCHIVE = golden_sets.archive_dir()


def _have(*platforms):
    return all(not golden_sets.missing_files(golden_sets.get(p), ARCHIVE) for p in platforms)


def _needs(*platforms):
    return pytest.mark.skipif(not _have(*platforms), reason=(
        f"archive fixtures for {', '.join(platforms)} not extracted in {ARCHIVE}: "
        f"run scripts/fetch_golden_archive.py (see docs/golden-sets.md)"))


@_needs("tt3-v1", "tt3ii-v1")
def test_t3_and_t3ii_rebuild_their_released_bins_except_the_two_checksum_bytes():
    seen = 0
    for platform in ("tt3-v1", "tt3ii-v1"):
        gset = golden_sets.get(platform)
        report = golden_platforms.check_set(gset, ARCHIVE)
        assert [r.status for r in report.results] == ["pass", "pass"], report.text()
        for im, r in zip(gset.images, report.results):
            ref = (ARCHIVE / gset.dirname / im.ref).read_bytes()
            assert _sha(ref) == im.ref_sha256 and len(ref) == 0x8000
            assert len(r.masked_hits) == 2 and golden.MPTUNE_FIX in r.masked_hits   # the mask hides real differences
            assert checksum.is_valid(ref)                                           # [measured] MPTune's byte-sum model
            seen += 1
    assert seen == 4


@_needs("tt3-v1", "tt3ii-v1")
def test_a_real_rebuild_reports_a_planted_change_and_a_tampered_bin_is_drift(tmp_path):
    gset = golden_sets.get("tt3-v1")
    im, folder = gset.images[0], ARCHIVE / gset.dirname
    res = asm6811.assemble(folder / gset.firmware, folder / im.cal, quirks=gset.quirks)
    plant = 0x9000 + 0x21
    planted = bytearray(res.image)
    planted[plant - 0x8000] ^= 0xFF
    chkfix = next(a for n, a in res.symbols.items() if n.startswith("CHKFIX_"))
    ref = (folder / im.ref).read_bytes()
    diffs = golden.compare_images(bytes(planted), ref, res.symbols, (chkfix, golden.MPTUNE_FIX))
    assert [d.address for d in diffs] == [plant] and diffs[0].label
    # and the pin catches a BIN that is not the released file, before any comparison can pass on it
    shutil.copytree(folder, tmp_path / gset.dirname)
    victim = tmp_path / gset.dirname / im.ref
    data = bytearray(ref)
    data[0x1234] ^= 0x01
    victim.write_bytes(bytes(data))
    report = golden_platforms.check_set(gset, tmp_path)
    assert report.exit_code == 2 and report.results[0].status == "error" and "fixture drift" in report.results[0].detail
    assert report.results[1].status == "pass"                                       # the untouched image still checks


@_needs("tsbec-v3", "tglhs-v1")
def test_sbec_and_glhs_are_internally_consistent_and_the_gap_is_stated():
    sbec = golden_platforms.check_set("tsbec-v3", ARCHIVE)
    assert [r.status for r in sbec.results] == ["pass"] * 9, sbec.text()
    assert all("checksum arithmetic ok, correction at 0xff50" in "; ".join(r.notes) for r in sbec.results)
    glhs = golden_platforms.check_set("tglhs-v1", ARCHIVE)
    assert [r.status for r in glhs.results] == ["pass"] * 2, glhs.text()
    assert all("checksum not checked" in "; ".join(r.notes) for r in glhs.results)
    for report in (sbec, glhs):
        assert "NO released BIN" in report.text() and all("deterministic" in "; ".join(r.notes) for r in report.results)
    out = _cli("--platform", "all", env={"TSMEC_ARCHIVE_FIXTURES": str(ARCHIVE)}) if _have("tt3-v1", "tt3ii-v1") else None
    if out is not None:
        assert out.returncode == 0, out.stdout + out.stderr
        assert "9 of 9 consistent" in out.stdout and "2 of 2 consistent" in out.stdout
        assert out.stdout.count("2 of 2 identical to the released BIN") == 2


def _asxxxx_image(asm: Path, cal: Path, tmp: Path):
    """Build with the real ASxxxx like pipeline.build, but tolerate its errors on CHeM2 metadata lines only."""
    from tsmec.build.s19 import s19_to_image
    src = asm.read_bytes().decode("latin-1").replace("\r", "")
    src = re.sub(r"(?m)^\.define CalDataFile .*$", ".define CalDataFile /cal.mpt/", src)
    (tmp / "smec.asm").write_text(src, encoding="latin-1")
    (tmp / "cal.mpt").write_text(cal.read_bytes().decode("latin-1").replace("\r", ""), encoding="latin-1")
    r = subprocess.run(["as6811", "-z", "-l", "-o", "-s", "smec.asm"], cwd=tmp, capture_output=True, text=True)
    lines = src.split("\n")
    bad = []
    for m in re.finditer(r"\?ASxxxx-Error-<\w> in line (\d+) of smec\.asm", r.stdout + r.stderr):
        text = lines[int(m.group(1)) - 1].split()
        if not text or text[0].lower() not in ("chem2", ".chem"):
            bad.append((int(m.group(1)), " ".join(text)[:60]))
    assert not bad, f"ASxxxx rejected something other than CHeM2 metadata: {bad[:5]}"
    subprocess.run(["aslink", "-n", "-s", "-m", "-u", "smec.rel"], cwd=tmp, capture_output=True, text=True, check=True)
    return s19_to_image(tmp / "smec.s19")


@pytest.mark.skipif(shutil.which("as6811") is None or shutil.which("aslink") is None,
                    reason="ASxxxx (as6811/aslink) not on PATH")
@_needs("tt3-v1", "tt3ii-v1", "tsbec-v3", "tglhs-v1")
def test_asxxxx_builds_the_same_images_for_every_family(tmp_path):
    """The only external check the T-SBEC and T-GLHS images get: asm6811 (with its quirks) equals real ASxxxx,
    byte for byte over the whole image, for all 15 calibrations. ASxxxx errors out on the CHeM2 lines, so a
    nonzero as6811 exit is expected there and tolerated for those lines only."""
    n = 0
    for gset in golden_sets.archive_sets():
        folder = ARCHIVE / gset.dirname
        for im in gset.images:
            work = tmp_path / f"{gset.platform}-{n}"
            work.mkdir()
            theirs = _asxxxx_image(folder / gset.firmware, folder / im.cal, work)
            ours = asm6811.assemble(folder / gset.firmware, folder / im.cal, quirks=gset.quirks).image
            assert ours == theirs, f"{gset.platform}/{im.name}: asm6811 and ASxxxx differ"
            n += 1
    assert n == 15
