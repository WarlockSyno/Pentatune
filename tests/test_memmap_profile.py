"""Ticket 03 (ECU-agnostic Phase 0): the memory-map constants belong to the profile.

Three things are pinned here:

* no module under `src/tsmec/` outside `tsmec/platform.py` spells `0x8000`, `0xFF50` or
  `0x8F00` as a code literal any more — token-level, so a comment or a docstring quoting
  the address stays fine and a differently-spelled number (`32768`, a scale, not an
  address) is not misflagged;
* the profile still carries the data the consumers read (deleting the windows would be a
  cheap way to silence the scan and a loud way to break the build);
* the address -> file-offset decision is exactly what `cal/binimage.py` always did, and
  the schema stays generation-neutral (a 32-bit part and a headered container need no
  special case).

The consumers' values are pinned to the profile from the other side in
tests/test_platform.py; nothing here needs the private fixtures.
"""
import io
import tokenize
from pathlib import Path

import pytest

from tsmec import platform as P
from tsmec.build import checksum, golden, router
from tsmec.cal import binimage

SRC_PKG = Path(P.__file__).parent
PROFILE_MODULE = Path(P.__file__).name
BANNED = {"0x8000", "0xff50", "0x8f00"}   # the three constants ticket 03 moved into the profile


def _banned_number_tokens() -> list[str]:
    """NUMBER tokens spelled as one of the banned hex literals, outside the profile module.
    Token-level, not AST: a `0x8000` written inside a string is documentation, a `32768`
    written in decimal is somebody else's constant, and only real code literals moved."""
    offenders = []
    for path in sorted(SRC_PKG.rglob("*.py")):
        if path.name == PROFILE_MODULE:
            continue
        for tok in tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline):
            if tok.type == tokenize.NUMBER and tok.string.lower() in BANNED:
                offenders.append(f"src/tsmec/{path.relative_to(SRC_PKG)}:{tok.start[0]}: {tok.string}")
    return offenders


def test_no_module_outside_the_profile_spells_the_moved_constants():
    offenders = _banned_number_tokens()
    assert not offenders, (
        "bare memory-map constants are back; resolve them from the tsmec-v19 profile "
        f"(the rom/eeprom/outmap windows, the image layouts, the checksum model): {offenders}")


def test_the_profile_still_carries_the_data_the_consumers_read():
    v19 = P.TSMEC_V19
    rom = v19.need_window("rom")
    assert (rom.start, rom.end) == (0x8000, 0x10000)
    assert v19.need_window("eeprom").start == 0xB600
    assert v19.need_window("outmap").start == 0x8F00
    model = v19.checksums[0]
    assert model.fixers[0].address == 0xFF50 and model.fixers[1].address == 0x800C
    names = [lay.name for lay in v19.image_layouts]
    assert names == ["32k-bin", "64k-dump"]


def test_binimage_picks_the_file_layout_by_size_exactly_as_before():
    """`_offset` used to be `0x8000 if len >= 0x10000 else 0` — the file offset of the ROM
    base. The profile layouts must reproduce that on every size class, including files too
    short to be any layout (they read as the smallest layout and fail later with a real
    message)."""
    rom_start = P.TSMEC_V19.need_window("rom").start
    for n in (0x10, 0x1000, 0x7FFF, 0x8000, 0x8001, 0xFFFF, 0x10000, 0x10001, 0x20000):
        assert binimage._offset(b"\x00" * n) == (0x8000 if n >= 0x10000 else 0), n
    # and the mapping itself is layout arithmetic: offset = address - base
    lay = P.TSMEC_V19.layout_for_size(0x8000)
    assert lay.name == "32k-bin" and lay.offset(rom_start) == 0
    dump = P.TSMEC_V19.layout_for_size(0x10000)
    assert dump.name == "64k-dump" and dump.offset(rom_start) == 0x8000


def test_a_platform_without_layouts_or_windows_is_refused_loudly():
    empty = P.Platform(
        id="bare", label="bare", isa=P.Isa(P.IsaFamily.M68HC11, 16, 16, P.Endianness.BIG),
        scale_fixes=P.ScaleFixSet("bare", "test", lambda: ((), ())),
        rules=P.RuleVocabulary("bare", "test", lambda: ()),
        transport=P.TransportCapabilities((), False, False, False, False))
    with pytest.raises(KeyError):
        empty.need_window("rom")
    with pytest.raises(KeyError):
        empty.layout_for_size(0x8000)


def test_the_sign_bit_is_the_word_widths_top_bit_not_a_16_bit_constant():
    assert P.TSMEC_V19.isa.sign_bit == 0x8000                     # what the HC11 flags used to spell
    wide = P.Isa(P.IsaFamily.POWERPC, 32, 32, P.Endianness.BIG)   # the same fact on a 32-bit part
    assert wide.sign_bit == 0x80000000


def test_a_headered_container_is_one_more_layout_not_a_new_type():
    """The generation-neutral claim, executable: a definition pack whose file offset 0 is a
    header describes itself the same way, and its ROM is still reachable by subtraction."""
    pcm = P.MemoryWindow("flash", "pcm", 0x10000, 0x100000, P.MemoryUsage.FLASH)
    headered = P.ImageLayout("ngc3-pack", "pcm", base=0x10000, size=0x100000,
                             note="offset 0 is the container header, then the payload")
    plat = P.Platform(
        id="pack-shape", label="pack shape review",
        isa=P.Isa(P.IsaFamily.POWERPC, 32, 32, P.Endianness.BIG, cell_bytes=(1, 2, 4)),
        scale_fixes=P.ScaleFixSet("none", "test", lambda: ((), ())),
        rules=P.RuleVocabulary("none", "test", lambda: ()),
        transport=P.TransportCapabilities((), True, False, True, False),
        memory=(pcm,), image_layouts=(headered,))
    assert headered.offset(pcm.start) == 0
    assert plat.layout_for_size(0x50000) is headered
    with pytest.raises(ValueError):
        P.ImageLayout("", "pcm", 0, 16)          # unnameable
    with pytest.raises(ValueError):
        P.ImageLayout("bad", "pcm", 0, 0)        # a zero-byte file is not a layout


def test_two_layouts_with_one_name_are_refused():
    pcm = P.MemoryWindow("flash", "pcm", 0x10000, 0x100000, P.MemoryUsage.FLASH)
    a = P.ImageLayout("pack", "pcm", 0x10000, 0x100000)
    b = P.ImageLayout("pack", "pcm", 0x20000, 0xF0000)
    with pytest.raises(ValueError, match="share a name"):
        P.Platform(id="dupe-lay", label="dupe", isa=P.Isa(P.IsaFamily.POWERPC, 32, 32, P.Endianness.BIG),
                   scale_fixes=P.ScaleFixSet("d", "invented", lambda: ((), ())),
                   rules=P.RuleVocabulary("d", "invented", lambda: ()),
                   transport=P.TransportCapabilities((), False, False, False, False),
                   memory=(pcm,), image_layouts=(a, b))


def test_the_module_constants_the_devices_import_are_the_profile_s():
    """onerom.py takes ROM_BASE/ROM_SIZE from ostrich.py, hw/imagesync.py and bench/replay.py
    take checksum's — one resolution, many readers."""
    from tsmec import ostrich
    from tsmec.onerom import ROM_BASE as ONEROM_BASE, ROM_SIZE as ONEROM_SIZE
    assert (ONEROM_BASE, ONEROM_SIZE) == (ostrich.ROM_BASE, ostrich.ROM_SIZE)
    assert ostrich.ROM_SIZE == checksum.ROM_SIZE == golden.ROM_SIZE
    assert router.OUTMAP == P.TSMEC_V19.need_window("outmap").start
