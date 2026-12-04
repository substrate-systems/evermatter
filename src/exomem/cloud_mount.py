"""Check the exact Linux mount instance held by an open directory."""

from __future__ import annotations

import ctypes
import os
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

# Linux UAPI stat.h and fcntl.h fix the statx output layout and these flags.
_AT_EMPTY_PATH = 0x1000
_STATX_MNT_ID = 0x1000
_STATX_MNT_ID_UNIQUE = 0x4000
_STATX_ATTR_MOUNT_ROOT = 0x2000
_STATX_SIZE = 256
_STATX_ATTRIBUTES_OFFSET = 0x08
_STATX_ATTRIBUTES_MASK_OFFSET = 0x38
_STATX_MOUNT_ID_OFFSET = 0x90


def _uint64(value: str) -> str:
    if int(value) > (1 << 64) - 1:
        raise ValueError("the mount field exceeds uint64")
    return value


# The wire uses canonical decimal for fields that can exceed JavaScript's safe integer range.
_KernelId = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,19}$"), AfterValidator(_uint64)]


def _statx(descriptor: int, mask: int) -> bytes:
    libc = ctypes.CDLL(None, use_errno=True)
    statx = getattr(libc, "statx", None)
    if statx is None:
        raise OSError("the runtime cannot read mount identity")
    statx.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p)
    statx.restype = ctypes.c_int
    data = ctypes.create_string_buffer(_STATX_SIZE)
    if statx(descriptor, b"", _AT_EMPTY_PATH, mask, data) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))
    if not struct.unpack_from("=I", data)[0] & mask:
        raise OSError("the kernel did not return the requested mount identity")
    return bytes(data)


def mountinfo_identity(descriptor: int) -> tuple[int, bool]:
    """The ID that /proc/<pid>/mountinfo lists for this descriptor's mount, and whether it is that mount's root.

    The kernel can reuse this ID within a boot. Use it only to find the mountinfo line of a descriptor
    that is open now, never as the mount's identity.
    """
    data = _statx(descriptor, _STATX_MNT_ID)
    attributes = struct.unpack_from("=Q", data, _STATX_ATTRIBUTES_OFFSET)[0]
    if not struct.unpack_from("=Q", data, _STATX_ATTRIBUTES_MASK_OFFSET)[0] & _STATX_ATTR_MOUNT_ROOT:
        raise OSError("the kernel cannot say whether this directory is a mount root")
    return struct.unpack_from("=Q", data, _STATX_MOUNT_ID_OFFSET)[0], bool(attributes & _STATX_ATTR_MOUNT_ROOT)


class MountFingerprint(BaseModel):
    """The parts of a node's mount observation that its worker can measure."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    mount_id: _KernelId
    device_major: Annotated[int, Field(ge=0)]
    device_minor: Annotated[int, Field(ge=0)]
    inode: _KernelId
    read_only: bool

    @classmethod
    def from_fd(cls, descriptor: int) -> MountFingerprint:
        data = _statx(descriptor, _STATX_MNT_ID_UNIQUE)
        stat = os.fstat(descriptor)
        return cls(
            mount_id=str(struct.unpack_from("=Q", data, _STATX_MOUNT_ID_OFFSET)[0]),
            device_major=os.major(stat.st_dev),
            device_minor=os.minor(stat.st_dev),
            inode=str(stat.st_ino),
            read_only=bool(os.fstatvfs(descriptor).f_flag & os.ST_RDONLY),
        )


@contextmanager
def open_verified_mount(path: Path, expected: MountFingerprint) -> Iterator[int]:
    """Keep the same directory open for the operation that uses this observation."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if MountFingerprint.from_fd(descriptor) != expected:
            raise OSError("the open directory does not match the authorised mount")
        yield descriptor
    finally:
        os.close(descriptor)


def sync_mount(descriptor: int) -> None:
    """Make staged data durable on this volume before changing the live directories."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syncfs(descriptor) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))
