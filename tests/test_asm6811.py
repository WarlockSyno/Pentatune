import json

import pytest
from conftest import FIX

from tsmec.build import checksum, pipeline
from tsmec.build.asm6811 import AsmError, assemble

FIRMWARE = FIX / "T-SMEC_v19.asm"
MP_TUNER_FIXUP = 0xFF50  # MP Tuner puts its checksum correction here, not in CHKFIX


def _asm(tmp_path, body, name="t.asm"):
    p = tmp_path / name
    p.write_text("\t.area ROM (ABS)\nRam == 0x0040\n\t.org 0x8000\n" + body + "\n")
    return assemble(p)


def _code(res):
    return b"".join(data for _, data, _, _ in res.listing)


@pytest.fixture(scope="module")
def v19():
    if not FIRMWARE.exists():
        pytest.skip("firmware source not in fixtures")
    return assemble(FIRMWARE, FIX / "car_3bar.mpt")


def test_v19_matches_mp_tuner_bin(v19):
    ref = (FIX / "car_3bar.bin").read_bytes()
    diff = [0x8000 + i for i in range(0x8000) if v19.image[i] != ref[i]]
    assert diff == [MP_TUNER_FIXUP]  # the only byte MP Tuner adds after assembling
    assert checksum.fix(v19.image, MP_TUNER_FIXUP) == ref


def test_v19_chkfix_fix_gives_valid_image(v19):
    assert v19.chkfix_address() == 0x800C == v19.symbols["CHKFIX_ChecksumFixupValue"]
    assert checksum.is_valid(checksum.fix(v19.image, v19.chkfix_address()))


def test_v19_symbols(v19):
    s = v19.symbols
    assert s["DataOrg"] == 0x8000 and s["CodeOrg"] == 0x9000
    assert s["Interrupt_TimerOutputCapture1"] == 0x9000
    assert s["BoostButtonCopyrightNotice"] == 0xFEA0
    assert s["vectors"] == 0xFFD6


def test_listing_readable_by_existing_parsers(v19, tmp_path):
    from tsmec.emu.hc11mini import load_symbols
    lst = tmp_path / "smec.lst"
    lst.write_text(v19.listing_text(), encoding="latin-1")
    assert pipeline.chkfix_address(lst) == 0x800C
    syms = load_symbols(lst)
    assert syms["Interrupt_TimerOutputCapture1"] == 0x9000
    assert syms["CodeOrg"] == 0x9000


def test_addressing_modes(tmp_path):
    r = _asm(tmp_path, """
Start:
\tldaa #0x12
\tldaa Ram
\tldaa *Ram
\tldaa Far
\tldaa 5,x
\tldaa 5,y
\tldx 0,y
\tldy 3,x
\tldy #0x1234
\tsty Ram
\tcpd #0x10
\tcmpD 2,y
\tclr Ram
\tclr 1,y
\tjsr Ram
\tjsr Far
\tjmp 0,x
\tbset *Ram, #0x81
\tbclr 1,y, #0x02
\tbrset *Ram, #0x01, Start
\tbrclr 0,X, #0x80 | 0x01, Start
\tbra .
\tldd #~0x0001
\tandb #~(0x01 | 0x02)
\tldab #<0x1234
\tldab #>0x1234
Far:\trts
""")
    assert _code(r).hex(" ") == " ".join([
        "86 12", "96 40", "96 40", "b6 80 49", "a6 05", "18 a6 05", "cd ee 00", "1a ee 03",
        "18 ce 12 34", "18 df 40", "1a 83 00 10", "cd a3 02", "7f 00 40", "18 6f 01",
        "9d 40", "bd 80 49", "6e 00", "14 40 81", "18 1d 01 02", "12 40 01 c6", "1f 00 81 c2",
        "20 fe", "cc ff fe", "c4 fc", "c6 34", "c6 12", "39"])
    assert r.symbols["Far"] == 0x8049


def test_forward_reference_is_extended(tmp_path):
    # A symbol not yet known in pass 1 gets extended addressing, like ASxxxx.
    r = _asm(tmp_path, "\tldaa Late\n\tldaa Ram\nLate == 0x0010")
    assert _code(r).hex(" ") == "b6 00 10 96 40"


def test_data_directives_and_numbers(tmp_path):
    r = _asm(tmp_path, "Lbl :\n\t.byte $%101, 0Hff, 10, 0x7F\n\t.word Lbl, .\n\t.str \"AB\"\nX = 3\n\t.byte X+1")
    assert _code(r).hex(" ") == "05 ff 0a 7f 80 00 80 06 41 42 04"
    assert r.image[:11] == _code(r) and r.image[11] == 0xFF


def test_define_include_and_conditionals(tmp_path):
    (tmp_path / "cal.inc").write_text("CalByte:\n\t.byte 0x42\n")
    p = tmp_path / "main.asm"
    p.write_text(".define CalDataFile /nowhere.tpl/\n\t.org 0x8000\n\t.include /CalDataFile/\n"
                 ".ifndef CalByte\n\t.byte 0x01\n.endif\n.ifdef CalByte\n\t.byte 0x02\n.else\n\t.byte 0x03\n.endif\n")
    r = assemble(p, tmp_path / "cal.inc")
    assert r.image[:2] == b"\x42\x02"


def test_errors_name_file_and_line(tmp_path):
    with pytest.raises(AsmError, match=r"t\.asm:4: unknown mnemonic"):
        _asm(tmp_path, "\tfoo #1")
    with pytest.raises(AsmError, match=r"t\.asm:4: undefined symbol 'Nowhere'"):
        _asm(tmp_path, "\tldaa Nowhere")
    with pytest.raises(AsmError, match="out of range"):
        _asm(tmp_path, "Back:\n" + "\tnop\n" * 200 + "\tbra Back")
    with pytest.raises(AsmError, match="no immediate"):
        _asm(tmp_path, "\tstaa #1")


def test_pipeline_builds_without_asxxxx(tmp_path, monkeypatch):
    if not FIRMWARE.exists():
        pytest.skip("firmware source not in fixtures")
    monkeypatch.setattr(pipeline.shutil, "which", lambda name: None)
    assert not pipeline.asxxxx_available()
    out = tmp_path / "out"
    rec = pipeline.build(FIRMWARE, FIX / "car_3bar.mpt", out, force=True)  # car cal has safety ERRORs
    assert rec.assembler == "python" and rec.checksum_ok
    img = (out / "smec.bin").read_bytes()
    ref = (FIX / "car_3bar.bin").read_bytes()
    # The checksum correction goes in 0xFF50 like MP Tuner's, so the BIN is identical.
    assert img == ref and rec.fix_address == "0xff50"
    meta = json.loads((out / "build.json").read_text())
    assert meta["bin_sha256"] == rec.bin_sha256 and meta["assembler"] == "python"
    assert pipeline.chkfix_address(out / "smec.lst") == 0x800C


def test_pipeline_safety_gate_still_runs(tmp_path, monkeypatch):
    if not FIRMWARE.exists():
        pytest.skip("firmware source not in fixtures")
    from tsmec.checks.rules import Finding
    monkeypatch.setattr(pipeline, "run_all", lambda cal: [Finding("X", pipeline.ERROR, "bad", ())])
    with pytest.raises(pipeline.BuildError, match="Safety check failed"):
        pipeline.build(FIRMWARE, FIX / "car_3bar.mpt", tmp_path / "out", assembler="python")


def test_matches_asxxxx_own_6811_test_file(tmp_path):
    """ASxxxx ships t6811.asm with the expected bytes of every instruction in its comments.

    Not vendored (ASxxxx's licence); point TSMEC_T6811 at it, or keep the project's _reference copy.
    """
    import os
    import re
    from pathlib import Path
    # Same convention as FIX above: default to tests/fixtures/, override with TSMEC_T6811.
    src_path = Path(os.environ.get("TSMEC_T6811") or Path(__file__).parent / "fixtures" / "t6811.asm")
    if not src_path.exists():
        pytest.skip("ASxxxx t6811.asm not available")
    out, expect = ["dir == 0x33", "\t.org 0x8000"], {}
    for line in src_path.read_text(encoding="latin-1").splitlines():
        code = line.split(";")[0].strip()
        if re.match(r"^\.(title|area|setdp|sbttl|blkb)\b", code) or code.startswith("dir:"):
            out.append("")      # relocation areas: dir is placed at 0x33 by the equate above
            continue
        out.append(line)
        m = re.search(r";\s*([0-9A-Fa-f]{2}(?:[ *usr]+[0-9A-Fa-f]{2})*)\s*$", line)
        if m and code:
            expect[len(out)] = bytes(int(x, 16) for x in re.split(r"[ *usr]+", m.group(1).strip()))
    p = tmp_path / "t6811.asm"
    p.write_text("\n".join(out) + "\n")
    got: dict[int, bytes] = {}
    for _addr, data, where, _text in assemble(p).listing:
        ln = int(where.rsplit(":", 1)[1])
        got[ln] = got.get(ln, b"") + data
    bad = [(ln, out[ln - 1].strip()) for ln in expect if got.get(ln, b"") != expect[ln]]
    assert len(expect) > 1500 and not bad, bad[:10]
