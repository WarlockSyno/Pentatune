import pytest

from conftest import FIX

from tsmec.logger.channels import load_channels, pick
from tsmec.logger.protocol import CMD_EXIT, SimulatedEcu, SmecLink
from tsmec.logger.sources import SerialSource

ASM = FIX / "protect_ram.asm"


def test_link_reads_ram_through_the_handshake():
    ram = bytearray(range(256))
    ecu = SimulatedEcu(ram)
    link = SmecLink(ecu, settle=0)
    link.connect()
    assert ecu.fast and ecu.baudrate == 62500
    assert link.read(0x5D) == 0x5D
    link.close()
    assert not ecu.fast


def test_unreadable_addresses_are_refused():
    link = SmecLink(SimulatedEcu(), settle=0)
    link.connect()
    for a in (0xF2, CMD_EXIT):
        try:
            link.read(a)
        except ValueError:
            continue
        raise AssertionError(f"{a:#x} should be refused")


@pytest.mark.needs_fixtures("protect_ram.asm")
def test_channels_come_from_the_asm_tags():
    chans = {c.name: c for c in load_channels(ASM)}
    assert chans["RPM"].address == 0x5D and chans["RPM"].size == 2
    assert chans["COOL"].lo == -200 and chans["COOL"].hi == 260
    assert "PkMAP" in chans  # protect-build peak recorder


@pytest.mark.needs_fixtures("protect_ram.asm")
def test_serial_source_scales_values():
    ram = bytearray(256)
    ram[0x5D], ram[0x5E] = 0x60, 0x00          # RPM word
    ram[0x6A] = 0xDB                            # coolant
    ecu = SimulatedEcu(ram)
    src = SerialSource(ecu, pick(load_channels(ASM), ["RPM", "COOL"]))
    src.link.settle = 0
    t, vals = next(src.samples())
    assert round(vals["RPM"]) == 3072
    assert round(vals["COOL"]) == 195
