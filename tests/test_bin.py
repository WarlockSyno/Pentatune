import pytest

from conftest import FIX

from tsmec.build import checksum, signatures


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_mp_tuner_bin_checksum_passes():
    assert checksum.is_valid((FIX / "car_3bar.bin").read_bytes())


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_fix_repairs_a_changed_image():
    img = bytearray((FIX / "car_3bar.bin").read_bytes())
    img[0x100] ^= 0x5A
    assert not checksum.is_valid(bytes(img))
    assert checksum.is_valid(checksum.fix(bytes(img), 0xF000))


@pytest.mark.needs_fixtures("car_3bar.bin")
def test_car_bin_has_b6_fix():
    states = {s.id: st for s, st in signatures.scan((FIX / "car_3bar.bin").read_bytes())}
    assert states["B6"] == "good"
