"""Safe regular-file I/O helpers (O_NOFOLLOW + O_NONBLOCK + S_ISREG)."""
from __future__ import annotations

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
