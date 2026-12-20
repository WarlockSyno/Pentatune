"""The golden-set registry, keyed by platform (ticket 06 of the ecu-agnostic program).

`golden.py` proves the T-SMEC v19 build by rebuilding five calibration/BIN pairs byte for byte.
That set is `tsmec-v19` here and its behaviour is unchanged. Each further platform registers its
own set in `GOLDEN_SETS`; the sets below come from the public turbonator-wiki archive and say, in
data, how strong their evidence is:

* `RELEASED_BIN` (T3, T3 II): the archive ships released BINs. The rebuild must equal each one
  except the two checksum bytes (the `CHKFIX_*` fixup byte and MPTune's 0xFF50). Each BIN's
  SHA-256 is pinned here, so the fixture is the exact released file. A real cross-check.
* `CONSISTENCY` (T-SBEC v3, T-GLHS): the archive ships ASM and tunes but NO released BIN, so there
  is nothing external to compare against. The gate is ASM-internal consistency only: every tune
  assembles, the image is sane, the build is deterministic and, where the v19 checksum model is
  meant to apply, it can be applied. Passing says the build is self-consistent, NOT that the image
  is what a car would run. `GoldenSet.gap` states that per family, and the reports repeat it.

Every file a set uses is pinned by SHA-256 (firmware, calibrations, BINs), so a hand-edited or
mismatched fixture is an error ("fixture drift"), never a silent pass. The hashes are of third-party
files; the files themselves are NEVER in this repository: they are extracted by
`scripts/fetch_golden_archive.py` into a git-ignored folder (`archive_dir()`), see docs/golden-sets.md.

Platform ids follow ticket 01's `Platform.id` convention (`tsmec-v19`: lowercase, hyphens). This
module does not import `tsmec.platform`; ticket 07 registers the HC11-family profiles and must use
(or deliberately change, here, in the same change) these ids.

Deliberately dependency-free (no tsmec imports): `scripts/check_all.py` and the fetch script read it
without pulling in the assembler.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

FIXTURES_ENV = "TSMEC_FIXTURES"
ARCHIVE_ENV = "TSMEC_ARCHIVE_FIXTURES"     # where the extracted archive lives (default <fixtures>/archive)
ARCHIVE_ZIPS_ENV = "TSMEC_ARCHIVE_ZIPS"    # where the source zips are (the turbonator-wiki media_attic folder)

V19 = "tsmec-v19"

# kind
LEGACY_V19 = "v19-legacy"     # golden.py's own five-pair check (TSMEC_GOLDEN folder + the car's pair)
RELEASED_BIN = "released-bin"  # rebuild must equal a released BIN except the two checksum bytes
CONSISTENCY = "consistency"   # no released BIN exists: ASM-internal consistency only

# checksum
MODEL_V19 = "v19-model"       # the v19 byte-sum model (checksum.py) is applied; NOT traced per family (ticket 07)
NOT_APPLICABLE = "not-applicable"  # a different routine; the v19 model is not applied at all


def fixtures_dir(env=None) -> Path:
    """`TSMEC_FIXTURES` if set, else the repo's git-ignored `tests/fixtures` (same rule as golden.fixtures_dir)."""
    env = os.environ if env is None else env
    return Path(env.get(FIXTURES_ENV) or Path(__file__).resolve().parents[3] / "tests" / "fixtures")


def archive_dir(env=None) -> Path:
    """Where the archive-derived fixtures are extracted: `TSMEC_ARCHIVE_FIXTURES`, else `<fixtures>/archive`.

    Outside the repo whenever either variable points elsewhere; in the repo it is a folder that
    `scripts/fetch_golden_archive.py` makes self-ignoring (a `.gitignore` holding `*`).
    """
    env = os.environ if env is None else env
    return Path(env.get(ARCHIVE_ENV) or fixtures_dir(env) / "archive")


@dataclass(frozen=True)
class SourceZip:
    """One archive zip: pinned, so what gets extracted is exactly what the goldens were recorded from."""

    dirname: str   # the folder the zip is extracted into, under archive_dir()
    glob: str      # its name in the wiki folder (the wiki appends a timestamp to every upload)
    sha256: str    # of the zip file itself
    origin: str    # where it comes from, for the provenance line in the docs


@dataclass(frozen=True)
class GoldenImage:
    """One calibration to rebuild, and (for RELEASED_BIN sets) the released BIN it has to match."""

    cal: str                    # file name inside the set's folder
    cal_sha256: str
    ref: str | None = None      # the released BIN, or None where none exists
    ref_sha256: str | None = None

    @property
    def name(self) -> str:
        return Path(self.cal).stem


@dataclass(frozen=True)
class GoldenSet:
    platform: str
    title: str
    kind: str
    gap: str = ""                       # what this set can NOT prove, in words (printed with every report)
    zip: SourceZip | None = None
    firmware: str = ""
    firmware_sha256: str = ""
    images: tuple[GoldenImage, ...] = ()
    quirks: tuple[str, ...] = ()        # asm6811.QUIRKS names the family's source needs (measured against ASxxxx)
    checksum: str = NOT_APPLICABLE
    # Pinned measured fact, not a traced model: where the firmware's own `cmpa ENDITM_ECUID+1` reads, i.e.
    # symbol ENDITM_ECUID + 1. The v19 model targets 0x8003. A mismatch is reported, never silently ignored.
    ecuid_target: int | None = None

    @property
    def legacy(self) -> bool:
        return self.kind == LEGACY_V19

    @property
    def dirname(self) -> str:
        return self.zip.dirname if self.zip else ""

    def files(self) -> list[tuple[str, str]]:
        """(file name, SHA-256) for every file the set reads, firmware first."""
        out = [(self.firmware, self.firmware_sha256)] if self.firmware else []
        for im in self.images:
            out.append((im.cal, im.cal_sha256))
            if im.ref:
                out.append((im.ref, im.ref_sha256 or ""))
        return out


def _img(cal, cal_sha, ref=None, ref_sha=None):
    return GoldenImage(cal, cal_sha, ref, ref_sha)


_ORIGIN = "turbonator-wiki clone, wiki/data/media_attic/"

GOLDEN_SETS: tuple[GoldenSet, ...] = (
    GoldenSet(
        platform=V19,
        title="T-SMEC v19: five cal/BIN pairs, byte-identical except 0x800C and 0xFF50",
        kind=LEGACY_V19,
        gap="Private files: the four archived pairs come from TSMEC_GOLDEN, the fifth is the car's own "
            "(tests/fixtures). Unchanged by ticket 06: golden.check() / `python -m tsmec.build.golden`.",
    ),
    GoldenSet(
        platform="tt3-v1",
        title="T-T3 v1 (1991 Turbo III SBEC): 2 released BINs rebuilt, byte-identical except CHKFIX and 0xFF50",
        kind=RELEASED_BIN,
        zip=SourceZip("t-t3v1", "t-t3v1.*.zip",
                      "c30094ed184345b376ee24ce45c73fca3c157683e1e89cb57cbc85345ff0e1cb",
                      _ORIGIN + "t-t3v1.1422378003.zip"),
        firmware="T-T3v1.asm",
        firmware_sha256="0b03ce5d23cc0f9b6b38249bfc458ff7ef872de472b55d74791565a1e2b5fb8f",
        images=(
            _img("T-T3_22_T3_MTX_A393.mpt", "f3939979e7a59842d56bea579ac7a2230b29a459230bffae5b7f5dfcf188bd3b",
                 "T-T3_22_T3_MTX_A393.bin", "f24c3092e16960fbc2be097f9ea25d9752ea4ea07a059a329355565b061811bc"),
            _img("T-T3_22_T3_MTX_A393_3-bar.mpt", "1f5570caebc75c0d7f41606444c3f41a0fd89f29b157a589b986a3e30f346c54",
                 "T-T3_22_T3_MTX_A393_3-bar.bin", "7a4aa3a78a062f870032e772b8f2fa196034d350674c40d76d0f4826b3c0149f"),
        ),
        quirks=("chem",),
        checksum=MODEL_V19,
        ecuid_target=0x8003,
        gap="Two images from one firmware release; the released BINs prove the rebuild, not the checksum "
            "routine: the CHKFIX/0xFF50 correction bytes are masked, not reproduced (checksum tracing is ticket 07).",
    ),
    GoldenSet(
        platform="tt3ii-v1",
        title="T-T3 II v1: 2 released BINs rebuilt, byte-identical except CHKFIX and 0xFF50",
        kind=RELEASED_BIN,
        zip=SourceZip("t-t3_iiv1", "t-t3_iiv1.*.zip",
                      "0313cc61a4f52300dc1d6d8990ac6c196a7eab621135209921e9ffd3404c4d92",
                      _ORIGIN + "t-t3_iiv1.1422378006.zip"),
        firmware="T-T3_IIv1.asm",
        firmware_sha256="f505168f3ffe8f42c6920f1b9cd11160210260f6546938baaadbe63c1bc942ff",
        images=(
            _img("T-T3_22_T3ii_T3_MTX.mpt", "4e47765b90af88fef6db0db5d581444ab217af888c08ffcb9afad786c1ca8e2d",
                 "T-T3_22_T3ii_T3_MTX.bin", "d72205deed3167bb033b8d0aafb5748b4dce689789dd2fd273ab9844ef7f36bd"),
            _img("T-T3_22_T3ii_T3_MTX_3-bar+40.mpt", "54c7fea327b5e4a6755d5d54e0b78dc9f038148e60b500a75e3a9df70d46d4ca",
                 "T-T3_22_T3ii_T3_MTX_3-bar+40.bin", "f853a56cefc83c152bf447afa8674a5c92432f6921dd00a323e6786f1153b85c"),
        ),
        quirks=("chem",),
        checksum=MODEL_V19,
        ecuid_target=0x8005,
        gap="As T3. OPEN FOR TICKET 07: here ENDITM_ECUID is 0x8004, so the firmware's own compare byte is "
            "0x8005, not the v19 model's 0x8003, and the released BINs hold 0x42/0x50 there while their byte sum "
            "(0x71) equals 0x8003. The released BINs satisfy MPTune's model (sum == byte 0x8003); whether they "
            "satisfy the firmware's own check was not traced.",
    ),
    GoldenSet(
        platform="tsbec-v3",
        title="T-SBEC v3 (1990-91 SBEC): 9 template calibrations, ASM-internal consistency only",
        kind=CONSISTENCY,
        zip=SourceZip("t-sbec_v3", "t-sbec_v3.*.zip",
                      "ff670114be28358ad1fa830c9a1c43ac2e4c9827e980043f2451abc13071ff7a",
                      _ORIGIN + "t-sbec_v3.1422378005.zip"),
        firmware="T-SBEC_v3.asm",
        firmware_sha256="07b1efa74cc907fa963e94fbf8cb827ed470b7e87b0a1a923a9ace49eba80f0b",
        images=(
            _img("T-SBEC_22_MTX_A415_Daytona-VNT.tpl", "38320a13548a06d1d53bd970f647e0fc5524edcbb1ce35856e316595ccd6fab8"),
            _img("T-SBEC_22_MTX_A596_VNT.tpl", "a77ff0f1ae1aaea4a8ccfea887161b0dd98dd9f00ff9b86ef9b0b273732e92d5"),
            _img("T-SBEC_22_MTX_A837_CSX-VNT.tpl", "dc48de8ed12ee682a25b54591c683935c3b0dfb781196788451a6f33a880e49d"),
            _img("T-SBEC_25_ATX_1336_MP.tpl", "3dfcaa5177b5c4cc1ad498c616170e6f3521df4159e288d3009a44fedd087f13"),
            _img("T-SBEC_25_ATX_A577_Stock.tpl", "fd19e946e5f51ae593d72373529327d0191c5db908d43345bc0e4fb33d76c131"),
            _img("T-SBEC_25_MTX_2335_MP.tpl", "a2d2adae06ac64bcbc9f219eef1a1563672dcedc2a061b3baf7807041fafd65c"),
            _img("T-SBEC_25_MTX_A225_Stock.tpl", "01d8883a69926a247762b87c43e16e812f3903e2ba848746697e7e51d56619cb"),
            _img("T-SBEC_25_MTX_A593_Stock.tpl", "ad1dd76e579059036123bd0adcc87c8b3251ca1bbde5af5fa5caee16341d6797"),
            _img("T-SBEC_25_MTX_B246_HiTorq.tpl", "9894a585153535a1390696b5072bbeb544272b2cdd08b8ecf0588f01d0e80745"),
        ),
        quirks=("chem",),
        checksum=MODEL_V19,
        ecuid_target=0x8003,
        gap="GAP: the T-SBEC zip ships NO released BIN, so no image here is compared with anything a car "
            "ever ran. Passing means: every tune assembles, the reset vector is in ROM, two builds from "
            "differently placed copies of the tune are identical, and the v19 checksum arithmetic can be "
            "applied (byte 0x8003 is where the firmware compares; 0xFF50 is free). It does not mean the "
            "checksum routine was traced (ticket 07) or that the image is bit-correct.",
    ),
    GoldenSet(
        platform="tglhs-v1",
        title="T-GLHS v1 (Shelby GLHS): 2 template calibrations, ASM-internal consistency only",
        kind=CONSISTENCY,
        zip=SourceZip("t-glhsv1", "t-glhsv1.*.zip",
                      "b7ec4c36e7b08075f37894048c77c4f14ff8446af555470fc153bfd0ba1153b5",
                      _ORIGIN + "t-glhsv1.1422378002.zip"),
        firmware="T-GLHSv1.asm",
        firmware_sha256="8631656ba2811c338c1d9aa34af145c19456c8d6f2df7a3d2f40c744fb709863",
        images=(
            _img("T-GLHS_t2_mtx_017_stock.tpl", "a8842d3256ef04943bda0931a4996ec785414becdece04f09cf9ed5eb77d490f"),
            _img("T-GLHS_t2_mtx_640_STGII.tpl", "b50d107c1b44b6b5fd1a0c5711de02a37298110b6a5d9380804fbfe0c49a5b8f"),
        ),
        quirks=("chem", "hash-expr"),
        checksum=NOT_APPLICABLE,
        gap="GAP: the T-GLHS zip ships NO released BIN. The v19 checksum model is NOT applied: this source has "
            "no ENDITM_ECUID or CHKFIX symbol and its own routine (`ChecksumLoop`, summing chip-ID ranges) was "
            "not traced (ticket 07), so the checksum is unchecked here. The image also starts at 0xA000, not "
            "0x8000, which the v19 memory map does not describe. Passing means: both tunes assemble, the reset "
            "vector is in ROM, and the build is deterministic.",
    ),
)


def platforms() -> tuple[str, ...]:
    return tuple(s.platform for s in GOLDEN_SETS)


def get(platform: str) -> GoldenSet:
    for s in GOLDEN_SETS:
        if s.platform == platform:
            return s
    raise KeyError(f"no golden set for platform {platform!r}; known: {', '.join(platforms())}")


def archive_sets() -> tuple[GoldenSet, ...]:
    """The sets whose fixtures come from the extracted archive (everything but the legacy v19 set)."""
    return tuple(s for s in GOLDEN_SETS if not s.legacy)


def missing_files(gset: GoldenSet, archive: Path | str | None = None) -> list[str]:
    """Names of the set's files that are not in `archive/<dirname>/` (all of them when the folder is absent)."""
    root = Path(archive) if archive is not None else archive_dir()
    return [name for name, _ in gset.files() if not (root / gset.dirname / name).is_file()]


def skip_reason(gset: GoldenSet, env=None) -> str | None:
    """Why a set cannot run here (None when it can): the archive fixtures are not extracted."""
    if gset.legacy:
        return None
    root = archive_dir(env)
    missing = missing_files(gset, root)
    if not missing:
        return None
    shown = ", ".join(missing[:3]) + (f" (+{len(missing) - 3} more)" if len(missing) > 3 else "")
    return (f"archive fixtures missing in {root / gset.dirname}: {shown}; "
            f"extract them with scripts/fetch_golden_archive.py")
