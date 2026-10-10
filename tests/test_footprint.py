"""Feature footprint (step 1 of the module system): the decoder and the static analysis on the car's
firmware and tune."""

import pytest

from tsmec.build import asm6811
from tsmec.emu import footprint as F
from tsmec.emu.decode import decode

from conftest import FIX
ASM = FIX / "T-SMEC_v19.asm"
CAL = FIX / "car_3bar.mpt"
pytestmark = pytest.mark.skipif(not ASM.exists(), reason="firmware ASM not present")


ALIAS = {"cmpd": "cpd", "lsl": "asl", "lsla": "asla", "lslb": "aslb", "lsld": "asld", "bhs": "bcc", "blo": "bcs"}


@pytest.fixture(scope="module")
def fp():
    return F.analyse(ASM, CAL)


def test_decoder_agrees_with_the_assembler_on_every_instruction():
    res = asm6811.assemble(ASM, CAL)
    mem = bytearray(0x10000)
    mem[0x8000:] = res.image
    n = 0
    for addr, data, _w, src in res.listing:
        s = src.split(";")[0].strip()
        body = s.split(":", 1)[-1].strip() if ":" in s else s
        if not data or addr < 0x9000 or not body or body.startswith(".") or "=" in body:
            continue
        i = decode(mem, addr)
        assert i is not None and i.length == len(data), (hex(addr), src)
        mn = ALIAS.get(body.split()[0].lower(), body.split()[0].lower())
        assert i.mn == mn or ALIAS.get(i.mn, i.mn) == mn or i.mn.startswith(mn[:3]), (hex(addr), src)
        n += 1
    assert n > 6000


def test_every_instruction_is_reached_and_jump_tables_followed(fp):
    assert fp.unreached == 0 and fp.indirect == []
    names = [f.name for f in fp.features]
    assert names[0] == "Main loop (core)" and "ControlFan_MM" in names and "Reset / start-up" in names
    assert sum(f.kind == "main" for f in fp.features) >= 59


def test_output_bits_match_the_pia1_port_a_pins(fp):
    want = {"ControlFan_MM": 0x10, "ControlAirConditioning_MM": 0x08, "ControlPTU_MM": 0x04,
            "ControlPurgeSolenoid_MM": 0x02, "ControlCruiseServo0_MM": 0x81, "ControlAsdRelay_MM": 0x20}
    for name, bits in want.items():
        assert fp.by_name(name).outputs["PIA1_A_Buffer"] == bits, name


def test_cruise_removal_frees_its_ram_but_keeps_vehicle_speed(fp):
    code, ram, broken = fp.removal(["ControlCruiseServo0_MM", "ControlCruiseServo1_MM"])
    names = {fp.label(a) for a in ram}
    assert {"CruiseStatus", "CruiseSpeedSetpoint"} <= names and len(ram) == 10
    assert code > 1000
    assert any(fp.label(a) == "VehicleSpeed_HB" for a in broken)     # cruise code also feeds road speed


def test_t2_wastegate_part_frees_its_three_bytes(fp):
    t2 = fp.by_name("CalcWGDutyCycleT2")
    assert t2.kind == "part of CalcWGDutyCycle_MM"
    assert [fp.label(a) for a in fp.freed_ram(t2)] == ["Timer_BoostInErrorTimer", "PreviousBoostOverBaro",
                                                       "BoostDelta_Signed"]


def test_fault_vectors_fold_into_reset(fp):
    reset = fp.by_name("Reset / start-up")
    assert "Interrupt_COPFail" in reset.restarts and "Interrupt_BadOp" in reset.restarts
    assert "Interrupt_COPFail" not in [f.name for f in fp.features]


def test_unused_tables_are_split_honestly(fp):
    meta, sib, dead = fp.unused_split()
    assert "CHKFIX" in meta and "FANTMP2" in sib and "BAUDMD" in dead
    assert "WOTMAP" not in meta + sib + dead


def test_report_and_cli(tmp_path, fp):
    text = F.report(fp)
    assert "## Removal candidates" in text and "| Cruise control | " in text
    from tsmec.cli import main
    out = tmp_path / "fp.md"
    assert main(["footprint", str(ASM), str(CAL), "--out", str(out)]) == 0
    assert out.read_text().startswith("# T-SMEC v19 feature footprint")
