"""The suite's models against the real firmware routines, over input grids.

Each model in cal/models.py is compared against the routine it mirrors, run on
the interpreter over a grid of that routine's real inputs (raw counts, the
values you would find in RAM). The point is a loud regression: if a table
edit, a model cleanup or an interpreter change makes the suite's math drift
from the ECU's, the cell that drifted is named.

Per model the grid report states grid size, matches, mismatches with the
exact cells, and which input regions the grid covers and does not (traced
from the ASM), so a partial grid cannot read as full coverage.

Routines, from tests/fixtures/T-SMEC_v19.asm:

    spark advance   SparkAdvance_TempAboveTMPSWP   (model: cal/timing)
    fuel pulsewidth CalculateInjectorPulsewidthForEngineRunning (ASM 6776)
                    + CalculatePartThrottleTransientFuel_MM (ASM 6330)
    boost target    CalcTargetBoost_MM             (ASM 9344)
    wastegate duty  CalcWGDutyCycle_MM, T1 and T2  (ASM 9430)

The firmware runner below is plain emu/hc11mini plus two shims it needs for
these routines: interrupt-style endings (rti) and the second-page opcodes
(1A/CD prefixes: CPD, LDY ind,X and friends) that hc11mini does not decode.
Both shims live here, not in the interpreter, which stays exactly as the
rest of the suite uses it.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field

import pytest

from tsmec.cal import models, timing
from tsmec.cal.parser import CalFile
from tsmec.emu.firmware import Firmware
from tsmec.emu.hc11mini import CPU

from conftest import FIX

ASM = FIX / "T-SMEC_v19.asm"
CAL = FIX / "car_3bar.mpt"
needs_fixtures = pytest.mark.skipif(not (ASM.exists() and CAL.exists()),
                                    reason="firmware ASM / car tune not present")

B4F_OFFIDLE, B4F_FULL = 0x80, 0x01
OPT_T2BC = 0x40


# ----- the firmware runner --------------------------------------------------

class Page2Error(Exception):
    """A second-page opcode the runner's shim does not cover."""


def page2_stub(addr: int, resume: int):
    """Emulate one 1A/CD-page instruction (CPD family, LDY/STY ind,X, CPY
    ind,X) and push the resume pc in cpu.call's push order (low byte first)."""
    def stub(cpu):
        m = cpu.m
        pre, op = m[addr], m[(addr + 1) & 0xFFFF]
        ireg = cpu.y if pre == 0xCD else cpu.x
        if op in (0x83, 0x93, 0xA3, 0xB3):               # CPD
            if op == 0x83:
                operand, size = (m[(addr + 2) & 0xFFFF] << 8) | m[(addr + 3) & 0xFFFF], 4
            elif op == 0x93:
                z = m[(addr + 2) & 0xFFFF]
                operand, size = (m[z] << 8) | m[(z + 1) & 0xFF], 3
            elif op == 0xA3:
                ea = (cpu.x + _offset(m[(addr + 2) & 0xFFFF])) & 0xFFFF
                operand, size = (m[ea] << 8) | m[(ea + 1) & 0xFFFF], 3
            else:
                ea = (m[(addr + 2) & 0xFFFF] << 8) | m[(addr + 3) & 0xFFFF]
                operand, size = (m[ea] << 8) | m[(ea + 1) & 0xFFFF], 4
            d = cpu.d()
            r = (d - operand) & 0xFFFF
            cpu.n = r >> 15
            cpu.z = int(d == operand)
            cpu.v = int(((d ^ operand) & (d ^ r) & 0x8000) != 0)
            cpu.c = int(operand > d)
        elif op == 0xAC:                                 # CPY ind,X
            ea = (cpu.x + _offset(m[(addr + 2) & 0xFFFF])) & 0xFFFF
            operand = (m[ea] << 8) | m[(ea + 1) & 0xFFFF]
            cpu.n = ((cpu.y - operand) >> 8) & 0x80 and 1 or 0
            cpu.z = int(cpu.y == operand)
            cpu.c = int(operand > cpu.y)
            size = 3
        elif op == 0xEE:                                 # LDY ind,X
            ea = (cpu.x + _offset(m[(addr + 2) & 0xFFFF])) & 0xFFFF
            cpu.y = (m[ea] << 8) | m[(ea + 1) & 0xFFFF]
            cpu.nz16(cpu.y)
            size = 3
        elif op == 0xEF:                                 # STY ind,X
            ea = (cpu.x + _offset(m[(addr + 2) & 0xFFFF])) & 0xFFFF
            cpu.wr(ea, cpu.y >> 8)
            cpu.wr(ea + 1, cpu.y & 0xFF)
            cpu.nz16(cpu.y)
            size = 3
        else:
            raise Page2Error(f"{pre:02X} {op:02X} at {addr:#06x}")
        cpu.push8(resume & 0xFF)
        cpu.push8(resume >> 8)
    return stub


def _offset(byte: int) -> int:
    return byte - 256 if byte > 127 else byte


class RealFirmware:
    """Runs one routine with chosen RAM, word-aware, rti- and page-2-aware."""

    def __init__(self, fw: Firmware):
        self.fw = fw
        self.page2: dict[str, dict[int, object]] = {}

    def run(self, routine: str, bytes_: dict[str, int] | None = None,
            words: dict[str, int] | None = None, outputs: tuple[str, ...] = (),
            rti_before: str | None = None) -> dict[str, int]:
        fw = self.fw
        stops = self.page2.setdefault(routine, {})
        for _attempt in range(16):
            cpu = CPU(fw.image)
            for name, v in (bytes_ or {}).items():
                cpu.m[fw.addr(name)] = v & 0xFF
            for name, v in (words or {}).items():
                a = fw.addr(name)
                cpu.m[a], cpu.m[a + 1] = (v >> 8) & 0xFF, v & 0xFF
            if rti_before:
                a = fw.addr(rti_before) - 1
                assert fw.image[a - 0x8000] == 0x3B, f"no rti before {rti_before}"
                cpu.stops[a] = lambda cpu: None
            cpu.stops.update(stops)
            try:
                cpu.call(fw.addr(routine))
                return {o: cpu.m[fw.addr(o)] for o in outputs}
            except NotImplementedError as e:
                msg = str(e)
                if not msg.startswith(("opcode 1A", "opcode CD")):
                    raise
                addr = int(msg.split(" at ")[1], 16)     # the prefix byte itself
                mode = fw.image[addr + 1 - 0x8000]
                size = 4 if mode in (0x83, 0xB3) else 3
                stops[addr] = page2_stub(addr, addr + size)
        raise Page2Error(f"{routine}: too many undecoded second-page opcodes")


@pytest.fixture(scope="module")
def real_fw():
    cal = CalFile.load(CAL)
    return RealFirmware(Firmware(ASM, cal))


@pytest.fixture(scope="module")
def cal():
    return CalFile.load(CAL)


# ----- grid bookkeeping -----------------------------------------------------

@dataclass
class Mismatch:
    cell: dict
    firmware: int | float
    model: int | float

    def __str__(self):
        coords = " ".join(f"{k}={v}" for k, v in self.cell.items())
        return f"{coords}: firmware={self.firmware} model={self.model}"


@dataclass
class Grid:
    name: str
    covered: list[str] = field(default_factory=list)
    uncovered: list[str] = field(default_factory=list)
    cells: list[Mismatch] = field(default_factory=list)
    points: int = 0

    @property
    def matches(self) -> int:
        return self.points - len(self.cells)

    def check(self, firmware: int | float, model: int | float, **cell) -> None:
        self.points += 1
        if firmware != model:
            self.cells.append(Mismatch(cell, firmware, model))

    def clean(self, why: str) -> None:
        assert self.covered and self.uncovered, \
            f"{self.name}: the grid must state which input regions it covers and not"
        assert not self.cells, f"{self.name}: {len(self.cells)} of {self.points} differ\n" \
                               + "\n".join(f"  {m}" for m in self.cells[:20]) + f"\n({why})"


# ----- spark ----------------------------------------------------------------

@needs_fixtures
def test_spark_model_matches_the_firmware_over_the_full_grid(real_fw, cal):
    """The 330-point rpm x MAP grid spark_check has always run, plus the same
    grid at part throttle, against the reused timing model."""
    rpm_ax = cal.by_name["GOVNER"].xaxis
    rpms = [i * 500 for i in range(15)]            # 0..7000, spark_check's grid
    maps = [-14 + j * 2 for j in range(22)]        # -14..28 gauge psi
    grid = Grid(
        "spark advance",
        covered=[f"rpm {rpms[0]:g}..{rpms[-1]:g} step 500 over the GOVNER axis, the "
                 "grid spark_check has always run, ending at the rev limiter",
                 f"MAP {maps[0]:g}..{maps[-1]:g} gauge psi step 2, inside the "
                 "WOTMAP/HOTMAP axis (-14.7..29.4), including the negative-MAP "
                 "MAPMUL region and the RPMLMT/SPKLMT caps",
                 "both throttle states (HOTMAP min WOTMAP at part, WOTMAP alone at full)"],
        uncovered=["knock (adaptive) retard, nitrous retard and the closed-loop timer "
                   "advance: real inputs of the routine, pinned to 0 here, non-zero "
                   "content not modelled (inferred from the ASM reads, not observed)",
                   "the cold-engine routine SparkAdvance_TempBelowTMPSW and its tables "
                   "(a different routine; the model covers only TempAboveTMPSWP)",
                   f"rpm above {rpms[-1]:g}: GOVNER's axis runs to 8160 (raw 255) but "
                   "the engine cannot run past the rev limiter, and spark_check's "
                   "pinned grid stops there too",
                   "MAP below -14 and above 28 gauge psi: inside the WOTMAP/HOTMAP "
                   "axis but outside the grid"],
    )
    for full, rpm, map_psi in itertools.product((True, False), rpms, maps):
        flags = B4F_OFFIDLE | (B4F_FULL if full else 0)
        got = real_fw.run("SparkAdvance_TempAboveTMPSWP", bytes_={
            "EngineRpm_HB": rpm_ax.to_raw(rpm),
            "MapValue": cal.by_name["WOTMAP"].xaxis.to_raw(map_psi),
            "BitFlags_4f": flags, "BitFlags_54": 0, "Timer_OpenLoopFraction": 0,
            "AdaptiveRetardIndex": 0, "NO2Retard": 0,
        }, outputs=["CalculatedSparkAdvance"])
        grid.check(got["CalculatedSparkAdvance"] / 2,
                   models.spark_advance(cal, full, rpm, map_psi),
                   throttle="full" if full else "part", rpm=rpm, map_psi=map_psi)
    grid.clean("a spark table edit or a timing.py change drifted from the firmware")
    assert grid.points == 330 * 2


@needs_fixtures
def test_spark_grid_spans_the_consulted_table_domains(cal):
    """Coverage honesty: the grid's rpm x MAP ranges sit inside the x axis of
    every table total_advance consults, and the one axis region the grid does
    not reach (GOVNER past the rev limiter) is named in the grid's uncovered."""
    grid_rpms = [i * 500 for i in range(15)]       # 0..7000
    grid_maps = [-14 + j * 2 for j in range(22)]   # -14..28
    for name in ("GOVNER", "RPMLMT", "SPKLMT", "MAPMUL"):
        ax = cal.by_name[name].xaxis
        assert ax.lo <= grid_rpms[0] and grid_rpms[-1] <= ax.hi, name
    for name in ("WOTMAP", "HOTMAP"):
        ax = cal.by_name[name].xaxis
        assert ax.lo <= grid_maps[0] and grid_maps[-1] <= ax.hi, name
    assert cal.by_name["GOVNER"].xaxis.hi > grid_rpms[-1]   # past the limiter: uncovered


# ----- fuel -----------------------------------------------------------------

OLF_STEPS = (0, 0x80, 0xFF)
SCATTERS = (0, 0x4000, 0x8000)
MODIFIERS = (0x0100, 0x0080, 0x0180, 0x8000)
MODES = ("closed", "part", "full", "closed-full")


def _fuel_flags(mode: str) -> tuple[int, bool, bool]:
    """(BitFlags_4f, off_idle, full_throttle) per mode; closed-full is the
    ASM's real branch order (OffIdle wins over FullThrottle)."""
    return {"closed": (0, False, False), "part": (B4F_OFFIDLE, True, False),
            "full": (B4F_OFFIDLE | B4F_FULL, True, True),
            "closed-full": (B4F_FULL, False, True)}[mode]


@needs_fixtures
def test_fuel_pulsewidth_model_matches_the_firmware_over_the_full_grid(real_fw, cal):
    """Base table choice, open-loop fraction, spark scatter, fuel modifiers and
    the pump shot, over the full MapValue byte."""
    grid = Grid(
        "fuel pulsewidth",
        covered=["MapValue 0..255: the full byte, below the first x (flat base), every "
                 "segment of MAPIDL / MAPTBL / WOTTBL, and past each table's last x "
                 "where the ECU extrapolates the last slope",
                 "all four throttle-state flag combinations, including closed throttle "
                 "with FullThrottle set (the ASM checks OffIdle first)",
                 "Timer_OpenLoopFraction 0, 128, 255 (the part-throttle scaling)",
                 "spark scatter 0, positive, and 0x8000 (the negative-result guard "
                 "that replaces the whole pulsewidth with PTPW)",
                 "fuel modifiers 1.0, half, 1.5x and 0x8000 (saturating path)",
                 "the pump shot added through the firmware's own transient routine"],
        uncovered=["the content of SumOfFuelModifiers (CalculateSumOfAllFuelModifiers_MM: "
                   "cold enrichment curves, load enrichment, baro and charge temp "
                   "corrections, block learn): passed through as an input word",
                   "the starting pulsewidth routine and the start-to-run fuel decay "
                   "(BitFlags_54 b54_Starting pinned clear)",
                   "the decel lean-out factors and average-value updates the transient "
                   "routine performs on decreasing MAP/TPS (time-domain state)",
                   "MapValue beyond the 3-bar sensor's range (raw ~250 up): covered by "
                   "the grid but unreachable on the car"],
    )
    for map_raw, mode, olf, scatter, modifiers in itertools.product(
            range(0, 256, 16), MODES, OLF_STEPS, SCATTERS, MODIFIERS):
        flags, off_idle, full = _fuel_flags(mode)
        got = real_fw.run("CalculateInjectorPulsewidthForEngineRunning", bytes_={
            "BitFlags_4f": flags, "BitFlags_54": 0, "BitFlags_55": 0,
            "MapValue": map_raw, "Timer_OpenLoopFraction": olf,
        }, words={
            "SparkScatterFuelStabilizationValue_HB": scatter,
            "SumOfFuelModifiers_HB": modifiers,
            "Pulsewidth_PartThrottleEnrichment_HB": 0x1234,
            "InjectorPulsewidth_HB": 0,
        }, outputs=["InjectorPulsewidth_HB", "InjectorPulsewidth_LB"],
            rti_before="Lookup5ByteTable_FromMAP")
        fw_pw = (got["InjectorPulsewidth_HB"] << 8) | got["InjectorPulsewidth_LB"]
        model_pw = models.fuel_pulsewidth(cal, map_raw=map_raw, off_idle=off_idle,
                                          full_throttle=full, open_loop_fraction=olf,
                                          scatter=scatter, modifiers=modifiers, ptpw=0x1234)
        grid.check(fw_pw, model_pw, mode=mode, map_raw=map_raw,
                   open_loop=olf, scatter=scatter, modifiers=modifiers)
    grid.clean("a fuel table edit or a models.py change drifted from the firmware")
    last_x = max(models.word_table_last_x(cal.by_name[t])
                 for t in ("MAPIDL", "MAPTBL", "WOTTBL"))
    assert last_x < 255          # the extrapolation region is in the grid


def _transient_bytes(map_raw, avg_map, tps, avg_tps, coolant, off_idle, config):
    return {"MapValue": map_raw, "AverageMAPValue": avg_map, "TpsVolts": tps,
            "AverageTPSVolts": avg_tps, "CoolantTemp": coolant,
            "BitFlags_4f": B4F_OFFIDLE if off_idle else 0,
            "CONFIG_ConfigurationFlags": config, "EngineRpm_HB": 0x60,
            "BitFlags_AIS": 0, "Counter_MainLoop": 0xFF,
            "PIA2_PortB_DataDirection": 0}


@needs_fixtures
def test_pump_shot_model_matches_the_firmware_and_reaches_the_pulsewidth(real_fw, cal):
    """The transient routine's PTPW against models.pump_shot, then PTPW fed
    into the pulsewidth routine and the model's ptpw argument."""
    grid = Grid(
        "pump shot (PTPW)",
        covered=["MAP delta -40..+200 counts around the average, over MAPTRG and "
                 "past MAPMAX",
                 "TPS delta -20..+200 counts around the average, over POSTRG and "
                 "past THRMAX",
                 "coolant across AESLOP / POSSLP (cold, warm, hot, sensor max)",
                 "CONFIG cfg_UseTPSTransFuelEarly set and clear with the throttle "
                 "closed (the MAP part skipped)",
                 "PTPW composed into the pulsewidth routine at part throttle"],
        uncovered=["the decel lean-out branches (decreasing MAP/TPS contribute no PTPW; "
                   "their factor updates are time-domain state)",
                   "the AIS idle-recovery shot is covered separately in "
                   "test_pump_shot_ais_path"],
    )
    for dmap, dtps, coolant, off_idle, config in itertools.product(
            (-40, -5, 0, 9, 10, 30, 60, 200), (-20, 0, 3, 4, 30, 70, 200),
            (0x30, 0x80, 0xC3, 0xF0), (True, False), (0xAA, 0xA8)):
        b = _transient_bytes(150 + dmap, 150, 0x80 + dtps, 0x80, coolant, off_idle, config)
        got = real_fw.run("CalculatePartThrottleTransientFuel_MM", bytes_=b,
                          words={"KeyOnOrEngineRunningTime": 0xFFFF, "VehicleSpeed_HB": 0x0100},
                          outputs=["Pulsewidth_PartThrottleEnrichment_HB",
                                   "Pulsewidth_PartThrottleEnrichment_LB"])
        fw_ptpw = (got["Pulsewidth_PartThrottleEnrichment_HB"] << 8) \
            | got["Pulsewidth_PartThrottleEnrichment_LB"]
        model_ptpw = models.pump_shot(cal, map_raw=(150 + dmap) & 0xFF, avg_map_raw=150,
                                      tps_raw=(0x80 + dtps) & 0xFF, avg_tps_raw=0x80,
                                      coolant_raw=coolant, off_idle=off_idle,
                                      config_raw=config)
        grid.check(fw_ptpw, model_ptpw, dmap=dmap, dtps=dtps, coolant=coolant,
                   off_idle=off_idle, config=config)
        # the same PTPW, composed into the pulsewidth routine
        got = real_fw.run("CalculateInjectorPulsewidthForEngineRunning", bytes_={
            "BitFlags_4f": B4F_OFFIDLE, "BitFlags_54": 0, "BitFlags_55": 0,
            "MapValue": 0x60, "Timer_OpenLoopFraction": 0x40,
        }, words={"SparkScatterFuelStabilizationValue_HB": 0,
                  "SumOfFuelModifiers_HB": 0x0100,
                  "Pulsewidth_PartThrottleEnrichment_HB": fw_ptpw,
                  "InjectorPulsewidth_HB": 0},
            outputs=["InjectorPulsewidth_HB", "InjectorPulsewidth_LB"],
            rti_before="Lookup5ByteTable_FromMAP")
        fw_pw = (got["InjectorPulsewidth_HB"] << 8) | got["InjectorPulsewidth_LB"]
        model_pw = models.fuel_pulsewidth(cal, map_raw=0x60, off_idle=True, full_throttle=False,
                                          open_loop_fraction=0x40, modifiers=0x0100,
                                          ptpw=model_ptpw)
        grid.check(fw_pw, model_pw, composed=True, dmap=dmap, dtps=dtps, coolant=coolant,
                   off_idle=off_idle, config=config)
    grid.clean("an AESLOP/POSSLP/MAPTRG-class edit or a models.py change drifted")


@needs_fixtures
def test_pump_shot_ais_path(real_fw, cal):
    """With the throttle closed, OC1 toggling and a big enough idle-motor step,
    PTPW is the POSFUL word instead of the MAP/TPS sum."""
    for desired, current, oc1 in ((0x40, 0x10, True), (0x40, 0x40, True),
                                  (0x40, 0x35, True), (0x40, 0x10, False)):
        b = _transient_bytes(150, 150, 0x80, 0x80, 0xC3, False, 0xAA)
        b["PIA2_PortB_DataDirection"] = 0x08 if oc1 else 0
        b["DesiredNewAisPosition"] = desired      # ldaa reads the byte itself
        b["CurrentAisPosition"] = current
        got = real_fw.run("CalculatePartThrottleTransientFuel_MM", bytes_=b,
                          words={"KeyOnOrEngineRunningTime": 0xFFFF, "VehicleSpeed_HB": 0x0100},
                          outputs=["Pulsewidth_PartThrottleEnrichment_HB",
                                   "Pulsewidth_PartThrottleEnrichment_LB"])
        fw_ptpw = (got["Pulsewidth_PartThrottleEnrichment_HB"] << 8) \
            | got["Pulsewidth_PartThrottleEnrichment_LB"]
        model_ptpw = models.pump_shot(cal, map_raw=150, avg_map_raw=150, tps_raw=0x80,
                                      avg_tps_raw=0x80, coolant_raw=0xC3, off_idle=False,
                                      config_raw=0xAA, oc1_toggle=oc1,
                                      ais_desired_raw=desired, ais_current_raw=current)
        assert fw_ptpw == model_ptpw, (desired, current, oc1, fw_ptpw, model_ptpw)


# ----- boost target ---------------------------------------------------------

@needs_fixtures
def test_boost_target_model_matches_the_firmware_over_the_full_grid(real_fw, cal):
    """CalcTargetBoost_MM: the WSG* min-chain, staging, the boost switch and
    the baro add, over rpm x coolant x boost-timer x speed x throttle."""
    grid = Grid(
        "boost target (BSTT)",
        covered=["rpm 0..255 raw across the WSGRPM axis (0..8160 rpm)",
                 "coolant across the WSGCLT axis (cold start to sensor max)",
                 "boost timer 0, mid, 255 (the WSGTIM time-in-boost axis, saturating)",
                 "speed words including the shift-left-3 high-byte wrap "
                 "(MXSBST index = speed >> 5)",
                 "both throttle states (WSGPRT only at part throttle), TPS across "
                 "MINTHR",
                 "staging (STGBST), the boost switch (LOWBST) with both polarities, "
                 "and the ATMOffset 0x11 / 0x14 early returns that leave BSTT alone"],
        uncovered=["charge temp pinned at one value in the main grid; the WSGCHG axis "
                   "ends are covered in test_boost_target_axis_ends",
                   "MXSBST speed cells beyond the car's top speed and WSGCLT cells "
                   "below -40 F: in the grid's domain but unreachable on the car"],
    )
    for rpm, coolant, timer, speed, full in itertools.product(
            (0, 0x30, 0x54, 0x66, 0x80, 0xA0, 0xC0, 0xE8, 0xFF),
            (0x10, 0x60, 0x9D, 0xC3, 0xF0), (0, 0x80, 0xFF),
            (0, 0x0180, 0xFC00), (False, True)):
        kw = dict(rpm=rpm, coolant=coolant, timer=timer, speed=speed, full=full)
        grid.check(fw_bstt(real_fw, **kw), model_bstt(cal, **kw), **kw)
    for tps, minthr in itertools.product((0, 0x20, 0x33, 0x34, 0x80, 0xFF), (0, 0x33)):
        kw = dict(rpm=0x80, coolant=0x9D, timer=0, speed=0x0180, full=False,
                  tps=tps, minthr=minthr)
        grid.check(fw_bstt(real_fw, **kw), model_bstt(cal, **kw), tps=tps, minthr=minthr)
    for staging, opt1, port, atm in ((True, 0x10, 0, 0), (False, 0x11, 0x00, 0),
                                     (False, 0x11, 0xFF, 0), (False, 0x13, 0xFF, 0),
                                     (False, 0x11, 0x81, 0), (False, 0x10, 0, 0x11),
                                     (False, 0x10, 0, 0x14)):
        kw = dict(rpm=0x80, coolant=0x9D, timer=0, speed=0x0180, full=False,
                  tps=0x50, minthr=0x33, staging=staging, opt1=opt1, port=port, atm=atm)
        expect = fw_bstt(real_fw, **kw)
        grid.check(expect, model_bstt(cal, **kw), staging=staging, opt1=opt1,
                   port=port, atm=atm)
    grid.clean("a boost table edit or a models.py change drifted from the firmware")
    assert grid.points == 9 * 5 * 3 * 3 * 2 + 12 + 7


def fw_bstt(rfw, rpm, coolant, timer, speed, full, tps=0x50, minthr=0x33, baro=0x81,
            staging=False, opt1=0x10, port=0, atm=0, charge=0x40):
    got = rfw.run("CalcTargetBoost_MM", bytes_={
        "EngineRpm_HB": rpm, "Timer_BoostTimer": timer, "CoolantTemp": coolant,
        "ChargeTemp": charge, "TpsVolts": tps, "MINTHR_LowestSessionTPS": minthr,
        "BaroPressure": baro, "ATMOffset": atm,
        "BitFlags_4f": 0x01 if full else 0,
        "Turbonator_Flags": 0x40 if staging else 0,
        "OPTN1_CalCustomOptionConfigFlags1": opt1, "SwitchPortAccessReg": port,
    }, words={"VehicleSpeed_HB": speed, "BoostTarget": 0x5A5A}, outputs=["BoostTarget"])
    return got["BoostTarget"]


def model_bstt(cal, rpm, coolant, timer, speed, full, tps=0x50, minthr=0x33, baro=0x81,
               staging=False, opt1=0x10, port=0, atm=0, charge=0x40):
    out = models.boost_target(cal, atm_offset=atm, rpm_raw=rpm, boost_timer_raw=timer,
                              coolant_raw=coolant, charge_raw=charge, speed_word=speed,
                              tps_raw=tps, minthr_raw=minthr, baro_raw=baro,
                              full_throttle=full, staging=staging, opt1_raw=opt1,
                              switch_port=port)
    return 0x5A if out is None else out      # the preset sentinel stays


def test_boost_target_axis_ends(real_fw, cal):
    """The WSGCHG / WSGCLT / MXSBST lookups at their axis extremes."""
    for charge, coolant, speed in ((0, 0x9D, 0x0180), (0xFF, 0x9D, 0x0180),
                                   (0x40, 0x00, 0x0180), (0x40, 0x9D, 0xFFFF)):
        kw = dict(rpm=0x80, coolant=coolant, timer=0, speed=speed, full=True, charge=charge)
        assert fw_bstt(real_fw, **kw) == model_bstt(cal, **kw), kw


# ----- wastegate duty -------------------------------------------------------

CELL_SETS = ((0x80, 0x80, 0x80, 0x80, 0x80), (0, 64, 128, 192, 255))


def fw_wg(rfw, target, map_raw, baro, rpm, counter, full, cells, knock=0,
          retards=(0, 0, 0, 0), timer=0, prev_boost=0, opt2=0x8D, running=True):
    got = rfw.run("CalcWGDutyCycle_MM", bytes_={
        "BoostTarget": target, "MapValue": map_raw, "BaroPressure": baro,
        "EngineRpm_HB": rpm, "Counter_MainLoop": counter,
        "BitFlags_4f": 0x01 if full else 0, "BitFlags_52": 0,
        "BitFlags_54": 0 if running else 0x80, "BitFlags_55": 0,
        "Turbonator_Flags": 0, "WastegateDutyCycleIncreaseFromKnock": knock,
        "Cylinder1Retard": retards[0], "Cylinder2Retard": retards[1],
        "Cylinder3Retard": retards[2], "Cylinder4Retard": retards[3],
        "Timer_BoostTimer": timer, "Timer_BoostInErrorTimer": 0,
        "PreviousBoostOverBaro": prev_boost,
        "OPTN2_CalCustomOptionConfigFlags2": opt2,
        "DCCOR1_AdaptiveWastegateCellBelowMAPPT": cells[0],
        "DCCOR2_AdaptiveWastegateCellToDCRPM1": cells[1],
        "DCCOR3_AdaptiveWastegateCellToDCRPM2": cells[2],
        "DCCOR4_AdaptiveWastegateCellToDCRPM3": cells[3],
        "DCCOR5_AdaptiveWastegateCellAboveDCRPM3": cells[4],
    }, outputs=["CurrentWastegateDutyCycle"])
    return got["CurrentWastegateDutyCycle"]


def model_wg(cal, target, map_raw, baro, rpm, counter, full, cells, knock=0,
             retards=(0, 0, 0, 0), timer=0, prev_boost=0, opt2=0x8D, running=True):
    return models.wastegate_duty(cal, target_raw=target, map_raw=map_raw, baro_raw=baro,
                                 rpm_raw=rpm, counter_mainloop=counter,
                                 full_throttle=full, engine_running=running, cells=cells,
                                 knock=knock, cyl_retards=retards, boost_timer_raw=timer,
                                 previous_boost_raw=prev_boost, opt2_raw=opt2)


def _wg_grid(t2: bool) -> Grid:
    name = "wastegate duty (T2DCWOT path)" if t2 else "wastegate duty (DCWOT path)"
    return Grid(
        name,
        covered=["boost target 0..255 raw across the DCWOT/T2DCWOT x axis",
                 "MAP and baro across their bytes, including the baro + MAPPT2 wrap "
                 "at the switch-point gate",
                 "rpm across RPMBST, the DCRPML/DCRPM1/2/3 (T2: DCRPMH) band edges "
                 "and beyond",
                 "main-loop phases 0, 1, 8, 0x1F: the 1-in-32 creep-check phase that "
                 "changes the T1 DCWOT index, and the DECTIM / T2DECTIM knock-decay "
                 "phases",
                 "both throttle states (T2DCWADJ only at full throttle)",
                 "adaptive cell words 0, 64, 128, 192, 255 (the -128..+127 final "
                 "combine and both clamps)",
                 "the knock correction (T1 subtracts, T2 adds and caps at 0xFF) and "
                 "the T2 cylinder-retard knock decay",
                 "the T2 rate-limit early exit (T2RATLIM) and the MPCORR correction "
                 "into the T2DCWOT index, rising and falling",
                 "the engine-not-running gate (duty 0)"],
        uncovered=["adaptive cell mutation: needs Timer_BoostInErrorTimer to reach "
                   "INCPT/DECPT through repeated passes; the cell values are inputs "
                   "here, the update is time-domain behaviour",
                   "the knock-increase branch (b55_BoostOver5psi set) and the 5 psi "
                   "timer bookkeeping behind it",
                   "the T1 cylinder-retard bookkeeping writes (AdaptiveRetardIndex, "
                   "Timer_Over5PsiBoostMaxFF) with non-zero retard counters",
                   "DCWOT cells above raw ~0xF5: unreachable with this cal because "
                   "BoostTarget saturates at the WSG tables' allowed boost plus baro"],
    )


WG_TARGETS = (0, 0x20, 0x40, 0x60, 0x81, 0x9A, 0xB4, 0xCE)
WG_MAPS = (0, 0x33, 0x66, 0x99, 0xCC)
WG_RPMS = (0, 0x54, 0x66, 0x7D, 0x8A, 0xA3, 0xC0)
WG_PHASES = (0, 1, 8, 0x1F)


@needs_fixtures
def test_wastegate_t1_model_matches_the_firmware(real_fw, cal):
    """The path the car actually runs (OPTN2 opt_T2BC clear)."""
    grid = _wg_grid(t2=False)
    opt2 = 0x8D
    for target, map_raw, rpm, counter, full, cells in itertools.product(
            WG_TARGETS, WG_MAPS, WG_RPMS, WG_PHASES, (False, True), CELL_SETS):
        kw = dict(target=target, map_raw=map_raw, baro=0x81, rpm=rpm, counter=counter,
                  full=full, cells=cells, opt2=opt2)
        grid.check(fw_wg(real_fw, **kw), model_wg(cal, **kw), **kw)
    for kw2 in (dict(knock=5), dict(knock=200), dict(timer=0x80), dict(timer=0xFF),
                dict(running=False), dict(baro=0), dict(baro=0xFF),
                dict(knock=5, counter=0x10), dict(target=0x20, map_raw=0x99),
                dict(target=0xCE, map_raw=0, full=True)):
        kw = dict(target=0x9A, map_raw=0xB4, baro=0x81, rpm=0x80, counter=0, full=True,
                  cells=(0x80,) * 5, opt2=opt2)
        kw.update(kw2)
        grid.check(fw_wg(real_fw, **kw), model_wg(cal, **kw), **kw2)
    grid.clean("a DCWOT-family table edit or a models.py change drifted")


@needs_fixtures
def test_wastegate_t2_model_matches_the_firmware(real_fw, cal):
    """The same routine with opt_T2BC set (the T2DCWOT / T2DCWADJ / T2DCWBST
    path, driven through the real dispatcher)."""
    grid = _wg_grid(t2=True)
    opt2 = 0x8D | OPT_T2BC
    for target, map_raw, rpm, counter, full, cells in itertools.product(
            WG_TARGETS, WG_MAPS, WG_RPMS, WG_PHASES, (False, True), CELL_SETS):
        kw = dict(target=target, map_raw=map_raw, baro=0x81, rpm=rpm, counter=counter,
                  full=full, cells=cells, opt2=opt2)
        grid.check(fw_wg(real_fw, **kw), model_wg(cal, **kw), **kw)
    for kw2 in (dict(knock=5), dict(knock=200), dict(running=False), dict(baro=0),
                dict(baro=0xFF), dict(retards=(0, 9, 0, 9)), dict(retards=(9, 9, 9, 9)),
                dict(prev_boost=0x30), dict(target=0x60, map_raw=0xB4, prev_boost=0x20),
                dict(target=0xFF, map_raw=0xFF, prev_boost=0xFF)):
        kw = dict(target=0x9A, map_raw=0xB4, baro=0x81, rpm=0x80, counter=0, full=True,
                  cells=(0x80,) * 5, opt2=opt2)
        kw.update(kw2)
        grid.check(fw_wg(real_fw, **kw), model_wg(cal, **kw), **kw2)
    grid.clean("a T2DCWOT-family table edit or a models.py change drifted")


# ----- deliberately wrong sources ------------------------------------------

def _corrupt_lookup_byte(monkeypatch, table: str, delta: int) -> None:
    """Point the model's byte-table lookups at a wrong copy of one table."""
    original = models.lookup_byte

    def wrong(cal, name, a):
        v = original(cal, name, a)
        return (v + delta) & 0xFF if name == table else v

    monkeypatch.setattr(models, "lookup_byte", wrong)


def _corrupt_lookup_word(monkeypatch, table: str, delta: int) -> None:
    original = models.lookup_word

    def wrong(t, a):
        v = original(t, a)
        return (v + delta) & 0xFFFF if t.cname == table else v

    monkeypatch.setattr(models, "lookup_word", wrong)


@needs_fixtures
def test_a_wrong_spark_table_fails_the_spark_grid_and_names_the_cell(real_fw, cal, monkeypatch):
    """Corrupt the model's HOTMAP lookup (the one total_advance consults):
    part throttle must fail naming the cell, full throttle (which never reads
    HOTMAP) must stay clean."""
    original = timing.lookup

    def wrong(t, a):
        v = original(t, a)
        return (v + 3) & 0xFF if t.cname == "HOTMAP" else v

    monkeypatch.setattr(timing, "lookup", wrong)
    grid = Grid("spark, wrong HOTMAP")
    for rpm, map_psi in ((2000.0, 8.0), (4000.0, 0.0), (5500.0, 16.0)):
        got = real_fw.run("SparkAdvance_TempAboveTMPSWP", bytes_={
            "EngineRpm_HB": cal.by_name["GOVNER"].xaxis.to_raw(rpm),
            "MapValue": cal.by_name["WOTMAP"].xaxis.to_raw(map_psi),
            "BitFlags_4f": B4F_OFFIDLE, "BitFlags_54": 0, "Timer_OpenLoopFraction": 0,
            "AdaptiveRetardIndex": 0, "NO2Retard": 0,
        }, outputs=["CalculatedSparkAdvance"])
        grid.check(got["CalculatedSparkAdvance"] / 2,
                   models.spark_advance(cal, False, rpm, map_psi),
                   throttle="part", rpm=rpm, map_psi=map_psi)
    assert grid.cells, "corrupting the model's HOTMAP did not fail the grid"
    assert all(c.cell["throttle"] == "part" for c in grid.cells)
    assert "rpm=2000.0 map_psi=8.0" in str(grid.cells[0])
    got = real_fw.run("SparkAdvance_TempAboveTMPSWP", bytes_={      # full: no HOTMAP
        "EngineRpm_HB": cal.by_name["GOVNER"].xaxis.to_raw(4000.0),
        "MapValue": cal.by_name["WOTMAP"].xaxis.to_raw(0.0),
        "BitFlags_4f": B4F_OFFIDLE | B4F_FULL, "BitFlags_54": 0,
        "Timer_OpenLoopFraction": 0, "AdaptiveRetardIndex": 0, "NO2Retard": 0,
    }, outputs=["CalculatedSparkAdvance"])
    assert got["CalculatedSparkAdvance"] / 2 == models.spark_advance(cal, True, 4000.0, 0.0)


@needs_fixtures
def test_a_wrong_fuel_table_fails_the_fuel_grid_and_names_the_cell(real_fw, cal, monkeypatch):
    """Corrupt the model's MAPTBL copy: part throttle (the only mode that
    reads MAPTBL here) fails, naming the map cell."""
    _corrupt_lookup_word(monkeypatch, "MAPTBL", +0x200)
    grid = Grid("fuel, wrong MAPTBL")
    for map_raw in (0x40, 0x60, 0x80):
        got = real_fw.run("CalculateInjectorPulsewidthForEngineRunning", bytes_={
            "BitFlags_4f": B4F_OFFIDLE, "BitFlags_54": 0, "BitFlags_55": 0,
            "MapValue": map_raw, "Timer_OpenLoopFraction": 0,
        }, words={"SparkScatterFuelStabilizationValue_HB": 0,
                  "SumOfFuelModifiers_HB": 0x0100,
                  "Pulsewidth_PartThrottleEnrichment_HB": 0, "InjectorPulsewidth_HB": 0},
            outputs=["InjectorPulsewidth_HB", "InjectorPulsewidth_LB"],
            rti_before="Lookup5ByteTable_FromMAP")
        fw_pw = (got["InjectorPulsewidth_HB"] << 8) | got["InjectorPulsewidth_LB"]
        grid.check(fw_pw,
                   models.fuel_pulsewidth(cal, map_raw=map_raw, off_idle=True,
                                          full_throttle=False, ptpw=0),
                   mode="part", map_raw=map_raw)
    assert grid.cells, "corrupting the model's MAPTBL did not fail the grid"
    assert all(c.cell["mode"] == "part" for c in grid.cells)
    assert grid.cells[-1].cell["map_raw"] == 0x80
    assert "map_raw=128" in str(grid.cells[-1])


@needs_fixtures
def test_a_wrong_boost_table_fails_the_bstt_grid_and_names_the_cell(real_fw, cal, monkeypatch):
    """Corrupt the model's WSGCLT copy: cold cells fail naming the coolant."""
    _corrupt_lookup_byte(monkeypatch, "WSGCLT", +1)
    grid = Grid("boost target, wrong WSGCLT")
    for coolant in (0x10, 0x60, 0xF0):
        kw = dict(rpm=0x80, coolant=coolant, timer=0, speed=0x0180, full=True)
        grid.check(fw_bstt(real_fw, **kw), model_bstt(cal, **kw), coolant=coolant)
    assert grid.cells, "corrupting the model's WSGCLT did not fail the grid"
    assert any(c.cell["coolant"] == 0x10 for c in grid.cells)


@needs_fixtures
def test_a_wrong_wastegate_table_fails_the_wg_grid_and_names_the_cell(real_fw, cal, monkeypatch):
    """Corrupt the model's DCWOT copy: the T1 grid fails naming the target."""
    _corrupt_lookup_byte(monkeypatch, "DCWOT", +3)
    grid = Grid("wastegate duty, wrong DCWOT")
    for target in (0x81, 0xB4):
        kw = dict(target=target, map_raw=0xB4, baro=0x81, rpm=0x80, counter=0,
                  full=True, cells=(0x80,) * 5, opt2=0x8D)
        grid.check(fw_wg(real_fw, **kw), model_wg(cal, **kw), target=target)
    assert grid.cells, "corrupting the model's DCWOT did not fail the grid"
    assert any(c.cell["target"] == 0x81 for c in grid.cells)
