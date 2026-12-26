"""The save token shared by the Python writer and the save core."""

from __future__ import annotations

import os
import time
import uuid


def new_token() -> str:
    """A save's token: a UUIDv7 in hexadecimal. It starts with its time, by which the core prunes the outcome rows."""
    made = (time.time_ns() // 1_000_000) << 80 | int.from_bytes(os.urandom(10), "big")
    return uuid.UUID(int=made & ~(0xF << 76 | 0x3 << 62) | 0x7 << 76 | 0x2 << 62).hex
