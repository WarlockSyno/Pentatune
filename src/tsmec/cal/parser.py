"""Read and write T-SMEC calibration files without losing a byte.

`CalFile.load()` keeps every line as written. Edits replace single number
tokens in place, so an unedited file saves back byte for byte and an edited
one differs only in the numbers that changed (MPTune keeps working).

Where MPTune tag corrections are recorded
-----------------------------------------
A `;mp` tag can say the wrong thing about a table's display scale; the firmware ASM is the
truth. Each such correction is one row in `SCALE_FIXES` / `RANGE_FIXES` below, with its reason
string (the reason is shown to the user in the table's description). The bytes and the tags in
the file are never changed - only how `Axis` displays them.

A correction is a fact about one firmware, not about a table name, so rows are *per platform*:
the rows in this module are the T-SMEC v19 set (every one traced in T-SMEC_v19.asm) and apply
only to a calibration whose `;mpassmfile` resolves to a platform whose
`Platform.scale_fixes` points here (`tsmec.platform`: today `tsmec-v19`). A calibration for any
other firmware, or one that declares none, gets *no* corrections - its tags' display scales pass
through untouched until rows traced against *its* ASM exist. To correct a table on another
platform, add rows to that platform's own fix set, never to these lists: a v19 row applied to a
same-named table on a different ECU shows a real number wrongly.
"""
from __future__ import annotations

import copy
import re
from contextlib import contextmanager
from pathlib import Path

from ..fsutil import atomic_write
from ..platform import ASSMFILE_TAG, NO_SCALE_FIXES, Platform, UnknownPlatformError, platform_for_header
from .model import Axis, Datum, Kind, Table

LABEL_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:")
TAG_RE = re.compile(r"^\s*;(mp[a-z0-9]+)[ \t]*(.*)$")
DATA_RE = re.compile(r"^\s*\.(byte|word)\s+([^;]*)")
NUM_RE = re.compile(r"0x[0-9A-Fa-f]+|\$[0-9A-Fa-f]+|\d+")

# MPTune table type -> how we decode it. Anything missing stays RAW.
KIND_BY_TYPE = {
    3: Kind.SCALAR, 19: Kind.SCALAR,
    4: Kind.WORD,
    5: Kind.BITFIELD,
    6: Kind.CHOICE, 8: Kind.CHOICE,
    0: Kind.CURVE, 2: Kind.CURVE, 12: Kind.CURVE,
    1: Kind.WCURVE, 10: Kind.WCURVE,
    9: Kind.ARRAY,
}


def _axis(text: str | None) -> Axis | None:
    if not text:
        return None
    parts = text.split()
    if len(parts) < 4:
        return None
    try:
        return Axis(parts[0].replace("_", " "), float(parts[1]), float(parts[2]), " ".join(parts[3:]))
    except ValueError:
        return None


SIGNED_TYPES = {2, 12, 13, 14, 19}

# Tags that give the wrong display scale, checked against the firmware. (cname, axis, tagged hi, real hi, why)
# THE T-SMEC v19 SET: applied only through `tsmec-v19`'s `Platform.scale_fixes` (see the module docstring),
# never by table name alone. Rows for another firmware belong in that platform's own set.
SCALE_FIXES = [
    ("IDLDEF", "y", 8160.0, 2040.0,
     "Shown at 8 rpm per count. The .mpt tags it 0-8160 (32 rpm per count), but the firmware uses this byte "
     "where it would use AISPN's output (8 rpm per count): stock 125 = 1000 rpm, not 4000."),
]
_RPM_WORD = ("Shown at 8 counts per rpm, the scale of EngineRpm the firmware compares it with. "
             "The .mpt tags it 0-255 with no unit.")
_MPH_WORD = ("Shown at 64 counts per mph, the scale of VehicleSpeed the firmware compares it with. "
             "The .mpt tags it 0-255 with no unit.")
# (table, axis, tagged hi, real hi, why[, unit, name]): checked against the firmware in T-SMEC_v19.asm
SCALE_FIXES += [(n, "y", 255.0, 8191.875, _RPM_WORD, "rpm", "RPM")
                for n in ("ACLRPM", "ACCRPM", "MPRPML", "MPRPMH", "RPMDLT", "PNDLT")]
SCALE_FIXES += [(n, "y", 255.0, 1023.984375, _MPH_WORD, "mph", "Speed") for n in ("ACESPD", "LOSPCO")]
SCALE_FIXES += [(n, "y", 8160.0, 8191.875, "Shown at 8 counts per rpm (EngineRpm); the .mpt tag is 0.4% off.")
                for n in ("BRPMLO", "BRPMHI")]
SCALE_FIXES += [(n, "x", 512.0, 510.0, "Delta rpm is shifted right 4 and clamped to 255: 2 rpm per count.")
                for n in ("SPKADD", "SPKRET", "IDLADD")]
SCALE_FIXES += [(n, "y", 8192.0, 8160.0, "Compared with the rpm delta's high byte: 32 rpm per count.")
                for n in ("DFRPMH", "DFRPML")]
SCALE_FIXES += [(n, "y", 2048.0, 2040.0, "8 rpm per count (the byte becomes EngineRpm's high byte, shifted right 2).")
                for n in ("AISPN", "AISCLD")]
SCALE_FIXES += [("T2WGKNRD", "y", 127.0, 127.5, "0.5 degree per count, like the other retard values."),
                ("T2PRTMAX", "y", 127.0, 127.5, "0.5% per count (stock 200 = 100%).")]
SCALE_FIXES += [(n, "y", 255.0, 8191.875, _RPM_WORD, "rpm", "RPM") for n in ("PNDLTP", "MPRMPD")]

_DELTA = ("A pressure difference (compared with baro minus MAP, or added to a MAP value), so 0 means no "
          "difference: the .mpt shows it with the absolute -14.7 psi offset.")
# Whole-range fixes, when the low end is wrong too: (table, axis, tagged (lo, hi), real (lo, hi), unit, name, why)
# The T-SMEC v19 set, like SCALE_FIXES above.
RANGE_FIXES = [
    ("RPMDEF", "y", (0.0, 8160.0), (0.0, 255.0), "steps", "AIS steps",
     "Idle air motor steps added to CALPOS (stock 160 steps), not rpm."),
    ("CLDPOS", "y", (0.0, 2048.0), (0.0, 255.0), "steps", "AIS open",
     "Idle air motor steps added to CALPOS, one step per count; the .mpt tag reads 8 times too high."),
    ("TIMED2", "y", (0.0, 720.0), (0.0, 2040.0), "rpm", "Idle rpm offset",
     "Added to AISPN's target idle, 8 rpm per count; the time is the x axis."),
    ("TIMED2", "x", (0.0, 255.0), (0.0, 720.0), "sec", "Run time",
     "Key-on / running time, about 2.8 s per count (once every 256 main loops)."),
    ("FANBAT", "y", (-200.0, 260.0), (0.0, 5.0), "Volts", "Sensor volts",
     "Compared with the raw sensor voltage (AmbientAirTempVolts), not a temperature."),
    ("MPDAGL", "y", (-14.7, 29.4), (0.0, 5.0), "Volts", "MAP sensor volts",
     "Compared with the raw MAP sensor voltage (a sensor check), not a pressure."),
    ("MPDAGH", "y", (-14.7, 29.4), (0.0, 5.0), "Volts", "MAP sensor volts",
     "Compared with the raw MAP sensor voltage (a sensor check), not a pressure."),
    ("BOOSTP", "y", (0.0, 29.4), (-14.7, 29.4), "psi", "MAP",
     "Compared with MAP directly, so it's on the 3-bar MAP scale with the -14.7 psi offset. 255 = never."),
    ("INCSRT", "y", (0.0, 127.5), (0.0, 255.0), "mask", "Loop mask",
     "A bit mask on the main-loop counter: retard drops 0.5 degree every (value + 1) loops of about 11 ms. "
     "Use 1, 3, 7, 15, 31 ..."),
] + [(n, "y", (-14.7, 29.4), (0.0, 44.1), "psi", "MAP difference", _DELTA)
     for n in ("PURMAP", "PURHYS", "ERRMAP", "MPLMOF")]


def _platform_of(header: dict[str, str]) -> Platform | None:
    """The platform a calibration's `;mpassmfile` resolves to, or None when it names none or one
    this suite has no profile for. None is a normal answer here, not an error: the file still
    opens and edits, it just gets no firmware-specific corrections (`_fixes_of`)."""
    try:
        return platform_for_header(header)
    except UnknownPlatformError:
        return None


def _fixes_of(platform: Platform | None) -> tuple[list, list]:
    """(SCALE_FIXES, RANGE_FIXES) rows that apply to `platform`; none at all for an unknown one."""
    fixes = platform.scale_fixes if platform is not None else NO_SCALE_FIXES
    scale, ranges = fixes.entries()
    return list(scale), list(ranges)


class CalFile:
    def __init__(self, path: Path, lines: list[str], newline: str, header: dict[str, str], tables: list[Table]):
        self.path = path
        self.lines = lines
        self.newline = newline
        self.header = header
        self.header_lines: dict[str, int] = {}
        self.tables = tables
        self.by_name = {t.cname: t for t in tables}
        # undo history: each step is a list of (cname, index, old, new)
        self.undo_stack: list[tuple[str, list[tuple[str, int, int, int]]]] = []
        self.redo_stack: list[tuple[str, list[tuple[str, int, int, int]]]] = []
        self._group: list | None = None
        self._group_label = ""
        self.locks: dict[str, set[int]] = {}   # locked cells, see cal/locks.py

    # ---------- loading ----------
    @classmethod
    def load(cls, path: str | Path) -> "CalFile":
        path = Path(path)
        raw = path.read_bytes().decode("latin-1")
        newline = "\r\n" if "\r\n" in raw else "\n"
        lines = raw.split(newline)
        header: dict[str, str] = {}
        header_lines: dict[str, int] = {}
        tables: list[Table] = []
        cur: Table | None = None
        pending_label: str | None = None

        for i, line in enumerate(lines):
            m = LABEL_RE.match(line)
            if m:
                pending_label = m.group(1)
                cur = None
                continue
            t = TAG_RE.match(line)
            if t:
                key, val = t.group(1), t.group(2).strip()
                if pending_label and key == "mpgrp":
                    cur = Table(label=pending_label, cname=pending_label, lname=pending_label, group=val,
                                tbltype=-1, subtype="", xaxis=None, yaxis=None, desc="")
                    tables.append(cur)
                    pending_label = None
                elif cur is not None:
                    cur.tags.setdefault(key, val)
                    cur.tag_lines.setdefault(key, i)
                    if key in ("mpmodelyr", "mpengtran"):  # repeated tags: keep them all
                        cur.tags.setdefault(key + "_list", "")
                        cur.tags[key + "_list"] += val + "\n"
                elif not tables:
                    header.setdefault(key, val)
                    header_lines.setdefault(key, i)
                continue
            d = DATA_RE.match(line)
            if d and cur is not None:
                size = 1 if d.group(1) == "byte" else 2
                start = d.start(2)
                comment = line[d.end():].lstrip(";").strip() if ";" in line[d.end():] else ""
                for n in NUM_RE.finditer(d.group(2)):
                    tok = n.group(0)
                    if tok.startswith("$"):
                        continue  # not used in cal data today; leave untouched
                    cur.data.append(Datum(i, start + n.start(), tok, size, comment))

        if not tables:
            raise ValueError(f"{path.name} isn't a calibration: it has no ';mp' tagged tables. A tune is an MPTune "
                             ".mpt/.tpl text file; to read a ROM image use File > Open BIN.")
        # Header tags precede every table, so `header` is complete here. The platform decides which
        # display corrections apply (none for an unknown one), see the module docstring.
        scale_fixes, range_fixes = _fixes_of(_platform_of(header))
        for t in tables:
            cls._finish(t, scale_fixes, range_fixes)
        cal = cls(path, lines, newline, header, tables)
        cal.header_lines = header_lines
        return cal

    @staticmethod
    def _finish(t: Table, scale_fixes, range_fixes) -> None:
        """Derive a table's decoded fields from its tags, then apply the given platform's display
        corrections. The rows are arguments, not module globals, so no caller can apply a set that
        did not come from the calibration's own platform (`CalFile.platform`)."""
        g = t.tags.get
        t.cname = g("mptblcname", t.label.split("_")[0])
        t.lname = g("mptbllname", t.label)
        t.tbltype = int(g("mptbltype", "-1"))
        t.subtype = g("mpsubtype", "")
        t.xaxis = _axis(g("mpxaxis"))
        t.yaxis = _axis(g("mpyaxis"))
        t.desc = g("mptbldesc", "").replace("_", " ")
        t.choices = g("mpchoices", "").split()
        t.mapaxis = g("mpmapaxis")
        t.kind = KIND_BY_TYPE.get(t.tbltype, Kind.RAW)
        # Signed y is set by the table type, as MPTune does (cTblStructure); SECRMP's x is signed too.
        if t.yaxis and t.tbltype in SIGNED_TYPES:
            t.yaxis.signed = True
        for cname, which, tagged, real, why, *named in scale_fixes:
            ax = t.yaxis if which == "y" else t.xaxis
            if t.cname == cname and ax and ax.hi == tagged:
                ax.hi = real
                if named:
                    ax.unit, ax.name = named
                t.desc = (why + " " + t.desc).strip()
        for cname, which, tagged, real, unit, name, why in range_fixes:
            ax = t.yaxis if which == "y" else t.xaxis
            if t.cname == cname and ax and (ax.lo, ax.hi) == tagged:
                (ax.lo, ax.hi), ax.unit, ax.name = real, unit, name
                t.desc = (why + " " + t.desc).strip()
        if t.cname == "SECRMP":
            for ax in (t.xaxis, t.yaxis):
                if ax:
                    ax.signed = True
        # sanity: fall back to RAW if the data doesn't fit the decoder
        if t.kind in (Kind.SCALAR, Kind.BITFIELD, Kind.CHOICE) and not (t.data and t.data[0].size == 1):
            t.kind = Kind.RAW
        if t.kind == Kind.WORD and not (t.data and t.data[0].size == 2):
            t.kind = Kind.RAW
        if t.kind == Kind.WCURVE and not (len(t.data) >= 4 and t.data[-1].value == 0xFF
                                          and [d.size for d in t.data[:3]] == [1, 2, 2]):
            t.kind = Kind.RAW

    # ---------- values ----------
    @property
    def platform(self) -> Platform | None:
        """The platform this calibration's `;mpassmfile` resolves to (None: undeclared or unknown).
        Derived from the header each time, so an edit or undo of that tag can never leave it stale."""
        return _platform_of(self.header)

    @property
    def map_bar(self) -> float:
        return float(self.header.get("mpbar", "2.0"))

    def raw(self, cname: str, index: int = 0) -> int:
        return self.by_name[cname].data[index].value

    def value(self, cname: str) -> float:
        """Engineering value of a single-byte table, on its y axis."""
        t = self.by_name[cname]
        return t.yaxis.to_eng(t.data[0].value) if t.yaxis else float(t.data[0].value)

    def _snapshot_state(self):
        """Capture mutable calibration state for an atomic edit."""
        return (
            list(self.lines),
            dict(self.header),
            dict(self.header_lines),
            list(self.tables),
            [(t, copy.deepcopy(t.__dict__)) for t in self.tables],
            copy.deepcopy(self.undo_stack),
            copy.deepcopy(self.redo_stack),
            copy.deepcopy(self._group),
            self._group_label,
            copy.deepcopy(self.locks),
        )

    def _restore_state(self, snapshot) -> None:
        (lines, header, header_lines, tables, table_states,
         undo_stack, redo_stack, group, group_label, locks) = snapshot
        self.lines[:] = lines
        self.header.clear()
        self.header.update(header)
        self.header_lines.clear()
        self.header_lines.update(header_lines)
        self.tables[:] = tables
        for table, state in table_states:
            table.__dict__.clear()
            table.__dict__.update(copy.deepcopy(state))
        self.by_name.clear()
        self.by_name.update({t.cname: t for t in self.tables})
        self.undo_stack[:] = undo_stack
        self.redo_stack[:] = redo_stack
        self._group = group
        self._group_label = group_label
        self.locks.clear()
        self.locks.update(locks)

    @contextmanager
    def edit(self, label: str):
        """Group several set_raw calls into one undo step."""
        if self._group is not None:  # nested: join the outer step
            yield
            return
        self._group, self._group_label = [], label
        try:
            yield
        finally:
            group, self._group = self._group, None
            if group:
                self.undo_stack.append((label, group))
                self.redo_stack.clear()

    @contextmanager
    def transaction(self, label: str):
        """Run one grouped edit atomically, restoring all state on failure."""
        snapshot = self._snapshot_state()
        try:
            with self.edit(label):
                yield
        except BaseException:
            self._restore_state(snapshot)
            raise

    def set_raw(self, t: Table, index: int, value: int) -> None:
        d = t.data[index]
        limit = 0xFF if d.size == 1 else 0xFFFF
        if not 0 <= value <= limit:
            raise ValueError(f"{t.cname}[{index}] = {value} does not fit in {d.size} byte(s)")
        old = d.value
        if old == value:
            return
        if self._group is not None:
            self._group.append((t.cname, index, old, value))
        else:
            self.undo_stack.append((t.cname, [(t.cname, index, old, value)]))
            self.redo_stack.clear()
        self._write(d, value)

    def set_line(self, i: int, text: str) -> None:
        """Replace a whole non-data line (a tag or comment), undoably."""
        old = self.lines[i]
        if old == text:
            return
        entry = ("#line", i, old, text)
        if self._group is not None:
            self._group.append(entry)
        else:
            self.undo_stack.append(("edit line", [entry]))
            self.redo_stack.clear()
        self.lines[i] = text
        self._reread_tags(i)

    def replace_lines(self, start: int, count: int, new: list[str]) -> None:
        """Replace `count` lines at `start` with `new` (any length), undoably.

        Only for comment blocks such as the revision notes: every later line
        number (data, tags) moves with the change.
        """
        old = self.lines[start:start + count]
        if old == new:
            return
        entry = ("#block", start, old, list(new))
        if self._group is not None:
            self._group.append(entry)
        else:
            self.undo_stack.append(("edit notes", [entry]))
            self.redo_stack.clear()
        self._splice(start, old, new)

    def _splice(self, start: int, old: list[str], new: list[str]) -> None:
        self.lines[start:start + len(old)] = new
        delta, end = len(new) - len(old), start + len(old)
        if not delta:
            return
        for d in self._all_data():
            if d.line >= end:
                d.line += delta
        for lines in [self.header_lines] + [t.tag_lines for t in self.tables]:
            for k, li in lines.items():
                if li >= end:
                    lines[k] = li + delta

    def set_tag(self, t: Table | None, key: str, value: str) -> None:
        """Rewrite one `;mpkey value` tag in place, keeping its indentation."""
        i = (t.tag_lines if t else self.header_lines)[key]
        line = self.lines[i]
        head = line[:line.index(";mp")] + ";" + key + " "
        self.set_line(i, head + value)

    def _reread_tags(self, i: int) -> None:
        m = TAG_RE.match(self.lines[i])
        if not m:
            return
        key, val = m.group(1), m.group(2).strip()
        for k, li in self.header_lines.items():
            if li == i:
                self.header[k] = val
                if k == ASSMFILE_TAG:   # a different platform means a different set of corrections
                    self._refinish_all()
                return
        for t in self.tables:
            if t.tag_lines.get(key) == i:
                t.tags[key] = val
                self._refinish(t, *_fixes_of(self.platform))
                return

    def _refinish(self, t: Table, scale_fixes, range_fixes) -> None:
        kind = t.kind
        self._finish(t, scale_fixes, range_fixes)
        t.kind = kind  # an axis change never changes the layout

    def _refinish_all(self) -> None:
        rows = _fixes_of(self.platform)
        for t in self.tables:
            self._refinish(t, *rows)

    def _apply(self, entry, forward: bool) -> str:
        name, i, old, new = entry
        val = new if forward else old
        if name == "#block":
            self._splice(i, old if forward else new, val)
            return ""
        if name == "#line":
            self.lines[i] = val
            self._reread_tags(i)
            for t in self.tables:
                if i in t.tag_lines.values():
                    return t.cname
            return ""
        self._write(self.by_name[name].data[i], val)
        return name

    def undo(self) -> list[str] | None:
        """Undo the last step. Returns the table names it touched."""
        if not self.undo_stack:
            return None
        step = self.undo_stack.pop()
        names = {self._apply(e, False) for e in reversed(step[1])}
        self.redo_stack.append(step)
        return sorted(n for n in names if n)

    def redo(self) -> list[str] | None:
        if not self.redo_stack:
            return None
        step = self.redo_stack.pop()
        names = {self._apply(e, True) for e in step[1]}
        self.undo_stack.append(step)
        return sorted(n for n in names if n)

    def _write(self, d: Datum, value: int) -> None:
        width = len(d.text) - 2 if d.text.lower().startswith("0x") else 2 * d.size
        new = f"0x{value:0{width}X}"
        line = self.lines[d.line]
        self.lines[d.line] = line[:d.col] + new + line[d.col + len(d.text):]
        delta = len(new) - len(d.text)
        d.text = new
        if delta:  # shift later tokens on the same line
            for other in self._all_data():
                if other.line == d.line and other.col > d.col:
                    other.col += delta

    def _all_data(self):
        for t in self.tables:
            yield from t.data

    def save(self, path: str | Path | None = None) -> None:
        atomic_write(path or self.path, self.newline.join(self.lines).encode("latin-1"))

    def text(self) -> str:
        return self.newline.join(self.lines)
