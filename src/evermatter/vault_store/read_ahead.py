"""Rows that a search is about to read, fetched into memory by several readers at once.

One statement reads its table pages from disk one after the other. A page that saves have moved about in the
file has its rows far apart, so a search that finds little of the store in memory waits for the disk again and
again. The readers here run beside the search's own statement, each over a part of the same keys. They return
nothing: the search reads its own rows, in its own snapshot and through its own views, and only finds them in
memory. So a reader that fails, comes late or sees a newer commit changes no answer.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..collection_store import connection, runtime
from ..governance import trusted_views

log = logging.getLogger(__name__)

READERS = connection.AheadPool.IDLE_PER_CLASS
#: Fewer keys than this are read as fast by the statement alone.
MIN_KEYS = 8

#: `length` reads a text to its end, which brings the pages it lies on into memory. Each statement returns only
#: totals, and `_read` drops them. ``{pages}``, ``{nodes}`` and ``{edges}`` stand for the connection's trusted views.
RANKING_ROWS = (
    "SELECT total(length(p.ranking_json) + length(p.eligibility_view_json)), total(length(q.ranking_json)) "
    "FROM json_each(?) k CROSS JOIN {pages} p ON p.path = k.value LEFT JOIN {pages} q ON q.path = p.emitted_parent_path"
)
#: The caller adds its own condition on the edge ``e``, so a reader fetches no edge that the search leaves out.
GRAPH_EDGES = tuple(
    "SELECT total(length(e.metadata)), total(length(n.path)) FROM json_each(?) k "
    f"CROSS JOIN {{edges}} e ON e.{near} = k.value CROSS JOIN {{nodes}} n ON n.node_key = e.{far}"
    for near, far in (("src_key", "dst_key"), ("dst_key", "src_key"))
)

_EXECUTOR = ThreadPoolExecutor(READERS, thread_name_prefix="evermatter-read-ahead")
_LOCK = threading.Lock()
_running = 0
_reported: set[str] = set()


def start(vault_root: Path, keys: Collection[str], *statements: str) -> None:
    """Read what ``statements`` reach from ``keys``, in parallel, and return at once.

    Nothing happens outside a serving process, whose writer keeps the readers open, and while an earlier call
    still reads: a second search then reads by itself, so the readers never queue behind each other.
    """
    global _running
    if len(keys) < MIN_KEYS:
        return
    pool = runtime.ahead_pool(vault_root, connection.store_path(vault_root))
    if pool is None:
        return
    ordered = sorted(keys)
    parts = [part for index in range(READERS) if (part := ordered[index::READERS])]
    with _LOCK:
        if _running:
            return
        _running = len(parts)
    submitted = 0
    try:
        for part in parts:
            _EXECUTOR.submit(_read, pool, statements, part)
            submitted += 1
    except RuntimeError:  # the interpreter is shutting down
        _finished(len(parts) - submitted)


def _read(pool: connection.ReaderPool, statements: tuple[str, ...], part: list[str]) -> None:
    try:
        with pool.lend(head=False) as reader:
            views = {
                name: trusted_views.source(reader, table)
                for name, table in (("pages", "pages"), ("nodes", "graph_nodes"), ("edges", "graph_edges"))
            }
            for statement in statements:
                reader.execute(statement.format(**views), (json.dumps(part),)).fetchone()
    except Exception as error:  # noqa: BLE001 - nobody waits for this future, so only the log can name the failure
        _report(error)
    finally:
        _finished(1)


def _report(error: Exception) -> None:
    """Say once per kind that searches read alone: no answer shows it, and each search would repeat it."""
    kind = getattr(error, "code", type(error).__name__)
    if kind not in _reported:
        _reported.add(kind)
        log.warning("searches read their rows without help (%s): %s", kind, error)


def _finished(count: int) -> None:
    global _running
    with _LOCK:
        _running -= count
