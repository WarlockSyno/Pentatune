"""Synthetic twins for the logger channel tests: a made-up channel table, no private
fixtures (see tests/conftest.py on the synth_twin mechanism)."""
import pytest

from tsmec.logger.channels import Channel, load_channels

# The FINADV tag as the ASM carries it, plus an ordinary channel that must stay
# exactly as its tag says (the override is per channel, not global).
FAKE_ASM = """\
EngineRpm_HB == 0x005D;MPScan;RPM;word;rpm;0;0.00;8000.00;1000.00;250.00;1.00;0.00;8192.00;gauge-a
FinalAdvanceActual == 0x00D0;MPScan;FINADV;byte;deg;0.0;-64.00;64.00;255.00;255.00;1.00;-64.00;64.00;gauge-d
"""


@pytest.fixture(scope="module")
def fake_channels(tmp_path_factory):
    asm = tmp_path_factory.mktemp("asm") / "fake.asm"
    asm.write_text(FAKE_ASM, encoding="latin-1")
    return {c.name: c for c in load_channels(asm, 3.0)}


def test_finadv_signed_decode_override(fake_channels):
    """FINADV decodes as signed byte x 0.5 deg, no offset (ticket 10).

    Twin of tests/test_channels.py::test_finadv_overrides_the_tag; values from the
    ASM trace: dwell code `ldaa #0xa6` with `0xa6 = 83deg` => 166 counts = 83 deg.
    """
    ch = fake_channels["FINADV"]
    assert ch.symbol == "FinalAdvanceActual" and ch.address == 0xD0
    assert ch.signed_scale == 0.5
    assert (ch.gauge_lo, ch.gauge_hi) == (-64.0, 64.0)
    for raw, deg in [(0, 0.0), (2, 1.0), (32, 16.0), (64, 32.0),
                     (127, 63.5), (128, -64.0), (255, -0.5)]:
        assert ch.to_eng(raw) == deg, raw


def test_override_leaves_other_channels_alone(fake_channels):
    ch = fake_channels["RPM"]
    assert ch.signed_scale is None
    assert ch.to_eng(0) == 0.0 and ch.to_eng(0xFFFF) == 8192.0


def test_signed_decode_directly():
    """The decode also works for a channel built by hand (word channels included)."""
    b = Channel("X", "Sym_X", 0x40, "deg", -64, 64, 1, signed_scale=0.5)
    assert b.to_eng(128) == -64.0 and b.to_eng(127) == 63.5
    w = Channel("W", "Sym_W", 0x40, "u", 0, 655.35, 2, signed_scale=0.01)
    assert w.to_eng(0xFFFE) == -0.02 and w.to_eng(0x7FFF) == 327.67
