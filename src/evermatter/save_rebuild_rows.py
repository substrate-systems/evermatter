"""Regive a record row to the same projections as a Python row save."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .collection_store import date_index, index_migrations, reference_index, rollups, timeline_index, typed_storage

if TYPE_CHECKING:
    import sqlite3

    from .collection_store.writer import CollectionWriter
    from .save_rebuild import Window

_BATCH = 32


def advance(writer: CollectionWriter, tx: sqlite3.Connection, window: Window) -> None:
    """Replay from each row's current immutable version, including rows retracted in the interval."""
    if window.rows_done:
        _rollups(writer, tx, window)
        return
    after = window.row_after, window.ordinal_after
    effects = tx.execute(
        "SELECT txn_id, ordinal, row_id FROM audit_effects "
        "WHERE (txn_id, ordinal) > (?, ?) AND txn_id > ? AND txn_id <= ? "
        "ORDER BY txn_id, ordinal LIMIT ?",
        (*after, window.txn_start, window.txn_end, _BATCH),
    ).fetchall()
    for row_id in dict.fromkeys(row_id for _, _, row_id in effects if row_id is not None):
        _derive(writer, tx, row_id)
    if len(effects) < _BATCH:
        window.row_after, window.rows_done = window.txn_end, True
    else:
        window.row_after, window.ordinal_after = effects[-1][:2]


def _derive(writer: CollectionWriter, tx: sqlite3.Connection, row_id: int) -> None:
    cid, key, version, retracted = tx.execute(
        "SELECT collection_id, item_key, row_version, retracted_txn FROM item_rows WHERE row_id = ?", (row_id,)
    ).fetchone()
    manifest, _ = writer._collection_manifest(writer._collection_row(cid))
    maintained = index_migrations.AccountedWriter(tx, writer._execute)
    layout = writer._item_write_context(manifest)[2]
    reference_index.forget(maintained, row_id)
    if retracted is not None:
        if layout is not None:
            typed_storage.forget_current(maintained, layout, row_id)
        index_migrations.rederive_item(maintained, cid, row_id, key, version, None)
        date_index.forget(maintained, row_id)
    else:
        values, _body = typed_storage.version_values(tx, row_id, version)
        if layout is not None:
            typed_storage._upsert_current(
                maintained, layout, row_id, version,
                typed_storage.encode_row(layout, values, connection=tx, scope=writer.handle.write_scope),
                item_key=key,
            )
        index_migrations.rederive_item(maintained, cid, row_id, key, version, values)
        reference_index.maintain(maintained, manifest, row_id, values)
        date_index.maintain(maintained, manifest, row_id, values)
    timeline_index.maintain_rows(maintained, manifest, [row_id])
    writer.handle.release_cache.wrote_views(cid)


def _rollups(writer: CollectionWriter, tx: sqlite3.Connection, window: Window) -> None:
    maintained = index_migrations.AccountedWriter(tx, writer._execute)
    if (collection := window.rollup_building) is None:
        found = tx.execute(
            "SELECT c.collection_id FROM collections AS c WHERE c.collection_id > ? AND c.derived = 0 "
            "AND EXISTS (SELECT 1 FROM rollup_definitions AS r WHERE r.collection_id = c.collection_id) "
            "AND EXISTS (SELECT 1 FROM txns AS t JOIN audit_effects AS e USING (txn_id) "
            "WHERE t.collection_id = c.collection_id AND t.txn_id > ? AND t.txn_id <= ? AND e.row_id IS NOT NULL) "
            "ORDER BY c.collection_id LIMIT 1",
            (window.rollup_after, window.txn_start, window.txn_end),
        ).fetchone()
        if found is None:
            window.rollups_done = True
            return
        (collection,) = found
        # Backfills read the current payload, so they start only after all row payloads were repaired.
        rollups.restart_build(maintained, collection)
        window.rollup_building = collection
    elif rollups.backfill_batch(maintained, collection, limit=_BATCH):
        window.rollup_after, window.rollup_building = collection, None
    writer.handle.release_cache.wrote_views(collection)
