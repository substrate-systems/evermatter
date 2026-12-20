"""Adapt the optional native catalogue to the pinned lexical snapshot."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from importlib import metadata
from types import ModuleType
from typing import Any


@cache
def companion() -> ModuleType | None:
    """A managed install has one package version. An older extension can interpret rows differently."""
    from . import __version__

    try:
        if metadata.version("evermatter-native") != __version__:
            return None
        import evermatter_native
    except (ImportError, OSError):
        return None
    return evermatter_native


def _exclusions() -> tuple:
    from .lexstore import _excluded_rows_clause

    return (
        _excluded_rows_clause(navigation=True, raw_material=False),
        _excluded_rows_clause(navigation=False, raw_material=True),
    )


def _rows(
    conn: sqlite3.Connection, ids: Mapping[str, int], exclusions: tuple, paths: Iterable[str] | None = None,
) -> Iterator[tuple]:
    """Use the same predicates and FTS row order as the SQL these postings replace."""
    from .lexstore import _fts_pages, lexical_source

    (nav, nav_params), (raw, raw_params) = exclusions
    source = _fts_pages(conn)
    params = [*nav_params, *raw_params]
    if paths is not None:
        source = (
            f"json_each(?) AS changed CROSS JOIN {lexical_source(conn, 'pages')} p ON p.path = changed.value "
            "CROSS JOIN fts ON fts.rowid = p.rowid"
        )
        params.append(json.dumps(list(paths)))
    query = (
        "SELECT p.path, p.rowid, fts.stemmed, title_fts.stemmed, p.in_kb, p.in_vault, "
        f"NOT (1{nav}), NOT (1{raw}) FROM {source} LEFT JOIN title_fts ON title_fts.rowid = p.rowid"
    )
    for path, rowid, stems, title, kb, vault, navigation, raw_material in conn.execute(query, params):
        yield (
            ids[path], path, rowid, stems.split(), title.split() if title else [],
            bool(kb), bool(vault), bool(navigation), bool(raw_material),
        )


@dataclass(frozen=True, slots=True)
class Entries(Mapping[str, tuple]):
    """Task entries at the context journal position. Only a decided page needs Python objects."""

    table: Any

    def patched(self, grouped: Mapping[str, tuple], changed: Iterable[str]) -> Entries:
        return Entries(self.table.patch([
            (path, [(e.entry_id, e.anchor_kind, e.ref, e.title, e.status, e.kind) for e in grouped.get(path, ())])
            for path in changed
        ]))

    def __iter__(self) -> Iterator[str]:
        return iter(self.table.paths())

    def __len__(self) -> int:
        return self.table.count()

    def __getitem__(self, path: str) -> tuple:
        from .context_catalogue import TaskEntry

        rows = self.table.rows_for(path)
        if rows is None:
            raise KeyError(path)
        return tuple(TaskEntry(entry_id, kind, path, *fields) for entry_id, kind, *fields in rows)


@dataclass(frozen=True, slots=True)
class _Rows(Mapping[str, tuple]):
    """A view of the current native table for the readers that still request catalogue rows."""

    table: Any
    revisions: bool = False

    def __iter__(self) -> Iterator[str]:
        return iter(self.table.paths(self.revisions))

    def __len__(self) -> int:
        return self.table.count(self.revisions)

    def __getitem__(self, path: str) -> tuple:
        from .lexstore import _framed, _PageRow

        if self.revisions:
            revision = self.table.revision(path)
            if revision is None:
                raise KeyError(path)
            return revision, _framed(path, revision.encode())
        row = self.table.page(path)
        if row is None:
            raise KeyError(path)
        identity = bytes(row[5]) if row[5] is not None else None
        return _PageRow(*row[:5], identity, _framed(path, identity) if identity is not None else None, *row[6:])


def _metadata(conn, table=None, context=None, changed=None):
    from .lexstore import _catalogue_row_context, _read_catalogue_rows

    identity = conn.execute("SELECT value FROM meta WHERE key = 'catalog_identity'").fetchone()
    current = _catalogue_row_context(identity[0] if identity else None)
    if current != context:
        table, changed = companion().Rows(), None
    pages, revisions = _read_catalogue_rows(conn, None if changed is None else list(changed), current, True)
    updates = []
    for path in pages.keys() | revisions.keys() if changed is None else changed:
        page = pages.get(path)
        fields = (*page[:6], *page[7:]) if page is not None else None
        revision = revisions.get(path)
        updates.append((path, fields, revision[0] if revision is not None else None))
    return table.patch(updates), current


@dataclass(frozen=True, slots=True)
class Corpus:
    index: Any
    exclusions: tuple
    metadata: Any
    context: tuple

    def rows(self, generation, position):
        from .lexstore import _catalogue_row_context, _CatalogueRows

        if self.context != _catalogue_row_context(dict(generation[1:]).get("catalog_identity")):
            return None
        return _CatalogueRows(generation, position, self.context, _Rows(self.metadata), _Rows(self.metadata, True))

    @classmethod
    def load(cls, conn: sqlite3.Connection, ids: Mapping[str, int]) -> Corpus:
        from . import foreground_priority
        from .catalogue_read_model import BULK_YIELD_EVERY

        exclusions = _exclusions()
        index = companion().Catalogue([])
        batch = []
        for row in _rows(conn, ids, exclusions):
            batch.append(row)
            if len(batch) == BULK_YIELD_EVERY:
                index = index.patch([], batch)
                batch.clear()
                foreground_priority.yield_in_bulk()
        if batch:
            index = index.patch([], batch)
        return cls(index, exclusions, *_metadata(conn))

    def bytes_by_structure(self) -> dict[str, int]:
        return {**self.index.bytes_by_structure(), "page_metadata": self.metadata.bytes_used()}

    def patched(self, conn: sqlite3.Connection, ids: Mapping[str, int], changed: frozenset[str]) -> Corpus:
        if not changed:
            return self
        removed = [ids[path] for path in changed if path in ids]
        additions = list(_rows(conn, ids, self.exclusions, changed))
        return Corpus(
            self.index.patch(removed, additions), self.exclusions, *_metadata(conn, self.metadata, self.context, changed),
        )

    def admitted(self, paths: Any, scope: str) -> Counts:
        return Counts(self.index.admit(list(paths.page_ids()), scope == "vault"))

    def current_exclusions(self) -> bool:
        return self.exclusions == _exclusions()


@dataclass(frozen=True, slots=True)
class Counts:
    """One selection owns both its statistics and the postings those statistics describe."""

    selection: Any

    def bytes_by_structure(self) -> dict[str, int]:
        return self.selection.bytes_by_structure()

    def advance(self, corpus: Corpus, remove: Iterable[int], add: Iterable[int]) -> Counts:
        return Counts(corpus.index.advance(self.selection, list(remove), list(add)))

    def statistics(self) -> Counts:
        return self

    @property
    def pages(self) -> int:
        return self.selection.pages

    def rank(
        self, ids: Mapping[str, int], tokens: list[str], k: int, allowed: Iterable[str] | None, *,
        term_units: list[list[object]] | None, **filters: Any,
    ) -> list[tuple[str, float]]:
        from .bm25 import idf_floor
        from .catalogue_statistics import histogram_sum

        histogram = self.selection.histogram()
        floor = idf_floor(histogram_sum(self.pages, histogram), sum(histogram.values()))
        return self.selection.rank(
            tokens, k, floor,
            term_units=None if term_units is None else list(map(tuple, term_units)),
            allowed_ids=None if allowed is None else [ids[path] for path in allowed if path in ids],
            **filters,
        )
