"""Replay the withdrawal's audit span on the existing vector worker."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import replace
from typing import TYPE_CHECKING

from . import embeddings, save_rebuild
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
        next_window = next(save_rebuild.vector_batches(view.connection), None)
        if next_window is None:
            return None
        command, window = next_window
        batch = save_rebuild.audit_batch(
            view.connection, window.vector_through, window.audit_end, limit=max(1, pages // 2),
        )
        paths = [path for path in save_rebuild.pages(batch) if vectors.owned(path)]
        live = view.page_metas(paths)
    plan = vectors._Plan(reuse_current=False)
    for path in paths:
        (plan.work if path in live and vectors.embeddable(path) else plan.drop).append(path)
    if plan.work and (blocked := embeddings.backend_unavailable()) is not None:
        return vectors.Drained(blocked=blocked)
    report = vectors._carry_out(root, index, plan, stop, max(pages, len(plan.work)), publication)
    if not report.owed and not report.more and (stop is None or not stop.is_set()):
        # A save can land while the encoder runs. Its new bytes must receive a current
        # stamp before this interval records the page as repaired.
        with read.snapshot(root, join_request=False) as view:
            current = view.page_metas(paths)
        stamps = index.store_stamps(paths)
        if any(not vectors.proves_page(stamps.get(path), meta)
               for path, meta in current.items() if vectors.embeddable(path)):
            return replace(report, more=True)
        through = batch[-1][0] if batch else window.audit_end
        try:
            save_rebuild.record_vectors(root, command, window, through)
        except (OpError, connection.CollectionStoreError, sqlite3.Error):
            log.debug("vector rebuild cursor will retry", exc_info=True)
        return replace(report, more=True)
    return report
