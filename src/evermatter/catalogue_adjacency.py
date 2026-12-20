"""Page endpoints of written links at a single compiled graph revision."""

from __future__ import annotations

import threading

from . import catalogue_native


class Cache:
    """One generation's immutable edge lists, filled on demand by the graph owner."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.token = None
        self.rows = {}
        self.size = 0

    def bytes_used(self) -> int:
        with self.lock:
            return self.size

    def read(self, token, direction, keys, handle, report_unread, load, fetch):
        """Read a complete seed batch. Only a pinned owner read can populate an edge list."""
        with self.lock:
            lists = [self.rows.get((direction, key)) for key in keys] if self.token == token else []
        if not lists or None in lists:
            rows = load()
            grouped = {key: [] for key in keys}
            for _, rowid, key, path, *_ in rows:
                grouped[key].append((rowid, handle.model.page_id(path)))
            if self._remember(token, direction, grouped, handle.bitmap is not None):
                handle.recharge()
            return rows

        selected = {}
        for edges in lists:
            if handle.bitmap is not None:
                kept = edges.admitted(handle.bitmap, report_unread)
                if kept is None:
                    return load()
                selected.update(kept)
            else:
                for rowid, other in edges:
                    if other in handle._kept:
                        selected[rowid] = other
                    elif report_unread:
                        # Even a rejected edge can contribute an unread author to the result.
                        return load()
        if not selected:
            return []
        return [
            (source, rowid, key, handle.model.pages.get(selected[rowid]).path, *edge)
            for source, rowid, key, *edge in fetch(selected)
        ]

    def _remember(self, token, direction, grouped, native):
        additions = {}
        for key, pairs in grouped.items():
            edges = catalogue_native.companion().Adjacency(pairs) if native else tuple(pairs)
            size = edges.bytes_used() if native else 16 * len(pairs)
            additions[(direction, key)] = (edges, size + 8 + len(key.encode()))
        changed = False
        with self.lock:
            if self.token != token:
                self.token, self.rows, self.size = token, {}, 0
            for index, (edges, size) in additions.items():
                if index not in self.rows:
                    self.rows[index] = edges
                    self.size += size
                    changed = True
        return changed
