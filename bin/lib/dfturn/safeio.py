"""Safe regular-file I/O helpers (O_NOFOLLOW + O_NONBLOCK + S_ISREG)."""
from __future__ import annotations

import json
import os
import stat


def read_regular(path: str, limit: int | None = None) -> bytes | None:
    """Read up to `limit + 1` bytes from a regular file without following symlinks or blocking on FIFOs.

    Returns `None` if `path` does not exist, is a symlink, is not a regular file, or cannot be opened.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        chunks: list[bytes] = []
        total = 0
        cap = (limit + 1) if limit is not None else None
        while True:
            want = 65536 if cap is None else min(65536, cap - total)
            if want <= 0:
                break
            buf = os.read(fd, want)
            if not buf:
                break
            chunks.append(buf)
            total += len(buf)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _read_fd_capped(fd: int, limit: int) -> bytes | None:
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        chunks: list[bytes] = []
        total = 0
        cap = limit + 1
        while total < cap:
            want = min(65536, cap - total)
            buf = os.read(fd, want)
            if not buf:
                break
            chunks.append(buf)
            total += len(buf)
        data = b"".join(chunks)
        return None if len(data) > limit else data
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def read_regular_capped(path: str, limit: int) -> bytes | None:
    """Read a regular file up to `limit` bytes (O_NOFOLLOW + S_ISREG + pre-read fstat size cap)."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    return _read_fd_capped(fd, limit)


def read_json_regular(path: str, default=None, *, limit: int = 1024 * 1024):
    """Safely read and parse JSON from a regular file (O_NOFOLLOW + S_ISREG + size cap)."""
    raw = read_regular_capped(path, limit)
    if raw is None:
        return default
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return default


def open_dir_nofollow(path: str) -> int | None:
    """Open a directory without following symlinks (O_RDONLY | O_NOFOLLOW | O_DIRECTORY)."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            os.close(fd)
            return None
        return fd
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return None


def read_regular_at(dir_fd: int, name: str, limit: int) -> bytes | None:
    """Read a regular file inside `dir_fd` without following symlinks (O_NOFOLLOW + S_ISREG + pre-read size cap)."""
    if not name or "/" in name or name in (".", ".."):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError:
        return None
    return _read_fd_capped(fd, limit)
