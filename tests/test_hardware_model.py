"""Hardware model: the T-SMEC firmware run as a system, not as isolated routines.

Part one of this file is the failing-test-first proof for the small emu/hc11mini.py
hooks ticket 04 needed (rti/fdiv/idiv/cpd/tap and the io_write hook); the rest
tests src/tsmec/emu/hardware.py: each peripheral's flag, mask and interrupt at
its documented tick, nested interrupts out of the real OC1 re-arm pattern,
vector corruption caught and named, and the integration proof: the firmware's
real main loop and OC1 handler run for thousands of simulated loops with
log-like stimuli. See the hardware.py module docstring for what is modelled,
what is deliberately out, and every guess.
"""
import os

import pytest

from tsmec.emu.hc11mini import CPU

from tsmec.cal.parser import CalFile
from tsmec.emu.firmware import Firmware
from tsmec.emu.hardware import (Chip, HardwareError, IC1F, IC2F, IC3F, OC1F, OC2F,
                                OC3F, OC4F, OC5F, RTIF, TC_TX, TDRE, TOF, proof)

from conftest import FIX

ASM = FIX / "T-SMEC_v19.asm"
CAL = FIX / "car_3bar.mpt"
needs_asm = pytest.mark.skipif(not ASM.exists(), reason="firmware ASM not present")


# ---------------------------------------------------------------- interpreter gaps
# Each of these opcodes is in the firmware's reachable instruction stream (the
# shared-state lint's control-flow walk over the assembled v19 image); running
# the main loop or any interrupt handler hits them, so the interpreter needed them
# before a system-level run was possible. That is the proven defect behind the
# small hooks in hc11mini.py.

def test_rti_pulls_nine_bytes_and_restores_flags():
    # OC1 handler ends with rti; the interrupt dispatch stacks 9 bytes (CCR, B,
    # A, X, Y, PC) and rti must pull them back in reverse.
    c = CPU(b"\x00" * 0x8000)
    c.sp = 0x50
    c.m[0] = 0x3B                           # rti
    # PCL, PCH, YL, YH, XL, XH, A, B, CCR: the CCR lands at the lowest
    # address, which is where the stacked SP points
    for v in (0xBC, 0xDE, 0x78, 0x56, 0x34, 0x12, 0x22, 0x11, 0xFA):
        c.push8(v)
    c.pc = 0
    c.step()
    assert c.pc == 0xDEBC
    assert c.y == 0x5678 and c.x == 0x1234
    assert c.a == 0x22 and c.b == 0x11
    assert (c.h, c.i, c.n, c.z, c.v, c.c) == (1, 1, 1, 0, 1, 0)
    assert c.sp == 0x50


def test_fdiv_is_the_fractional_divide():
    # D*65536/X -> X, remainder -> D. CalculateEngineRpm_MM divides by the
    # distributor pulse width this way.
    c = CPU(b"\x00" * 0x8000)
    c.a, c.b = 0x03, 0x93                   # 915
    c.x = 0x8700                            # 34560
    c.m[0] = 0x03
    c.pc = 0
    c.step()
    q = (915 * 65536) // 0x8700
    assert c.x == q == 1735
    assert c.d() == (915 * 65536) % 0x8700
    assert c.z == 0 and c.n == 0
    # X <= D overflows the fraction: V set, X pinned at 0xFFFF (Motorola
    # M68HC11E/D, FDIV row).
    c2 = CPU(b"\x00" * 0x8000)
    c2.a, c2.b, c2.x = 0, 5, 4
    c2.m[0] = 0x03
    c2.pc = 0
    c2.step()
    assert c2.v == 1 and c2.x == 0xFFFF and c2.c == 0
    # divide by zero: C set
    c3 = CPU(b"\x00" * 0x8000)
    c3.b, c3.x = 7, 0
    c3.m[0] = 0x03
    c3.pc = 0
    c3.step()
    assert c3.c == 1


def test_idiv_is_the_integer_divide():
    # D/X -> X, remainder -> D. CalculateVehicleSpeedOrEngineRpms uses it.
    c = CPU(b"\x00" * 0x8000)
    c.a, c.b, c.x = 0x12, 0x34, 0x007D      # 0x1234 / 125
    c.m[0] = 0x02
    c.pc = 0
    c.step()
    assert c.x == 0x1234 // 125 and c.d() == 0x1234 % 125
    assert c.z == 0
    # divide by zero: X = 0xFFFF, C set (M68HC11E/D, IDIV row)
    c2 = CPU(b"\x00" * 0x8000)
    c2.a, c2.b, c2.x = 0x80, 0x00, 0
    c2.m[0] = 0x02
    c2.pc = 0
    c2.step()
    assert c2.x == 0xFFFF and c2.c == 1 and c2.v == 1


def test_cpd_compares_d_without_storing():
    # CPD lives on the 0x1A prefix page (1A 83 imm, 1A 93 dir, 1A B3 ext); the
    # OC1 handler compares its re-arm value with TCNT through it.
    c = CPU(b"\x00" * 0x8000)
    c.a, c.b = 0x12, 0x34
    c.m[0x40], c.m[0x41] = 0x12, 0x33       # one less than D
    c.m[0] = 0x1A
    c.m[1] = 0x93                           # cpd dir
    c.m[2] = 0x40
    c.pc = 0
    c.step()
    assert c.d() == 0x1234                  # compare, not subtract: D intact
    assert c.c == 0 and c.z == 0
    c.m[0x41] = 0x35
    c.pc = 0
    c.step()
    assert c.c == 1 and c.n == 1            # 0x1235 > D: borrow, negative result


def test_tap_loads_the_ccr_from_a():
    # Stop_Routine (shutdown path) masks interrupts through tap.
    c = CPU(b"\x00" * 0x8000)
    c.a = 0b0001_0000                       # I bit only
    c.m[0] = 0x06
    c.pc = 0
    c.step()
    assert c.i == 1 and c.c == 0
    c.a = 0b0000_0001
    c.pc = 0
    c.step()
    assert c.i == 0 and c.c == 1


def test_cpu_has_an_io_write_hook_symmetric_with_io_read():
    # io_read existed; peripheral models also need to see register writes at the
    # address level. The hook fires before the shadow RAM store and the store
    # still happens, mirroring how io_read lets the RAM value fall through.
    c = CPU(b"\x00" * 0x8000)
    seen = []
    c.io_write[0x1023] = lambda v: seen.append(v)
    c.wr(0x1023, 0x80)
    assert seen == [0x80]
    assert c.m[0x1023] == 0x80


def test_cd_prefix_loads_x_indexed_by_y():
    # The assembler encodes `ldx off,Y` as CD EE (its golden-verified dialect,
    # not a stock HC11 encoding); the firmware's reachable stream uses it.
    c = CPU(b"\x00" * 0x8000)
    c.y = 0x40
    c.m[0x42], c.m[0x43] = 0x12, 0x34
    c.m[0], c.m[1], c.m[2] = 0xCD, 0xEE, 0x02
    c.pc = 0
    c.step()
    assert c.x == 0x1234 and c.z == 0


def test_1a_prefix_loads_y_indexed_by_x():
    # Same dialect, other half: `ldy off,X` assembles to 1A EE.
    c = CPU(b"\x00" * 0x8000)
    c.x = 0x40
    c.m[0x42], c.m[0x43] = 0x56, 0x78
    c.m[0], c.m[1], c.m[2] = 0x1A, 0xEE, 0x02
    c.pc = 0
    c.step()
    assert c.y == 0x5678 and c.z == 0


# ---------------------------------------------------------------- the board
# Synthetic-image helpers: a `bra *` program at the bottom of the code region
# and rti stubs where a test points a vector. The chip's CPU starts with I=0 so
# pending interrupts dispatch at the first instruction boundary.

RTI_STUB = 0x8300          # clears every TFLG1 flag, rti (for OC/IC vectors)
TFLG2_STUB = 0x8310        # clears TFLG2, rti (TOI / RTI)
SCI_STUB = 0x8320          # reads SCDR (which clears RDRF), rti
COP_STUB = 0x8330          # bare rti: dispatch already cleared the request
OC1_HANDLER = 0x8100       # the firmware's re-arm pattern, hand-assembled
OC2_HANDLER = 0x8200       # clears its flag, clobbers A, rti


def _rom() -> bytearray:
    rom = bytearray(0x8000)
    rom[0:2] = (0x20, 0xFE)                    # 8000: bra 8000
    # flag-clearing rti stubs: a handler that leaves its flag set keeps the
    # interrupt level asserted, which no real handler does
    rom[RTI_STUB - 0x8000:RTI_STUB - 0x8000 + 7] = bytes.fromhex("B61023" "B71023" "3B")
    rom[TFLG2_STUB - 0x8000:TFLG2_STUB - 0x8000 + 7] = bytes.fromhex("B61025" "B71025" "3B")
    rom[SCI_STUB - 0x8000:SCI_STUB - 0x8000 + 4] = bytes.fromhex("B6102F" "3B")
    rom[COP_STUB - 0x8000] = 0x3B
    # OC1 handler, the firmware's own shape (ASM 1233-1252): clear the flag,
    # cli (the real handler re-enables interrupts mid-handler), clobber a
    # register, spin ~400 E cycles so a higher-priority interrupt can land
    # inside it, rti.
    oc1 = bytes.fromhex("8680"                 # ldaa #$80        (OC1F)
                        "B71023"               # staa TFLG1       (clear it)
                        "0E"                   # cli
                        "C65A"                 # ldab #$5A
                        "CE0040"               # ldx #$40
                        "09"                   # dex
                        "26FD"                 # bne dex
                        "3B")                  # rti
    rom[OC1_HANDLER - 0x8000:OC1_HANDLER - 0x8000 + len(oc1)] = oc1
    oc2 = bytes.fromhex("B61023"               # ldaa TFLG1
                        "B71023"               # staa TFLG1       (clear OC2F)
                        "86AA"                 # ldaa #$AA        (clobber A)
                        "3B")                  # rti
    rom[OC2_HANDLER - 0x8000:OC2_HANDLER - 0x8000 + len(oc2)] = oc2
    return rom


def idle_chip(**kw):
    chip = Chip(bytes(_rom()), **kw)
    chip.set_vector("OC1", OC1_HANDLER)
    chip.set_vector("OC2", OC2_HANDLER)
    chip.set_vector("OC3", RTI_STUB)
    chip.set_vector("OC4", RTI_STUB)
    chip.set_vector("OC5", RTI_STUB)
    chip.set_vector("IC1", RTI_STUB)
    chip.set_vector("IC2", RTI_STUB)
    chip.set_vector("IC3", RTI_STUB)
    chip.set_vector("TOI", TFLG2_STUB)
    chip.set_vector("RTI", TFLG2_STUB)
    chip.set_vector("SCI", SCI_STUB)
    chip.set_vector("COP", COP_STUB)
    chip.option = 0x03                         # CR = 11: the synthetic programs never
    chip.cpu.pc = 0x8000                       # service the COP, so give it the 1048 ms window
    chip.cpu.i = 0
    return chip


def cpu_state(c: CPU):
    """Everything a 9-byte stack frame must survive: registers, SP, full CCR."""
    return (c.a, c.b, c.x, c.y, c.sp, c.pc, c.ccr(), c.h)


def run_until(chip, cond, steps: int) -> bool:
    for _ in range(steps):
        if cond():
            return True
        chip.run_steps(1)
    return False


def test_timer_counts_at_4us_per_tick_and_honours_the_prescaler():
    # v19's SetupSystemRegisters programs TMSK2 = /8; the ASM comments use
    # 4 microseconds per tick throughout (e.g. the OC1 re-arm "+0x1df 479us").
    # Ticks are absolute (elapsed cycles // cycles_per_tick), so each rate is
    # checked on a fresh chip: v19 programs the prescaler once at boot.
    chip = idle_chip()
    assert chip.us_per_tick == 4.0
    chip._advance(800)                         # 800 E cycles = 100 ticks
    assert chip.tcnt == 100
    chip = idle_chip()
    chip.set_tick_rate(1)                      # /4
    assert chip.us_per_tick == 2.0
    chip._advance(800)
    assert chip.tcnt == 200
    # the firmware's write path programs the same thing
    chip = idle_chip()
    chip.cpu.wr(0x1024, 0x00)                  # TMSK2 = /1
    assert chip.us_per_tick == 0.5


def test_tof_sets_on_the_16bit_wrap_and_toi_fires():
    chip = idle_chip()
    chip.set_tick_rate(0)                      # /1: wrap after 65536 E cycles
    chip.tmsk2 |= TOF
    for _ in range(65536 // 32):               # instruction-sized steps, like the run loop
        chip._advance(32)
    assert chip.tflg2 & TOF
    assert run_until(chip, lambda: chip.stats.interrupts.get("TOI") == 1
                   and chip.cpu.pc == 0x8000, 50)


def test_oc1_fires_at_the_documented_481tick_rearm():
    # The OC1 handler re-arms TOC1 by +0x1DF+2 ticks (ASM 1238-1245): 481 ticks
    # at 4 us = 1.924 ms of simulated time, the engine's fastest clock.
    chip = idle_chip()
    chip.toc[0] = (chip.tcnt + 481) & 0xFFFF
    chip._advance(480 * 8)
    assert not chip.tflg1 & OC1F               # 480 ticks in: silent
    chip._advance(8)
    assert chip.tflg1 & OC1F
    assert chip.stats.oc_fires[0][1] == 481    # fired on the exact tick
    assert chip.t * 0.5 == pytest.approx(1924.0)
    # mask it and the same compare raises the interrupt instead
    chip2 = idle_chip()
    chip2.schedule_oc(0, chip2.us + 1924.0)
    chip2.tmsk1 |= OC1F
    assert run_until(chip2, lambda: chip2.stats.interrupts.get("OC1") == 1, 400)
    assert chip2.stats.oc_fires[0][0] == 1


def test_oc2_to_oc5_flags_masks_interrupts_and_pin_actions():
    # OC2-OC5 fire when the firmware loads their compare registers; the flag,
    # mask and pin behaviour are the chip's. TCTL1 OM/OL per channel: 01 clear,
    # 10 set, 11 toggle (M68HC11E/D TCTL1).
    for i, (flag, name) in enumerate(((OC2F, "OC2"), (OC3F, "OC3"),
                                      (OC4F, "OC4"), (OC5F, "OC5"))):
        chip = idle_chip()
        chip.tctl1 = 0b10 << (6 - 2 * i)       # set the pin on compare
        chip.toc[i + 1] = (chip.tcnt + 25) & 0xFFFF
        chip.tmsk1 |= flag
        assert run_until(chip, lambda n=name: chip.stats.interrupts.get(n) == 1, 300)
        assert chip.stats.oc_fires[i + 1][1] == chip.toc[i + 1]    # the exact programmed tick
        assert chip.tflg1 & flag
        assert chip.porta_out & (0x40 >> i)    # PA6..PA3 went high
        # toggle action flips it on the next compare
        chip.tctl1 = 0b11 << (6 - 2 * i)
        chip.toc[i + 1] = (chip.tcnt + 25) & 0xFFFF
        assert run_until(chip, lambda n=name: chip.stats.interrupts.get(n) == 2, 300)
        assert not chip.porta_out & (0x40 >> i)


def test_cforc_moves_pins_but_never_sets_flags():
    # M68HC11E/D: a forced compare performs the pin action and does NOT set
    # OCxF. v19 forces OC5 (0x08) all over the dwell code and 0x30 (OC4+OC3)
    # in the injector path, so flag pollution here would fabricate interrupts.
    chip = idle_chip()
    chip.tctl1 = 0xFF                          # every channel toggles
    chip.oc1m, chip.oc1d = 0x80, 0x80          # OC1 drives PA7, clear of OC2-5's pins
    before = cpu_state(chip.cpu)
    chip.cpu.wr(0x100B, 0xFF)                  # CFORC: force all five
    assert chip.porta_out == 0xF8              # OC1 drove PA7, OC2-5 toggled PA6..PA3 high
    assert chip.tflg1 == 0                     # no flags, no fires, no dispatch
    assert chip.stats.oc_fires == idle_chip().stats.oc_fires
    assert cpu_state(chip.cpu)[:5] == before[:5]   # no interrupt was taken


def test_input_captures_latch_the_tick_set_flags_and_fire():
    # TCTL2 resets to both-edges on all three captures (documented guess); the
    # capture latches TCNT at the edge. v19 polls IC1 (the boot TMSK1 0xCE
    # leaves IC1I clear) and interrupts on IC2/IC3.
    chip = idle_chip()
    chip._advance(1000)
    tick = chip.tcnt
    chip.dist_pulse(True)
    assert chip.tic[0] == tick and chip.tflg1 & IC1F
    chip.dist_pulse(False)                     # both edges: captures again
    assert chip.tic[0] == tick
    chip.speedo_pulse(True)
    assert chip.tic[1] == tick and chip.tflg1 & IC2F
    chip.ic3_pulse(True)
    assert chip.tic[2] == tick and chip.tflg1 & IC3F
    # the firmware's own reprogramming: rising edge only on IC1
    # (ASM 6542: oraa #0x10, anda #0xdf into TCTL2)
    chip.cpu.wr(0x1021, 0x1F)
    chip.dist_pulse(False)
    assert chip.tic[0] == tick                 # falling edge ignored now
    # mask one on and it dispatches
    chip.tmsk1 |= IC2F
    chip.speedo_pulse(True)
    assert run_until(chip, lambda: chip.stats.interrupts.get("IC2") == 1, 20)


def test_ad_scan_completes_after_128_e_cycles_and_latches_the_group():
    # v19's two ADCTL values (0x10, 0x14) scan four channels continuously; CCF
    # (ADCTL bit 7, read-only here) sets when the 4-conversion sequence is
    # done: 128 E cycles, the stock sequence time. There is no A/D interrupt:
    # the main loop spins on this bit (ASM 7411: bpl MainLoop_ResetCOPTimer).
    chip = idle_chip()
    chip.feed_ad(0, 0x11), chip.feed_ad(1, 0x22)
    chip.feed_ad(2, 0x33), chip.feed_ad(3, 0x44)
    chip.feed_ad(4, 0x55), chip.feed_ad(5, 0x66)
    chip.feed_ad(6, 0x77), chip.feed_ad(7, 0x88)
    chip.cpu.wr(0x1030, 0x10)                  # ADCTL: scan PE0-3, CCF clears
    assert chip.cpu.rd(0x1030) & 0x80 == 0
    chip._advance(127)
    assert chip.cpu.rd(0x1030) & 0x80 == 0     # 127 cycles: still converting
    chip._advance(1)
    assert chip.cpu.rd(0x1030) & 0x80 == 0x80  # complete at exactly 128
    assert chip.cpu.rd(0x1031) == 0x11         # ADR1..ADR4 = PE0..PE3
    assert chip.cpu.rd(0x1034) == 0x44
    chip.feed_ad(0, 0x99)
    chip._advance(128)                         # SCAN bit keeps rescanning
    assert chip.cpu.rd(0x1031) == 0x99
    chip.cpu.wr(0x1030, 0x14)                  # the PE4-7 group
    chip._advance(128)
    assert chip.cpu.rd(0x1031) == 0x55
    assert chip.cpu.rd(0x1034) == 0x88


def test_sci_flags_byte_times_and_interrupt():
    # TDRE/TC/RDRF plus the OR/NF/FE mask the DRB code polls (SCSR 0x0E).
    # Byte times from v19's two BAUD constants: 0x22 -> 7812 (DRB),
    # 0x01 -> 62500 (the hi-speed logger).
    chip = idle_chip()
    assert chip.cpu.rd(0x102E) & (TDRE | TC_TX) == TDRE | TC_TX
    chip.cpu.wr(0x102F, 0x55)                  # SCDR write: TDRE drops...
    assert not chip.cpu.rd(0x102E) & TDRE
    chip._advance(int(11 * 2_000_000 / 7812) - 1)
    assert not chip.cpu.rd(0x102E) & TDRE      # one byte time not up yet
    chip._advance(1)
    assert chip.cpu.rd(0x102E) & (TDRE | TC_TX) == TDRE | TC_TX
    assert chip.serial_log == [0x55]
    chip.cpu.wr(0x102B, 0x01)                  # BAUD: hi-speed
    chip.cpu.wr(0x102F, 0x00)
    chip._advance(int(11 * 2_000_000 / 62500))
    assert chip.serial_log == [0x55, 0x00]
    # RDRF + RIE raise the SCI interrupt; the read clears it and the errors
    chip.feed_serial(0xF2, errors=0x0E)
    assert chip.cpu.rd(0x102E) & 0x2E == 0x2E  # RDRF | OR | NF | FE
    chip.sccr2 = 0x20                          # RIE
    assert run_until(chip, lambda: chip.stats.interrupts.get("SCI") == 1, 20)
    assert chip.cpu.rd(0x102F) == 0xF2         # SCDR read
    assert not chip.cpu.rd(0x102E) & 0x2E      # RDRF and errors cleared


def test_cop_trips_at_the_documented_65_5ms_and_dispatches():
    # v19 programs OPTION = 0x99, i.e. CR = 01: E/2^15 x 4 = 65.536 ms, the
    # window the service literature quotes. The main loop arms it every pass
    # with the 0x55-then-0xAA sequence (ASM 7409-7410).
    chip = idle_chip(strict=False)
    chip.option = 0x99
    assert chip.cop_timeout == 131072
    chip._advance(131071)
    assert not chip.cop_pending                # 1 cycle short: holds
    chip._advance(1)
    assert chip.cop_pending
    # armed in time, it never trips: 4 windows' worth of 30 ms service
    chip2 = idle_chip(strict=False)
    chip2.option = 0x99
    for _ in range(8):
        chip2.cpu.wr(0x103A, 0x55)
        chip2.cpu.wr(0x103A, 0xAA)
        chip2._advance(60000)                  # 30 ms < 65.5 ms
    assert not chip2.cop_pending and chip2.events == []
    # un-armed, strict mode escalates; relaxed mode dispatches the COP vector
    chip3 = idle_chip()
    chip3.option = 0x99
    with pytest.raises(HardwareError, match="COP watchdog tripped"):
        chip3._advance(131072)
    chip4 = idle_chip(strict=False)
    chip4.option = 0x99
    chip4._advance(131072)
    assert run_until(chip4, lambda: chip4.stats.interrupts.get("COP") == 1, 10)
    assert not chip4.cop_pending


def test_rti_fires_at_its_programmed_rate():
    # PACTL RTR bits 1:0: 8192/16384/32768/65536 E cycles = 4.1..32.8 ms.
    chip = idle_chip()
    chip.pactl = 0x02                          # RTR = 10: 32768 cycles
    chip.tmsk2 |= RTIF
    chip._advance(1)                           # rate clock starts on the first tick
    assert chip.tflg2 & RTIF
    chip.cpu.wr(0x1025, RTIF)                  # write-1-to-clear
    chip._advance(32767)
    assert not chip.tflg2 & RTIF
    chip._advance(1)
    assert chip.tflg2 & RTIF                   # exactly 32768 cycles later
    assert run_until(chip, lambda: chip.stats.interrupts.get("RTI") == 1, 10)


def test_rti_rate_select_zero_is_the_fastest_rate_not_off():
    # PACTL RTR1:0 = 00 selects the 4.1 ms rate (8192 E cycles); it does not
    # switch the real-time clock off. The firmware itself programs PACTL = 0
    # (SetupSystemRegisters), so a model that only ticks for non-zero RTR
    # never raises RTIF on the real image.
    chip = idle_chip()
    assert chip.pactl == 0
    chip._advance(1)
    assert chip.tflg2 & RTIF                   # rate clock starts on the first tick
    chip.cpu.wr(0x1025, RTIF)
    chip._advance(8191)
    assert not chip.tflg2 & RTIF
    chip._advance(1)
    assert chip.tflg2 & RTIF                   # exactly 8192 cycles later


def test_pia_ddr_model_splits_inputs_from_outputs_and_selects_by_cr_bit2():
    # MC6821: with CR bit 2 clear the data address is the DDR; with it set the
    # address is the output register, and a read returns the output latch on
    # DDR=1 bits and the pin on DDR=0 bits. The legacy combined view (latch OR
    # pins) stays the default so existing boot tests keep their meaning.
    chip = idle_chip()
    chip.pia_ddr_model = True
    chip.pia2_b_in = 0x00
    chip.cpu.wr(0x5003, 0x00)                  # CRB bit 2 clear: DDR selected
    chip.cpu.wr(0x5002, 0xF0)                  # bits 7:4 outputs, 3:0 inputs
    assert chip.cpu.rd(0x5002) == 0xF0         # a read of the DDR gives the DDR
    chip.cpu.wr(0x5003, 0x3D)                  # bit 2 set: output register selected
    chip.cpu.wr(0x5002, 0xFF)                  # firmware drives the whole latch
    assert chip.cpu.rd(0x5002) == 0xF0         # input bits show the (low) pins
    chip.pia2_b_in = 0x07
    assert chip.cpu.rd(0x5002) == 0xF7
    assert chip.cpu.rd(0x5003) == 0x3D         # control register reads back


@needs_asm
def test_firmware_never_sets_rtii_so_interrupt_realtime_is_unreachable():
    # ASM: the only TMSK2 write is SetupSystemRegisters (A:B = 0x0002, PR1 only)
    # plus read-modify-write that clears 0xF1 (TOI/RTII/PAOVI/PAII/PR0) and sets
    # 0x02. Nothing sets RTII (0x40), so Interrupt_RealTime can never run.
    # Observed here on the real image through boot and some hundred loops.
    fw = Firmware(ASM, CalFile.load(CAL))
    chip = Chip(fw.image, fw.symbols)
    chip.run_steps(1, start=chip._vector_target("RESET"))
    chip.run_steps(200_000)
    assert chip.tmsk2 & 0x40 == 0
    assert chip.pactl == 0
    assert chip.stats.interrupts.get("RTI", 0) == 0


def test_pia_ports_read_latch_or_harness_and_switch_port_reads():
    # PIA reads return the output latch OR the harness-set input pins; PIA2
    # port B resets with bits 2:0 high, the pulled-up driver sense lines the
    # boot check needs (SetupSystemRegisters).
    chip = idle_chip()
    chip.cpu.wr(0x5002, 0x30)                  # PIA2 port B latch
    assert chip.cpu.rd(0x5002) == 0x37         # latch | pull-ups
    chip.pia2_b_in = 0x00                      # harness drags them low
    assert chip.cpu.rd(0x5002) == 0x30
    chip.cpu.wr(0x4000, 0x84)                  # PIA1 port A data
    chip.pia1_a_in = 0x0F
    assert chip.cpu.rd(0x4000) == 0x8F
    chip.switches = 0x40
    assert chip.cpu.rd(0x6000) == 0x40


# ---------------------------------------------------------------- nesting
def test_oc1_handler_reenabled_interrupts_take_a_nested_oc2_and_restore_exactly():
    # The real OC1 handler cli's mid-handler (ASM 1251), so a higher-priority
    # interrupt preempts it. OC2's compare is loaded only once the OC1 handler
    # is already running (scheduling it earlier would let OC2 win the priority
    # arbitration and dispatch first, which is not nesting), so OC2 has to
    # stack on top of the live OC1 frame. Both frames must come back in order
    # with every stacked byte and the I bit restored: the handlers clobber
    # A and B on their way through.
    chip = idle_chip()
    chip.cpu.a, chip.cpu.b = 0x12, 0x34
    chip.cpu.x, chip.cpu.y = 0x1111, 0x2222
    chip.cpu.h = 1
    before = cpu_state(chip.cpu)
    chip.watches[OC1_HANDLER] = "oc1"
    chip.watches[OC2_HANDLER] = "oc2"
    chip.schedule_oc(0, chip.us + 400)         # lands now: OC1F latched
    chip.tmsk1 |= OC1F
    assert run_until(chip, lambda: chip.stats.interrupts.get("OC1") == 1, 2000)
    # the OC1 handler is entered; drop OC2 into the middle of its spin
    chip.schedule_oc(1, chip.us + 20)
    chip.tmsk1 |= OC2F
    assert run_until(chip, lambda: len(chip.watch_hits) == 2, 2000)
    oc1_t, oc2_t = chip.watch_hits[0][0], chip.watch_hits[1][0]
    assert 0 < oc2_t - oc1_t < 400             # OC2 entered mid-OC1-handler
    assert chip.stats.interrupts["OC2"] == 1
    assert run_until(chip, lambda: not chip.frames, 500)
    assert chip.frames == []                   # both rtis popped their frames
    assert cpu_state(chip.cpu) == before       # registers, SP, full CCR, H, I


def test_a_handler_that_leaks_stack_is_caught_and_named():
    # The restore guard: a handler whose rti does not put SP back where the
    # dispatch left it raises, naming the vector, instead of corrupting
    # silently (the real failure mode of a psha without its pula).
    chip = idle_chip()
    chip.cpu.m[OC1_HANDLER:OC1_HANDLER + 2] = bytes.fromhex("363B")   # psha; rti
    chip.schedule_oc(0, chip.us + 100)
    chip.tmsk1 |= OC1F
    with pytest.raises(HardwareError, match="OC1 handler did not restore"):
        run_until(chip, lambda: False, 500)


def test_rti_outside_an_interrupt_frame_is_caught():
    chip = idle_chip()
    chip.cpu.pc = COP_STUB                     # the one bare-rti stub
    with pytest.raises(HardwareError, match="no interrupt frame"):
        chip.run_steps(1)


# ---------------------------------------------------------------- vectors
@pytest.mark.needs_fixtures("car_3bar.mpt")
def test_a_wrong_vector_is_detected_and_named_at_validate_time():
    # validate_vectors checks every vector against the firmware's own symbol
    # table and names both the vector and what it should point at.
    fw = Firmware(ASM, CalFile.load(CAL))
    chip = Chip(fw.image, fw.symbols)
    wrong = fw.addr("MainProgramLoop")
    chip.set_vector("IC3", wrong)
    with pytest.raises(HardwareError) as e:
        chip.validate_vectors()
    msg = str(e.value)
    assert "IC3" in msg and "FFEA" in msg
    assert "Interrupt_TimerInputCapture3" in msg
    assert f"{wrong:04X}" in msg


@pytest.mark.needs_fixtures("car_3bar.mpt")
def test_a_wrong_vector_is_detected_and_named_at_dispatch_time():
    # Skipping validate must not let a corrupt vector run: the dispatch path
    # makes the same check, so corruption is named whenever it fires.
    fw = Firmware(ASM, CalFile.load(CAL))
    chip = Chip(fw.image, fw.symbols)
    chip.set_vector("OC2", fw.addr("Interrupt_RealTime"))
    chip.schedule_oc(1, chip.us + 100)
    chip.tmsk1 |= OC2F
    chip.cpu.i = 0
    chip.cpu.pc = fw.addr("MainProgramLoop")
    with pytest.raises(HardwareError, match="OC2 vector"):
        run_until(chip, lambda: False, 2000)


def test_a_vector_outside_the_code_region_is_named():
    chip = idle_chip()
    chip.set_vector("RESET", 0x1234)
    with pytest.raises(HardwareError, match="outside the code region"):
        chip.validate_vectors()


# ---------------------------------------------------------------- the proof
@pytest.mark.slow   # ~220 s of the ~280 s full suite; --full runs it
@needs_asm
def test_main_loop_and_oc1_run_10000_simulated_loops_clean():
    """THE integration proof: the real image, booted the way the car boots,
    running the real MainProgramLoop and the real OC1 handler for 10,000
    simulated main-loop passes with log-like stimuli (distributor pulses at
    idle rpm, speedo edges, MAP/coolant/battery via the A/D). Any unknown
    opcode, COP trip, corrupt vector or unrestored handler raises; reaching
    the return value means none happened. The 10.75 ms budget distribution is
    reported here and gated in ticket 05.

    Stimuli judgement calls: fixed 750 rpm / 30 mph (a train cannot be
    re-rated mid-run; idle cruise is the quiescent case), A/D values from
    boot()."""
    loops = int(os.environ.get("TSMEC_PROOF_LOOPS", "10000"))
    fw = Firmware(ASM, CalFile.load(CAL))
    chip = Chip(fw.image, fw.symbols)
    result = proof(chip, fw, loops=loops)

    assert result["loops"] == loops
    assert result["watch_hits"] == []          # never escalated into Stop_Routine
    assert result["events"] == []              # no COP trip: the loop keeps it armed

    # the documented OC1 re-arm: 481 ticks = 1.924 ms, never shorter. The fire
    # record does have gaps (the OC1 handler clears OC1I, ASM 1246-1248, and
    # only the dwell handler re-enables it, ASM 1444-1446), so max/mean are
    # reported, not asserted. Min sits a hair under 1924 when a re-arm's
    # two-byte TOC1 store transiently lands on TCNT (the documented
    # write-lands-on-TCNT guess, which real silicon shares).
    oc1 = result["oc1"]
    assert 1850 <= oc1["min_us"] <= 1924.0
    assert oc1["fires"] >= 5 * loops           # >= 5 fires per ~10.75 ms pass

    # interrupt coverage: OC1 thousands of times; the speedo and distributor
    # handlers both run (the boot mask 0xCE enables IC1I and IC2I under the
    # firmware's own TFLG1 layout); the COP never fires.
    ints = result["interrupts"]
    assert ints["OC1"] >= 5 * loops
    assert ints.get("IC1", 0) > 0 and ints.get("IC2", 0) > 0
    assert "COP" not in ints

    # the main loop self-paces to the 10.75 ms slot: the L1625 spin waits out
    # the gap, so arrival-to-arrival sits just above the budget. The loop
    # body (arrival to the spin, the part that must fit the budget) is
    # REPORTED here; the budget gate itself is ticket 05.
    p = result["period_us"]
    b = result["body_us"]
    print(f"\nmain-loop periods us: min {p['min']:.0f} mean {p['mean']:.0f} max {p['max']:.0f}"
          f" (budget 10750)")
    print(f"main-loop body us:    min {b['min']:.0f} p50 {b['p50']:.0f} p95 {b['p95']:.0f}"
          f" mean {b['mean']:.0f} max {b['max']:.0f} (budget 10750)")
    print(f"simulated {result['sim_ms']:.0f} ms in {result['steps']} instruction steps;"
          f" interrupts: {ints}")
    assert 10_400 <= p["mean"] <= 11_100       # paced to the slot, not drifting

