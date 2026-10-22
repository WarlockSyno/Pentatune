"""Small file helpers shared by everything that writes the user's own files."""
from __future__ import annotations

import os
import uuid
from pathlib import Path


def atomic_write(path: str | os.PathLike, data: bytes | str, *, encoding: str = "utf-8") -> None:
    """Replace `path` with `data` all at once: write a temp file in the same folder, flush and fsync it,
    then os.replace it over the target. A crash, full disk or permission error leaves the old file whole
    (and the temp file removed). `str` data is encoded with `encoding` and written as is: no newline
    translation, so a tune keeps its own line endings. Raises OSError on failure."""
    target = Path(os.path.realpath(path))        # write through a symlink instead of replacing it
    if isinstance(data, str):
        data = data.encode(encoding)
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
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
