"""The T-SMEC board model: run the real firmware as a system, not as isolated routines.

`Firmware` (firmware.py) answers "what does this routine compute?" by calling it
with RAM inputs. `Chip` answers "does the firmware live within its hardware and
its timing budget?" by running the whole image: the reset code, the main loop,
and the interrupt handlers, against a model of the peripherals the firmware
actually touches, wired through the CPU's io_read/io_write hooks so the firmware
sees registers, not memory.

Modelled
--------
- The free-running timer: TCNT counts at E/2^PR with E = 2 MHz and the TMSK2
  prescaler bits (/1, /4, /8, /16); v19's SetupSystemRegisters programs /8,
  giving the 4 microseconds per tick the code's own comments use. TOF sets on
  the 16-bit wrap; TFLG2/TMSK2 gate the TOI.
- Output compares OC1-OC5: compare registers at 0x1016-0x101F, flags (TFLG1
  bits 7..3) and masks (TMSK1 bits 7..3, layout from the firmware's
  CPU_TIFlag1_* constants), pin actions from TCTL1 (plus OC1M/OC1D for OC1 and
  CFORC forcing). The OC1 handler re-arms TOC1 by +0x1DF+2 ticks, so OC1 fires
  every 481 ticks = 1.924 ms of simulated time.
- Input captures IC1-IC3: edge control in TCTL2 (EDG1 at bits 5:4, proven by
  the distributor handler's 0x10/0x20/0x30 programming; EDG2 at 3:2 and EDG3
  at 1:0 by symmetry), capture latches at 0x1010-0x1015, edge flags at TFLG1
  bits 2..0. Stimulus: dist_pulse()/speedo_pulse() drive the PA2/PA1 pins and
  the capture; dist_train()/speedo_train() stream edges at an rpm / mph.
- The A/D: 8 channel inputs (chip.ad[0..7]), an ADCTL write starts a 4-result
  scan into ADR1-ADR4 and clears CCF (ADCTL bit 7); CCF sets when the sequence
  completes (128 E cycles, the stock HC11 sequence time). The two ADCTL values
  v19 writes (0x10 and 0x14) select the PE0-3 and PE4-7 groups.
- The SCI: TDRE/TC/RDRF plus the OR/NF/FE error bits the DRB code polls (the
  SCSR 0x0E mask), SCDR read-clears RDRF and write-clears TDRE, transmit
  completes after one byte time, SCCR2 TIE/TCIE/RIE raise the SCI interrupt.
- The PIA ports at 0x4000-0x4003 and 0x5000-0x5003 and the switch port at
  0x6000: latched registers, harness-set input pins OR-ed on read.
- The COP watchdog: COPRST (0x103A) armed by the 0x55-then-0xAA sequence the
  main loop writes every pass; the timeout comes from the OPTION (0x1039) CR
  bits. Trips dispatch the COP vector.
- Interrupt dispatch by vector with the 9-byte stacking in the order the
  interpreter's rti pull expects (PCL, PCH, YL, YH, XL, XH, A, B, CCR: the
  nesting test fails register-swapped otherwise), the I bit (set on entry,
  restored by rti), hardware priority order, and a restore guard: when a
  handler's rti does not put the stack pointer back where the dispatch left
  it, the model raises, naming the vector.
- The pulse-accumulator registers (PACTL/PACNT) and the RTI rate bits, enough
  that reads behave and the RTI fires at its documented rate. A forced compare
  (CFORC, which the dwell and injector code writes) performs the pin action
  only: the M68HC11E/D reference says a forced compare never sets OCxF.

Deliberately out
----------------
No engine thermodynamics and no real sensor physics: chip.ad[] holds whatever
counts the harness feeds; rpm and vehicle speed come out of the firmware's own
math from the injected pulses. No ignition-coil or injector current physics
(OC5 dwell and the OC3/OC4 timers exist only as timer events), no serial line
timing beyond one byte time per transmit, no SPI, EEPROM programming, bus
multiplexing, clock monitor, or XIRQ (v19 never clears the X bit). An unknown
opcode does not trap through the IOP vector the way silicon would: the model
escalates loudly instead, because silently restarting is exactly the failure
the proof exists to catch. The COP is dispatched like an interrupt (this
firmware owns the COP vector) but stays non-maskable, per silicon.

Where the model had to guess (all inferred, none verified against hardware)
--------------------------------------------------------------------------
- ADCTL semantics. v19 writes only 0x10 and 0x14 and reads four different
  signals from one write, so on this (SMBEC) part a scan is four consecutive
  channels with ADCTL bit 2 selecting the PE0-3 vs PE4-7 group, not the stock
  "single channel four times" mode. Conversion time is the stock 128 E cycles
  per sequence.
- TCTL2 resets to 0x3F (all three captures on both edges). The speedometer and
  knock interrupts demonstrably work on the car and v19 never writes the EDG2
  or EDG3 bits, so the reset default must capture edges there; the EDG2/EDG3
  bit positions mirror the proven EDG1 position, and the distributor handler's
  `anda #0x30 / cmpa #0x30` still reads "both edges on IC1" against this value.
- The COP window. v19 programs OPTION = 0x99, i.e. CR = 01, and the stock
  formula (E/2^15 x 4^CR) then gives 65.5 ms: exactly the window the service
  literature quotes for this ECU. The CR steps are 16.4 / 65.5 / 262 / 1048 ms.
- SCI byte times from the two BAUD constants v19 writes (0x22 -> 7812 baud,
  the DRB rate; 0x01 -> 62500, the hi-speed logger rate); SCSR bit 6 models as
  transmit complete.
- PIA reads return the output latch OR the harness input pins; the data-direction
  registers are stored but not applied, because the firmware's read-back
  patterns (bset/bclr then brclr on the same register) need the latch.
- A TOCx write landing exactly on the current TCNT fires that tick (silicon
  calls the case unpredictable; the firmware never relies on it).
- Interrupt priority is the stock HC11 order (IRQ, RTI, TOI, OC5..OC2, OC1,
  IC3, IC2, IC1, SPI, SCI), highest first, COP above all maskable sources;
  dispatch costs 12 E cycles and happens at instruction boundaries, so a flag
  set mid-instruction is taken at the boundary, never mid-instruction.
- Speedo pulse rate: mph * 1.5 edges per second (proportional, exact pulses
  per mile unknown); it only has to be plausible for the speedo handler.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field

from ..platform import TSMEC_V19
from .hc11mini import CPU

# ---- the register block, addresses from the firmware's own CPU_* equates
PORTA, CFORC, OC1M, OC1D = 0x1000, 0x100B, 0x100C, 0x100D
TCNT_HI, TCNT_LO = 0x100E, 0x100F
TIC1, TIC2, TIC3 = 0x1010, 0x1012, 0x1014
TOC1, TOC2, TOC3, TOC4, TOC5 = 0x1016, 0x1018, 0x101A, 0x101C, 0x101E
TCTL1, TCTL2, TMSK1, TFLG1, TMSK2, TFLG2 = 0x1020, 0x1021, 0x1022, 0x1023, 0x1024, 0x1025
PACTL, PACNT = 0x1026, 0x1027
BAUD, SCCR2, SCSR, SCDR = 0x102B, 0x102D, 0x102E, 0x102F
ADCTL, ADR1 = 0x1030, 0x1031
OPTION, COPRST = 0x1039, 0x103A
PIA1 = (0x4000, 0x4001, 0x4002, 0x4003)     # A dd, A cr, B dd, B cr
PIA2 = (0x5000, 0x5001, 0x5002, 0x5003)
SWITCHES = 0x6000

# TFLG1 bit layout, from the firmware's CPU_TIFlag1_* constants: IC1 sits at
# 0x04 and IC3 at 0x01, the reverse of stock HC11 -- the distributor and
# knock flag writes prove it
OC1F, OC2F, OC3F, OC4F, OC5F, IC1F, IC2F, IC3F = 0x80, 0x40, 0x20, 0x10, 0x08, 0x04, 0x02, 0x01
OCF = (OC1F, OC2F, OC3F, OC4F, OC5F)
TOF, RTIF = 0x80, 0x40
TDRE, TC_TX, RDRF = 0x80, 0x40, 0x20

# vector table: name -> address, with the handler symbol the firmware points it at
VECTORS = {
    "SCI": 0xFFD6, "SPIE": 0xFFD8, "PAII": 0xFFDA, "PAOVI": 0xFFDC, "TOI": 0xFFDE,
    "OC5": 0xFFE0, "OC4": 0xFFE2, "OC3": 0xFFE4, "OC2": 0xFFE6, "OC1": 0xFFE8,
    "IC3": 0xFFEA, "IC2": 0xFFEC, "IC1": 0xFFEE, "RTI": 0xFFF0, "IRQ": 0xFFF2,
    "XIRQ": 0xFFF4, "SWI": 0xFFF6, "IOP": 0xFFF8, "COP": 0xFFFA, "CME": 0xFFFC,
    "RESET": 0xFFFE,
}
EXPECTED_HANDLERS = {
    "SCI": "Interrupt_RealTime", "SPIE": "Interrupt_RealTime",
    "PAII": "Interrupt_PulseAccumulatorInputEdge", "PAOVI": "Interrupt_PulseAccumulatorOverflow",
    "TOI": "Interrupt_RealTime", "OC5": "InterruptVector_DwellTimer",
    "OC4": "Interrupt_TimerOutputCapture4", "OC3": "Interrupt_TimerOutputCapture3",
    "OC2": "InterruptVector_TimerOC2_Wastegate", "OC1": "Interrupt_TimerOutputCapture1",
    "IC3": "Interrupt_TimerInputCapture3", "IC2": "InterruptVector_SpeedometerSignal",
    "IC1": "InterruptVector_DistributorSignal", "RTI": "Interrupt_RealTime",
    "IRQ": "InterruptVector_PIA_Signal", "XIRQ": "Interrupt_XIRQ",
    "SWI": "Interrupt_Software", "IOP": "Interrupt_BadOp", "COP": "Interrupt_COPFail",
    "CME": "Interrupt_SoftwareFail", "RESET": "Interrupt_RealTime",
}
# hardware arbitration, highest priority first (stock HC11 order; COP above all)
PRIORITY = ("COP", "IRQ", "RTI", "TOI", "OC5", "OC4", "OC3", "OC2", "OC1",
            "IC3", "IC2", "IC1", "SPI", "SCI")

CODE_LO, CODE_HI = TSMEC_V19.need_window("rom").start, 0xFEA0   # image start .. before vectors/copyright
RTI_RATES = (8192, 16384, 32768, 65536)  # E cycles per RTR setting: 4.1/8.2/16.4/32.8 ms


class HardwareError(RuntimeError):
    """The board model caught something silicon would not survive silently."""


@dataclass
class _Frame:
    vector: str
    returns_to: int        # SP value the handler's rti must restore
    at_t: int              # E cycles when the interrupt was taken


@dataclass
class ChipStats:
    steps: int = 0
    interrupts: dict = field(default_factory=dict)      # vector -> dispatch count
    oc_fires: list = field(default_factory=lambda: [[0, -1, 1 << 30, 0, 0] for _ in range(5)])
    # per OC: [fires, last fire tick, min period, max period, period sum] in ticks


class Chip:
    """The ECU board around a `hc11mini.CPU`. Typical use:

        fw = Firmware(asm, cal)
        chip = Chip(fw.image, fw.symbols)
        chip.validate_vectors()
        chip.feed_ad(1, 0xC2)                       # battery sense
        chip.dist_train(rpm=700); chip.speedo_train(mph=30)
        times = chip.run_loops(fw.addr("MainProgramLoop"), loops=200)
    """

    def __init__(self, image: bytes, symbols: dict[str, int] | None = None,
                 *, strict: bool = True):
        self.cpu = CPU(bytes(image))
        self.symbols = dict(symbols or {})
        self.strict = strict                    # a COP trip raises in strict mode
        self.events: list[tuple[int, str, str]] = []    # (E cycles, kind, detail)

        # clock and timer
        self.t = 0                              # elapsed E cycles (E = 2 MHz)
        self.e_hz = 2_000_000
        self.pr = 2                             # TMSK2 PR bits: /8 -> 4 us per tick
        self.ticks = 0                          # absolute ticks; TCNT is this & 0xFFFF
        self.toc = [0xFFFF] * 5
        self.tic = [0xFFFF] * 3
        self.tctl1 = 0
        self.tctl2 = 0x3F                       # reset: capture both edges on IC1-IC3 (inferred)
        self.tmsk1 = self.tflg1 = 0
        self.tmsk2 = self.tflg2 = 0
        self.pactl = 0
        self.pacnt = 0
        self.oc1m = self.oc1d = 0
        self.porta_out = 0                      # OC-driven pins and PA7
        self.porta_in = 0                       # PA2 distributor, PA1 speedo levels
        self._rti_next = 0

        # A/D
        self.ad = [0x80] * 8                    # harness-fed channel counts
        self.adr = [0xFF] * 4
        self.adctl = 0
        self.ad_next = None                     # E cycles when the running scan completes

        # SCI
        self.scsr = TDRE | TC_TX
        self.sccr2 = 0
        self.baud = 0
        self.tx_end = None
        self.tx_byte = 0
        self.rx_byte = None
        self.serial_log: list[int] = []

        # COP
        self.option = 0
        self.cop_count = 0
        self.cop_arm = 0
        self.cop_pending = False

        # ports
        self.pia = {a: 0 for a in PIA1 + PIA2}
        self.pia1_a_in = self.pia1_b_in = 0
        # PIA2 port B bits 2:0 are the ignition-coil / injector driver sense
        # lines; the real boot only passes when they read non-zero (pulled up
        # at key-on), so that is the default. See SetupSystemRegisters.
        self.pia2_a_in = 0
        self.pia2_b_in = 0x07
        self.switches = 0x00
        # MC6821 view of the PIAs: DDR vs output register picked by CR bit 2,
        # inputs read the pins. Off by default: the legacy combined view
        # (latch OR pins) is what the boot-level tests were written against.
        self.pia_ddr_model = False
        self.pia_ddr = {a: 0 for a in PIA1 + PIA2}

        # interrupt machinery
        self.irq_line = False
        self.frames: list[_Frame] = []
        self.stats = ChipStats()
        self.watches: dict[int, str] = {}       # address -> label, first arrival recorded
        self.watch_hits: list[tuple[int, str, int]] = []

        # stimulus: heap of (E cycles, seq, callable) plus regenerating trains
        self._events: list = []
        self._seq = 0
        self._trains: list = []                 # [next_fire_t, generator, period]
        self._last_dt = 0
        self._wire()

    # ---------------------------------------------------------------- wiring
    def _wire(self):
        io_r, io_w = self.cpu.io_read, self.cpu.io_write

        io_r[TCNT_HI] = lambda: (self.tcnt >> 8) & 0xFF
        io_r[TCNT_LO] = lambda: self.tcnt & 0xFF

        for i, base in enumerate((TOC1, TOC2, TOC3, TOC4, TOC5)):
            io_r[base] = lambda i=i: self.toc[i] >> 8
            io_r[base + 1] = lambda i=i: self.toc[i] & 0xFF
            io_w[base] = lambda v, i=i: self._set_toc_byte(i, True, v)
            io_w[base + 1] = lambda v, i=i: self._set_toc_byte(i, False, v)
        for i, base in enumerate((TIC1, TIC2, TIC3)):
            io_r[base] = lambda i=i: self.tic[i] >> 8
            io_r[base + 1] = lambda i=i: self.tic[i] & 0xFF
        io_r[TCTL1], io_w[TCTL1] = lambda: self.tctl1, lambda v: self._store("tctl1", v)
        io_r[TCTL2], io_w[TCTL2] = lambda: self.tctl2, lambda v: self._store("tctl2", v)
        io_r[TMSK1], io_w[TMSK1] = lambda: self.tmsk1, lambda v: self._store("tmsk1", v)
        io_r[TFLG1], io_w[TFLG1] = lambda: self.tflg1, lambda v: self._clear("tflg1", v)
        io_r[TMSK2], io_w[TMSK2] = lambda: self.tmsk2, lambda v: self._store("tmsk2", v)
        io_r[TFLG2], io_w[TFLG2] = lambda: self.tflg2, lambda v: self._clear("tflg2", v)
        io_r[PACTL], io_w[PACTL] = lambda: self.pactl, lambda v: self._store("pactl", v)
        io_r[PACNT], io_w[PACNT] = lambda: self.pacnt, lambda v: self._store("pacnt", v)
        io_r[CFORC] = lambda: 0
        io_w[CFORC] = self._force_compare
        io_r[OC1M], io_w[OC1M] = lambda: self.oc1m, lambda v: self._store("oc1m", v)
        io_r[OC1D], io_w[OC1D] = lambda: self.oc1d, lambda v: self._store("oc1d", v)

        io_r[PORTA] = lambda: (self.porta_out & 0xF8) | (self.porta_in & 0x07)
        io_w[PORTA] = lambda v: self._store("porta_out", v & 0xF8)

        for base in (0x1028, 0x1029, 0x102A):   # SPI block: stored, no behaviour
            io_r[base] = lambda a=base: self.cpu.m[a]
            io_w[base] = lambda v, a=base: self.cpu.m.__setitem__(a, v & 0xFF)
        io_r[BAUD], io_w[BAUD] = lambda: self.baud, lambda v: self._store("baud", v)
        io_r[SCCR2], io_w[SCCR2] = lambda: self.sccr2, lambda v: self._store("sccr2", v)
        io_r[SCSR] = lambda: self.scsr
        io_r[SCDR] = self._scdr_read
        io_w[SCDR] = self._scdr_write

        io_r[ADCTL] = self._adctl_read
        io_w[ADCTL] = self._adctl_write
        for i in range(4):
            io_r[ADR1 + i] = lambda i=i: self.adr[i]

        io_r[OPTION], io_w[OPTION] = lambda: self.option, lambda v: self._store("option", v)
        io_w[COPRST] = self._coprst_write
        for a in PIA1 + PIA2:
            io_r[a] = lambda a=a: self._pia_read(a)
            io_w[a] = lambda v, a=a: self._pia_write(a, v)
        io_r[SWITCHES] = lambda: self.switches

    def _store(self, attr, v):
        setattr(self, attr, v & 0xFF)
        if attr in ("tmsk2",):
            self.pr = self.tmsk2 & 0x03

    def _clear(self, attr, v):
        setattr(self, attr, getattr(self, attr) & ~v & 0xFF)

    # ---------------------------------------------------------------- timer
    @property
    def cycles_per_tick(self) -> int:
        """E cycles per timer tick: E = 2 MHz, prescaler /1,/4,/8,/16
        (v19's comment pins /8 at 4 us per tick)."""
        return (1, 4, 8, 16)[self.pr]

    @property
    def us_per_tick(self) -> float:
        return self.cycles_per_tick * 0.5

    @property
    def tcnt(self) -> int:
        return self.ticks & 0xFFFF

    @property
    def us(self) -> float:
        return self.t * 0.5

    def _set_toc_byte(self, i, hi, v):
        if hi:
            self.toc[i] = (self.toc[i] & 0x00FF) | (v & 0xFF) << 8
        else:
            self.toc[i] = (self.toc[i] & 0xFF00) | (v & 0xFF)
        if self.toc[i] == self.tcnt:            # documented guess: fires on that tick
            self._oc_match(i)

    def _oc_match(self, i):
        now = self.tcnt
        self.tflg1 |= OCF[i]
        s = self.stats.oc_fires[i]
        if s[1] >= 0:
            period = (now - s[1]) & 0xFFFF
            s[2] = min(s[2], period)
            s[3] = max(s[3], period)
            s[4] += period
        s[1] = now
        s[0] += 1
        self._oc_pin(i)

    def _oc_pin(self, i):
        """The pin side of a compare, without the flag or the statistics:
        this is all a forced compare does (M68HC11E/D: CFORC never sets OCxF)."""
        if i == 0:                               # OC1 drives pins via OC1M/OC1D
            self.porta_out = (self.porta_out & ~self.oc1m) | (self.oc1d & self.oc1m)
        else:                                    # OC2..OC5: TCTL1 OM/OL on PA6..PA3
            shift = 6 - 2 * (i - 1)
            act = (self.tctl1 >> shift) & 0x03
            pin = 0x40 >> (i - 1)
            if act == 1:
                self.porta_out &= ~pin & 0xFF
            elif act == 2:
                self.porta_out |= pin
            elif act == 3:
                self.porta_out ^= pin

    def _force_compare(self, v):
        for i in range(5):
            if v & (0x80 >> i):
                self._oc_pin(i)

    # ---------------------------------------------------------------- A/D
    def _adctl_read(self):
        return self.adctl | (0x80 if self.ad_ccf_done else 0)

    @property
    def ad_ccf_done(self) -> bool:
        return bool(self.adctl & 0x80)

    def _adctl_write(self, v):
        # bit 7 CCF clears on write; bit 4 SCAN repeats; bit 3 MULT; bit 2
        # selects the channel group (documented guess: v19's 0x10 and 0x14 scan
        # PE0-3 and PE4-7)
        self.adctl = v & 0x7F
        self.ad_next = self.t + 128             # 4 conversions x 32 E cycles

    def _ad_step(self):
        if self.ad_next is None or self.t < self.ad_next:
            return
        group = 4 if self.adctl & 0x04 else 0
        self.adr = self.ad[group:group + 4]
        self.adctl |= 0x80
        self.ad_next = self.ad_next + 128 if self.adctl & 0x10 else None

    # ---------------------------------------------------------------- SCI
    def _scdr_read(self):
        b = self.rx_byte if self.rx_byte is not None else 0
        self.rx_byte = None
        self.scsr &= ~(RDRF | 0x0E) & 0xFF      # reading data clears RDRF and the errors
        return b

    def _scdr_write(self, v):
        self.tx_byte = v & 0xFF
        self.scsr &= ~TDRE & 0xFF
        self.tx_end = self.t + self._byte_time()

    def _byte_time(self) -> int:
        rate = 62500 if self.baud == 0x01 else 7812
        return int(11 * self.e_hz / rate)

    def feed_serial(self, byte: int, *, errors: int = 0):
        """A byte arriving on the DRB/logger line (errors: OR|NF|FE bits)."""
        self.rx_byte = byte & 0xFF
        self.scsr = (self.scsr | RDRF | errors) & 0xFF

    def _sci_step(self):
        if self.tx_end is not None and self.t >= self.tx_end:
            self.serial_log.append(self.tx_byte)
            self.tx_end = None
            self.scsr |= TDRE | TC_TX

    @property
    def sci_irq(self) -> bool:
        s, e = self.scsr, self.sccr2
        return bool((s & TDRE and e & 0x80) or (s & TC_TX and e & 0x40)
                    or (s & RDRF and e & 0x20))

    # ---------------------------------------------------------------- COP
    def _coprst_write(self, v):
        if v == 0x55:
            self.cop_arm = 1
        elif v == 0xAA and self.cop_arm == 1:
            self.cop_arm = 0
            self.cop_count = 0

    @property
    def cop_timeout(self) -> int:
        """E cycles; CR = 01 (what v19 programs) is the ~65 ms window."""
        return 32768 << (2 * (self.option & 0x03))

    def _cop_step(self):
        self.cop_count += self._last_dt
        if self.cop_count >= self.cop_timeout:
            self.cop_count = 0
            self.cop_pending = True
            self.events.append((self.t, "cop_trip",
                                f"after {self.cop_timeout * 0.5:.0f} us un-armed"))
            if self.strict:
                raise HardwareError(f"COP watchdog tripped after "
                                    f"{self.cop_timeout * 0.5:.1f} us of simulated time")

    # ---------------------------------------------------------------- PIA
    def _pia_read(self, a):
        pins = (self.pia1_a_in, 0, self.pia1_b_in, 0) if a < 0x5000 \
            else (self.pia2_a_in, 0, self.pia2_b_in, 0)
        if not self.pia_ddr_model or (a & 1):
            return (self.pia[a] | pins[a & 3]) & 0xFF if not (a & 1) else self.pia[a]
        if not self.pia[a | 1] & 0x04:             # CR bit 2 clear: DDR is mapped
            return self.pia_ddr[a]
        ddr = self.pia_ddr[a]
        return ((self.pia[a] & ddr) | (pins[a & 3] & ~ddr)) & 0xFF

    def _pia_write(self, a, v):
        if self.pia_ddr_model and not (a & 1) and not self.pia[a | 1] & 0x04:
            self.pia_ddr[a] = v & 0xFF
        else:
            self.pia[a] = v & 0xFF

    # ---------------------------------------------------------------- interrupts
    def set_vector(self, name: str, target: int):
        """Point a vector somewhere else; the corruption tests use this."""
        a = VECTORS[name]
        self.cpu.m[a] = (target >> 8) & 0xFF
        self.cpu.m[a + 1] = target & 0xFF

    def _vector_target(self, name: str) -> int:
        a = VECTORS[name]
        return self.cpu.m[a] << 8 | self.cpu.m[a + 1]

    def validate_vectors(self):
        """Every vector must land inside the code region and where the firmware's
        symbol table says. Raises HardwareError naming the vector."""
        for name in VECTORS:
            t = self._vector_target(name)
            want = self._expected_handler(name)
            if want is not None and t != want:
                raise HardwareError(f"{name} vector at ${VECTORS[name]:04X} points to "
                                    f"${t:04X}, expected {EXPECTED_HANDLERS[name]} at ${want:04X}")
            if not CODE_LO <= t < CODE_HI:
                raise HardwareError(f"{name} vector at ${VECTORS[name]:04X} points to "
                                    f"${t:04X}, outside the code region")

    def _expected_handler(self, name: str) -> int | None:
        low = {k.lower(): v for k, v in self.symbols.items()}
        return low.get(EXPECTED_HANDLERS[name].lower())

    def _pending(self) -> str | None:
        req = self.tflg1 & self.tmsk1
        req2 = self.tflg2 & self.tmsk2
        flags = {
            "IRQ": self.irq_line, "RTI": req2 & RTIF, "TOI": req2 & TOF,
            "OC5": req & OC5F, "OC4": req & OC4F, "OC3": req & OC3F,
            "OC2": req & OC2F, "OC1": req & OC1F,
            "IC3": req & IC3F, "IC2": req & IC2F, "IC1": req & IC1F,
            "SCI": self.sci_irq, "COP": self.cop_pending, "SPI": False,
        }
        for name in PRIORITY:
            if flags[name]:
                return name
        return None

    def _dispatch(self, name: str):
        c = self.cpu
        target = self._vector_target(name)
        want = self._expected_handler(name)
        if want is not None and target != want:
            raise HardwareError(f"{name} vector at ${VECTORS[name]:04X} points to "
                                f"${target:04X}, expected {EXPECTED_HANDLERS[name]} at ${want:04X}")
        if not CODE_LO <= target < CODE_HI:
            raise HardwareError(f"{name} vector at ${VECTORS[name]:04X} points to "
                                f"${target:04X}, outside the code region")
        for v in (c.pc & 0xFF, c.pc >> 8, c.y & 0xFF, c.y >> 8,
                  c.x & 0xFF, c.x >> 8, c.a, c.b, c.ccr()):
            c.push8(v)
        c.i = 1
        self.frames.append(_Frame(name, c.sp + 9, self.t))
        c.pc = target
        self.t += 12                            # the stacking itself costs 12 E cycles
        self.stats.interrupts[name] = self.stats.interrupts.get(name, 0) + 1
        self.cop_pending = False

    # ---------------------------------------------------------------- stimulus
    def at(self, t_us: float, fn):
        """Run fn() when the simulated clock reaches t_us microseconds."""
        self._seq += 1
        heapq.heappush(self._events, (int(t_us * 2), self._seq, fn))

    def set_tick_rate(self, prescaler: int):
        """Timer prescaler 0..3: /1, /4, /8, /16 (v19 runs /8 = 4 us/tick)."""
        self.tmsk2 = (self.tmsk2 & ~0x03) | (prescaler & 0x03)
        self.pr = prescaler & 0x03

    def schedule_oc(self, index: int, at_us: float):
        """Load compare register `index` (0 = OC1) with the TCNT value that the
        timer reaches at `at_us` microseconds. The compare goes through the
        same path as a firmware TOCx write, so a value landing on the current
        TCNT fires that tick (the documented guess)."""
        self._advance_to_us(at_us)
        v = int(at_us / self.us_per_tick) & 0xFFFF
        self._set_toc_byte(index, True, v >> 8)
        self._set_toc_byte(index, False, v & 0xFF)

    def feed_ad(self, channel: int, value: int):
        self.ad[channel & 7] = value & 0xFF

    def set_dist_sync(self, level: bool):
        """The distributor window-blade (cam sync) line, bit 5 of the switch
        port (swp_DistSync): high while the window blade is in the sensor."""
        self.switches = (self.switches | 0x20) if level else (self.switches & ~0x20) & 0xFF

    def dist_pulse(self, rising: bool):
        """One edge of the distributor reference signal (the IC1 path for rpm)."""
        self.porta_in = (self.porta_in | 0x04) if rising else (self.porta_in & ~0x04) & 0xFF
        self._ic_edge(0, IC1F, rising)

    def speedo_pulse(self, rising: bool):
        """One edge of the vehicle-speed sensor (the IC2 path)."""
        self.porta_in = (self.porta_in | 0x02) if rising else (self.porta_in & ~0x02) & 0xFF
        self._ic_edge(1, IC2F, rising)

    def ic3_pulse(self, rising: bool):
        """One edge on IC3 (the knock/tach-side capture; the exact signal on
        this ECU is not proven, so the name stays neutral)."""
        self._ic_edge(2, IC3F, rising)

    def _ic_edge(self, i, flag, rising):
        edges = (self.tctl2 >> (4 - 2 * i)) & 0x03
        if {0: False, 1: rising, 2: not rising, 3: True}[edges]:
            self.tic[i] = self.tcnt
            self.tflg1 |= flag

    def dist_train(self, rpm: float):
        """Distributor edges at `rpm`: one blade window per cam revolution
        (two crank revolutions), the window a quarter period wide."""
        period = 2_000_000 * 120.0 / rpm        # E cycles per cam revolution
        blade = period / 4.0
        self._add_train(period, lambda t: [(t, True), (t + blade, False)],
                        lambda edge: (lambda: self.dist_pulse(edge)))

    def speedo_train(self, mph: float):
        """Vehicle-speed sensor edges at roughly `mph` (rate is a guess; see
        the module docstring)."""
        period = 2_000_000 / (mph * 1.5)
        self._add_train(period, lambda t: [(t, True), (t + period / 2, False)],
                        lambda edge: (lambda: self.speedo_pulse(edge)))

    def _add_train(self, period, pairs_of, make_fn):
        self._trains.append([self.t, pairs_of, make_fn, period])

    def _pump_trains(self):
        horizon = self.t + 4 * 65536 * 64       # stay ahead of the timer for a while
        for tr in self._trains:
            while tr[0] < horizon:
                for t, edge in tr[1](tr[0]):
                    self.at(t * 0.5, tr[2](edge))
                tr[0] += tr[3]

    # ---------------------------------------------------------------- run loop
    def _advance(self, dt: int):
        self._last_dt = dt
        self.t += dt
        now = self.t // self.cycles_per_tick
        if now != self.ticks:
            old = self.ticks
            self.ticks = now
            if (old & 0xFFFF) > (now & 0xFFFF):
                self.tflg2 |= TOF
            span = now - old
            for i in range(5):
                # the compare is the roll-ONTO the toc tick: 0 < delta <= span.
                # delta == 0 is the tick this toc already fired on (the handler
                # has not re-armed it yet) and must not fire a second time.
                delta = (self.toc[i] - old) & 0xFFFF
                if 0 < delta <= span:
                    self._oc_match(i)
        self._ad_step()
        self._sci_step()
        self._cop_step()
        if self.t >= self._rti_next:
            # RTR1:0 = 00 is the fastest rate (4.1 ms), not "off": the real-time
            # flag always runs, only RTII (TMSK2 bit 6) decides if it interrupts
            self.tflg2 |= RTIF
            self._rti_next = self.t + RTI_RATES[self.pactl & 0x03]
        while self._events and self._events[0][0] <= self.t:
            _, _, fn = heapq.heappop(self._events)
            fn()
        if not self._events:
            self._pump_trains()                # regenerating stimulus: refill the heap

    def _advance_to_us(self, t_us: float):
        target = int(t_us * 2)
        while self.t < target:
            self._advance(min(32, target - self.t))

    def run_steps(self, steps: int, *, start: int | None = None) -> int:
        """Run up to `steps` instruction boundaries from `start` (default: the
        CPU stays wherever it is). Returns the steps taken. Raises
        HardwareError on unknown opcode, bad vector, or a handler whose rti
        does not restore the stacked state."""
        c = self.cpu
        if start is not None:
            c.pc = start
        taken = 0
        while taken < steps:
            pc = c.pc
            if not CODE_LO <= pc < CODE_HI:
                raise HardwareError(f"pc ${pc:04X} left the code region")
            if pc in self.watches:
                self.watch_hits.append((self.t, self.watches[pc], pc))
                del self.watches[pc]
            will_rti = c.m[pc] == 0x3B
            try:
                before = c.cycles
                c.step()
            except NotImplementedError as e:
                raise HardwareError(f"unknown opcode at ${pc:04X} ({e})") from None
            self._advance(c.cycles - before)
            if len(c.writes) > 8192:            # the write log is diagnostic only
                del c.writes[:4096]
            if will_rti:
                if not self.frames:
                    raise HardwareError(f"rti at ${pc:04X} with no interrupt frame")
                fr = self.frames[-1]
                if c.sp != fr.returns_to:
                    raise HardwareError(
                        f"{fr.vector} handler did not restore the stacked state: "
                        f"sp ${c.sp:04X} after rti, expected ${fr.returns_to:04X}")
                self.frames.pop()
            if c.i == 0 or self.cop_pending:
                name = self._pending()
                if name:
                    self._dispatch(name)
            taken += 1
        self.stats.steps += taken
        return taken

    def run_us(self, us: float, *, start: int | None = None):
        """Run until `us` more simulated microseconds have elapsed."""
        target = self.t + int(us * 2)
        while self.t < target:
            self.run_steps(min(2048, max(1, (target - self.t) // 8)))

    def run_loops(self, loop_addr: int, loops: int, *, end_addr: int | None = None,
                  max_steps_per_pass: int = 500_000) -> tuple[list[float], list[float]]:
        """Run `loops` passes of the main loop. Returns (periods, bodies):
        the time from one arrival at loop_addr to the next, and, when end_addr
        is given, the arrival-to-end_addr span (the loop body before the
        wait-for-next-slot spin). Both in microseconds."""
        periods: list[float] = []
        bodies: list[float] = []
        last = None
        for _ in range(loops):
            steps = 0
            while self.cpu.pc != loop_addr:
                self.run_steps(1)
                steps += 1
                if steps > max_steps_per_pass:
                    raise HardwareError(f"no main-loop pass within {steps} steps")
            now = self.t
            if last is not None:
                periods.append((now - last) * 0.5)
            if end_addr is not None:
                body_t = now
                while self.cpu.pc != end_addr:
                    self.run_steps(1)
                    steps += 1
                    if steps > 2 * max_steps_per_pass:
                        raise HardwareError(f"main loop body never reached ${end_addr:04X}")
                bodies.append((self.t - body_t) * 0.5)
            last = now
        return periods, bodies


def boot(chip: Chip, fw, *, rpm: float = 750, mph: float = 30) -> None:
    """Bring the system up the way the car does: the real reset vector, then
    log-like stimuli, then (caller's choice) the main loop."""
    chip.validate_vectors()
    chip.watches[fw.addr("Stop_Routine")] = "Stop_Routine"
    chip.feed_ad(1, 0xC2)          # battery sense, ~13 V equivalent
    chip.feed_ad(2, 0x26)          # O2
    chip.feed_ad(3, 0x30)          # TPS, closed throttle
    chip.feed_ad(4, 0x90)          # coolant, warm
    chip.feed_ad(7, 0x50)          # ambient air
    chip.dist_train(rpm)
    chip.speedo_train(mph)
    chip.run_steps(1, start=chip._vector_target("RESET"))


def proof(chip: Chip, fw, *, loops: int, rpm: float = 750, mph: float = 30) -> dict:
    """The integration proof: boot the real image and run `loops` main-loop
    passes with log-like stimuli, returning what the report needs. Raises
    HardwareError on any unknown opcode or escalation."""
    boot(chip, fw, rpm=rpm, mph=mph)
    main, end = fw.addr("MainProgramLoop"), fw.addr("L1625")
    periods, bodies = chip.run_loops(main, loops, end_addr=end)
    stats = chip.stats
    s = sorted(bodies) or [0.0]
    n = max(1, len(s) - 1)
    oc1 = stats.oc_fires[0]
    upt = chip.us_per_tick
    return {
        "loops": len(bodies),
        "steps": stats.steps,
        "sim_ms": chip.us / 1000,
        "body_us": {"min": s[0], "p50": s[len(s) // 2], "p95": s[int(n * 0.95)],
                    "max": s[-1], "mean": sum(s) / len(s)},
        "period_us": {"min": min(periods), "max": max(periods),
                      "mean": sum(periods) / max(1, len(periods))},
        "oc1": {"fires": oc1[0], "min_us": oc1[2] * upt, "max_us": oc1[3] * upt,
                "mean_us": oc1[4] * upt / max(1, oc1[0] - 1)},
        "interrupts": dict(sorted(stats.interrupts.items())),
        "events": list(chip.events),
        "watch_hits": list(chip.watch_hits),
        "interrupt_counter": chip.cpu.m[0xD6],
    }
