"""Replay the withdrawal's audit span on the existing vector worker."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import replace
from typing import TYPE_CHECKING

from . import embeddings, runtime_resources, save_rebuild
from .cli_ops import OpError
from .collection_store import connection
from .vault_store import read, vectors

if TYPE_CHECKING:
    import threading
    from pathlib import Path

    from .embedding_index import EmbeddingIndex

log = logging.getLogger(__name__)


def turn(root: Path, index: EmbeddingIndex, stop: threading.Event | None, pages: int, publication: int):
    """Force Python to cut new rows, even if the old stamp matches the page's bytes."""
    if not save_rebuild.watching(root):
        return None
    with read.snapshot(root, join_request=False) as view:
        window = save_rebuild.interval(view.connection)
        if not save_rebuild.owes_vectors(window):
            return None
        paths, through = save_rebuild.batch(view.connection, window, window.vector_through, max(1, pages // 2))
        paths = [path for path in paths if vectors.owned(path)]
        live = view.page_metas(paths)
    plan = vectors._Plan(reuse_current=False)
    for path in paths:
        (plan.work if path in live and vectors.embeddable(path) else plan.drop).append(path)
    if plan.work and (blocked := embeddings.backend_unavailable()) is not None:
        if window.error != blocked:
            _record(root, window, window.vector_through, blocked)
        return vectors.Drained(blocked=blocked)
    with runtime_resources.parser_preparation(0) as waiting:
        report = vectors._carry_out(root, index, plan, stop, max(pages, len(plan.work)), publication, waiting)
    if report.more or (stop is not None and stop.is_set()):
        return report
    # A save can land while the encoder runs. Its new bytes must receive a current stamp before this interval passes the
    # page. A page that failed has an owed stamp on these bytes: the normal turns try it again, and the replay goes on.
    with read.snapshot(root, join_request=False) as view:
        current = view.page_metas(paths)
    stamps = index.store_stamps(paths)
    if not any(vectors.needs_vectors(stamps.get(path), vectors._basis(meta))
               for path, meta in current.items() if vectors.embeddable(path)):
        _record(root, window, through)
    return replace(report, more=True)


def _record(root: Path, window: save_rebuild.Window, through: int | str | None, error: str | None = None) -> None:
    try:
        save_rebuild.record_vectors(root, window, through, error)
    except (OpError, connection.CollectionStoreError, sqlite3.Error):
        log.debug("vector rebuild cursor will retry", exc_info=True)
