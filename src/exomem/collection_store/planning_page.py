"""One current Planning page over an admitted store snapshot."""

from __future__ import annotations

import datetime as dt
import json
from contextlib import closing

from .. import memory_refs, planning, record_governance
from ..governance import egress
from ..query_engine import reference_resolution, runtime, typed_rows, validation
from ..structured_collections import CollectionError
from . import capability, derived_rows, governance, tokens, typed_storage
from .connection import CollectionStoreError

# The public bounded read accepts only these selectors and a page limit.
_DATE_FIELDS = frozenset(("date_column", "date_from", "date_to"))  # nosemgrep: ep-word-set -- Closed query arguments.
# The compact response has no continuation or count.
_KEYS = frozenset(("user_summary", "state", "scope", "rows", "generated_at", "derived"))  # nosemgrep: ep-word-set -- Wire keys.
_SUMMARIES = {
    "items": "Current plans found for this scope.",
    "none": "No matching readable plans were found in this scope.",
    "partial": "I could check part of the current plan. Some items or details are missing from this page.",
    "unavailable": "I could not check the current plan for this scope.",
    "timed_out": "The current plan read timed out.",
}
_MAX_ROWS = 100
# Charge the entire unindexed set at a fixed ceiling, independent of the requested page size.
_MAX_UNINDEXED_ROWS = 32
_WIRE_LIMIT = runtime.MAX_RESULT_BYTES


def validate_request(values, supplied):
    from ..plan_memory import _invalid_arguments

    named = values.get("plan_id") is not None
    selector = ("plan_id",) if named else _DATE_FIELDS
    limit = _limit(values)
    expected = {"bounded", "collection", *selector}
    if values["limit"] is not None:
        expected.add("limit")
    if (values["bounded"] is not True or supplied != expected
            or type(limit) is not int or not 1 <= limit <= _MAX_ROWS):
        _invalid_arguments(f"bounded needs a collection and either a date window or a stable plan_id. "
                           f"A supplied limit must be between 1 and {_MAX_ROWS}.")
    if named:
        identity = values["plan_id"]
        if not isinstance(identity, str) or memory_refs.normalize_id(identity) != identity:
            _invalid_arguments("bounded plan_id must be the stable plan_id from a Planning row")
        return
    try:
        start, end = (dt.date.fromisoformat(values[key]) for key in ("date_from", "date_to"))
        valid = (start.isoformat() == values["date_from"] and end.isoformat() == values["date_to"]
                 and start <= end and isinstance(values["date_column"], str)
                 and 0 < len(values["date_column"]) <= 256)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        _invalid_arguments("date_from and date_to must be ordered absolute YYYY-MM-DD dates")


def _limit(arguments):
    given = arguments.get("limit")
    return given if given is not None else (1 if arguments.get("plan_id") is not None else _MAX_ROWS)


def outcome(state, *, scope=None):
    return {"user_summary": _SUMMARIES[state], "state": state, "scope": scope, "rows": [],
            "generated_at": dt.datetime.now(dt.UTC).isoformat(), "derived": True}


def read(writer, args):
    """Apply the Planning scope before seeking and before releasing any rows."""
    scope = None
    try:
        collection_id = writer._collection_row(args["collection"], facade_profile="planning")["collection_id"]
        with runtime.read_session(writer.root, writer.handle.path) as session:
            lookup = session.admit_lookup(collection_id, visit_rows=False)
            manifest = lookup.manifest
            planning.require_planning_profile(manifest)
            if (lookup.source is not derived_rows.STORE or lookup.plan.item_key_withheld
                    or not capability.summary_route_open(writer.root, manifest)):
                return outcome("unavailable")
            if "plan_id" in args:
                if "lifecycle" not in lookup.plan.whole_fields:
                    return outcome("unavailable")
                row_ids = _identity_page(session, lookup, args["plan_id"])
                more = False
                scope = {"collection": memory_refs.memory_ref(collection_id), "plan_id": args["plan_id"]}
            else:
                date = manifest.schema.fields.get(args["date_column"])
                if (not lookup.uniform or date is None or date.type != "date"
                        or {args["date_column"], "lifecycle"} - lookup.plan.whole_fields):
                    return outcome("unavailable")
                scope = {"collection": memory_refs.memory_ref(collection_id),
                         **{name: args[name] for name in sorted(_DATE_FIELDS)}}
                row_ids, more = _date_page(session, lookup, args)
            result = _project_page(session, lookup, scope, row_ids, more)
        return result
    except runtime.QueryError as error:
        return outcome("timed_out" if error.code == "QUERY_TIMEOUT" else "unavailable", scope=scope)
    except (CollectionError, CollectionStoreError, typed_storage.TypedStorageError):
        return outcome("unavailable", scope=scope)


def _identity_page(session, lookup, key):
    session.charge_visits(1)
    with closing(governance.iter_subjects(
        session.connection, lookup.collection_id, session._authorization.logical_vault_id, row_key=key,
    )) as subjects:
        subject = next(subjects, None)
    if subject is None or session._authorization.decision(subject).level < egress.LEVEL_FULL:
        return []
    return [subject.row_id]


def _date_page(session, lookup, args):
    """Prefer a ready seek. A fixed current-key probe can qualify a small collection."""
    try:
        return _indexed_date_page(session, lookup, args)
    except runtime.QueryError as error:
        # These closed query errors mean the ready index path cannot serve this window.
        if error.code not in {  # nosemgrep: ep-word-membership
            "QUERY_UNAVAILABLE", "QUERY_UNSUPPORTED", "QUERY_PROJECTION_BUILDING", "QUERY_PROJECTION_FAILED",
        }:
            raise
    return _small_date_page(session, lookup, args)


def _indexed_date_page(session, lookup, args):
    column = args["date_column"]
    raw = {
        "version": 1,
        "select": [column, "lifecycle"],
        "where": {"all": [
            {"field": "lifecycle", "op": "eq", "value": "active"},
            {"field": column, "op": "between", "value": {
                "lower": args["date_from"], "upper": args["date_to"],
            }},
        ]},
        "order_by": [{"field": column}],
        "page": {"limit": _limit(args)},
    }
    declaration = typed_rows.declaration(lookup.manifest, lookup.basis)
    parsed = validation.normalize_query(raw, declarations={lookup.collection_id: declaration},
                                        collection=lookup.collection_id)
    if parsed.findings:
        raise runtime.QueryError("QUERY_UNAVAILABLE")
    admitted = session.admit_query(parsed.query, as_of=dt.datetime.now(dt.UTC).isoformat(),
                                  require_index_bound=True)
    return typed_rows.bounded_row_ids(admitted)


def _small_date_page(session, lookup, args):
    rows = session.connection.execute(
        "SELECT row_id,item_key FROM item_rows INDEXED BY item_rows_current "
        "WHERE collection_id=? AND retracted_txn IS NULL ORDER BY row_id LIMIT ?",
        (lookup.collection_id, _MAX_UNINDEXED_ROWS + 1),
    ).fetchall()
    session.charge_visits(len(rows))
    if len(rows) > _MAX_UNINDEXED_ROWS:
        raise runtime.QueryError("QUERY_UNAVAILABLE")
    keys = dict(rows)
    column = args["date_column"]
    fields = {name: lookup.plan.fields[name] for name in (column, "lifecycle")}
    matches = []
    with closing(typed_storage.selected_page_values(
        session.connection, lookup.layout, list(keys), fields, max_bytes=_WIRE_LIMIT, check=session.check,
    )) as selected:
        for row_id, values in selected:
            if values.get("lifecycle") != "active" or values.get(column) is None:
                continue
            try:
                day = dt.date.fromisoformat(values[column]).isoformat()
            except (TypeError, ValueError) as error:
                raise runtime.QueryError("QUERY_UNAVAILABLE") from error
            if args["date_from"] <= day <= args["date_to"]:
                matches.append((day, keys[row_id], row_id))
    matches.sort()
    limit = _limit(args)
    return [row_id for _, _, row_id in matches[:limit]], len(matches) > limit


def _page_metadata(session, lookup, row_ids):
    """Batch current identities and the body permissions for the same selected rows."""
    conn, operation = session.connection, session._authorization
    cid = lookup.collection_id
    session.charge_visits(len(row_ids))
    subjects = governance.iter_subjects(conn, cid, operation.logical_vault_id, row_ids=row_ids)
    whole = operation.whole_rows(cid, subjects)
    with closing(conn.execute(
        "SELECT i.row_id,i.item_key,i.row_version,i.payload_hash "
        "FROM json_each(?) p CROSS JOIN items i "
        "WHERE i.row_id=p.value AND i.collection_id=?",
        (json.dumps(row_ids), cid),
    )) as cursor:
        found = {row_id: (key, version, digest) for row_id, key, version, digest in cursor}
    if set(found) != set(row_ids):
        raise runtime.QueryError("QUERY_UNAVAILABLE")
    return found, whole


def _page_bodies(session, collection_id, row_ids):
    """Read only bodies admitted for this page, with one cumulative byte budget."""
    if not row_ids:
        return {}
    with closing(session.connection.execute(
        "WITH candidates AS (SELECT p.key AS position,i.row_id,length(CAST(i.body AS BLOB)) AS bytes "
        "FROM json_each(?) p CROSS JOIN items i WHERE i.row_id=p.value AND i.collection_id=?), "
        "budget AS (SELECT row_id,sum(bytes) OVER (ORDER BY position) AS used "
        "FROM candidates WHERE bytes<=?) "
        "SELECT i.row_id,i.body FROM budget b CROSS JOIN items i "
        "WHERE b.used<=? AND i.row_id=b.row_id AND i.collection_id=?",
        (json.dumps(row_ids), collection_id, _WIRE_LIMIT, _WIRE_LIMIT, collection_id),
    )) as cursor:
        return dict(cursor)


def _project_page(session, lookup, scope, row_ids, more):
    reply = outcome("none", scope=scope)
    if not row_ids:
        return _release(reply, lookup.manifest)
    metadata, whole = _page_metadata(session, lookup, row_ids)
    fields = {}
    field_bytes = 0
    try:
        with closing(typed_storage.selected_page_values(
            session.connection, lookup.layout, row_ids, lookup.plan.fields,
            max_bytes=_WIRE_LIMIT, check=session.check,
        )) as selected:
            for row_id, values in selected:
                field_bytes += runtime.wire_bytes(values)
                if field_bytes > _WIRE_LIMIT:
                    more = True
                    break
                fields[row_id] = values
    except runtime.QueryError as error:
        if error.code != "QUERY_RESULT_TOO_LARGE":
            raise
        more = True
    operation = session._authorization
    links = record_governance._LinkProjector.create(
        session._root, lookup.manifest, policy=operation.policy, cold_index="never",
        authorize_path=operation.allows_file, authorize_paths=operation.allows_files,
        row_label=reference_resolution.row_labeller(session),
    )
    links.prime(fields.values())
    cid = lookup.collection_id
    bodies = _page_bodies(session, cid, [row_id for row_id in row_ids if row_id in whole and row_id in fields])
    reply["state"] = "partial" if more else "items"
    size = runtime.wire_bytes({**reply, "state": "partial", "user_summary": _SUMMARIES["partial"]})
    for row_id in row_ids:
        session.check()
        if row_id not in fields:
            break
        key, version, digest = metadata[row_id]
        values = links(fields[row_id])
        body = bodies.get(row_id)
        row = {
            "collection_id": cid, "plan_id": key,
            "item_version": (tokens.item_version(cid, key, version, digest) if lookup.plan.owner
                             else governance.released_item_version(cid, key, values, body=body)),
            "values": values,
        }
        if body is not None:
            row["body"] = body
        entry_size = runtime.wire_bytes(row) + 2
        if entry_size + size > _WIRE_LIMIT and "body" in row:
            del row["body"]
            if not lookup.plan.owner:
                row["item_version"] = governance.released_item_version(cid, key, values)
            entry_size = runtime.wire_bytes(row) + 2
        if entry_size + size > _WIRE_LIMIT:
            reply["state"] = "partial"
            break
        if row_id in whole and "body" not in row:
            reply["state"] = "partial"
        reply["rows"].append(row)
        size += entry_size
    if links.unchecked:
        reply["state"] = "partial"
    return _release(reply, lookup.manifest)


def _release(reply, manifest):
    reply["user_summary"] = _SUMMARIES[reply["state"]]
    if runtime.wire_bytes(reply) > _WIRE_LIMIT or any(
        row["collection_id"] != manifest.collection_id
        or memory_refs.normalize_id(row["plan_id"]) != row["plan_id"]
        or set(row["values"]) - set(manifest.schema.fields)
        for row in reply["rows"]
    ):
        raise runtime.QueryError("QUERY_UNAVAILABLE")
    return egress.project(planning._PlanningEnvelope(reply), egress.LEVEL_FULL, kind="planning_page")


egress.register_projector("planning_page", _KEYS)
