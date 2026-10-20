"""Interrupt-race diagnostics: demonstrate or clear the four lint race candidates.

The shared-state lint (lint.py) flagged four candidate races in T-SMEC v19 that
matter enough to settle by running the firmware, not by reading it (ticket 01 in
.scratch/interrupt-races). For each one this module either DEMONSTRATES the lost
update on the ticket-04 board model (`Chip` running the real image, with the
interrupt injected at an exact instruction boundary) or CLEARS it with a
machine-checked reachable-window argument. Nothing here changes firmware
behaviour: the injections exist only inside the demonstration runs.

Candidates
----------
1. `KeyOnOrEngineRunningTime`: main's inc at $CB8A (IncrementLoopCounters_MM)
   against the DistributorSignal ISR's zeroing store at $BC55 (the start-to-run
   transition). CONFIRMED: the reset-to-zero is clobbered by main's in-flight
   increment when the edge lands in the cmpa/inc guard window; the run-time
   counter reads one tick ($2.74 s) instead of zero after the transition.
2. `Pattern_SparkCut`: LaunchControl_MM's `bset #bit_all` at $D337 against the
   spark-cut rotation in the distributor ISR (`rol` at $D386, table reload
   `stab` at $D3CC). CONFIRMED: an edge landing in the clr/bset window of an
   Off pass leaves {counter = base, pattern = $FF}, a state no serialised
   execution produces; the reloaded pattern is erased before its first
   rotation and every cut it encoded is lost until the next reload.
3. `EngineRpm_HB` / `InjectorPulsewidth_HB` / `DwellTime_HB` two-writer pattern.
   The torn-half-word theory is CLEARED: every store and every cross-context
   read of these words is a single instruction, and the interrupt hardware (and
   this model) only takes interrupts at instruction boundaries, so no store or
   word load can be split. The real defect is word-granular:
   `InjectorPulsewidth_HB` has genuine two-writer lost updates (main's cranking
   `std` at $AB53 against the ISR's transition zeroing at $BC59/$BC5B),
   CONFIRMED with the ISR's reset erased by the stale store. `EngineRpm_HB` and
   `DwellTime_HB` have no interrupt-context writer at all (cleared).
4. OC1's post-cli flag RMWs (BitFlags_56/47/AIS) against the Speedometer and
   Distributor ISRs. CLEARED: every flagged access is one bset/bclr/inc
   instruction, and every opponent handler runs fully I-masked (no cli anywhere
   in the speedo, distributor, dwell, OC2 or PIA handlers), so neither side of
   any pair can ever be split. An exhaustive boundary sweep around the driven
   BitFlags_56 pair ($9062 bclr, $9069 bset; a speedo edge injected at every
   instruction boundary of the exposed window) loses no bit.

Interpreter note
----------------
The copy of hc11mini.py in this tree predates ticket 04's interpreter hooks:
`rti`, `fdiv`, `idiv`, `cpd`, `tap`, `jmp ind,X`, the 1A/CD prefix pages,
`ccr()` and the `io_write` hook are all missing, so `hardware.Chip` cannot run
the image as shipped (tests/test_hardware_model.py fails at its first test).
This module does not touch that file: it subclasses CPU with exactly the hooks
ticket 04's own tests pin down (semantics and flag behaviour copied from those
tests) and installs it into hardware.py's namespace. If the tree's interpreter
is ever completed, the guard stops installing the subclass and nothing here
changes.

Determinism: every demonstration is open-loop. There is no randomness, no wall
clock and no search; the same calls replay the same instruction stream. Timer
trains are left off for the surgical runs, so the only interrupts are the ones
the demonstration injects.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from ..cal.parser import CalFile
from . import hardware
from . import lint
from .decode import decode
from .firmware import Firmware
from .hc11mini import CPU
from .hardware import Chip, IC1F, IC2F, OC1F

FIX = Path(os.environ.get("TSMEC_FIXTURES") or Path(__file__).parents[3] / "tests" / "fixtures")

# ---- the candidates, named as the ticket names them
CANDIDATE_1 = "candidate-1-keyon-engine-running-time"
CANDIDATE_2 = "candidate-2-pattern-sparkcut"
CANDIDATE_3 = "candidate-3-word-two-writer"
CANDIDATE_4 = "candidate-4-oc1-flag-rmws"

CONFIRMED = "CONFIRMED"
CLEARED = "CLEARED"
CONTROL = "control"

# RAM the demonstrations watch, with the firmware's own symbol names
KEY_ON = 0x7F                  # KeyOnOrEngineRunningTime
COUNTER_MAIN_LOOP = 0x80       # Counter_MainLoop
PATTERN_SPARK_CUT = 0xD2       # Pattern_SparkCut
COUNTER_SPARK_CUT = 0xD3       # Counter_SparkCut
TURBO_FLAGS = 0xD5             # Turbonator_Flags (Turbonator_AllowSpark = $02)
INJECTOR_PW = 0x5B             # InjectorPulsewidth_HB (word: 0x5B:0x5C)
ENGINE_RPM = 0x5D              # EngineRpm_HB (word: 0x5D:0x5E)
DWELL_TIME = 0xAC              # DwellTime_HB (word: 0xAC:0xAD)
BITFLAGS_56 = 0x56
BITFLAGS_47 = 0x47
BITFLAGS_AIS = 0x0C
BITFLAGS_54 = 0x54             # b54_FuelEngineNotRunning = $80, b54_Starting = $10
BITFLAGS_55 = 0x55             # b55_SearchBladeEndRef_INSYNC = $08
BITFLAGS_51 = 0x51             # b51_SparkEngineNotRunning = $80
FALLING_PW = 0x4A              # DistributorFallingEdgePulsewidth_HB (word)
LAST_FALLING = 0x4D            # LastDistributorFallingEdgeTime (word)
OVERFLOWS_BETWEEN_PULSES = 0x49

# the ISR sites the candidates race against, and the main-side flagged accesses
ISR_KEY_ON_ZERO = 0xBC55       # staa $7F (A=0): the reset candidate 1 races with
ISR_INJ_PW_STD = 0xBBDB        # std $5B: the ISR's fresh running pulsewidth (rising edge)
ISR_SPARK_CUT_RELOAD = 0xD3CC  # stab $D2, the ISR's table reload
MAIN_KEY_ON_INC = 0xCB8A       # inc $7F (the lint finding)
MAIN_SPARK_CUT_BSET = 0xD337   # bset $D2,#bit_all (the lint finding)
MAIN_INJ_PW_STD = 0xAB53       # std $5B (the lint finding)

# the lint findings the four candidates cover, keyed like the baseline entries
FINDING_1 = ("IncrementLoopCounters_MM", "0xCB8A", "KeyOnOrEngineRunningTime", "read-modify-write")
FINDING_2 = ("LaunchControl_MM", "0xD337", "Pattern_SparkCut", "read-modify-write")
FINDING_3A = ("CALCULATE_RPM_SPEED_AND", "0xCBC0", "EngineRpm_HB", "16-bit write")
FINDING_3B = ("CALCULATE_RPM_SPEED_AND", "0xCBD2", "EngineRpm_HB", "16-bit write")
FINDING_3C = ("CalculateInjectorPulsewidthForStarting_MM", "0xAB53", "InjectorPulsewidth_HB", "16-bit write")
FINDING_3D = ("CalculateSparkAdvance_MM", "0xC3DD", "DwellTime_HB", "16-bit write")
FINDING_4 = tuple(("Interrupt_TimerOutputCapture1", addr, var, "read-modify-write")
                  for addr, var in (("0x9062", "BitFlags_56"), ("0x9069", "BitFlags_56"),
                                    ("0x9087", "BitFlags_56"), ("0x90C1", "BitFlags_56"),
                                    ("0x90C4", "BitFlags_47"), ("0x90C9", "BitFlags_56"),
                                    ("0x90F2", "BitFlags_AIS"), ("0x9155", "BitFlags_47")))

VERDICTS: dict[str, str] = {
    CANDIDATE_1: CONFIRMED,
    CANDIDATE_2: CONFIRMED,
    CANDIDATE_3: CONFIRMED,      # for InjectorPulsewidth_HB; the EngineRpm/DwellTime
    CANDIDATE_4: CLEARED,        # halves and the tear mechanism are cleared, see below
}

# the test ids that carry each verdict (tests/test_race_candidates.py)
VERDICT_TESTS = {
    CANDIDATE_1: "test_candidate1_keyon_reset_is_clobbered_by_the_inflight_inc",
    CANDIDATE_2: "test_candidate2_off_pass_erases_the_isr_reloaded_cut_pattern",
    CANDIDATE_3: "test_candidate3_stale_cranking_store_erases_the_isr_running_pulsewidth",
    CANDIDATE_4: "test_candidate4_oc1_flag_rmws_lose_no_bit",
}

# one-line evidence per annotated baseline finding
FINDING_EVIDENCE = {
    FINDING_1: "demonstrated: edge in the $CB86..$CB8A guard window; the ISR's "
               "reset-to-zero is undone by main's inc (after=1, control=0)",
    FINDING_2: "demonstrated: edge in the $D334..$D337 clr/bset window erases the "
               "ISR's reloaded pattern; poisoned {counter=base, pattern=$FF}",
    FINDING_3A: "cleared: sole writer is main (instruction-exact writer census); "
                "no interrupt-context write, no split access, word stores atomic",
    FINDING_3B: "cleared: as 0xCBC0; the second std is the same main-side routine",
    FINDING_3C: "demonstrated: rising edge inside the cranking calc; the ISR's "
                "running pulsewidth ($BBDB std) is erased by main's stale store",
    FINDING_3D: "cleared: sole writer is main; the ISR only reads it (word-atomic)",
}


def verdicts_sidecar() -> dict:
    """The verdicts sidecar for lint_baseline.json, as a dict (the file is
    lint_baseline_verdicts.json next to this module). Keyed by
    routine|addr|var|kind, the same identity as a baseline finding. Candidate 3
    splits: the InjectorPulsewidth finding is CONFIRMED (the word-granular lost
    update), the EngineRpm and DwellTime findings are CLEARED (single writer,
    no interrupt-context writer at all)."""
    split3 = {FINDING_3A: CLEARED, FINDING_3B: CLEARED, FINDING_3C: CONFIRMED,
              FINDING_3D: CLEARED}
    verdicts = {}
    for key in (FINDING_1, FINDING_2, FINDING_3A, FINDING_3B, FINDING_3C, FINDING_3D):
        routine, addr, var, kind = key
        candidate = (CANDIDATE_1 if key == FINDING_1
                     else CANDIDATE_2 if key == FINDING_2
                     else CANDIDATE_3)
        verdicts["|".join(key)] = {
            "candidate": candidate,
            "verdict": split3.get(key, VERDICTS[candidate]),
            "test": VERDICT_TESTS[candidate],
            "evidence": FINDING_EVIDENCE[key],
        }
    for key in FINDING_4:
        routine, addr, var, kind = key
        verdicts["|".join(key)] = {
            "candidate": CANDIDATE_4,
            "verdict": CLEARED,
            "test": VERDICT_TESTS[CANDIDATE_4],
            "evidence": "cleared: one bset/bclr/inc instruction, every opponent "
                        "handler fully I-masked, 18-boundary sweep lost nothing",
        }
    return {
        "note": "verdicts sidecar for lint_baseline.json, written by the "
                "interrupt-races ticket; the baseline itself is untouched. "
                "Keyed by routine|addr|var|kind. See tests/race_candidates_report.md",
        "candidates": dict(VERDICTS),
        "verdicts": verdicts,
    }


# ===================================================================== interpreter
# The ticket-04 hooks this tree's hc11mini.py predates. Semantics follow the
# M68HC11E/D instruction table; the flag details are the ones ticket 04's own
# tests (tests/test_hardware_model.py) pin down.

def _flag_byte(c: CPU) -> int:
    return ((c.c & 0x01) | ((c.v & 1) << 1) | ((c.z & 1) << 2) | ((c.n & 1) << 3)
            | ((c.i & 1) << 4) | ((c.h & 1) << 5) | (1 << 6) | (1 << 7))


def _set_flags(c: CPU, byte: int) -> None:
    c.c = byte & 1
    c.v = (byte >> 1) & 1
    c.z = (byte >> 2) & 1
    c.n = (byte >> 3) & 1
    c.i = (byte >> 4) & 1
    c.h = (byte >> 5) & 1


class _Interpreter(CPU):
    """The tree's CPU plus the system-level hooks ticket 04 specifies."""

    CYCLES = {**CPU.CYCLES,
              ("x", 0x02): 41,      # idiv
              ("x", 0x03): 41,      # fdiv
              ("x", 0x06): 2,       # tap
              ("x", 0x3B): 12}      # rti

    def __init__(self, rom):
        super().__init__(rom)
        self.io_write = {}

    def ccr(self) -> int:
        return _flag_byte(self)

    def wr(self, a, v):
        a &= 0xFFFF
        v &= 0xFF
        self.writes.append((a, v))
        hook = self.io_write.get(a)
        if hook is not None:
            hook(v)
        if a < 0x8000:
            self.m[a] = v

    def step(self):
        op = self.m[self.pc]
        if op in (0x02, 0x03, 0x06):
            self.pc = (self.pc + 1) & 0xFFFF
            self.cycles += self.CYCLES[("x", op)]
            if op == 0x02:                      # idiv: D/X -> X, remainder -> D
                if self.x == 0:
                    self.x, self.c, self.v = 0xFFFF, 1, 1
                else:
                    r = self.d()
                    q, rem = divmod(r, self.x)
                    self.x = q
                    self.a, self.b = rem >> 8, rem & 0xFF
                    self.nz16(self.x)
                    self.c = self.v = 0
            elif op == 0x03:                    # fdiv: D*65536/X -> X, remainder -> D
                num = self.d() << 16
                if self.x == 0:
                    self.c, self.x = 1, 0xFFFF
                    self.nz16(self.x)
                elif self.d() >= self.x:
                    self.v, self.x, self.c = 1, 0xFFFF, 0
                    self.nz16(self.x)
                else:
                    q, rem = divmod(num, self.x)
                    self.x = q
                    self.a, self.b = rem >> 8, rem & 0xFF
                    self.nz16(self.x)
                    self.c = self.v = 0
            else:                               # tap: CCR <- A
                _set_flags(self, self.a)
            return
        if op == 0x3B:                          # rti: pull CCR,B,A,X,Y,PC
            self.pc = (self.pc + 1) & 0xFFFF
            self.cycles += self.CYCLES[("x", 0x3B)]
            _set_flags(self, self.pull8())
            self.b = self.pull8()
            self.a = self.pull8()
            self.x = (self.pull8() << 8) | self.pull8()
            self.y = (self.pull8() << 8) | self.pull8()
            self.pc = (self.pull8() << 8) | self.pull8()
            return
        if op in (0x1A, 0xCD):                  # the assembler's 1A/CD prefix pages
            second = self.m[(self.pc + 1) & 0xFFFF]
            if op == 0x1A and second in (0x83, 0x93, 0xA3, 0xB3):   # cpd
                self.pc = (self.pc + 2) & 0xFFFF
                self.cycles += {0x83: 5, 0x93: 6, 0xA3: 7, 0xB3: 7}[second]
                if second in (0x83, 0xB3):
                    v = (self.f8() << 8) | self.f8()
                elif second == 0x93:
                    a = self.f8()
                    v = (self.m[a] << 8) | self.m[(a + 1) & 0xFFFF]
                else:
                    a = (self.x + self.f8()) & 0xFFFF
                    v = self.rd(a) << 8 | self.rd((a + 1) & 0xFFFF)
                dd = self.d()
                r = (dd - v) & 0xFFFF
                self.c = int(v > dd)
                self.v = int(((dd ^ v) & (dd ^ r) & 0x8000) != 0)
                self.nz16(r)                    # compare: D is not stored
                return
            if second == 0xEE:                  # 1A EE = ldy off,X; CD EE = ldx off,Y
                self.pc = (self.pc + 2) & 0xFFFF
                self.cycles += 7
                a = ((self.x if op == 0x1A else self.y) + self.f8()) & 0xFFFF
                w = self.rd(a) << 8 | self.rd((a + 1) & 0xFFFF)
                if op == 0x1A:
                    self.y = w
                else:
                    self.x = w
                self.nz16(w)
                self.v = 0
                return
        if op == 0x6E:                          # jmp ind,X: the jump-table dispatch
            self.pc = (self.pc + 1) & 0xFFFF
            self.cycles += 5
            self.pc = (self.x + self.f8()) & 0xFFFF
            return
        super().step()


_CPU_PATCHED = False


def _ensure_interpreter() -> None:
    """Install the extended interpreter unless the tree's own CPU grew the hooks."""
    global _CPU_PATCHED
    if _CPU_PATCHED:
        return
    if not (hasattr(CPU, "io_write") and hasattr(CPU, "ccr")):
        hardware.CPU = _Interpreter
    _CPU_PATCHED = True


# ===================================================================== the board

_FW: Firmware | None = None


def firmware() -> Firmware:
    """The real firmware assembled with the car's tune (assembled once)."""
    global _FW
    if _FW is None:
        _FW = Firmware(FIX / "T-SMEC_v19.asm", CalFile.load(FIX / "car_3bar.mpt"))
    return _FW


def board(*, loops: int = 2) -> tuple[Firmware, Chip]:
    """A validated board running the real reset code into the main loop, with
    the log-like A/D feeds and no timer trains: the surgical runs want the only
    interrupts to be the ones they inject."""
    _ensure_interpreter()
    fw = firmware()
    chip = Chip(fw.image, fw.symbols)
    chip.validate_vectors()
    chip.feed_ad(1, 0xC2)                 # battery sense, warm-engine feeds like boot()
    chip.feed_ad(2, 0x26)
    chip.feed_ad(3, 0x30)
    chip.feed_ad(4, 0x90)
    chip.feed_ad(7, 0x50)
    chip.run_steps(1, start=chip._vector_target("RESET"))
    chip.run_loops(fw.addr("MainProgramLoop"), loops)
    return fw, chip


def quiet(chip: Chip) -> None:
    """Mask every timer interrupt except the input captures and drop any flag
    the boot left pending, so the injected edges are the only things that can
    dispatch during a demonstration."""
    chip.tmsk1 = IC1F | IC2F              # $06: the IC1/IC2 mask bits (TMSK1 mirrors TFLG1)
    chip.tmsk2 = 0
    chip.tflg1 = 0                        # stale boot flags would dispatch on their own
    chip.tflg2 = 0
    chip.cop_pending = False


# ===================================================================== harness

@dataclass
class Move:
    """One interleaving event, captured as it happened."""
    context: str          # "main" or the interrupt vector name
    pc: int
    what: str             # the instruction mnemonic, or dispatch/boundary
    detail: str = ""
    addr: int | None = None
    old: int | None = None
    new: int | None = None


@dataclass
class RaceTrace:
    candidate: str
    verdict: str
    before: dict[str, int]
    moves: list[Move]
    after: dict[str, int]
    notes: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)     # structured extras (e.g. rotations)

    def as_dict(self) -> dict:
        return {"candidate": self.candidate, "verdict": self.verdict,
                "before": self.before,
                "interleaving": [{"context": m.context, "pc": f"0x{m.pc:04X}", "what": m.what,
                                  **({"detail": m.detail} if m.detail else {}),
                                  **({"addr": f"0x{m.addr:04X}"} if m.addr is not None else {}),
                                  **({"old": m.old, "new": m.new}
                                     if m.old is not None else {})} for m in self.moves],
                "after": self.after, "notes": self.notes, "data": self.data}


def step_to(chip: Chip, pcs: set[int], limit: int = 400_000) -> int:
    """Single-step until the pc is at one of `pcs` (an instruction boundary just
    before that instruction runs). Deterministic: pure open-loop stepping."""
    seen = 0
    while chip.cpu.pc not in pcs:
        chip.run_steps(1)
        seen += 1
        if seen > limit:
            raise RuntimeError(f"never reached {[f'0x{p:04X}' for p in sorted(pcs)]}, "
                               f"stuck at 0x{chip.cpu.pc:04X}")
    return chip.cpu.pc


def run_out(chip: Chip, limit: int = 400_000) -> None:
    """Run until every interrupt frame has returned (the injected handler ran
    to its rti and main resumed at the stacked pc)."""
    seen = 0
    while chip.frames:
        chip.run_steps(1)
        seen += 1
        if seen > limit:
            raise RuntimeError("interrupt handler never returned")


def inject_dist_falling(chip: Chip, *, pw: int) -> None:
    """Capture a distributor falling edge whose measured pulse width will be
    `pw`: the ISR recomputes DistributorFallingEdgePulsewidth from TIC1 minus
    LastDistributorFallingEdgeTime, so Last is back-dated from the captured
    edge. tctl2 is programmed falling-only, the state the ISR itself leaves
    after a rising edge, so the handler takes the falling path."""
    chip.tctl2 = 0x20                     # EDG1 = falling only (bit 4 clear)
    chip.tmsk1 |= IC1F
    chip.dist_pulse(False)
    last = (chip.tic[0] - pw) & 0xFFFF
    chip.cpu.m[LAST_FALLING] = last >> 8
    chip.cpu.m[LAST_FALLING + 1] = last & 0xFF


def watch_writes(chip: Chip, addrs: set[int]):
    """Record every store to `addrs` (RAM bytes) until the returned stop()
    is called; immune to the interpreter's periodic write-log trim."""
    seen: list[tuple[int, int]] = []
    cpu = chip.cpu
    orig = cpu.wr

    def wr(a, v):
        if a in addrs:
            seen.append((a, v & 0xFF))
        orig(a, v)

    cpu.wr = wr

    def stop() -> list[tuple[int, int]]:
        if cpu.__dict__.get("wr") is wr:
            del cpu.wr
        return seen

    return stop


def stacked_pc(chip: Chip) -> int:
    """The return pc of the newest interrupt frame (the dispatch stacked it on
    the hardware stack; Frame.returns_to is the stacked sp, whose byte holds
    the pc low byte)."""
    fr = chip.frames[-1]
    m = chip.cpu.m
    return m[fr.returns_to] | m[fr.returns_to - 1] << 8


def ram_writes(chip: Chip, start: int) -> list[tuple[int, int]]:
    """The RAM writes logged since `start` (an index into cpu.writes)."""
    return [(a, v) for a, v in chip.cpu.writes[start:] if a < 0x8000]


def _word(m: bytearray, addr: int) -> int:
    return m[addr] << 8 | m[addr + 1]


def _common_setup(chip: Chip) -> bytearray:
    """The RAM state the falling-edge demonstrations share: blade in sync (the
    full falling path), the spark engine-not-running short circuit for the MAP
    block, no stall overflows and no halfway-counter backlog (the ISR derives
    TimerOverflowsBetweenDistPulses from it and would otherwise skip the
    start-to-run transition), and the bit layout the ISR itself leaves."""
    m = chip.cpu.m
    m[BITFLAGS_55] |= 0x08
    m[BITFLAGS_51] |= 0x80
    m[OVERFLOWS_BETWEEN_PULSES] = 0
    m[0x4C] = 0                           # Counter_TimerPastHalfwayBetweenDistPulses
    return m


# ===================================================================== candidate 1

def candidate1_keyon_lost_reset() -> tuple[RaceTrace, RaceTrace]:
    """Main's inc of KeyOnOrEngineRunningTime ($CB8A) against the ISR's zeroing
    store ($BC55). The race run injects the edge between the guard cmpa and the
    inc; the control run injects the same edge after the inc, where the reset
    is the final value."""
    fw, chip = board(loops=2)
    quiet(chip)
    main = fw.addr("MainProgramLoop")

    def run(edge_in_window: bool, key_on: int) -> RaceTrace:
        m = _common_setup(chip)
        m[BITFLAGS_54] = 0x80             # engine-not-running: the ISR's zeroing gate
        chip.run_loops(main, 1)           # park at the top of a fresh pass
        m[COUNTER_MAIN_LOOP] = 0xFF       # this pass's prescaler wraps into the guard
        step_to(chip, {0xCB84})           # ldaa #$FF: the guard is live this pass
        m[KEY_ON] = key_on
        before = m[KEY_ON]
        stop_watch = watch_writes(chip, {KEY_ON})
        if edge_in_window:
            step_to(chip, {0xCB88})       # the cmpa executed: the window is open
            inject_dist_falling(chip, pw=0x10)
            chip.run_steps(1)             # beq, then the edge dispatches
            assert chip.frames[0].vector == "IC1"
            assert stacked_pc(chip) == MAIN_KEY_ON_INC
            run_out(chip)                 # ISR zeroes the counter, returns to the inc
            isr_writes = stop_watch()
            chip.run_steps(1)             # the inc at $CB8A lands on the reset
            moves = [
                Move("main", 0xCB86, "cmpa", addr=KEY_ON, old=before, new=before,
                     detail=f"guard reads {before:#04x}"),
                Move("main", 0xCB88, "boundary", detail="window opens: I is clear in main"),
                Move("IC1", MAIN_KEY_ON_INC, "dispatch",
                     detail="falling edge, start-to-run transition"),
                Move("IC1", ISR_KEY_ON_ZERO, "staa", addr=KEY_ON, old=before, new=0x00),
                Move("main", MAIN_KEY_ON_INC, "inc", addr=KEY_ON, old=0x00, new=m[KEY_ON]),
            ]
            notes = [f"ISR stores captured: {isr_writes}",
                     "the reset-to-zero is partially undone: the run-time counter",
                     "reads one tick (~2.74 s) where the ISR left zero"]
        else:
            chip.run_steps(4)             # ldaa/cmpa/beq/inc: the guard completes
            inject_dist_falling(chip, pw=0x10)
            chip.run_steps(1)             # the brset after the inc, then the edge
            assert stacked_pc(chip) >= 0xCB91   # past the inc: the reset lands last
            run_out(chip)
            isr_writes = stop_watch()
            moves = [
                Move("main", MAIN_KEY_ON_INC, "inc", addr=KEY_ON, old=before, new=before + 1),
                Move("IC1", 0xCB91, "dispatch", detail="edge after the inc (brset taken or not)"),
                Move("IC1", ISR_KEY_ON_ZERO, "staa", addr=KEY_ON, old=before + 1, new=0x00),
            ]
            notes = [f"ISR stores captured: {isr_writes}",
                     "control: the reset lands last and is the final value"]
        return RaceTrace(candidate=CANDIDATE_1,
                         verdict=CONFIRMED if edge_in_window else CONTROL,
                         before={"KeyOnOrEngineRunningTime": before},
                         moves=moves,
                         after={"KeyOnOrEngineRunningTime": m[KEY_ON]},
                         notes=notes)

    return run(True, key_on=0x05), run(False, key_on=0x05)


# ===================================================================== candidate 2

def candidate2_sparkcut_lost_reload() -> tuple[RaceTrace, RaceTrace]:
    """LaunchControl's `bset Pattern_SparkCut,#bit_all` ($D337) against the
    ISR's pattern machinery ($D386 rol, $D3CC table reload). The race run
    injects the edge between the clr of Counter_SparkCut ($D334) and the bset,
    exactly when the ISR re-arms the cut pattern: the reloaded pattern is
    erased before its first rotation and the counter is left counting down an
    all-ones pattern. The control injects the same edge with main parked out of
    the way (no Off pass), where the reload lands untouched. Downstream, the
    same four cylinder events cut per the reloaded pattern in the control and
    all fire in the race: those are the lost cuts."""
    fw, chip = board(loops=2)
    quiet(chip)
    _common_setup(chip)
    chip.switches = 0                     # no staging switch: LaunchControl_Off every pass
    main = fw.addr("MainProgramLoop")
    park = main                           # read-only: a benign instruction to hang on

    def prime() -> None:
        m = chip.cpu.m
        m[TURBO_FLAGS] = 0xC0             # staging active + spark cut armed
        m[PATTERN_SPARK_CUT] = 0x28       # a 3-of-5 rotation, cuts still pending
        m[COUNTER_SPARK_CUT] = 0x00       # the next rotation reloads from the table

    def run(edge_in_window: bool) -> RaceTrace:
        m = chip.cpu.m
        prime()
        before = {"Pattern_SparkCut": m[PATTERN_SPARK_CUT],
                  "Counter_SparkCut": m[COUNTER_SPARK_CUT]}
        stop_watch = watch_writes(chip, {PATTERN_SPARK_CUT, COUNTER_SPARK_CUT})
        if edge_in_window:
            chip.run_loops(main, 1)       # a fresh pass, parked at the Off pass
            prime()
            step_to(chip, {0xD334})       # clr Counter_SparkCut: the Off pass is live
            assert m[PATTERN_SPARK_CUT] == 0x28 and m[COUNTER_SPARK_CUT] == 0
            inject_dist_falling(chip, pw=0x40)
            chip.run_steps(1)             # clr, then the edge dispatches
            assert chip.frames[0].vector == "IC1"
            assert stacked_pc(chip) == MAIN_SPARK_CUT_BSET
            run_out(chip)                 # the ISR reloads pattern + counter
            isr_writes = stop_watch()
            reloaded = m[PATTERN_SPARK_CUT]
            reloaded_count = m[COUNTER_SPARK_CUT]
            chip.run_steps(1)             # the bset at $D337 erases the reload
            moves = [
                Move("main", 0xD334, "clr", addr=COUNTER_SPARK_CUT, new=0x00),
                Move("main", 0xD336, "boundary", detail="window opens"),
                Move("IC1", MAIN_SPARK_CUT_BSET, "dispatch",
                     detail="falling edge in the clr/bset window, staging still set"),
                Move("IC1", ISR_SPARK_CUT_RELOAD, "stab", addr=PATTERN_SPARK_CUT,
                     old=0x28, new=reloaded),
                Move("IC1", 0xD3BE, "stab", addr=COUNTER_SPARK_CUT, new=reloaded_count),
                Move("main", MAIN_SPARK_CUT_BSET, "bset", addr=PATTERN_SPARK_CUT,
                     old=reloaded, new=0xFF),
            ]
        else:
            chip.cpu.pc = park            # main parked out of the way: no Off pass
            inject_dist_falling(chip, pw=0x40)
            chip.run_steps(1)             # the parked instruction, then the edge
            assert chip.frames[0].vector == "IC1"
            run_out(chip)                 # the ISR reloads, nothing erases it
            isr_writes = stop_watch()
            moves = [
                Move("IC1", 0xD33D, "dispatch",
                     detail="same edge, main parked: staging still set"),
                Move("IC1", ISR_SPARK_CUT_RELOAD, "stab", addr=PATTERN_SPARK_CUT,
                     old=0x28, new=m[PATTERN_SPARK_CUT]),
                Move("IC1", 0xD3BE, "stab", addr=COUNTER_SPARK_CUT,
                     new=m[COUNTER_SPARK_CUT]),
            ]
        return RaceTrace(candidate=CANDIDATE_2,
                         verdict=CONFIRMED if edge_in_window else CONTROL,
                         before=before,
                         moves=moves,
                         after={"Pattern_SparkCut": m[PATTERN_SPARK_CUT],
                                "Counter_SparkCut": m[COUNTER_SPARK_CUT]},
                         notes=[f"stores captured since the window opened: {isr_writes}"])

    def rotations(n: int) -> list[int]:
        """Run n cylinder events with staging re-armed each time; record
        Turbonator_AllowSpark after each (set = the cylinder fired)."""
        out = []
        for _ in range(n):
            chip.cpu.m[TURBO_FLAGS] = 0xC0
            chip.cpu.pc = park
            inject_dist_falling(chip, pw=0x40)
            chip.run_steps(1)
            run_out(chip)
            out.append(chip.cpu.m[TURBO_FLAGS] & 0x02)
        return out

    race = run(True)
    race.data["rotations"] = rotations(4)
    race.notes.append(f"allow-spark per rotation after the race: {race.data['rotations']}")
    control = run(False)
    control.data["rotations"] = rotations(4)
    control.notes.append(f"allow-spark per rotation after the control: "
                         f"{control.data['rotations']}")
    return race, control


# ===================================================================== candidate 3

def candidate3_injpw_lost_running_pw() -> tuple[RaceTrace, RaceTrace]:
    """Main's cranking `std InjectorPulsewidth_HB` ($AB53) against the ISR's
    running `std InjectorPulsewidth_HB` ($BBDB, the rising edge's table lookup).
    The race run injects a rising edge while main is still inside the cranking
    calculation: the ISR computes the RUNNING pulsewidth from the tune's tables
    and stores it, then main resumes and stores its stale CRANKING pulsewidth
    over it. The engine's next injection uses cranking fuel on a running
    engine. The control injects after the store, where the ISR's value lands
    last and survives."""
    fw, chip = board(loops=2)
    quiet(chip)
    main = fw.addr("MainProgramLoop")

    def run(edge_before_store: bool) -> RaceTrace:
        m = _common_setup(chip)
        m[BITFLAGS_54] = 0x10             # b54_Starting only: main runs the cranking
                                          #   calc while the ISR sees a running engine
        chip.run_loops(main, 1)
        # inject mid-calculation: D is not final yet, and everything between
        # here and the std is recomputed from RAM, so main's store really does
        # carry the stale cranking pulsewidth the ISR's write clobbered
        step_to(chip, {0xAB26})           # ldaa BaroPressure: the cranking calc is live
        # ISR-entry state, primed after the pass (the pass rewrites the sync
        # bits and the engine-state flags): b54_Starting set but the engine
        # "running" for the ISR, blade not yet in sync with b51_INSYC3 set --
        # that sends the rising edge down USE_DISTSYNCPICKUP, which arms
        # InjectorAandB and reaches the running-pulsewidth store
        m[BITFLAGS_54] = 0x10
        m[BITFLAGS_55] = 0x00
        m[BITFLAGS_51] = 0x82
        before = _word(m, INJECTOR_PW)
        stop_watch = watch_writes(chip, {INJECTOR_PW, INJECTOR_PW + 1})
        if edge_before_store:
            chip.tctl2 = 0x10             # EDG1 rising-only: the ISR leaves it so
            chip.tmsk1 |= IC1F
            chip.dist_pulse(True)
            chip.run_steps(1)             # ldaa, then the edge dispatches mid-calc
            assert chip.frames[0].vector == "IC1"
            assert stacked_pc(chip) == 0xAB28   # inside the calc, the std far ahead
            run_out(chip)                 # the ISR stores the running pw, calc resumes
            isr_writes = stop_watch()
            chip.run_steps(400)           # the calc completes: the stale cranking pw wins
            fresh = next((v << 8 | u for (a, v), (b, u) in
                          zip(isr_writes[::2], isr_writes[1::2])
                          if a == INJECTOR_PW and b == INJECTOR_PW + 1), None)
            assert fresh is not None, f"ISR never stored the pw: {isr_writes}"
            moves = [
                Move("main", 0xAB26, "boundary",
                     detail="window opens: the cranking calc is mid-flight"),
                Move("IC1", 0xAB28, "dispatch",
                     detail="rising edge: the ISR computes and stores running fuel"),
                Move("IC1", ISR_INJ_PW_STD, "std", addr=INJECTOR_PW,
                     old=before, new=fresh),
                Move("main", MAIN_INJ_PW_STD, "std", addr=INJECTOR_PW,
                     old=fresh, new=_word(m, INJECTOR_PW)),
            ]
        else:
            step_to(chip, {0xAB55})       # the cranking calc ran to its std
            chip.tctl2 = 0x10
            chip.tmsk1 |= IC1F
            chip.dist_pulse(True)
            chip.run_steps(1)             # the cli after the store, then the edge
            assert stacked_pc(chip) == 0xAB56
            run_out(chip)
            isr_writes = stop_watch()
            moves = [
                Move("main", MAIN_INJ_PW_STD, "std", addr=INJECTOR_PW,
                     old=before, new=_word(m, INJECTOR_PW)),
                Move("IC1", 0xAB56, "dispatch", detail="edge after the store"),
                Move("IC1", ISR_INJ_PW_STD, "std", addr=INJECTOR_PW,
                     detail="the ISR's running pulsewidth lands last and survives"),
            ]
        return RaceTrace(candidate=CANDIDATE_3,
                         verdict=CONFIRMED if edge_before_store else CONTROL,
                         before={"InjectorPulsewidth_HB": before},
                         moves=moves,
                         after={"InjectorPulsewidth_HB": _word(m, INJECTOR_PW)},
                         notes=[f"stores captured since the window opened: "
                                f"{[(hex(a), hex(v)) for a, v in isr_writes]}"])

    return run(True), run(False)


# --------------------------------------------------------- candidate 3 clearance

def candidate3_word_atomicity_facts() -> dict:
    """The machine-checked clearance for the torn-half-word theory: for the
    three ticket words, (a) which contexts write them (the lint's own context
    analysis, instruction-exact), (b) whether any access anywhere is a split
    half-byte store into one of the words (there are none: every store of these
    words is one std, and every read is one ldd/ldx or a single-byte access),
    and (c) whether any interrupt handler ever re-enables interrupts (only OC1
    does, and it writes none of the three words)."""
    fw = firmware()
    mem = bytearray(0x10000)
    mem[0x8000:] = fw.image
    r = lint.analyse(mem, fw.symbols, code_lo=fw.code_start, listing=None)
    words = {"EngineRpm_HB": ENGINE_RPM, "InjectorPulsewidth_HB": INJECTOR_PW,
             "DwellTime_HB": DWELL_TIME}
    writers: dict[str, dict[str, list[str]]] = {n: {} for n in words}
    half_stores: dict[str, list[str]] = {n: [] for n in words}
    for cname, states in r.states.items():
        for pc in sorted(states):
            insn = decode(mem, pc)
            if insn is None or insn.operand is None or insn.mode not in ("dir", "ext"):
                continue
            for name, base in words.items():
                if insn.operand in (base, base + 1):
                    if insn.mn in ("staa", "stab"):
                        half_stores[name].append(f"0x{pc:04X} {insn.mn} in {cname}")
                    elif insn.mn in ("std", "stx", "sty", "sts"):
                        writers[name].setdefault(cname, []).append(f"0x{pc:04X} {insn.mn}")
    unmasked: dict[str, list[str]] = {}
    for cname, states in r.states.items():
        if cname in ("MainProgramLoop", "reset"):
            continue
        bad = [f"0x{p:04X}" for p, s in sorted(states.items()) if s != lint.MASKED]
        if bad:
            unmasked[cname] = bad
    return {"writers": writers, "half_word_stores": half_stores,
            "handlers_ever_unmasked": unmasked}


# ===================================================================== candidate 4

def candidate4_oc1_flag_sweep() -> dict:
    """Exhaustive boundary sweep over OC1's exposed window around the flagged
    BitFlags_56 pair ($9062 bclr, $9069 bset, plus the $9087 bclr the same path
    reaches). For every instruction boundary the handler walks from its cli to
    the bset, a speedometer edge is injected (it nests: OC1 is past its cli).
    Each boundary runs on a freshly built board with identical primed state, so
    the run is lossless iff the final byte equals the composition of the two
    single-cause runs: the speedo's whole-byte write, then OC1's flagged ops
    that run after the boundary, in their real order. A torn RMW would drop
    either the speedo latch bit ($08) or OC1's alternator bit ($04); none
    does."""
    fw = firmware()
    mem = bytearray(0x10000)
    mem[0x8000:] = fw.image

    def prime(chip: Chip) -> None:
        m = chip.cpu.m
        m[BITFLAGS_54] = 0x00             # engine running: the alternator branch
        m[0xBB] = 0x20                    # ATMOffset: not the 0x0D/0x14 alternator states
        m[0x83] = 0x01                    # Timer_AlternatorDutyCycle: the handler's own
                                          # inca makes it 2, so lsra clears C and the
                                          # alternator branch is taken
        m[BITFLAGS_56] = 0x10             # b56_BadSpeedo1 set: steers the speedo ISR to its
        m[BITFLAGS_47] = 0x00             #   staa $56; bit 0x04 clear: OC1's bclr then bset
        m[BITFLAGS_AIS] = 0x00
        m[ENGINE_RPM] = 0x20              # rpm high byte >= $15: OC1 sets bit 0x04
        chip.tctl2 = 0x04                 # EDG2 rising-only, pin-consistent for the helper

    # single cause A: the speedo edge alone (parked main, OC1 never touches $56)
    fw, chip = board(loops=1)
    quiet(chip)
    prime(chip)
    chip.tmsk1 |= IC2F
    chip.speedo_pulse(True)
    chip.run_steps(1)
    run_out(chip)
    edge_final = chip.cpu.m[BITFLAGS_56]
    assert edge_final & 0x08, "speedo ISR did not reach its BitFlags_56 store"

    # single cause B: the OC1 pass alone (no edge), recording its real path
    fw, chip = board(loops=1)
    quiet(chip)
    prime(chip)
    chip.tmsk1 |= OC1F
    chip.tflg1 |= OC1F
    chip.run_steps(1)                     # OC1 dispatches
    oc1_path: list[int] = []
    oc1_ops: list[int] = []
    while chip.frames:
        pc = chip.cpu.pc
        if 0x9040 <= pc <= 0x9070:
            oc1_path.append(pc)
        prev = len(chip.cpu.writes)
        chip.run_steps(1)
        if len(chip.cpu.writes) > prev and chip.cpu.writes[-1][0] == BITFLAGS_56:
            oc1_ops.append(pc)
    oc1_final = chip.cpu.m[BITFLAGS_56]
    assert oc1_ops[:2] == [0x9062, 0x9069], \
        f"OC1 path did not hit the flagged pair: {[f'0x{p:04X}' for p in oc1_ops]}"
    for pc in oc1_ops:
        op = decode(mem, pc)
        assert op is not None and op.mn in ("bclr", "bset") and op.mask is not None

    # the sweep: inject the edge at every boundary of the exposed window, each
    # on a fresh board so no run inherits another run's accumulated RAM
    window = list(dict.fromkeys(pc for pc in oc1_path if 0x9041 <= pc <= 0x9069))
    results: list[dict] = []
    for boundary in window:
        fw, chip = board(loops=1)
        quiet(chip)
        prime(chip)
        chip.tmsk1 |= OC1F
        chip.tflg1 |= OC1F
        chip.run_steps(1)                 # OC1 dispatches
        step_to(chip, {boundary})
        chip.tmsk1 |= IC2F
        chip.speedo_pulse(True)           # nests: OC1 is past its cli, I is clear
        chip.run_steps(1)
        run_out(chip)
        pair_final = chip.cpu.m[BITFLAGS_56]
        expected = edge_final             # the edge's whole-byte write landed first
        for pc in oc1_ops:                # then OC1's flagged ops after this boundary
            if pc >= boundary:
                op = decode(mem, pc)
                assert op is not None and op.mask is not None
                expected = (expected | op.mask) if op.mn == "bset" \
                    else (expected & ~op.mask & 0xFF)
        results.append({"boundary": f"0x{boundary:04X}", "final": pair_final,
                        "expected": expected, "lost": pair_final != expected})
    lost = [r for r in results if r["lost"]]
    return {"single_cause": {"edge_only": edge_final, "oc1_only": oc1_final,
                             "oc1_ops": [f"0x{p:04X}" for p in oc1_ops]},
            "boundaries_swept": len(results),
            "lost": lost, "verdict": CLEARED if not lost else CONFIRMED}


def candidate4_static_facts() -> dict:
    """The machine-checked clearance argument: every flagged OC1 access is one
    RMW instruction (bset/bclr/inc: the interrupt hardware can only split it by
    preempting mid-instruction, which it never does), and every opponent
    handler is fully I-masked on its whole reachable path (no cli anywhere), so
    neither side of any flagged pair can ever be split."""
    fw = firmware()
    mem = bytearray(0x10000)
    mem[0x8000:] = fw.image
    r = lint.analyse(mem, fw.symbols, code_lo=fw.code_start, listing=None)
    oc1_entry = mem[0xFFE8] << 8 | mem[0xFFE9]      # the OC1 vector target
    entries = {name: entry for name, entry in r.entries.items()}
    oc1_names = {name for name, entry in entries.items() if entry == oc1_entry}
    flagged = {}
    for routine, addr, var, kind in FINDING_4:
        pc = int(addr, 16)
        insn = decode(mem, pc)
        assert insn is not None
        flagged[addr] = {"var": var, "mn": insn.mn, "mode": insn.mode,
                         "single_instruction_rmw": bool(insn.mn in lint.RMW)}
    opponents = {name: [f"0x{p:04X}" for p, s in sorted(states.items()) if s != lint.MASKED]
                 for name, states in r.states.items()
                 if name not in ("MainProgramLoop", "reset") and name not in oc1_names}
    ok = all(v["single_instruction_rmw"] for v in flagged.values()) \
        and all(not bad for bad in opponents.values())
    return {"flagged": flagged, "handlers_ever_unmasked": opponents,
            "verdict": CLEARED if ok else CONFIRMED}
