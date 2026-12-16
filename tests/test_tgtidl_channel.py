"""TgtIdl (target idle speed) stays loadable, at its documented width and range,
and stays OUT of the default log set (ticket 09).

Adding a channel to DEFAULT_NAMES costs real ECU bandwidth: a word channel is
read by SerialSource as a high byte, a low byte and the high byte again
(logger/protocol.py read_word), three serial requests per sample where a byte
channel costs one. The default set therefore only grows deliberately, so this
pins it: if TgtIdl is ever added, this test fails and the owner signs off on
the extra traffic.
"""
from tsmec.logger.channels import DEFAULT_NAMES, load_channels

from conftest import FIX, skip_without_fixtures

ASM = FIX / "T-SMEC_v19.asm"


def test_tgtidl_loads_as_a_word_channel_like_injpw():
    skip_without_fixtures("T-SMEC_v19.asm")
    chans = {c.name: c for c in load_channels(ASM, 3.0)}
    tgt = chans["TgtIdl"]
    assert chans["InjPW"].size == 2                   # same word pairing (HB + LB one address up)
    assert tgt.size == 2                              # TargetIdleSpeed_HB + the byte at 0x58
    assert tgt.addresses == [0x57, 0x58]
    assert tgt.raw_max == 0xFFFF                      # decoded over the full 16-bit range, like InjPW
    assert (tgt.lo, tgt.hi, tgt.unit) == (0.0, 8192.0, "rpm")
    assert tgt.to_eng(0xFFFF) == 8192.0 and tgt.to_eng(0) == 0.0


def test_default_names_are_unchanged_and_do_not_include_tgtidl():
    # The full list, not just the count: any change to the default log set is deliberate.
    assert DEFAULT_NAMES == ["RPM", "MAP", "TPSV", "COOL", "BATV", "VEHSPD", "AFRatio", "O2SensorValue",
                             "FINADV", "WGDC", "BSTT", "InjPW", "AISPOS", "RT1", "RT2", "RT3", "RT4", "TurbFlg",
                             "BARO", "PkMAP", "PkAFR", "PkRT", "PkLoop"]
    assert "TgtIdl" not in DEFAULT_NAMES
