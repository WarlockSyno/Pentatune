"""Ticket 01 (ECU-agnostic Phase 0): the platform profile layer — registry, `;mpassmfile`
resolution, and a schema a 32-bit dual-CPU ECU can still be described with.

Everything here runs with no private fixtures except the last two tests. Ticket 03 then
made the profile the *source* of the memory-map constants (the arrow the original drift
guard compared in the other direction): the second test pins the constants the code ships
to the profile's windows and checksum model, and the wiring test names the modules that
read them.
"""
import ast
from pathlib import Path

import pytest

import conftest
from tsmec import platform as P
from tsmec.build import checksum, golden, router
from tsmec.cal import binimage, parser
from tsmec.checks import rules

SRC_PKG = Path(P.__file__).parent
REPO_ROOT = SRC_PKG.parent.parent


def _minimal_platform(pid: str, patterns: tuple[str, ...] = ()) -> P.Platform:
    """A throwaway profile: only what the registry's checks read."""
    return P.Platform(
        id=pid,
        label=f"test profile {pid}",
        isa=P.Isa(P.IsaFamily.M68HC11, 16, 16, P.Endianness.BIG),
        scale_fixes=P.ScaleFixSet(pid, "invented for a test", lambda: ((), ())),
        rules=P.RuleVocabulary(pid, "invented for a test", lambda: ()),
        transport=P.TransportCapabilities((), False, False, False, False),
        asm_patterns=patterns,
    )


# --------------------------------------------------------------- the v19 profile as recorded

def test_phase_0_registers_exactly_the_implemented_platform():
    assert P.platform_ids() == ("tsmec-v19",)
    assert P.REGISTRY["tsmec-v19"] is P.TSMEC_V19
    assert P.TSMEC_V19.definition is P.DefinitionSource.MPTAGS


@pytest.mark.parametrize("raw", ["t-smec_v19.asm", "T-SMEC_v19.ASM", "T-SMEC_V19.asm",
                                 r"C:\MPTune\t-smec_v19.asm", "  t-smec_v19.asm  "])
def test_the_tag_selects_v19_however_it_is_written(raw):
    assert P.platform_for_assmfile(raw) is P.TSMEC_V19
    assert P.platform_for_header({P.ASSMFILE_TAG: raw}) is P.TSMEC_V19


def test_normalize_is_the_single_spelling_authority():
    assert P.normalize_assmfile(r"C:\MPTune\T-SMEC_v19.asm ") == "t-smec_v19.asm"
    assert P.normalize_assmfile("t-smec_v19.asm") == P.normalize_assmfile("T-SMEC_V19.ASM")
    assert P.normalize_assmfile("") == ""


def test_an_unknown_asm_is_refused_and_the_message_acts_on_the_tag():
    # Daytona-VNT.tpl (T-SBEC) is the file the spec measured; it has no profile in Phase 0.
    with pytest.raises(P.UnknownPlatformError) as exc:
        P.platform_for_assmfile("Daytona-VNT.asm")
    msg = str(exc.value)
    assert P.ASSMFILE_TAG in msg                                # names the tag to look at
    assert "Daytona-VNT.asm" in msg                             # and the value that was refused
    assert "t-smec_v19.asm" in msg                              # lists what is known
    assert "register" in msg and "src/tsmec/platform.py" in msg  # says how to add one
    assert "not guess" in msg                                   # and why guessing is refused
    assert isinstance(exc.value, ValueError)                    # rides the existing error paths


def test_a_header_without_the_tag_is_refused_the_same_way():
    with pytest.raises(P.UnknownPlatformError) as exc:
        P.platform_for_header({"mpbar": "3.0"})
    assert P.ASSMFILE_TAG in str(exc.value)
    assert "no ';" + P.ASSMFILE_TAG + "' tag" in str(exc.value)
    with pytest.raises(P.UnknownPlatformError):
        P.platform_for_assmfile("")


# ------------------------------------------------------------- the profile mirrors the code

def test_the_v19_memory_and_checksum_facts_match_the_code_that_still_owns_them():
    """The drift guard, flipped by ticket 03: the profile is now the source these constants
    are read from (build/checksum.py resolves them from the windows and the checksum model;
    golden, router, ostrich and binimage take theirs from checksum or a window directly).
    The equality is pinned from the code side, so neither side can drift."""
    v19 = P.TSMEC_V19
    rom, eeprom, outmap = (v19.need_window("rom"), v19.need_window("eeprom"),
                           v19.need_window("outmap"))
    assert checksum.ROM_BASE == rom.start
    assert checksum.ROM_SIZE == rom.size
    assert golden.ROM_SIZE == rom.size and golden.ROM_BASE == rom.start
    assert checksum.EEPROM == (eeprom.start - rom.start, eeprom.end - rom.start)
    model = v19.checksums[0]
    assert model.target is not None
    assert checksum.TARGET_OFFSET == model.target.address - checksum.ROM_BASE   # ENDITM's low byte
    assert checksum.MPTUNE_FIX == model.fixers[0].address                       # 0xFF50, MPTune's choice
    assert golden.MPTUNE_FIX == checksum.MPTUNE_FIX
    assert golden.MASKED == (golden.CHKFIX, checksum.MPTUNE_FIX)
    assert golden.CHKFIX == model.fixers[1].address                             # 0x800C, the fallback
    assert router.OUTMAP == outmap.start
    assert router.SIZE == outmap.size          # 17 bytes: flags, 4 port A moves, 4 port B moves
    assert (model.accumulator_bits, model.compare_bits) == (8, 8)
    assert model.algorithm is P.ChecksumAlgorithm.ADDITIVE_BYTE_SUM
    for f in (model.target, *model.fixers):
        assert f.part == rom.part and f.width_bytes == 1
        assert rom.start <= f.address < rom.end      # every field lives inside a window it declares
    # binimage's address -> file-offset pick is the profile's image layouts, still exact:
    for n, want in ((0x2000, 0), (0x8000, 0), (0xFFFF, 0), (0x10000, 0x8000), (0x20000, 0x8000)):
        assert binimage._offset(b"\x00" * n) == want


def test_the_scale_fix_reference_is_the_parser_s_very_tuples():
    """Not copies: a profile holding its own copy of the fixes is how ticket 02 gets missed."""
    scale, rng = P.TSMEC_V19.scale_fixes.entries()
    assert scale is parser.SCALE_FIXES and rng is parser.RANGE_FIXES
    assert scale and rng


def test_the_rule_vocabulary_is_what_checks_rules_registers_today():
    names = P.TSMEC_V19.rules.names()
    registered = [getattr(fn, "__name__", repr(fn)) for fn in rules.RULES]
    assert set(names) == set(registered) and len(names) == len(registered)
    assert len(registered) > 1


def test_a_platform_can_drop_a_rule_without_copying_the_list():
    loose = P.RuleVocabulary("x", "invented for a test", lambda: ("a", "b", "c"),
                             exclude=frozenset({"b"}))
    assert loose.names() == ("a", "c")


def test_the_v19_transport_claims_stay_as_narrow_as_the_evidence():
    t = P.TSMEC_V19.transport
    assert (t.can_read, t.can_write, t.readback_verify) == (True, True, True)
    assert t.hardware_proven is False        # AGENTS.md non-negotiable 1: nothing here ran on hardware
    assert t.recovery_doc and (REPO_ROOT / t.recovery_doc).exists(), "the recovery doc must be a real path"


# ---------------------------------------------- the schema against a 32-bit dual-CPU ECU

def _ngc3_shaped_profile() -> P.Platform:
    """The NGC3 shape, from docs/ngc3.md and src/tsmec/ngc3/ on branch `dev-pentatune`, written
    here only as data. It is NOT a registered, supported platform (spec decision 5 keeps NGC work
    behind the RE gate): this is the ticket's schema review, executable. The numbers are quoted
    from that code, not measured here."""
    pcm = P.MemoryWindow("flash", "pcm", 0x10000, 0x100000, P.MemoryUsage.FLASH,
                         note="PCM payload CPU 0x10000..0xFFFFF (0xF0000 bytes)")
    boot = P.MemoryWindow("boot", "pcm", 0x00000, 0x10000, P.MemoryUsage.FLASH, in_image=False,
                          note="boot block: a real range, but no bytes in the container")
    tcm = P.MemoryWindow("flash", "tcm", 0x10000, 0x90000, P.MemoryUsage.FLASH,
                         note="TCM payload; same base as the PCM, a different address space")
    crc = P.ChecksumModel(
        name="cal-crc16", algorithm=P.ChecksumAlgorithm.CRC, part="pcm", covered=(pcm,),
        accumulator_bits=16, compare_bits=16, order=0,
        target=P.ChecksumField("CRC field", "pcm", 0xF8910, 2, P.Endianness.BIG),
        params={"poly": 0x8005, "init": 0, "xorout": 0, "refin": 0, "refout": 0},
        note="CRC-16/BUYPASS over the calibration; bounds are per OS build (C01/C02 differ)")
    adj = P.ChecksumModel(
        name="rom-byte-sum", algorithm=P.ChecksumAlgorithm.ADDITIVE_BYTE_SUM, part="pcm",
        covered=(pcm,), accumulator_bits=8, compare_bits=8, order=1,
        target=P.ChecksumField("part-number BCD byte", "pcm", 0xE0005, 1, P.Endianness.BIG),
        fixers=(P.ChecksumField("adj byte", "pcm", 0xE0001, 1, P.Endianness.BIG),),
        note="fixed after the CRC, because the CRC field is inside this sum")
    tcm_sum = P.ChecksumModel(
        name="tcm-startup-sum", algorithm=P.ChecksumAlgorithm.ADDITIVE_BYTE_SUM, part="tcm",
        covered=(tcm,), accumulator_bits=16, compare_bits=8, order=0,
        note="sums 16 bits and compares only 8: the weakness is data here, not a code comment")
    return P.Platform(
        id="ngc3-shape-review", label="NGC3 (shape review only, not supported)",
        isa=P.Isa(P.IsaFamily.POWERPC, word_bits=32, address_bits=32, endianness=P.Endianness.BIG,
                  cell_bytes=(1, 2, 4)),
        definition=P.DefinitionSource.DEFINITION_PACK,
        scale_fixes=P.ScaleFixSet("none", "no display fixes exist for this shape yet", lambda: ((), ())),
        rules=P.RuleVocabulary("none", "no rules registered for this shape yet", lambda: ()),
        transport=P.TransportCapabilities((), can_read=True, can_write=False, readback_verify=True,
                                          live_logging=False),
        memory=(pcm, boot, tcm), checksums=(crc, adj, tcm_sum))


def test_the_schema_describes_a_32_bit_dual_cpu_image_without_special_cases():
    ngc3 = _ngc3_shaped_profile()
    pcm = ngc3.window("flash", "pcm")
    assert pcm is not None
    assert pcm.size == 0xF0000                       # far past 32K, unmasked
    assert pcm.end == 0x100000                       # past the 16-bit address space
    boot = ngc3.window("boot")
    assert boot is not None and boot.in_image is False   # a range with no bytes in the file
    assert [w.name for w in ngc3.windows("tcm")] == ["flash"]   # parts namespace the collision
    tcm = ngc3.window("flash", "tcm")
    assert tcm is not None and tcm.start == pcm.start
    pcm_checks = sorted((c for c in ngc3.checksums if c.part == "pcm"), key=lambda c: c.order)
    assert [c.name for c in pcm_checks] == ["cal-crc16", "rom-byte-sum"]   # the fix order is data
    assert [c.order for c in pcm_checks] == [0, 1]
    assert {c.compare_bits for c in ngc3.checksums} == {16, 8}  # widths are facts, not a constant
    assert ngc3.checksums[0].params["poly"] == 0x8005
    assert ngc3.definition is P.DefinitionSource.DEFINITION_PACK
    assert (ngc3.isa.word_bits, ngc3.isa.address_bits) == (32, 32) and ngc3.isa.cell_bytes == (1, 2, 4)


def test_a_definitions_pack_platform_is_registered_but_never_matched_by_the_tag():
    """A platform with no `asm_patterns` is reachable by id only — the way NGC3 must arrive, since
    it has no `;mp` tags at all (review point 7)."""
    ngc3 = _ngc3_shaped_profile()
    try:
        P.register(ngc3)
        assert "ngc3-shape-review" in P.platform_ids()
        with pytest.raises(P.UnknownPlatformError):
            P.platform_for_assmfile("05033410AH.asm")
        assert P.platform_for_header({P.ASSMFILE_TAG: "t-smec_v19.asm"}) is P.TSMEC_V19   # unaffected
    finally:
        P.unregister(ngc3.id)
    assert P.platform_ids() == ("tsmec-v19",)


def test_unregistering_a_platform_that_is_not_there_says_so():
    with pytest.raises(KeyError):
        P.unregister("no-such-ecu")


def test_a_duplicate_id_or_a_stolen_pattern_is_refused():
    with pytest.raises(ValueError, match="already registered"):
        P.register(_minimal_platform("tsmec-v19"))                    # same id
    with pytest.raises(ValueError, match="claimed by tsmec-v19"):
        P.register(_minimal_platform("pretender", ("t-smec_v19.asm",)))   # same tag
    assert P.platform_ids() == ("tsmec-v19",)                          # nothing half-registered
    assert P.platform_for_assmfile("t-smec_v19.asm") is P.TSMEC_V19


def test_patterns_must_be_written_in_the_form_the_matcher_sees():
    """A capitalised pattern would never match, and the mistake would only surface as an
    unknown-ASM refusal on somebody's real tune."""
    with pytest.raises(ValueError, match="normalized"):
        P.register(_minimal_platform("loud", ("T-SMEC_v99.asm",)))
    assert "loud" not in P.REGISTRY


def test_the_types_reject_facts_that_cannot_be_true():
    with pytest.raises(ValueError):
        P.MemoryWindow("rom", "cpu", 0x10000, 0x10000, P.MemoryUsage.ROM)     # empty range
    with pytest.raises(ValueError):
        P.MemoryWindow("", "cpu", 0x8000, 0x10000, P.MemoryUsage.ROM)         # unnameable window
    with pytest.raises(ValueError):
        P.ChecksumModel(name="wide", algorithm=P.ChecksumAlgorithm.ADDITIVE_BYTE_SUM, part="cpu",
                        covered=(), accumulator_bits=8, compare_bits=16)      # compares more than it sums
    with pytest.raises(ValueError):
        P.ChecksumField("zero", "cpu", 0x8003, 0, P.Endianness.BIG)           # a zero-width field
    with pytest.raises(ValueError):
        _minimal_platform("")                                                 # an empty id is not a platform


def test_two_windows_with_the_same_name_in_one_part_are_refused():
    a = P.MemoryWindow("flash", "pcm", 0x10000, 0x100000, P.MemoryUsage.FLASH)
    b = P.MemoryWindow("flash", "pcm", 0x00000, 0x10000, P.MemoryUsage.FLASH, in_image=False)
    with pytest.raises(ValueError, match="two memory windows"):
        P.Platform(id="dupe", label="dupe", isa=P.Isa(P.IsaFamily.POWERPC, 32, 32, P.Endianness.BIG),
                   scale_fixes=P.ScaleFixSet("dupe", "invented", lambda: ((), ())),
                   rules=P.RuleVocabulary("dupe", "invented", lambda: ()),
                   transport=P.TransportCapabilities((), False, False, False, False),
                   memory=(a, b))
    # ... while a window of the same name in another part stays legal (the NGC3 PCM/TCM case)
    ok = P.Platform(id="parts", label="parts", isa=P.Isa(P.IsaFamily.POWERPC, 32, 32, P.Endianness.BIG),
                    scale_fixes=P.ScaleFixSet("parts", "invented", lambda: ((), ())),
                    rules=P.RuleVocabulary("parts", "invented", lambda: ()),
                    transport=P.TransportCapabilities((), False, False, False, False),
                    memory=(a, P.MemoryWindow("flash", "tcm", 0x10000, 0x90000, P.MemoryUsage.FLASH)))
    assert ok.window("flash", "pcm") is a
    other = ok.window("flash", "tcm")
    assert other is not None and other.size == 0x80000
    assert ok.window("flash") is None      # ambiguous without the part: never a silent pick


# ------------------------------------------------------------------------ Phase 0 inertness

def _imports_of_the_platform_module() -> list[str]:
    """Every module inside the package that imports tsmec.platform, by any spelling.
    `import platform` (the standard library, as hwcheck.py and app/crash.py use it) is not one."""
    hits = set()
    for path in sorted(SRC_PKG.rglob("*.py")):
        if path == Path(P.__file__):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                if any(a.name == "tsmec.platform" or a.name.startswith("tsmec.platform.") for a in node.names):
                    hits.add(path.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                names = [a.name for a in node.names]
                relative = node.level > 0 and (mod.split(".")[-1] == "platform" if mod else "platform" in names)
                absolute = node.level == 0 and (mod.startswith("tsmec.platform") or
                                                (mod == "tsmec" and "platform" in names))
                if relative or absolute:
                    hits.add(path.name)
    return sorted(hits)


def test_the_wired_importers_are_a_deliberate_record():
    """Ticket 01 landed the profile unwired; the lanes wire consumers one at a time and this
    list is the deliberate record of who reads it: ticket 02 wired the parser (`CalFile.load`
    resolves the platform from `;mpassmfile` and applies only its scale fixes), ticket 03 made
    the build/emu/hw/device modules read memory-map constants, image layouts and the checksum
    model instead of bare `0x8000` / `0xFF50` / `0x8F00` constants, ticket 04 wired the
    rules engine (it imports tsmec.platform to resolve a calibration's platform and pick the
    vocabulary it runs), and ticket 05 wired the CLI (it resolves every subcommand's firmware
    ASM through the registry: <asm> argument, then --platform, then the tune's ';mpassmfile').
    Exact equality: a new importer here is a decision to couple another
    module to the profile — add it to this list deliberately, or take it out when the coupling
    goes."""
    assert _imports_of_the_platform_module() == [
        "asm6811.py", "binimage.py", "checksum.py", "cli.py", "cursor.py", "diffharness.py",
        "editstate.py", "firmware.py", "fixtures.py", "footprint.py", "hardware.py",
        "hc11mini.py", "hwcheck.py", "importer.py", "lint.py", "models.py", "ostrich.py",
        "parser.py", "races.py", "rbcp.py", "replay.py", "replay_check.py", "router.py",
        "rules.py", "s19.py", "scenarios.py", "timing.py",
    ]


def test_a_module_named_platform_does_not_shadow_the_stdlib_one():
    """tsmec/hwcheck.py and tsmec/app/crash.py both `import platform`; src/ is on sys.path for
    tests and for the editable install, so this has to stay the standard library's module."""
    import platform as stdlib_platform
    assert P.__name__ == "tsmec.platform"
    assert "tsmec" not in Path(stdlib_platform.__file__).parts


# --------------------------------------------------------------------- the real cal files

@pytest.mark.needs_fixtures("car_3bar.mpt")
@pytest.mark.synth_twin("test_synth_platform.py::test_a_synth_tune_is_refused_without_the_tag_and_resolves_with_it")
def test_the_car_s_tune_declares_the_platform_we_registered():
    cal = parser.CalFile.load(conftest.FIX / "car_3bar.mpt")
    assert cal.header[P.ASSMFILE_TAG] == "t-smec_v19.asm"
    assert P.platform_for_header(cal.header) is P.TSMEC_V19


@pytest.mark.needs_fixtures("protect.tpl")
@pytest.mark.synth_twin("test_synth_platform.py::test_a_synth_tune_is_refused_without_the_tag_and_resolves_with_it")
def test_the_protect_template_s_spelling_resolves_too():
    cal = parser.CalFile.load(conftest.FIX / "protect.tpl")
    assert cal.header[P.ASSMFILE_TAG] == "T-SMEC_v19_protect.asm"
    assert P.platform_for_header(cal.header) is P.TSMEC_V19
