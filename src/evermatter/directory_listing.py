"""List a directory held open by descriptor through a fresh open of it.

Listing through the held descriptor, or a dup of it, reuses that descriptor's read position. POSIX leaves
unspecified whether such a listing sees entries created after the position was last rewound, and btrfs does
not: a file this process just created goes unseen, and a census that expects it reports the folder changed.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator

_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
# Carried from the held descriptor: a caller that opened with O_NOATIME checks that listing left the access time alone.
_KEPT_FLAGS = getattr(os, "O_NOATIME", 0)
if _KEPT_FLAGS:  # O_NOATIME exists only on Linux, which has fcntl; Windows has neither.
    import fcntl


@contextlib.contextmanager
def scan(descriptor: int) -> Iterator[Iterator[os.DirEntry[str]]]:
    """`os.scandir` over the directory `descriptor` holds, read through its own open file description."""
    kept = fcntl.fcntl(descriptor, fcntl.F_GETFL) & _KEPT_FLAGS if _KEPT_FLAGS else 0
    fresh = os.open(".", _FLAGS | kept, dir_fd=descriptor)
    try:
        with os.scandir(fresh) as entries:
            yield entries
    finally:
        os.close(fresh)


def names(descriptor: int) -> list[str]:
    """`os.listdir` of the directory `descriptor` holds, read through its own open file description."""
    with scan(descriptor) as entries:
        return [entry.name for entry in entries]
