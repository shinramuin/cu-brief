"""Exclusive file locks released automatically when the handle closes."""

import os

__all__ = ["LOCK_EX", "LOCK_NB", "flock"]

if os.name == "nt":
    import errno
    import msvcrt
    import time

    LOCK_EX = 1
    LOCK_NB = 2

    def flock(handle, flags):
        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EDEADLK):
                    raise
                if flags & LOCK_NB:
                    raise BlockingIOError("Source busy") from exc
                time.sleep(0.1)
else:
    from fcntl import LOCK_EX, LOCK_NB, flock
