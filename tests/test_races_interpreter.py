"""The fallback interpreter in tsmec.emu.races, tested on its own.

`races._Interpreter` is the stub CPU that `_ensure_interpreter` installs only when
the tree's hc11mini.CPU lacks ticket 04's hooks. Commit 01cbc64 fixed the guard so the
real CPU is kept, which left the stub unreachable from the race demonstrations (and
dropped races.py below its coverage floor). These tests drive the stub directly on tiny
hand-assembled programs, plus the guard itself, so they need no private fixtures and no
clock: every program is a handful of bytes stepped a fixed number of times.
"""
import pytest

from tsmec.emu import hardware, races
from tsmec.emu.hc11mini import CPU

BASE = 0x8000


def make(cls, code, **regs):
    """A CPU of class `cls` with `code` at the start of ROM and pc pointing at it."""
    rom = bytearray(0x8000)
    rom[:len(code)] = bytes(code)
    cpu = cls(bytes(rom))
    cpu.pc = BASE
    for name, value in regs.items():
        setattr(cpu, name, value)
    return cpu


def flags(c):
    return (c.n, c.z, c.v, c.c, c.i, c.h)


# --------------------------------------------------------------- the flag byte helpers

def test_flag_byte_packs_hinzvc_with_s_and_x_forced_high():
    cpu = make(CPU, [])
    assert races._flag_byte(cpu) == 0xC0
    cpu.c, cpu.v, cpu.z, cpu.n, cpu.i, cpu.h = 1, 1, 1, 1, 1, 1
    assert races._flag_byte(cpu) == 0xFF
    cpu.c, cpu.v, cpu.z, cpu.n, cpu.i, cpu.h = 1, 0, 1, 0, 1, 0
    assert races._flag_byte(cpu) == 0xC0 | 0x10 | 0x04 | 0x01


def test_set_flags_is_the_inverse_and_drops_s_and_x():
    cpu = make(CPU, [])
    for byte in range(256):
        races._set_flags(cpu, byte)
        assert races._flag_byte(cpu) == (byte & 0x3F) | 0xC0


# --------------------------------------------------------------- the stub's own opcodes

def test_stub_ccr_matches_the_flag_byte():
    cpu = make(races._Interpreter, [], c=1, z=1)
    assert cpu.ccr() == 0xC0 | 0x04 | 0x01
    assert cpu.io_write == {}


def test_idiv_quotient_to_x_remainder_to_d():
    cpu = make(races._Interpreter, [0x02], a=0x03, b=0xE8, x=7)     # 1000 / 7
    cpu.step()
    assert cpu.x == 142 and cpu.d() == 6
    assert (cpu.c, cpu.v, cpu.z, cpu.n) == (0, 0, 0, 0)
    assert cpu.pc == BASE + 1
    assert cpu.cycles == 41


def test_idiv_by_zero_saturates_x_and_sets_carry():
    # V and N are deliberately not asserted: the stub sets V here while the real CPU
    # (and the HC11 manual) leave it clear; see test_stub_agrees_with_the_real_cpu.
    cpu = make(races._Interpreter, [0x02], a=0x00, b=0x10, x=0)
    cpu.step()
    assert cpu.x == 0xFFFF and cpu.c == 1
    assert cpu.d() == 0x0010                                         # D untouched


def test_fdiv_fraction_quotient_and_remainder():
    cpu = make(races._Interpreter, [0x03], a=0, b=1, x=3)           # 1 * 65536 / 3
    cpu.step()
    assert cpu.x == 0x5555 and cpu.d() == 1
    assert (cpu.c, cpu.v) == (0, 0)
    assert cpu.cycles == 41


def test_fdiv_overflow_when_d_is_not_below_x():
    cpu = make(races._Interpreter, [0x03], a=0, b=5, x=5)
    cpu.step()
    assert cpu.x == 0xFFFF and (cpu.v, cpu.c) == (1, 0) and cpu.n == 1


def test_fdiv_by_zero_sets_carry():
    cpu = make(races._Interpreter, [0x03], a=0, b=5, x=0)
    cpu.step()
    assert cpu.x == 0xFFFF and cpu.c == 1


def test_tap_loads_the_ccr_from_a():
    cpu = make(races._Interpreter, [0x06], a=0b00110101)
    cpu.step()
    assert (cpu.h, cpu.i, cpu.n, cpu.z, cpu.v, cpu.c) == (1, 1, 0, 1, 0, 1)
    assert cpu.cycles == 2


def test_rti_pulls_ccr_b_a_x_y_pc_in_order():
    cpu = make(races._Interpreter, [0x3B], sp=0x80)
    frame = [0b00010001,            # CCR: I and C
             0x22,                  # B
             0x11,                  # A
             0x12, 0x34,            # X
             0x56, 0x78,            # Y
             0x9A, 0xBC]            # PC
    for i, byte in enumerate(frame):
        cpu.m[0x81 + i] = byte
    cpu.step()
    assert (cpu.i, cpu.c, cpu.z) == (1, 1, 0)
    assert (cpu.a, cpu.b) == (0x11, 0x22)
    assert (cpu.x, cpu.y, cpu.pc) == (0x1234, 0x5678, 0x9ABC)
    assert cpu.sp == 0x89
    assert cpu.cycles == 12


@pytest.mark.parametrize("code, x, mem, cycles", [
    ([0x1A, 0x83, 0x20, 0x00], 0, {}, 5),                           # imm
    ([0x1A, 0x93, 0x40], 0, {0x40: (0x20, 0x00)}, 6),               # direct
    ([0x1A, 0xA3, 0x02], 0x50, {0x52: (0x20, 0x00)}, 7),            # ,X
])
def test_cpd_compares_d_without_storing(code, x, mem, cycles):
    # D = 0x1000 against 0x2000: borrow, negative, not equal, D unchanged
    cpu = make(races._Interpreter, code, a=0x10, b=0x00, x=x)
    for addr, (hi, lo) in mem.items():
        cpu.m[addr], cpu.m[addr + 1] = hi, lo
    cpu.step()
    assert cpu.d() == 0x1000
    assert (cpu.c, cpu.n, cpu.z, cpu.v) == (1, 1, 0, 0)
    assert cpu.cycles == cycles
    assert cpu.pc == BASE + len(code)


def test_cpd_equal_sets_z_and_clears_c():
    cpu = make(races._Interpreter, [0x1A, 0x83, 0x12, 0x34], a=0x12, b=0x34)
    cpu.step()
    assert (cpu.z, cpu.c, cpu.n, cpu.v) == (1, 0, 0, 0)


def test_cpd_signed_overflow():
    # 0x8000 - 0x0001 overflows: negative minus positive giving a positive result
    cpu = make(races._Interpreter, [0x1A, 0x83, 0x00, 0x01], a=0x80, b=0x00)
    cpu.step()
    assert (cpu.v, cpu.c, cpu.n) == (1, 0, 0)


def test_ldy_off_x_via_1a_ee():
    cpu = make(races._Interpreter, [0x1A, 0xEE, 0x04], x=0x60)
    cpu.m[0x64], cpu.m[0x65] = 0x80, 0x01
    cpu.step()
    assert cpu.y == 0x8001 and cpu.n == 1 and cpu.z == 0 and cpu.v == 0
    assert cpu.pc == BASE + 3 and cpu.cycles == 7


def test_ldx_off_y_via_cd_ee():
    cpu = make(races._Interpreter, [0xCD, 0xEE, 0x02], y=0x70)
    cpu.m[0x72], cpu.m[0x73] = 0x00, 0x00
    cpu.x = 0x1234
    cpu.step()
    assert cpu.x == 0 and cpu.z == 1 and cpu.n == 0
    assert cpu.pc == BASE + 3 and cpu.cycles == 7


def test_jmp_indexed_x_jumps_to_x_plus_offset():
    cpu = make(races._Interpreter, [0x6E, 0x10], x=0x9000)
    cpu.step()
    assert cpu.pc == 0x9010 and cpu.cycles == 5


def test_other_opcodes_fall_through_to_the_real_cpu():
    cpu = make(races._Interpreter, [0x01, 0x86, 0x7F])             # nop; ldaa #$7F
    cpu.step()
    cpu.step()
    assert cpu.a == 0x7F and cpu.pc == BASE + 3


def test_wr_logs_runs_the_hook_and_ignores_rom_writes():
    cpu = make(races._Interpreter, [])
    seen = []
    cpu.io_write[0x100E] = seen.append
    cpu.wr(0x100E, 0x1FF)                                           # value is masked to a byte
    cpu.wr(0x0040, 0x55)
    cpu.wr(0x9000, 0xAA)                                            # ROM: logged, not stored
    assert seen == [0xFF]
    assert cpu.writes == [(0x100E, 0xFF), (0x0040, 0x55), (0x9000, 0xAA)]
    assert cpu.m[0x0040] == 0x55 and cpu.m[0x9000] == 0


# --------------------------------------------------------------- stub versus the real CPU

@pytest.mark.parametrize("code, regs", [
    ([0x02], dict(a=0x03, b=0xE8, x=7)),
    ([0x03], dict(a=0, b=1, x=3)),
    ([0x03], dict(a=0, b=9, x=3)),
    ([0x06], dict(a=0b00101010)),
    ([0x1A, 0x83, 0x20, 0x00], dict(a=0x10, b=0)),
    ([0x1A, 0x83, 0x00, 0x01], dict(a=0x80, b=0)),
])
def test_stub_agrees_with_the_real_cpu(code, regs):
    """The stub's whole point is to stand in for the real hooks, so it must agree.

    Left out on purpose, because they differ today: idiv by zero (stub sets V, real clears
    it) and jmp ind,X (0x6E; the real CPU raises NotImplementedError)."""
    stub = make(races._Interpreter, code, **regs)
    real = make(CPU, code, **regs)
    stub.step()
    real.step()
    assert (stub.a, stub.b, stub.x, stub.y, stub.pc) == (real.a, real.b, real.x, real.y, real.pc)
    assert flags(stub) == flags(real)


# --------------------------------------------------------------- the stepping helpers
# step_to and run_out take a Chip but only touch cpu.pc, frames and run_steps, so a
# counter-driven fake exercises their limits without the firmware or any fixture.

class _FakeChip:
    def __init__(self, pc=0x8000, frames=()):
        self.cpu = type("C", (), {})()
        self.cpu.pc = pc
        self.frames = list(frames)
        self.steps = 0

    def run_steps(self, n):
        self.steps += n
        self.cpu.pc += 1                    # one byte per step
        if self.frames and self.steps >= 3:
            self.frames.pop()               # the handler returns on step 3


def test_step_to_stops_on_the_first_target_pc():
    chip = _FakeChip(pc=0x8000)
    assert races.step_to(chip, {0x8004, 0x8002}) == 0x8002
    assert chip.steps == 2


def test_step_to_does_not_step_when_already_there():
    chip = _FakeChip(pc=0x8000)
    assert races.step_to(chip, {0x8000}) == 0x8000 and chip.steps == 0


def test_step_to_raises_with_the_stuck_pc_past_the_limit():
    chip = _FakeChip(pc=0x8000)
    with pytest.raises(RuntimeError, match=r"never reached \['0x9000'\], stuck at 0x8004"):
        races.step_to(chip, {0x9000}, limit=3)
    assert chip.steps == 4


def test_run_out_runs_until_the_frames_are_gone():
    chip = _FakeChip(frames=[object()])
    races.run_out(chip)
    assert chip.frames == [] and chip.steps == 3


def test_run_out_with_no_frames_does_nothing():
    chip = _FakeChip()
    races.run_out(chip)
    assert chip.steps == 0


def test_run_out_raises_when_the_handler_never_returns():
    chip = _FakeChip(frames=[object()])
    with pytest.raises(RuntimeError, match="interrupt handler never returned"):
        races.run_out(chip, limit=2)


# --------------------------------------------------------------- the guard

def test_guard_keeps_the_real_cpu_when_it_has_the_hooks(monkeypatch):
    monkeypatch.setattr(races, "_CPU_PATCHED", False)
    monkeypatch.setattr(hardware, "CPU", CPU)
    races._ensure_interpreter()
    assert hardware.CPU is CPU
    assert races._CPU_PATCHED is True


def test_guard_is_idempotent_once_patched(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(races, "_CPU_PATCHED", True)
    monkeypatch.setattr(hardware, "CPU", sentinel)
    races._ensure_interpreter()
    assert hardware.CPU is sentinel


@pytest.mark.parametrize("missing", ["io_write", "ccr"])
def test_guard_installs_the_stub_when_a_hook_is_missing(monkeypatch, missing):
    class OldCPU(CPU):
        def __init__(self, rom):
            super().__init__(rom)
            if missing == "io_write":
                del self.io_write
        if missing == "ccr":
            ccr = property(lambda self: (_ for _ in ()).throw(AttributeError("ccr")))
    monkeypatch.setattr(races, "CPU", OldCPU)
    monkeypatch.setattr(races, "_CPU_PATCHED", False)
    monkeypatch.setattr(hardware, "CPU", OldCPU)
    races._ensure_interpreter()
    assert hardware.CPU is races._Interpreter
    assert races._CPU_PATCHED is True
