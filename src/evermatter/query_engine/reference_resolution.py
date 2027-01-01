"""Resolve a declared row reference at read time, under the caller's own view of source, target and row.

``bind`` is the entry point. It checks that the caller may read the declaring field, the target
collection and the target's natural key, and returns a ``BoundReference``. ``BoundReference.resolve``
maps the field's values to the target rows the caller may read, and ``BoundReference.read`` reads
fields of such a row under the target's own field plan.

A value that names no row, a row the caller may not read and a value that cannot be a key all
resolve to ``None`` and cost the same, so a caller cannot probe which target rows exist. A caller who
cannot read the target collection gets the refusal for a collection that does not exist.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from functools import partial
from typing import Any

from .. import capabilities, state_paths
from .. import structured_collections as collections
from ..collection_store import derived_rows, governance, reference_declarations, typed_storage
from .errors import QueryError

#: Key values matched by one SQL statement, which keeps each statement's parameters few.
_CHUNK = 100
#: Distinct unresolved values a report lists before it says how many more there are.
MAX_UNRESOLVED_VALUES = 20


@dataclass(frozen=True, slots=True)
class Target:
    """One target row that a reference resolved to and the caller may read."""

    row_id: int
    item_key: str


def unresolved_values(pairs: Counter, rest: Callable[[set[str]], list[dict]] | None = None) -> dict:
    """The bounded list of distinct unresolved ``(reference, value)`` pairs, most rows first.

    ``pairs`` counts the rows holding each pair. The result also holds how many pairs there are. A cut list
    says how many it left out, and ``rest`` names for their references the calls that read them.
    """
    ranked = sorted(pairs.items(), key=lambda item: (-item[1], item[0][0], collections.reference_sort_key(item[0][1])))
    entries = [{"reference": name, "value": collections.reference_text(value), "rows": rows,
                # A composite value adds what each key field held, so one shelfmark in two libraries lists twice.
                **({"key": dict(value.parts)} if isinstance(value, collections.ReferenceValue) else {})}
               for (name, value), rows in ranked]
    left = entries[MAX_UNRESOLVED_VALUES:]
    calls = rest({entry["reference"] for entry in left}) if left and rest is not None else []
    return {"values": entries[:MAX_UNRESOLVED_VALUES], "truncated": bool(left), "total": len(entries),
            **({"omitted": len(left)} if left else {}), **({"rest": calls} if calls else {})}


def rest_calls(source: collections.CollectionManifest, chains, references: set[str]) -> list[dict]:
    """For each of ``references``, the row query that reads every row whose value did not resolve.

    ``chains`` are ``(dotted path, bound references along it)`` pairs. An order by the target's key, nulls
    first, puts the unresolved rows before all others. A path through a many-valued reference is refused,
    so there the query expands the reference in each row instead. A Planning collection takes no such
    query, so it gets no call.
    """
    if source.semantic_profile == "planning":
        return []
    paths = {name: hops for name, hops in chains if {name, name.split(".", 1)[0]} & references}
    calls = []
    for name, hops in paths.items():
        if any(other.startswith(f"{name}.") and len(paths[other]) > len(hops) for other in paths):
            continue  # the longer path fails wherever this one does
        query = {"version": 1, "select": list(hops[0].declaration.sources)}
        if hops[0].many:
            query["related"] = [{"field": name, "limit": 50}]
            shows = "each row's related items say which of its values are unresolved"
        else:
            query["order_by"] = [{"field": f"{name}.{hops[-1].manifest.schema.natural_key[0]}", "nulls": "first"}]
            shows = "the unresolved rows come first"
        calls.append({"reference": name, "shows": f"{shows}; follow next_cursor",
                      "call": capabilities.active_call_route(
                          "record_memory", {"action": "query", "collection": source.path, "query": query})})
    return calls


def row_released(session, lookup, item_key: str) -> bool:
    """Whether the caller may read the row ``item_key`` of an admitted collection, decided as `admit` decides it.

    ``lookup`` is the collection's `LookupAdmission`. A row whose basis cannot be built is not released,
    and reads like a withheld one.
    """
    if lookup.uniform:
        return True
    return _row_decided(session._authorization, lookup.collection_id, item_key, session.check)


def _row_decided(operation, collection_id: str, item_key: str, check: Callable[[], None]) -> bool:
    check()
    try:
        with closing(operation.iter_subjects(collection_id, row_key=item_key, include_held=False)) as subjects:
            subject = next(subjects, None)
        return subject is not None and operation.decision(subject).level >= 6
    except (ValueError, TypeError, collections.CollectionError):
        return False


def rows_released(session, lookup, row_ids: Iterable[int]) -> set[int]:
    """The rows of ``row_ids`` the caller may read in an admitted collection, each decided as `row_released` decides it.

    One read serves every row, so the cost is the rows asked for, never a statement a row. Rows of the
    store whose decision inputs are equal share one decision (`OperationAuthorization.released_rows`), so a
    policy that names thousands of rows costs a lookup a row. A row whose basis cannot be built is not
    released: when one stops the shared read, the rows it left are decided one by one, so that row alone
    reads like a withheld one.
    """
    wanted = sorted(set(row_ids))
    if lookup.uniform or not wanted:
        return set(wanted)
    # Every row of the batch is decided for one reader against one host configuration, so the connector
    # snapshot that each decision reads is taken once for the batch (`state_paths.resolution_scope`).
    with state_paths.resolution_scope():
        return _rows_released(session, lookup, wanted)


def row_filter(session, lookup) -> governance.RowFilter | None:
    """Which rows of an admitted collection the caller may read, as one statement tests each row, or None.

    None leaves each row to `rows_released`: a uniform collection needs no filter, and one whose rows
    are outside the store, or that `OperationAuthorization.row_filter` cannot describe, is decided by row.
    The decisions that build a filter are charged as row visits.
    """
    if lookup.uniform or lookup.source is not derived_rows.STORE:
        return None
    session.check()
    try:
        with state_paths.resolution_scope():
            found = session._authorization.row_filter(lookup.collection_id)
    except (ValueError, TypeError, collections.CollectionError):
        return None
    if found is not None:
        session.charge_visits(found.decisions)
    return found


def _rows_released(session, lookup, wanted: list[int]) -> set[int]:
    session.check()
    return decide_release(session._authorization, session.connection, lookup.collection_id, wanted,
                          check=session.check, batched=lookup.source is derived_rows.STORE,
                          items=lookup.source.items)


def decide_release(operation, connection, collection_id: str, wanted: list[int], *,
                   check: Callable[[], None] = lambda: None, batched: bool = True, items: str = "items") -> set[int]:
    """The rows of ``wanted`` that ``operation`` releases: together where it can, else each by itself.

    ``batched`` lets rows of the store whose decision inputs are equal share one decision
    (`OperationAuthorization.released_rows`). When that stops, or the rows are not the store's, one read
    decides each row by its subject; when a row stops that read, each row it left is decided by itself, so
    a row whose basis cannot be built reads like a withheld one alone. ``items`` holds the rows, and
    ``check`` runs between decisions.
    """
    released, decided = set(), set()
    if batched:
        try:
            released = operation.released_rows(collection_id, wanted)
        except (ValueError, TypeError, collections.CollectionError):
            pass  # each row is decided by itself below, so a row that cannot be read alone stays withheld
        else:
            check()
            return released
    try:
        with closing(operation.iter_subjects(collection_id, row_ids=wanted, include_held=False)) as subjects:
            for subject in subjects:
                check()
                decided.add(subject.row_id)
                if operation.decision(subject).level >= 6:
                    released.add(subject.row_id)
        return released
    except (ValueError, TypeError, collections.CollectionError):
        pass
    left = [row_id for row_id in wanted if row_id not in decided]
    keys = dict(connection.execute(
        f"SELECT row_id, item_key FROM {items} WHERE row_id IN (SELECT value FROM json_each(?))",
        (json.dumps(left),)).fetchall())
    return released | {row_id for row_id in left
                       if row_id in keys and _row_decided(operation, collection_id, keys[row_id], check)}


@dataclass(frozen=True, slots=True)
class ResolvedRow:
    """A row that a canonical row ref names and the caller may read."""

    lookup: object  # the collection's `LookupAdmission`
    row_id: int
    item_key: str


def resolve_row(session, ref: tuple[str, str, str]) -> ResolvedRow | None:
    """The row that ``ref`` (profile, collection id, item key, as `parse_row_ref` reads it) names, if the caller may read it.

    A missing row, a withheld row, a withheld collection, a row of another profile and a collection whose
    item keys the caller may not read all answer None and cost one visit, so the answer shows nothing
    about rows the caller may not read.
    """
    profile, collection_id, item_key = ref
    session.charge_visits(1)
    try:
        lookup = session.admit_lookup(collection_id)
    except QueryError as error:
        if error.code == "COLLECTION_NOT_FOUND":
            return None
        raise
    if not admits_item_keys(lookup.manifest, lookup.plan, stored=lookup.source is derived_rows.STORE):
        return None
    if lookup.manifest.semantic_profile != profile:
        return None
    session.check()
    row = session.connection.execute(
        f"SELECT row_id FROM {lookup.source.items} WHERE collection_id=? AND item_key=?",
        (collection_id, item_key)).fetchone()
    if row is None or not row_released(session, lookup, item_key):
        return None
    return ResolvedRow(lookup, row[0], item_key)


def label_fields(lookup) -> tuple[str, ...]:
    """The natural-key fields that may name a row of this lookup to its caller; none when the key is withheld."""
    return key_label_fields(lookup.manifest, lookup.plan)


def admits_item_keys(manifest, plan, *, stored=True):
    """Whether a row ref can be resolved by item key, regardless of which fields can label it."""
    return stored and not manifest.derived and not plan.item_key_withheld


def key_label_fields(manifest, plan) -> tuple[str, ...]:
    """The natural-key fields of `manifest` that may name a row to a caller under field plan `plan`.

    A label is the stored value, and a link names its page by a bare word too, so only an owner's label has one.
    """
    return () if plan.natural_key_withheld else tuple(
        name for name in manifest.schema.natural_key if name in plan.whole_fields
        and (plan.owner or manifest.schema.fields[name].type != "link"))


def label_of(values: Mapping[str, Any], fields: Sequence[str], item_key: str) -> str:
    """The label of a row from the values of its `label_fields`: those values joined, else its item key."""
    label = " / ".join(str(values[name]) for name in fields if values.get(name) not in (None, ""))
    return label or item_key


def row_label(session, row: ResolvedRow) -> str:
    """What names a resolved row to the caller: its natural-key values they may read, else its item key."""
    fields = label_fields(row.lookup)
    values = session.lookup_values(row.lookup.collection_id, row.row_id, fields) if fields else {}
    return label_of(session.read_by_view(values), fields, session.read_by_view(row.item_key))


def row_ids_for_keys(connection, items, collection_id, keys, *, check):
    """Look up item keys in batches that fit the query connection's bound string size."""
    from .runtime import _ADMISSION_BATCH

    rows = {}
    for offset in range(0, len(keys), _ADMISSION_BATCH):
        check()
        rows.update(connection.execute(
            f"SELECT item_key,row_id FROM {items} WHERE collection_id=? AND item_key IN (SELECT value FROM json_each(?))",
            (collection_id, json.dumps(keys[offset:offset + _ADMISSION_BATCH])),
        ).fetchall())
    return rows


class _RowLabeller:
    def __init__(self, session):
        self.session = session
        self._rows: dict[tuple[str, str, str], ResolvedRow | None] = {}
        self._unavailable: set[str] = set()
        self._unreadable_keys: set[str] = set()

    def __call__(self, ref: tuple[str, str, str]) -> Callable[[], str] | None:
        found = self._rows[ref] if ref in self._rows else resolve_row(self.session, ref)
        return None if found is None else partial(row_label, self.session, found)

    def unavailable(self, ref: tuple[str, str, str]) -> bool:
        return ref[1] in self._unavailable

    def unreadable_keys(self, ref: tuple[str, str, str]) -> bool:
        return ref[1] in self._unreadable_keys

    def prime(self, refs: Iterable[tuple[str, str, str]], *, other_visits: int = 0) -> None:
        """Resolve the distinct refs together. A withheld or absent collection is unavailable in either case."""
        grouped: dict[str, set[tuple[str, str, str]]] = {}
        for ref in refs:
            if ref not in self._rows:
                grouped.setdefault(ref[1], set()).add(ref)
        # Refuse the field before it takes any of the next field's visit allowance.
        self.session.charge_visits(other_visits + sum(map(len, grouped.values())))
        for collection_id, group in grouped.items():
            found = self._release(collection_id, group)
            self._rows.update((ref, found.get(ref)) for ref in group)

    def _release(self, collection_id, refs):
        try:
            lookup = self.session.admit_lookup(collection_id, visit_rows=False)
        except QueryError as error:
            if error.code == "COLLECTION_NOT_FOUND":
                self._unavailable.add(collection_id)
            elif error.code == "QUERY_UNAVAILABLE":
                # This collection cannot be read now. The refs into the others still resolve.
                self._unreadable_keys.add(collection_id)
            else:
                raise
            return {}
        if not admits_item_keys(lookup.manifest, lookup.plan, stored=lookup.source is derived_rows.STORE):
            self._unreadable_keys.add(collection_id)
            return {}
        profile = lookup.manifest.semantic_profile
        keys = sorted(key for kind, _, key in refs if kind == profile)
        rows = row_ids_for_keys(self.session.connection, lookup.source.items, collection_id, keys,
                                check=self.session.check)
        released = rows_released(self.session, lookup, rows.values())
        return {(profile, collection_id, key): ResolvedRow(lookup, row_id, key)
                for key, row_id in rows.items() if row_id in released}


def row_labeller(session, *, batch=False):
    """A link projector's row resolver. Each readable row's label is deferred until requested."""
    if batch:
        return _RowLabeller(session)

    def label(ref: tuple[str, str, str]) -> Callable[[], str] | None:
        found = resolve_row(session, ref)
        return None if found is None else partial(row_label, session, found)

    return label


def bind(session, source_collection_id: str, dotted_path: str) -> BoundReference:
    """Bind the reference that ``dotted_path`` declares on a source collection to ``session``.

    ``dotted_path`` is ``ReferenceDeclaration.dotted``: a field name, or ``field.member`` for a
    property of the objects in an array. Every refusal is a ``QueryError`` that holds no fact about
    the target beyond what the caller may read. Each check below runs before the next so that no
    later check can reveal something that an earlier one withholds.
    """
    source = session.admit_lookup(source_collection_id)
    declaration = next((found for found in collections.declared_references(source.manifest.schema)
                        if found.dotted == dotted_path), None)
    # An undeclared path and a withheld one read the same, so the error tells nothing about hidden fields.
    if declaration is None or not source.plan.admits_reference(declaration):
        raise QueryError("QUERY_FIELD_UNAVAILABLE", "this field is not available to resolve")
    target = session.admit_lookup(declaration.collection)
    if target.plan.natural_key_withheld:
        raise QueryError("QUERY_FIELD_UNAVAILABLE", "this field is not available to resolve")
    # A target whose key has changed since the declaration was accepted is no longer one this resolver can match.
    try:
        reference_declarations.require_target_shape(
            target.manifest, declaration, derived=False, field=declaration.location)
    except collections.CollectionError:
        raise QueryError("QUERY_UNAVAILABLE", "this reference's target can no longer be matched by key") from None
    if target.source is not derived_rows.STORE:
        raise QueryError("QUERY_UNAVAILABLE", "this reference's target can no longer be matched by key")
    return BoundReference(session, declaration, target)


class BoundReference:
    """One declared reference, ready to resolve values and read target rows for one session.

    ``manifest`` is the target manifest as the caller may see it, and ``many`` says whether the
    declared field holds several values per source row.
    """

    def __init__(self, session, declaration: collections.ReferenceDeclaration, target):
        self.session = session
        self.declaration = declaration
        self._target = target
        self._found: dict[str | collections.ReferenceValue, Target | None] = {}
        self._links = None

    @property
    def collection_id(self) -> str:
        return self._target.collection_id

    @property
    def basis(self):
        """The subject basis of the target's admission: manifest hash, type and declaration."""
        return self._target.basis

    @property
    def manifest(self) -> collections.CollectionManifest:
        return self._target.manifest

    @property
    def many(self) -> bool:
        return self.declaration.many

    def resolve(
        self, values: Iterable[str | collections.ReferenceValue],
    ) -> dict[str | collections.ReferenceValue, Target | None]:
        """Map each distinct value to the target row it names, or None when no row it names is released.

        A value matches the target's natural key, exactly: case and spaces count, and text is
        compared in NFC. A canonical row reference matches that row's item key, and only when it names
        this target collection.
        """
        distinct = list(dict.fromkeys(values))
        fresh = [value for value in distinct if value not in self._found]
        if fresh:
            # One visit for each value whatever it resolves to, so the cost shows nothing about the target.
            self.session.charge_visits(len(fresh))
            self._found.update(self._lookup(fresh))
        return {value: self._found[value] for value in distinct}

    def read(self, target: Target, fields: Sequence[str]) -> dict:
        """The named fields of a resolved target row, under the target's field plan.

        A field that the caller may not read raises QUERY_FIELD_UNAVAILABLE. A link in a field is
        dropped when the caller may not read the page it names, as in any other query.
        """
        return self._readable(self.session.lookup_values(self.collection_id, target.row_id, fields))

    def read_many(self, targets: Sequence[Target], fields: Sequence[str]) -> Iterator[tuple[Target, dict]]:
        """Each of ``targets`` with what `read` gives for it, from one statement instead of one for each row.

        A filter through a link reads every row it resolves to, and a statement a row ran out of the
        interactive time at a few thousand rows. Rows come one by one, so the caller can stop at its bound.
        """
        if not targets:
            return
        from . import reductions

        by_row = {target.row_id: target for target in targets}
        sql, decode = reductions._scan_sql(
            self.session, self.collection_id, self._target.layout,
            "i.row_id IN (SELECT value FROM json_each(?))", tuple(sorted(fields)), with_row_id=True)
        self.session.check()
        with closing(self.session.connection.execute(sql, (self.collection_id, json.dumps(list(by_row))))) as rows:
            for raw in rows:
                try:
                    row_id, values = decode(raw)
                except (typed_storage.TypedStorageError, ValueError, TypeError) as error:
                    raise QueryError("QUERY_UNAVAILABLE") from error
                yield by_row[row_id], self._readable(values)
        self.session.check()

    def _readable(self, values: dict) -> dict:
        """``values`` of a target row without the links to pages that the caller may not read."""
        # Lazy, as in `route.run`: that module imports the whole record layer.
        from ..record_governance import _LinkProjector

        schema = self.manifest.schema.fields
        if any(_LinkProjector.carries_links(schema[name]) for name in values):
            if self._links is None:
                operation = self.session._authorization
                # The session's own authorization snapshot decides links, as it decides rows.
                self._links = _LinkProjector.create(self.session._root, self.manifest, policy=operation.policy,
                                                    authorize_path=operation.allows_file,
                                                    row_label=row_labeller(self.session),
                                                    link_text=self.session.link_text)
            values = self._links(values)
        return self.session.read_by_view(values)

    def _lookup(self, values: list[str | collections.ReferenceValue]) -> dict[
            str | collections.ReferenceValue, Target | None]:
        found: dict[str | collections.ReferenceValue, Target | None] = dict.fromkeys(values)
        by_item_key: dict[str, list] = {}
        by_natural_key: dict[str, list] = {}
        for value in values:
            ref = collections.parse_row_ref(value) if isinstance(value, str) else None
            if ref is not None:
                # A row reference to another collection is not a key that happens to spell like one.
                if ref[:2] == (self.manifest.semantic_profile, self.collection_id):
                    by_item_key.setdefault(ref[2], []).append(value)
                continue
            # The inverse index builds this key with the same function, so the two cannot name different rows.
            serialized = collections.reference_natural_key(self.manifest.schema, value)
            if serialized is not None:  # a value that cannot be this key names no row
                by_natural_key.setdefault(serialized, []).append(value)
        for column, wanted in (("item_key", by_item_key), ("natural_key", by_natural_key)):
            for matched, row_id, item_key in self._rows(column, list(wanted)):
                if self._released(item_key):
                    for value in wanted[matched]:
                        found[value] = Target(row_id, item_key)
        return found

    def _rows(self, column: str, keys: list[str]):
        """The ``(matched key, row id, item key)`` of each target row whose ``column`` is one of ``keys``."""
        for start in range(0, len(keys), _CHUNK):
            chunk = keys[start:start + _CHUNK]
            self.session.check()
            # ``column`` is one of two fixed names from `_lookup`, never caller text.
            yield from self.session.connection.execute(
                f"SELECT {column}, row_id, item_key FROM {self._target.source.items} "
                f"WHERE collection_id=? AND {column} IN ({','.join('?' * len(chunk))})",
                (self.collection_id, *chunk)).fetchall()

    def _released(self, item_key: str) -> bool:
        """Whether the caller may read this target row, decided as `admit` decides it."""
        return row_released(self.session, self._target, item_key)


def bind_inverse(session, source_id: str, dotted: str, queried_id: str) -> BoundInverse:
    """Bind one inverse expansion: a source declaration that names the queried collection.

    The checks run in refusal order so that no later check reveals something an earlier
    one withholds: a missing or withheld source reads COLLECTION_NOT_FOUND exactly like a
    forward target; an undeclared, withheld or other-target declaration and a withheld
    natural key on the queried collection all read QUERY_FIELD_UNAVAILABLE.
    """
    source = session.admit_lookup(source_id)
    declaration = next((found for found in collections.declared_references(source.manifest.schema)
                        if found.dotted == dotted), None)
    if (declaration is None or declaration.collection != queried_id
            or not source.plan.admits_reference(declaration)):
        raise QueryError("QUERY_FIELD_UNAVAILABLE", "this field is not available to resolve")
    if session._field_plans[queried_id].natural_key_withheld:
        raise QueryError("QUERY_FIELD_UNAVAILABLE", "this field is not available to resolve")
    return BoundInverse(session, source, declaration)


class BoundInverse:
    """One inverse expansion, ready to list the source rows that name each returned row.

    ``manifest`` and ``plan`` describe the source as the caller may see it; candidate
    source rows are filtered by the same release decision a forward target applies.
    """

    def __init__(self, session, lookup, declaration: collections.ReferenceDeclaration):
        self.session = session
        self._source = lookup
        self.declaration = declaration
        self._links = None

    @property
    def collection_id(self) -> str:
        return self._source.collection_id

    @property
    def basis(self):
        return self._source.basis

    @property
    def manifest(self) -> collections.CollectionManifest:
        return self._source.manifest

    @property
    def dotted(self) -> str:
        return self.declaration.dotted

    def ready(self, conn) -> bool:
        """Whether the source declaration's index is built, from its state row."""
        row = conn.execute(
            "SELECT ready FROM item_reference_state WHERE collection_id=? AND field_path=?",
            (self.collection_id, self.dotted)).fetchone()
        return row is not None and bool(row[0])

    def candidates(self, conn, natural_key, item_key) -> list[tuple[int, str]]:
        """The distinct (source row id, item key) pairs whose match names this target row."""
        keys = [key for key in (natural_key, f"ref:{item_key}") if key is not None]
        if not keys:
            return []
        return [(row_id, key) for row_id, key in conn.execute(
            "SELECT DISTINCT r.row_id, i.item_key FROM item_references r"
            " JOIN items i ON i.row_id = r.row_id WHERE r.collection_id=? AND r.field_path=?"
            f" AND r.match IN ({','.join('?' * len(keys))})",
            (self.collection_id, self.dotted, *keys)).fetchall()]

    def released(self, item_key: str) -> bool:
        """Whether the caller may read this source row, decided as `admit` decides it."""
        return row_released(self.session, self._source, item_key)

    def read(self, row_id: int) -> dict:
        """The source row's released fields, under the source field plan."""
        from ..record_governance import _LinkProjector

        fields = sorted(self._source.plan.whole_fields)
        values = self.session.lookup_values(self.collection_id, row_id, fields)
        schema = self.manifest.schema.fields
        if any(name in schema and _LinkProjector.carries_links(schema[name]) for name in values):
            if self._links is None:
                # One projector for every source row, as a forward reference keeps one for every target.
                operation = self.session._authorization
                self._links = _LinkProjector.create(self.session._root, self.manifest, policy=operation.policy,
                                                    authorize_path=operation.allows_file,
                                                    row_label=row_labeller(self.session),
                                                    link_text=self.session.link_text)
            values = self._links(values)
        return self.session.read_by_view(values)
