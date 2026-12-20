"""Native postings for one selected and admitted corpus of method units."""

from __future__ import annotations

from collections.abc import Mapping, Set
from dataclasses import dataclass
from typing import Any

from . import catalogue_native

NATIVE_ERRORS = (AttributeError, TypeError, ValueError, OverflowError, RuntimeError)


@dataclass(frozen=True, slots=True, weakref_slot=True)
class UnitPostings:
    index: Any
    counts: catalogue_native.Counts

    @classmethod
    def build(
        cls,
        corpus: Mapping[str, tuple[str, ...]],
        occurrences: Mapping[str, tuple[tuple[int, str, str], ...]],
        previous: UnitPostings | None,
        previous_occurrences: Mapping[str, tuple[tuple[int, str, str], ...]] | None,
        changed: Set[str] | None,
    ) -> UnitPostings:
        # SQLite's representative rowid orders the proposals and can change when a ref moves.
        patch = changed is not None and previous is not None and previous_occurrences is not None
        refs = changed & corpus.keys() if patch else corpus
        rows = []
        for ref in refs:
            rowid = occurrences[ref][0][0]
            rows.append((rowid, ref, rowid, corpus[ref], [], True, False, False, False))
        added = [row[0] for row in rows]
        if patch:
            removed = [previous_occurrences[ref][0][0] for ref in changed if ref in previous_occurrences]
            index = previous.index.patch(removed, rows)
            counts = catalogue_native.Counts(index.advance(previous.counts.selection, removed, added))
        else:
            index = catalogue_native.companion().Catalogue(rows)
            counts = catalogue_native.Counts(index.admit(added, False))
        return cls(index, counts)

    def bytes_used(self) -> int:
        return sum(self.index.bytes_by_structure().values()) + sum(self.counts.bytes_by_structure().values())
