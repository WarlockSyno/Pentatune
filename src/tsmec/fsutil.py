"""Small file helpers shared by everything that writes the user's own files."""
from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

STALE_TMP_SECONDS = 60      # a temp file this old is a hard-killed writer's leftover, not one in flight


def _sweep_stale_tmp(target: Path) -> None:
    """Remove `.name.xxxxxxxx.tmp` files a hard kill stranded next to `target`. Only ones older than
    STALE_TMP_SECONDS go, so another process's in-flight write is never pulled out from under it."""
    now = time.time()
    try:
        names = os.listdir(target.parent)
    except OSError:
        return
    prefix = f".{target.name}."
    for n in names:
        mid = n[len(prefix):-4]
        if n.startswith(prefix) and n.endswith(".tmp") and len(mid) == 8 and all(c in "0123456789abcdef" for c in mid):
            p = target.parent / n
            try:
                if now - p.stat().st_mtime > STALE_TMP_SECONDS:
                    p.unlink()
            except OSError:
                pass


def atomic_write(path: str | os.PathLike, data: bytes | str, *, encoding: str = "utf-8") -> None:
    """Replace `path` with `data` all at once: write a temp file in the same folder, flush and fsync it,
    then os.replace it over the target. A crash, full disk or permission error leaves the old file whole
    (and the temp file removed). `str` data is encoded with `encoding` and written as is: no newline
    translation, so a tune keeps its own line endings. Raises OSError on failure.

    On POSIX the folder is fsynced after the replace so the rename itself survives a power cut. Limits: the
    target is replaced by a new file, so a hard link to it keeps the old content, and ACLs and ownership are
    not carried over (only the permission bits are). Stale temp files left by a hard kill are swept on the
    next save of the same file."""
    target = Path(os.path.realpath(path))        # write through a symlink instead of replacing it
    if isinstance(data, str):
        data = data.encode(encoding)
    _sweep_stale_tmp(target)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o666)                # the umask gives the usual permissions
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, target.stat().st_mode & 0o7777)   # keep the existing file's permissions
        except OSError:
            pass
        os.replace(tmp, target)
        _fsync_dir(target.parent)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _fsync_dir(folder: Path) -> None:
    """Best effort: flush a folder's entries (POSIX). Windows cannot open a folder, so it is skipped."""
    if os.name != "posix":
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
