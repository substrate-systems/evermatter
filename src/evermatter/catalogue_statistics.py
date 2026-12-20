"""Incremental Okapi counts for a pinned catalogue and its admitted subsets."""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Set
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple

from rpds import HashTrieMap

if TYPE_CHECKING:
    from .bm25 import CorpusStatistics


def histogram_sum(pages: int, histogram: Mapping[int, int]) -> float:
    from .bm25 import idf_term

    # A change in the page count moves every idf, including words outside the edited pages.
    return math.fsum(idf_term(pages, count) * words for count, words in histogram.items())


class Document(NamedTuple):
    length: int
    terms: tuple[str, ...]
    in_kb: bool
    in_vault: bool

    @classmethod
    def from_stems(cls, stemmed: str, in_kb: bool, in_vault: bool) -> Document:
        """Only document frequency needs to survive a commit. FTS supplies query term counts."""
        words = stemmed.split()
        return cls(len(words), tuple(map(sys.intern, dict.fromkeys(words))), in_kb, in_vault)

    def in_scope(self, scope: str) -> bool:
        return self.in_vault if scope == "vault" else self.in_kb


@dataclass(frozen=True, slots=True)
class Counts:
    """A generation shares unchanged frequency branches with its parent and its readers."""

    pages: int = 0
    length: int = 0
    frequency: HashTrieMap[str, int] = field(default_factory=HashTrieMap)
    histogram: Mapping[int, int] = field(default_factory=HashTrieMap)

    slots: int = 0
    term_bytes: int = 0

    def bytes_by_structure(self) -> dict[str, int]:
        # Document slots share interned stems. Charge their UTF-8 bytes once to the whole corpus.
        return {"frequencies": 16 * len(self.frequency), "histogram": 16 * len(self.histogram)}

    def changed(self, *, remove: Iterable[Document] = (), add: Iterable[Document] = ()) -> Counts:
        """Move only words in the edited documents between histogram bins."""
        pages, length, slots = self.pages, self.length, self.slots
        delta: Counter[str] = Counter()
        for document in remove:
            pages -= 1
            length -= document.length
            slots -= len(document.terms)
            delta.subtract(document.terms)
        for document in add:
            pages += 1
            length += document.length
            slots += len(document.terms)
            delta.update(document.terms)
        if not self.pages:
            return Counts(
                pages, length, HashTrieMap(delta), MappingProxyType(Counter(delta.values())),
                slots, sum(len(word.encode()) for word in delta),
            )
        term_bytes = self.term_bytes
        frequency = self.frequency
        histogram = Counter(self.histogram)
        for word, change in delta.items():
            if not change:
                continue
            old = frequency.get(word, 0)
            new = old + change
            if not old or not new:
                term_bytes += len(word.encode()) * (1 if new else -1)
            if old:
                histogram[old] -= 1
                if not histogram[old]:
                    del histogram[old]
            if new:
                histogram[new] += 1
                frequency = frequency.insert(word, new)
            else:
                frequency = frequency.remove(word)
        return Counts(pages, length, frequency, MappingProxyType(histogram), slots, term_bytes)

    def statistics(self) -> CorpusStatistics:
        from .bm25 import CorpusStatistics

        total = histogram_sum(self.pages, self.histogram)
        return CorpusStatistics.from_counts(self.pages, self.length, self.frequency, terms_sum=total)


@dataclass(frozen=True, slots=True)
class Corpus:
    """The indexed documents shared by all readers of one generation."""

    documents: HashTrieMap[str, Document]
    whole: Counts

    @classmethod
    def load(cls, conn: sqlite3.Connection) -> Corpus | None:
        from . import foreground_priority, lexstore
        from .catalogue_read_model import BULK_YIELD_EVERY

        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'fts'").fetchone():
            return None
        rows = conn.execute(f"SELECT p.path, fts.stemmed, p.in_kb, p.in_vault FROM {lexstore._fts_pages(conn)}")
        documents = {}
        for index, (path, stemmed, kb, vault) in enumerate(rows):
            if index and not index % BULK_YIELD_EVERY:
                foreground_priority.yield_in_bulk()
            documents[path] = Document.from_stems(stemmed, kb, vault)
        return cls(HashTrieMap(documents), Counts().changed(add=documents.values()))

    def bytes_by_structure(self) -> dict[str, int]:
        return {
            "documents": 24 * len(self.documents), "slots": 8 * self.whole.slots,
            "terms": self.whole.term_bytes, **self.whole.bytes_by_structure(),
        }

    def patched(self, conn: sqlite3.Connection, changed: Set[str]) -> Corpus:
        from .lexstore import lexical_source

        if not changed:
            return self
        # Drive the join from the journal so a single edit never scans the full-text table.
        rows = conn.execute(
            "SELECT p.path, fts.stemmed, p.in_kb, p.in_vault FROM json_each(?) AS changed "
            f"CROSS JOIN {lexical_source(conn, 'pages')} p ON p.path = changed.value "
            "CROSS JOIN fts ON fts.rowid = p.rowid", (json.dumps(list(changed)),),
        )
        updated = {path: Document.from_stems(stemmed, kb, vault) for path, stemmed, kb, vault in rows}
        documents = self.documents
        removed = []
        for path in changed:
            old = documents.get(path)
            if old == updated.get(path):
                updated.pop(path, None)
            elif old is not None:
                removed.append(old)
                documents = documents.remove(path)
        if not (removed or updated):
            return self
        return Corpus(documents.update(updated), self.whole.changed(remove=removed, add=updated.values()))

    def scoped(self, paths: Iterable[str], scope: str) -> Iterator[Document]:
        for path in paths:
            document = self.documents.get(path)
            if document is not None and document.in_scope(scope):
                yield document

    def admitted(self, paths: Set[str], scope: str) -> Counts:
        """Seed a key from the smaller side. Common readers share most counters with the whole catalogue."""
        if 2 * len(paths) < self.whole.pages:
            return Counts().changed(add=self.scoped(paths, scope))
        return self.whole.changed(remove=(
            doc for path, doc in self.documents.items() if not doc.in_scope(scope) or path not in paths
        ))
