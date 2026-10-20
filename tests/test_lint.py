"""Shared-state lint: synthetic races assembled on the spot, plus the recorded baseline on the
car's firmware (skipped with the other fixture-backed tests when the ASM is not present)."""

import pytest

from tsmec.build import asm6811
from tsmec.emu import lint as L

from conftest import FIX
ASM = FIX / "T-SMEC_v19.asm"
CAL = FIX / "car_3bar.mpt"

HEAD = """\
    .area ROM (ABS)
    .org 0x9000
SharedWord == 0x0050
SharedByte == 0x0052
FlagByte   == 0x0054
OtherByte  == 0x0056
"""


def _run(tmp_path, body, irq_names=("irq",), include_protected=False):
    p = tmp_path / "t.asm"
    p.write_text(HEAD + body)
    res = asm6811.assemble(p)
    mem = bytearray(0x10000)
    mem[0x8000:] = res.image
    low = {k.lower(): v for k, v in res.symbols.items()}
    handlers = {n: low[n] for n in irq_names}
    return L.analyse(mem, res.symbols, main=low["main"], handlers=handlers, code_lo=0x9000,
                     include_protected=include_protected), low


def test_unsynchronised_16bit_read_is_reported_with_routine_and_address(tmp_path):
    r, sym = _run(tmp_path, """
main:
    ldd  SharedWord       ; the interrupt can update it half way through what follows
    jmp  main
irq:
    std  SharedWord
    rti
""")
    hits = [f for f in r.findings if f.var == "SharedWord"]
    assert len(hits) == 1
    f = hits[0]
    assert (f.routine, f.kind, f.critical_section) == ("main", "16-bit read", False)
    assert f.addr == sym["main"]          # the ldd is the first instruction of main
    assert all(f.context == "main" for f in r.findings)   # the handler's own store runs masked


def test_sei_cli_section_is_not_reported(tmp_path):
    body = """
main:
    sei
    ldd  SharedWord
    cli
    jmp  main
irq:
    std  SharedWord
    rti
"""
    r, _ = _run(tmp_path, body)
    assert r.findings == []
    prot, _ = _run(tmp_path, body, include_protected=True)
    seen = [f for f in prot.findings if f.var == "SharedWord"]
    assert len(seen) == 1 and seen[0].critical_section


def test_handler_reenabling_itself_exposes_it_but_honours_its_own_section(tmp_path):
    r, sym = _run(tmp_path, """
main:
    inc  SharedByte
    inc  FlagByte
    jmp  main
irq:
    cli                   ; the OC1 habit: the handler re-enables interrupts part way through
    inc  SharedByte       ; exposed from here on
    sei
    inc  FlagByte         ; its own critical section: protected again
    cli
    rti
tick:
    inc  SharedByte       ; a second interrupt: can preempt irq after its cli
    rti
""", irq_names=("irq", "tick"))
    where = {(f.var, f.context) for f in r.findings}
    assert ("SharedByte", "main") in where
    assert ("SharedByte", "irq") in where         # exposed by its own cli
    assert ("FlagByte", "main") in where
    assert ("FlagByte", "irq") not in where       # the handler's sei/cli section is honoured
    assert all(f.kind == "read-modify-write" for f in r.findings)


def test_store_to_a_shared_flag_byte_is_reported(tmp_path):
    r, sym = _run(tmp_path, """
main:
    clr  FlagByte
    jmp  main
irq:
    brset FlagByte, #0x01, irq
    bset  FlagByte, #0x02
    rti
""")
    hits = [f for f in r.findings if f.var == "FlagByte"]
    assert len(hits) == 1
    f = hits[0]
    assert (f.routine, f.kind, f.addr) == ("main", "flag store", sym["main"])


def test_rmw_on_a_shared_byte_from_interrupt_and_main_is_reported(tmp_path):
    r, sym = _run(tmp_path, """
main:
    inc  SharedByte
    jmp  main
irq:
    inc  SharedByte
    rti
""")
    hits = [f for f in r.findings if f.var == "SharedByte"]
    assert len(hits) == 1
    f = hits[0]
    assert (f.routine, f.kind, f.addr, f.critical_section) == ("main", "read-modify-write", sym["main"], False)


def test_multi_instruction_rmw_is_reported_at_the_load(tmp_path):
    r, sym = _run(tmp_path, """
main:
    ldaa SharedByte
    adda #1
    staa SharedByte      ; the window the interrupt can land in opened at the ldaa
    jmp  main
irq:
    inc  SharedByte
    rti
""")
    hits = [f for f in r.findings if f.var == "SharedByte"]
    assert len(hits) == 1
    assert (hits[0].routine, hits[0].kind) == ("main", "read-modify-write")
    assert hits[0].addr == sym["main"]


def test_plain_byte_stores_and_reads_are_recorded_but_not_reported(tmp_path):
    r, _ = _run(tmp_path, """
main:
    ldaa #0x01
    staa OtherByte       ; an atomic store of a value byte: not a finding
    jmp  main
irq:
    ldaa OtherByte
    rti
""")
    assert r.findings == []


def test_subroutine_called_from_both_contexts_is_checked_per_caller(tmp_path):
    r, sym = _run(tmp_path, """
main:
    jsr  Bumper
    jmp  main
irq:
    jsr  Bumper
    rti
Bumper:
    inc  SharedByte
    rts
""")
    hits = [f for f in r.findings if f.var == "SharedByte"]
    assert len(hits) == 1
    assert (hits[0].routine, hits[0].context) == ("Bumper", "main")
    assert hits[0].addr == sym["bumper"]


# ---------------------------------------------------------------- the real firmware

@pytest.fixture(scope="module")
def fw():
    if not ASM.exists():
        pytest.skip("firmware ASM not present")
    return L.lint_firmware(ASM, CAL)


def test_baseline_count_is_checked_in():
    b = L.load_baseline()
    assert b["count"] == len(b["findings"])
    assert b["count"] > 0
    assert all({"routine", "addr", "var", "kind", "context"} <= set(f) for f in b["findings"])


def test_no_new_shared_state_findings_on_the_current_firmware(fw):
    new, resolved = L.compare(fw)
    assert not new, ("new shared-state findings; review them, then re-record with "
                     "python -m tsmec.emu.lint --record:\n" +
                     "\n".join(f"  {f.routine} {f.addr:#06x} {f.var} {f.kind} ({f.context})"
                               for f in new))


def test_the_oc1_handler_exposes_itself_after_its_cli(fw):
    from tsmec.emu.decode import decode
    name = "Interrupt_TimerOutputCapture1"
    st = fw.states[name]
    assert st[fw.entries[name]] == L.MASKED          # masked on entry, like any interrupt
    pc = fw.entries[name]
    while fw.mem[pc] != 0x0E:                        # the cli at L1001, found in the decoded stream
        pc = decode(fw.mem, pc).end
    assert st[pc] == L.MASKED and st[pc + 1] == L.ENABLED
    for f in fw.findings:
        if f.context == name and f.routine == name:  # its own body: only after the cli
            assert f.addr > pc, f
    # its ldaa/inca/staa on Timer_AlternatorDutyCycle runs before the cli: protected, not a finding
    assert not [f for f in fw.findings if f.var == "Timer_AlternatorDutyCycle" and name in f.context]


def test_compare_and_lint_never_touch_the_baseline(fw, tmp_path):
    p = tmp_path / "b.json"
    L.record_baseline(fw, p)
    before = p.read_bytes()
    L.compare(fw, p)
    assert p.read_bytes() == before
    repo = L.load_baseline()
    assert repo["count"] > 0
