"""What the suggested-links list measured on each page, kept between its reads.

The list orders every page by its links before it proposes any, so each read of a large vault interpreted every
page again. A page's measurement follows from its stored summary, its type and the definitions that interpret it.
This module keeps it for as long as those stay equal, in memory only.

A reader asks its own admission for a page before it takes the page's measurement from here. A page that a private
instance interprets is never kept, and neither is a page whose status label only a registry can class.
"""

from __future__ import annotations

import threading
from collections.abc import Collection
from pathlib import Path
from typing import NamedTuple


class PageMeasure(NamedTuple):
    """One live page's place in the list, and the coverage counters that it raises by a number."""

    #: None for a page whose definitions are not available: it is counted and never listed.
    priority: int | None
    counts: tuple[tuple[str, int], ...]


class Kept(NamedTuple):
    #: The page's stored summary and type (`source_key`).
    source: tuple[str | None, int, int]
    #: None for a page that is not live, which the list leaves out.
    measure: PageMeasure | None


_LOCK = threading.Lock()
#: For each vault, the definitions of the measurements and the measurements by page. A read replaces the whole entry.
_KEPT: dict[str, tuple[tuple, dict[str, Kept]]] = {}
_VAULTS = 4


def source_key(metadata: str, page_type: str | None) -> tuple[str | None, int, int]:
    """What tells one state of a page from its next, in this process alone.

    Python's own string hash, because `hashlib` gives up the interpreter lock for a text of this size, and beside a
    busy thread a list then waits for it once a page.
    """
    return page_type, len(metadata), hash(metadata)


def kept(root: Path, dependency: tuple) -> dict[str, Kept]:
    """The measurements taken under `dependency`; none after any definition changed. The caller must not change it."""
    with _LOCK:
        entry = _KEPT.get(str(root))
    return entry[1] if entry is not None and entry[0] == dependency else {}


def keep(root: Path, dependency: tuple, measures: dict[str, Kept], pages: Collection[str]) -> None:
    """Add one read's new measurements, and drop every page that is not in `pages`."""
    with _LOCK:
        entry = _KEPT.pop(str(root), None)
        held = entry[1] if entry is not None and entry[0] == dependency else {}
        _KEPT[str(root)] = (dependency, {path: value for path, value in {**held, **measures}.items() if path in pages})
        while len(_KEPT) > _VAULTS:
            del _KEPT[next(iter(_KEPT))]


def clear() -> None:
    with _LOCK:
        _KEPT.clear()
