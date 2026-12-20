"""Scenario runner: the real firmware from reset through named driving
scenarios, one CSV trace per scenario, gated against the budgets.

`Firmware` (firmware.py) answers "what does this routine compute?" and `Chip`
(hardware.py) answers "does the firmware live within its timing budget?" for
one boot at fixed rpm. This module answers "what did the ECU do through a
drive cycle, and did anything exceed its budget?": it boots the real image the
way the car boots, scripts the harness (distributor edges, speedometer edges,
A/D counts, PIA/switch inputs) through each named scenario, records what the
main loop did every pass, and fails loudly when a budget is blown.

Scenarios
---------
key_on, cranking, idle, rev, part_throttle, full_boost, overboost, lift,
decel_fuel_cut, key_off -- see `default_scenarios()`. Each is a `Scenario`:
piecewise rpm/mph scripts that are turned into timer edges the same way
`Chip.dist_train`/`speedo_train` build them, A/D breakpoints for the MAP,
battery, O2, TPS, coolant and ambient channels, and optional harness events
(things only a wire can do, like dropping the ignition sense line at key-off).

Traces
------
One CSV per scenario, one row per main-loop pass, taken when the loop arrives
at the wait-for-the-next-slot spin: time, loop body time in microseconds, the
loop's stack high-water mark (SP low against the 0xFF top), injector pulse
width, spark advance, dwell, wastegate duty, RPM/MAP/baro, which fuel-cut
flag (if any) the firmware raised, the output register snapshot, and the
active fault codes decoded from the 0x1E-0x25 index list through the firmware's
own ErrorCodesToDash_Table.

Budgets
-------
- loop time: the main loop self-paces to the 10.75 ms slot; the body (arrival
  to the spin) must fit it. Worst body over 10,750 us fails.
- stack: 38 bytes reserved at 0xDA-0xFF (notes/firmware-enhancements.md). The
  gate hard-fails when a scenario's worst depth passes 34 bytes, leaving less
  than 4 bytes of headroom.
- ROM layout: the calibration must end where the code begins and both must fit
  the code region, and every vector must land where the firmware's symbol
  table says (Chip.validate_vectors).

A breach raises BudgetError naming the scenario, the budget and the worst
point (which loop, at what simulated time). Every scenario still reports its
worst loop time and worst stack depth in the summary, budget or not.

Determinism
-----------
Everything is integer-scheduled (the event heap keys on E cycles) and nothing
reads the wall clock, so two runs on the same inputs produce byte-identical
traces; test_scenarios.py asserts it.

Where the runner had to judge (documented, not hidden)
------------------------------------------------------
- Scenario stimulus is scripted edges, not `dist_train`: a train cannot be
  re-rated mid-run, and a rev is a changing rpm. Edges are generated
  revolution by revolution from the rpm script (period from the rpm at the
  start of each revolution), which is what an accelerating distributor does.
- The boot A/D defaults mirror `hardware.boot()` (battery ~13 V, warm
  coolant, closed throttle); scenarios override per script. The MAP channel
  is fed 0x55 from t=0 so the key-on barometric read settles at ambient
  instead of the power-on 0xFF default.
- Key-off is modelled as the ignition-coil/injector sense lines (PIA2 port B
  bits 2:0) going low, the boot check whose failure routes the firmware into
  Stop_Routine; the runner stops the scenario there and records the hit.
- Injector PW and dwell are recorded as raw timer counts: their display
  scales live in cal/parser.py (MPScan tags) and are not re-derived here.
  Spark advance is converted to degrees (raw/2), the same scale
  firmware.py's spark_check uses.
- The scenario durations are sized so the whole set is a few hundred
  simulated main loops: enough passes for each mechanism to engage, few
  enough that the full run stays minutes, not hours (each loop is ~8-11k
  interpreted instructions).

What the traces show against this fixture build (all measured, and the
scenario notes carry their share of it):
- the rpm word reads twice the scripted crank rpm (750 script -> 1499);
  the scale is the firmware's own math, recorded raw;
- MapValue tracks a MAP channel fed constantly from t=0 exactly, count for
  count, and BaroPressure settles at the ambient feed (0x55);
- key-on shows the prime shot on the injector word (0x1ACE);
- the driver-verification codes 42/43/44 appear in running scenarios a few
  hundred milliseconds in: the model's driver-sense lines are static
  pull-ups, so the verifications see no driven feedback. Deterministic, and
  part of what the scenario induced;
- code 45 (overboost) reaches the 0x1E-0x25 list only after the throw has
  debounced ~9 times through a PIA-side counter, so it latches several
  hundred milliseconds of sustained condition after the fuel cut;
- the decel fuel cut engages in decel_fuel_cut (observed). The old "never
  engages" verdict came from three stimulus gaps, not firmware limits: (1) the
  single-blade distributor never made the firmware decide the engine was running
  (BitFlags_54 bit 7 stayed set, so KeyOnOrEngineRunningTime never counted and the
  DFC gate returned early); (2) the throttle never read as idle (the firmware
  learns TPS minimum 4 counts at key-on, below THRLOW, so a legal closed-throttle
  reading is "off idle" until the brake/high-rpm/low-MAP self-cal raises it);
  (3) rpm words are 8x rpm on the real distributor (4 blades per cam rev, the old
  stimulus gave 1), so DCLRPH/DFRPMH are in reach at ordinary decel rpm. Costs
  ~8 simulated seconds of running (the run-time byte counts once per 256 loops);
- key-off reaches Stop_Routine in key_off (observed). The old "RTI is not
  enabled" explanation was wrong about the cause: v19 indeed never sets RTII
  (inferred from the ASM, whose only TMSK2 write is SetupSystemRegisters, and
  observed: no RTI interrupt ever fires), but the shutdown does not use the RTI.
  The main loop calls GetControlFeedback_DetermineIfShutdownRequired_MM every pass
  and with BitFlags_2e bit 3 set and the three PIA2 port B sense inputs reading
  low it falls into Shutdown_Routine then Stop_Routine in two loops. The model
  masked the low sense lines because PIA reads returned the output latch OR the
  pins; with the MC6821 DDR model (bring_up turns it on) input bits read the pins.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ..cal.parser import CalFile
from ..platform import TSMEC_V19
from .firmware import Firmware
from .hardware import Chip, HardwareError

_ROM = TSMEC_V19.need_window("rom")
_ROM_BASE = _ROM.start                            # image offset 0 (ticket 03)

# ---- budgets
LOOP_BUDGET_US = 10_750.0        # the 0x2B = 43 tick slot at 4 us/tick (ASM L1624)
STACK_TOP = 0xFF                 # SP reset value (LDS #0x00FF in the boot code)
STACK_FLOOR = 0xDA               # last reserved byte; 0xDA-0xFF is the stack
STACK_BUDGET = 0x100 - STACK_FLOOR   # 38 bytes
STACK_FAIL_DEPTH = 34            # hard fail at 34: keep 4 bytes of headroom

CODE_END = 0xFEA0                # copyright strings and vectors after this
FAULT_REGS = tuple(range(0x1E, 0x26))    # ErrorBitRegister0..Stored3: an MRU index list
DASH_TABLE_MAX = 50              # ErrorCodesToDash_Table is 5 rows of 10 bytes

# A/D channels, from what the firmware reads out of each scan group:
# PE0-3 scan -> ADR1..4 = MAP, battery, O2, TPS; PE4-7 scan -> coolant,
# charge temp, knock, ambient (boot() feeds 1, 2, 3, 4 and 7).
AD_MAP, AD_BATTERY, AD_O2, AD_TPS = 0, 1, 2, 3
AD_COOLANT, AD_CHARGE, AD_KNOCK, AD_AMBIENT = 4, 5, 6, 7
COOLANT_HOT = 0x20              # low counts = hot: CoolantTemp reads 0xFF (> DCLMCT 0xD2)

# fault codes the trace can show, names from the ASM's bit definitions next to
# the ErrorBitRegister equates (the service-manual numbering, BCD in the table)
FAULT_NAMES = {
    11: "not cranked since battery disconnect", 12: "memory standby lost",
    13: "MAP pneumatic", 14: "MAP electrical", 15: "vehicle distance sensor",
    16: "battery voltage sense", 17: "engine running too cool",
    21: "oxygen sensor", 22: "coolant temp sensor", 23: "charge temp sensor",
    24: "throttle position", 25: "AIS motor", 26: "injector current",
    27: "injector driver", 31: "purge solenoid", 32: "EGR solenoid",
    33: "A/C cutout relay", 34: "speed control solenoid", 35: "radiator fan relay",
    36: "wastegate solenoid", 37: "baro read solenoid", 41: "charging system",
    42: "auto shutdown relay", 43: "ignition coil control", 44: "loss of FJ2",
    45: "overboost", 46: "battery volts high", 47: "battery volts low",
    51: "stuck lean", 52: "stuck rich", 53: "prom checksum", 54: "distributor sync",
}

# Turbonator_Flags bits (RAM 0xD5), for the fuel_cut trace column
TURB_DFC = 0x01                  # Turbonator_DecelFuelCut
TURB_MAIN_FUEL_OFF = 0x04        # Turbonator_MainFuelOff
TURB_OVER_REV = 0x10             # Turbonator_OverRev


class BudgetError(Exception):
    """A scenario exceeded a budget; names the scenario and the worst point."""


# ---------------------------------------------------------------- scenarios
@dataclass
class Scenario:
    """A scripted drive: piecewise rpm/mph (ms, value) turned into timer
    edges, A/D breakpoints (ms, counts) held between points, and harness
    events (ms, label, fn(chip)) for the things only a wire can do."""
    name: str
    duration_ms: float
    rpm: list = field(default_factory=list)          # [(t_ms, rpm)] piecewise linear
    mph: list = field(default_factory=list)
    ad: dict = field(default_factory=dict)           # channel -> [(t_ms, counts)]
    events: list = field(default_factory=list)       # [(t_ms, label, fn(chip))]
    note: str = ""                                   # what the scenario is for
    # Distributor shape. The default (1 edge pair per cam revolution, no sync
    # line) is the original single-blade stimulus, kept so the older scenarios'
    # traces do not move. dist_pulses=4 with dist_sync=True is the real
    # distributor: four reference blades per cam revolution and a window-blade
    # sync line (switch port bit 5), without which the firmware never decides
    # the engine is running (BitFlags_54 bit 7 stays set).
    dist_pulses: int = 1
    dist_sync: bool = False
    brake: list = field(default_factory=list)        # [(t_ms, on)] brake switch (sw2 bit 6)

    def value_at(self, script, t_ms, default=0.0):
        """The script value at t_ms: step at the first point, linear between
        points, last value held to the end."""
        if not script:
            return default
        if t_ms <= script[0][0]:
            return script[0][1]
        for (t0, v0), (t1, v1) in zip(script, script[1:]):
            if t_ms <= t1:
                f = (t_ms - t0) / (t1 - t0) if t1 > t0 else 0.0
                return v0 + (v1 - v0) * f
        return script[-1][1]


def default_scenarios(cal: CalFile) -> list[Scenario]:
    """The ten stock scenarios, with stimulus levels chosen against this tune
    and against what the firmware demonstrably does with them. Three things
    the scripts work around, all measured on this fixture build:

    - MAP is fed at a constant count from t=0. The per-edge MAP update runs
      in the distributor interrupt and samples ADR1 whenever the edge lands,
      which races the A/D scan-group flip: mid-run MAP steps either read the
      coolant counts or trip the stuck-sensor latch, after which the firmware
      simulates MAP from TPS and the scripted MAP never lands again. Fed
      constantly from t=0, MapValue tracks the channel exactly.
    - The decel fuel cut engages, but only under the full list of conditions the
      firmware checks: engine running (real distributor: dist_pulses=4 with the
      window-blade sync line), KeyOnOrEngineRunningTime above DCLMER, hot coolant,
      speed under MPHREF, TPS at idle, rpm over TargetIdleSpeed by DCLRPH. See the
      decel_fuel_cut scenario note for how each is driven.
    - Key-off reaches Stop_Routine: the shutdown check runs in the main loop (no
      RTI needed). The scenario drops the PIA2 driver-sense lines; with the DDR
      model they read low and the firmware stops.

    Overboost levels come from the cal: MapValue - BaroPressure past MPSHFA
    trips code 45 immediately, past MPSHFT it arms the countdown, below that
    it never arms. Full boost is scripted just under the arm point (this car's
    MPSHFT is 0x%02X) precisely so the pull stays clean, and the overboost
    scenario past the absolute point (MPSHFA 0x%02X) so it trips immediately.
    """ % (cal.raw("MPSHFT"), cal.raw("MPSHFA"))
    ambient = 0x55                   # the key-on barometric read
    below_ob_arm = 0x55 + cal.raw("MPSHFT") - 4    # boost without arming the fault
    overboost_map = 0xE8             # past MPSHFA absolute: code 45 immediately
    wot, closed = 0xD0, 0x30

    def base(name, duration_ms, note="", **kw):
        ad = {
            AD_MAP: [(0, ambient)],
            AD_BATTERY: [(0, 0xC2)],     # ~13 V running, sagged while cranking
            AD_O2: [(0, 0x26)],
            AD_TPS: [(0, closed)],
            AD_COOLANT: [(0, 0x90)],     # warm
            AD_AMBIENT: [(0, 0x50)],
        }
        for ch, pts in kw.pop("ad", {}).items():
            ad[ch] = pts
        return Scenario(name=name, duration_ms=duration_ms, ad=ad, note=note, **kw)

    return [
        base("key_on", 500,
             "ignition on, engine stopped: the boot path, the key-on baro "
             "read and the prime pulse. No distributor edges at all, so the "
             "rpm/speed math never runs",
             rpm=[(0, 0)], mph=[(0, 0)]),
        base("cranking", 800,
             "starter cranking at 200 rpm with the battery sagged to ~10 V: "
             "below the overflow boundary, so the firmware should flag "
             "starting fuel. Expect code 43: the coil-driver verification "
             "wants feedback the model's static sense lines cannot give",
             rpm=[(0, 200)], mph=[(0, 0)],
             ad={AD_BATTERY: [(0, 0x9A)]}),
        base("idle", 800,
             "warm idle at 750 rpm with a 30 mph log-like speedo train: the "
             "quiescent case the loop budget was measured against",
             rpm=[(0, 750)], mph=[(0, 30)]),
        base("rev", 1000,
             "a throttle blip in neutral: 750 to 3200 rpm and back, TPS "
             "following the pedal, no road speed",
             rpm=[(0, 750), (300, 3200), (700, 3200), (1000, 900)],
             mph=[(0, 0)],
             ad={AD_TPS: [(0, closed), (250, 0x78), (700, 0x70), (950, closed)],
                 AD_MAP: [(0, ambient)]}),
        base("part_throttle", 800,
             "steady light cruise: 2000 rpm, part TPS, moderate MAP",
             rpm=[(0, 2000)], mph=[(0, 40)],
             ad={AD_TPS: [(0, 0x7A)], AD_MAP: [(0, 0x86)]}),
        base("full_boost", 1200,
             "a full-throttle pull: rpm climbing 2500 to 5200 at MAP 0xA0, "
             "just under the cal's overboost arm point (MPSHFT), so the pull "
             "is honest boost without the fault",
             rpm=[(0, 2500), (1200, 5200)], mph=[(0, 35), (1200, 70)],
             ad={AD_TPS: [(0, wot)], AD_MAP: [(0, below_ob_arm)]}),
        base("overboost", 1300,
             "boost past the cal's absolute overboost point: MAP 0xE8 puts "
             "MapValue - BaroPressure at 0x93, over MPSHFA (0x66), so the "
             "firmware cuts fuel within ~15 loops. The dash code itself "
             "latches later (loop ~58 here): the throw debounces through a "
             "PIA-side counter that needs ~9 throws before code 45 enters "
             "the 0x1E-0x25 register list, and the exact phase depends on "
             "the distributor timing, so the rev step is scripted at 250 ms",
             rpm=[(0, 750), (250, 3000)], mph=[(0, 45)],
             ad={AD_TPS: [(0, wot)], AD_MAP: [(0, overboost_map)]}),
        base("lift", 900,
             "throttle slammed shut mid-pull: TPS to closed at 150 ms while "
             "rpm coasts 4500 down to 2000. This stimulus uses the single-blade "
             "distributor, so the engine is never considered running and the "
             "decel cut cannot engage here; see decel_fuel_cut for the cut",
             rpm=[(0, 4500), (900, 2000)], mph=[(0, 55)],
             ad={AD_TPS: [(0, wot), (150, closed)],
                 AD_MAP: [(0, below_ob_arm)]}),
        base("decel_fuel_cut", 11_500,
             "closed-throttle decel at near-zero road speed, hot engine: the "
             "firmware's decel fuel cut (CalculateTargetIdleSpeedAndAisPosition_MM "
             "raises Turbonator_DecelFuelCut, ControlEngineCutout_MM then sets "
             "MainFuelOff). Needs, all driven here: the engine recognised as "
             "running (real 4-blade distributor with a window-blade sync line), "
             "KeyOnOrEngineRunningTime above DCLMER (it counts once per 256 "
             "loops, so ~8 s of running), coolant above DCLMCT, road speed under "
             "MPHREF, throttle at idle (TPS within 2 counts of the learned "
             "minimum; the minimum is learned upward by the brake/high-rpm/low-MAP "
             "self-cal while TPS reads 0x50), and rpm over TargetIdleSpeed by "
             "more than DCLRPH (cut) and DFRPMH (injectors off). rpm then falls "
             "back to idle and the cut releases",
             rpm=[(0, 750), (700, 750), (900, 2600), (10_000, 2600), (11_000, 1350)],
             mph=[(0, 0)],
             ad={AD_MAP: [(0, 0x10)],              # decel vacuum, fed constant from t=0
                 AD_COOLANT: [(0, COOLANT_HOT)],
                 AD_TPS: [(0, closed), (900, 0x50), (1500, 0x21)]},
             dist_pulses=4, dist_sync=True,
             brake=[(900, True)]),
        base("key_off", 600,
             "key-on, then ignition dropped at 200 ms: the battery sense "
             "collapses (B+ unwinding) and the PIA2 driver-sense lines go "
             "low. The main loop's GetControlFeedback_DetermineIfShutdownRequired_MM "
             "sees the three sense inputs low and walks Shutdown_Routine into "
             "Stop_Routine within a couple of loops; the runner stops there and "
             "records the hit. No RTI involved: v19 never sets RTII",
             rpm=[(0, 0)], mph=[(0, 0)],
             ad={AD_BATTERY: [(0, 0xC2), (200, 0x10)]},
             events=[(200, "ignition_sense_low",
                      lambda chip: setattr(chip, "pia2_b_in", 0))]),
    ]



# ------------------------------------------- log-replay idle builder (ticket 28)
# The stimulus the ticket-28 trace note (`.scratch/windows-smoke-2026-12/issues/
# 28-emulator-trace-note.md`) measured as the smallest idle that matches the
# car: the real four-blade distributor with the window-blade sync line
# (without it the firmware never decides the engine is running and spends the
# whole run on the key-on prime / starting-fuel paths), every channel fed at
# ONE constant count from t=0 (the per-edge MAP update races the A/D
# scan-group flip on any mid-run step), and a run long enough for the start
# fuel to decay into run fuel.
TPS_LEARNED_MINIMUM = 4           # the closed-throttle count the firmware learns at key-on
REPLAY_IDLE_DURATION_MS = 8000.0  # the start fuel has decayed and the idle has settled by ~8 s


def replay_idle(*, rpm: float, mph: float = 0.0, map_counts: int = 0x55,
                tps_counts: int = 0, battery_counts: int = 0xC2,
                o2_counts: int = 0x26, coolant_counts: int = 0x90,
                ambient_counts: int = 0x55,
                duration_ms: float = REPLAY_IDLE_DURATION_MS,
                name: str = "replay_idle") -> Scenario:
    """A steady idle stimulus for the log-replay harness (tsmec.emu.replay_check)
    and for probing the emulator against a logged idle, built the way the
    ticket-28 trace note says the car matches:

    - the real distributor shape (`dist_pulses=4`, `dist_sync=True`): on the
      single-blade default the firmware never recognises the engine as running;
    - every A/D channel at one constant count from t=0 (never a mid-run step);
    - TPS clamped up to `TPS_LEARNED_MINIMUM`, the count the firmware learns at
      key-on: at or below it the MapStuck limp-in simulates MAP from TPS
      exactly like the car does at idle (simulated 33 counts against the
      car's 32), so a replay compares like with like;
    - ~8 s by default so the start-to-run fuel decay has finished.

    Measured on this fixture build with map_counts 41, tps_counts 4, rpm 1370:
    last row map_raw 33 (the car: 32), inj_pw_raw 750 (the car: ~635 -- the
    open ticket-28 gap), spark_adv_raw 2 (the car: 2), faults 24|13|61|43|44|
    42|35 (the car stored 24 and the MAP pneumatic code). The stock scenarios
    and the budget gates are untouched: this builder is for replay work, not
    for the budgeted set.
    """
    ad = {
        AD_MAP: [(0, map_counts)],
        AD_BATTERY: [(0, battery_counts)],
        AD_O2: [(0, o2_counts)],
        AD_TPS: [(0, max(TPS_LEARNED_MINIMUM, tps_counts))],
        AD_COOLANT: [(0, coolant_counts)],
        AD_AMBIENT: [(0, ambient_counts)],
    }
    return Scenario(name=name, duration_ms=duration_ms,
                    rpm=[(0, rpm)], mph=[(0, mph)], ad=ad,
                    dist_pulses=4, dist_sync=True,
                    note="log-replay idle stimulus (ticket 28 trace note): real "
                         "4-blade distributor with window sync, every channel "
                         "constant from t=0, TPS at the learned minimum so the "
                         "MapStuck limp-in reproduces the car's, ~8 s so the "
                         "start fuel decays")


# ---------------------------------------------------------------- runner
@dataclass
class ScenarioResult:
    name: str
    rows: list = field(default_factory=list)         # one dict per main loop
    worst_loop_us: float = 0.0
    worst_loop_index: int = -1
    worst_loop_t_us: float = 0.0
    worst_stack: int = 0
    worst_stack_index: int = -1
    worst_stack_t_us: float = 0.0
    faults_seen: dict = field(default_factory=dict)  # code -> first t_us seen
    notes: list = field(default_factory=list)
    stop_hit: float | None = None                    # t_us Stop_Routine was entered
    interrupts: dict = field(default_factory=dict)
    error: str | None = None                         # set when the run escalated
    path: str | None = None

    @property
    def fault_codes(self) -> list[str]:
        return sorted(self.faults_seen, key=lambda c: (len(c), c))

    @property
    def loops(self) -> int:
        return len(self.rows)


def bring_up(chip: Chip, fw: Firmware) -> None:
    """Boot the chip the way the car does (mirrors hardware.boot(), minus the
    fixed-rate log trains: scenarios script every edge themselves, and a train
    cannot be re-rated mid-run)."""
    chip.validate_vectors()
    chip.pia_ddr_model = True        # MC6821 DDR/pin semantics: input pins read as pins
    chip.watches[fw.addr("Stop_Routine")] = "Stop_Routine"
    chip.feed_ad(AD_BATTERY, 0xC2)
    chip.feed_ad(AD_O2, 0x26)
    chip.feed_ad(AD_TPS, 0x30)
    chip.feed_ad(AD_COOLANT, 0x90)
    chip.feed_ad(AD_AMBIENT, 0x50)
    chip.run_steps(1, start=chip._vector_target("RESET"))


def _schedule_edges(chip: Chip, sc: Scenario):
    """Turn the rpm/mph scripts into capture edges: one blade window per cam
    revolution (two crank revolutions), a quarter period wide, exactly the
    shape dist_train() streams; the speedo is a 50 percent duty square wave.
    Periods come from the script value at the start of each revolution."""
    t_ms = 0.0
    n = max(1, sc.dist_pulses)
    while t_ms < sc.duration_ms:
        rpm = sc.value_at(sc.rpm, t_ms)
        if rpm <= 0:
            t_ms += 10.0                     # engine stopped: poke the script again later
            continue
        period_ms = 120_000.0 / rpm          # E cycles per cam rev / 2000
        sub_ms = period_ms / n               # one reference blade
        for k in range(n):
            rise = t_ms + k * sub_ms
            chip.at(rise * 1000.0, lambda rising=True: chip.dist_pulse(rising))
            chip.at((rise + sub_ms / 4.0) * 1000.0, lambda rising=False: chip.dist_pulse(rising))
            if sc.dist_sync and k == 0:
                # window blade: the sync line rises in the gap before the
                # blade's reference edge and falls with it
                chip.at(max(0.0, rise - 0.375 * sub_ms) * 1000.0,
                        lambda level=True: chip.set_dist_sync(level))
                chip.at((rise + sub_ms / 4.0) * 1000.0,
                        lambda level=False: chip.set_dist_sync(level))
        t_ms += period_ms
    t_ms = 0.0
    while t_ms < sc.duration_ms:
        mph = sc.value_at(sc.mph, t_ms)
        if mph <= 0:
            t_ms += 10.0
            continue
        period_ms = 1000.0 / (mph * 1.5)     # E cycles per edge pair / 2000
        chip.at(t_ms * 1000.0, lambda rising=True: chip.speedo_pulse(rising))
        chip.at((t_ms + period_ms / 2.0) * 1000.0, lambda rising=False: chip.speedo_pulse(rising))
        t_ms += period_ms


def _schedule_brake(chip: Chip, sc: Scenario):
    """Brake switch (StartupSwitchMirror2 bit 6 comes from switch-port bit 6)."""
    for t_ms, on in sc.brake:
        def fn(on=on):
            chip.switches = (chip.switches | 0x40) if on else (chip.switches & ~0x40) & 0xFF
        chip.at(t_ms * 1000.0, fn)


def _schedule_ad(chip: Chip, sc: Scenario):
    for channel, points in sc.ad.items():
        for t_ms, value in points:
            chip.at(t_ms * 1000.0, lambda v=value, c=channel: chip.feed_ad(c, v))


def decode_faults(chip: Chip, fw: Firmware) -> list[str]:
    """The 0x1E-0x25 registers are one fault-index list: a new code enters at
    0x25 and older entries shift toward 0x1E (the firmware's ThrowNonCritical
    shift, ASM L1330). The firmware's own ErrorCodesToDash_Table turns an
    index into the BCD dash code (index 7 -> 0x45 -> code 45, overboost)."""
    table = fw.addr("ErrorCodesToDash_Table")
    out = []
    for a in FAULT_REGS:
        idx = chip.cpu.m[a]
        if 0 < idx < DASH_TABLE_MAX:
            bcd = chip.cpu.m[table + idx]
            out.append("%d%d" % (bcd >> 4, bcd & 0x0F))
    return out


def _fuel_cut(chip: Chip) -> str:
    """Which fuel-cut flags the firmware raised (Turbonator_Flags, RAM 0xD5)."""
    flags = chip.cpu.m[0xD5]
    names = []
    if flags & TURB_DFC:
        names.append("dfc")
    if flags & TURB_MAIN_FUEL_OFF:
        names.append("fuelfoff")
    if flags & TURB_OVER_REV:
        names.append("revlim")
    return "+".join(names)


def _outputs(chip: Chip) -> str:
    """One snapshot of the driven outputs: PORTA, PIA1 A/B, PIA2 A/B, the
    switch port; PIA reads are latch OR harness pins, as the firmware sees them."""
    regs = (chip.porta_out, chip._pia_read(0x4000), chip._pia_read(0x4002),
            chip._pia_read(0x5000), chip._pia_read(0x5002), chip.switches)
    return ":".join("%02X" % r for r in regs)


def run_scenario(sc: Scenario, fw: Firmware, *, chip: Chip | None = None) -> ScenarioResult:
    """Run one scenario from reset and return what the trace shows. A chip
    escalation (unknown opcode, COP trip, unrestored handler) is captured on
    the result as `error` and ends the run; budget checks are the caller's
    job (see check_budgets)."""
    chip = chip or Chip(fw.image, fw.symbols)
    result = ScenarioResult(name=sc.name)
    bring_up(chip, fw)
    _schedule_ad(chip, sc)
    _schedule_brake(chip, sc)
    for t_ms, _label, fn in sc.events:
        chip.at(t_ms * 1000.0, lambda fn=fn: fn(chip))   # events run against the live chip
    _schedule_edges(chip, sc)

    main = fw.addr("MainProgramLoop")
    spin = fw.addr("L1625")
    if sc.rpm and sc.value_at(sc.rpm, 0) <= 0:
        result.notes.append("no distributor edges: the rpm/speed math and the "
                            "per-edge MAP update never run")
    max_loops = int(2 * sc.duration_ms / 10.75) + 30
    scen_min_sp = chip.cpu.sp

    def stop_seen() -> bool:
        if chip.watch_hits:
            if result.stop_hit is None:            # note it once, keep ending the run
                result.stop_hit = chip.watch_hits[0][0] * 0.5
                result.notes.append("Stop_Routine entered at %.1f ms (watch hit)"
                                    % (result.stop_hit / 1000.0))
            return True
        return False

    def step() -> bool:
        """One instruction boundary; True means the scenario must end (the
        Stop_Routine watch hit, or a chip escalation captured as error)."""
        nonlocal scen_min_sp
        try:
            chip.run_steps(1)
        except HardwareError as e:
            result.error = str(e)
            return True
        if chip.cpu.sp < scen_min_sp:
            scen_min_sp = chip.cpu.sp
        return stop_seen()

    while chip.us < sc.duration_ms * 1000.0 and result.loops < max_loops:
        budget = 4_000_000                       # runaway guard, ~4 s of steps
        while chip.cpu.pc != main:               # finish the spin / interrupts
            if step():
                break
            budget -= 1
            if budget < 0:
                result.error = "no main-loop arrival within the step guard"
                break
        if result.stop_hit is not None or result.error:
            break
        loop_start = chip.us
        body_min_sp = chip.cpu.sp
        body_budget = 4_000_000
        while chip.cpu.pc != spin:
            if chip.cpu.sp < body_min_sp:
                body_min_sp = chip.cpu.sp
            if step():
                break
            body_budget -= 1
            if body_budget < 0:
                result.error = "main loop body never reached the slot spin"
                break
        m = chip.cpu.m
        row = {
            "loop": result.loops,
            "t_us": round(chip.us, 1),
            "loop_us": round(chip.us - loop_start, 1),
            "stack_bytes": STACK_TOP - body_min_sp,
            "inj_pw_raw": m[0x5B] << 8 | m[0x5C],           # InjectorPulsewidth_HB
            "spark_adv_raw": m[0xA0],                       # CalculatedSparkAdvance
            "dwell_raw": m[0xAC] << 8 | m[0xAD],            # DwellTime_HB
            "wg_duty_raw": m[0x0A],                         # CurrentWastegateDutyCycle
            "rpm_raw": m[0x5D] << 8 | m[0x5E],              # EngineRpm_HB
            "map_raw": m[0x63],                             # MapValue
            "baro_raw": m[0x0E],                            # BaroPressure
            "fuel_cut": _fuel_cut(chip),
            "outputs": _outputs(chip),
            "faults": "|".join(decode_faults(chip, fw)),
        }
        result.rows.append(row)
        for code in row["faults"].split("|"):
            if code:
                result.faults_seen.setdefault(code, row["t_us"])
        if row["loop_us"] > result.worst_loop_us:
            result.worst_loop_us, result.worst_loop_index = row["loop_us"], row["loop"]
            result.worst_loop_t_us = row["t_us"]
        if row["stack_bytes"] > result.worst_stack:
            result.worst_stack, result.worst_stack_index = row["stack_bytes"], row["loop"]
            result.worst_stack_t_us = row["t_us"]
    dfc = [r for r in result.rows if "dfc" in r["fuel_cut"].split("+")]
    if dfc:
        result.notes.append("decel fuel cut engaged at loop %d (t=%.1f ms)"
                            % (dfc[0]["loop"], dfc[0]["t_us"] / 1000.0))
        off = [r for r in dfc if "fuelfoff" in r["fuel_cut"].split("+")]
        if off:
            result.notes.append("decel fuel shutoff (MainFuelOff) raised at loop %d "
                                "(t=%.1f ms), %d of %d decel loops cut"
                                % (off[0]["loop"], off[0]["t_us"] / 1000.0, len(off), len(dfc)))
    if result.loops >= max_loops and result.stop_hit is None:
        result.notes.append("hit the %d-loop safety cap before %.1f ms: the "
                            "loop pacing lost its slot" % (max_loops, sc.duration_ms))
    if STACK_TOP - scen_min_sp > result.worst_stack:
        result.worst_stack = STACK_TOP - scen_min_sp
        result.worst_stack_index = -1
        result.notes.append("worst stack depth happened outside a measured loop body "
                            "(spin-wait or interrupt time)")
    if result.stop_hit is None and not result.rows:
        result.notes.append("no main loop completed")
    result.interrupts = dict(sorted(chip.stats.interrupts.items()))
    if chip.events:
        result.notes.append("chip events: %s" % (chip.events,))
    return result


# ---------------------------------------------------------------- budgets
@dataclass
class Breach:
    scenario: str
    kind: str                # "loop" | "stack" | "rom"
    worst: float
    limit: float
    detail: str              # names the worst point

    def __str__(self):
        return "%s: %s" % (self.scenario, self.detail)


def check_budgets(results: list[ScenarioResult], fw: Firmware | None = None) -> list[Breach]:
    """Gate every scenario's worst loop time and worst stack depth, plus the
    ROM layout map. Returns every breach; an empty list means the run fits."""
    breaches = []
    for r in results:
        if r.worst_loop_us > LOOP_BUDGET_US:
            breaches.append(Breach(
                r.name, "loop", r.worst_loop_us, LOOP_BUDGET_US,
                "loop budget exceeded: worst body %.0f us > %.0f us budget "
                "at loop %d (t=%.1f ms)" % (r.worst_loop_us, LOOP_BUDGET_US,
                                            r.worst_loop_index, r.worst_loop_t_us / 1000.0)))
        if r.worst_stack >= STACK_FAIL_DEPTH:
            breaches.append(Breach(
                r.name, "stack", r.worst_stack, STACK_FAIL_DEPTH,
                "stack budget exceeded: worst depth %d bytes reaches the %d-byte hard-fail "
                "line (%d available) at loop %d (t=%.1f ms)"
                % (r.worst_stack, STACK_FAIL_DEPTH, STACK_BUDGET,
                   r.worst_stack_index, r.worst_stack_t_us / 1000.0)))
    if fw is not None:
        lo, hi = _ROM_BASE, CODE_END
        if not lo <= fw.code_start < hi:
            breaches.append(Breach(
                "rom_layout", "rom", fw.code_start, hi,
                "ROM layout broken: code starts at 0x%04X, outside the code region" % fw.code_start))
        elif len(fw.image) != _ROM.size:
            breaches.append(Breach(
                "rom_layout", "rom", len(fw.image), _ROM.size,
                "ROM layout broken: image is %d bytes, expected 32 KiB" % len(fw.image)))
    return breaches


def rom_layout(fw: Firmware) -> dict:
    """The ROM layout map: where the calibration ends and the code begins,
    what each region has left, and where the fixed furniture sits."""
    cal_end = fw.code_start
    return {
        "calibration": [_ROM_BASE, cal_end],
        "code": [cal_end, CODE_END],
        "vectors": [0xFFD6, 0x10000],
        "cal_bytes": cal_end - _ROM_BASE,
        "code_bytes": CODE_END - cal_end,
        "stack": "0xDA-0xFF (38 bytes, hard fail at %d in use)" % STACK_FAIL_DEPTH,
        "fault_regs": "0x1E-0x25 (MRU fault index list)",
    }


# ---------------------------------------------------------------- output
TRACE_COLUMNS = ("loop", "t_us", "loop_us", "stack_bytes", "inj_pw_raw",
                 "spark_adv_raw", "spark_adv_deg", "dwell_raw", "wg_duty_raw",
                 "rpm_raw", "map_raw", "baro_raw", "fuel_cut", "outputs", "faults")
SUMMARY_COLUMNS = ("scenario", "loops", "worst_loop_us", "worst_loop_at_loop",
                   "worst_stack_bytes", "worst_stack_at_loop", "loop_budget_us",
                   "loop_ok", "stack_fail_at", "stack_ok", "faults", "notes")


def write_trace(result: ScenarioResult, outdir: Path) -> Path:
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / ("%s.csv" % result.name)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(TRACE_COLUMNS)
        for row in result.rows:
            w.writerow([
                row.get("loop", ""), row.get("t_us", ""), row.get("loop_us", ""),
                row.get("stack_bytes", ""), row.get("inj_pw_raw", ""),
                row.get("spark_adv_raw", ""),
                "" if "spark_adv_raw" not in row else row["spark_adv_raw"] / 2.0,
                row.get("dwell_raw", ""), row.get("wg_duty_raw", ""),
                row.get("rpm_raw", ""), row.get("map_raw", ""), row.get("baro_raw", ""),
                row.get("fuel_cut", ""), row.get("outputs", ""),
                row.get("faults", ""),
            ])
    return path


def write_summary(results: list[ScenarioResult], breaches: list[Breach],
                  fw: Firmware, outdir: Path) -> str:
    """The report: per scenario, worst loop time, worst stack depth, fault
    codes seen, what the stimuli could not reach; then the verdict and the
    ROM layout. Returns the text (also written to summary.txt)."""
    lines = []
    head = "%-14s %5s %10s %8s %7s %6s  %-14s %s" % (
        "scenario", "loops", "worst_loop", "at_loop", "stack", "limit", "faults", "notes")
    lines.append(head)
    lines.append("-" * len(head))
    for r in results:
        notes = "; ".join(r.notes)
        faults = ",".join(r.fault_codes) or "-"
        lines.append("%-14s %5d %10.1f %8d %7d %6d  %-14s %s" % (
            r.name, r.loops, r.worst_loop_us, r.worst_loop_index,
            r.worst_stack, STACK_FAIL_DEPTH, faults, notes))
    lines.append("")
    lines.append("ROM layout: " + ", ".join(
        "%s 0x%04X-0x%04X" % (k, v[0], v[1] - 1) if isinstance(v, list) else "%s %s" % (k, v)
        for k, v in rom_layout(fw).items()))
    if breaches:
        lines.append("")
        lines.append("BUDGET FAILURES:")
        lines.extend("  %s" % b for b in breaches)
    else:
        lines.append("")
        lines.append("all budgets hold: worst loop %.1f us of %.0f us, worst stack %d of "
                     "%d bytes (hard fail at %d)"
                     % (max((r.worst_loop_us for r in results), default=0.0), LOOP_BUDGET_US,
                        max((r.worst_stack for r in results), default=0), STACK_BUDGET,
                        STACK_FAIL_DEPTH))
    text = "\n".join(lines)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "summary.txt").write_text(text + "\n")
    with open(outdir / "summary.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(SUMMARY_COLUMNS)
        for r in results:
            w.writerow([r.name, r.loops, r.worst_loop_us, r.worst_loop_index,
                        r.worst_stack, r.worst_stack_index, LOOP_BUDGET_US,
                        r.worst_loop_us <= LOOP_BUDGET_US, STACK_FAIL_DEPTH,
                        r.worst_stack <= STACK_FAIL_DEPTH,
                        " ".join(r.fault_codes), " | ".join(r.notes)])
    return text


def run_all(scenarios: list[Scenario], fw: Firmware, outdir: Path,
            *, quiet: bool = False) -> list[ScenarioResult]:
    """Run every scenario from reset, write each trace, then gate: a budget
    breach (or a scenario that died) raises after every trace is written, so
    the evidence survives the failure."""
    results = []
    for sc in scenarios:
        r = run_scenario(sc, fw)
        r.path = str(write_trace(r, outdir))
        results.append(r)
        if not quiet:
            print("%-14s %4d loops  worst loop %8.1f us  worst stack %2d  faults: %s%s"
                  % (r.name, r.loops, r.worst_loop_us, r.worst_stack,
                     ",".join(r.fault_codes) or "-",
                     "" if r.error is None else "  ERROR: %s" % r.error))
    breaches = check_budgets(results, fw)
    text = write_summary(results, breaches, fw, outdir)
    if not quiet:
        print(text)
    dead = [r for r in results if r.error]
    if dead:
        raise BudgetError("; ".join("%s died: %s" % (r.name, r.error) for r in dead))
    if breaches:
        raise BudgetError("; ".join(str(b) for b in breaches))
    return results


# ---------------------------------------------------------------- CLI
def _fixture_dir() -> Path:
    env = os.environ.get("TSMEC_FIXTURES")
    if env:
        return Path(env)
    return Path(__file__).parents[3] / "tests" / "fixtures"    # src/tsmec/emu/ -> repo


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m tsmec.emu.scenarios",
        description="Run every T-SMEC scenario from reset, write a CSV trace "
                    "per scenario and gate the loop-time and stack budgets.")
    p.add_argument("--asm", type=Path, default=None, help="T-SMEC v19 ASM (default: fixture dir)")
    p.add_argument("--cal", type=Path, default=None, help="tune .mpt (default: fixture dir)")
    p.add_argument("--outdir", type=Path, default=Path("scenario_traces"))
    p.add_argument("--only", action="append", help="run just this scenario (repeatable)")
    p.add_argument("--quiet", action="store_true")
    args = p.parse_args(argv)

    fix = _fixture_dir()
    asm = args.asm or fix / "T-SMEC_v19.asm"
    cal_path = args.cal or fix / "car_3bar.mpt"
    cal = CalFile.load(cal_path)
    fw = Firmware(asm, cal)
    scenarios = default_scenarios(cal)
    if args.only:
        wanted = {n.lower() for n in args.only}
        scenarios = [sc for sc in scenarios if sc.name.lower() in wanted]
        missing = wanted - {sc.name.lower() for sc in scenarios}
        if missing:
            p.error("no such scenario: %s" % ", ".join(sorted(missing)))
    try:
        run_all(scenarios, fw, args.outdir, quiet=args.quiet)
    except BudgetError as e:
        print("BUDGET FAILURE: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
