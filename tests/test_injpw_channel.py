"""InjPW (InjectorPulsewidth word at 0x5B/0x5C) decodes as raw * 0.004 ms.

The ASM stores output-compare timer ticks: TMSK2 = 0x02 sets the 68HC11 timer
prescaler to /8 at a 2 MHz E-clock, so one raw count is 4 us and the pulsewidth
in milliseconds is raw * 0.004 (0 to 262.14 ms over the 16-bit word). The
MPScan tag's raw * 0.75 "mSec" scale is wrong (ASM trace, issue 11: idle raw
532 = 2.128 ms; key-on prime raw 8000 = 32 ms).

Old logs hold values decoded with the old (wrong) scale; they are not migrated.
"""
import pytest

from tsmec.logger import channels as channels_mod
from tsmec.logger.channels import load_channels

from conftest import FIX, skip_without_fixtures

ASM = FIX / "T-SMEC_v19.asm"


def test_injpw_decodes_at_four_us_per_count():
    skip_without_fixtures("T-SMEC_v19.asm")
    ch = {c.name: c for c in load_channels(ASM, 3.0)}["InjPW"]
    assert ch.unit == "mSec"                        # label kept, now correct
    assert ch.size == 2 and ch.addresses == [0x5B, 0x5C]
    assert (ch.lo, ch.hi) == (0.0, 262.14)          # 65535 counts * 0.004 ms
    assert (ch.gauge_lo, ch.gauge_hi) == (0.0, 262.14)
    assert ch.to_eng(0) == 0.0
    assert ch.to_eng(532) == pytest.approx(2.128)   # idle
    assert ch.to_eng(8000) == pytest.approx(32.0)   # key-on prime (PRSHOT cold 32 * 250)
    assert ch.to_eng(65535) == pytest.approx(262.14)


def test_scale_override_table_is_applied_by_name(tmp_path, monkeypatch):
    # The override hook itself, on a made-up table and channel: no fixtures needed.
    monkeypatch.setitem(channels_mod.__dict__, "TAG_OVERRIDES",
                        {"FakeCh": {"lo": 1.0, "hi": 9.0, "gauge_lo": 1.0, "gauge_hi": 9.0}})
    asm = tmp_path / "fake.asm"
    asm.write_text(
        'FakeCh_HB  == 0x005B;MPScan;FakeCh;word;mSec;2;0.00;49,152.00;1.00;1.00;1.00;0.00;49,152.00;gauge-d\n'
        'Other_HB   == 0x005D;MPScan;Other;word;rpm;0;0.00;8,000.00;1,000.00;250.00;1.00;0.00;8,192.00;gauge-a\n',
        encoding="latin-1")
    chans = {c.name: c for c in load_channels(asm)}
    fake = chans["FakeCh"]
    assert (fake.lo, fake.hi) == (1.0, 9.0)         # tag's 0..49152 replaced
    assert (fake.gauge_lo, fake.gauge_hi) == (1.0, 9.0)
    assert fake.unit == "mSec"                      # override scales, never relabels
    other = chans["Other"]                          # unlisted channels keep the tag scale
    assert (other.lo, other.hi) == (0.0, 8192.0)
