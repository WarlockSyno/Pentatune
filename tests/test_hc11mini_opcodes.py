"""Ticket 03: one test per opcode and addressing mode that the firmware actually executes.

The used set is enumerated mechanically: `executed` instruments CPU.step while the
existing verifier (tests/test_features5.py::test_firmware_spark_matches_timing_model)
does its work -- SparkAdvance_TempAboveTMPSWP over the rpm x MAP grid, both throttle
states, plus the single 125-rpm/116-psi run -- and records every opcode byte actually
executed. A linear disassembly sweep is not the source here (data bytes decode as
instructions); it only appears as the separate, larger count in the ticket report.

Results and flags follow the Motorola reference: the M68HC11E Family Technical Data
instruction-set table (document M68HC11E/D, section 3.7, Table 3-2) for cycle counts
per addressing mode and for which of the six flags (H I N Z V C) an instruction
changes, cross-checked against the cycle-by-cycle tables in Appendix A of the NXP
M68HC11 Reference Manual (Rev. 6.1). HC11 branch cost is fixed: Appendix A lists the
same three-cycle sequence (opcode, offset, $FFFF dummy read) for every branch mode,
Table 3-2 lists one number per mode, and BRN -- which never branches -- is documented
as a 3-cycle instruction, so the third cycle runs taken or not. (Two program listings
in the RM annotate conditional branches [2]; the instruction tables and the BRN text
contradict those listings, and the tables win.) Anchor counts the suite already
relied on -- NOP 2, LDAA imm 2, JSR ext 6, BSR 6, MUL 10, RTS 5 -- all match
Table 3-2 and the Appendix A row counts.

Each case asserts the operation result (registers, memory, pc, sp), all six flags --
computed for the flags the reference says the instruction writes, unchanged ("keep")
for the rest -- and the cycle count from CPU.cycles. 'keep' flags start at 1 so an
instruction touching a flag it must not touch shows up.

Expected values in CASES were produced from the manual's Boolean formulae (Appendix
A), independently of hc11mini.py; hc11mini's CPU.CYCLES is a separate table the tests
compare against, and the two mutation checks at the bottom prove both sides of the
comparison are live.
"""
from collections import Counter

import pytest

from tsmec.emu.decode import TABLE, decode
from tsmec.emu.hc11mini import CPU

from conftest import FIX
ASM = FIX / "T-SMEC_v19.asm"
CAL = FIX / "car_3bar.mpt"
needs_asm = pytest.mark.skipif(not ASM.exists(), reason="firmware ASM not present")

# Opcode bytes executed while the existing verifier ran (hex -> execution count),
# measured on the coarse spark grid: 45,109 steps, 51 distinct opcode keys. The
# default 330-point grid executes exactly the same 51 keys.
USED_COUNTS = {
    "05": 338,   # asld inh
    "08": 1335,   # inx inh
    "10": 282,   # sba inh
    "12": 243,   # brset dir
    "13": 177,   # brclr dir
    "16": 622,   # tab inh
    "17": 1335,   # tba inh
    "18 09": 2566,   # dey inh
    "18 3a": 1675,   # aby inh
    "18 8f": 680,   # xgdy inh
    "18 ce": 1335,   # ldy imm
    "20": 995,   # bra rel
    "22": 1335,   # bhi rel
    "23": 442,   # bls rel
    "24": 2390,   # bcc rel
    "25": 177,   # bcs rel
    "27": 2566,   # beq rel
    "28": 257,   # bvc rel
    "2a": 668,   # bpl rel
    "2b": 515,   # bmi rel
    "2c": 88,   # bge rel
    "2e": 177,   # bgt rel
    "32": 340,   # pula inh
    "36": 340,   # psha inh
    "39": 1777,   # rts inh
    "3a": 1760,   # abx inh
    "3d": 1131,   # mul inh
    "40": 338,   # nega inh
    "4c": 57,   # inca inh
    "4d": 265,   # tsta inh
    "4f": 8,   # clra inh
    "5d": 169,   # tstb inh
    "5f": 995,   # clrb inh
    "89": 622,   # adca imm
    "8d": 88,   # bsr rel
    "90": 161,   # suba dir
    "91": 442,   # cmpa dir
    "96": 1963,   # ldaa dir
    "97": 1186,   # staa dir
    "9b": 265,   # adda dir
    "a0": 340,   # suba ix
    "a1": 3435,   # cmpa ix
    "b1": 177,   # cmpa ext
    "bd": 1512,   # jsr ext
    "c6": 1335,   # ldab imm
    "ce": 1335,   # ldx imm
    "d6": 901,   # ldab dir
    "da": 177,   # orab dir
    "e6": 2015,   # ldab ix
    "eb": 1335,   # addb ix
    "f1": 442,   # cmpb ext
}

# One case per (opcode, mode) in USED_COUNTS, 63 cases: conditional branches and
# BRSET/BRCLR get a taken and a not-taken case, BRA and BSR are unconditional.
CASES = [
dict(id="asld_inh", mn="asld", mode="inh", hex="05", cyc=3, pre=dict(a=154, b=188), post=dict(a=53, b=120, flags=dict(h='keep', i='keep', n=0, z=0, v=1, c=1))),
dict(id="inx_inh", mn="inx", mode="inh", hex="08", cyc=3, pre=dict(x=65535, z=0), post=dict(x=0, flags=dict(h='keep', i='keep', n='keep', z=1, v='keep', c='keep'))),
dict(id="sba_inh", mn="sba", mode="inh", hex="10", cyc=2, pre=dict(a=24, b=112), post=dict(a=168, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c=1))),
dict(id="tab_inh", mn="tab", mode="inh", hex="16", cyc=2, pre=dict(a=144), post=dict(b=144, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c='keep'))),
dict(id="tba_inh", mn="tba", mode="inh", hex="17", cyc=2, pre=dict(b=0), post=dict(a=0, flags=dict(h='keep', i='keep', n=0, z=1, v=0, c='keep'))),
dict(id="dey_inh", mn="dey", mode="inh", hex="1809", cyc=4, pre=dict(y=0, z=1), post=dict(y=65535, flags=dict(h='keep', i='keep', n='keep', z=0, v='keep', c='keep'))),
dict(id="aby_inh", mn="aby", mode="inh", hex="183A", cyc=4, pre=dict(b=255, y=256), post=dict(b=255, y=511, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="xgdy_inh", mn="xgdy", mode="inh", hex="188F", cyc=4, pre=dict(a=18, b=52, y=43981), post=dict(a=171, b=205, y=4660, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="ldy_imm", mn="ldy", mode="imm", hex="18CE1234", cyc=4, pre=dict(), post=dict(y=4660, flags=dict(h='keep', i='keep', n=0, z=0, v=0, c='keep'))),
dict(id="pula_inh", mn="pula", mode="inh", hex="32", cyc=4, pre=dict(sp=254, ram={0xff: 0x42}), post=dict(a=66, sp=255, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="psha_inh", mn="psha", mode="inh", hex="36", cyc=3, pre=dict(a=90), post=dict(sp=254, ram={0xff: 0x5a}, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="rts_inh", mn="rts", mode="inh", hex="39", cyc=5, pre=dict(sp=253, ram={0xfe: 0x80, 0xff: 0x00}), post=dict(sp=255, pc=32768, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="abx_inh", mn="abx", mode="inh", hex="3A", cyc=3, pre=dict(b=5, x=255), post=dict(x=260, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="mul_inh", mn="mul", mode="inh", hex="3D", cyc=10, pre=dict(a=144, b=3, c=0, n=1, v=1, z=1), post=dict(a=1, b=176, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c=1))),
dict(id="nega_inh", mn="nega", mode="inh", hex="40", cyc=2, pre=dict(a=128, c=0), post=dict(a=128, flags=dict(h='keep', i='keep', n=1, z=0, v=1, c=1))),
dict(id="inca_inh", mn="inca", mode="inh", hex="4C", cyc=2, pre=dict(a=127), post=dict(a=128, flags=dict(h='keep', i='keep', n=1, z=0, v=1, c='keep'))),
dict(id="tsta_inh", mn="tsta", mode="inh", hex="4D", cyc=2, pre=dict(a=144, c=1), post=dict(a=144, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c=0))),
dict(id="clra_inh", mn="clra", mode="inh", hex="4F", cyc=2, pre=dict(), post=dict(a=0, flags=dict(h='keep', i='keep', n=0, z=1, v=0, c=0))),
dict(id="tstb_inh", mn="tstb", mode="inh", hex="5D", cyc=2, pre=dict(b=144, c=1), post=dict(b=144, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c=0))),
dict(id="clrb_inh", mn="clrb", mode="inh", hex="5F", cyc=2, pre=dict(), post=dict(b=0, flags=dict(h='keep', i='keep', n=0, z=1, v=0, c=0))),
dict(id="adca_imm", mn="adca", mode="imm", hex="8900", cyc=2, pre=dict(a=15, c=1, h=0, i=1), post=dict(a=16, flags=dict(h=1, i='keep', n=0, z=0, v=0, c=0))),
dict(id="bra_rel_taken", mn="bra", mode="rel", hex="2002", cyc=3, pre=dict(), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bhi_rel_taken", mn="bhi", mode="rel", hex="2202", cyc=3, pre=dict(c=0, z=0), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bhi_rel_nt", mn="bhi", mode="rel", hex="2202", cyc=3, pre=dict(c=1), post=dict(pc=32770, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bls_rel_taken", mn="bls", mode="rel", hex="2302", cyc=3, pre=dict(c=1, z=0), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bls_rel_nt", mn="bls", mode="rel", hex="2302", cyc=3, pre=dict(c=0, z=0), post=dict(pc=32770, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bcc_rel_taken", mn="bcc", mode="rel", hex="2402", cyc=3, pre=dict(c=0), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bcc_rel_nt", mn="bcc", mode="rel", hex="2402", cyc=3, pre=dict(c=1), post=dict(pc=32770, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bcs_rel_taken", mn="bcs", mode="rel", hex="2502", cyc=3, pre=dict(c=1), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bcs_rel_nt", mn="bcs", mode="rel", hex="2502", cyc=3, pre=dict(c=0), post=dict(pc=32770, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="beq_rel_taken", mn="beq", mode="rel", hex="2702", cyc=3, pre=dict(z=1), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="beq_rel_nt", mn="beq", mode="rel", hex="2702", cyc=3, pre=dict(z=0), post=dict(pc=32770, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bvc_rel_taken", mn="bvc", mode="rel", hex="2802", cyc=3, pre=dict(c=0, n=0, v=0, z=0), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bvc_rel_nt", mn="bvc", mode="rel", hex="2802", cyc=3, pre=dict(c=0, n=0, v=1, z=0), post=dict(pc=32770, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bpl_rel_taken", mn="bpl", mode="rel", hex="2A02", cyc=3, pre=dict(c=0, n=0, v=0, z=0), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bpl_rel_nt", mn="bpl", mode="rel", hex="2A02", cyc=3, pre=dict(c=0, n=1, v=0, z=0), post=dict(pc=32770, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bmi_rel_taken", mn="bmi", mode="rel", hex="2B02", cyc=3, pre=dict(c=0, n=1, v=0, z=0), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bmi_rel_nt", mn="bmi", mode="rel", hex="2B02", cyc=3, pre=dict(c=0, n=0, v=0, z=0), post=dict(pc=32770, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bge_rel_taken", mn="bge", mode="rel", hex="2C02", cyc=3, pre=dict(n=1, v=1), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bge_rel_nt", mn="bge", mode="rel", hex="2C02", cyc=3, pre=dict(n=1, v=0), post=dict(pc=32770, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bgt_rel_taken", mn="bgt", mode="rel", hex="2E02", cyc=3, pre=dict(n=1, v=1, z=0), post=dict(pc=32772, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bgt_rel_nt", mn="bgt", mode="rel", hex="2E02", cyc=3, pre=dict(z=1), post=dict(pc=32770, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="bsr_rel", mn="bsr", mode="rel", hex="8D02", cyc=6, pre=dict(), post=dict(sp=253, pc=32772, ram={0xfe: 0x80, 0xff: 0x02}, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="suba_dir", mn="suba", mode="dir", hex="9040", cyc=3, pre=dict(a=80, ram={0x40: 0x78}), post=dict(a=216, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c=1))),
dict(id="cmpa_dir", mn="cmpa", mode="dir", hex="9140", cyc=3, pre=dict(a=63, ram={0x40: 0x40}), post=dict(a=63, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c=1))),
dict(id="ldaa_dir", mn="ldaa", mode="dir", hex="9640", cyc=3, pre=dict(ram={0x40: 0x9a}), post=dict(a=154, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c='keep'))),
dict(id="staa_dir", mn="staa", mode="dir", hex="9740", cyc=3, pre=dict(a=51), post=dict(a=51, ram={0x40: 0x33}, flags=dict(h='keep', i='keep', n=0, z=0, v=0, c='keep'))),
dict(id="adda_dir", mn="adda", mode="dir", hex="9B40", cyc=3, pre=dict(a=8, h=0, i=1, ram={0x40: 0x08}), post=dict(a=16, flags=dict(h=1, i='keep', n=0, z=0, v=0, c=0))),
dict(id="suba_ix", mn="suba", mode="ix", hex="A010", cyc=4, pre=dict(a=5, x=48, ram={0x40: 0x10}), post=dict(a=245, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c=1))),
dict(id="cmpa_ix", mn="cmpa", mode="ix", hex="A110", cyc=4, pre=dict(a=16, x=48, ram={0x40: 0x10}), post=dict(a=16, flags=dict(h='keep', i='keep', n=0, z=1, v=0, c=0))),
dict(id="cmpa_ext", mn="cmpa", mode="ext", hex="B11040", cyc=4, pre=dict(a=63, ram={0x1040: 0x40}), post=dict(a=63, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c=1))),
dict(id="jsr_ext", mn="jsr", mode="ext", hex="BD1234", cyc=6, pre=dict(), post=dict(sp=253, pc=4660, ram={0xfe: 0x80, 0xff: 0x03}, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="ldab_imm", mn="ldab", mode="imm", hex="C600", cyc=2, pre=dict(), post=dict(b=0, flags=dict(h='keep', i='keep', n=0, z=1, v=0, c='keep'))),
dict(id="ldx_imm", mn="ldx", mode="imm", hex="CE8000", cyc=3, pre=dict(), post=dict(x=32768, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c='keep'))),
dict(id="ldab_dir", mn="ldab", mode="dir", hex="D640", cyc=3, pre=dict(ram={0x40: 0x9a}), post=dict(b=154, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c='keep'))),
dict(id="orab_dir", mn="orab", mode="dir", hex="DA40", cyc=3, pre=dict(b=15, ram={0x40: 0xf0}), post=dict(b=255, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c='keep'))),
dict(id="ldab_ix", mn="ldab", mode="ix", hex="E610", cyc=4, pre=dict(x=48, ram={0x40: 0x9a}), post=dict(b=154, flags=dict(h='keep', i='keep', n=1, z=0, v=0, c='keep'))),
dict(id="addb_ix", mn="addb", mode="ix", hex="EB10", cyc=4, pre=dict(b=15, h=0, i=1, x=48, ram={0x40: 0x02}), post=dict(b=17, flags=dict(h=1, i='keep', n=0, z=0, v=0, c=0))),
dict(id="cmpb_ext", mn="cmpb", mode="ext", hex="F11040", cyc=4, pre=dict(b=32, ram={0x1040: 0x10}), post=dict(b=32, flags=dict(h='keep', i='keep', n=0, z=0, v=0, c=0))),
dict(id="brset_dir_taken", mn="brset", mode="dir", hex="12408002", cyc=6, pre=dict(ram={0x40: 0x80}), post=dict(pc=32774, ram={0x40: 0x80}, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="brset_dir_nt", mn="brset", mode="dir", hex="12400102", cyc=6, pre=dict(ram={0x40: 0x80}), post=dict(pc=32772, ram={0x40: 0x80}, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="brclr_dir_taken", mn="brclr", mode="dir", hex="13400102", cyc=6, pre=dict(ram={0x40: 0x80}), post=dict(pc=32774, ram={0x40: 0x80}, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
dict(id="brclr_dir_nt", mn="brclr", mode="dir", hex="13408002", cyc=6, pre=dict(ram={0x40: 0x80}), post=dict(pc=32772, ram={0x40: 0x80}, flags=dict(h='keep', i='keep', n='keep', z='keep', v='keep', c='keep'))),
]

CODE = 0x8000


def _run(case):
    rom = bytearray(0x8000)
    code = bytes.fromhex(case["hex"])
    rom[:len(code)] = code
    cpu = CPU(rom)
    pre = case["pre"]
    for k in "abxy":
        setattr(cpu, k, pre.get(k, getattr(cpu, k)))
    cpu.sp = pre.get("sp", cpu.sp)
    for f in "hinzvc":
        setattr(cpu, f, pre.get(f, 1))            # sentinels: untouched flags stay 1
    for a, v in pre.get("ram", {}).items():
        cpu.m[a] = v
    cpu.pc = CODE
    cpu.step()
    return cpu


def _check(case):
    cpu = _run(case)
    post = case["post"]
    for k in ("a", "b", "x", "y", "sp"):
        if k in post:
            assert getattr(cpu, k) == post[k], \
                f"{case['id']}: {k} = {getattr(cpu, k):#06x}, expected {post[k]:#06x}"
    want_pc = post.get("pc", CODE + len(bytes.fromhex(case["hex"])))
    assert cpu.pc == want_pc, f"{case['id']}: pc = {cpu.pc:#06x}, expected {want_pc:#06x}"
    for a, v in post.get("ram", {}).items():
        assert cpu.m[a] == v, f"{case['id']}: m[{a:#04x}] = {cpu.m[a]:#04x}, expected {v:#04x}"
    for f, want in post["flags"].items():
        got = getattr(cpu, f)
        base = case["pre"].get(f, 1)
        assert got == (base if want == "keep" else want), \
            f"{case['id']}: {f} = {got}, expected {want} (pre was {base})"
    assert cpu.cycles == case["cyc"], f"{case['id']}: cycles = {cpu.cycles}, expected {case['cyc']}"


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_opcode_result_flags_and_cycles(case):
    _check(case)


def test_case_encodings_match_the_decoder():
    """The hand-listed bytes are the encodings decode/assemble use for that mode."""
    for case in CASES:
        b = bytes.fromhex(case["hex"])
        key = b[:2] if b[0] in (0x18, 0x1A, 0xCD) else b[:1]
        assert TABLE[key] == (case["mn"], case["mode"], len(b)), case["id"]


@pytest.fixture(scope="module")
def executed():
    """Counts of every opcode byte executed while the verifier test's work runs."""
    from tsmec.cal.parser import CalFile
    from tsmec.emu import hc11mini
    from tsmec.emu.firmware import Firmware, spark_check

    counter = Counter()
    orig = hc11mini.CPU.step

    def traced(self):
        b0 = self.m[self.pc]
        if b0 == 0x18:
            counter[bytes((b0, self.m[(self.pc + 1) & 0xFFFF]))] += 1
        else:
            counter[bytes((b0,))] += 1
        return orig(self)

    hc11mini.CPU.step = traced
    try:
        cal = CalFile.load(CAL)
        fw = Firmware(ASM, cal)
        for full in (True, False):                     # the verifier's calls, exactly
            assert spark_check(fw, cal, full, rpm_step=1000, map_step=4).mismatches == []
        fw.run("SparkAdvance_TempAboveTMPSWP", {"EngineRpm_HB": 125, "MapValue": 116,
                                                "BitFlags_4f": 0x81}, ["CalculatedSparkAdvance"])
    finally:
        hc11mini.CPU.step = orig
    return counter


@needs_asm
def test_used_set_is_exactly_the_documented_one(executed):
    """The mechanical enumeration matches the set this file tests -- nobody hand-typed it."""
    assert {k.hex(" "): n for k, n in executed.items()} == USED_COUNTS


@needs_asm
def test_gap_list_is_empty(executed):
    """Every opcode the firmware runs has a case here, and every case's opcode is
    implemented -- a missing one raises NotImplementedError inside _check."""
    tested = {bytes.fromhex(c["hex"])[:2] if bytes.fromhex(c["hex"])[0] == 0x18
              else bytes.fromhex(c["hex"])[:1] for c in CASES}
    assert set(executed) - tested == set()


def test_cycle_reference_is_live(monkeypatch):
    """A deliberately wrong cycle count in the reference table makes the check fail."""
    for case in CASES:
        if case["mn"] == "ldaa" and case["mode"] == "dir":
            wrong = dict(case, cyc=case["cyc"] + 1)
            with pytest.raises(AssertionError, match="cycles"):
                _check(wrong)
            return
    pytest.fail("ldaa dir case missing")


def test_interpreter_cycle_table_is_live(monkeypatch):
    """And so is the interpreter side: mutate CPU.CYCLES and the same assert fires."""
    key = next((k for k in CPU.CYCLES if k == ("x", 0x96)), None)
    assert key is not None, "ldaa dir must be in CPU.CYCLES"
    monkeypatch.setitem(CPU.CYCLES, key, CPU.CYCLES[key] + 3)
    for case in CASES:
        if case["mn"] == "ldaa" and case["mode"] == "dir":
            with pytest.raises(AssertionError, match="cycles"):
                _check(case)
            return
    pytest.fail("ldaa dir case missing")
