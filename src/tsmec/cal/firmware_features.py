"""Feature pages: the T-SMEC v19 firmware features, each with its tables, option bits and log channels.

Every description was written from what the ASM (T-SMEC_v19.asm) does, with
line numbers in the comments; where MP Tuner's labels disagree with the
firmware, the page's `notes` say so.

    features(cal)                      -> list[Feature]   (.tables present, .missing names, .bits)
    feature(cal, key)                  -> Feature
    bit_symbols(cal, cname)            -> {symbol: (bit, comment)} from the cal's own `opt_X = $%...` equates
    set_bit(cal, cname, bit, on)       -> None, one undo step
    nb_curve(cal)                      -> list[NBPoint]   AFR -> narrowband volts, as ConvertWB2NBSignal_MM computes it
    nb_switch_afr(cal, switch_v=0.45)  -> AFR at which the simulated narrowband crosses switch_v
    set_nb_switch_afr(cal, afr, ...)   -> new switch AFR; shifts AFR2NB's points along x, one undo step
    nb_axis_mismatch(cal)              -> warning text when AFR2NB's x tag differs from WB2AFR's y tag

Option bits are found by the firmware's own symbol (`opt_StageLim`, ...),
which the cal file defines right after the OPTN1/OPTN2/CONFIG byte. That
matters: MP Tuner's `;mpchoices` labels OPTN1 bits 5 and 6 as the nitrous
bits, but the firmware tests opt_NO2Retard = bit 2 and opt_NO2Pol = bit 3.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import NamedTuple

from . import curves
from .model import Kind, Table
from .parser import LABEL_RE, CalFile
from .timing import lookup

EQU_RE = re.compile(r"^\s*(\w+)\s*=\s*\$%([01]{8})\s*;?\s*(.*)$")


class Bit(NamedTuple):
    table: str
    index: int      # 0 = least significant bit
    name: str       # MP Tuner's label for the bit (`;mpchoices`)
    is_set: bool


@dataclass(frozen=True)
class FeatureDef:
    key: str
    title: str
    description: str
    tables: tuple[str, ...]
    bits: tuple[tuple[str, str], ...] = ()      # (table cname, firmware symbol)
    channels: tuple[str, ...] = ()              # log channel short names (logger.channels)
    notes: tuple[str, ...] = ()


@dataclass
class Feature:
    key: str
    title: str
    description: str
    tables: list[Table]
    missing: list[str]
    bits: list[Bit]
    channels: list[str]
    notes: list[str] = field(default_factory=list)


FEATURES: tuple[FeatureDef, ...] = (
    # LaunchControl_MM, ASM 10050-10132; spark cut pattern 10164-10230; staging boost 9386-9390.
    FeatureDef(
        "launch", "Launch control / 2-step",
        "Works while OPTN2 Launch_Control is set, the switch picked in STGSWS is on (no switch picked means "
        "speed only), throttle is at least STGTPS above the learned closed-throttle TPS and the car is slower "
        "than STGSPD. Then the engine is cut above STGROF rpm and comes back below STGRON. The cut is fuel, "
        "spark or both, chosen by the OPTN2 rev-limiter bits. Spark cut skips cylinders in the pattern from "
        "LNCPDT / LNCBDT picked by SPKFRC; Bang_Bang shortens the pattern by one. While launch is active "
        "the boost target is capped at STGBST.",
        ("STGSWS", "STGSPD", "STGTPS", "STGROF", "STGRON", "STGBST", "LNCBDT", "LNCPDT", "SPKFRC"),
        (("OPTN2", "opt_StageLim"), ("OPTN2", "opt_FuelRevLim"), ("OPTN2", "opt_SprkRevLim"),
         ("OPTN2", "opt_BangBang")),
        ("RPM", "VEHSPD", "TPSV", "MinTPS", "TurbFlg", "PtnSPK", "CntSPK", "BSTT", "MAP"),
        ("OPTN2 bit 2 (opt_StageLim, MP Tuner 'Launch_Control') is commented 'Suppress the EMR code' in the "
         "cal file, but the firmware uses it only to enable launch control (ASM 10057-10059); the EMR routine "
         "was removed (ASM 252).",
         "The Spark-based / Fuel-based rev limiter bits only choose how launch control cuts (ASM 10105-10112). "
         "The normal rev limiter (REVLMT6 / REVLMT5) always cuts fuel.")),
    # CalculateSparkCutandAntiLagRetard_Routine, ASM 10134-10198, called from the ignition interrupt (7035).
    FeatureDef(
        "antilag", "Anti-lag",
        "Only while launch control is active and above ANLGRP rpm: the total spark advance is replaced by "
        "ANTLAGX (signed, so it can be retard), every ignition event. Needs OPTN2 Anti-Lag_Timing.",
        ("ANTLAGX", "ANLGRP"),
        (("OPTN2", "opt_AntiLag"),),
        ("RPM", "FINADV", "ADV", "TurbFlg"),
        ("The firmware calls this table ANTLAG (ASM 10193); MP Tuner's short name is ANTLAGX.",)),
    # CheckBoostSwitch, ASM 9392-9419.
    FeatureDef(
        "swboost", "Switchable boost",
        "With OPTN1 Switchable_boost_enable set, the switch input picked in BSTSWS selects low boost: the "
        "boost target is capped at LOWBST. Boost_switch_polarity set means low boost when the input is off; "
        "clear means low boost when it is on.",
        ("BSTSWS", "LOWBST"),
        (("OPTN1", "opt_SwBoost"), ("OPTN1", "opt_SwBstPol")),
        ("BSTT", "MAP", "Switch1", "Switch2")),
    # CalculateNO2Retard_Routine_MM, ASM 10259-10289; applied in SparkAdvance at 7932.
    FeatureDef(
        "nitrous", "Nitrous retard",
        "With the nitrous retard bit set, the switch input picked in NO2SWS pulls NO2RET of timing. The "
        "polarity bit set means retard when the input is off; clear means retard when it is on.",
        ("NO2SWS", "NO2RET"),
        (("OPTN1", "opt_NO2Retard"), ("OPTN1", "opt_NO2Pol")),
        ("NO2RET", "FINADV", "Switch1", "Switch2"),
        ("The firmware tests OPTN1 bit 2 (opt_NO2Retard) and bit 3 (opt_NO2Pol), which MP Tuner shows as "
         "'Bit2' and 'Bit3'. MP Tuner's 'NO2_Retard_Enable' (bit 6) and 'NO2_Sw_Polarity' (bit 5) do nothing.",
         "NO2RET is divided by 8 with a signed shift (asra, ASM 10282-10285): a raw value above 0x7F "
         "(about 7.5 deg on MP Tuner's scale) becomes negative and adds timing instead of pulling it.")),
    # Alky routines are commented out: ASM 10479-10560.
    FeatureDef(
        "alky", "Alky injection",
        "MAP on/off set points for an alky pump and two injector stages. The control code is commented out "
        "in T-SMEC v19, so these tables have no effect with this firmware.",
        ("AKPMON", "AKPMOF", "AKI1ON", "AKI1OF", "AKI2ON", "AKI2OF"),
        (), ("MAP",),
        ("Alky routines: ASM lines 10479-10560, all commented out.",)),
    # T-SMEC decel cut: ASM 2005-2047 (flag), 5564-5571 / 5668-5675 (cut and resume).
    # Stock Chrysler decel shutoff: Cutout_CheckMPHLimitingValues 5648-5664, resume 5676-5682.
    FeatureDef(
        "decel", "Decel fuel cut",
        "At closed throttle, after DCLMER of run time, above DCLMCT coolant and below MPHREF speed, decel "
        "cut arms once rpm is DCLRPH above the idle target and stays armed until it falls to DCLRPL above "
        "idle, when the AIS is opened by DCAISI. While armed, fuel is cut above DFRPMH over idle and back on "
        "at DFRPML over idle. The stock Chrysler shutoff also runs: falling to idle above DFRPM2 rpm, faster "
        "than DFSMPH, warmer than DFSTMP and after DFSTMR run time, with fuel back below DFRPM1.",
        ("DCLMER", "DCLMCT", "DCLRPH", "DCLRPL", "DCAISI", "DFRPMH", "DFRPML", "MPHREF",
         "DFRPM1", "DFRPM2", "DFSMPH", "DFSTMP", "DFSTMR"),
        (), ("RPM", "TgtIdl", "VEHSPD", "COOL", "TurbFlg", "InjPW", "AISPOS"),
        ("There is no enable bit: raise DCLRPH to stop the T-SMEC decel cut arming.",
         "DCLRFQ, DCLMIN and DCLMN2 are decel AIS (air) settings, not fuel cut; they are on the Idle page.")),
    # Cutout routine, ASM 5573-5747.
    FeatureDef(
        "limiters", "Limiters",
        "Fuel is cut one rotation at a time. Overboost: once boost (MAP minus baro) passes MPSHFT a "
        "TRNTIM countdown starts; fuel is cut and code 45 set when it runs out, or at once when boost "
        "passes MPSHFT + MPSHFA. With a wastegate solenoid fault the limit is LMPSHF. Rev limit: fuel off at "
        "REVLMT6, back on below REVLMT5; REVLMT to REVLMT4 are lower limp-in limits used with a MAP or TPS "
        "fault. Speed limit: above SPDRPM rpm and SPDLMH speed, restored below SPDRPM2 or SPDLML.",
        ("REVLMT", "REVLMT2", "REVLMT3", "REVLMT4", "REVLMT5", "REVLMT6", "THRTHR", "RVLSPD",
         "SPDRPM", "SPDRPM2", "SPDLMH", "SPDLML", "MPSHFT", "MPSHFA", "TRNTIM", "LMPSHF"),
        (), ("RPM", "MAP", "BARO", "VEHSPD", "TmOBCnt", "TurbFlg", "IPL1", "IPL2"),
        ("MPSHFA is compared after MPSHFT has been subtracted (ASM 5591-5597), so the instant cut is at "
         "MPSHFT + MPSHFA, not at MPSHFA.",
         "The ASM names TRNTIM 'TRNTM_OverboostFuelShutoffDelay' (ASM 5589).")),
    # ConvertWB2NBSignal_MM, ASM 10232-10250.
    FeatureDef(
        "wb2nb", "Wideband to narrowband",
        "With OPTN2 WB-2-NB_Conversion set, the wideband input is turned into an AFR with WB2AFR (logged as "
        "AFRatio), then into a simulated narrowband voltage with AFR2NB, plus NBOFFS, and the stock O2 "
        "closed loop runs on that. With the bit clear the raw input is used as the O2 signal unchanged.",
        ("AFR2NB", "WB2AFR", "NBOFFS"),
        (("OPTN2", "opt_WB2NB"),),
        ("RawAirFuelSensInput", "AFRatio", "O2SensorValue"),
        ("NBOFFS is added with no overflow check (adda, ASM 10246): a large offset wraps round.",
         "AFR2NB's x is the raw AFRatio byte, so its AFR scale is WB2AFR's y scale.")),
    # Idle: target 2063-2090, AIS start 2134, AIS delay 6917, decel AIS 1956-1966,
    # spark scatter 8045-8063, fuel stabilisation 5888-5924.
    FeatureDef(
        "idle", "Idle",
        "Idle speed target comes from AISPN (park / neutral) or AISCLD (in gear) by coolant. The AIS starts "
        "at AISTRT steps and its rpm feedback waits AISDLY after start. Spark scatter holds idle: below the "
        "target SPKADD adds timing by rpm error, above it SPKRET removes timing (above SSTEMP coolant, after "
        "SSITIM). IDLADD adds fuel by rpm error above IDLTMP. DCLRFQ, DCLMIN and DCLMN2 set how the AIS "
        "follows MAP on decel.",
        ("AISPN", "AISCLD", "IDLDEF", "AISTRT", "AISDLY", "AISMPH", "AISLMH", "AISLML", "AISFRQ", "AISHLM",
         "AISFAN", "DCLRFQ", "DCLMIN", "DCLMN2", "SPKADD", "SPKRET", "SSTEMP", "SSITIM", "SSIPRD",
         "IDLADD", "IDLTMP"),
        (), ("RPM", "TgtIdl", "AISPOS", "SpSctr", "SSFUEL", "COOL", "MAP")),
    # Fan, ASM 1700-1765.
    FeatureDef(
        "fan", "Fan",
        "The fan runs above the on temperature and stops below the off temperature: FANTMP1 / FANTMP2 at "
        "speed, FANTMP3 / FANTMP4 at low speed (FNSPHI and FNSPLO pick the band, with hysteresis). It also "
        "runs when MAP is FANMAP above baro, when battery temperature passes FANBAT, with the A/C on (if "
        "CONFIG A/C_Installed) and with a bad coolant sensor. The AIS opens AISFAN steps when it starts at "
        "closed throttle.",
        ("FANTMP1", "FANTMP2", "FANTMP3", "FANTMP4", "FNSPHI", "FNSPLO", "FANMAP", "FANBAT", "AISFAN"),
        (("CONFIG", "cfg_AC"),),
        ("COOL", "VEHSPD", "MAP", "BARO", "PIAB")),
    # CalcTargetBoost_MM, ASM 9348-9425; WG routine choice 9430-9434.
    FeatureDef(
        "boost", "Boost targets",
        "The boost target is the smallest of WSGRPM (rpm), WSGTIM (time in boost), WSGCLT (coolant), WSGCHG "
        "(charge temperature), MXSBST (speed) and, at part throttle, WSGPRT (throttle). Launch control caps "
        "it at STGBST and switchable boost at LOWBST. Baro is added and the result logged as BSTT. OPTN2 "
        "T2_Boost_Control picks the T2-style wastegate duty routine.",
        ("WSGRPM", "WSGTIM", "WSGCLT", "WSGCHG", "MXSBST", "WSGPRT", "LOWBST", "STGBST"),
        (("OPTN2", "opt_T2BC"),),
        ("BSTT", "MAP", "BARO", "WGDC", "TIMBST", "DCCOR1", "DCCOR2", "DCCOR3", "DCCOR4", "DCCOR5"),
        ("BSTT is the logged target (RAM BoostTarget), not a table.",)),
    # UseCELForKnockIndication_MM, ASM 10024-10046.
    FeatureDef(
        "knockcel", "Check engine light on knock",
        "With OPTN1 FlashCE_On_Knock_Enable set and coolant above KNKMIN, the check engine light is lit "
        "whenever any cylinder has knock retard.",
        ("KNKMIN",),
        (("OPTN1", "opt_FlashCE"),),
        ("RT1", "RT2", "RT3", "RT4", "COOL")),
)


# ---------- option bits ----------

def bit_symbols(cal: CalFile, cname: str) -> dict[str, tuple[int, str]]:
    """The `name = $%00000100 ; comment` equates written after a bitfield's data in the cal file."""
    t = cal.by_name.get(cname)
    if not t or not t.data:
        return {}
    out: dict[str, tuple[int, str]] = {}
    for line in cal.lines[t.data[-1].line + 1:]:
        if LABEL_RE.match(line) or line.lstrip().startswith((".org", ";.org")):
            break
        m = EQU_RE.match(line)
        if m:
            v = int(m.group(2), 2)
            if v and not v & (v - 1):
                out[m.group(1)] = (v.bit_length() - 1, m.group(3).strip())
    return out


def _bit(cal: CalFile, cname: str, index: int) -> Bit:
    t = cal.by_name[cname]
    name = t.choices[index].replace("_", " ") if index < len(t.choices) else f"bit{index}"
    return Bit(cname, index, name, bool(t.data[0].value >> index & 1))


def set_bit(cal: CalFile, cname: str, index: int, on: bool) -> None:
    """Set or clear one bit of a bitfield table, as one undo step."""
    t = cal.by_name[cname]
    if t.kind != Kind.BITFIELD or not 0 <= index < 8:
        raise ValueError(f"{cname} bit {index}: not a bitfield bit")
    v = t.data[0].value
    new = v | 1 << index if on else v & ~(1 << index)
    with cal.edit(f"{cname} bit {index} {'on' if on else 'off'}"):
        cal.set_raw(t, 0, new)


# ---------- feature pages ----------

def _build(cal: CalFile, d: FeatureDef) -> Feature:
    tables = [cal.by_name[n] for n in d.tables if n in cal.by_name]
    missing = [n for n in d.tables if n not in cal.by_name]
    bits, notes = [], list(d.notes)
    for cname, sym in d.bits:
        if cname not in cal.by_name or cal.by_name[cname].kind != Kind.BITFIELD:
            missing.append(cname)
            continue
        found = bit_symbols(cal, cname).get(sym)
        if found is None:
            notes.append(f"{cname} has no {sym} equate in this cal; that bit could not be located.")
            continue
        bits.append(_bit(cal, cname, found[0]))
    return Feature(d.key, d.title, d.description, tables, missing, bits, list(d.channels), notes)


def features(cal: CalFile) -> list[Feature]:
    """Every feature page for this cal; names the cal lacks are listed in `.missing`."""
    return [_build(cal, d) for d in FEATURES]


def feature(cal: CalFile, key: str) -> Feature:
    for d in FEATURES:
        if d.key == key:
            return _build(cal, d)
    raise KeyError(key)


# ---------- wideband to narrowband ----------
# ConvertWB2NBSignal_MM (ASM 10232-10250):
#   AFRatio       = WB2AFR(RawAirFuelSensInput)            Lookup4ByteTable
#   O2SensorValue = AFR2NB(AFRatio) + NBOFFS               8-bit add, wraps
# AFR2NB's x is therefore the raw AFRatio byte, whose AFR scale is WB2AFR's y axis.

@dataclass
class NBPoint:
    afr_raw: int
    afr: float
    nb_raw: int
    volts: float


def _nb_tables(cal: CalFile) -> tuple[Table, Table, int]:
    for n in ("AFR2NB", "WB2AFR"):
        if n not in cal.by_name or cal.by_name[n].kind != Kind.CURVE:
            raise ValueError(f"this cal has no {n} curve")
    off = cal.raw("NBOFFS") if "NBOFFS" in cal.by_name else 0
    return cal.by_name["AFR2NB"], cal.by_name["WB2AFR"], off


def nb_curve(cal: CalFile) -> list[NBPoint]:
    """Simulated narrowband volts for every AFRatio byte, as the firmware computes it."""
    a2n, w2a, off = _nb_tables(cal)
    out = []
    for r in range(256):
        nb = (lookup(a2n, r) + off) & 0xFF
        out.append(NBPoint(r, w2a.yaxis.to_eng(r), nb, a2n.yaxis.to_eng(nb)))
    return out


def nb_switch_afr(cal: CalFile, switch_v: float = 0.45) -> float | None:
    """AFR where the simulated narrowband first drops through switch_v (rich to lean)."""
    pts = nb_curve(cal)
    for p, q in zip(pts, pts[1:]):
        if p.volts >= switch_v > q.volts:
            f = (p.volts - switch_v) / (p.volts - q.volts)
            return p.afr + (q.afr - p.afr) * f
    return None


def nb_axis_mismatch(cal: CalFile) -> str | None:
    """AFR2NB's x tag should equal WB2AFR's y tag; say so when it doesn't."""
    a2n, w2a = cal.by_name.get("AFR2NB"), cal.by_name.get("WB2AFR")
    if not (a2n and w2a and a2n.xaxis and w2a.yaxis):
        return None
    x, y = a2n.xaxis, w2a.yaxis
    if abs(x.lo - y.lo) < 1e-6 and abs(x.hi - y.hi) < 1e-6:
        return None
    return (f"AFR2NB's x axis is tagged {x.lo:g} to {x.hi:g} AFR but its input is WB2AFR's output, tagged "
            f"{y.lo:g} to {y.hi:g} AFR. MP Tuner shows AFR2NB's AFRs on the wrong scale; this suite uses "
            f"WB2AFR's.")


def set_nb_switch_afr(cal: CalFile, afr: float, switch_v: float = 0.45) -> float:
    """Slide AFR2NB along x so the narrowband crosses switch_v at `afr`. One undo step.

    Points at x = 0 and x = 255 stay put as end anchors; every other point moves
    by the same number of AFRatio counts and the slopes are rewritten.
    """
    a2n, w2a, _off = _nb_tables(cal)
    now = nb_switch_afr(cal, switch_v)
    if now is None:
        raise ValueError(f"the narrowband curve never crosses {switch_v} V")
    per = (w2a.yaxis.hi - w2a.yaxis.lo) / 255
    shift = round((afr - now) / per)
    if not shift:
        return now
    pts = curves.points(a2n)
    xs = [x if x in (0, 255) else x + shift for x, _ in pts]
    if any(not 0 <= x <= 255 for x in xs) or any(b <= a for a, b in zip(xs, xs[1:])):
        raise ValueError(f"cannot move the switch point to {afr:g} AFR: AFR2NB's points would cross")
    conv = curves.convention(a2n)
    with cal.edit(f"AFR2NB switch point {afr:g} AFR"):
        for i, x in enumerate(xs):
            cal.set_raw(a2n, 1 + i * 4, x)
        new = curves.points(a2n)
        for i in range(len(new) - 1):
            s = curves.slope(new[i], new[i + 1], *conv)
            cal.set_raw(a2n, 1 + i * 4 + 2, s >> 8)
            cal.set_raw(a2n, 1 + i * 4 + 3, s & 0xFF)
    return nb_switch_afr(cal, switch_v)
