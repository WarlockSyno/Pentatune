"""Pure models of the firmware's computed outputs, traced from T-SMEC v19.

Each function here mirrors one firmware routine instruction for instruction,
working on raw counts (the same numbers that live in RAM), so
tests/test_model_grids.py can run the real routine on the interpreter and
compare exactly. The model is the independent half of that check: it is
written from the ASM, never from the emulator's behaviour.

    spark_advance      SparkAdvance (cal/timing.total_advance, reused)
    pump_shot          PTPW: CalculatePartThrottleTransientFuel_MM (ASM 6330)
    fuel_pulsewidth    InjectorPulsewidth: CalculateInjectorPulsewidthFor-
                       EngineRunning (ASM 6776), with the pump shot added
    boost_target       BoostTarget: CalcTargetBoost_MM (ASM 9344)
    wastegate_duty     CurrentWastegateDutyCycle: CalcWGDutyCycle_MM (ASM 9430),
                       T1 (DCWOT) and T2 (T2DCWOT) paths

Everything is a pure function of (calibration, inputs). Time-domain state the
firmware evolves between calls (decays, adaptive cell updates, learned
MINTHR, boost-creep timers) is an input here, not a behaviour; the grid tests
state exactly which of those regions the grids do and do not cover.

Lookup helpers mirror the two firmware interpolators:

    lookup_byte   Lookup4ByteTable (ASM 9060), byte result, as cal/timing
    lookup_word   Lookup5ByteTable (ASM 6853), word result, fuel/dwell tables

Both use the stored slopes (ScaleYbyA, ASM 9108), so a hand-edited slope
shows up in the models the same way it does in the ECU.
"""
from __future__ import annotations

from ..platform import TSMEC_V19

from . import timing
from .model import Table
from .parser import CalFile

SIGN_BIT = TSMEC_V19.isa.sign_bit   # the native word's top bit — what `bpl` tests — from the profile (ticket 03)


def lookup_byte(cal: CalFile, name: str, a: int) -> int:
    """Lookup4ByteTable through the cal's named table."""
    return timing.lookup(cal.by_name[name], a)


def lookup_word(t: Table, a: int) -> int:
    """Lookup5ByteTable: word result, interpolated with the stored 16-bit slope.

    Word tables are a list of 5-byte entries (x, base word, slope word) ending
    in a lone 0xFF terminator byte. An index at or below the first x returns
    the first base word; past the last x the walk stops at the terminator and
    the last entry's slope extrapolates (real ECU behaviour on this cal, whose
    fuel tables end well below 0xFF).
    """
    vals = [d.value for d in t.data]
    n = (len(vals) - 1) // 3                 # entries; the last datum is the 0xFF terminator
    if a <= vals[0]:
        return vals[1]
    k = 0
    while k + 1 < n and a > vals[3 * (k + 1)]:
        k += 1
    d = (a - vals[3 * k]) & 0xFF
    slope = vals[3 * k + 2]
    prod = d * (slope & 0xFF)                # mul: delta * slope_lo
    interp = (d * (slope >> 8)               # mul: delta * slope_hi
              + (prod >> 8)                  # adca: high byte of the low product
              + ((prod >> 7) & 1))           # mul carry = rounding bit
    return (vals[3 * k + 1] + interp) & 0xFFFF


def _s8(v: int) -> int:
    return v - 256 if v > 127 else v


def word_table_last_x(t: Table) -> int:
    """Highest x of a word (5-byte entry) table: the last point before the
    0xFF terminator. Above it the ECU extrapolates the last slope."""
    vals = [d.value for d in t.data]
    return vals[3 * ((len(vals) - 1) // 3 - 1)]


def _scalar(cal: CalFile, name: str) -> int:
    return cal.by_name[name].data[0].value


# ----- spark ---------------------------------------------------------------

def spark_advance(cal: CalFile, full: bool, rpm: float, map_psi: float) -> float:
    """CalculatedSparkAdvance in degrees, warm engine, no knock or nitrous.

    Reused from cal/timing (the Tune tab's timing view), which is already
    traced from SparkAdvance in the ASM; kept here so all four models have
    one name and the grid test compares like with like.
    """
    return timing.total_advance(cal, full, rpm, map_psi)


# ----- pump shot (PTPW) ----------------------------------------------------

def pump_shot(cal: CalFile, *, map_raw: int, avg_map_raw: int, tps_raw: int,
              avg_tps_raw: int, coolant_raw: int, off_idle: bool,
              config_raw: int | None = None, oc1_toggle: bool = False,
              ais_desired_raw: int = 0, ais_current_raw: int = 0) -> int:
    """Pulsewidth_PartThrottleEnrichment word: CalculatePartThrottleTransientFuel_MM.

    MAP part: excess of (MapValue - AverageMAPValue) over MAPTRG, capped at
    MAPMAX, times AESLOP(coolant). Skipped when CONFIG sets
    cfg_UseTPSTransFuelEarly (0x02) and the throttle is closed. A decreasing
    MAP contributes nothing (the decel lean-out factors it sets are
    time-domain state, not part of PTPW).

    TPS part: same with (TpsVolts - AverageTPSVolts), POSTRG, THRMAX,
    POSSLP(coolant). The two 8x8 products add into a word that wraps.

    AIS part: with the throttle closed, OC1 toggling and an idle-motor step of
    at least POSTIG counts, PTPW is the POSFUL word instead of the sum.
    """
    config = _scalar(cal, "CONFIG") if config_raw is None else config_raw
    total = 0
    skip_map = not off_idle and bool(config & 0x02)
    if map_raw >= avg_map_raw and not skip_map:
        d = map_raw - avg_map_raw - _scalar(cal, "MAPTRG")
        if d >= 0:
            d = min(d, _scalar(cal, "MAPMAX"))
            total = d * lookup_byte(cal, "AESLOP", coolant_raw)
    if tps_raw >= avg_tps_raw:
        d = tps_raw - avg_tps_raw - _scalar(cal, "POSTRG")
        if d >= 0:
            d = min(d, _scalar(cal, "THRMAX"))
            total = (total + d * lookup_byte(cal, "POSSLP", coolant_raw)) & 0xFFFF
    if not off_idle:
        if not oc1_toggle:
            return total
        step = (ais_desired_raw - ais_current_raw) & 0xFF
        if step < _scalar(cal, "POSTIG"):
            return total
        return _scalar(cal, "POSFUL")          # word, not a curve
    return total


# ----- injector pulsewidth -------------------------------------------------

def _scale_by_fraction(value: int, fraction: int, add_one: bool) -> int:
    """ScaleXbyB_addingA_intoD: value + value*fraction/256, saturating at
    0xFFFF; add_one is the A=1 caller flag (value + value*fraction/256)."""
    prod = value * fraction
    out = (prod >> 8) + ((prod >> 7) & 1)      # ScaleYbyA, word result
    if add_one:
        out += value
    return min(out, 0xFFFF)


def fuel_pulsewidth(cal: CalFile, *, map_raw: int, off_idle: bool, full_throttle: bool,
                    open_loop_fraction: int = 0, scatter: int = 0,
                    modifiers: int = 0x0100, ptpw: int = 0) -> int:
    """InjectorPulsewidth word from CalculateInjectorPulsewidthForEngineRunning.

    Base table by throttle state, exactly as the ASM branches on BitFlags_4f:

        closed (OffIdle clear)  min(MAPIDL(map), WOTTBL(map))
        part                    min(MAPTBL(map) scaled by Timer_OpenLoop-
                                Fraction, WOTTBL(map))
        full                    WOTTBL(map)

    then + SparkScatterFuelStabilizationValue (word, wraps); if bit 15 of the
    sum is set the result is PTPW alone. Otherwise the base is scaled by
    SumOfFuelModifiers/256 (the high products kept, the low x low product
    dropped, saturating at 0xFFFF) and PTPW is added, saturating again.

    The content of SumOfFuelModifiers (cold enrichment, load enrichment, baro
    and charge temp corrections, block learn) is a separate routine
    (CalculateSumOfAllFuelModifiers_MM); here it is an input, 0x0100 = no
    correction. Same for the starting-fuel decay that follows: BitFlags_54
    b54_Starting is clear on every path this models.
    """
    wot = lookup_word(cal.by_name["WOTTBL"], map_raw)
    if not off_idle:
        base = min(lookup_word(cal.by_name["MAPIDL"], map_raw), wot)
    elif full_throttle:
        base = wot
    else:
        part = lookup_word(cal.by_name["MAPTBL"], map_raw)
        part = _scale_by_fraction(part, open_loop_fraction, add_one=True)
        base = min(part, wot)

    combined = (base + scatter) & 0xFFFF
    if combined & SIGN_BIT:                      # bpl fails: PW is PTPW alone
        return ptpw

    # The modifiers multiply, instruction for instruction (ASM 6813):
    # ScaleYbyA(lo byte, full modifiers word), + hi * mod_lo (word, carry
    # saturates), then hi * mod_hi into the high byte (carry saturates),
    # then + PTPW (carry saturates).
    hi, lo = combined >> 8, combined & 0xFF
    m_hi, m_lo = (modifiers >> 8) & 0xFF, modifiers & 0xFF
    prod_lo = lo * m_lo
    word = lo * m_hi + (prod_lo >> 8) + ((prod_lo >> 7) & 1)   # ScaleYbyA
    word += hi * m_lo                          # addd Temp5
    if word > 0xFFFF:
        return 0xFFFF
    top = hi * m_hi                            # tsta: must fit a byte
    if top > 0xFF or top + (word >> 8) > 0xFF:
        return 0xFFFF
    scaled = ((top + (word >> 8)) << 8) | (word & 0xFF)
    return min(scaled + ptpw, 0xFFFF)


# ----- boost target (BSTT) -------------------------------------------------

def boost_target(cal: CalFile, *, atm_offset: int, rpm_raw: int, boost_timer_raw: int,
                 coolant_raw: int, charge_raw: int, speed_word: int, tps_raw: int,
                 minthr_raw: int, baro_raw: int, full_throttle: bool,
                 staging: bool = False, opt1_raw: int | None = None,
                 switch_port: int = 0) -> int | None:
    """BoostTarget byte from CalcTargetBoost_MM, or None when the routine
    leaves the old value alone (ATMOffset 0x11 or 0x14 returns early).

    The target is the smallest of the allowed-boost lookups, then baro is
    added to make an absolute MAP target:

        WSGRPM(rpm)           always
        WSGTIM(boost timer)   time in boost
        WSGCLT(coolant)       engine temp
        WSGCHG(charge temp)   charge temperature
        MXSBST(speed)         index is the speed word shifted left 3, high
                              byte only (the ldd/asld asld asld, ASM 9372)
        WSGPRT(tps - MINTHR)  part throttle only, floored at 0
        STGBST                while staging (Turbonator flag)
        LOWBST                switchable boost selected "lo" (OPTN1)

    BSTSWS is the port mask of the switch input, read from
    SwitchPortAccessReg (0x6000); opt_SwBstPol picks whether a set bit means
    hi or lo boost.
    """
    if atm_offset in (0x11, 0x14):
        return None
    target = lookup_byte(cal, "WSGRPM", rpm_raw)
    for name, a in (("WSGTIM", boost_timer_raw), ("WSGCLT", coolant_raw),
                    ("WSGCHG", charge_raw),
                    ("MXSBST", (speed_word << 3 & 0xFFFF) >> 8)):
        target = min(target, lookup_byte(cal, name, a))
    if not full_throttle:
        target = min(target, lookup_byte(cal, "WSGPRT", max(0, tps_raw - minthr_raw)))
    if staging:
        target = min(target, _scalar(cal, "STGBST"))
    opt1 = _scalar(cal, "OPTN1") if opt1_raw is None else opt1_raw
    if opt1 & 0x01:                                        # opt_SwBoost
        sw = _scalar(cal, "BSTSWS")                        # the cal byte is a port mask
        picked_hi = bool(switch_port & sw)
        if opt1 & 0x02:                                    # opt_SwBstPol
            picked_hi = not picked_hi
        if not picked_hi:
            target = min(target, _scalar(cal, "LOWBST"))
    return min(target + baro_raw, 0xFF)


# ----- wastegate duty ------------------------------------------------------

def _adjust(base: int, delta: int) -> int:
    """WGDC_AdjustWGDutyCycle: base + signed delta, clamped to 0..200."""
    return max(0, min(200, base + _s8(delta)))


def _combine(base: int, cell: int, knock: int, t2: bool) -> int:
    """Final combination: base + (cell - 128) clamped 0..200, then the knock
    correction. T1 subtracts it (more duty less boost); T2 adds it, capped at
    0xFF (the T2 solenoid is plumbed the other way round)."""
    duty = max(0, min(200, base + cell - 0x80))
    if t2:
        return min(duty + knock, 0xFF)
    return max(0, duty - knock)


def wastegate_duty(cal: CalFile, *, target_raw: int, map_raw: int, baro_raw: int,
                   rpm_raw: int, counter_mainloop: int, full_throttle: bool,
                   engine_running: bool = True, cells: tuple[int, ...] = (0, 0, 0, 0, 0),
                   knock: int = 0, cyl_retards: tuple[int, int, int, int] = (0, 0, 0, 0),
                   boost_timer_raw: int = 0, previous_boost_raw: int = 0,
                   opt2_raw: int | None = None) -> int:
    """CurrentWastegateDutyCycle from CalcWGDutyCycle_MM (T1 and T2 paths).

    The path is picked by OPTN2 opt_T2BC (0x40) exactly as the dispatcher
    does; the car's tune has it clear, so T1 is what the ECU runs.

    Shared: engine-not-running gate (duty 0), the MAP switch point gate, the
    base duty (T1: DCWOT + DCWADJ + DCWBST; T2: rate-limit early exit at 200,
    the MPCORR boost-delta correction into the T2DCWOT index, T2DCWADJ at
    full throttle only, T2DCWBST negated), the adaptive cell choice, and the
    final combination with the cell and the knock correction.

    cyl_retards is the four knock-retard counters in the order the T2
    knock walk visits them (Cylinder2, 1, 3, 4 addresses). The five adaptive
    cells, the knock correction, the cylinder counters, the boost-creep timer
    and the previous boost sample are time-domain state on the real ECU; the
    grids in test_model_grids.py cover what a single call can reach and state
    the rest.
    """
    t2 = (_scalar(cal, "OPTN2") if opt2_raw is None else opt2_raw) & 0x40 != 0
    if not engine_running:
        return 0
    mappt2 = _scalar(cal, "MAPPT2")
    if not t2:
        # T1 gate: (baro + MAPPT2) & 0xFF <= MAP
        if ((baro_raw + mappt2) & 0xFF) > map_raw:
            return 0
        # Index for the base DCWOT lookup, as the fall-through paths leave A:
        # on the 31 of 32 loop phases that skip the boost-creep check, and
        # below RPMBST, A still holds baro + MAPPT2 from the gate compare.
        if counter_mainloop & 0x1F:
            index = (baro_raw + mappt2) & 0xFF
        elif rpm_raw < _scalar(cal, "RPMBST"):
            index = (baro_raw + mappt2) & 0xFF
        elif boost_timer_raw == 0xFF:
            index = 0
        else:
            index = max(0, target_raw - baro_raw)
        base = _adjust(lookup_byte(cal, "DCWOT", index), lookup_byte(cal, "DCWADJ", rpm_raw))
        base = _adjust(base, lookup_byte(cal, "DCWBST", max(0, target_raw - map_raw)))
        # Knock correction decays by DCDECK on the phases DECTIM selects.
        if not (counter_mainloop & _scalar(cal, "DECTIM")):
            knock = max(0, knock - _scalar(cal, "DCDECK"))
        cell = _pick_cell(cal, target_raw, baro_raw, rpm_raw, cells)
        return _combine(base, cell, knock, t2=False)

    # T2 gate: no borrow in MAP - baro, and at least MAPPT2 above it.
    boost = (map_raw - baro_raw) & 0xFF
    if map_raw < baro_raw or boost < mappt2:
        return 0
    delta = (boost - previous_boost_raw) & 0xFF      # BoostDelta, signed
    magnitude = (-delta if delta > 127 else delta) & 0xFF
    if delta <= 127:                                 # bpl: rising or level
        if magnitude >= lookup_byte(cal, "T2RATLIM", rpm_raw):
            return 200                               # T2PRTMAX, rate limit hit
    correction = 0
    if magnitude:                                    # bls on |delta| - T2MPDEL
        index = (target_raw - map_raw + 0x80) & 0xFF
        product = magnitude * lookup_byte(cal, "T2RESFAC", index)
        if product >> 8:                             # tsta on the high byte
            correction = 0xFF
            cap = _scalar(cal, "UPRLIM") if delta <= 127 else _scalar(cal, "LWRLIM")
            correction = min(correction, cap)
    if delta <= 127:                                 # rising: target minus correction
        effective = max(0, target_raw - correction)
    else:                                            # falling: target plus correction
        effective = min(0xFF, target_raw + correction)
    base = lookup_byte(cal, "T2DCWOT", max(0, effective - baro_raw))
    if full_throttle:
        base = _adjust(base, lookup_byte(cal, "T2DCWADJ", rpm_raw))
    if any((r & 0x3F) >= _scalar(cal, "T2WGKNRD") for r in cyl_retards):
        if not (counter_mainloop & _scalar(cal, "T2DECTIM")):
            knock = max(0, knock - _scalar(cal, "T2DCDECK"))
    else:
        knock = 0
    base = _adjust(base, (0 - lookup_byte(cal, "T2DCWBST", max(0, target_raw - map_raw))) & 0xFF)
    cell = _pick_cell(cal, target_raw, baro_raw, rpm_raw, cells, mappt_name="T2MAPPT")
    return _combine(base, cell, knock, t2=True)


def _pick_cell(cal: CalFile, target: int, baro_raw: int, rpm_raw: int,
               cells: tuple[int, ...], mappt_name: str = "MAPPT") -> int:
    """Adaptive cell choice: below baro+MAPPT the first cell, then rpm bands
    DCRPM1/2/3. The switch-point add saturates at 0xFF (bcc / ldab #0xff)."""
    limit = baro_raw + _scalar(cal, mappt_name)
    if limit > 0xFF:
        limit = 0xFF
    if target < limit:
        return cells[0]
    for cell, boundary in zip(cells[1:], ("DCRPM1", "DCRPM2", "DCRPM3")):
        if rpm_raw < _scalar(cal, boundary):
            return cell
    return cells[4]
