"""Tell a vault's background work that another process is serving a foreground request.

``foreground_activity`` answers for the threads of one process. The read door (``evermatter-door``) serves
requests in a process of its own, and the worker's background passes must still yield to them with no lag.
So the door holds a shared ``flock`` on the vault's foreground file for each request's whole flight and sets
the file's modification time when the request ends:

- the worker asks whether the flight is on with a non-blocking exclusive lock, which fails exactly while a
  holder exists; a door that dies frees its lock at once, so a flight never outlives its process;
- the worker asks when the last flight ended from the modification time.

One module serves every process: the door holds, and the worker and the process split's background processes
probe. Nothing here creates the file for a prober: no door has ever run when the file is missing.
"""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import runtime_state

if os.name != "nt":  # Windows has no fcntl, and no door either: `runtime_state.worker_directory` is None there.
    import fcntl


def _path(vault_root: os.PathLike[str] | str, runtime_dir: os.PathLike[str] | str | None, *, create: bool) -> Path | None:
    return runtime_state.vault_file(runtime_state.FOREGROUND_FILE, vault_root, runtime_dir, create=create)


@contextmanager
def flight(vault_root: os.PathLike[str] | str, runtime_dir: os.PathLike[str] | str) -> Iterator[None]:
    """Hold the vault's foreground file for one request: shared, from here until the block ends.

    On the way out the file's modification time is set before the lock is released, so a prober that finds no
    holder always reads the end of this flight. A file the door cannot open or lock leaves the request unmarked:
    background work then yields to the worker's own threads only, as it did before the door existed.
    """
    path = _path(vault_root, runtime_dir, create=True)
    descriptor = None
    try:
        if path is not None:
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            # Blocking, because a prober holds the lock exclusively for microseconds at a time.
            fcntl.flock(descriptor, fcntl.LOCK_SH)
    except OSError:
        if descriptor is not None:
            os.close(descriptor)
        descriptor = None
    try:
        yield
    finally:
        if descriptor is not None:
            # The time is named: the kernel's own for a file runs some milliseconds behind the clock that a prober reads.
            now = time.time_ns()
            with contextlib.suppress(OSError):
                os.utime(descriptor, ns=(now, now))
            os.close(descriptor)


def _probe(vault_root: os.PathLike[str] | str, runtime_dir: os.PathLike[str] | str | None) -> tuple[bool, float | None]:
    """(a flight is on, when the last one ended as a wall-clock time) for a vault the door has served."""
    path = _path(vault_root, runtime_dir, create=False)
    if path is None:
        return False, None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:
        return False, None
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True, None
        except OSError:
            return False, None
        return False, os.fstat(descriptor).st_mtime
    finally:
        os.close(descriptor)


def active(vault_root: os.PathLike[str] | str, runtime_dir: os.PathLike[str] | str | None = None) -> bool:
    """Whether another process holds a request's flight on this vault now."""
    return _probe(vault_root, runtime_dir)[0]


def idle_seconds(vault_root: os.PathLike[str] | str, runtime_dir: os.PathLike[str] | str | None = None) -> float | None:
    """Seconds since the last flight ended; 0.0 while one is on, None when no door has served this vault."""
    busy, ended = _probe(vault_root, runtime_dir)
    if busy:
        return 0.0
    return None if ended is None else max(0.0, time.time() - ended)


def since(
    vault_root: os.PathLike[str] | str, started: float, runtime_dir: os.PathLike[str] | str | None = None
) -> bool:
    """Whether a flight is on now, or ended after ``started`` (a ``time.monotonic()`` value)."""
    busy, ended = _probe(vault_root, runtime_dir)
    # `started` is monotonic and the file's time is wall-clock: compare the ages, which both clocks measure.
    return busy or (ended is not None and time.time() - ended <= time.monotonic() - started)
