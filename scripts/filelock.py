"""Exclusive and shared file locks that work on Unix and Windows."""
from __future__ import annotations

import os
from contextlib import contextmanager


@contextmanager
def locked(path, *, exclusive=True, blocking=True):
    """Hold a lock on ``path`` for the duration of the with-block.

    Raises BlockingIOError when ``blocking`` is false and the lock is held.
    """
    path = os.fspath(path)
    handle = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
            try:
                msvcrt.locking(handle.fileno(), mode, 1)
            except OSError as exc:
                raise BlockingIOError from exc
            try:
                yield handle
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            if not blocking:
                flags |= fcntl.LOCK_NB
            fcntl.flock(handle, flags)
            try:
                yield handle
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        handle.close()
