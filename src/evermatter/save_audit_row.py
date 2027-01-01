"""The row of a collection that the save core left, and whether it is the one that the request named (design D12).

A request names a collection by its path, its reference, its identity or its title, and a row by an id that says which version
of the row its caller read. The store keeps each version of a row and each text of a manifest, so both are read here as they
stood at the save. That another collection had the same title is known only as it is now.

A value can take effect at a time that the request states. The store keeps the time of each version and each value that went
to the history of a field, so what Python's `collection_store.timeline` made of the row before the save is made again here.
"""

from __future__ import annotations

import functools
import json
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from . import (
    automatic_collection,
    collection_refs,
    context_refs,
    memory_refs,
    page_ids,
    planning,
    records,
    structured_collections,
    vault,
)
from .cli_ops import OpError
from .collection_store import timeline, tokens, typed_storage
from .save_audit_names import OTHER_TARGET, OTHER_VERSION, TARGET, Names
from .save_audit_pages import Unsettled, Wrong

#: What a save made of the fields of its collection, where the request does not explain it.
OTHER_FIELDS = "row.fields:not_as_asked"
#: The save wrote more rows than the one that was asked for, or ended that one.
NOT_ONE_ROW = "row:not_one"
#: Why a value is not judged that took effect at an earlier time than the row's own.
PAST_VALUE = "value_of_the_past"


def same(one: Any, other: Any) -> bool:
    """Whether two values are one, with a reference to a page in either of its spellings."""
    return typed_storage.canonical_json({"": context_refs.stored_values(one)}) == typed_storage.canonical_json(
        {"": context_refs.stored_values(other)})


def written(args: Mapping[str, Any]) -> dict[str, Any]:
    """The values that a request gives its row. A status may stand beside the other changes of a plan item."""
    found = dict(args.get("item") or args.get("changes") or {})
    return found if args.get("status") is None else {**found, "status": args["status"]}


def wanted(args: Mapping[str, Any], manifest: Any, is_new: bool) -> dict[str, Any]:
    """The values that Python's writer makes of a request: each of the type that its field has, and those that a new plan item
    gets for the ones left out. A field of a Records collection has no default."""
    is_plan = _is_plan(manifest)
    values, _converted = (planning if is_plan else records).coerce_supplied(manifest, written(args))
    return planning._with_defaults(values) if is_plan and is_new else values


def _is_plan(manifest: Any) -> bool:
    return manifest.semantic_profile == "planning"


@dataclass(frozen=True)
class StoredRow:
    """The row that a save left, and as it was before. A new row has no earlier version, and one that comes back after it was
    taken back is made anew: only its number, its key and the count of its versions stay."""

    number: int
    #: The request id of the write.
    request: str | None
    key: str
    collection: str
    version: int
    earlier: int | None
    #: The manifest of its collection as it was at the save, and whether the collection got another one since.
    manifest: Any
    is_revised: bool
    values: dict[str, Any]
    body: str
    before: dict[str, Any]
    body_before: str
    #: The texts of the manifest around a write of its own, before the row, that gave the collection new fields, each with the
    #: access marks that the store holds of it.
    declared: tuple[tuple[str, str], ...] = ()


class StoredRows:
    """Reads the rows of the audit's saves, and tells which row a request named."""

    def __init__(self, conn: sqlite3.Connection, names: Names, manifest: Callable[[str, str], Any]) -> None:
        self._conn, self._names, self._manifest = conn, names, manifest

    def read(self, transition: str | None) -> StoredRow:
        """The one row that the write ``transition`` left."""
        stored = self._conn.execute(
            "SELECT e.row_id, t.request_id, e.item_key, t.collection_id, e.version_after, e.effect, e.version_before, "
            "c.manifest_path, m.manifest_text, "
            "m.manifest_version != c.manifest_version FROM txns AS t JOIN audit_effects AS e USING (txn_id) "
            "JOIN collections AS c ON c.collection_id = t.collection_id JOIN collection_manifests AS m "
            "ON m.collection_id = c.collection_id AND m.manifest_version = t.manifest_version_after "
            "WHERE t.transition_id = ? AND e.version_after IS NOT NULL", (transition,)).fetchall()
        effects, left = self._conn.execute(
            "SELECT count(*), count(version_after) FROM audit_effects JOIN txns USING (txn_id) WHERE transition_id = ?",
            (transition,)).fetchone()
        if effects > 1 or effects > left:
            raise Wrong(NOT_ONE_ROW)
        if len(stored) != 1:
            raise Unsettled("row_unknown")  # its receipt or its collection is missing, which the check of the row itself finds
        row, request, key, collection, version, effect, before, path, text, is_revised = stored[0]
        earlier = None if effect == "insert" and self._was_taken_back(row, before) else before
        return StoredRow(row, request, key, collection, version, earlier, self._manifest(path, text), bool(is_revised),
                         *typed_storage.version_values(self._conn, row, version),
                         *(({}, "") if earlier is None else typed_storage.version_values(self._conn, row, earlier)),
                         self._declared(collection, request))

    def _was_taken_back(self, row: int, version: int | None) -> bool:
        """Whether a write took the row back at ``version``. The save itself says so too when it calls its row new, and a core
        that is wrong about the one is wrong about the other."""
        return self._conn.execute("SELECT 1 FROM audit_effects WHERE row_id = ? AND effect = 'retract' AND version_before = ?",
                                  (row, version)).fetchone() is not None

    def _declared(self, collection: str, request: str | None) -> tuple[tuple[str, str], ...]:
        return tuple((text, marks) for text, marks in self._conn.execute(
            "SELECT m.manifest_text, m.governance_json FROM txns AS t JOIN collection_manifests AS m ON m.collection_id = t.collection_id "
            "AND m.manifest_version IN (t.manifest_version_before, t.manifest_version_after) "
            "WHERE t.collection_id = ? AND t.request_id = ? ORDER BY m.manifest_version", (collection, f"{request}:fields")))

    # --- the fields and the time of the values ------------------------------------------------

    def fields_given(self, args: Mapping[str, Any], stored: StoredRow) -> str | None:
        """What sets the fields that a save gave its collection apart from the ones that Python declares for the request. It
        declares the window and the deferral that a plan lacks, in a write of its own before the row
        (`plan_memory._with_own_fields`). That write leaves the access marks of the collection as they are."""
        if not stored.declared:
            return None
        (held, marks), (now, marks_now) = stored.declared[0], stored.declared[-1]
        before = self._manifest(stored.manifest.path, held)
        added = planning.fields_to_add(before, written(args)) if _is_plan(before) else None
        if not added or marks_now != marks:
            return OTHER_FIELDS
        due = automatic_collection.with_added_fields(held, added.fields) if added.fields else held
        if added.follow_up:
            due = automatic_collection.with_follow_up(due, added.follow_up)
        return None if now == due else OTHER_FIELDS

    def past(self, stored: StoredRow, asked: str | None, names: Mapping[str, Any]) -> dict[str, Any]:
        """The fields among ``names`` that held a later value than the time ``asked``, and what each had then. An edit leaves
        the row its own value of them (`timeline.place_update`)."""
        if asked is None:
            return {}
        try:
            at = timeline.parse(asked)
            if stored.earlier is None:
                return {}
            versions, facts = timeline.histories(self._conn, [stored.number])[stored.number]
            versions = [version for version in versions if version.row_version < stored.version]
            writes = {version.txn_id for version in versions}
            live = timeline.fold(versions, [fact for fact in facts if fact.txn_id in writes], names).live
        except (ValueError, typed_storage.TypedStorageError) as error:
            raise Unsettled(PAST_VALUE) from error
        return {name: None if (then := timeline.value_at(points, at)) is timeline.MISSING else then
                for name, points in live.items() if points and timeline.compare(at, points[-1].effective) < 0}

    def times(self, stored: StoredRow) -> tuple[str | None, dict[str, tuple[str, str, Any]]]:
        """The time that the store has for the version that a save left, and what the save put in the history of each field:
        its place, its time and its value."""
        stated = self._conn.execute("SELECT effective_at FROM version_effective WHERE row_id = ? AND row_version = ?",
                                    (stored.number, stored.version)).fetchone()
        return stated and stated[0], {
            name: (placement, at, value and json.loads(value)) for name, placement, at, value in self._conn.execute(
                "SELECT field_path, placement, effective_at, value_json FROM timeline_points WHERE row_id = ? AND row_version = ?",
                (stored.number, stored.version))}

    def retracted(self, stored: StoredRow) -> dict[str, Any]:
        """The values that a new row had before it was taken back, if it is one that came back."""
        return typed_storage.version_values(self._conn, stored.number, stored.version - 1)[0] if stored.version > 1 else {}

    # --- the collection and the row that a request names --------------------------------------

    def target(self, args: Mapping[str, Any], stored: StoredRow) -> Iterator[str | None]:
        """What sets the row that a save left apart from the one that ``args`` name, as `Names.target` says it of a page."""
        yield self._collection_named(str(args.get("collection") or ""), stored)
        if (name := next((name for name in ("record", "plan_item") if name in args), None)) is not None:
            yield OTHER_TARGET if stored.earlier is None else self._row_named(str(args[name]), args, stored)
        # A request for a new row, and a row that was there, or one under a key that Python does not give these values.
        elif stored.earlier is not None or not self._is_key_of_a_new_row(stored):
            yield OTHER_TARGET

    @staticmethod
    def _is_key_of_a_new_row(stored: StoredRow) -> bool:
        """Whether Python saves a new row of these values under the key of ``stored`` (`record_inputs.append`). It draws one
        where the natural key lacks a part, and a drawn key is no row's that was there before."""
        key = structured_collections.derived_item_key(stored.manifest, stored.values)
        return stored.version == 1 if key is None else stored.key == key

    def _collection_named(self, asked: str, stored: StoredRow) -> str | None:
        raw = asked.strip()
        identity = memory_refs.parse_memory_ref(raw) or memory_refs.normalize_id(raw)
        if identity is not None:
            return None if identity == stored.collection else OTHER_TARGET
        if not collection_refs.names_a_title(raw):
            path = structured_collections._reference_key(self._names.root, raw)
            if path == stored.manifest.path:
                return None
            is_another = self._conn.execute("SELECT 1 FROM collections WHERE manifest_path = ?", (path,)).fetchone() is not None
            # A collection can have moved since, and only the latest of its paths is known.
            return TARGET if stored.is_revised and not is_another else OTHER_TARGET
        if (key := vault.title_key(raw)) != vault.title_key(stored.manifest.title):
            return OTHER_TARGET
        # Python refuses a title that two collections of a profile have.
        return TARGET if self._titles.get(key, set()) - {stored.manifest.path} else None

    @functools.cached_property
    def _titles(self) -> dict[str, set[str]]:
        """The manifests that have a title, in the store and beside it, as they are now."""
        held = dict(self._names.loose or {})
        for path, text in self._conn.execute(
                "SELECT c.manifest_path, m.manifest_text FROM collections AS c JOIN collection_manifests AS m "
                "USING (collection_id, manifest_version)"):
            held[path] = vault.display_title_from_bytes(text.encode(), path)
        found: dict[str, set[str]] = {}
        for path, title in held.items():
            if title and path.endswith(f"/{structured_collections.MANIFEST_FILENAME}"):
                found.setdefault(vault.title_key(title), set()).add(path)
        return found

    def _row_named(self, asked: str, args: Mapping[str, Any], stored: StoredRow) -> str | None:
        try:
            named = collection_refs.row_reference(asked, profile=stored.manifest.semantic_profile)
        except OpError:
            return OTHER_TARGET
        if named.partition(".")[0] != page_ids.part_head(stored.key):
            return OTHER_TARGET
        # The version that stood needs no write of its own: an import leaves one without. Python looks for an older one among
        # the writes alone (`row_binding.named_version`).
        versions = {
            version for version, digest in self._conn.execute(
                "SELECT row_version, payload_hash FROM version_identity WHERE row_id = ?1 AND row_version = ?2 UNION "
                "SELECT version_after, hash_after FROM audit_effects WHERE row_id = ?1 AND version_after < ?2 "
                "AND hash_after IS NOT NULL", (stored.number, stored.earlier))
            if page_ids.part_id(stored.key, tokens.item_version(stored.collection, stored.key, version, digest)) == named}
        # Python takes no id from before the row was taken back, whatever its values are now.
        if not versions or self._conn.execute(
                "SELECT 1 FROM audit_effects WHERE row_id = ? AND effect = 'retract' AND version_before BETWEEN ? AND ?",
                (stored.number, max(versions), stored.earlier)).fetchone() is not None:
            return OTHER_VERSION
        if stored.earlier in versions:
            return None
        # It takes an earlier id unless something that the edit writes changed since.
        read = typed_storage.version_values(self._conn, stored.number, max(versions))
        is_moved = any(not same(read[0].get(name), stored.before.get(name)) for name in written(args)) or (
            args.get("body") is not None and read[1] != stored.body_before)
        return OTHER_VERSION if is_moved else TARGET
