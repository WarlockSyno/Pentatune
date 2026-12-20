"""A small, valid MPTune style calibration (.mpt) built in code, for tests that must run anywhere.

Everything here is invented. Nothing is copied or derived from the private tune, template, firmware
or BIN (tests/fixtures/ is git-ignored and never published; see NOTICE). Only the *grammar* is
mirrored, as `src/tsmec/cal/parser.py` reads it:

    label:                      <- an assembler label
        ;mpgrp \\Group\\Sub       <- the tag that makes the label a table
        ;mptblcname NAME        <- short name; other ;mp tags follow (type, axes, choices, ...)
        .byte 0x10 ; comment    <- the data, one or more numbers per line

Table names are the ones the safety rules, conversions and CLI look up by name; the numbers are made
up so that the default tune trips a few rules on purpose (see DEFAULT_FAULTS) and a few stay quiet.
Hand-computed expectations in the tests are written from these values, not from the library output.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

CRLF, LF = "\r\n", "\n"

# Header tags (before the first table) of the default synthetic tune: a 2-bar MAP sensor, 55 lb/hr
# injectors. `mpfuelparms` is separate fuel-model metadata: [0] unused, [1] intake C,
# [2] fuel pressure psi, [3] injector bar, [4] specific gravity, [5] displacement.
# Injector conversion updates the dedicated `mpinjsize` tag, not the fuel pressure field.
HEADER = {"mpbar": "2.0", "mpinjsize": "55.0", "mpfuelparms": "1,25,55,3,0.74,2500"}


def _afr_list(values: list[float]) -> dict[str, str]:
    """Split 61 target AFRs over the two header lines (31 + 30), as `cal.fuel.targets` reads them."""
    assert len(values) == 61
    fmt = lambda part: ",".join(f"{v:g}" for v in part)  # noqa: E731
    return {"1": fmt(values[:31]), "2": fmt(values[31:])}


def _fuel_targets() -> dict[str, str]:
    out = {}
    for which, vals in (("none", [14.7] * 61), ("part", [14.7] * 20 + [13.0] * 41), ("full", [11.5] * 61)):
        for half, text in _afr_list(vals).items():
            out[f"mpfuel{which}{half}"] = text
    return out


HEADER.update(_fuel_targets())
# The default tune declares no `;mpassmfile`, so it resolves to no platform and gets none of the
# firmware-specific display corrections (cal/parser.py, ticket 02). A test about those corrections
# passes this header, which is what a real T-SMEC v19 tune carries.
V19_HEADER = {**HEADER, "mpassmfile": "T-SMEC_v19.asm"}
REVISION_NOTES = ["Synthetic calibration for the test suite.", "Invented numbers; not a real tune."]


def slope16(p1: tuple[int, int], p2: tuple[int, int], signed: bool = False, trunc: bool = False) -> int:
    """16-bit slope between two curve points, (dy * 256 / dx) rounded half up (or truncated toward zero), with
    y read as a signed byte when `signed`; written out independently of tsmec.cal.curves so a test that
    compares the two is not circular."""
    s8 = (lambda v: v - 256 if v > 127 else v) if signed else (lambda v: v)
    dx = p2[0] - p1[0]
    exact = (s8(p2[1]) - s8(p1[1])) * 256 / dx if dx else 0
    return (int(exact) if trunc else math.floor(exact + 0.5)) & 0xFFFF


@dataclass
class T:
    """One tagged table. `data` is a list of (size, value) numbers, one per .byte/.word line."""
    cname: str
    tbltype: int
    data: list[tuple[int, int]]
    lname: str = ""
    group: str = "\\Synthetic\\Tables"
    xaxis: str = ""
    yaxis: str = ""
    desc: str = ""
    choices: str = ""
    extra: dict[str, str | list[str]] = field(default_factory=dict)

    def render(self, nl: str) -> list[str]:
        out = [f"{self.cname}_{(self.lname or self.cname).replace(' ', '_')}:",
               f"\t;mpgrp {self.group}",
               f"\t;mptblcname {self.cname}",
               f"\t;mptbllname {(self.lname or self.cname).replace(' ', '_')}",
               f"\t;mptbltype {self.tbltype}"]
        if self.xaxis:
            out.append(f"\t;mpxaxis {self.xaxis}")
        if self.yaxis:
            out.append(f"\t;mpyaxis {self.yaxis}")
        if self.desc:
            out.append(f"\t;mptbldesc {self.desc.replace(' ', '_')}")
        if self.choices:
            out.append(f"\t;mpchoices {self.choices}")
        for k, v in self.extra.items():
            out += [f"\t;{k} {item}" for item in ([v] if isinstance(v, str) else v)]
        for i, (size, v) in enumerate(self.data):
            width = 2 * size
            out.append(f"\t{'.byte' if size == 1 else '.word'} 0x{v:0{width}X}\t; item {i}")
        return out


def byte_curve(cname: str, pts: list[tuple[int, int]], *, signed: bool = False, trunc: bool = False, **kw) -> T:
    """A type 0 curve: count, then per point x, y and (except the last) a 16-bit slope as two bytes.
    `signed` / `trunc` write the slopes the way other tools did (signed y, truncated), see cal/curves.py."""
    data = [(1, len(pts))]
    for i, (x, y) in enumerate(pts):
        data += [(1, x), (1, y)]
        if i < len(pts) - 1:
            s = slope16(pts[i], pts[i + 1], signed, trunc)
            data += [(1, s >> 8), (1, s & 0xFF)]
    return T(cname, 0, data, **kw)


def word_curve(cname: str, pts: list[tuple[int, int]], last_slope: int = 0, **kw) -> T:
    """A type 1 curve: per point an x byte, a y word and a slope word; ends with x = 0xFF."""
    data = []
    for i, (x, y) in enumerate(pts):
        s = slope16(pts[i], pts[i + 1]) if i < len(pts) - 1 else last_slope
        data += [(1, x), (2, y), (2, s)]
    return T(cname, 1, data + [(1, 0xFF)], **kw)


def scalar(cname: str, raw: int, yaxis: str, **kw) -> T:
    return T(cname, 3, [(1, raw)], yaxis=yaxis, **kw)


# --- the default tune -----------------------------------------------------------------------
# Engineering values are in the comments; axes are linear lo..hi over raw 0..255.
def default_tables() -> list[T]:
    return [
        # 1D byte curve with slopes: boost target by rpm, 0.1 psi per count, 32 rpm per count
        byte_curve("WSGRPM", [(20, 60), (60, 120), (100, 180), (140, 170)], lname="Wastegate by rpm",
                   xaxis="RPM 0 8160 rpm", yaxis="Boost 0 25.5 psi", desc="Boost target against rpm",
                   extra={"mpmapaxis": "y"}),
        # scalars
        scalar("LOWBST", 100, "Boost 0 25.5 psi", lname="Low boost target", extra={"mpmapaxis": "y"}),   # 10.0 psi
        scalar("MPSHFT", 137, "Overboost 0 25.5 psi", lname="Overboost fuel cut"),                        # 13.7 psi, below the 18.0 target
        scalar("FANTMP1", 150, "Temp -40 215 F", lname="Fan on fast"),                                    # 110 F
        scalar("FANTMP2", 155, "Temp -40 215 F", lname="Fan off fast"),                                   # 115 F: not below on
        scalar("FANTMP3", 160, "Temp -40 215 F", lname="Fan on slow"),                                    # 120 F
        scalar("FANTMP4", 145, "Temp -40 215 F", lname="Fan off slow"),                                   # 105 F
        scalar("STGROF", 100, "RPM 0 8160 rpm", lname="Launch cut"),                                      # 3200 rpm
        scalar("STGRON", 90, "RPM 0 8160 rpm", lname="Launch resume"),                                    # 2880 rpm
        scalar("BAUDLO", 0x22, "Code 0 255 code", lname="Logger baud low"),
        scalar("BAUDHI", 0x01, "Code 0 255 code", lname="Logger baud high"),
        scalar("LNPAFR", 63, "AFR 10 20.2 AFR", lname="Lean protect limit"),                              # 12.5:1
        # the SCALE_FIXES case: tagged 0-8160 (32 rpm per count) but corrected to 0-2040 (8 per count)
        scalar("IDLDEF", 125, "Idle_rpm 0 8160 rpm", lname="Idle default"),
        # bit fields and a choice
        T("OPTN1", 5, [(1, 0b0000_0101)], lname="Options one",
          choices="Rotational_Idle_Enable Peak_Recorder_Enable Spare_2 Spare_3 Spare_4 Spare_5 Spare_6 Spare_7"),
        T("CONFIG", 5, [(1, 0b0000_0000)], lname="Configuration",
          choices="Spare_0 EGR_Installed Spare_2 Spare_3 Spare_4 Spare_5 Spare_6 Spare_7"),
        T("SPKFRC", 6, [(1, 1)], lname="Spark force", choices="Off 00 On 01 Auto 02"),
        T("MAPMULT", 6, [(1, 0)], lname="MAP multiplier", choices="2.0_Bar 00 3.0_Bar 01",
          extra={"mpmapaxis": "b"}),
        # a 2D grid stored as a plain byte array, per MAP count (a "y" MAP-valued table)
        T("MAPGRD", 9, [(1, v) for v in (20, 30, 40, 50, 60, 70)], lname="MAP grid",
          xaxis="Cell 0 5 cell", yaxis="Pressure 0 29.4 psi", extra={"mpmapaxis": "y"}),
        # adaptive thresholds the tuning mode rewrites
        scalar("MAPLIM", 120, "MAP 0 29.4 psi", lname="No cell update above", extra={"mpmapaxis": "y"}),
        scalar("ARMPIC", 30, "MAP 0 29.4 psi", lname="Adaptive retard min MAP", extra={"mpmapaxis": "y"}),
        scalar("MPROOF", 12, "Delta 0 25.5 psi", lname="Wastegate adaptive up gate"),
        scalar("MPDEL1", 10, "Delta 0 25.5 psi", lname="Wastegate adaptive down gate"),
        # model code: year in the high byte, engine and transmission in the low byte
        T("MDLCDE", 4, [(2, 0x0501)], lname="Model code", extra={
            "mpmodelyr": ["04 2004_Synth", "05 2005_Synth"], "mpengtran": ["01 3.0_Synth_Auto", "02 3.0_Synth_Manual"]}),
        # fuel: word curve in MAP counts, scaled by injector size
        word_curve("MAPIDL", [(10, 200), (50, 350), (90, 500)], last_slope=0x0200, lname="Fuel closed throttle",
                   xaxis="MAP 0 29.4 psi", yaxis="Pulsewidth 0 65.535 ms",
                   extra={"mpmapaxis": "x", "mpinjscale": "word"}),
        word_curve("MAPTBL", [(20, 400), (60, 700), (100, 1000)], last_slope=0x0300, lname="Fuel by MAP",
                   xaxis="MAP 0 29.4 psi", yaxis="Pulsewidth 0 65.535 ms",
                   extra={"mpmapaxis": "x", "mpinjscale": "word"}),
        word_curve("WOTTBL", [(40, 500), (80, 800), (120, 1200)], last_slope=0x0400, lname="Fuel at WOT",
                   xaxis="MAP 0 29.4 psi", yaxis="Pulsewidth 0 65.535 ms",
                   extra={"mpmapaxis": "x", "mpinjscale": "word"}),
        scalar("INJOFS", 50, "Offset 0 25.5 ms", lname="Injector offset", extra={"mpinjscale": "scale"}),
        scalar("INJSQ", 100, "Factor 0 255 count", lname="Injector sqrt scaled", extra={"mpinjscale": "sqrt"}),
    ]


# Rules the default tune trips, and the ones it must not (what the tests assert):
DEFAULT_FAULTS = {"overboost_below_target", "fan_hysteresis"}       # errors
DEFAULT_QUIET = {"launch_resume_below_cut", "lean_protect_sane", "logger_baud_unchanged",
                 "features_need_egr_off", "overboost_cut_disabled", "curve_slopes_consistent"}


def synth_text(newline: str = CRLF, *, header: dict[str, str] | None = None, tables: list[T] | None = None,
               raw: dict[str, int] | None = None) -> str:
    """The text of a synthetic .mpt. `raw` overrides the first number of a named table."""
    hdr = dict(HEADER if header is None else header)
    tbls = default_tables() if tables is None else tables
    for t in tbls:
        if raw and t.cname in raw:
            t.data[0] = (t.data[0][0], raw[t.cname])
    lines = ["; Synthetic calibration built by tests/synth.py. Invented numbers, not a real tune.",
             *(f";{k} {v}" for k, v in hdr.items()),
             ";mprevisionstart", *(f";{n}" for n in REVISION_NOTES), ";mprevisionend", ""]
    for t in tbls:
        lines += t.render(newline) + [""]
    return newline.join(lines)


def write_synth_mpt(path: Path, newline: str = CRLF, **kw) -> Path:
    path = Path(path)
    path.write_bytes(synth_text(newline, **kw).encode("latin-1"))
    return path
