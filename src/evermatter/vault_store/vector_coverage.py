"""Which stored pages cannot be found by meaning yet, and how many: one reading for every reader that says so.

A saved page is found by its words at once and by its meaning once the drain has made its vector (`vectors`). Search
ranks a page that waits by its words and names the number of such pages, and a view of an import shows how far it is.
Both ask here, so both mean the same pages.

A page waits when its stored bytes have no current vector and the drain will still make one. Three kinds of page
have no current vector and do not wait: one that the vector index leaves out by its name, one that the drain settled
without a vector (its stamp proves that, so it counts as ready), and one whose encoding failed for good.

Unknown is None, never 0: a file-mode vault, embeddings that are off, a store that cannot be read, and a whole
library whose first pass has not ended, where the sidecar cannot name a page that it has no rows for.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

from ..embedding_index import StoreStamp
from . import read, vectors

log = logging.getLogger(__name__)

#: Failed attempts on the same bytes after which a page no longer waits. The drain goes on retrying a page that it
#: did not park, so without a bound such a page would be reported as "still being indexed" for good.
FAILED_ATTEMPTS = 3


@dataclass(frozen=True, slots=True)
class Unready:
    """The stored pages without a current vector: those the drain will still encode, and those it could not."""

    waiting: frozenset[str] = frozenset()
    failed: frozenset[str] = frozenset()


def unready(vault_root: Path, paths: Collection[str] | None = None) -> Unready | None:
    """The unready pages among `paths`, or in the whole library when None; None when that is unknown.

    It costs what is unready, not what the library holds: the drain's cursor says which pages can have changed.
    Without a usable cursor each of `paths` is compared with its stamp, so a caller on a search's path then passes
    few of them.
    """
    from .. import embeddings

    if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
        return None
    try:
        if not vectors.in_store_mode(vault_root):
            return None
        index = embeddings.get_embedding_index(vault_root)
        withheld = vectors.withheld(vault_root, index)
        if withheld.everything:
            return None
        with index.store_record() as record, read.snapshot(vault_root) as view:
            suspects: Iterable[str]
            if vectors._followed_seq(view, vectors.current_cursor(record)) is not None:
                suspects = withheld.paths if paths is None else withheld.paths.intersection(paths)
            elif paths is None:
                return None
            else:
                suspects = paths
            named = [path for path in suspects if vectors.embeddable(path)]
            if not named:
                return Unready()
            pages = view.page_metas(named)
            stamps = record.stamps(pages)
            failing = record.failed_bytes(FAILED_ATTEMPTS)
    except Exception:  # noqa: BLE001 - `vectors.withheld` logs an unreadable store; a count is never guessed
        log.debug("vector coverage unavailable", exc_info=True)
        return None
    waiting, failed = set(), set()
    for path, meta in pages.items():
        if vectors.proves_page(stamps.get(path), meta):
            continue
        # A failure counts against the bytes that failed: an edit since then waits for a new attempt.
        gave_up = path in failing and vectors.proves_page(StoreStamp(failing[path], 0), meta)
        (failed if gave_up else waiting).add(path)
    return Unready(frozenset(waiting), frozenset(failed))


def by_meaning(vault_root: Path, paths: Collection[str] | None = None) -> dict[str, int] | None:
    """How many of the stored pages in `paths`, or in the whole library, can be found by meaning; None when unknown.

    `ready` and `waiting` do not add up to `total` when the encoding of a page failed for good. The numbers cover
    every page, so only a caller from whom nothing is withheld may receive them (`egress.caller_restricted`).
    """
    found = unready(vault_root, paths)
    if found is None:
        return None
    try:
        with read.snapshot(vault_root) as view:
            held = view.page_paths() if paths is None else view.held_pages(paths)
    except Exception:  # noqa: BLE001 - a store that stopped answering has no count
        log.debug("vector coverage unavailable", exc_info=True)
        return None
    pages = {path for path in held if vectors.embeddable(path)}
    waiting, failed = len(found.waiting & pages), len(found.failed & pages)
    return {"ready": len(pages) - waiting - failed, "waiting": waiting, "total": len(pages)}
