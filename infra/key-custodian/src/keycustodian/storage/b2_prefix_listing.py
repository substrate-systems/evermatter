"""List all current versions in disjoint native B2 name ranges."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterator
from concurrent.futures import FIRST_COMPLETED, Executor, Future, wait
from typing import Any

Page = list[dict[str, Any]]
ListNames = Callable[[str, str | None], Iterator[Page]]
# Cloud backups use this bucket prefix and one directory per cell.
CELLS = "cells/"
# Bound the number of decoded pages held by the small lock jobs.
MAX_PREFIX_PAGES = 8


class InvalidPartition(ValueError):
    """A delimiter response cannot establish the partition's coverage."""


def _partitions(list_names: ListNames, root: str = "") -> Iterator[Page | str]:
    previous = ""
    for page in list_names(root, "/"):
        direct: Page = []
        children: list[str] = []
        invalid: str | None = None
        for entry in page:
            if not isinstance(entry, dict):
                invalid = "invalid delimiter result"
                break
            name, action = entry.get("fileName"), entry.get("action")
            if not isinstance(name, str) or not name or not name.startswith(root) or name < previous:
                invalid = "name outside its delimiter scope"
                break
            relative = name[len(root):]
            nested = bool(relative) and relative.endswith("/")
            if not isinstance(action, str) or "/" in relative[:-1] or (action == "folder" and not nested):
                invalid = "invalid delimiter result"
                break
            if nested:
                # The flat child listing also includes an object whose name is the prefix itself.
                if name != previous:
                    children.append(name)
            elif name == previous:
                invalid = "current name listed twice"
                break
            else:
                direct.append(entry)
            previous = name
        if direct:
            yield direct
        if invalid is not None:
            raise InvalidPartition(invalid)
        for child in children:
            if child == CELLS:
                yield from _partitions(list_names, CELLS)
            else:
                yield child


def _leaf_pages(list_names: ListNames, prefix: str) -> Iterator[Page]:
    previous = ""
    for page in list_names(prefix, None):
        for index, entry in enumerate(page):
            name = entry.get("fileName") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name.startswith(prefix) or name <= previous or entry.get("action") == "folder":
                if index:
                    # Preserve valid observations before marking this partition incomplete.
                    yield page[:index]
                raise InvalidPartition("invalid current name in a prefix")
            previous = name
        yield page


def parallel_current_pages(list_names: ListNames, pool: Executor, slots: int) -> Generator[Page, None, None]:
    """Keep up to one page per active prefix and one request in flight for each prefix."""
    if slots < 1:
        raise ValueError("prefix listing requires a positive slot count")
    partitions = _partitions(list_names)
    pending: dict[Future[Page | None], Iterator[Page]] = {}
    source_ended = False
    try:
        while pending or not source_ended:
            while not source_ended and len(pending) < slots:
                part = next(partitions, None)
                if part is None:
                    source_ended = True
                elif isinstance(part, str):
                    pages = _leaf_pages(list_names, part)
                    pending[pool.submit(next, pages, None)] = pages
                else:
                    yield part
            if pending:
                completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in completed:
                    pages = pending.pop(future)
                    page = future.result()
                    if page is not None:
                        yield page
                        pending[pool.submit(next, pages, None)] = pages
    finally:
        for future in pending:
            future.cancel()
