"""The S-record reader the asxxxx build path runs smec.s19 through.

Malformed records must raise, not silently produce a short image: a firmware
build reads this and trusts the bytes.
"""
import pytest

from tsmec.build.s19 import s19_addresses, s19_to_image


def _s1(addr: int, data: bytes) -> str:
    """One valid S1 record: count, 16-bit address, data, one's-complement checksum."""
    n = len(data) + 3
    body = bytes([n, addr >> 8, addr & 0xFF, *data])
    return f"S1{body.hex().upper()}{(0xFF - (sum(body) & 0xFF)) & 0xFF:02X}"


def _write(tmp_path, lines) -> str:
    p = tmp_path / "smec.s19"
    p.write_text("\n".join(lines) + "\n")
    return str(p)


def _pattern(addr: int, n: int) -> bytes:
    return bytes((a * 7 + (a >> 4)) & 0xFF for a in range(addr, addr + n))


def test_round_trip_rebuilds_the_image_the_pipeline_expects(tmp_path):
    base, size = 0x8000, 0x8000
    image = bytearray(_pattern(base, size))
    lines = ["S00F000066696C652E7331393815"]          # aslink's header record
    for a in range(base, base + size, 16):
        chunk = bytes(image[a - base:a - base + 16])
        lines.append(_s1(a, chunk))
    lines.append("S9030000FC")                        # trailer
    path = _write(tmp_path, lines)
    assert s19_to_image(path) == bytes(image)
    assert s19_addresses(path) == set(range(base, base + size))


def test_hole_stays_blank_and_is_absent_from_addresses(tmp_path):
    data = _pattern(0x8000, 64)
    hole = [0x8010, 0x8011, 0x8012]
    kept = bytes(b for i, b in enumerate(data) if 0x8000 + i not in hole)
    lines = [_s1(0x8000, kept[:0x10]), _s1(0x8013, kept[0x10:])]
    path = _write(tmp_path, lines)
    img = s19_to_image(path, base=0x8000, size=0x100)
    assert img[0x10:0x13] == b"\xff\xff\xff"          # the hole is not covered by earlier data
    assert s19_addresses(path) == set(range(0x8000, 0x8040)) - set(hole)


def test_truncated_record_raises(tmp_path):
    good = _s1(0x8000, _pattern(0x8000, 16))
    for cut in (1, 2, 3, 5):                          # any odd cut also breaks the hex pairing
        with pytest.raises(ValueError):
            _write(tmp_path, [good[:-cut]])
            s19_to_image(tmp_path / "smec.s19")


def test_record_count_disagreeing_with_line_length_raises(tmp_path):
    # same characters, declared byte count one too big: the old reader took a
    # shorter data slice and wrote a silently short record.
    line = _s1(0x8000, _pattern(0x8000, 4))
    bumped = "S1" + f"{len(_pattern(0x8000, 4)) + 4:02X}" + line[4:]
    path = _write(tmp_path, [bumped])
    with pytest.raises(ValueError, match="count"):
        s19_to_image(path)
    with pytest.raises(ValueError, match="count"):
        s19_addresses(path)


def test_bad_checksum_raises(tmp_path):
    line = _s1(0x8000, _pattern(0x8000, 8))
    bad = line[:-2] + f"{(int(line[-2:], 16) + 1) & 0xFF:02X}"
    path = _write(tmp_path, [bad])
    with pytest.raises(ValueError, match="checksum"):
        s19_to_image(path)
    with pytest.raises(ValueError, match="checksum"):
        s19_addresses(path)


def test_non_hex_record_raises(tmp_path):
    path = _write(tmp_path, ["S1GG0080AABBCCDD"])
    with pytest.raises(ValueError):
        s19_to_image(path)


def test_record_wrapping_past_ffff_raises(tmp_path):
    path = _write(tmp_path, [_s1(0xFFF0, _pattern(0xFFF0, 32))])   # last byte would be 0x1000F
    with pytest.raises(ValueError, match="past"):
        s19_to_image(path)
    # ending exactly on 0xFFFF is fine
    path2 = _write(tmp_path, [_s1(0xFFF0, _pattern(0xFFF0, 16))])
    img = s19_to_image(path2, base=0x8000, size=0x8000)
    assert img[-1] == (0xFFFF * 7 + (0xFFFF >> 4)) & 0xFF


def test_record_outside_the_image_is_listed_but_not_written(tmp_path):
    path = _write(tmp_path, [_s1(0x4000, _pattern(0x4000, 8)), _s1(0x8000, _pattern(0x8000, 8))])
    img = s19_to_image(path, base=0x8000, size=0x8000)
    assert img[:8] == _pattern(0x8000, 8)
    assert s19_addresses(path) == set(range(0x4000, 0x4008)) | set(range(0x8000, 0x8008))


def test_overlapping_conflict_raises_identical_is_fine(tmp_path):
    d = _pattern(0x8000, 8)
    other = bytearray(d)
    other[3] ^= 0xFF
    path = _write(tmp_path, [_s1(0x8000, d), _s1(0x8002, bytes(other))])
    with pytest.raises(ValueError, match="overlapping"):
        s19_to_image(path)
    path2 = _write(tmp_path, [_s1(0x8000, d), _s1(0x8002, d[2:])])
    assert s19_to_image(path2, base=0x8000, size=0x100)[:8] == d


def test_empty_file_is_a_blank_image(tmp_path):
    path = _write(tmp_path, [])
    assert s19_to_image(path) == b"\xff" * 0x8000
    assert s19_addresses(path) == set()


def test_real_srecord_checksum_from_the_wikipedia_example(tmp_path):
    """S1130000285F245F2212226A000424290008237C2A: a genuine, independently

    published S-record (Motorola S-record Wikipedia article), not derived from
    this project's own `_s1()` helper. Verified by hand: count(0x13) + addr-hi(0x00)
    + addr-lo(0x00) + the 16 data bytes sum to 0x2D5; masked to 0xD5, and
    0xFF - 0xD5 == 0x2A, the record's own checksum byte -- the one's-complement
    convention this fix restores.
    """
    line = "S1130000285F245F2212226A000424290008237C2A"
    path = _write(tmp_path, [line])
    img = s19_to_image(path, base=0x0000, size=0x8000)
    assert img[:16] == bytes.fromhex("285F245F2212226A000424290008237C")
    assert s19_addresses(path) == set(range(0x0000, 0x0010))


def test_real_srecord_with_one_flipped_data_byte_is_rejected(tmp_path):
    """Same record as above, but with its first data byte flipped (0x28 -> 0x29)

    and the original checksum byte left untouched: a genuinely corrupted record
    must still be caught by the fixed (one's-complement) check, proving the fix
    didn't just invert the check into "accept everything".
    """
    good = "S1130000285F245F2212226A000424290008237C2A"
    corrupted = good.replace("285F", "295F", 1)
    assert corrupted != good
    path = _write(tmp_path, [corrupted])
    with pytest.raises(ValueError, match="checksum"):
        s19_to_image(path)
