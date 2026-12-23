"""The rows that canonical row refs name, for one reader of a store writer, many refs at once, and their labels.

A query session labels a row ref through `reference_resolution.row_labeller`, one ref at a time. A flat
Records or Planning read runs on the store writer instead, and projects a page of rows whose link values
can name many rows. `RowLabels.prime` decides the refs of a whole page with a few statements for each
collection they name, so a read never looks rows up one ref at a time.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from functools import partial
from typing import Any

from .. import request_budget
from .. import structured_collections as collections
from ..query_engine import reference_resolution, runtime
from . import typed_storage

RowRef = tuple[str, str, str]  # profile, collection id, item key, as `collections.parse_row_ref` reads a ref


class RowLabels:
    """Whether the writer's reader may read the row each ref names, decided as a session decides it, and its label.

    A missing row, a withheld row, a withheld collection, a collection that cannot be read, a row of another
    profile, a derived collection's row and a row of a collection whose item keys the reader may not read all
    answer None, as `reference_resolution.resolve_row` answers them, so the answer shows nothing about rows
    the reader may not read. A readable row answers its label deferred: a read only decides whether a link
    names a readable row, so the values that label rows are read only when a label is shown.
    """

    def __init__(self, writer) -> None:
        self.writer = writer
        self.released: dict[RowRef, int | None] = {}  # the row id of each ref the reader may read, else None
        self.plans: dict[str, Any] = {}  # the reader's field plan of each collection that holds a readable row
        self.labels: dict[RowRef, str] = {}

    def __call__(self, ref: RowRef) -> Callable[[], str] | None:
        if ref not in self.released:
            self.prime((ref,))
        return None if self.released[ref] is None else partial(self.label, ref)

    def label(self, ref: RowRef) -> str:
        """The label of a ref that `__call__` answered, read with those of every readable ref of its collection."""
        if ref not in self.labels:
            self._label(ref[1])
        return self.labels[ref]

    def prime(self, refs: Iterable[RowRef]) -> None:
        """Decide every ref of `refs` not decided yet, with one lookup for each collection they name."""
        wanted: dict[str, set[RowRef]] = {}
        for ref in refs:
            if ref not in self.released:
                wanted.setdefault(ref[1], set()).add(ref)
        for collection_id, group in sorted(wanted.items()):
            found = self._release(collection_id, group)
            self.released.update((ref, found.get(ref)) for ref in group)

    def _release(self, collection_id: str, refs: set[RowRef]) -> dict[RowRef, int]:
        writer = self.writer
        operation = writer._operation
        runtime.charge_queued_record_visits(len(refs))
        try:
            # Admitted as a session admits a lookup: by the manifest's own decision, without reading its rows.
            if operation.decision(operation.manifest_subject(collection_id)).level < 6:
                return {}
            manifest, _declared = writer._collection_manifest(writer._collection_row(collection_id))
            plan = operation.field_plan(manifest)
        except (collections.CollectionError, ValueError, TypeError, StopIteration):
            return {}  # A collection that cannot be read reads like a withheld one, as a session's `_manifest` reads it.
        keys = sorted(ref[2] for ref in refs if ref[0] == manifest.semantic_profile)
        if manifest.derived or plan.item_key_withheld or not keys:
            return {}
        rows = dict(writer.connection.execute(
            "SELECT item_key,row_id FROM items WHERE collection_id=? AND item_key IN (SELECT value FROM json_each(?))",
            (collection_id, json.dumps(keys))).fetchall())
        if not rows:
            return {}
        # The read's own allowance, which also bounds the per-row fallback: the check the flat read runs between rows.
        released = reference_resolution.decide_release(operation, writer.connection, collection_id,
                                                       sorted(rows.values()), check=request_budget.checkpoint)
        self.plans[collection_id] = plan
        return {(manifest.semantic_profile, collection_id, key): row_id
                for key, row_id in rows.items() if row_id in released}

    def _label(self, collection_id: str) -> None:
        plan = self.plans[collection_id]
        pending = {row_id: ref for ref, row_id in self.released.items()
                   if row_id is not None and ref[1] == collection_id and ref not in self.labels}
        fields = reference_resolution.key_label_fields(plan.manifest, plan)
        values: dict[int, dict[str, Any]] = {}
        if fields:
            rows = [dict(zip(("row_id", "item_key", "collection_id", "encoding", "values_json"), row, strict=True))
                    for row in self.writer.connection.execute(
                        "SELECT row_id,item_key,collection_id,encoding,values_json FROM items "
                        "WHERE row_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(pending)),))]
            values = {row["row_id"]: json.loads(row["values_json"])
                      for row in typed_storage.hydrate(self.writer.connection, rows)}
        from ..governance import egress

        by_view = egress.stored_values_by_view(self.writer.root, policy=self.writer._operation.policy, rows=True)
        for row_id, ref in pending.items():
            # Read as `reference_resolution.row_label` reads them.
            held, key = values.get(row_id, {}), ref[2]
            held, key = (held, key) if by_view is None else by_view([held, key])
            self.labels[ref] = reference_resolution.label_of(held, fields, key)
