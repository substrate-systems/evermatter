"""The two inputs of a save that no request carries, held equal for both twins: the clock and the random ids.

A save stamps the time and mints ids, and it stores hashes over both. With the two under control the stored
bytes, the hash columns and the chains of two twins are comparable as they are, so the comparison hides none
of them. The clock stands still within a step and moves by a fixed amount between steps. An id is derived
from the step, the product functions on the call stack and how often they have asked, so two threads that
race do not swap their ids unless they run the same functions.

A draw is controlled when the product is on its call stack. SQLite's own `randomblob` is not: `declared` names it.
"""

from __future__ import annotations

import hashlib
import os
import random
import sys
import threading
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from types import FrameType
from typing import Any, NamedTuple

import time_machine

START = datetime(2026, 3, 10, 9, 0, 0, 250_000, tzinfo=UTC)
# One second: enough to tell two steps apart in every stamp, and far below the writer lease's lifetime.
STEP = timedelta(seconds=1)
_PRODUCT = "evermatter"
#: The module that commits as another writer, and what a site says of a draw below it.
_BETWEEN, ANOTHER = f"{__package__}.between", "another writer"
#: The function that names the temporary of a file which a save places. Python's leaf calls it, and for the core the route.
_PLACES = "vault_store.binaries.relocated"


class Mint(NamedTuple):
    """One random value the product asked for: the step, the functions that asked, and the bytes they got."""

    step: str
    site: str
    value: bytes


def _site(frame: FrameType | None) -> str:
    """The product functions on the stack, innermost first; empty when the product is not on it.

    Each twin calls the other writer (`between`) from elsewhere, so a draw of that writer names no function above it. The
    same holds for the function that places a file (`_PLACES`).
    """
    names = []
    while frame is not None:
        module = frame.f_globals.get("__name__") or ""
        if module == _BETWEEN:
            names.append(ANOTHER)
            break
        if module == _PRODUCT or module.startswith(f"{_PRODUCT}."):
            names.append(f"{module.removeprefix(f'{_PRODUCT}.')}.{frame.f_code.co_qualname}")
            if names[-1] == _PLACES:
                break
        frame = frame.f_back
    return "<".join(names)


def is_taken(value: bytes) -> bool:
    """Whether another process stored this value in the current step. `served.Served` puts its own answer here."""
    return False


class Sources:
    """Controls the clock and the random ids of this process from ``__enter__`` on, for good.

    Enter it before the product is imported: a module may mint an id as it loads. ``first`` numbers the
    first step, so a process that goes on from another's vault starts later than that one ended.
    """

    def __init__(self, first: int = 0) -> None:
        self._number = first
        self._step = "start"
        self._asked: Counter[str] = Counter()
        self._lock = threading.Lock()
        self._mints: list[Mint] = []
        self._traveller: Any = None

    def __enter__(self) -> Sources:
        system, uuid4 = os.urandom, uuid.uuid4

        def controlled_bytes(size: int) -> bytes:
            return self._mint(sys._getframe(1), size) or system(size)

        def controlled_uuid4() -> uuid.UUID:
            minted = self._mint(sys._getframe(1), 16, uuid=True)
            return uuid.UUID(bytes=minted) if minted else uuid4()

        # `secrets` and `random.SystemRandom` draw through the second name.
        os.urandom = random._urandom = controlled_bytes
        uuid.uuid4 = controlled_uuid4
        self._traveller = time_machine.travel(START + self._number * STEP, tick=False).start()
        return self

    def __exit__(self, *_exc: object) -> None:
        """The process ends with its twin; nothing is put back under threads that still run."""

    @property
    def number(self) -> int:
        return self._number

    def step(self, name: str) -> None:
        """Begin the next step: the clock moves on, and ids are counted from the start under a new name."""
        with self._lock:
            self._number += 1
            self._step = f"{self._number}:{name}"
            self._asked.clear()
            self._mints.clear()
            self._traveller.shift(STEP)

    def minted(self) -> list[Mint]:
        """The random values the product asked for in this step."""
        with self._lock:
            return list(self._mints)

    def _drawn(self, site: str, size: int, uuid: bool) -> bytes:
        self._asked[site] += 1
        seed = f"{self._step}|{site}|{self._asked[site]}".encode()
        value = b"".join(
            hashlib.sha256(seed + block.to_bytes(4, "big")).digest() for block in range(size // 32 + 1)
        )[:size]
        if uuid:  # the version and the variant, as `uuid.uuid4` sets them
            value = value[:6] + bytes([value[6] & 0x0F | 0x40, value[7], value[8] & 0x3F | 0x80]) + value[9:]
        return value

    def _mint(self, frame: FrameType, size: int, *, uuid: bool = False) -> bytes | None:
        site = _site(frame)
        if not site:
            return None
        with self._lock:
            value = self._drawn(site, size, uuid)
            while is_taken(value):
                value = self._drawn(site, size, uuid)
            self._mints.append(Mint(self._step, site, value))
            return value
