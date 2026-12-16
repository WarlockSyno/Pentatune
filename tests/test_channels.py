"""FINADV (FinalAdvanceActual, RAM 0xD0) decodes as a signed byte, 0.5 deg a count
(ticket 10). The MPScan tag maps 0..255 to -64..64, which adds a bogus -64 deg
offset; the ASM trace disproves it (dwell code: `ldaa #0xa6` = 166 counts = 83 deg).
"""
import pytest

from tsmec.logger.channels import load_channels

from conftest import FIX

ASM = FIX / "T-SMEC_v19.asm"


@pytest.mark.needs_fixtures("T-SMEC_v19.asm")
@pytest.mark.synth_twin("test_synth_channels.py::test_finadv_signed_decode_override")
def test_finadv_overrides_the_tag_to_signed_half_degrees():
    ch = {c.name: c for c in load_channels(ASM, 3.0)}["FINADV"]
    assert ch.symbol == "FinalAdvanceActual" and ch.address == 0xD0
    assert ch.signed_scale == 0.5                        # the tag said -64..64 over 0..255
    assert (ch.gauge_lo, ch.gauge_hi) == (-64.0, 64.0)
    assert ch.to_eng(0) == 0.0                           # key-on engine-off (RAM zero-init)
    assert ch.to_eng(64) == 32.0                         # cold idle top of range
    assert ch.to_eng(2) == 1.0 and ch.to_eng(255) == -0.5
