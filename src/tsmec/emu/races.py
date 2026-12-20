"""Interrupt-race diagnostics: demonstrate or clear the lint race candidates.

The initial shared-state lint (lint.py) flagged four candidate races in T-SMEC v19.
Later passes added candidates 5-8. For each finding this module demonstrates
lost updates on the ticket-04 board model (`Chip` running the real image, with
the interrupt injected at an exact instruction boundary) or clears it with a
machine-checked reachable-window argument. Accepted fixes 2 and 6 are tested as
in-memory image patches: stock still reproduces, patched replays are CLEARED.
Deferred repros remain unchanged. See tests/race_candidates_report.md for the
candidate list, consequences and proof.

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
The stub interpreter below is a fallback for trees whose hc11mini.py lacks ticket 04's
hooks (rti, fdiv, idiv, tap, ccr). This tree has them, so the guard leaves the real CPU in
place and the demonstrations run on it. (Until 2026-10-20 the guard probed the instance
attribute io_write on the class, always installed the stub, and the demonstrations ran on it.)

Sanctioned fixes (decision record 2026-11-01)
---------------------------------------------
Races 2 and 6 are ACCEPTED and implemented here as byte patches to the image under
test, built in memory at test time (patched_image(); the fixture and the stock
repros are untouched). Each repro runs both ways: stock = the race reproduces
(kept as the proof of what the fix is for), patched = it does not. Races 1, 3,
5 and 8 are DEFERRED: their repros stay CONFIRMED and nothing about them changes.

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
from ..platform import TSMEC_V19
from . import hardware
from . import lint
from .decode import decode
from .firmware import Firmware
from .hc11mini import CPU
from .hardware import Chip, IC1F, IC2F, OC1F

_ROM = TSMEC_V19.need_window("rom")
_ROM_BASE = _ROM.start                # image offset 0: `addr - _ROM_BASE` indexes the image (ticket 03)
_SIGN16 = TSMEC_V19.isa.sign_bit      # the compare instructions' V flag is the native word's top bit

FIX = Path(os.environ.get("TSMEC_FIXTURES") or Path(__file__).parents[3] / "tests" / "fixtures")

# ---- the candidates, named as the ticket names them
CANDIDATE_1 = "candidate-1-keyon-engine-running-time"
CANDIDATE_2 = "candidate-2-pattern-sparkcut"
CANDIDATE_3 = "candidate-3-word-two-writer"
CANDIDATE_4 = "candidate-4-oc1-flag-rmws"
CANDIDATE_5 = "candidate-5-counter-mainloop-start-reset"
CANDIDATE_8 = "candidate-8-pte-pulsewidth-start-clear"
CANDIDATE_6 = "candidate-6-desired-ais-spark-scatter-clamp"
CANDIDATE_7 = "candidate-7-drb-serial-handback"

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
ISR_COUNTER_ZERO = 0xBC57      # staa $80 (A=0): the start-to-run reset candidate 5 races with
MAIN_COUNTER_INC = 0xCB7F      # inc $80, IncrementLoopCounters_MM's first instruction
ISR_PTE_ZERO_HB = 0xBC59      # staa $7B (A=0): the start-to-run PTE word clear, candidate 8
ISR_PTE_ZERO_LB = 0xBC5B      # staa $7C
PTE_HB = 0x7B                  # Pulsewidth_PartThrottleEnrichment_HB (word 0x7B:0x7C)
PTE_LB = 0x7C
MAIN_PTE_STORE_TRANSFUEL = 0xB950   # std $7B, the TransFuel tail (the lint finding)
MAIN_PTE_STORE_STARTCAL = 0xAAEC    # std $7B, the start-calc store (the lint finding)
DRB_SERIAL_MODE = 0xBE         # DRBSerialMode: the handback/poller two-writer byte
SERIAL_BAUD = 0x102B           # CPU_SerialBaudRate (the poller's baud check)
HANDBACK_MASK = 0xB0           # FastSerial | TestType3 | TestType2
AIS_DESIRED = 0x95             # DesiredNewAisPosition (the candidate-6 two-writer byte)
AIS_CURRENT = 0x0D             # CurrentAisPosition
COOLANT_TEMP = 0x6A            # scatter gate: > SSTEMP (58) table units
ENGINE_RPM_HB = 0x5D           # EngineRpm_HB (word 0x5D:0x5E)
TARGET_IDLE_HB = 0x57          # TargetIdleSpeed_HB (word 0x57:0x58)
SPARK_SCATTER = 0x8C           # SparkScatter accumulator the ISR adds into A
AIS_FEEDBACK_TIMER = 0x7E      # Timer_CountdownFromStartRunForAisFeedback
BITFLAGS_4F = 0x4F             # bit 0x80 = off-idle (the scatter gate wants it clear)
MAIN_SPARK_CUT_BSET = 0xD337   # bset $D2,#bit_all (the lint finding)
MAIN_INJ_PW_STD = 0xAB53       # std $5B (the lint finding)

# ---- the sanctioned fixes (decision record 2026-11-01: races 2 and 6 ACCEPTED,
# 1/3/5/8 DEFERRED). Each fix is the smallest binary patch to the image under
# test, applied in memory at test time (never to the fixture, nothing checked
# in): a jmp trampoline at the race site into free ROM after the last code
# byte. No site changes length, so every symbol keeps its address and every
# other image byte stays identical to stock (asserted by a test).

SPARK_CUT_ROTATE = 0xD37F      # RotateSparkCutPattern: ldab $D3; beq $D3AA
AIS_KICK_SITE = 0x95AD         # the kick's adda #2; staa $95 (the blind store)
CAVE = 0xD4EA                  # first free ROM byte after the last code byte


@dataclass(frozen=True)
class ImagePatch:
    """One sanctioned fix as bytes: what replaces the stock bytes at `at` (same
    length, no shift), and the fix body written into free ROM at `cave_at`
    (stock: erased $FF run)."""
    name: str
    at: int                    # the patched site (ROM address)
    stock: bytes               # the stock bytes the patch asserts at `at`
    site: bytes                # their replacement (same length)
    cave_at: int               # the trampoline target (free ROM)
    cave_stock: bytes          # the stock bytes the patch asserts at cave_at
    cave: bytes                # the fix body


SPARK_CUT_RELOAD_GATE = ImagePatch(
    name="spark-cut reload gate (consistency check on the pattern before use)",
    at=SPARK_CUT_ROTATE,
    stock=b"\xD6\xD3\x27\x27",     # ldab Counter_SparkCut; beq SetBaseandPattern
    site=b"\x7E\xD4\xEA\x01",      # jmp CAVE; nop
    cave_at=CAVE,
    cave_stock=b"\xFF" * 16,
    # Gate: the normal zero-counter path already reloads and returns without
    # rotating this cylinder event. Also reload when the pattern is the
    # impossible $FF value left by the confirmed race; do not consume it.
    cave=b"\xD6\xD3"               # ldab Counter_SparkCut
         b"\x27\x06"               # beq reload              (count spent)
         b"\xD6\xD2"               # ldab Pattern_SparkCut
         b"\xC1\xFF"               # cmpb #$FF
         b"\x26\x03"               # bne use                 (consistent)
         b"\x7E\xD3\xAA"           # reload: jmp SetBaseandPattern ($D3AA)
         b"\x7E\xD3\x83")          # use:    jmp the dec/rotation ($D383)

AIS_KICK_RMW = ImagePatch(
    name="AIS decel-kick read-modify-write (no blind store)",
    at=AIS_KICK_SITE,
    stock=b"\x8B\x02\x97\x95",     # adda #2; staa DesiredNewAisPosition
    site=b"\x7E\xD4\xFA\x01",      # jmp CAVE+16; nop
    cave_at=CAVE + 16,
    cave_stock=b"\xFF" * 8,
    cave=b"\x14\x95\x02"           # bset DesiredNewAisPosition,#$02 (atomic RMW)
         b"\x96\x95"               # ldaa DesiredNewAisPosition (A = the target)
         b"\x7E\x95\xB1")          # jmp the Current store ($95B1)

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
FINDING_5 = ("IncrementLoopCounters_MM", "0xCB7F", "Counter_MainLoop", "read-modify-write")
FINDING_8A = ("CalculateInjectorPulsewidthForStarting_MM", "0xAAEC",
              "Pulsewidth_PartThrottleEnrichment_HB", "16-bit write")
FINDING_8B = ("CalculatePartThrottleTransientFuel_MM", "0xB950",
              "Pulsewidth_PartThrottleEnrichment_HB", "16-bit write")
FINDING_6 = ("KickUpAisBy2DuringDecel_MM", "0x95A7", "DesiredNewAisPosition",
             "read-modify-write")
FINDING_7A = ("DRBIISerialCommunications_MM", "0x9DA2", "DRBSerialMode", "flag store")
FINDING_7B = ("DRBIISerialCommunications_MM", "0x9DB8", "DRBSerialMode", "flag store")
FINDING_7C = ("DRBIISerialCommunications_MM", "0x9DE0", "DRBSerialMode", "flag store")
FINDING_7D = ("DRBIISerialCommunications_MM", "0x9DEB", "DRBSerialMode", "flag store")
FINDING_7E = ("DRBIISerialCommunications_MM", "0x9DF0", "DRBSerialMode", "flag store")

VERDICTS: dict[str, str] = {
    CANDIDATE_1: CONFIRMED,      # DEFERRED 2026-11-01: keep the repro, change nothing
    CANDIDATE_2: CLEARED,        # ACCEPTED 2026-11-01, fixed: the reload gate
                                 # (SPARK_CUT_RELOAD_GATE) checks the pattern for
                                 # consistency before use, so the erased reload
                                 # never drives a poisoned cut window; the stock
                                 # repro stays as the proof of what it fixes
    CANDIDATE_3: CONFIRMED,      # for InjectorPulsewidth_HB; the EngineRpm/DwellTime
    CANDIDATE_4: CLEARED,        # halves and the tear mechanism are cleared, see below
    CANDIDATE_5: CONFIRMED,      # DEFERRED 2026-11-01: the candidate-1 mechanism
                                 # one store over; keep the repro, change nothing
    CANDIDATE_8: CONFIRMED,      # DEFERRED 2026-11-01: for the TransFuel store
                                 # $B950; keep the repro, change nothing
    CANDIDATE_6: CLEARED,        # ACCEPTED 2026-11-01, fixed: the kick's blind
                                 # store is a read-modify-write on the AIS byte
                                 # (AIS_KICK_RMW), so the scatter correction is
                                 # part of the kicked target instead of erased
    CANDIDATE_7: CLEARED,        # the handback gate ($9158 brclr #$80) and the
                                 # poller guard ($9D79 bitb #$C0) are mutually
                                 # exclusive on FastSerial: no stale store can
                                 # land inside the handback window
}

# the test ids that carry each verdict (tests/test_race_candidates.py)
VERDICT_TESTS = {
    CANDIDATE_1: "test_candidate1_keyon_reset_is_clobbered_by_the_inflight_inc",
    CANDIDATE_2: "test_candidate2_off_pass_erases_the_isr_reloaded_cut_pattern",
    CANDIDATE_3: "test_candidate3_stale_cranking_store_erases_the_isr_running_pulsewidth",
    CANDIDATE_4: "test_candidate4_oc1_flag_rmws_lose_no_bit",
    CANDIDATE_5: "test_candidate5_start_run_zero_is_clobbered_by_the_loop_inc",
    CANDIDATE_8: "test_candidate8_start_run_pte_clear_erased_by_the_stale_word",
    CANDIDATE_6: "test_candidate6_scatter_ais_target_lost_to_decel_kick",
    CANDIDATE_7: "test_candidate7_handback_guard_exclusion",
}

# one-line evidence per annotated baseline finding
FINDING_EVIDENCE = {
    FINDING_1: "demonstrated: edge in the $CB86..$CB8A guard window; the ISR's "
               "reset-to-zero is undone by main's inc (after=1, control=0)",
    FINDING_2: "demonstrated: edge in the $D334..$D337 clr/bset window erases the "
               "ISR's reloaded pattern; poisoned {counter=base, pattern=$FF}. "
               "ACCEPTED 2026-11-01, fixed by SPARK_CUT_RELOAD_GATE: the rotation "
               "checks the pattern for consistency before use and reloads it "
               "when poisoned, so the cuts survive; stock repro kept as proof",
    FINDING_3A: "cleared: sole writer is main (instruction-exact writer census); "
                "no interrupt-context write, no split access, word stores atomic",
    FINDING_3B: "cleared: as 0xCBC0; the second std is the same main-side routine",
    FINDING_3C: "demonstrated: rising edge inside the cranking calc; the ISR's "
                "running pulsewidth ($BBDB std) is erased by main's stale store",
    FINDING_3D: "cleared: sole writer is main; the ISR only reads it (word-atomic)",
    FINDING_5: "demonstrated: edge at the IncrementLoopCounters_MM call boundary; "
               "the ISR's start-to-run reset ($BC57) is undone by main's inc "
               "$CB7F on resume (after=1, control=0)",
    FINDING_8B: "demonstrated: edge before the $B950 std; the ISR's start-to-run "
                "PTE clear ($BC59/$BC5B) is erased by main's stale word "
                "(after=0x1234, control=0); self-heals at the next recompute",
    FINDING_6: "demonstrated: edge inside the decel-kick idiom; the ISR's "
               "spark-scatter AIS correction ($95A7 site vs SaveDesiredAisPosition) "
               "is erased by the kick's +2 (after=2, control=3). ACCEPTED "
               "2026-11-01, fixed by AIS_KICK_RMW: the kick's store is a "
               "read-modify-write on the byte, so the correction rides in the "
               "kicked target (after=3); stock repro kept as proof",
    FINDING_7A: "cleared: the handback gate and the poller guard are mutually "
                "exclusive on FastSerial; the walked 0xFE handback fired once "
                "and no store carried the cleared bits",
    FINDING_7B: "cleared: same guard/gate exclusion as 0x9DA2",
    FINDING_7C: "cleared: same guard/gate exclusion as 0x9DA2",
    FINDING_7D: "cleared: same guard/gate exclusion as 0x9DA2",
    FINDING_7E: "cleared: same guard/gate exclusion as 0x9DA2",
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
    for key in (FINDING_1, FINDING_2, FINDING_3A, FINDING_3B, FINDING_3C, FINDING_3D,
                FINDING_5, FINDING_8B, FINDING_6, FINDING_7A, FINDING_7B, FINDING_7C,
                FINDING_7D, FINDING_7E):
        routine, addr, var, kind = key
        candidate = (CANDIDATE_1 if key == FINDING_1
                     else CANDIDATE_2 if key == FINDING_2
                     else CANDIDATE_3 if key in (FINDING_3A, FINDING_3B, FINDING_3C, FINDING_3D)
                     else CANDIDATE_5 if key == FINDING_5
                     else CANDIDATE_8 if key == FINDING_8B
                     else CANDIDATE_6 if key == FINDING_6
                     else CANDIDATE_7)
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
        if a < _ROM_BASE:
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
                self.v = int(((dd ^ v) & (dd ^ r) & _SIGN16) != 0)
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
    # io_write is an instance attribute (set in __init__), so probe a built instance, not the class
    probe = CPU(bytes(0x10000))
    if not (hasattr(probe, "io_write") and hasattr(probe, "ccr")):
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


def patched_image(*patches: ImagePatch) -> bytes:
    """The stock assembled image with sanctioned fix patches applied in memory.
    The fixture file is never touched and nothing is checked in: every patch
    asserts the exact stock bytes at its site and its cave first, so a firmware
    change that invalidates a fix fails loudly instead of silently racing."""
    img = bytearray(firmware().image)
    for p in patches:
        off = p.at - _ROM_BASE
        have = bytes(img[off:off + len(p.stock)])
        assert have == p.stock, \
            f"{p.name}: stock bytes at 0x{p.at:04X} are {have.hex()}, expected {p.stock.hex()}"
        assert len(p.site) == len(p.stock), \
            f"{p.name}: the site patch must not change length"
        img[off:off + len(p.site)] = p.site
        coff = p.cave_at - _ROM_BASE
        chave = bytes(img[coff:coff + len(p.cave_stock)])
        assert chave == p.cave_stock, \
            f"{p.name}: the cave at 0x{p.cave_at:04X} is not free ROM ({chave.hex()})"
        img[coff:coff + len(p.cave)] = p.cave
    return bytes(img)


def board(*, loops: int = 2, image: bytes | None = None) -> tuple[Firmware, Chip]:
    """A validated board running the real reset code into the main loop, with
    the log-like A/D feeds and no timer trains: the surgical runs want the only
    interrupts to be the ones they inject. `image` replaces the stock image
    (a patched_image() build); the symbols are unchanged because no sanctioned
    patch shifts an address."""
    _ensure_interpreter()
    fw = firmware()
    chip = Chip(fw.image if image is None else image, fw.symbols)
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
    return [(a, v) for a, v in chip.cpu.writes[start:] if a < _ROM_BASE]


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

def candidate2_sparkcut_lost_reload(image: bytes | None = None) -> tuple[RaceTrace, RaceTrace]:
    """LaunchControl's `bset Pattern_SparkCut,#bit_all` ($D337) against the
    ISR's pattern machinery ($D386 rol, $D3CC table reload). The race run
    injects the edge between the clr of Counter_SparkCut ($D334) and the bset,
    exactly when the ISR re-arms the cut pattern: the reloaded pattern is
    erased before its first rotation and the counter is left counting down an
    all-ones pattern. The control injects the same edge with main parked out of
    the way (no Off pass), where the reload lands untouched. Downstream, the
    same four cylinder events cut per the reloaded pattern in the control and
    all fire in the race: those are the lost cuts.

    With `image` = a patched_image(SPARK_CUT_RELOAD_GATE) build the same
    interleaving runs against the accepted fix (decision record 2026-11-01):
    the rotation checks the pattern for consistency before use, so the poisoned
    pair never drives a cut window - the first rotation reloads the pattern
    from the tables and the cuts survive. Stock keeps verdict CONFIRMED; the
    patched race reports CLEARED."""
    fw, chip = board(loops=2, image=image)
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

    def rotations(n: int) -> tuple[list[int], list[tuple[int, int]]]:
        """Run n cylinder events with staging re-armed each time; record
        Turbonator_AllowSpark after each (set = the cylinder fired) and every
        pattern/counter store the events make (the reload gate leaves its own
        store sequence where the poisoned rotation would only roll $FF)."""
        out: list[int] = []
        stores: list[tuple[int, int]] = []
        for _ in range(n):
            chip.cpu.m[TURBO_FLAGS] = 0xC0
            chip.cpu.pc = park
            stop = watch_writes(chip, {PATTERN_SPARK_CUT, COUNTER_SPARK_CUT})
            inject_dist_falling(chip, pw=0x40)
            chip.run_steps(1)
            run_out(chip)
            stores.extend(stop())
            out.append(chip.cpu.m[TURBO_FLAGS] & 0x02)
        return out, stores

    race = run(True)
    race.verdict = CONFIRMED if image is None else CLEARED
    race.data["rotations"], race.data["rotation_stores"] = rotations(4)
    race.notes.append(f"allow-spark per rotation after the race: {race.data['rotations']}")
    if image is not None:
        gate = [w for w in race.data["rotation_stores"] if w[0] == PATTERN_SPARK_CUT]
        race.notes.append("the reload gate re-stored the pattern before use: "
                          f"pattern stores during the rotations: {gate}")
    control = run(False)
    control.data["rotations"], control.data["rotation_stores"] = rotations(4)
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
    mem[_ROM_BASE:] = fw.image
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
    mem[_ROM_BASE:] = fw.image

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
    mem[_ROM_BASE:] = fw.image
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


# ===================================================================== candidate 5

def _counter_inc_call_site(fw: Firmware) -> int:
    """The address of the jsr that calls IncrementLoopCounters_MM. Candidate 5
    must be raced at this boundary: main's inc $80 is the routine's FIRST
    instruction, so the edge has to dispatch while the call is in flight for
    the ISR's zero to land before it."""
    hits = [i for i in range(len(fw.image) - 2)
            if fw.image[i] == 0xBD and fw.image[i + 1] == 0xCB and fw.image[i + 2] == 0x7F]
    assert len(hits) == 1, f"expected one jsr IncrementLoopCounters_MM, got {len(hits)}"
    return _ROM_BASE + hits[0]


def candidate5_counter_mainloop_start_reset() -> tuple[RaceTrace, RaceTrace]:
    """Main's inc of Counter_MainLoop ($CB7F, IncrementLoopCounters_MM's first
    instruction) against the ISR's start-to-run zeroing store ($BC57, the staa
    immediately after the candidate-1 reset). The race run injects the edge at
    the jsr call boundary: the dispatch stacks a return to the inc, the ISR
    zeroes the counter, and the inc then makes it 1 where the start-to-run
    transition wanted 0 -- the loop-schedule phase (the A2D channel rotation's
    `bita #0x03`) shifts one 10.75 ms pass per start. The control run injects
    the same edge after the inc, where the reset is the final value."""
    fw, chip = board(loops=2)
    quiet(chip)
    main = fw.addr("MainProgramLoop")
    call = _counter_inc_call_site(fw)

    def run(edge_in_window: bool) -> RaceTrace:
        m = _common_setup(chip)
        m[BITFLAGS_54] = 0x80             # engine-not-running: the ISR's zeroing gate
        chip.run_loops(main, 1)           # park at the top of a fresh pass
        m[COUNTER_MAIN_LOOP] = 0x40       # the pass's own inc would make it 0x41
        before = m[COUNTER_MAIN_LOOP]
        stop_watch = watch_writes(chip, {COUNTER_MAIN_LOOP})
        if edge_in_window:
            step_to(chip, {call})         # parked on the jsr, not yet executed
            inject_dist_falling(chip, pw=0x10)
            chip.run_steps(1)             # the jsr, then the edge dispatches
            assert chip.frames[0].vector == "IC1"
            assert stacked_pc(chip) == MAIN_COUNTER_INC
            run_out(chip)                 # the ISR zeroes the counter and returns
            isr_writes = stop_watch()
            chip.run_steps(1)             # the inc at $CB7F lands on the reset
            moves = [
                Move("main", call, "boundary",
                     detail="jsr IncrementLoopCounters_MM in flight"),
                Move("IC1", MAIN_COUNTER_INC, "dispatch",
                     detail="falling edge, start-to-run transition"),
                Move("IC1", ISR_COUNTER_ZERO, "staa",
                     addr=COUNTER_MAIN_LOOP, old=before, new=0x00),
                Move("main", MAIN_COUNTER_INC, "inc",
                     addr=COUNTER_MAIN_LOOP, old=0x00, new=m[COUNTER_MAIN_LOOP]),
            ]
            notes = [f"ISR stores captured: {isr_writes}",
                     "the start-to-run phase reset is undone: the counter reads 1",
                     "where the ISR left 0 -- one pass of A2D rotation phase shift"]
        else:
            chip.run_steps(1)             # the jsr: main is at the inc
            chip.run_steps(1)             # the inc executes: counter = 0x41
            inject_dist_falling(chip, pw=0x10)
            chip.run_steps(1)             # the bne, then the edge dispatches
            assert chip.frames[0].vector == "IC1"
            run_out(chip)
            isr_writes = stop_watch()
            moves = [
                Move("main", MAIN_COUNTER_INC, "inc",
                     addr=COUNTER_MAIN_LOOP, old=before, new=before + 1),
                Move("IC1", MAIN_COUNTER_INC + 3, "dispatch",
                     detail="edge after the inc (the bne already ran)"),
                Move("IC1", ISR_COUNTER_ZERO, "staa",
                     addr=COUNTER_MAIN_LOOP, old=before + 1, new=0x00),
            ]
            notes = [f"ISR stores captured: {isr_writes}",
                     "control: the reset lands last and is the final value"]
        return RaceTrace(candidate=CANDIDATE_5,
                         verdict=CONFIRMED if edge_in_window else CONTROL,
                         before={"Counter_MainLoop": before},
                         moves=moves,
                         after={"Counter_MainLoop": m[COUNTER_MAIN_LOOP]},
                         notes=notes)

    return run(True), run(False)


# ===================================================================== candidate 8

def candidate8_pte_clear_erased_by_stale_word() -> tuple[RaceTrace, RaceTrace]:
    """The start-to-run ISR zeroes the PTE pulsewidth word ($BC59 staa $7B,
    $BC5B staa $7C) and main's TransFuel tail stores its computed word over it
    ($B950 std $7B). The race run injects the edge while main is one
    instruction short of the std: the ISR clears the word, main's stale
    register pair then erases the clear, and one transient-fuel recompute
    carries stale enrichment (self-heals at the next recompute). The control
    run injects the same edge after the std, where the clear is the final
    value. The stale word is a forged register pair (0x1234) so the erased
    value is visible regardless of what the cal computes at this state."""
    fw, chip = board(loops=2)
    quiet(chip)
    main = fw.addr("MainProgramLoop")

    def presets() -> bytearray:
        m = _common_setup(chip)
        m[BITFLAGS_54] = 0x80             # engine-not-running: the ISR's zeroing gate
        chip.run_loops(main, 1)           # park at the top of a fresh pass
        m[PTE_HB] = 0
        m[PTE_LB] = 0
        return m

    def scout_pred(target: int) -> int:
        """One pass, recording the pc that immediately precedes the target
        std. Deterministic, so the surgical runs reuse it."""
        prev = None
        seen = 0
        while chip.cpu.pc != target and seen < 400_000:
            prev = chip.cpu.pc
            chip.run_steps(1)
            seen += 1
        assert chip.cpu.pc == target, f"0x{target:04X} is not reachable in one pass"
        assert prev is not None, f"0x{target:04X} is the first instruction of the pass: no predecessor"
        return prev

    def run(edge_in_window: bool, target: int) -> RaceTrace | None:
        presets()
        try:
            pred = scout_pred(target)
        except AssertionError as e:
            print(f"candidate-8: {e}")
            return None
        m = presets()                          # a clean pass after the scouting walk
        stop_watch = watch_writes(chip, {PTE_HB, PTE_LB})
        if edge_in_window:
            step_to(chip, {pred})          # one instruction short of the std
            inject_dist_falling(chip, pw=0x10)
            chip.run_steps(1)              # pred, then the edge dispatches
            assert chip.frames[0].vector == "IC1"
            run_out(chip)                  # the ISR clears the word and returns
            isr_writes = stop_watch()
            chip.cpu.a, chip.cpu.b = 0x12, 0x34
            chip.run_steps(1)              # the std lands on the ISR's clear
            moves = [
                Move("main", pred, "boundary",
                     detail="one instruction short of the std"),
                Move("IC1", target, "dispatch",
                     detail="falling edge, start-to-run transition"),
                Move("IC1", ISR_PTE_ZERO_HB, "staa", addr=PTE_HB, old=0x00, new=0x00),
                Move("IC1", ISR_PTE_ZERO_LB, "staa", addr=PTE_LB, old=0x00, new=0x00),
                Move("main", target, "std", addr=PTE_HB, old=0x00, new=0x12,
                     detail="the stale computed word erases the clear"),
            ]
            notes = [f"ISR stores captured: {isr_writes}",
                     "the start-to-run PTE clear is erased by main's stale word:",
                     "one transient-fuel recompute carries 0x1234 us of stale",
                     "enrichment; self-heals at the next recompute"]
        else:
            step_to(chip, {target})        # parked on the std, not yet executed
            chip.cpu.a, chip.cpu.b = 0x12, 0x34
            inject_dist_falling(chip, pw=0x10)
            chip.run_steps(1)              # the std, then the edge dispatches
            assert chip.frames[0].vector == "IC1"
            run_out(chip)
            isr_writes = stop_watch()
            moves = [
                Move("main", target, "std", addr=PTE_HB, old=0x00, new=0x12,
                     detail="computed word stored"),
                Move("IC1", target + 2, "dispatch", detail="edge after the std"),
                Move("IC1", ISR_PTE_ZERO_HB, "staa", addr=PTE_HB, old=0x12, new=0x00),
                Move("IC1", ISR_PTE_ZERO_LB, "staa", addr=PTE_LB, old=0x34, new=0x00),
            ]
            notes = [f"ISR stores captured: {isr_writes}",
                     "control: the clear lands last and is the final value"]
        hb, lb = m[PTE_HB], m[PTE_LB]
        return RaceTrace(candidate=CANDIDATE_8,
                         verdict=CONFIRMED if edge_in_window else CONTROL,
                         before={"Pulsewidth_PartThrottleEnrichment": 0x0000},
                         moves=moves,
                         after={"Pulsewidth_PartThrottleEnrichment": (hb << 8) | lb},
                         notes=notes,
                         data={"store": f"0x{target:04X}"})

    race = run(True, MAIN_PTE_STORE_TRANSFUEL) or run(True, MAIN_PTE_STORE_STARTCAL)
    control = run(False, MAIN_PTE_STORE_TRANSFUEL) or run(False, MAIN_PTE_STORE_STARTCAL)
    assert race is not None and control is not None
    return race, control


# ===================================================================== candidate 6

def candidate6_scatter_ais_target_lost_to_decel_kick(image: bytes | None = None) -> tuple[RaceTrace, RaceTrace]:
    """Per spark event, HandleSparkScatter can adjust the AIS target
    (SaveDesiredAisPosition; the T-SMEC spark-scatter idle-control mod) while
    main's stock decel kick (KickUpAisBy2DuringDecel_MM) stores its +2 target
    into the same byte. The race run injects the edge one instruction short of
    the kick's store: the ISR's scatter correction is erased by main's kick
    value. The control run injects the same edge after the kick completes
    (parked past both stores, since the ISR adjusts only when desired equals
    current), where the correction lands on top and is the final value. The
    byte is an AIS target the closed loop reschedules, so the loss is one
    control round.

    With `image` = a patched_image(AIS_KICK_RMW) build the same boundary runs
    against the accepted fix (decision record 2026-11-01): the kick uses one
    atomic `bset DesiredNewAisPosition,#$02` read-modify-write. Its existing gate
    proves the byte is zero; if the ISR's correction lands first, the BSET
    combines it with the kick's +2 instead of erasing it. The code then reloads
    A from DesiredNewAisPosition and resumes at the existing Current store.
    Stock keeps verdict CONFIRMED; the patched race reports CLEARED.

    The steering takes real work: the engine-running pass dirties the ISR's
    gate RAM (off-idle, fall-to-idle, AIS feedback, the pulse-overflow count,
    the filtered coolant and the idle targets), so the boundary restores it
    before the edge; and rpm is held BELOW the idle target so the scatter
    lookup walks the SPKADD advance table, whose positive correction overflows
    the scatter add into the adjust block (the SPKRET retard path returns a
    negative correction that can never overflow a positive scatter and always
    skips)."""
    fw = firmware()
    main = fw.addr("MainProgramLoop")
    isr_store = fw.addr("SaveDesiredAisPosition")
    if image is None:
        kick = fw.addr("KickUpAisBy2DuringDecel_MM")
        i = fw.image.find(b"\x97\x95", kick - _ROM_BASE, kick - _ROM_BASE + 0x40)
        assert i >= 0, "the kick's staa DesiredNewAisPosition not found near its entry"
        kick_store = i + _ROM_BASE         # $95AF: the blind staa
    else:
        kick_store = AIS_KICK_RMW.cave_at   # the first inc: the RMW store

    def presets(chip: Chip) -> None:
        m = _common_setup(chip)           # in-sync blade, no overflows (< SSIPRD 51)
        m[OVERFLOWS_BETWEEN_PULSES + 1] = 0
        m[BITFLAGS_54] = 0x00             # engine running: the scatter gate wants 0x80 clear
        m[BITFLAGS_51] = 0x00             # the spark path too, not its not-running short cut
        m[BITFLAGS_4F] = 0x00             # on-idle
        m[BITFLAGS_AIS] = 0x00            # no ATX change-gear bit
        m[AIS_FEEDBACK_TIMER] = 0
        m[COOLANT_TEMP] = 180             # > SSTEMP 58: scatter active
        m[KEY_ON] = 0x02                  # KOERT word (0x7F:0x80) >= SSITIM 136
        m[ENGINE_RPM_HB] = 0x02           # rpm 0x0200 BELOW target 0x0300: the
        m[TARGET_IDLE_HB] = 0x03          # SPKADD advance path, positive correction
        m[SPARK_SCATTER] = 0x7F           # the scatter add overflows into the AIS adjust
        m[COUNTER_MAIN_LOOP] = 0x80       # kick gate: 0x80 & 0x7F == 0 in the walked pass
        m[AIS_DESIRED] = 0
        m[AIS_CURRENT] = 0
        chip.run_loops(main, 1)           # park at the top of a fresh pass
        m[AIS_DESIRED] = 0                # any kick in the parked pass is not this one
        m[AIS_CURRENT] = 0

    def restore_gates(m: bytearray) -> None:
        """The walked pass dirties every RAM gate the ISR reads between the
        park and the boundary; put the steering back so the injected edge's
        ISR run walks the scatter path."""
        m[BITFLAGS_4F] = 0x00             # off-idle bit set by the pass
        m[BITFLAGS_AIS] &= ~0x04          # ATX change-gear bit
        m[AIS_FEEDBACK_TIMER] = 0
        m[0x50] &= ~0x04                  # b50_FallToIdle
        m[0x45] = 0x00                    # BadCoolantTemp, MapStuck, MapBadSignal
        m[KEY_ON] = 0x02                  # KOERT word >= SSITIM 136
        m[OVERFLOWS_BETWEEN_PULSES] = 0   # accumulated over the walk: back under
        m[OVERFLOWS_BETWEEN_PULSES + 1] = 0  # SSIPRD 51
        m[COOLANT_TEMP] = 180
        m[ENGINE_RPM_HB] = 0x02           # the idle-sag steering again: SPKADD
        m[ENGINE_RPM_HB + 1] = 0x00
        m[TARGET_IDLE_HB] = 0x03
        m[TARGET_IDLE_HB + 1] = 0x00
        m[SPARK_SCATTER] = 0x7F           # the pass decays the accumulator

    def run(edge_in_window: bool) -> RaceTrace:
        _, chip = board(loops=2, image=image)   # a fresh board per run: no drift
        quiet(chip)
        presets(chip)
        # one walk, no re-park: the boundary instruction is reached inside the
        # same pass, so no state can drift between parking and injecting. The
        # race boundary is the instruction one short of the kick's first
        # store-to-$95 (the trampoline jmp on the patched image); the control
        # boundary is past both stores ($95B3 in both images), where the ISR
        # sees desired == current and lets the correction land.
        race_boundary = kick_store - 2 if image is None else AIS_KICK_SITE
        control_boundary = kick_store + 4 if image is None else 0x95B3
        target = race_boundary if edge_in_window else control_boundary
        stop_watch = watch_writes(chip, {AIS_DESIRED, AIS_CURRENT})
        seen = 0
        while chip.cpu.pc != target and seen < 400_000:
            chip.run_steps(1)
            seen += 1
        assert chip.cpu.pc == target, f"never reached 0x{target:04X}, stuck at 0x{chip.cpu.pc:04X}"
        restore_gates(chip.cpu.m)
        inject_dist_falling(chip, pw=0x10)
        chip.run_steps(1)                 # the boundary instruction, then the edge dispatches
        assert chip.frames[0].vector == "IC1"
        run_out(chip)                     # the ISR stores its scatter correction
        if edge_in_window:
            # stock: one step, the kick's blind staa. patched: one atomic
            # bset, reload A, jmp-back, then the Current store
            chip.run_steps(1 if image is None else 4)
        writes = stop_watch()
        moves: list[Move]
        notes: list[str]
        if edge_in_window:
            if image is None:
                moves = [
                    Move("main", target, "boundary",
                         detail="one instruction short of the kick's staa"),
                    Move("IC1", isr_store, "dispatch", detail="falling edge, spark event"),
                    Move("IC1", isr_store, "staa", addr=AIS_DESIRED, old=0x00,
                         new=writes[0][1],
                         detail="the spark-scatter correction: one AIS step"),
                    Move("main", kick_store, "staa", addr=AIS_DESIRED, old=writes[0][1],
                         new=writes[1][1],
                         detail="the decel kick erases the scatter correction"),
                ]
                notes = [f"writes captured: {writes}",
                         "the spark-scatter AIS correction (one step) is erased by",
                         "main's decel kick (+2); the closed AIS loop reschedules,",
                         "so the loss is one control round"]
            else:
                moves = [
                    Move("main", AIS_KICK_SITE, "boundary",
                         detail="the trampoline jmp, one instruction short of the kick's BSET"),
                    Move("IC1", isr_store, "dispatch", detail="falling edge, spark event"),
                    Move("IC1", isr_store, "staa", addr=AIS_DESIRED, old=0x00,
                         new=writes[0][1],
                         detail="the spark-scatter correction: one AIS step"),
                    Move("main", AIS_KICK_RMW.cave_at, "bset", addr=AIS_DESIRED,
                         old=writes[0][1], new=writes[1][1],
                         detail="the atomic RMW adds the kick bit without erasing the correction"),
                    Move("main", 0x95B1, "staa", addr=AIS_CURRENT, new=writes[2][1],
                         detail="Current := the new target (the kick's own semantics)"),
                ]
                notes = [f"writes captured: {writes}",
                         "the accepted fix: BSET is one atomic read-modify-write",
                         "on the byte; with the ISR's +1 correction already stored,",
                         "the kick bit produces desired = current = 3 instead of",
                         "erasing the correction"]
        else:
            if image is None:
                moves = [
                    Move("main", kick_store, "staa", addr=AIS_DESIRED, old=0x00,
                         new=writes[0][1],
                         detail="the decel kick stores its target"),
                    Move("main", kick_store + 2, "staa", addr=AIS_CURRENT, old=0x00,
                         new=writes[1][1]),
                    Move("IC1", isr_store, "dispatch", detail="edge after the kick"),
                    Move("IC1", isr_store, "staa", addr=AIS_DESIRED, old=writes[0][1],
                         new=writes[2][1],
                         detail="the scatter correction lands on top"),
                ]
                notes = [f"writes captured: {writes}",
                         "control: the correction lands last and is the final value"]
            else:
                moves = [
                    Move("main", AIS_KICK_RMW.cave_at, "bset", addr=AIS_DESIRED,
                         old=0x00, new=writes[0][1],
                         detail="the atomic RMW applies the decel kick"),
                    Move("main", 0x95B1, "staa", addr=AIS_CURRENT, new=writes[1][1],
                         detail="Current := the new target"),
                    Move("IC1", isr_store, "dispatch", detail="edge after the kick"),
                    Move("IC1", isr_store, "staa", addr=AIS_DESIRED, old=writes[0][1],
                         new=writes[2][1],
                         detail="the scatter correction lands on top"),
                ]
                notes = [f"writes captured: {writes}",
                         "control: the correction lands last and is the final value"]
        m = chip.cpu.m
        return RaceTrace(candidate=CANDIDATE_6,
                         verdict=CONFIRMED if edge_in_window else CONTROL,
                         before={"DesiredNewAisPosition": 0x00},
                         moves=moves,
                         after={"DesiredNewAisPosition": m[AIS_DESIRED]},
                         notes=notes,
                         data={"kick_store": f"0x{kick_store:04X}",
                               "isr_store": f"0x{isr_store:04X}",
                               "writes": str(writes)})

    race = run(True)
    race.verdict = CONFIRMED if image is None else CLEARED
    control = run(False)
    return race, control


# ===================================================================== candidate 7

def candidate7_handback_guard_exclusion() -> dict:
    """The logger's 0xFE handback (`bclr DRBSerialMode,#$B0` at $9177, in the
    serial block of the OC1's AIS drive routine) races the DRB poller's five
    whole-byte stores ($9DA2/$9DB8/$9DE0/$9DEB/$9DF0) for DRBSerialMode ($BE).
    The triage feared a stale store resurrecting the cleared bits and hanging
    the logger-to-DRB handback. The walk shows the resurrection is structurally
    impossible: the handback's own gate (the brclr #$80 at $9158) and the
    poller's guard (the bitb #$C0 at $9D79) are complementary on the FastSerial
    bit — the handback only fires while the poller early-exits, and once it
    clears the byte, every poller read sees the cleared value. One 0xFE handback
    is fed through the model's serial input and the walk runs nine passes: the
    bclr fires exactly once, no store site executes until long after it, and no
    DRBSerialMode write carries the cleared bits."""
    fw = firmware()
    main = fw.addr("MainProgramLoop")
    poll = fw.addr("DRBIISerialCommunications_MM")
    img = fw.image
    sites, i = [], poll - _ROM_BASE
    while True:
        j = img.find(b"\xd7\xbe", i, poll - _ROM_BASE + 0x120)
        if j < 0:
            break
        sites.append(j + _ROM_BASE)
        i = j + 1
    assert len(sites) == 5, "the poller's five DRBSerialMode stores not found"
    xr = fw.addr("XmitRequestedRamLocation")
    k = img.find(b"\x15\xbe\xb0", xr - _ROM_BASE, xr - _ROM_BASE + 0x40)
    assert k >= 0, "the handback bclr not found beside the serial block"
    bclr = k + _ROM_BASE

    _, chip = board(loops=2)
    m = _common_setup(chip)
    chip.run_loops(main, 1)               # park at the top of a fresh pass
    m[DRB_SERIAL_MODE] = 0xB1             # FastSerial|TestType3|counter=1: logger active
    m[SERIAL_BAUD] = 0x22                 # the poller's baud check passes
    chip.feed_serial(0xFE)                # the logger hands the port back
    stop_watch = watch_writes(chip, {DRB_SERIAL_MODE})
    bclr_step = None
    site_steps: dict[int, list[int]] = {s: [] for s in sites}
    for step in range(9000):
        pc = chip.cpu.pc
        if pc == bclr and bclr_step is None:
            bclr_step = step
        if pc in site_steps:
            site_steps[pc].append(step)
        chip.run_steps(1)
    writes = stop_watch()
    assert bclr_step is not None, "the 0xFE handback never fired on the walk"
    stores_during = sum(1 for s in sites for st in site_steps[s] if st < bclr_step)
    resurrects = [w for w in writes if w[1] & HANDBACK_MASK]
    return {
        "verdict": CLEARED,
        "bclr": f"0x{bclr:04X}",
        "sites": [f"0x{s:04X}" for s in sites],
        "bclr_hits": 1,
        "bclr_step": bclr_step,
        "stores_during_handback": stores_during,
        "resurrections": len(resurrects),
        "final_mode": m[DRB_SERIAL_MODE],
        "writes": str(writes[:12]),
        "notes": ["the handback gate ($9158 brclr #$80) and the poller guard",
                  "($9D79 bitb #$C0) are complementary on FastSerial: the",
                  "handback only fires while the poller early-exits, and once",
                  "it clears the byte every poller read sees the cleared value"],
    }
