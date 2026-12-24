"""What a removal finds in a collection and may not cut, and what still holds the words after it."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from pathlib import PurePosixPath
from typing import Any

from .. import structured_collections
from ..collection_store import history, legacy_originals, removals, typed_storage
from ..collection_store.writer import CollectionWriter
from .report import (
    KEPT_DECLARED,
    KEPT_FILE,
    KEPT_FOLDER_ROWS,
    KEPT_LETTERS,
    KEPT_PATHS,
    KEPT_TYPE,
    KEPT_UNMARKED,
    Outcome,
    named,
    stays,
)
from .wordings import Wordings


def names(place: str, manifest: structured_collections.CollectionManifest, files: Iterable[str],
          wordings: Wordings) -> Iterator[Outcome]:
    """The names of a collection by which its rows are found and read."""
    for field, texts in _names_of(manifest.schema.fields, wordings):
        yield stays(f"{place} field {field}", wordings.stand_in(texts), KEPT_DECLARED)
    folder = PurePosixPath(manifest.path).parent.as_posix()
    if wordings.in_name(folder):
        yield stays(f"{place} folder", wordings.stand_in_name(folder), KEPT_FOLDER_ROWS, {"folder": folder})
    for path in files:
        leaf = PurePosixPath(path).name
        if wordings.in_name(leaf):
            yield stays(f"{place} file {named(path, wordings)}", wordings.stand_in_name(leaf), KEPT_FILE, {"file": path})


def _names_of(
    fields: Mapping[str, structured_collections.FieldSpec], wordings: Wordings, under: str = ""
) -> Iterator[tuple[str, list[str]]]:
    """Each field whose name or one of whose choices holds a wording, with those texts."""
    for name, spec in fields.items():
        place = f"{under}{named(name, wordings)}"
        choices = [choice for part in (spec, spec.items) if part is not None for choice in (*part.enum, *part.units)]
        if wordings.holds((name, choices)):
            yield place, [name, *choices]
        yield from _names_of(spec.properties, wordings, f"{place}.")
        if spec.items is not None:
            yield from _names_of(spec.items.properties, wordings, f"{place}.")


def left(writer: CollectionWriter, cid: str, wordings: Wordings, *, unread: Mapping[str, str]) -> Iterator[Outcome]:
    """Every place of the collection that holds a wording now. ``unread`` holds the files beside the store, by place."""
    conn, name = writer.connection, f"collection {cid}"
    with writer.read_snapshot():
        row, manifest, declared = writer._collection(cid)
        paths = [path for path, in conn.execute(
            "SELECT path FROM projection_state WHERE collection_id=? UNION SELECT view_path FROM item_rows "
            "WHERE collection_id=? AND view_path IS NOT NULL ORDER BY 1", (cid, cid))]
        yield from names(name, manifest, paths, wordings)
        declaration = conn.execute("SELECT declaration_json FROM collection_type_versions WHERE name=? AND version=?",
                                   (row["type_name"], row["type_version"])).fetchone()
        if declaration is not None and wordings.holds(json.loads(declaration[0])):
            yield stays(f"{name} type {named(declared.name, wordings)}", wordings.stand_in(json.loads(declaration[0])),
                        KEPT_TYPE)
        # The names above stay, and every event repeats the paths; only what stands beside them is still a surprise.
        for place, value in (*_texts(writer, cid, row, wordings), *((place, text) for place, text in unread.items())):
            if wordings.holds(value):
                whole = wordings.stand_in(value)
                yield stays(place, whole, KEPT_UNMARKED if whole else KEPT_LETTERS)
        for txn in history.transactions(conn, cid):
            moved = list(_receipt_texts(_written(txn), txn, paths=True))
            if wordings.holds(moved):
                yield stays(f"{name} event {txn['transition_id']}", wordings.stand_in(moved), KEPT_PATHS)


def _texts(writer: CollectionWriter, cid: str, row: Mapping[str, Any], wordings: Wordings) -> Iterator[tuple[str, Any]]:
    conn, name = writer.connection, f"collection {cid}"
    for row_id, key, version in conn.execute(
            "SELECT i.row_id,i.item_key,v.row_version FROM item_rows i JOIN version_identity v ON v.row_id=i.row_id "
            "WHERE i.collection_id=? ORDER BY 1,3", (cid,)).fetchall():
        values, body = typed_storage.version_values(conn, row_id, version)
        yield f"{name} row {named(key, wordings)}", [list(values.values()), body]
    for key, value in conn.execute(
            "SELECT i.item_key,p.value_json FROM timeline_points p JOIN item_rows i ON i.row_id=p.row_id "
            "WHERE i.collection_id=? AND p.value_json IS NOT NULL", (cid,)).fetchall():
        yield f"{name} row {named(key, wordings)}", json.loads(value)
    for txn in history.transactions(conn, cid):
        if txn["operation"] != removals.OPERATION:
            yield f"{name} event {txn['transition_id']}", [
                txn["why"], *_receipt_texts(_written(txn), txn, paths=False)]
    for version, text in conn.execute("SELECT manifest_version,manifest_text FROM collection_manifests "
                                      "WHERE collection_id=? ORDER BY 1", (cid,)).fetchall():
        yield f"{name} description {version}", text
    yield f"{name} log text", None if row["log_frame_json"] is None else json.loads(row["log_frame_json"])
    for held, candidate, raw, diagnostics in conn.execute(
            "SELECT held_id,candidate_json,held_bytes,diagnostics_json FROM held_candidates WHERE collection_id=? "
            "ORDER BY 1", (cid,)).fetchall():
        yield f"{name} held entry {held}", [json.loads(candidate), bytes(raw).decode("utf-8", "replace"),
                                            json.loads(diagnostics or "[]")]
    for kind, key in {(kind, key if kind == "item" else "source"): None
                      for _path, kind, key, _sha in legacy_originals.projections(conn, cid).fetchall()}:
        if (kept := legacy_originals.get(conn, cid, kind, key)) is not None:
            yield f"{name} imported original {kind}:{named(key, wordings)}", kept[1].decode("utf-8", "replace")


_NUMBER = re.compile(r"[0-9a-f:TZ-]+")


def _written(txn: Mapping[str, Any]) -> list[Any]:
    return [json.loads(text) for text in (txn["receipt_json"], txn["legacy_event_json"]) if text is not None]


def _receipt_texts(value: Any, txn: Mapping[str, Any], *, paths: bool, under: str = "") -> Iterator[str]:
    """The paths of a receipt, or its other texts: no field names, no numbers, no repeated column of its event."""
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _receipt_texts(item, txn, paths=paths, under=name)
    elif isinstance(value, list):
        for item in value:
            yield from _receipt_texts(item, txn, paths=paths, under=under)
    elif (isinstance(value, str) and under.endswith(("path", "paths")) == paths and _NUMBER.fullmatch(value) is None
          and value not in (txn["operation"], txn["actor"])):
        yield value
