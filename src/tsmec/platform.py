"""Platform profiles: which ECU a calibration belongs to, and what that implies.

Phase 0 of the ECU-agnostic program (`.scratch/ecu-agnostic/spec.md`, ticket 01). This
module *describes* platforms and resolves a `;mpassmfile` header tag to a description. The
profile is a mirror of facts the code already hard-codes, not a new authority, and each
lane that follows moves one consumer onto it with T-SMEC v19 behaviour and bytes unchanged —

  * ticket 02 (done) gates `SCALE_FIXES` / `RANGE_FIXES` on `Platform.scale_fixes`:
    `CalFile.load` resolves the platform from `;mpassmfile` and applies only that platform's
    fix set, none for an unknown one (they used to apply unconditionally by table name,
    which is the latent cross-platform misfire the spec measured),
  * ticket 03 (done) has replaced the `0x8000` / `0xFF50` / `0x8F00`
    constants with `Platform.memory`: the build, emu, hw and device modules read the bank
    base, the checksum fixer and the OUTMAP slot from these windows, layouts and checksum
    fixers — nothing under `src/tsmec/` spells those addresses any more (tests/test_memmap_profile.py
    enforces it at the token level),
  * ticket 04 registers rules per `Platform.rules`,
  * ticket 05 lets the CLI ask `platform_for_header(cal.header)` instead of taking `<asm>`.

Why typed profiles and not a config file: "the checksum field is 16 bits wide" should be an
int a test can compare with the code that writes it, and "this is the 32K HC11 map" should
not be a string someone typos. Every field below is a fact about a real ECU, with where it
came from, in its comment or its `note`.

Generation-neutral by requirement. Nothing in these types is 16-bit, 32K or byte-sum
specific: addresses are plain ints (a 0x8000..0x10000 ROM and a 0x10000..0xFFFFF PCM are
the same type), widths are data (`Isa.word_bits`, `ChecksumModel.accumulator_bits`,
`ChecksumField.width_bytes`), a platform holds *several* checksum models, and every
platform-specific value is reached through the registry rather than a constant. The one
exception is honest and recorded in the review below: `Platform.isa` is singular, so a
dual-CPU ECU needs either two profiles or a `parts` concept when it arrives.

Schema review against the NGC3 shape (2026-12-19, ticket 01)
-------------------------------------------------------------
Evidence: `docs/ngc3.md`, `src/tsmec/ngc3/image.py`, `src/tsmec/ngc3/checksums.py` and
`src/tsmec/ngc3/tcm_checksum.py` on branch `dev-pentatune` (read-only NGC3 import). No
NGC3 profile is registered here — spec decision 5 keeps Pentatune-side NGC work behind the
RE gate. The review asks one question per NGC3 fact: can this schema say it today?

1. Image and bus size. NGC3's PCM payload is 0xF0000 bytes of PowerPC code at CPU
   0x10000..0xFFFFF (`image.py`). Fits: `MemoryWindow` stores absolute start/end as ints,
   `Isa.address_bits=32`, `word_bits=32`, `cell_bytes=(1, 2, 4)`. No type in this module
   masks, sizes or assumes anything below 0x10000, and the review is enforced by a test
   (tests/test_platform.py) that builds exactly this shape.
2. Two CPUs in one ECU, both based at 0x10000, opposite byte orders (PCM PowerPC
   big-endian, TCM payload little-endian). Fits in part: `MemoryWindow.part` and
   `ChecksumModel.part` namespace addresses so two ranges can collide harmlessly, and
   endianness sits on `ChecksumField` per field. Does NOT fit: `Platform.isa` describes one
   CPU. When NGC3 lands it becomes either two platforms (`ngc3-pcm`, `ngc3-tcm`, each with
   its own definition source) or a `Platform.parts` mapping of part -> Isa. Deliberately
   not guessed in ticket 01: v19 is single-CPU and no consumer exists yet, and the wrong
   guess would be paid for by every later ticket.
3. More than one integrity field, of different shapes, over overlapping ranges: a
   CRC-16/BUYPASS (poly 0x8005) over the calibration, stored big-endian at 0xF8910 (C01),
   plus an 8-bit sum of every byte at 0x10000..0xFFFFF compared with the byte at 0xE0005
   and held by the adjuster at 0xE0001. Fits: `Platform.checksums` is a tuple, ranges are
   windows (with their own `excluded`), `accumulator_bits` and `compare_bits` are separate
   so "sums 16 bits, compares 8" is expressible (that is the TCM's check, and v19's own
   sum-vs-low-byte compare needed the same distinction), and `ChecksumAlgorithm.CRC` plus
   `ChecksumModel.params` carry a CRC's poly/init without a new type.
4. Fix order matters and is a fact: NGC3 recomputes the CRC first because its field is
   inside the summed range, and the adjuster last. Fits: `ChecksumModel.order`.
5. Ranges that exist in the map but not in the file: the boot block (CPU 0..0xFFFF) is not
   in the container, so any check it runs is unknown. Fits: `MemoryWindow.in_image=False`
   keeps the map honest without inventing bytes.
6. Checksum bounds depend on the OS build, not the platform: C01 and C02 CRC ranges
   differ (`checksums.py` keys them by OS hash). Does NOT fit yet: resolution here is one
   `;mpassmfile` string, which carries no OS key, so a profile can hold one default set of
   windows per checksum model. Recorded for the NGC lane: the fix is a discriminator on
   `platform_for_*` (OS cluster hash or definition-pack key), *not* widening these types.
7. Definitions that are not `;mp` tags: NGC3 has none; it enters through the
   DefinitionSource abstraction (spec Phase 2). Fits: `Platform.asm_patterns` defaults to
   empty, so a profile can be registered and selected by an id/pack while staying invisible
   to tag resolution — `platform_for_assmfile` never guesses a platform it cannot match.
   The one tag-shaped leftover is `ScaleFixSet.load`, whose tuples are the parser's
   `(SCALE_FIXES, RANGE_FIXES)` rows. Ticket 02 kept the *reference* (name, provenance, lazy
   source) and the row shapes `CalFile._finish` consumes; a definitions-based fix set brings
   its own row type when one exists, behind the same reference.
8. CPU address -> file offset is layout-dependent even today: a 32K T-SMEC BIN starts at
   0x8000 in the ECU and at file offset 0, a 64K dump at offset 0x8000 (`cal/binimage.py`).
   Ticket 03's decision: an `ImageLayout` per image format, carried on the platform
   (`Platform.image_layouts`). `base` is the CPU address that file offset 0 holds, so a
   byte at CPU address `a` sits at file offset `a - layout.base`, and `size` records the
   file length the layout describes, so a loader can pick one from the file it was handed
   (`layout_for_size`, which reproduces `cal/binimage.py`'s historic 32K-or-64K rule). A
   layout describes the *file*, not the windows: a 64K dump and a 32K BIN carry the same
   v19 windows through different bases, and a container whose offset 0 is neither (a
   headered definition pack) is one more `ImageLayout`, not a new type.

Verdict: nothing in the schema excludes a 32-bit PowerPC image. Two real gaps (per-part
ISA, per-OS-build bounds) are recorded above rather than papered over with speculative
fields, and both are additive: no existing field changes meaning.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Mapping, Sequence

# The parser's correction rows, in the tuple shapes `CalFile._finish` consumes (SCALE_FIXES /
# RANGE_FIXES in cal/parser.py). Deliberately not re-typed here: the parser owns the shape, and
# this module only points.
FixRows = Sequence[object]

# The `;mp` header tag that names the firmware source the calibration was written against.
# CalFile.load() already captures it: `cal.header["mpassmfile"]` (cal/parser.py).
ASSMFILE_TAG = "mpassmfile"


class Endianness(str, Enum):
    """Byte order of one thing. Per field, not per suite: one ECU can hold both
    (NGC3's PCM is big-endian PowerPC, its TCM payload reads little-endian)."""

    BIG = "big"
    LITTLE = "little"


class IsaFamily(str, Enum):
    """CPU families the suite expects to speak to. The member list is the whole cost of
    a new family here — one member plus an `Isa` value in its profile — and nothing in the
    family implies a data width, that is `Isa.word_bits`."""

    M68HC11 = "m68hc11"    # T-SMEC '88-'89, T-SBEC '90-'91, T3/T3 II (spec Phase 1)
    M68HC16 = "m68hc16"    # SBECIII (CPU16); reference-only today (spec: tools/asm16.py)
    POWERPC = "powerpc"    # NGC3/NGC4 MPC565; gated behind the RE campaign (decision 5)


class MemoryUsage(str, Enum):
    """What lives in a window. Kept coarse: it answers "can a tune byte go here", the
    detailed role belongs to the window's own `name`."""

    ROM = "rom"
    FLASH = "flash"
    EEPROM = "eeprom"
    RAM = "ram"
    IO = "io"


class DefinitionSource(str, Enum):
    """Where this platform's table layout comes from.

    Why: `;mpassmfile` resolution only exists for tag-based definitions. NGC3 has no `;mp`
    tags and arrives through a definition pack (spec Phase 2), so the source has to be part
    of the profile for one ECU family to be reachable without a tag at all."""

    MPTAGS = "mptags"           # MPTune `;mp...` tags in a .mpt/.tpl (T-SMEC, SBEC, ...)
    DEFINITION_PACK = "pack"    # versioned, hash-pinned pack built from public sources


class ChecksumAlgorithm(str, Enum):
    """How the ECU computes one integrity value.

    Only the first has an implementation in this suite today (`build/checksum.py`). The
    others are members because a schema that could not name them would quietly exclude the
    platforms that use them; naming one here claims no code exists for it."""

    ADDITIVE_BYTE_SUM = "additive_byte_sum"   # v19 `CaculateChecksum` (fault 53); NGC3's ROM byte sum is the same shape over a wider range
    CRC = "crc"                                # NGC3 PCM calibration CRC is CRC-16/BUYPASS (poly 0x8005); params carry poly/init/xorout
    FL_SUM = "fl_sum"                          # CPU16/SBECIII FlSum (spec: known from DDex89, not implemented here)


@dataclass(frozen=True)
class Isa:
    """The CPU facts a platform needs downstream. Widths are data so a 16-bit part and a
    32-bit part are described by the same type."""

    family: IsaFamily        # why: selects assembler dialect, address arithmetic and (ticket 04) which rules can compile
    word_bits: int           # why: natural data width; 16 (HC11) or 32 (MPC565) — never a hard-coded "two bytes"
    address_bits: int        # why: address span decides whether an int address needs masking at all
    endianness: Endianness   # why: `.word` and multi-byte cells are read in this order
    cell_bytes: tuple[int, ...] = (1, 2)   # why: the element widths tables may use. v19 is (1, 2) from `.byte`/`.word`; a 32-bit part adds 4

    @property
    def sign_bit(self) -> int:
        """The native word's top bit. The HC11's N/V flag arithmetic, its `$8000`-dividend
        IDIV rule and the assembler's 16-bit sign extension all mean this fact — the top
        bit of `word_bits` — not a 0x8000 constant (ticket 03)."""
        return 1 << (self.word_bits - 1)


@dataclass(frozen=True)
class MemoryWindow:
    """One contiguous range of one address space on one platform.

    Addresses are absolute CPU addresses, start inclusive / end exclusive. They are plain
    ints and must stay that way: a 32K HC11 ROM (0x8000..0x10000) and a 960K NGC3 PCM
    range (0x10000..0xFFFFF) are the same type, and no `& 0xFFFF`, size limit or
    image-length arithmetic may be applied to them downstream (ticket 03)."""

    name: str          # why: people and error messages need to say "the EEPROM window", not "window 1"
    part: str          # why: an ECU can hold more than one CPU, and NGC3's PCM and TCM both start at 0x10000 — an address means nothing without its address space
    start: int         # why: absolute CPU address, inclusive
    end: int           # why: exclusive, so a range is never ambiguous and `end - start` is its size
    usage: MemoryUsage
    in_image: bool = True   # why: NGC3's boot block (CPU 0..0xFFFF) is a real range with no bytes in the file; a map must be able to say so without inventing data
    note: str = ""          # why: where the range came from, so a wrong map can be traced back

    def __post_init__(self):
        if not self.name or not self.part:
            raise ValueError("a memory window needs a name and a part (its address space)")
        if self.start < 0 or self.end <= self.start:
            raise ValueError(f"memory window {self.part}/{self.name}: expected start < end, "
                             f"got {self.start:#x}..{self.end:#x}")

    @property
    def size(self) -> int:
        return self.end - self.start


@dataclass(frozen=True)
class ImageLayout:
    """One image-file format: which CPU address its file offset 0 holds, and how long the
    file is.

    The CPU address -> file offset mapping is division-free data: a byte at CPU address
    `a` sits at file offset `a - base` in a file of this layout. One platform can carry
    several layouts (a 32K BIN and a full 64K dump hold the same v19 windows from
    different bases); which one a given file uses is the loader's call, and
    `Platform.layout_for_size` is the pick-by-length rule `cal/binimage.py` has always
    applied, now reading its sizes and bases from here. Nothing assumes 16 bits or 32K:
    an NGC3-style container whose offset 0 is a header, not a CPU address, is one more
    layout with its own `base`, not a new type."""

    name: str          # why: loaders and error messages say "a 64K dump", not "layout 2"
    part: str          # why: `base` is a CPU address, which means one address space (see MemoryWindow.part)
    base: int          # why: the CPU address file offset 0 holds; offset = address - base
    size: int          # why: the file length this layout describes, so a loader can pick by `len(image)`
    note: str = ""

    def __post_init__(self):
        if not self.name or not self.part:
            raise ValueError("an image layout needs a name and a part (its address space)")
        if self.base < 0 or self.size < 1:
            raise ValueError(f"image layout {self.part}/{self.name}: bad base or size")

    def offset(self, address: int) -> int:
        """File offset of a CPU address in a file of this layout."""
        return address - self.base


@dataclass(frozen=True)
class ChecksumField:
    """One byte (or word) in an image that holds an integrity value, is compared against
    one, or is free to be adjusted so the value holds."""

    name: str             # why: named in the firmware and in MPTune's template; messages quote it
    part: str             # why: same reason as MemoryWindow.part
    address: int          # why: absolute CPU address, same units as MemoryWindow
    width_bytes: int      # why: v19's fix-up is 1 byte, NGC3's CRC is 2 — width is a fact, not a constant
    endian: Endianness    # why: a 16-bit field means a different number on each side
    note: str = ""

    def __post_init__(self):
        if not self.name or not self.part:
            raise ValueError("a checksum field needs a name and a part (its address space)")
        if self.address < 0 or self.width_bytes < 1:
            raise ValueError(f"checksum field {self.part}/{self.name}: bad address or width")


@dataclass(frozen=True)
class ChecksumModel:
    """One integrity check this ECU runs: what it covers, how wide its result is, where the
    result is kept, and which bytes may be changed to make it hold.

    This *describes* the check; computing it stays in `build/checksum.py` until a later
    ticket moves the code. Separating "how wide the total is" from "how wide the comparison
    is" is not decoration: v19 sums bytes and compares the low byte with ENDITM's low byte,
    and NGC3's TCM sums 16 bits but compares only 8 — a weak check, and the schema is where
    that weakness is written down."""

    name: str
    algorithm: ChecksumAlgorithm
    part: str                                   # why: the address space it runs over
    covered: tuple[MemoryWindow, ...]           # why: the ranges summed/CRC'd, as windows so widths and bases are data
    excluded: tuple[MemoryWindow, ...] = ()     # why: v19 skips its on-chip EEPROM window inside the ROM range
    accumulator_bits: int = 8                   # why: width of the running total (8 for a byte sum, 16 for CRC-16, 32 for CRC-32)
    compare_bits: int = 8                       # why: how many bits the ECU actually compares; fewer than the accumulator is the check's weakness
    target: ChecksumField | None = None         # why: where the ECU reads the value it compares against
    fixers: tuple[ChecksumField, ...] = ()      # why: the bytes free to absorb the correction, in the order a tool should prefer them
    params: Mapping[str, int] = field(default_factory=dict)   # why: algorithm parameters the enum cannot fix (CRC poly/init/xorout, refin/refout as 0/1). The one dict here: honest until a CRC is implemented, so no typed spec is invented.
    order: int = 0                              # why: when a platform runs several checks, the order to fix them is a fact (NGC3: CRC first — its field is inside the byte sum — adjuster last)
    note: str = ""

    def __post_init__(self):
        if not self.name or not self.part:
            raise ValueError("a checksum model needs a name and a part (its address space)")
        if self.accumulator_bits < 1 or self.compare_bits < 1:
            raise ValueError(f"checksum model {self.name}: widths must be positive")
        if self.compare_bits > self.accumulator_bits:
            raise ValueError(f"checksum model {self.name}: compares {self.compare_bits} bits but only "
                             f"accumulates {self.accumulator_bits}")


@dataclass(frozen=True)
class ScaleFixSet:
    """The display-scale corrections that belong to one platform.

    The rows still live in `cal/parser.py` (`SCALE_FIXES` / `RANGE_FIXES`, with the reason
    for each and the doc note on where tag corrections are recorded); this object is the
    *reference* that says which platform they belong to. `CalFile.load` resolves the platform
    from `;mpassmfile` and applies exactly `platform.scale_fixes.entries()`, so a set can only
    ever reach a calibration of the platform that owns it. `load` returns the v19 rows as the
    parser holds them — not copies — so the profile cannot drift from them (a test asserts the
    identity).

    It is a callable because the parser imports this module (ticket 02) and a module-level
    import of `cal.parser` from here would be a cycle. `provenance` is a field because a scale
    fix applied to a platform it was never checked against shows a real number wrongly — the
    reason ticket 02 exists."""

    name: str
    provenance: str
    load: Callable[[], tuple[FixRows, FixRows]] = field(repr=False)

    def entries(self) -> tuple[FixRows, FixRows]:
        """(SCALE_FIXES, RANGE_FIXES) as the parser holds them."""
        return self.load()


# What a platform with no ASM-traced corrections gets, and what a calibration of an unknown or
# undeclared platform is given: the tags' own display scales, untouched. Honest, not a guess.
NO_SCALE_FIXES = ScaleFixSet(
    name="none",
    provenance="no display-scale corrections have been traced against this firmware's ASM, so the "
               "`;mp` tags' scales pass through as written",
    load=lambda: ((), ()),
)


def _load_v19_scale_fixes() -> tuple[FixRows, FixRows]:
    from .cal import parser   # late import, see ScaleFixSet
    return parser.SCALE_FIXES, parser.RANGE_FIXES


def _load_registered_rules() -> tuple[str, ...]:
    from .checks import rules   # late import: checks.rules imports this module (ticket 04), so a top-level one here would be a cycle
    # Every rule is a @rule-decorated function, so it has a __name__; anything else keeps its
    # repr rather than being dropped silently from the vocabulary. Generic rules
    # (@rule(generic=True)) are deliberately not in rules.RULES: they run for every
    # platform, so no vocabulary lists them.
    return tuple(getattr(fn, "__name__", repr(fn)) for fn in rules.RULES)


@dataclass(frozen=True)
class RuleVocabulary:
    """The platform-scoped safety rules this platform is expected to speak, by rule
    function name.

    `load` returns the names registered in `checks/rules.py` with plain `@rule` — the
    rules written against this platform's table names. Since ticket 04 this is the
    switch that decides which of those rules run on a calibration: the rules engine
    resolves the calibration's platform from its `;mpassmfile` and runs this
    vocabulary, plus every generic rule (`@rule(generic=True)`), which is listed
    nowhere because it runs everywhere. The engine still skips a rule whose tables a
    calibration lacks (`checks/rules.py`, `_has`), so a table name this platform
    stops carrying only ever skips its check."""

    name: str
    provenance: str
    load: Callable[[], tuple[str, ...]] = field(repr=False)
    exclude: frozenset[str] = field(default_factory=frozenset)   # why: a platform may keep a rule's table but not want the check; the alternative is copying the rule list and losing the drift guard

    def names(self) -> tuple[str, ...]:
        return tuple(n for n in self.load() if n not in self.exclude)


@dataclass(frozen=True)
class TransportCapabilities:
    """What can be asked of this ECU over a wire, and how far each claim has been proven.

    The booleans are capabilities of the *interface*, not permission: the standing rule is
    that agents never flash and nothing in this suite has been run against hardware
    (AGENTS.md non-negotiable 1). `hardware_proven` is where that status lives, so a
    platform cannot look flash-capable to a later ticket without a bench session having
    changed the field (spec decision 8's ship gate)."""

    protocols: tuple[str, ...]         # why: which transport implementations in this repo speak to it ("ostrich", "one-rom"), so a platform can be excluded from a device menu by fact rather than by name
    can_read: bool
    can_write: bool
    readback_verify: bool              # why: decision 8 — no write path may run without read-back-verify; if a platform cannot do it, it cannot flash
    live_logging: bool                 # why: logging is a separate decision per family (CCD logging is deferred, spec decision 10)
    hardware_proven: bool = False
    recovery_doc: str | None = None    # why: decision 8 wants a per-platform recovery procedure; a platform without one is not flashable, whatever its other capabilities
    note: str = ""


@dataclass(frozen=True)
class Platform:
    """Everything the suite needs to know about one ECU family before it touches a file.

    Fields carry facts, each with a `why` in its own class above. Order: identity, the
    physical description (isa / memory / checksums), the suite's opinions about that file
    (scale fixes, rules, transport), then how it is recognised."""

    id: str                     # why: the stable key — registry, settings, reports. Lowercase with hyphens, never derived from a display name.
    label: str                  # why: what the UI calls it (spec decision 11: same app, platform concept in the UI)
    isa: Isa
    scale_fixes: ScaleFixSet
    rules: RuleVocabulary
    transport: TransportCapabilities
    definition: DefinitionSource = DefinitionSource.MPTAGS
    asm_patterns: tuple[str, ...] = ()    # why: the `;mpassmfile` values (or fnmatch globs of them) this platform answers to; empty means "not reachable by tag" (see review point 7)
    memory: tuple[MemoryWindow, ...] = ()
    image_layouts: tuple[ImageLayout, ...] = ()   # why: the address -> file-offset mapping is per image format, review point 8
    checksums: tuple[ChecksumModel, ...] = ()
    notes: str = ""

    def __post_init__(self):
        if not self.id or not self.label:
            raise ValueError("a platform needs an id and a label")
        seen: set[tuple[str, str]] = set()
        for w in self.memory:
            key = (w.part, w.name)
            if key in seen:
                raise ValueError(f"{self.id}: two memory windows named {w.name!r} in part {w.part!r}")
            seen.add(key)
        layout_names = [lay.name for lay in self.image_layouts]
        if len(set(layout_names)) != len(layout_names):
            raise ValueError(f"{self.id}: two image layouts share a name ({layout_names})")

    def matches(self, assmfile: str) -> bool:
        """Does this platform claim a normalized `;mpassmfile` value?"""
        return any(fnmatch.fnmatchcase(assmfile, p) for p in self.asm_patterns)

    def windows(self, part: str | None = None) -> tuple[MemoryWindow, ...]:
        return tuple(w for w in self.memory if part is None or w.part == part)

    def window(self, name: str, part: str | None = None) -> MemoryWindow | None:
        """One window by (name, part); `part` may be left out while it is unique."""
        hits = [w for w in self.memory if w.name == name and (part is None or w.part == part)]
        return hits[0] if len(hits) == 1 else None

    def need_window(self, name: str, part: str | None = None) -> MemoryWindow:
        """`window` that refuses None: code that computes with the map (build, emu, hw,
        the device modules) needs the range to exist, and a silent None would surface as
        a TypeError far away from the profile that was missing it (ticket 03)."""
        w = self.window(name, part)
        if w is None:
            raise KeyError(f"{self.id}: no memory window named {name!r}"
                           + (f" in part {part!r}" if part is not None else ""))
        return w

    def layout_for_size(self, nbytes: int) -> ImageLayout:
        """The declared layout a file of `nbytes` bytes uses: the largest one that fits,
        else the smallest — `cal/binimage.py`'s historic rule, now reading its sizes and
        bases from the profile (a 64K dump and anything bigger read as the full-space
        layout; a file too short for the smallest layout reads as that layout and fails
        later, where the error can say what the file was missing)."""
        if not self.image_layouts:
            raise KeyError(f"{self.id}: no image layouts are declared")
        fits = [lay for lay in self.image_layouts if lay.size <= nbytes]
        return max(fits, key=lambda lay: lay.size) if fits else min(self.image_layouts, key=lambda lay: lay.size)


class UnknownPlatformError(ValueError):
    """`;mpassmfile` is missing or names a firmware this suite has no profile for.

    A ValueError so it rides the existing CLI/GUI error paths. Refusing to guess is the
    point: the alternative is editing a tune with someone else's memory map."""


def _unknown(value: str | None) -> UnknownPlatformError:
    """The refusal, written so it can be acted on: it names the tag, lists what is known, and
    says how to add a platform. `value=None` is the missing-tag case."""
    known = ", ".join(sorted({p for plat in REGISTRY.values() for p in plat.asm_patterns})) or "none registered"
    head = (f"this calibration declares no ';{ASSMFILE_TAG}' tag, so Pentatune cannot tell which ECU it is for"
            if value is None else f"no platform profile matches ';{ASSMFILE_TAG} {value}'")
    return UnknownPlatformError(
        f"{head}. Known: {known}. Pentatune will not guess a platform — a wrong memory map or checksum "
        f"model edits the wrong bytes. If this firmware is one it should support, add a Platform(...) in "
        f"src/tsmec/platform.py with its asm_patterns=(<{ASSMFILE_TAG} value>, ...) and register() it beside "
        "the others."
    )


def normalize_assmfile(value: str) -> str:
    """A `;mpassmfile` value reduced to what patterns match against: the file name part,
    backslashes as written by MPTune on Windows kept in mind, case-folded, extension kept.

    Why: the tag holds whatever the tuner's machine had — a bare name today
    ("t-smec_v19.asm"), a Windows path tomorrow — and a misspelled platform is worse than a
    clear refusal, so normalization is one function, tested, not a guess per caller."""
    text = (value or "").strip().replace("\\", "/").split("/")[-1].strip()
    return text.casefold()


def platform_for_assmfile(value: str) -> Platform:
    """Resolve a raw `;mpassmfile` value to its profile, or raise `UnknownPlatformError`."""
    key = normalize_assmfile(value)
    if not key:
        raise _unknown(None if not (value or "").strip() else value)
    hits = [p for p in REGISTRY.values() if p.matches(key)]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:   # registry corruption, not a user's problem: never resolve an ambiguous claim
        raise UnknownPlatformError(f"more than one platform profile claims ';{ASSMFILE_TAG} {value}': "
                                   f"{', '.join(sorted(p.id for p in hits))}")
    raise _unknown(value)


def platform_for_header(header: Mapping[str, str]) -> Platform:
    """Resolve from a `CalFile.header` (the tag is already captured there, cal/parser.py).

    This is the call tickets 02-05 make; `CalFile.platform` (ticket 02) is the first consumer."""
    value = (header.get(ASSMFILE_TAG) or "").strip()
    if not value:
        raise _unknown(None)
    return platform_for_assmfile(value)


# --------------------------------------------------------------------------- registry

REGISTRY: dict[str, Platform] = {}


def register(platform: Platform, *, replace: bool = False) -> Platform:
    """Add a profile to the registry. Duplicate ids and two platforms claiming the same
    `;mpassmfile` pattern are refused: an ambiguous resolution is how a tune gets the wrong
    memory map, and a silent last-one-wins registry would hide it."""
    for pattern in platform.asm_patterns:
        norm = normalize_assmfile(pattern)
        if norm != pattern:
            raise ValueError(f"{platform.id}: asm_patterns must already be normalized "
                             f"(got {pattern!r}, normalizes to {norm!r})")
        owner = next((p.id for p in REGISTRY.values() if p.matches(norm)), None)
        if owner and owner != platform.id:
            raise ValueError(f"{platform.id}: pattern {pattern!r} is already claimed by {owner}")
    if platform.id in REGISTRY and not replace:
        raise ValueError(f"platform {platform.id!r} is already registered (pass replace=True to redefine it)")
    REGISTRY[platform.id] = platform
    return platform


def unregister(platform_id: str) -> Platform:
    """Remove a profile. For tests and for a later lane that swaps a profile in."""
    try:
        return REGISTRY.pop(platform_id)
    except KeyError as exc:
        raise KeyError(f"platform {platform_id!r} is not registered") from exc


def platform_ids() -> tuple[str, ...]:
    return tuple(sorted(REGISTRY))


# ------------------------------------------------------------------- the v19 profile
# The one platform this suite actually implements. Since ticket 03 these windows, layouts
# and checksum fields are the source the build/emu/hw/device modules read their numbers
# from (each consumer imports them through its own module constants); the old rule was the
# reverse — this profile mirrored the constants — and tests/test_platform.py still pins
# the equality, from the other direction now.

_V19_PART = "cpu"   # v19 is one 68HC11 with one address space; the name is here so the multi-part case (review point 2) is not a rename later

_V19_ROM = MemoryWindow(
    "rom", _V19_PART, 0x8000, 0x10000, MemoryUsage.ROM,
    note="32K external program ROM at the top of the 64K map (`.org DataOrg`). File offset 0 of a 32K BIN "
         "is CPU 0x8000; a 64K dump carries it at file offset 0x8000 — see the image layouts below "
         "[verified: cal/binimage.py, ostrich.py]",
)
_V19_EEPROM = MemoryWindow(
    "eeprom", _V19_PART, 0xB600, 0xB800, MemoryUsage.EEPROM,
    note="on-chip EEPROM, nested inside the ROM chip-select range (windows may nest); the firmware "
         "checksum skips it [verified: build/checksum.py, T-SMEC v19 `CaculateChecksum`]",
)
_V19_OUTMAP = MemoryWindow(
    "outmap", _V19_PART, 0x8F00, 0x8F11, MemoryUsage.ROM,
    note="the output router's OUTMAP table, 17 bytes (flags, 4 port A moves, 4 port B moves), in free "
         "ROM after the calibration. A choice the router patch makes with its own `.org`, not a "
         "firmware-fixed address [verified: build/router.py]",
)

_V19_LAYOUTS = (
    ImageLayout(
        "32k-bin", _V19_PART, base=_V19_ROM.start, size=_V19_ROM.size,
        note="a 27C256/32K BIN: file offset 0 is the ROM base, which is also the socket's chip address 0 "
             "(a 27C256 has no A15) [verified: cal/binimage.py, ostrich.py, onerom.py]",
    ),
    ImageLayout(
        "64k-dump", _V19_PART, base=0x0000, size=0x10000,
        note="a full 64K address-space dump: the ROM window sits at file offset 0x8000 "
             "[verified: cal/binimage.py `_offset`]",
    ),
)

_V19_ROM_SUM = ChecksumModel(
    name="rom-sum",
    algorithm=ChecksumAlgorithm.ADDITIVE_BYTE_SUM,
    part=_V19_PART,
    covered=(_V19_ROM,),
    excluded=(_V19_EEPROM,),
    accumulator_bits=8,
    compare_bits=8,
    target=ChecksumField("ENDITM low byte (ECU ID)", _V19_PART, 0x8003, 1, Endianness.BIG,
                         note="the firmware compares the sum's low byte with this byte of the ENDITM ECU-ID "
                              "word; a mismatch is fault 53"),
    fixers=(
        ChecksumField("MPTune checksum byte", _V19_PART, 0xFF50, 1, Endianness.BIG,
                      note="MPTune's template line `checksum n 8003 FF50`; this suite writes here when it is "
                           "free so builds come out byte for byte like MPTune's"),
        ChecksumField("CHKFIX", _V19_PART, 0x800C, 1, Endianness.BIG,
                      note="the firmware's own spare byte, used only when 0xFF50 is taken"),
    ),
    order=0,
    note="CaculateChecksum in T-SMEC_v19.asm [verified against the firmware; build/checksum.py]",
)

TSMEC_V19 = Platform(
    id="tsmec-v19",
    label="T-SMEC (turbo '88-'89, 68HC11)",
    isa=Isa(family=IsaFamily.M68HC11, word_bits=16, address_bits=16, endianness=Endianness.BIG,
            cell_bytes=(1, 2)),   # `.byte` / `.word` are the only widths the tag grammar produces today
    scale_fixes=ScaleFixSet(
        name="tsmec-v19",
        provenance="every row checked against the firmware in T-SMEC_v19.asm (cal/parser.py); the ASM is the "
                   "truth, the `;mp` tags are not",
        load=_load_v19_scale_fixes,
    ),
    rules=RuleVocabulary(
        name="tsmec-v19",
        provenance="every plain-@rule function in checks/rules.py is written against v19 table names "
                   "(MPSHFT, LOWBST, WSGRPM, OBABS, LNPAFR, STGRON/STGROF, ...); each is tested against "
                   "the tables the firmware really has in tests/test_rules.py, and ticket 04 made this "
                   "vocabulary the switch that picks them",
        load=_load_registered_rules,
    ),
    transport=TransportCapabilities(
        protocols=("ostrich", "one-rom"),   # Moates Ostrich 2.0 EPROM emulator; One ROM (single-cable, RBCP)
        can_read=True,
        can_write=True,                     # the write path exists and is simulator-tested only — see hardware_proven
        readback_verify=True,
        live_logging=True,                  # hi-speed logging through a One ROM (logger/rbcp.py), firmware-patched
        hardware_proven=False,              # [AGENTS.md non-negotiable 1] no serial path here has run on hardware
        recovery_doc="docs/bench-runbook.md",
        note="simulator-tested only; the bench runbook is the first hardware session plan, not a record of one",
    ),
    # Both spellings occur in cal files the suite reads: the tune's own firmware, and the
    # protection module template [verified: tests/fixtures/car_3bar.mpt, protect.tpl].
    asm_patterns=("t-smec_v19.asm", "t-smec_v19_protect.asm"),
    memory=(_V19_ROM, _V19_EEPROM, _V19_OUTMAP),
    image_layouts=_V19_LAYOUTS,
    checksums=(_V19_ROM_SUM,),
    notes="Phase 0 profile: since ticket 03 the build, emu, hw and device modules read their map "
          "constants (bank base, image layouts, checksum fixer, OUTMAP slot) from these windows and "
          "fields; ticket 02 gates the scale fixes on this profile, ticket 04 the rules, ticket 05 the CLI.",
)

register(TSMEC_V19)
