"""Exact title lookup over bounded, fully admitted native Records collections."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, replace

from .. import collection_refs, memory_refs, structured_collections as collections, vault
from ..cli_ops import OpError
from ..governance import policy
from ..query_engine import cursors, ir, runtime, typed_sql
from ..query_engine.errors import QueryError
from ..query_engine.typed_rows import decode_item_key
from . import (field_admission, governance, index_migrations, native_identity, native_rows, ownership,
               query_freshness, typed_storage)
from .native_layout import NativeLayout
from .native_projections import NativeProjectionPlan

_LIMITS = runtime.QueryLimits(profile="records")
_MAX_PAGE = 100  # The Records filtered-page load target.
_PAGE_RESERVE = 6 * 1024  # Coverage, summary and the opaque continuation share the wire budget.


def deadline():
    return runtime.current_deadline() or runtime.Deadline(_LIMITS.timeout_ms)


def check_ownership():
    active = runtime.current_deadline()
    if active is not None and active.expired() is not None:
        raise ownership.unavailable()


def unavailable(code="QUERY_UNAVAILABLE"):
    summary = ("The matching fields exceed the reply limit. Use a smaller selection of identifying fields."
               if code == "QUERY_RESULT_TOO_LARGE" else "Exact-title lookup could not check Records. Retry shortly.")
    return {"summary": summary, "coverage": "unavailable", "matches": [], "diagnostics": {"code": code}}


@dataclass(frozen=True, slots=True)
class _Admitted:
    manifest: collections.CollectionManifest
    details: tuple[str, ...]
    projection: NativeProjectionPlan
    layout: NativeLayout
    compiled: typed_sql.CompiledRows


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


def _visible_manifests(session, proof, selector):
    operation = session._authorization
    # A delegated session may name individual rows. This lookup never widens a row-specific grant.
    if operation.failed or operation.policy.blocked or operation.access_blocked or operation.context is not None:
        raise QueryError("QUERY_UNAVAILABLE")
    if selector is not None and collection_refs.names_a_manifest(selector.strip()):
        entry = proof.selected(operation.root, selector)
        entries = () if entry is None else (entry,)
        selector = None
    else:
        entries = proof.entries
    ids = tuple(entry["collection_id"] for entry in entries
                if entry.get("semantic_profile") == "records" and entry["collection_id"] in proof.admitted)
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
    if selector is not None and len(found) > 1:
        raise QueryError("AMBIGUOUS_COLLECTION", "Use a collection reference to select one collection with that name.")
    return found


def _scope(session, request, store_path):
    """Certify all visible declarations and relevant revisions before seeking any rows."""
    operation = session._authorization
    conn = session.connection
    proof = ownership.resolve(operation.root, conn=conn, private=request.private, path=store_path,
                              check=session.check)
    if proof.marker is None:
        raise QueryError("QUERY_UNAVAILABLE")
    store_id = proof.marker["store_id"]
    declared = [(manifest, contract, key_scheme)
                for manifest, contract, key_scheme in _visible_manifests(session, proof, request.selector)
                if manifest.title_lookup is not None]
    mappings = field_admission.catalogue_mappings(
        conn, [manifest.collection_id for manifest, _, _ in declared], max_rows=session.limits.max_row_visits,
        max_bytes=session.limits.max_state_bytes, check=session.check,
    )
    catalogue, plans, dependencies = {}, {}, {}
    for manifest, contract, key_scheme in declared:
        session.check()
        declaration = manifest.title_lookup
        cid = manifest.collection_id
        plan = field_admission.resolve(operation, manifest, catalogue=field_admission.CatalogueFields(
            store_id, key_scheme, mappings.get(cid, ())))
        fields = plan.whole_fields
        if declaration.field not in fields:
            continue
        details = tuple(name for name in declaration.details if name in fields)
        candidates = (*manifest.schema.natural_key, declaration.field, *details)
        if (plan.natural_key_withheld or any(manifest.schema.fields[name].references is not None
                                           for name in manifest.schema.natural_key)
                or not operation.admits_all_native_summary_rows(manifest, contract, check=session.check)):
            catalogue[cid] = "incomplete"
            continue
        dependencies[cid] = candidates
        plans[cid] = (manifest, details, plan.binding(candidates))

    layouts = index_migrations.ready_native_layouts(conn, tuple(plans), check=session.check)
    bases = query_freshness.uniform_bases(conn, dependencies, check=session.check)
    visible, grants, admitted = [], [], []
    for cid, (manifest, details, field_grants) in plans.items():
        session.check()
        declaration = manifest.title_lookup
        found = layouts.get(cid)
        if found is None or cid not in bases:
            catalogue[cid] = "incomplete"
            continue
        projection, layout = found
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
        admitted.append(_Admitted(manifest, details, projection, layout, compiled))

    binding = cursors.caller_binding(session, _query("", "", request.title, request.limit))
    binding["query"] = cursors._hash(["records-title", request.title, request.selector, request.limit])
    binding["schema"] = cursors._hash(sorted(catalogue.items()))
    binding["authorization"] = cursors._hash([binding["authorization"], grants])
    binding["visible"] = cursors._hash(visible)
    return binding, len(catalogue) > len(admitted), admitted


def _seek(session, scope, request, limit, after):
    manifest, projection = scope.manifest, scope.projection
    cid = manifest.collection_id
    compiled = scope.compiled
    if after is not None:
        query = _query(cid, manifest.title_lookup.field, request.title, request.limit)
        compiled = typed_sql.compile_rows(query, projection, as_of=request.as_of,
                                         after=(native_identity.encode(after, projection.layout.identity),))
    relation = projection.read_relation("main", index=compiled.usable_index)
    row_ids = []
    for seek in compiled.seeks:
        session.check()
        order = f" ORDER BY {seek.order_sql}" if seek.order_sql else ""
        rows = session.connection.execute(
            f"SELECT p.row_id FROM {relation} p WHERE {seek.where_sql}{order} LIMIT ?",
            (*seek.params, limit - len(row_ids)),
        )
        row_ids.extend(row[0] for row in rows)
        if len(row_ids) == limit:
            break
    session.charge_visits(len(row_ids))
    return row_ids


def _hydrate(session, scope, row_ids):
    if not row_ids:
        return ()
    manifest, layout = scope.manifest, scope.layout
    title = manifest.title_lookup.field
    prepared = native_rows.prepare_dense_selection(
        session.connection, layout, dict.fromkeys((title, *scope.details), True),
        max_bytes=runtime._MAX_DECODE_BYTES, check=session.check, bound_selected=True,
    )
    if prepared is None:
        raise QueryError("QUERY_UNAVAILABLE")
    columns, decode = prepared
    # The small JSON list drives point joins to both primary keys. It never orders or visits all rows in a collection.
    cursor = session.connection.execute(
        f"SELECT i.item_key,{','.join(columns)} FROM json_each(?) page "
        f"LEFT JOIN {layout.items} i ON i.row_id=page.value AND i.collection_id=? "
        f"LEFT JOIN {layout.current_relation} t ON t.row_id=i.row_id ORDER BY page.key",
        (json.dumps(row_ids), manifest.collection_id),
    )
    found = []
    for key, *physical in cursor:
        session.check()
        values = decode(physical)
        if values is None:
            raise QueryError("QUERY_RESULT_TOO_LARGE")
        actual = values.pop(title)
        item_key = decode_item_key(layout, key)
        row = {"title": actual, "details": values,
               "collection": {"title": manifest.title, "ref": memory_refs.memory_ref(manifest.collection_id)},
               "record_ref": collections.record_ref(manifest.collection_id, item_key)}
        found.append((physical[0], row))
    return found


def _page(session, scopes, request, token, codec):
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

    matches, size, last = [], 2, None
    more = False
    for scope in scopes:
        cid = scope.manifest.collection_id
        if start is not None and cid < start:
            continue
        remaining = request.limit - len(matches)
        ids = _seek(session, scope, request, remaining + 1,
                    decode_item_key(scope.layout, after) if cid == start else None)
        more = len(ids) > remaining
        for row_id, row in _hydrate(session, scope, ids[:remaining]):
            if row["title"] != request.title:
                raise QueryError("QUERY_UNAVAILABLE")  # An indexed value cannot outlive its canonical row.
            size += runtime.wire_bytes(row) + 2 * bool(matches)
            if size > runtime.MAX_RESULT_BYTES - _PAGE_RESERVE:
                if last is None:
                    raise QueryError("QUERY_RESULT_TOO_LARGE")
                more = True
                break
            matches.append(row)
            last = row_id
        if more:
            break
    continuation = codec.mint(request.binding, as_of=request.as_of, boundary=str(last)) if more else None
    return matches, continuation


def lookup(writer, values, *, private):
    title, selector = values["title"], values.get("collection")
    limit = ir.Page().limit if values.get("limit") is None else values["limit"]
    if not isinstance(title, str) or not title or len(title.encode()) > runtime.MAX_RESULT_BYTES - _PAGE_RESERVE:
        raise QueryError("QUERY_VALUE_INVALID", "Use a non-empty exact title that fits the Records reply.")
    if type(limit) is not int or not 1 <= limit <= _MAX_PAGE:
        raise QueryError("QUERY_VALUE_INVALID", f"Set limit between 1 and {_MAX_PAGE}.")
    request = _Release(title, selector, limit, dt.datetime.now(dt.UTC).isoformat(), private, {})
    try:
        with runtime.read_session(writer.root, writer.handle.path, limits=_LIMITS, deadline=deadline()) as session:
            codec = cursors._codec(session)
            token = codec.open(values["continuation"]) if values.get("continuation") is not None else None
            if token is not None:
                request = replace(request, as_of=token["as_of"])
            binding, partial, scopes = _scope(session, request, writer.handle.path)
            request = replace(request, binding=binding)
            if token is not None:
                codec.verify(token, binding)
            if not scopes:
                return unavailable()
            matches, continuation = _page(session, scopes, request, token, codec)
            summary = "Found matching Records rows." if matches else "Found no matching title in the collections checked."
            if partial:
                summary += " Some collections could not be checked."
            payload = {"summary": summary, "coverage": "partial" if partial else "complete", "matches": matches}
            if continuation is not None:
                payload["next_cursor"] = continuation
            operation = session._authorization
            refs = tuple((location, ref) for index, row in enumerate(matches) for location, ref in (
                (("matches", index, "record_ref"), row["record_ref"]),
                (("matches", index, "collection", "ref"), row["collection"]["ref"]),
            ))
            evidence = operation._inspection_proof(writer.handle, (), refs, title_lookup=request)
            return governance._seal_metadata_projection(payload, evidence)
    except (QueryError, typed_storage.TypedStorageError, collections.CollectionError, OpError) as error:
        if error.code in ("QUERY_CURSOR_INVALID", "QUERY_CURSOR_STALE", "AMBIGUOUS_COLLECTION"):
            raise
        return unavailable(error.code)
    except (TypeError, ValueError, KeyError):
        return unavailable()


def revalidate(writer, payload, evidence):
    """Reprove the whole release, including empty collections and the unseen lookahead."""
    try:
        with (policy.outside_request_policy_snapshot(),
              runtime.read_session(writer.root, writer.handle.path, limits=_LIMITS, deadline=deadline()) as session):
            operation = session._authorization
            operation._validate_metadata_binding(payload, writer.handle, evidence)
            binding, _partial, _scopes = _scope(session, evidence.title_lookup, writer.handle.path)
            if binding != evidence.title_lookup.binding:
                return None
    except (QueryError, typed_storage.TypedStorageError, collections.CollectionError, OpError, TypeError, ValueError,
            KeyError):
        return None
    return replace(evidence, title_lookup=replace(evidence.title_lookup, verified=True))


def same_projection(payload, evidence):
    return evidence.payload_hash == cursors._hash(payload)


def release_expired():
    active = runtime.current_deadline()
    return active is not None and active.expired() is not None
