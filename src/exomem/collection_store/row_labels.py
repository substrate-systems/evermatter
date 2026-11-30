"""The labels of the rows that canonical row refs name, for one reader of a store writer, many refs at once.

A query session labels a row ref through `reference_resolution.row_labeller`, one ref at a time. A flat
Records or Planning read runs on the store writer instead, and projects a page of rows whose link values
can name many rows. `RowLabels.prime` resolves the refs of a whole page with a few statements for each
collection they name, so a read never looks rows up one ref at a time.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from .. import structured_collections as collections
from ..query_engine import reference_resolution, runtime
from . import typed_storage

RowRef = tuple[str, str, str]  # profile, collection id, item key, as `collections.parse_row_ref` reads a ref


class RowLabels:
    """The label of each row ref that the writer's reader may read, else None, decided as a session decides it.

    A missing row, a withheld row, a withheld collection, a row of another profile, a derived collection's
    row and a row of a collection whose item keys the reader may not read all answer None, as
    `reference_resolution.resolve_row` answers them, so the answer shows nothing about rows the reader may
    not read.
    """

    def __init__(self, writer) -> None:
        self.writer = writer
        self.labels: dict[RowRef, str | None] = {}

    def __call__(self, ref: RowRef) -> str | None:
        if ref not in self.labels:
            self.prime((ref,))
        return self.labels[ref]

    def prime(self, refs: Iterable[RowRef]) -> None:
        """Resolve every ref of `refs` not resolved yet, with one lookup for each collection they name."""
        wanted: dict[str, set[RowRef]] = {}
        for ref in refs:
            if ref not in self.labels:
                wanted.setdefault(ref[1], set()).add(ref)
        for collection_id, group in sorted(wanted.items()):
            found = self._resolve(collection_id, group)
            self.labels.update((ref, found.get(ref)) for ref in group)

    def _resolve(self, collection_id: str, refs: set[RowRef]) -> dict[RowRef, str]:
        writer = self.writer
        operation = writer._operation
        runtime.charge_queued_record_visits(len(refs))
        try:
            # Admitted as a session admits a lookup: by the manifest's own decision, without reading its rows.
            if operation.decision(operation.manifest_subject(collection_id)).level < 6:
                return {}
            manifest, _declared = writer._collection_manifest(writer._collection_row(collection_id))
        except collections.CollectionError as error:
            if error.code != "COLLECTION_NOT_FOUND":
                raise
            return {}
        plan = operation.field_plan(manifest)
        keys = sorted(ref[2] for ref in refs if ref[0] == manifest.semantic_profile)
        if manifest.derived or plan.item_key_withheld or not keys:
            return {}
        rows = [dict(zip(("row_id", "item_key", "collection_id", "encoding", "values_json"), row, strict=True))
                for row in writer.connection.execute(
                    "SELECT row_id,item_key,collection_id,encoding,values_json FROM items "
                    "WHERE collection_id=? AND item_key IN (SELECT value FROM json_each(?))",
                    (collection_id, json.dumps(keys)))]
        try:
            released = operation.released_rows(collection_id, [row["row_id"] for row in rows])
        except (ValueError, TypeError, collections.CollectionError):
            return {}  # A row whose release cannot be decided reads like a withheld one.
        rows = [row for row in rows if row["row_id"] in released]
        fields = reference_resolution.key_label_fields(plan.manifest, plan)
        if fields:
            rows = typed_storage.hydrate(writer.connection, rows)
        labels = {}
        for row in rows:
            values = json.loads(row["values_json"]) if fields else {}
            labels[(manifest.semantic_profile, collection_id, row["item_key"])] = reference_resolution.label_of(
                values, fields, row["item_key"])
        return labels
