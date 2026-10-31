"""Windows-path behaviours from the 2026-10-22 review (ticket 15), prepared for
windows-latest. The file-lock tests run only on Windows: the open question is
os.replace against a file another program holds open without FILE_SHARE_DELETE —
the save must fail as a caught OSError, keep the original intact and leave no
temp file behind. POSIX does not block os.replace for a held-open file, so those
skip there; the POSIX equivalents stay in test_protect_tune.py. The run_tool
decode behaviour is asserted on every platform."""
import subprocess
import sys

import pytest

from tsmec.fsutil import atomic_write
from tsmec import proc

WIN_ONLY = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows file-locking semantics"
)


@WIN_ONLY
def test_atomic_write_reports_failure_when_the_target_is_held_open(tmp_path):
    """An editor holding the tune open (no FILE_SHARE_DELETE) must make the
    save fail as OSError, leave the original bytes intact and leave no temp
    file behind."""
    target = tmp_path / "tune.bin"
    target.write_bytes(b"original")
    with open(target, "rb") as held:          # no FILE_SHARE_DELETE on Windows
        with pytest.raises(OSError):
            atomic_write(target, b"edited")
        assert held.read() == b"original"     # while the handle is still open
    assert target.read_bytes() == b"original"
    leftovers = [p.name for p in tmp_path.iterdir() if p.name != "tune.bin"]
    assert leftovers == []


@WIN_ONLY
def test_atomic_write_succeeds_when_nothing_holds_the_target(tmp_path):
    """The control: without a holder the save replaces cleanly."""
    target = tmp_path / "tune.bin"
    target.write_bytes(b"original")
    atomic_write(target, b"edited")
    assert target.read_bytes() == b"edited"


def test_run_tool_decodes_non_utf8_output_with_replacement():
    """A tool printing a byte the UTF-8 decoder cannot read must not raise:
    the output comes back with the replacement character (proc.run_tool decodes
    as UTF-8 with errors='replace')."""
    done = proc.run_tool(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ab\\xffcd')"]
    )
    assert done.returncode == 0
    assert done.stdout == "ab\ufffdcd"


@WIN_ONLY
def test_run_tool_sets_create_no_window_on_windows():
    """A windowed build must not flash a console per tool call: the creation
    flags carry CREATE_NO_WINDOW (0 off Windows)."""
    assert proc.NO_WINDOW == getattr(subprocess, "CREATE_NO_WINDOW", None)
