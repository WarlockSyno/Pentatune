"""Output router (module system step 2): the patched firmware runs the output update on the
68HC11 interpreter next to the stock one. With routing off, and with routing on but the identity
OUTMAP, every port and RAM write must match stock; a remapped OUTMAP must move the pins the way
`router.route_byte` says, without the driver check logging a fault."""
import random

import pytest

from tsmec.build import asm6811, router
from tsmec.emu.hc11mini import CPU

from conftest import FIX
ASM = FIX / "T-SMEC_v19.asm"
CAL = FIX / "car_3bar.mpt"
pytestmark = pytest.mark.skipif(not ASM.exists(), reason="firmware ASM not present")

PORT_A, CR_A, PORT_B, CR_B = 0x4000, 0x4001, 0x4002, 0x4003
STACK = 0xDA                      # RAM from here up is the stack; return addresses differ


class PiaCPU(CPU):
    """CPU with a PIA model: control register bit 2 picks the data register or the DDR at the
    port address, and reading the data register returns the pins (the driver outputs what was
    written, so the read-back check sees no fault)."""

    def __init__(self, rom):
        super().__init__(rom)
        self.pia = {PORT_A: [0, 0], PORT_B: [0, 0]}          # [data, ddr]
        self.m[CR_A] = self.m[CR_B] = 0x04
        for port in (PORT_A, PORT_B):
            self.io_read[port] = lambda p=port: self.pia[p][0 if self.m[p + 1] & 4 else 1]

    def wr(self, a, v):
        a &= 0xFFFF
        if a in self.pia:
            self.writes.append((a + (0 if self.m[a + 1] & 4 else 0x100), v & 0xFF))  # DDR as 0x41xx
            self.pia[a][0 if self.m[a + 1] & 4 else 1] = v & 0xFF
            return
        super().wr(a, v)


def _build(tmp_path, text):
    p = tmp_path / "T-SMEC_v19.asm"
    p.write_text(text, encoding="latin-1")
    return asm6811.assemble(p, CAL)


@pytest.fixture(scope="module")
def images(tmp_path_factory):
    d = tmp_path_factory.mktemp("router")
    stock = asm6811.assemble(ASM, CAL)
    patched = _build(d, router.router_patch(ASM.read_text(encoding="latin-1")))
    return stock, patched


def _with_outmap(res, outmap: bytes) -> bytearray:
    img = bytearray(res.image)
    img[router.OUTMAP - 0x8000:router.OUTMAP - 0x8000 + len(outmap)] = outmap
    return img


def _run(image, symbols, ram: bytes, port_b_pins: int = 0):
    cpu = PiaCPU(image)
    cpu.m[:STACK] = ram[:STACK]
    cpu.pia[PORT_B][0] = port_b_pins
    cpu.steps = cpu.call(symbols["DRB_UpdatePIA1AndCheckOuputs_MM"], 20_000)
    writes = [(a, v) for a, v in cpu.writes if not STACK <= a < 0x100]
    return writes, bytes(cpu.m[:STACK]), cpu


def _states(n, seed=19):
    rnd = random.Random(seed)
    for _ in range(n):
        yield bytes(rnd.randrange(256) for _ in range(STACK)), rnd.randrange(256)


def test_patch_adds_code_only_in_free_rom(images):
    stock, patched = images
    s = patched.symbols
    end = max(a for a in stock.used if 0x9000 <= a < 0xFE00)
    assert end < s["OutputRouterA"] and max(a for a in patched.used if a < 0xFE00) < 0xFEA0
    assert s["OUTMAP_Segment"] == router.OUTMAP
    assert not any(router.OUTMAP <= a < router.OUTMAP + 17 for a in stock.used)
    off = router.OUTMAP - 0x8000
    assert patched.image[off:off + 17] == router.identity()


@pytest.mark.parametrize("flags", [0x00, 0x03], ids=["routing off", "identity routing"])
def test_identity_matches_stock_writes(images, flags):
    stock, patched = images
    img = _with_outmap(patched, bytes([flags]) + router.identity()[1:])
    if flags:                          # moves that put each pin back on its own function
        img = _with_outmap(patched, router.outmap({7: 7, 4: 4, 1: 1}, {7: 15, 5: 13}))
    for ram, pins in _states(300):
        a = _run(stock.image, stock.symbols, ram, pins)
        b = _run(img, patched.symbols, ram, pins)
        assert a[0] == b[0] and a[1] == b[1]


def test_routing_costs_little_time(images):
    """Instruction counts (the interpreter has no cycle table; these average ~4 cycles)."""
    stock, patched = images
    ram, pins = next(_states(1))
    base = _run(stock.image, stock.symbols, ram, pins)[2].steps
    off = _run(patched.image, patched.symbols, ram, pins)[2].steps
    on = _run(_with_outmap(patched, b"\x03" + router.identity()[1:]), patched.symbols, ram, pins)[2].steps
    moved = _run(_with_outmap(patched, _remap()), patched.symbols, ram, pins)[2].steps
    assert off - base <= 3 * 5 + 2, (base, off)  # per hook jsr, ldaa, bita, bne, ldaa, rts; psha+pulb
    assert on - base <= 3 * 20, (base, on)       # three routed bytes, no moves
    assert moved - base <= 3 * 20 + 7 * 40, (base, moved)   # 3 moves on A, 2 on B (routed twice)


def _remap():
    return router.outmap({7: 4,                        # port A pin 7 (cruise vent) <- fan relay
                          0: router.OFF,               # port A pin 0 (cruise vacuum) always off
                          1: 1 | router.INVERT},       # purge pin, inverted
                         {7: 4,                        # port B pin 7 (EGR solenoid) <- fan relay
                          4: 8 + 5})                   # emissions lamp <- baro read flag


def test_remapped_pins_follow_the_model(images):
    stock, patched = images
    outmap = _remap()
    img = _with_outmap(patched, outmap)
    for ram, _ in _states(200, seed=7):
        writes, after, cpu = _run(img, patched.symbols, ram)
        buf_a, f2d = ram[0x2C], ram[0x2D]
        want_a = router.route_byte(outmap[1:9], buf_a, buf_a, f2d)
        assert writes[0] == (PORT_A, want_a)
        want_b = router.route_byte(outmap[9:17], f2d, buf_a, f2d) & 0xB0
        assert cpu.pia[PORT_B][0] & 0xB0 == want_b


def test_remap_raises_no_driver_fault(images):
    stock, patched = images
    img = _with_outmap(patched, _remap())
    rnd = random.Random(3)
    for _ in range(100):
        ram = bytearray(rnd.randrange(256) for _ in range(STACK))
        ram[0x2D] = rnd.choice((0x00, 0x80, 0x90, 0xB0))   # no stray flag bits in the check
        ram[0x55] &= ~0x40
        ram[0x2C] |= 0x10 if rnd.random() < 0.5 else 0
        base = _run(stock.image, stock.symbols, bytes(ram))
        got = _run(img, patched.symbols, bytes(ram))
        # same fault bookkeeping as stock: the moved pins read back what was written
        assert [w for w in got[0] if w[0] < STACK] == [w for w in base[0] if w[0] < STACK]


def test_patch_refuses_twice_and_bad_outmap():
    text = router.router_patch(ASM.read_text(encoding="latin-1"))
    with pytest.raises(router.PatchError):
        router.router_patch(text)
    with pytest.raises(router.PatchError):
        router.router_patch("nothing here")
    with pytest.raises(ValueError):
        router.segment(b"\x00" * 5)


def test_route_byte_model():
    m = router.identity()
    for v in (0, 0x5A, 0xFF):
        assert router.route_byte(m[1:9], v, v, 0) == v
        assert router.route_byte(m[9:17], v, 0, v) == v
    r = _remap()
    assert router.route_byte(r[1:9], 0x91, 0x91, 0) == 0x10 | 0x80 | 0x02
    assert router.route_byte(r[9:17], 0x20, 0x10, 0x20) == 0x80 | 0x20 | 0x10
    with pytest.raises(ValueError):
        router.outmap({p: 0 for p in range(5)})
