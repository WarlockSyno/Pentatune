"""ASxxxx build edge cases (ticket 29): warnings-only runs, stale-file cleanup. Fake tools, plus real
as6811/aslink when installed (skipped visibly, with the reason, when not). No clocks, no private files."""
import shutil
from pathlib import Path

import pytest

from tsmec.build import pipeline

from test_hardware_paths import FakeAsx, asx  # noqa: F401  (asx is a fixture)

HAVE_REAL = shutil.which("as6811") is not None and shutil.which("aslink") is not None
needs_real = pytest.mark.skipif(not HAVE_REAL, reason="SKIPPED: as6811/aslink not on PATH (see docs/development.md, ASxxxx)")

WARN = "?ASlink-Warning-Fake non-fatal link warning in module "


def test_link_warning_only_run_with_nonzero_exit_is_a_success(asx):  # noqa: F811
    out, install = asx
    install(link_rc=2, link_text=WARN, s19_despite_rc=True)
    image, _ = pipeline._assemble_asxxxx(out, None)
    assert image[:3] == b"\x01\x02\x03"
    assert "Warning" in (out / "link.log").read_text()


def test_link_nonzero_exit_with_an_error_line_still_fails_even_next_to_warnings(asx):  # noqa: F811
    out, install = asx
    install(link_rc=2, link_text=WARN + "\n?ASlink-Error-Undefined External")
    with pytest.raises(pipeline.BuildError, match="Undefined External"):
        pipeline._assemble_asxxxx(out, None)


def test_link_nonzero_exit_with_no_diagnostic_at_all_fails(asx):  # noqa: F811
    out, install = asx
    install(link_rc=3, link_text="")
    with pytest.raises(pipeline.BuildError, match="aslink exit code 3"):
        pipeline._assemble_asxxxx(out, None)


def test_link_error_line_with_a_zero_exit_fails(asx):  # noqa: F811
    out, install = asx
    install(link_rc=0, link_text="?ASlink-Error-Something broke")
    with pytest.raises(pipeline.BuildError, match="Something broke"):
        pipeline._assemble_asxxxx(out, None)


def test_unremovable_stale_file_is_a_build_error_not_a_raw_oserror(asx, monkeypatch):  # noqa: F811
    out, install = asx
    install()
    real = Path.unlink

    def deny(self, *a, **k):
        if self.name == "smec.rel":
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", deny)
    with pytest.raises(pipeline.BuildError, match="smec.rel"):
        pipeline._assemble_asxxxx(out, None)


def test_stale_map_sym_and_link_log_are_removed_before_the_build(asx):  # noqa: F811
    out, install = asx
    install(as_rc=1)
    for n in ("smec.map", "smec.sym", "link.log"):
        (out / n).write_text("STALE")
    with pytest.raises(pipeline.BuildError):
        pipeline._assemble_asxxxx(out, None)
    assert [n for n in ("smec.map", "smec.sym", "link.log") if (out / n).exists()] == []


# ----- the real tools -----
SRC = (".area\tCODE (ABS)\n.globl\tnowhere\n.org\t0x8000\nstart:\tldaa\t#1\n\tjsr\tnowhere\n\trts\n"
       ".org\t0xFFFE\n.word\tstart\n")


@needs_real
def test_real_tools_unresolved_global_is_a_build_error(tmp_path):
    (tmp_path / "smec.asm").write_text(SRC)
    with pytest.raises(pipeline.BuildError, match="Undefined"):
        pipeline._assemble_asxxxx(tmp_path, None)       # aslink only warns (exit 2) but writes a jsr $0000
    assert "Warning" in (tmp_path / "link.log").read_text()


def test_asx_failed_undefined_warning_fails_but_other_warnings_pass():
    assert pipeline._asx_failed(2, "?ASlink-Warning-Undefined Global ext referenced by module m")
    assert not pipeline._asx_failed(2, "?ASlink-Warning-Something harmless")
    assert not pipeline._asx_failed(0, "")


@needs_real
def test_real_tools_clean_build_and_mnemonic_error(tmp_path):
    (tmp_path / "smec.asm").write_text(SRC.replace("\tjsr\tnowhere\n", "").replace(".globl\tnowhere\n", ""))
    image, _ = pipeline._assemble_asxxxx(tmp_path, None)
    assert image[0] == 0x86
    (tmp_path / "smec.asm").write_text(SRC.replace("ldaa", "bogus"))
    with pytest.raises(pipeline.BuildError, match="as6811"):
        pipeline._assemble_asxxxx(tmp_path, None)
