"""Find the rows a row id may name, without reading the rest of the collection.

A row id is ``<head>.<version>``. The head hashes the item key, so it survives edits and cannot be
inverted into a key. The binder keeps each collection's head map for its current generation, reads the
matching rows' current versions in one statement, and keeps only the rows this caller may read, so a
withheld row binds exactly as an absent one (OpenSpec ``harden-records-import-and-row-access``, D4).
"""

from __future__ import annotations

import json
from array import array
from contextlib import closing
from typing import Any

from .. import page_ids
from . import tokens

#: The largest collection whose head map is kept. Above it the generic scan answers, as it did before.
ROW_HEAD_MAX_ROWS = 100_000
#: Collections whose head maps one writer handle keeps; the least recently bound one is dropped.
ROW_HEAD_COLLECTIONS = 4

#: A head map: each row's head number beside its row id, about 16 bytes a row. At the row ceiling a
#: lookup scans it in about 2 ms, which a sorted or hashed form would buy with slower rebuilds or more memory.
Heads = tuple[array, array]


def _heads(writer, cid: str) -> Heads | None:
    """The collection's head map at its current generation, or None when it has too many rows.

    A head number is the process's own ``hash`` of the head: the map lives only in this process, and
    ``readable_matches`` re-checks each found row's head, so two heads that share a number still differ.
    """
    stamp = tuple(writer.connection.execute(
        "SELECT generation,audit_head FROM collections WHERE collection_id=?", (cid,)
    ).fetchone())
    kept = writer.handle.row_heads
    cached = kept.get(cid)
    if cached is not None and cached[0] == stamp:
        kept[cid] = kept.pop(cid)  # most recently bound last
        return cached[1]
    heads: Heads | None = (array("q"), array("q"))
    numbers, row_ids = heads
    for key, row_id in writer.connection.execute(
        "SELECT item_key,row_id FROM items WHERE collection_id=?", (cid,)
    ):
        if len(numbers) == ROW_HEAD_MAX_ROWS:
            heads = None  # kept as this generation's verdict, so the next bind does not count the rows again
            break
        numbers.append(hash(page_ids.part_head(key)))
        row_ids.append(row_id)
    kept.pop(cid, None)
    kept[cid] = (stamp, heads)
    while len(kept) > ROW_HEAD_COLLECTIONS:
        del kept[next(iter(kept))]
    return heads


def _candidates(heads: Heads, head: str) -> list[int]:
    """The row ids whose head number is this head's."""
    numbers, row_ids = heads
    number, found, at = hash(head), [], 0
    while True:
        try:
            at = numbers.index(number, at)
        except ValueError:
            return found
        found.append(row_ids[at])
        at += 1


def readable_matches(writer, manifest, head: str) -> tuple[list[tuple[str, str]], str] | None:
    """The `(item_key, item_version)` of each readable row with this id head, and the query snapshot.

    None where only the generic scan can answer: a derived collection holds no row here, a caller
    limited to some fields sees public versions, and a very large collection keeps no head map.
    """
    operation = writer._operation
    if manifest.derived or not operation.field_plan(manifest).owner:
        return None
    cid = manifest.collection_id
    readable, snapshot = operation.row_release(cid)
    heads = _heads(writer, cid)
    if heads is None:
        return None
    candidates = _candidates(heads, head)
    if not candidates:
        return [], snapshot
    marks = ",".join("?" * len(candidates))
    found = writer.connection.execute(
        f"SELECT row_id,item_key,row_version,payload_hash FROM items WHERE row_id IN ({marks})", candidates
    ).fetchall()
    return [
        (key, tokens.item_version(cid, key, version, payload_hash))
        for row_id, key, version, payload_hash in found
        if page_ids.part_head(key) == head and readable(row_id, key)
    ], snapshot


def named_version(writer, row, item_id: str, *, written, body_given: bool, corrects: str | None) -> str | None:
    """The older version of `row` that `item_id` names, for an edit by that id; None when it names the current one.

    `row` is the stored row that the edit would change, and the other arguments are the merged edit: the fields it
    writes, whether it gives a body and the write it corrects. An edit by a stale id applies only when nothing that
    it writes moved since the version the id names: no later version recorded a value of a written field, current,
    past or corrected, the given body is unchanged, and the row was not retracted in between. A correction that names
    no field writes the fields of the write it corrects. Any other stale edit raises STALE_ITEM, which names the
    current id and what moved. A version that the store does not keep, or that two versions could be, proves nothing.

    The row's own key names no version, so it does not say what its caller read. It stands for the version that added
    the row: an edit by key applies only when nothing that it writes moved since then, so every read of the row showed
    the same values there. Any other edit by key raises ITEM_ID_IS_KEY.
    """
    from .. import collection_profiles, collection_refs
    from .. import structured_collections as collections
    from . import timeline, typed_storage

    conn, cid, key, row_id = writer.connection, row["collection_id"], row["item_key"], row["row_id"]
    current = page_ids.part_id(key, writer._version(row))
    if current == item_id:
        return None
    by_key = collection_refs.is_record_key(item_id)

    def stale(moved=()):
        if by_key:
            label = collection_profiles.profile_for(writer._facade_profile or "records").item_id_property
            reason, details = collection_refs.moved_since_added(item_id, label, current, moved)
            return collections.CollectionError(collection_refs.KEY_NAMED, reason, details)
        reason, details = collection_refs.stale_row(item_id, current, moved)
        return collections.CollectionError(collection_refs.ROW_STALE, reason, details)

    kept = _added(conn, cid, key, row_id) if by_key else [
        (version, token) for version, digest in conn.execute(
            "SELECT DISTINCT version_after,hash_after FROM audit_effects WHERE row_id=? AND version_after IS NOT NULL "
            "AND hash_after IS NOT NULL", (row_id,))
        if page_ids.part_id(key, token := tokens.item_version(cid, key, version, digest)) == item_id
    ]
    if len(kept) != 1:
        raise stale()
    (named, token), = kept
    if named == row["row_version"]:
        return None  # The row still has the version that added it, so its key names the current one.
    if conn.execute("SELECT 1 FROM audit_effects WHERE row_id=? AND effect='retract' AND version_before>=? LIMIT 1",
                    (row_id, named)).fetchone() is not None:
        raise stale()
    try:
        line = timeline.fold(*timeline.histories(conn, [row_id])[row_id])
        body = typed_storage.version_values(conn, row_id, named)[1]
    except (KeyError, ValueError, typed_storage.TypedStorageError):
        raise stale() from None
    points = line.recorded.values()
    fields = set(written) or {point.field for point in points if corrects and point.transition_id == corrects}
    moved = sorted({point.field for point in points if point.row_version > named} & fields)
    if body_given and body != row["body"]:
        moved.append("body")
    if moved:
        raise stale(moved)
    return token


def _added(conn, cid, key, row_id) -> list[tuple[int, str]]:
    """The version that added the row, with its token; empty for a row that came from files, which the
    store never saw added."""
    first = conn.execute(
        "SELECT version_after,hash_after,effect,version_before FROM audit_effects "
        "WHERE row_id=? AND version_after IS NOT NULL ORDER BY txn_id LIMIT 1", (row_id,)).fetchone()
    if first is None or first[1] is None or first[3] is not None or first[2] == "update":
        return []
    return [(first[0], tokens.item_version(cid, key, first[0], first[1]))]


def read_keyed_row(writer, collection, key, *, profile, columns):
    """One current row and its projected version, without counting or visiting its siblings."""
    from .. import (
        collection_profiles,
        collection_refs,
        record_formats,
        record_governance,
        request_budget,
    )
    from ..structured_collections import CollectionError

    operation = writer._operation
    collection_row = writer._collection_row(collection, facade_profile=profile)
    cid = collection_row["collection_id"]
    head = operation.manifest_subject(cid)
    if operation.decision(head).level < 6:
        operation.refuse_manifest(head)
    manifest = writer._collection_manifest(collection_row)[0]
    if manifest.semantic_profile != profile:
        code = "RECORDS_PROFILE_REQUIRED" if profile == "records" else "PLANNING_PROFILE_REQUIRED"
        raise CollectionError(code, "collection profile is not available")
    if manifest.derived:
        return False, None
    plan = operation.field_plan(manifest)
    record_formats._validate_query_projection_fields(  # noqa: SLF001 - use the ordinary query's field validation
        plan.manifest, selected_child=None, filters=None, columns=columns,
        sort_by=None, aggregate=None, date_column=None,
    )
    if plan.item_key_withheld:
        return True, None
    with closing(operation.iter_subjects(cid, row_key=key, include_held=False)) as subjects:
        subject = next(subjects, None)
    if subject is None or operation.decision(subject).level < 6:
        return True, None
    column = collection_profiles.profile_for(profile).item_id_property
    version_column = collection_refs.ITEM_VERSION_COLUMN
    metadata = {"collection_id": cid, column: key, "inferred": False, "ambiguous": False}
    version = tokens.item_version(cid, key, subject.basis.version, subject.basis.payload_hash)
    fields = None if columns is None else list(dict.fromkeys((*columns, *metadata, version_column)))
    metadata_only = fields is not None and all(name == version_column or name in metadata for name in fields)
    if metadata_only and plan.owner:
        return True, {**metadata, version_column: version}
    cursor = writer.connection.execute(
        "SELECT row_id,collection_id,item_key,encoding,values_json FROM items WHERE row_id=?",
        (subject.row_id,),
    )
    row = dict(zip((column[0] for column in cursor.description), cursor.fetchone(), strict=True))
    operation.field_rows(cid, [row], "", check=request_budget.checkpoint)
    metadata[version_column] = row.get("public_version", version)
    if metadata_only:
        return True, metadata
    stored = json.loads(row["values_json"])
    values = {name: stored[name] for name in plan.manifest.schema.fields if name in stored}
    return True, record_governance.project_keyed_row(
        writer, plan.manifest, {**values, **metadata}, fields,
    )


def whole_row_at(writer, cid: str, key: str, version: str) -> dict[str, Any] | None:
    """Row ``key`` of ``cid`` while it is at ``version`` and this caller reads it whole; None otherwise.

    One read on the ``(collection_id, item_key)`` index and one release decision on that row, so a
    withheld row answers as an absent one. Call it inside ``read_collection``.
    """
    row = writer._item(cid, key)
    if row is None or writer._version(row) != version:
        return None
    subject = next(writer._operation.iter_subjects(cid, row_key=key), None)
    return row if writer._operation.reads_whole_row(cid, subject) else None


def edited_row_values(
    writer, manifest, *, item_key: str, expected_item_version: str, expected_container_hash: str
) -> dict[str, Any] | None:
    """The stored values of row ``item_key`` while an edit's guards hold and this caller reads it whole; None otherwise.

    The guards hold while they equal the collection's container hash and the row's version, the edit's first
    checks (``record_inputs.update``). Two reads on a primary or a unique key, whatever the collection's size.
    """
    with writer.read_collection(manifest) as current:
        cid = current.collection_id
        container = writer.connection.execute(
            "SELECT generation,audit_head FROM collections WHERE collection_id=?", (cid,)).fetchone()
        if container is None or tokens.container_hash(cid, *container) != expected_container_hash:
            return None
        row = whole_row_at(writer, cid, item_key, expected_item_version)
        return None if row is None else json.loads(row["values_json"])
