"""Exact title lookup over bounded, fully admitted native Records collections."""

from __future__ import annotations

import datetime as dt
import itertools
import json
import logging
import sqlite3
from collections.abc import Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass, replace
from typing import Any

from .. import collection_refs, memory_refs, row_name_index, row_names, vault
from .. import structured_collections as collections
from ..cli_ops import OpError
from ..governance import egress, policy
from ..query_engine import cursors, ir, runtime, typed_sql
from ..query_engine.errors import QueryError
from ..query_engine.typed_rows import decode_item_key
from . import (
    connection,
    field_admission,
    governance,
    index_migrations,
    native_identity,
    native_metadata,
    native_rows,
    ownership,
    query_freshness,
    row_ages,
    typed_storage,
)
from .native_projections import NativeProjectionPlan


def _limits() -> runtime.QueryLimits:
    """The Records query limits, read per call like the other Records readers, so the profile in force applies."""
    return runtime.QueryLimits(profile="records")


log = logging.getLogger(__name__)
_MAX_PAGE = 100  # The Records filtered-page load target.
_PAGE_RESERVE = 6 * 1024  # Coverage, summary and the opaque continuation share the wire budget.
_PAGE_WIRE_BYTES = runtime.MAX_RESULT_BYTES - _PAGE_RESERVE


def deadline():
    return runtime.current_deadline() or runtime.Deadline(_limits().timeout_ms)


def check_ownership():
    active = runtime.current_deadline()
    if active is not None and active.expired() is not None:
        raise ownership.unavailable()


_FILTER_INSTEAD = "Query one collection with a filter on its title field instead."
# Outcomes that a retry cannot change name the change that would, and a wait on another service names it.
# Any other code is transient.
_SUMMARIES = {  # nosemgrep: ep-word-dict -- keyed by the closed refusal codes that reach this module, not vocabulary.
    "WRITER_COORDINATOR_UNAVAILABLE": "Exact-title lookup could not check Records: the service did not confirm in "
                                      "time which process may write to them. Send the same request again in a moment.",
    "TITLE_LOOKUP_NOT_SET_UP": "No Records collection here is set up for exact-title lookup. " + _FILTER_INSTEAD
                               + " To set one up, declare title_lookup in the manifest with a one-field index on its title.",
    "TITLE_LOOKUP_INCOMPLETE": "No Records collection set up for exact-title lookup could be checked in full. "
                               + _FILTER_INSTEAD,
    "TITLE_LOOKUP_UNSUPPORTED": "Exact-title lookup is not available for this collection or connection. "
                                + _FILTER_INSTEAD,
    "COLLECTION_DISCOVERY_LIMIT": "There are too many collections to check for an exact title. " + _FILTER_INSTEAD,
    "QUERY_COST_LIMIT": "Exact-title lookup would read more than one request allows. " + _FILTER_INSTEAD,
    "QUERY_RESULT_TOO_LARGE": "A matching row is too large for the reply. "
                              "Remove identifying fields from title_lookup details in the collection's manifest.",
}


def unavailable(code="QUERY_UNAVAILABLE"):
    summary = _SUMMARIES.get(code, "Exact-title lookup could not check Records. Retry shortly.")
    return {"summary": summary, "coverage": "unavailable", "matches": [], "diagnostics": {"code": code}}


def _unchecked_note(unchecked):
    """Say which visible collections the lookup left out, so a miss is never read as a whole-Records miss."""
    parts = []
    for status, verb in (("not_set_up", "{} not set up for exact-title lookup"),
                         ("not_supported", "cannot use exact-title lookup"),
                         ("incomplete", "could not be checked in full")):
        if count := unchecked.get(status):
            noun = "" if parts else f" Records collection{'s' if count > 1 else ''}"
            parts.append(f"{count}{noun} {verb.format('are' if count > 1 else 'is')}")
    return f" {' and '.join(parts)}." if parts else ""


@dataclass(frozen=True, slots=True)
class _Admitted:
    manifest: collections.CollectionManifest
    details: tuple[str, ...]
    #: None for a collection whose rows no query relation holds. Its rows are found by the name index alone.
    projection: NativeProjectionPlan | None
    #: None for a collection that keeps each row as a document.
    layout: typed_storage.Layout | None
    compiled: typed_sql.CompiledRows | None
    #: The declared fields, or None for a caller whose field plan withholds one (`row_ages.Shown.fields`).
    fields: Mapping[str, Any] | None
    names: tuple[str, ...] = ()
    selected: str = ""


@dataclass(frozen=True, slots=True)
class _Release:
    title: str
    selector: str | None
    limit: int
    as_of: str
    private: bool
    binding: dict[str, str]
    verified: bool = False


def _query(collection_id, field, title, limit):
    source = ir.Source("collections", collection_id, "records")
    return ir.Query(
        source=source, select=ir.Project(()), where=ir.Filter("eq", ir.Field(source, field, "string"), title),
        joins=(), aggregate=None, having=None, order_by=ir.Sort((ir.SortKey(ir.Field(source, ir.ITEM_KEY_FIELD, "string")),)),
        page=ir.Page(limit), execution_profile="records",
    )


def _names(selector, title, path, cid):
    selector = selector.strip()
    if collection_refs.names_a_manifest(selector):
        return selector == path or memory_refs.normalize_id(selector.rsplit("/", 1)[-1]) == cid
    return vault.title_key(selector) == vault.title_key(title)


def _visible_manifests(session, proof, selector, files):
    operation = session._authorization
    original = selector
    named = selector is not None and collection_refs.names_a_manifest(selector.strip())
    # A delegated session may name individual rows. This lookup never widens a row-specific grant.
    if operation.context is not None:
        raise QueryError("TITLE_LOOKUP_UNSUPPORTED")
    if operation.failed or operation.policy.blocked or operation.access_blocked:
        raise QueryError("QUERY_UNAVAILABLE")
    if named:
        entry = proof.selected(operation.root, selector)
        entries = () if entry is None else (entry,)
        selector = None
    else:
        entries = proof.entries
    ids = tuple(entry["collection_id"] for entry in entries
                if entry.get("semantic_profile") == "records" and entry["collection_id"] in proof.admitted)
    # A named collection may have appeared after the outer pin. Track what the nested reader actually found.
    if named:
        for cid in ids:
            connection.track_release_collection(session.connection, cid)
    store_id = proof.marker["store_id"]
    title_key = vault.title_key(selector) if selector is not None else None
    found = []
    for subject, contract, text, key_scheme in governance.manifest_catalogue(
            operation, ids, store_id=store_id, check=session.check):
        if operation.decision(subject, session=False).level < governance.egress.LEVEL_FULL:
            continue
        manifest = collections.parse_manifest_bytes(operation.root, subject.basis.identity, text.encode())
        if (manifest.collection_id != subject.collection_id
                or manifest.manifest_version.hash != subject.basis.manifest_hash):
            raise QueryError("QUERY_UNAVAILABLE")
        if title_key is None or vault.title_key(manifest.title) == title_key:
            found.append((manifest, contract, key_scheme))
    if selector is not None and (len(found) > 1 or found and any(_names(original, *row) for row in files())):
        # A file collection with the same title makes the name ambiguous, as it does for a titled Records read.
        raise QueryError("AMBIGUOUS_COLLECTION", "Use a collection reference to select one collection with that name.")
    if not found and (selector is not None or named):
        if any(_names(original, *row) for row in files()):  # Swept only once the store has no match.
            raise QueryError("TITLE_LOOKUP_UNSUPPORTED")
        raise no_collection()
    return found


def no_collection() -> QueryError:
    """The refusal of a lookup in a collection that is not there. A withheld collection answers as an absent one."""
    return QueryError("COLLECTION_NOT_FOUND", "No Records collection with that name is available. "
                      "Check the name, or leave out collection to search all Records.")


def _older_layout(conn, cid):
    """No query relation and the layout of a collection that keeps an older row format, or None for any other state.

    A collection keeps the format that it was made with until it is migrated, and the name index covers it all the same.
    """
    try:
        encoding = typed_storage.collection_encoding(conn, cid)
        if encoding == typed_storage.JSON_V1:
            return None, None
        return (None, typed_storage.require_layout(conn, cid)) if encoding == typed_storage.TYPED_V1 else None
    except (typed_storage.TypedStorageError, ValueError, TypeError, KeyError):
        return None


def _scope(session, request, store_path, stack):
    """Certify all visible declarations and relevant revisions before seeking any rows."""
    operation = session._authorization
    conn = session.connection
    proof = ownership.resolve(operation.root, conn=conn, private=request.private, path=store_path,
                              check=session.check)
    if proof.marker is None:
        raise QueryError("QUERY_UNAVAILABLE")
    store_id = proof.marker["store_id"]
    catalogue, plans, dependencies = {}, {}, {}
    from .. import record_governance, records_rows

    index = None
    sources = {}
    if row_names.enabled() and records_rows.edits_whole(operation.root):
        index = stack.enter_context(row_name_index.snapshot(operation.root, conn))
    keys = row_names.keys(request.title, index.stops) if index else ()

    def files():
        # A visible file collection is one this lookup cannot read. Its sweep reads no store collection.
        return record_governance.visible_file_collections(operation.root, proof, semantic_profile="records")

    if request.selector is None:
        catalogue.update((f"file:{path}", "not_supported") for _title, path, _cid in files())
    declared = []
    for manifest, contract, key_scheme in _visible_manifests(session, proof, request.selector, files):
        cid = manifest.collection_id
        if index:
            source = ("names" if keys and cid in index.current else "behind" if keys and cid in index.behind
                      else "derived" if manifest.derived else "outside" if cid in index.uncovered else "declared")
            sources[cid] = (source, index.generations.get(cid))
        if index and sources[cid][0] == "names":
            declared.append((manifest, contract, key_scheme))
        elif manifest.title_lookup is None or not manifest.title_lookup.indexed:
            catalogue[manifest.collection_id] = "not_set_up"
        else:
            declared.append((manifest, contract, key_scheme))
    mappings = field_admission.catalogue_mappings(
        conn, [manifest.collection_id for manifest, _, _ in declared], max_rows=session.limits.max_row_visits,
        max_bytes=session.limits.max_state_bytes, check=session.check,
    )
    row_metadata = operation.collections_declaring_row_metadata([manifest.collection_id for manifest, _, _ in declared])
    for manifest, contract, key_scheme in declared:
        session.check()
        declaration = manifest.title_lookup
        cid = manifest.collection_id
        plan = field_admission.resolve(operation, manifest, catalogue=field_admission.CatalogueFields(
            store_id, key_scheme, mappings.get(cid, ())))
        fields = plan.whole_fields
        using_names = index and sources[cid][0] == "names"
        names = tuple(name for name in row_name_index.fields(manifest) if name in fields) if using_names else ()
        if not using_names and declaration.field not in fields:
            catalogue[cid] = "not_set_up"  # A withheld title declaration answers as an absent one.
            continue
        details = tuple(name for name in declaration.details if name in fields) if declaration else ()
        if index:
            details = tuple(dict.fromkeys((*manifest.schema.natural_key, *details)))
        candidates = (*manifest.schema.natural_key, *(names if using_names else (declaration.field,)), *details)
        # A match names its row by the item key.
        if (plan.natural_key_withheld or plan.item_key_withheld or any(manifest.schema.fields[name].references is not None
                                           for name in manifest.schema.natural_key)
                or not operation.admits_all_native_summary_rows(manifest, contract, check=session.check,
                                                                row_metadata=cid in row_metadata)):
            catalogue[cid] = "incomplete"
            continue
        dependencies[cid] = candidates
        plans[cid] = (manifest, details, names, plan.binding(candidates),
                      manifest.schema.fields if plan.holds_every_field(manifest) else None)

    layouts = index_migrations.ready_native_layouts(conn, tuple(plans), check=session.check, skip_invalid=index is not None)
    bases = query_freshness.uniform_bases(conn, dependencies, check=session.check)
    visible, grants, admitted = [], [], []
    for cid, (manifest, details, names, field_grants, whole_fields) in plans.items():
        session.check()
        declaration = manifest.title_lookup
        by_name = index and sources[cid][0] == "names"
        found = layouts.get(cid) or (_older_layout(conn, cid) if by_name else None)
        if found is None or cid not in bases:
            catalogue[cid] = "incomplete"
            continue
        projection, layout = found
        if by_name:
            compiled = None
            generation = projection.generation if projection else layout.generation if layout else 0
            catalogue[cid] = (manifest.title, manifest.path, generation, names, details)
        else:
            if not any(
                    scalar.field == declaration.field and scalar.kind == "string" and scalar.path == (declaration.field,)
                    for scalar in projection.scalars):
                catalogue[cid] = "incomplete"
                continue
            query = _query(cid, declaration.field, request.title, request.limit)
            compiled = typed_sql.compile_rows(query, projection, as_of=request.as_of)
            if not compiled.page_bound or not compiled.usable_index or compiled.residual:
                catalogue[cid] = "incomplete"
                continue
            catalogue[cid] = (manifest.title, manifest.path, projection.generation, declaration.field, details)
        visible.append((cid, cursors._hash(bases[cid])))
        grants.append((cid, field_grants))
        admitted.append(_Admitted(manifest, details, projection, layout, compiled, whole_fields, names))

    binding = cursors.caller_binding(session, _query("", "", request.title, request.limit))
    binding["query"] = cursors._hash(["records-title", request.title, request.selector, request.limit])
    binding["schema"] = cursors._hash(sorted(catalogue.items()))
    binding["authorization"] = cursors._hash([binding["authorization"], grants])
    binding["visible"] = cursors._hash(visible)
    unchecked = {}
    for status in catalogue.values():
        if isinstance(status, str):
            unchecked[status] = unchecked.get(status, 0) + 1
    if index:
        binding["schema"] = cursors._hash([binding["schema"], sorted(sources.items()), row_name_index.rules(index.stops)])
        unchecked = {cid: sources.get(cid, ("file",))[0] for cid, status in catalogue.items()
                     # nosemgrep: ep-word-membership -- the closed states of the row name index, set by code
                     if isinstance(status, str) or sources[cid][0] in ("behind", "outside", "derived")}
        for cid in unchecked:
            if unchecked[cid] == "outside" and catalogue[cid] == "not_set_up":
                unchecked[cid] = "undeclared"
    unread = {manifest.collection_id: manifest.title for manifest, _, _ in declared
              if catalogue[manifest.collection_id] == "incomplete"}
    return binding, unchecked, unread, admitted, index, keys


def _execute_arms(session, arms, *, order_by, limit=None):
    """Run contiguous, already ordered groups within the SQLite statement bounds."""
    if not arms:
        return []
    conn = session.connection
    bind_limit = conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) - int(limit is not None)
    group_size = min(conn.getlimit(sqlite3.SQLITE_LIMIT_COMPOUND_SELECT),
                     bind_limit // max(len(bindings) for _, bindings in arms))
    if group_size < 1:
        raise QueryError("QUERY_COST_LIMIT")
    rows = []
    for start in range(0, len(arms), group_size):
        session.check()
        group = arms[start:start + group_size]
        sql = " UNION ALL ".join(statement for statement, _ in group) + " ORDER BY " + order_by
        arguments = [value for _, bindings in group for value in bindings]
        if limit is not None:
            sql += " LIMIT ?"
            arguments.append(limit - len(rows))
        with closing(conn.execute(sql, arguments)) as cursor:
            rows.extend(cursor)
        if limit is not None and len(rows) == limit:
            break
    return rows


def _seek_arm(scope, rank, request, limit, after):
    manifest, projection = scope.manifest, scope.projection
    compiled = scope.compiled
    if after is not None:
        query = _query(manifest.collection_id, manifest.title_lookup.field, request.title, request.limit)
        compiled = typed_sql.compile_rows(query, projection, as_of=request.as_of,
                                         after=(native_identity.encode(after, projection.layout.identity),))
    if not compiled.seeks:
        return None
    if len(compiled.seeks) != 1:
        raise QueryError("QUERY_UNAVAILABLE")  # Title equality and one identity cut form a single interval.
    seek = compiled.seeks[0]
    relation = projection.read_relation("main", index=compiled.usable_index)
    return (f"SELECT * FROM (SELECT ? AS rank,p.row_id,p.item_key FROM {relation} p "
            f"WHERE {seek.where_sql} ORDER BY {seek.order_sql} LIMIT ?)",
            (rank, *seek.params, limit))


class _UncheckedCollection(Exception):
    """An admitted collection whose hits cannot be released on this lookup."""


class _ContradictedName(_UncheckedCollection):
    """A row that does not hold the name that a current index has for it."""


_READ_ERRORS = (typed_storage.TypedStorageError, QueryError, KeyError, ValueError, sqlite3.DatabaseError)


def _local_read_failure(error):
    if isinstance(error, QueryError):
        return error.code in ("QUERY_UNAVAILABLE", "QUERY_RESULT_TOO_LARGE")
    if isinstance(error, sqlite3.DatabaseError):
        return (getattr(error, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_ERROR, sqlite3.SQLITE_CORRUPT)
    return True


def _hydrate(session, scopes, page, *, isolate=False):
    if not page:
        return
    # Physical bytes are only part of the live state. Leave room for SQLite sorting,
    # decoded strings, row objects, reconstruction metadata and the accumulated reply.
    physical_budget = session.limits.max_state_bytes // 8
    row_budget = min(_PAGE_WIRE_BYTES, physical_budget)
    if row_budget < 2:
        raise QueryError("QUERY_COST_LIMIT")
    batch_size = physical_budget // row_budget
    while page:
        older = scopes[page[0][0]].projection is None
        batch = list(itertools.takewhile(lambda hit: (scopes[hit[0]].projection is None) == older, page[:batch_size]))
        prepared = ()
        try:
            if older:
                hydrated = _read_older(session, scopes, batch, row_budget)
            else:
                prepared = _prepare_batch(session, scopes, batch, row_budget)
                hydrated = _decode_batch(session, scopes, *prepared, row_budget)
            # Finish decoding before releasing any of this batch, so it can be split on a local failure.
            if isolate:
                hydrated = list(hydrated)
        except native_metadata.PageMetadataBudgetExceeded:
            hydrated = None
        except _READ_ERRORS as error:
            if not isolate or not _local_read_failure(error):
                raise
            if len(batch) == 1:
                raise _UncheckedCollection(scopes[batch[0][0]].manifest.collection_id) from error
            hydrated = None
        if hydrated is None:
            # A later wide match must not erase the fitting prefix. Keep the same
            # order while making the next batch small enough to decode.
            if len(batch) == 1:
                yield batch[0][1], None
                return
            batch_size = len(batch) // 2
            continue
        yield from hydrated
        del prepared, hydrated
        page = page[len(batch):]


def _read_older(session, scopes, page, row_budget):
    """`_decode_batch` for rows of an older format, which one statement cannot read beside those of a query relation."""
    conn = session.connection
    for rank, row_id, _ in page:
        session.check()
        scope = scopes[rank]
        cid = scope.manifest.collection_id
        key = conn.execute("SELECT item_key FROM items WHERE row_id=? AND collection_id=?", (row_id, cid)).fetchone()
        if key is None:
            raise QueryError("QUERY_UNAVAILABLE")
        selection = dict.fromkeys((scope.selected, *scope.details), field_admission.WHOLE_SUBTREE)
        try:
            values = session.whole_values(row_id, scope.layout, selection, max_bytes=row_budget)
        except QueryError as error:
            if error.code != "QUERY_RESULT_TOO_LARGE":
                raise
            yield row_id, None
            continue
        yield row_id, _match(session, scope, key[0], values)


def _match(session, scope, key, values):
    """A match of the reply from the values of its row."""
    manifest = scope.manifest
    item_key = decode_item_key(scope.layout, key)
    name = scope.selected or manifest.title_lookup.field
    title = values[name] if name in scope.details else values.pop(name)
    row = {"title": title, "details": session.read_by_view(values),
           "collection": {"title": manifest.title, "ref": memory_refs.memory_ref(manifest.collection_id)},
           "record_ref": collections.record_ref(manifest.collection_id, item_key)}
    if scope.selected:
        row["field"] = name
    return row


def _prepare_batch(session, scopes, page, row_budget):
    grouped = {}
    for rank, row_id, _ in page:
        grouped.setdefault(rank, []).append(row_id)
    metadata = native_metadata.ScalarPageMetadata(
        session.connection, check=session.check, max_state_bytes=session.limits.max_state_bytes // 4,
    )
    projections = {}
    for rank in grouped:
        scope = scopes[rank]
        selected = (scope.selected or scope.manifest.title_lookup.field, *scope.details)
        dense = dict.fromkeys((name for name in selected if name in scope.layout.fields), field_admission.WHOLE_SUBTREE)
        residual = dict.fromkeys((name for name in selected if name not in dense), field_admission.WHOLE_SUBTREE)
        prepared = native_rows.prepare_dense_selection(session.connection, scope.layout, dense,
            max_bytes=row_budget, check=session.check, bound_selected=True, page_metadata=metadata, include_whole_json=True)
        if prepared is None:
            raise QueryError("QUERY_UNAVAILABLE")
        columns, decode, _, collect = prepared
        projections[rank] = columns, decode, collect, residual
    width = max(len(columns) + bool(residual) for columns, _, _, residual in projections.values())
    arms = []
    for rank, ids in grouped.items():
        scope = scopes[rank]
        columns, _, _, residual = projections[rank]
        if residual:
            columns = (*columns, "typeof(t.r)")
        selected = ",".join((*columns, *("NULL",) * (width - len(columns))))
        # The page drives primary-key joins. Padding allows different layouts in one statement.
        arms.append((f"SELECT ?,page.key,i.item_key,{selected} FROM json_each(?) page "
                     f"LEFT JOIN {scope.layout.items} i ON i.row_id=page.value AND i.collection_id=? "
                     f"LEFT JOIN {scope.layout.current_relation} t ON t.row_id=i.row_id",
                     (rank, json.dumps(ids), scope.manifest.collection_id)))
    physical_rows = _execute_arms(session, arms, order_by="1,2")
    for rank, _, _, *physical in physical_rows:
        columns, _, collect, _ = projections[rank]
        collect(physical[:len(columns)])
    metadata.load()
    return projections, physical_rows


def _decode_batch(session, scopes, projections, physical_rows, row_budget):
    for rank, _, key, *physical in physical_rows:
        session.check()
        scope = scopes[rank]
        columns, decode, _, residual = projections[rank]
        values = decode(physical[:len(columns)])
        if values is not None and residual and physical[len(columns)] != "null":
            remaining = row_budget - runtime.wire_bytes(values)
            try:
                if remaining < 2:
                    raise QueryError("QUERY_RESULT_TOO_LARGE")
                values.update(native_rows.selected_residual_values(
                    session.connection, scope.layout, physical[0], residual,
                    kind=physical[len(columns)], extent=physical[3], max_bytes=remaining, check=session.check,
                ))
            except QueryError as error:
                if error.code != "QUERY_RESULT_TOO_LARGE":
                    raise
                values = None
        if values is None:
            yield physical[0], None
            continue
        yield physical[0], _match(session, scope, key, values)


def _page(session, scopes, request, token, codec):
    """One page of matches with their ages, what the reply says once about those, and the continuation."""
    start, after = None, None
    if token is not None:
        try:
            row_id = int(token["boundary"])
        except ValueError as error:
            raise QueryError("QUERY_CURSOR_INVALID") from error
        row = session.connection.execute("SELECT collection_id,item_key FROM items WHERE row_id=?", (row_id,)).fetchone()
        if row is None or all(scope.manifest.collection_id != row[0] for scope in scopes):
            raise QueryError("QUERY_CURSOR_STALE")
        start, after = row

    arms = []
    limit = request.limit + 1
    for rank, scope in enumerate(scopes):
        session.check()
        cid = scope.manifest.collection_id
        if start is not None and cid < start:
            continue
        arm = _seek_arm(scope, rank, request, limit, decode_item_key(scope.layout, after) if cid == start else None)
        if arm is not None:
            arms.append(arm)
    session.charge_visits(len(arms) * limit)
    page = _execute_arms(session, arms, order_by="1,3", limit=limit)
    return _finish_page(session, scopes, request, codec, page)


def _finish_page(session, scopes, request, codec, page, *, positions=None, keys=(), index=None, size=2,
                 skipped=0, shared_tail=None):
    matches, last = [], None
    ranks = {row_id: rank for rank, row_id, _ in page}
    shown = {}  # the stored row id and the match of each row shown, by its collection's rank
    more = len(page) > request.limit
    isolate = positions is not None
    with closing(_hydrate(session, scopes, page[:request.limit], isolate=isolate)) as hydrated:
        for row_id, row in hydrated:
            scope = scopes[ranks[row_id]]
            cid = scope.manifest.collection_id
            if row is not None:
                title = row["title"]
                if isolate and scope.names:
                    held = row_names.keys(title, index.stops) if isinstance(title, str) else ()
                    form = _TYPED if title == request.title else _SPELLED if keys[0] in held else _SHORT
                    if not set(keys).intersection(held) or form != positions[row_id][0]:
                        raise _ContradictedName(cid)
                elif title != request.title:
                    if isolate:
                        raise _UncheckedCollection(cid)
                    raise QueryError("QUERY_UNAVAILABLE")  # An indexed value cannot outlive its canonical row.
                row_size = runtime.wire_bytes(row) + row_ages.reserve_bytes(scope.fields)
                if isolate and row_size + 2 > _PAGE_WIRE_BYTES:
                    raise _UncheckedCollection(cid)
                size += row_size + 2 * bool(matches)
            elif isolate:
                raise _UncheckedCollection(cid)
            if row is None or size > _PAGE_WIRE_BYTES:
                if last is None:
                    if shared_tail is not None:
                        raise _UncheckedCollection(shared_tail)
                    raise QueryError("QUERY_RESULT_TOO_LARGE")
                more = True
                break
            matches.append(row)
            shown.setdefault(ranks[row_id], []).append((row_id, row))
            last = (json.dumps((*positions[row_id], skipped) if skipped else positions[row_id])
                    if isolate else str(row_id))
    said, _ = row_ages.mark_rows(session, [
        row_ages.Shown(scopes[rank].fields, [row_id for row_id, _ in found], [row for _, row in found],
                       [row["details"] for _, row in found]) for rank, found in shown.items()])
    continuation = codec.mint(request.binding, as_of=request.as_of, boundary=last) if more else None
    return matches, said, continuation


#: How many collections a reply names that could not give their matches.
_NAMED = 3
#: How a row holds the title, in the order of the answer: as it was typed, in another spelling, or without its article.
_TYPED, _SPELLED, _SHORT = range(3)


def _shared_match(session, index, scope, key, name, n, room):
    cid = scope.manifest.collection_id
    spellings = []
    for value, in index.db.execute(
            "SELECT DISTINCT spelling FROM names WHERE key=? AND collection=? AND field=? ORDER BY spelling",
            (key, cid, name)):
        session.check()
        room -= runtime.wire_bytes(value)
        if room < 0:
            return None
        spellings.append(value)
    return {"collection": {"title": scope.manifest.title, "ref": memory_refs.memory_ref(cid)},
            "field": name, "rows": n, "filters": [{"column": name, "op": "in", "value": spellings}]}


def _name_groups(session, index, scopes, keys):
    """Only admitted fields can supply a count or a match."""
    by_id = {scope.manifest.collection_id: scope for scope in scopes if scope.names}
    groups, shared, omitted = [], {}, set()
    if not by_id or not keys:
        return groups, shared, omitted
    counted, size = {}, 0
    for form, key in enumerate(keys, _SPELLED):
        for cid, name, flags, n in index.db.execute(
                "SELECT collection,field,flags,n FROM counts WHERE key=?", (key,)):
            session.check()
            scope = by_id.get(cid)
            # Each row with the whole title has the form without the article too, so an equal count adds no row.
            if not scope or name not in scope.names or counted.get((cid, name)) == n:
                continue
            counted[cid, name] = n
            if flags or n <= row_names.MAX_ROWS:
                groups.append((cid, name, key, form))
                continue
            item = _shared_match(session, index, scope, key, name, n, _PAGE_WIRE_BYTES - size)
            used = runtime.wire_bytes(item) if item is not None else _PAGE_WIRE_BYTES
            if size + used + 2 > _PAGE_WIRE_BYTES:
                omitted.add(cid)
                del by_id[cid]
                size -= sum(runtime.wire_bytes(prior) + 2 for prior in shared.pop(cid, ()))
                continue
            shared.setdefault(cid, []).append(item)
            size += used + 2
    return groups, shared, omitted


def _name_hits(session, index, groups, request, start, *, form, limit):
    """Seek each matching field in row order. A row that holds the title in several forms occurs only in the first."""
    if form < start[0]:
        return
    whole = [group for group in groups if group[3] == _SPELLED]
    for cid, name, key, _ in [group for group in groups if group[3] == _SHORT] if form == _SHORT else whole:
        if (form, cid) < start[:2]:
            continue
        session.check()
        after = start[2] if (form, cid) == start[:2] else 0
        if form == _TYPED:
            wanted, arguments = "spelling=?", (request.title,)
        else:
            wanted = "NOT EXISTS (SELECT 1 FROM names e WHERE e.collection=n.collection AND e.row_id=n.row_id AND {} " \
                     "AND e.field IN (SELECT value FROM json_each(?)))"
            fields = json.dumps([field for c, field, _, _ in whole if c == cid])
            if form == _SPELLED:
                wanted, arguments = "spelling<>? AND " + wanted.format("e.spelling=?"), (request.title, request.title, fields)
            else:
                wanted, arguments = wanted.format("e.key=?"), (whole[0][2] if whole else key, fields)
        statement = (f"SELECT row_id FROM names n WHERE key=? AND collection=? AND field=? AND row_id>? AND {wanted} "  # noqa: S608
                     "ORDER BY row_id LIMIT ?")
        for row_id, in index.db.execute(statement, (key, cid, name, after, *arguments, limit)):
            yield (form, cid, row_id), name


def _declared_hits(session, scopes, request, start):
    """Declared indexes compare the title literally, so all their rows stand in the first group."""
    if start[0]:
        return
    arms = []
    limit = request.limit + 1
    for rank, scope in enumerate(scopes):
        cid = scope.manifest.collection_id
        if not scope.compiled or not scope.compiled.seeks or cid < start[1]:
            continue
        seek, = scope.compiled.seeks
        relation = scope.projection.read_relation("main", index=scope.compiled.usable_index)
        arms.append((f"SELECT * FROM (SELECT ? AS rank,p.row_id FROM {relation} p WHERE ({seek.where_sql}) "
                     "AND p.row_id>? ORDER BY p.row_id LIMIT ?)",
                     (rank, *seek.params, start[2] if cid == start[1] else 0, limit)))
    session.charge_visits(len(arms) * limit)
    try:
        rows = _execute_arms(session, arms, order_by="1,2", limit=limit)
    except sqlite3.DatabaseError as error:
        if not _local_read_failure(error):
            raise
        # The combined read could not name the failing collection. Retry its arms individually.
        rows = []
        for arm in arms:
            try:
                rows.extend(_execute_arms(session, [arm], order_by="1,2", limit=limit - len(rows)))
            except sqlite3.DatabaseError as local:
                if not _local_read_failure(local):
                    raise
                raise _UncheckedCollection(scopes[arm[1][0]].manifest.collection_id) from local
            if len(rows) == limit:
                break
    for rank, row_id in rows:
        manifest = scopes[rank].manifest
        yield (_TYPED, manifest.collection_id, row_id), manifest.title_lookup.field


def _ranked_hits(session, scopes, request, start, index, groups):
    hits = dict(_declared_hits(session, scopes, request, start))
    limit = request.limit + 1
    for form in (_TYPED, _SPELLED, _SHORT):
        if len(hits) >= limit:
            break
        # Beside a page that the forms before this one fill, any other row says that the answer goes on.
        probe = form != _TYPED and len(hits) == request.limit
        with closing(_name_hits(session, index, groups, request, start, form=form, limit=1 if probe else limit)) as found:
            for position, field in found:
                session.charge_visits(1)
                hits.setdefault(position, field)
                if probe and len(hits) >= limit:
                    break
    return hits


def _name_page(session, scopes, request, token, codec, index, keys, unchecked, unread):
    boundary = tuple(json.loads(token["boundary"])) if token else (_TYPED, "", 0)
    start, skipped = boundary[:3], boundary[3] if len(boundary) == 4 else 0
    scopes.sort(key=lambda scope: scope.manifest.collection_id)
    # The cursor already binds the sorted collection scope. Use its ordinals to keep omissions bounded.
    bits = {scope.manifest.collection_id: 1 << rank for rank, scope in enumerate(scopes)}
    omitted = {cid for cid, bit in bits.items() if skipped & bit}
    if index.db:
        index.db.set_progress_handler(lambda: session._deadline.expired() is not None, 500)
    groups, shared_by_id, too_large = _name_groups(
        session, index, [scope for scope in scopes if scope.manifest.collection_id not in omitted], keys)
    omitted.update(too_large)
    while True:
        active = [scope for scope in scopes if scope.manifest.collection_id not in omitted]
        by_id = {scope.manifest.collection_id: scope for scope in active}
        shared = [item for items in shared_by_id.values() for item in items]
        shared_tail = next(reversed(shared_by_id), None)
        try:
            hits = _ranked_hits(session, active, request, start, index, [group for group in groups if group[0] in by_id])
            selected, page, positions = [], [], {}
            for position in sorted(hits)[:request.limit + 1]:
                _, cid, row_id = position
                positions[row_id] = position
                page.append((len(selected), row_id, None))
                selected.append(replace(by_id[cid], selected=hits[position]))
            matches, said, cursor = _finish_page(
                session, selected, request, codec, page, positions=positions, keys=keys, index=index,
                size=runtime.wire_bytes(shared), skipped=sum(bits[cid] for cid in omitted), shared_tail=shared_tail)
            break
        except _UncheckedCollection as error:
            cid, = error.args
            omitted.add(cid)
            shared_by_id.pop(cid, None)
            if isinstance(error, _ContradictedName):
                # No new index follows: made from a damaged row, it would tell the title as absent.
                log.warning("a row does not hold the name that the index has for it in collection %s", cid)
    for cid in omitted:
        unchecked.setdefault(cid, "incomplete")  # One that is behind as well is still told to be catching up.
    if matches:
        summary = "Found matching Records rows."
    elif shared:
        summary = "Several rows share this value. Use the filters to list them."
    elif unchecked:
        summary = "The title may still be stored."
    else:
        summary = "No row has this title in the fields checked."
    if unchecked:
        noun = "collection" if len(unchecked) == 1 else "collections"
        summary += f" The lookup did not fully check {len(unchecked)} Records {noun}."
        if matches or shared:
            summary += " The title may still be stored there."
        if "behind" in unchecked.values():
            summary += " The name index is catching up. Try again shortly."
        if "undeclared" in unchecked.values():
            summary += " For stored collections outside the index, declare title_lookup with an index on the title."
        # Some collections can never be read whole here, such as one whose key is a reference. They are worth a name only
        # when nothing was found.
        named = ({} if matches or shared else unread) | {
            scope.manifest.collection_id: scope.manifest.title for scope in scopes if scope.manifest.collection_id in omitted}
        if named:
            left = [f'"{named[cid]}"' for cid in sorted(named)]
            summary += (f" Search {', '.join(left[:_NAMED])}{f' and {len(left) - _NAMED} more' * (len(left) > _NAMED)}"
                        " directly: call query_records with the collection, a filter and only the columns needed.")
    if not matches:
        summary += (" The name index skips long text and links. Only declared title indexes can find titles"
                    " over 300 characters or made only of signs, using their exact spelling.")
    coverage = "complete" if not unchecked else "partial" if active else "unavailable"
    return {"summary": summary, "coverage": coverage, "matches": matches, **said,
            **({"shared": shared} if shared else {})}, cursor


def lookup(writer, values, *, private, until=None):
    """The reply of one lookup. `until` is the deadline of a first try that met a damaged name index."""
    title, selector = values["title"], values.get("collection")
    limit = ir.Page().limit if values.get("limit") is None else values["limit"]
    if not isinstance(title, str) or not title or len(title.encode()) > _PAGE_WIRE_BYTES:
        raise QueryError("QUERY_VALUE_INVALID", "Use a non-empty exact title that fits the Records reply.")
    if type(limit) is not int or not 1 <= limit <= _MAX_PAGE:
        raise QueryError("QUERY_VALUE_INVALID", f"Set limit between 1 and {_MAX_PAGE}.")
    # The index holds stored titles, and no title that a restricted caller reads spells an unanswered reference.
    if (by_view := egress.stored_values_by_view(writer.root, rows=True)) is not None:
        title = by_view([title])[0]
    request = _Release(title, selector, limit, dt.datetime.now(dt.UTC).isoformat(), private, {})
    named = selector is not None and collection_refs.names_a_manifest(selector.strip())
    query_deadline = until or deadline()
    known = row_name_index.damaged(writer.root)
    try:
        collection_ids = ()
        if named:
            with runtime.deadline_scope(query_deadline):
                proof = ownership.resolve(writer.root, conn=writer.connection, private=private,
                                          path=writer.handle.path, check=check_ownership)
            entry = proof.selected(writer.root, selector)
            if entry is not None:
                collection_ids = (entry["collection_id"],)
        # A named manifest reads one collection. Searching for a title can visit the whole vault.
        with connection.session_at_pin(
                writer.handle, writer.root, limits=_limits(), deadline=query_deadline,
                collections=collection_ids, whole_vault=not named) as session, ExitStack() as stack:
            codec = cursors._codec(session)
            token = codec.open(values["continuation"]) if values.get("continuation") is not None else None
            if token is not None:
                request = replace(request, as_of=token["as_of"])
            binding, unchecked, unread, scopes, index, keys = _scope(session, request, writer.handle.path, stack)
            request = replace(request, binding=binding)
            if token is not None:
                codec.verify(token, binding)
            if index is not None:
                payload, continuation = _name_page(session, scopes, request, token, codec, index, keys, unchecked, unread)
                matches = payload["matches"]
            else:
                if not scopes:
                    if unchecked.get("incomplete"):
                        return unavailable("TITLE_LOOKUP_INCOMPLETE")
                    if unchecked.get("not_set_up"):
                        return unavailable("TITLE_LOOKUP_NOT_SET_UP")
                    if unchecked.get("not_supported"):
                        return unavailable("TITLE_LOOKUP_UNSUPPORTED")
                    return {"summary": "No Records collections are available to check.", "coverage": "complete",
                            "matches": []}
                matches, said, continuation = _page(session, scopes, request, token, codec)
                summary = "Found matching Records rows." if matches else "Found no matching title in the collections checked."
                summary += _unchecked_note(unchecked)
                payload = {"summary": summary, "coverage": "partial" if unchecked else "complete", "matches": matches,
                           **said}
            if continuation is not None:
                payload["next_cursor"] = continuation
            operation = session._authorization
            refs = tuple((location, ref) for index, row in enumerate(matches) for location, ref in (
                (("matches", index, "record_ref"), row["record_ref"]),
                (("matches", index, "collection", "ref"), row["collection"]["ref"]),
            ))
            refs += tuple((("shared", i, "collection", "ref"), item["collection"]["ref"])
                          for i, item in enumerate(payload.get("shared", ())))
            evidence = operation._inspection_proof(writer.handle, (), refs, title_lookup=request)
            # `revalidate` proves the whole scope once more before the release. On what the search left of one CPU budget,
            # a finished answer over many collections was refused as a timeout.
            session.check()
            query_deadline.renew_cpu()
            return governance._seal_metadata_projection(payload, evidence)
    except (QueryError, typed_storage.TypedStorageError, collections.CollectionError, OpError) as error:
        if error.code in ("QUERY_CURSOR_INVALID", "QUERY_CURSOR_STALE", "AMBIGUOUS_COLLECTION", "COLLECTION_NOT_FOUND"):
            raise
        failed = unavailable(error.code)
    except (TypeError, ValueError, KeyError, sqlite3.Error):
        failed = unavailable()
    if until is None and row_name_index.damaged(writer.root) and not known:
        # This lookup met the damage. The index is marked now and not read again, so the declared indexes answer.
        return lookup(writer, values, private=private, until=query_deadline)
    return failed


def revalidate(writer, payload, evidence):
    """Reprove the whole release, including empty collections and the unseen lookahead.

    It opens its own session on purpose, at the latest commit, and does not compare it with the read's pin: a
    reproof that read the pinned commit again would prove nothing (design D4).
    """
    try:
        with (policy.outside_request_policy_snapshot(),
              runtime.read_session(writer.root, writer.handle.path, limits=_limits(), deadline=deadline()) as session, ExitStack() as stack):
            operation = session._authorization
            operation._validate_metadata_binding(payload, writer.handle, evidence)
            binding, *_ = _scope(session, evidence.title_lookup, writer.handle.path, stack)
            if binding != evidence.title_lookup.binding:
                return None
    except (QueryError, typed_storage.TypedStorageError, collections.CollectionError, OpError, TypeError, ValueError,
            KeyError, sqlite3.Error):
        return None
    return replace(evidence, title_lookup=replace(evidence.title_lookup, verified=True))


def same_projection(payload, evidence):
    return evidence.payload_hash == cursors._hash(payload)


def release_expired():
    active = runtime.current_deadline()
    return active is not None and active.expired() is not None
