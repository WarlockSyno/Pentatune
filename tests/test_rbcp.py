"""RBCP single-cable logging: the ECU patch runs on the 68HC11 interpreter against a model of a
One ROM that watches every ROM read (data and instruction fetches), as the real board watches the
address bus. The model follows RBCP spec 0.1.3; the real board's timing is not modelled."""

import pytest

from tsmec.build import asm6811
from tsmec.emu.hc11mini import CPU
from tsmec.logger import rbcp
from tsmec.logger.channels import load_channels, pick

from conftest import FIX
ASM = FIX / "T-SMEC_v19.asm"
pytestmark = pytest.mark.skipif(not ASM.exists(), reason="firmware ASM not present")

ARGS = {(0x00, 0x00): 0, (0x00, 0x01): 9, (0x04, 0x02): 6, (0xAA, 0xAA): 0}

# 68HC11 cycles for the opcodes the per-loop sender uses (M68HC11 reference manual)
CYCLES = {0xF6: 4, 0xD6: 3, 0xC6: 2, 0xC1: 2, 0xC4: 2, 0xF1: 4, 0xE1: 4, 0x37: 3, 0x33: 4, 0xBD: 6,
          0xCE: 3, 0x3A: 3, 0x1B: 2, 0x39: 5, 0x26: 3, 0x27: 3, 0x24: 3, 0x09: 3, 0x0D: 2, 0x0C: 2,
          0x4F: 2, 0x40: 2, 0x16: 2}


class OneRomModel:
    """RBCP device side: knock, RBCP_RESET, ENTER_CMD_RESP, PIPE_WRITE, NOP. A command's result
    shows `delay` bus reads after its last byte (progress pending and the token move at once)."""

    def __init__(self, delay: int = 4, accept: bool = True):
        self.mem = None
        self.delay, self.accept = delay, accept
        self.mode = "idle"            # idle (waiting for a knock), collect (command mode), cmdresp
        self.recent: list[int] = []
        self.cmd: list[int] = []
        self.page = None
        self.bch = None
        self.pipe = bytearray()
        self.commands: list[tuple[int, ...]] = []
        self._due: list = []

    def read(self, addr: int) -> None:
        if self._due:
            self._due[0] -= 1
            if self._due[0] <= 0:
                self._due[1]()
                self._due = []
        lo = addr & 0xFF
        if self.mode == "cmdresp":
            if (addr - 0x8000) >> 8 == self.page:
                self._byte(lo)
        elif self.mode == "collect":
            self._byte(lo)
        else:
            self.recent = (self.recent + [lo])[-len(rbcp.KNOCK):]
            if bytes(self.recent) == rbcp.KNOCK:
                self.mode, self.cmd, self.recent = "collect", [], []

    def _byte(self, b: int) -> None:
        self.cmd.append(b)
        if len(self.cmd) < 2:
            return
        need = ARGS.get(tuple(self.cmd[:2]), 0)
        if len(self.cmd) == 2 + need:
            c, self.cmd = tuple(self.cmd), []
            self.commands.append(c)
            self._run(c)

    def _header(self, ok: bool) -> None:
        m, b = self.mem, self.bch
        m[b + 4] = ~self.complete & 0xFF
        m[b + 2] = (m[b + 2] + 1) & 0xFF

        def finish():
            m[b + 5] = self.status_ok if ok else ~self.status_ok & 0xFF
            m[b + 6] = m[b + 7] = 0
            m[b + 4] = self.complete
        self._due = [self.delay, finish]

    def _run(self, c) -> None:
        g = c[:2]
        if g == (0xAA, 0xAA):
            self.mode = "idle"
            return
        if self.mode == "collect":
            self.mode = "idle"
            if g == (0x00, 0x01):
                a = c[2:]
                off = a[2] | a[3] << 8 | a[4] << 16
                if off % 4 or a[7] == 0xAA or a[8] == 0xAA:
                    return                   # silently discarded
                self.page, self.bch = a[0] | a[1] << 8, 0x8000 + off
                self.complete, self.status_ok = a[7], a[8]
                self.mode = "cmdresp"
                self.mem[self.bch:self.bch + 2] = bytes(g)
                self._header(True)
            return
        self.mem[self.bch:self.bch + 2] = bytes(g)
        if g == (0x04, 0x02):
            d, pipe, n = c[2:6], c[6], c[7]
            ok = self.accept and pipe == 0 and 1 <= n <= 4
            if ok:
                self.pipe += bytes(d[:n])
            self._header(ok)
        else:
            self._header(g == (0x00, 0x00))


class BusCPU(CPU):
    """The interpreter with every ROM read (operands and instruction fetches) shown to a device."""

    def __init__(self, rom, dev):
        super().__init__(rom)
        self.dev = dev
        if dev:
            dev.mem = self.m
        self.cyc = 0
        self.unknown = set()

    def rd(self, a):
        a &= 0xFFFF
        if a >= 0x8000 and self.dev:
            self.dev.read(a)
        return super().rd(a)

    def f8(self):
        if self.pc >= 0x8000 and self.dev:
            self.dev.read(self.pc)
        return super().f8()

    def step(self):
        op = self.m[self.pc]
        if op in CYCLES:
            self.cyc += CYCLES[op]
        else:
            self.unknown.add(op)
        super().step()


@pytest.fixture(scope="module")
def channels():
    return [c for c in pick(load_channels(ASM, 3.0)) if all(a < 0x100 for a in c.addresses)]


@pytest.fixture(scope="module")
def built(tmp_path_factory, channels):
    layout = rbcp.Layout(channels, every=2)
    d = tmp_path_factory.mktemp("rbcp")
    p = d / "T-SMEC_v19.asm"
    p.write_text(rbcp.firmware_patch(ASM.read_text(encoding="latin-1"), layout), encoding="latin-1")
    return layout, asm6811.assemble(p, FIX / "car_3bar.mpt")


def _setup(built, dev):
    layout, res = built
    cpu = BusCPU(res.image, dev)
    cpu.x = 0x2F
    cpu.call(res.symbols["RbcpSetup"], 500_000)
    return cpu


def test_patch_assembles_into_free_rom_only(built):
    layout, res = built
    base = asm6811.assemble(ASM, FIX / "car_3bar.mpt")
    changed = [0x8000 + i for i, (a, b) in enumerate(zip(base.image, res.image)) if a != b]
    patch = [a for a in changed if rbcp.CODE_ORG <= a < 0xFE00]          # (vectors move with the code)
    assert max(patch) < rbcp.BCH + rbcp.BCH_SIZE <= rbcp.PAGE
    assert all(base.image[a - 0x8000] == 0xFF for a in patch)          # was unused ROM
    assert res.image[rbcp.BCH - 0x8000:rbcp.BCH - 0x8000 + 16] == bytes(16)
    assert not any(rbcp.PAGE <= a < rbcp.PAGE + 0x100 for a in res.used)
    hooks = [a for a in changed if a < rbcp.CODE_ORG]                    # the three jsr hooks moved code
    assert hooks and res.symbols["RbcpLoop"] < rbcp.BCH


def test_patch_refuses_twice_and_other_firmware(channels):
    layout = rbcp.Layout(channels)
    text = rbcp.firmware_patch(ASM.read_text(encoding="latin-1"), layout)
    with pytest.raises(rbcp.PatchError):
        rbcp.firmware_patch(text, layout)
    with pytest.raises(rbcp.PatchError):
        rbcp.firmware_patch("L1605:\tclrb\n", layout)


def test_reset_puts_the_one_rom_in_command_response_mode(built):
    dev = OneRomModel()
    cpu = _setup(built, dev)
    assert dev.mode == "cmdresp"
    enter = [c for c in dev.commands if c[:2] == (0x00, 0x01)]
    assert enter == [(0x00, 0x01, 0x7D, 0x00, 0x00, 0x7C, 0x00, 16, 0, 0xBB, 0xCC)]
    assert cpu.m[rbcp.BCH + 4] == 0xBB and cpu.m[rbcp.BCH + 5] == 0xCC
    assert cpu.x == 0x2F                                     # the RAM clear's start is kept


def test_reset_recovers_a_one_rom_left_in_command_response_mode(built):
    dev = OneRomModel()
    cpu = _setup(built, dev)
    tok = cpu.m[rbcp.BCH + 2]
    dev.cmd = [0x04, 0x02, 0x10]                             # ECU reset halfway through a PIPE_WRITE
    layout, res = built
    cpu.x = 0x0E
    cpu.call(res.symbols["RbcpSetup"], 500_000)
    # the resets finish the broken PIPE_WRITE (count 0xAA: refused), exit, then ENTER again
    assert dev.mode == "cmdresp" and cpu.m[rbcp.BCH + 2] == (tok + 2) & 0xFF
    assert dev.commands[-1][:2] == (0x00, 0x01) and cpu.m[rbcp.BCH + 5] == 0xCC


def _loop(cpu, built, ram):
    layout, res = built
    for a, v in ram.items():
        cpu.m[a] = v
    cpu.cyc, cpu.unknown, start = 0, set(), len(cpu.dev.pipe) if cpu.dev else 0
    cpu.call(res.symbols["RbcpLoop"], 100_000)
    return bytes(cpu.dev.pipe[start:]) if cpu.dev else b""


def test_a_main_loop_sends_one_frame_the_pc_decodes(built):
    layout, res = built
    dev = OneRomModel()
    cpu = _setup(built, dev)
    ram = {a: (a * 37 + 11) & 0xFF for a in layout.addresses}
    ram[layout.seq_addr] = 0x10
    sent = _loop(cpu, built, ram)
    assert len(sent) == layout.frame_len and sum(sent) & 0xFF == 0
    frames = rbcp.FrameParser(layout).feed(b"One ROM log text\r\n" + sent)
    assert len(frames) == 1
    seq, vals = frames[0]
    assert seq == 0x10
    for c in layout.channels:
        raw = 0
        for a in c.addresses:
            raw = raw << 8 | ram[a]
        assert vals[c.name] == pytest.approx(c.to_eng(raw))
    assert not cpu.unknown
    assert cpu.cyc < 2400, cpu.cyc          # ~1.2 ms of the 10.75 ms loop at 2 MHz, every 2nd loop


def test_only_every_nth_loop_sends(built):
    dev = OneRomModel()
    cpu = _setup(built, dev)
    layout = built[0]
    assert _loop(cpu, built, {layout.seq_addr: 0x11}) == b""


def test_without_a_one_rom_the_loop_does_nothing(built):
    """Ostrich or plain EPROM: the back-channel stays zero, so no command-page reads at all."""
    cpu = _setup(built, None)
    layout, res = built
    seen = []
    cpu.dev = type("Spy", (), {"read": lambda self, a: seen.append(a)})()
    cpu.m[layout.seq_addr] = 0
    cpu.cyc = 0
    cpu.call(res.symbols["RbcpLoop"])
    assert not [a for a in seen if rbcp.PAGE <= a < rbcp.PAGE + 0x100]
    assert cpu.cyc < 30


def test_setup_without_a_one_rom_gives_up_quickly(built):
    cpu = BusCPU(built[1].image, None)
    steps = cpu.call(built[1].symbols["RbcpSetup"], 500_000)
    assert steps < 10_000                    # three 1.2 ms pauses and a ~4 ms poll, then on with the boot


def test_a_full_pipe_drops_the_frame_not_the_loop(built):
    dev = OneRomModel(accept=False)
    cpu = _setup(built, dev)
    layout = built[0]
    assert _loop(cpu, built, {layout.seq_addr: 0}) == b""
    assert sum(1 for c in dev.commands if c[:2] == (0x04, 0x02)) == 1


def test_checksum_adjust_takes_out_the_back_channel(built):
    layout, res = built
    cpu = BusCPU(res.image, None)
    cpu.m[rbcp.BCH:rbcp.BCH + 8] = bytes((4, 2, 0x37, 0, 0xBB, 0xCC, 0, 0))
    cpu.a, cpu.x = 0x42, 0x1234
    cpu.call(res.symbols["RbcpChkAdj"])
    assert cpu.a == (0x42 - (4 + 2 + 0x37 + 0xBB + 0xCC)) & 0xFF and cpu.x == 0x1234


def test_parser_resyncs_and_counts_drops(channels):
    layout = rbcp.Layout(channels, every=2)

    def frame(seq):
        body = bytes([0xA5, 0x5A, seq, layout.lid]) + bytes(range(len(layout.addresses)))
        return body + bytes([-sum(body) & 0xFF])
    p = rbcp.FrameParser(layout)
    data = frame(0) + b"\xa5\x5a junk" + frame(2) + frame(6)
    got = []
    for i in range(0, len(data), 5):                       # arrives in small pieces
        got += p.feed(data[i:i + 5])
    assert [s for s, _ in got] == [0, 2, 6]
    assert p.dropped == 1 and p.skipped >= 7


def test_layout_round_trips_and_rejects_far_ram(channels):
    layout = rbcp.Layout(channels, every=4)
    back = rbcp.Layout.from_json(layout.to_json())
    assert back.lid == layout.lid and [c.name for c in back.channels] == [c.name for c in channels]
    far = [c for c in load_channels(ASM) if any(a >= 0x100 for a in c.addresses)]
    if far:
        with pytest.raises(ValueError):
            rbcp.Layout(far[:1])
    with pytest.raises(ValueError):
        rbcp.Layout(channels, every=3)


def test_source_reads_frames_from_a_port(built):
    layout = built[0]
    body = bytes([0xA5, 0x5A, 4, layout.lid]) + bytes(len(layout.addresses))
    frame = body + bytes([-sum(body) & 0xFF])

    class Port:
        chunks = [b"", b"boot log\n" + frame[:7], frame[7:]]

        def read(self, n):
            return self.chunks.pop(0) if self.chunks else b""

        def close(self):
            pass
    src = rbcp.RbcpSource(Port(), layout)
    t, vals = next(src.samples())
    src.close()
    assert set(vals) == {c.name for c in layout.channels}


def test_cli_patch_writes_the_asm_and_its_layout(tmp_path):
    from tsmec.cli import main
    out = tmp_path / "rbcp.asm"
    assert main(["rbcp", "patch", str(ASM), str(out), "--channels", "RPM,MAP", "--every", "4"]) == 0
    layout = rbcp.Layout.load(tmp_path / "rbcp.rbcp.json")
    assert [c.name for c in layout.channels] == ["RPM", "MAP"] and layout.every == 4
    assert "jsr  RbcpLoop" in out.read_text(encoding="latin-1")
