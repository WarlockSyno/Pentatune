"""Low-priority review leftovers (ticket 31). Fixture-free: fake ports, tmp files, no clocks."""
import json
import logging
import os

import pytest

from tsmec import ostrich as ost
from tsmec.cal import history
from tsmec.cal.tabletools import parse_number
from tsmec.fsutil import atomic_write
from tsmec.logger.protocol import SmecLink
from tsmec.ostrich import Ostrich, OstrichError

from test_hardware_paths import FlakyPort, _changed, _Sync


# ----- LiveSync.push partial flag -----
def test_push_first_chunk_lost_in_a_long_run_is_a_plain_error():
    port = FlakyPort(drop={b"W": {1}})
    sync = _Sync(Ostrich(port), bytes(0x8000), _changed(600))     # three chunks, the first never ACKed
    with pytest.raises(OstrichError) as ei:
        sync.push()
    assert not isinstance(ei.value, ost.PushError)
    assert sync.bytes_sent == 0


def test_push_second_chunk_lost_is_a_push_error_and_counts_the_first():
    port = FlakyPort(drop={b"W": {2}})
    sync = _Sync(Ostrich(port), bytes(0x8000), _changed(600))
    with pytest.raises(ost.PushError, match="code 53"):
        sync.push()
    assert sync.bytes_sent == ost.SMALL_MAX


def test_push_acked_but_verify_failed_single_chunk_is_a_push_error(monkeypatch):
    port = FlakyPort()
    dev = Ostrich(port)
    real_read = dev.read
    monkeypatch.setattr(dev, "read", lambda a, n: bytes(n) if n == 100 else real_read(a, n))
    sync = _Sync(dev, bytes(0x8000), _changed(100))
    with pytest.raises(ost.PushError, match="verify failed"):
        sync.push()


# ----- atomic_write -----
def test_atomic_write_fsyncs_the_directory(tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("directory fsync is POSIX only")
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(os.fstat(fd).st_mode), real(fd)))
    atomic_write(tmp_path / "a.txt", "x")
    import stat
    assert any(stat.S_ISDIR(m) for m in synced)


def test_atomic_write_removes_old_stranded_temp_files_of_the_same_name(tmp_path):
    target = tmp_path / "tune.mpt"
    old = tmp_path / ".tune.mpt.deadbeef.tmp"
    fresh = tmp_path / ".tune.mpt.cafef00d.tmp"
    other = tmp_path / ".other.mpt.deadbeef.tmp"
    for p in (old, fresh, other):
        p.write_text("x")
    os.utime(old, (1, 1))
    os.utime(other, (1, 1))
    atomic_write(target, "new")
    assert target.read_text() == "new"
    assert not old.exists()          # stranded by a hard kill long ago
    assert fresh.exists()            # could be another writer's in-flight file
    assert other.exists()            # a different file's


# ----- parse_number -----
@pytest.mark.parametrize("s", ["1_0", "1_000.5", "-1_0", "1__0", "_1"])
def test_parse_number_rejects_underscores(s):
    with pytest.raises(ValueError):
        parse_number(s)


# ----- history index -----
def test_history_index_with_non_dict_entries_is_corrupt(tmp_path):
    tune = tmp_path / "t.mpt"
    tune.write_bytes(b"one")
    assert history.save_disk(tune, "first") is not None
    idx = history.folder(tune) / "index.json"
    idx.write_text(json.dumps({"a.mpt": 5, "b.mpt": ["x"]}))
    assert len(history.snapshots(tune)) == 1               # lists without crashing
    tune.write_bytes(b"two")
    assert history.save_disk(tune, "second") is not None   # the save moves the bad index aside
    assert (history.folder(tune) / "index.json.bad").exists()
    assert len(history.snapshots(tune)) == 2


# ----- swallowed close errors are logged -----
class _DeadPort:
    baudrate = 0

    def write(self, b):
        raise OSError("cable gone")

    def read(self, n):
        return b""

    def reset_input_buffer(self):
        pass


def test_smeclink_close_logs_the_swallowed_error(caplog):
    link = SmecLink(_DeadPort(), settle=0)
    link.fast = True
    with caplog.at_level(logging.DEBUG, logger="tsmec.logger.protocol"):
        link.close()
    assert link.fast is False
    assert any("cable gone" in r.getMessage() or r.exc_info for r in caplog.records)
