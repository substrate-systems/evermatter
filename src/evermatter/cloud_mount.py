"""Check that an open directory is the root of its own, correctly moded Linux mount."""

from __future__ import annotations

import ctypes
import os
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Linux UAPI stat.h and fcntl.h fix the statx output layout and these flags.
_AT_EMPTY_PATH = 0x1000
_STATX_MNT_ID = 0x1000
_STATX_ATTR_MOUNT_ROOT = 0x2000
_STATX_SIZE = 256
_STATX_ATTRIBUTES_OFFSET = 0x08
_STATX_ATTRIBUTES_MASK_OFFSET = 0x38


def _is_mount_root(descriptor: int) -> bool:
    """Whether the descriptor's directory is the root of a mount, as the kernel says; an old kernel raises."""
    libc = ctypes.CDLL(None, use_errno=True)
    statx = getattr(libc, "statx", None)
    if statx is None:
        raise OSError("the runtime cannot read mount identity")
    statx.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p)
    statx.restype = ctypes.c_int
    data = ctypes.create_string_buffer(_STATX_SIZE)
    if statx(descriptor, b"", _AT_EMPTY_PATH, _STATX_MNT_ID, data) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))
    if not struct.unpack_from("=Q", data, _STATX_ATTRIBUTES_MASK_OFFSET)[0] & _STATX_ATTR_MOUNT_ROOT:
        raise OSError("the kernel cannot say whether this directory is a mount root")
    return bool(struct.unpack_from("=Q", data, _STATX_ATTRIBUTES_OFFSET)[0] & _STATX_ATTR_MOUNT_ROOT)


@contextmanager
def open_mount_root(path: Path, *, read_only: bool) -> Iterator[int]:
    """Keep one directory open, after proving it is the root of a mount of the mode the caller needs.

    The executor read the Pod-to-disk chain from the Kubernetes API; this check only proves that the path is
    a volume mount and not a directory of the container's own filesystem. One descriptor serves the whole
    operation, so every later step acts on the directory that was checked.
    """
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not _is_mount_root(descriptor):
            raise OSError("the directory is not the root of its own mount")
        if bool(os.fstatvfs(descriptor).f_flag & os.ST_RDONLY) != read_only:
            raise OSError("the mount does not have the required read-only mode")
        yield descriptor
    finally:
        os.close(descriptor)


def sync_mount(descriptor: int) -> None:
    """Make staged data durable on this volume before changing the live directories."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syncfs(descriptor) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))
