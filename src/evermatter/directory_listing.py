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


@contextlib.contextmanager
def scan(descriptor: int) -> Iterator[Iterator[os.DirEntry[str]]]:
    """`os.scandir` over the directory `descriptor` holds, read through its own open file description."""
    fresh = os.open(".", _FLAGS, dir_fd=descriptor)
    try:
        with os.scandir(fresh) as entries:
            yield entries
    finally:
        os.close(fresh)


def names(descriptor: int) -> list[str]:
    """`os.listdir` of the directory `descriptor` holds, read through its own open file description."""
    with scan(descriptor) as entries:
        return [entry.name for entry in entries]
