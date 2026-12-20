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
class Corpus:
    index: Any
    exclusions: tuple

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
        return cls(index, exclusions)

    def bytes_by_structure(self) -> dict[str, int]:
        return self.index.bytes_by_structure()

    def patched(self, conn: sqlite3.Connection, ids: Mapping[str, int], changed: frozenset[str]) -> Corpus:
        if not changed:
            return self
        removed = [ids[path] for path in changed if path in ids]
        additions = list(_rows(conn, ids, self.exclusions, changed))
        return Corpus(self.index.patch(removed, additions), self.exclusions)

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
