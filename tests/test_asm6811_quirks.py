"""asm6811's opt-in quirks (the CHeM2 metadata statements and the `~#` expression ASxxxx accepts).

Everything here is synthetic source written to tmp_path: no third-party firmware, no fixtures. The quirks
are measured against ASxxxx on the real T3 / T-SBEC / T-GLHS sources in tests/test_golden_platforms.py
(`test_asxxxx_builds_the_same_images_for_every_family`); this file pins the mechanism and, as importantly,
that the default stays strict so the v19 build can never accept a line it used to reject.
"""
import pytest

from tsmec.build.asm6811 import QUIRKS, AsmError, assemble


def _asm(tmp_path, body, quirks=()):
    p = tmp_path / "t.asm"
    p.write_text("\t.area ROM (ABS)\nRam == 0x0040\nflg_bit5 == 0x20\n\t.org 0x8000\n" + body + "\n")
    return assemble(p, quirks=quirks)


def _code(res):
    return b"".join(data for _, data, _, _ in res.listing)


def test_default_is_strict_about_chem2_and_dot_chem(tmp_path):
    with pytest.raises(AsmError, match="chem2"):
        _asm(tmp_path, "\tchem2 title Synthetic\n\tnop")
    with pytest.raises(AsmError, match=r"\.chem"):
        _asm(tmp_path, "\t.chem 3 n LB600 in_desc 0 65535\n\tnop")


def test_chem_quirk_skips_both_statements_and_says_so(tmp_path):
    res = _asm(tmp_path, "\tchem2 title Synthetic\n\tnop\n\t.chem 3 n LB600 in_desc 0 65535 in Y 0 256\n\tnop", ("chem",))
    assert _code(res) == b"\x01\x01"                         # two nops, nothing from the metadata lines
    assert len(res.messages) == 2 and all("skipped CHeM2 metadata" in m for m in res.messages)
    assert res.messages[0].endswith("(chem2)") and res.messages[1].endswith("(.chem)")


def test_chem_quirk_swallows_nothing_else(tmp_path):
    with pytest.raises(AsmError, match="bogus"):
        _asm(tmp_path, "\tbogus 1", ("chem",))
    with pytest.raises(AsmError, match="chem3"):
        _asm(tmp_path, "\tchem3 title x", ("chem",))


def test_default_rejects_hash_after_tilde(tmp_path):
    with pytest.raises(AsmError, match="can't parse expression"):
        _asm(tmp_path, "\tanda ~#flg_bit5")


def test_hash_expr_quirk_reads_tilde_hash_as_tilde_like_asxxxx(tmp_path):
    # measured with ASxxxx V5: `anda ~#flg_bit5` -> B4 FF DF (extended ANDA $FFDF), not an immediate
    assert _code(_asm(tmp_path, "\tanda ~#flg_bit5", ("hash-expr",))) == b"\xb4\xff\xdf"
    assert _code(_asm(tmp_path, "\tandb ~#0x20", ("hash-expr",))) == b"\xf4\xff\xdf"


def test_hash_expr_quirk_leaves_real_immediates_alone(tmp_path):
    res = _asm(tmp_path, "\tldaa #0x20\n\tldaa #~flg_bit5\n\tldaa #$#32", ("hash-expr",))
    assert _code(res) == b"\x86\x20\x86\xdf\x86\x20"


def test_unknown_quirk_is_an_error_not_silently_ignored(tmp_path):
    with pytest.raises(ValueError, match="unknown assembler quirk.*nope"):
        _asm(tmp_path, "\tnop", ("chem", "nope"))


def test_every_quirk_is_documented():
    assert set(QUIRKS) == {"chem", "hash-expr"}
    assert all(len(text) > 20 for text in QUIRKS.values())
