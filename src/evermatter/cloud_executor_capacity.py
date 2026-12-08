"""Bounded admission for the protected executor's routes (contain-cloud-controller-compromise D4).

A route answers "busy" itself instead of queueing, so a fleet of workers cannot take another route's slots, and
one peer cannot take more than its share of a route's capacity.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import anyio


@contextmanager
def reserve_for_key(in_flight: dict[str, int], key: str, limit: int) -> Iterator[None]:
    held = in_flight.get(key, 0)
    if held >= limit:
        raise anyio.WouldBlock
    in_flight[key] = held + 1
    try:
        yield
    finally:
        if in_flight[key] == 1:
            del in_flight[key]
        else:
            in_flight[key] -= 1


@contextmanager
def reserve_capacity(capacity: anyio.CapacityLimiter) -> Iterator[None]:
    capacity.acquire_nowait()
    try:
        yield
    finally:
        capacity.release()
