"""One current Planning page: a seek over an admitted store snapshot, else the ordinary query for the same scope."""

from __future__ import annotations

import datetime as dt
import json
from contextlib import closing

from .. import collection_refs, memory_refs, planning, record_governance, record_page
from ..governance import egress, scrubber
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
}
_MAX_ROWS = 100
# A current page shares the flat Records reply budget: a client shows a larger result as a file preview.
_WIRE_LIMIT = record_page.BUDGET_BYTES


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
        _invalid_arguments("a current read takes one collection and either a date window or a stable plan_id; "
                           f"a limit must be between 1 and {_MAX_ROWS}")
    if named:
        identity = values["plan_id"]
        if not isinstance(identity, str) or memory_refs.normalize_id(identity) != identity:
            _invalid_arguments("plan_id must be the stable plan_id from a Planning row")
        return
    try:
        start, end = (dt.date.fromisoformat(values[key]) for key in ("date_from", "date_to"))
        valid = (start.isoformat() == values["date_from"] and end.isoformat() == values["date_to"]
                 and start <= end and isinstance(values["date_column"], str)
                 and 0 < len(values["date_column"]) <= 256)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        _invalid_arguments("a date window takes date_column, and date_from and date_to as ordered YYYY-MM-DD dates")


def _limit(arguments):
    given = arguments.get("limit")
    return given if given is not None else (1 if arguments.get("plan_id") is not None else _MAX_ROWS)


def _scope(collection_id, args):
    selected = ("plan_id",) if "plan_id" in args else sorted(_DATE_FIELDS)
    return {"collection": memory_refs.memory_ref(collection_id), **{name: args[name] for name in selected}}


def read(writer, args):
    """The page for one scope of a store collection.

    The seek needs a ready index and one release for every row. Where it cannot serve the scope, the
    ordinary query answers under its own limits or names what to change.
    """
    try:
        return _seek(writer, args)
    except (runtime.QueryError, CollectionError, CollectionStoreError, typed_storage.TypedStorageError):
        return _query_store(writer, args)


def read_files(vault_root, args):
    """The page for one scope of a collection that keeps its items in files."""
    manifest = record_governance.resolve_collection(vault_root, args["collection"])
    bodies = {}
    result = planning.query(vault_root, manifest, **_query_arguments(args), bodies=bodies, reply_bound=False)
    # A file item goes only to a reader of the whole file, so each returned row's body is admitted with it.
    return _page_of(result, manifest, args, (
        (row, row["item_version"], bodies.get(row["plan_id"]), True) for row in result["rows"]))


def _seek(writer, args):
    collection_id = writer._collection_row(args["collection"], facade_profile="planning")["collection_id"]
    with runtime.read_session(writer.root, writer.handle.path) as session:
        lookup = session.admit_lookup(collection_id, visit_rows=False)
        manifest = lookup.manifest
        planning.require_planning_profile(manifest)
        if (lookup.source is not derived_rows.STORE or lookup.plan.item_key_withheld
                or not capability.summary_route_open(writer.root, manifest)):
            raise runtime.QueryError("QUERY_UNAVAILABLE")
        if "plan_id" in args:
            if "lifecycle" not in lookup.plan.whole_fields:
                raise runtime.QueryError("QUERY_UNAVAILABLE")
            row_ids, more = _identity_page(session, lookup, args["plan_id"]), False
        else:
            date = manifest.schema.fields.get(args["date_column"])
            if (not lookup.uniform or date is None or date.type != "date"
                    or {args["date_column"], "lifecycle"} - lookup.plan.whole_fields):
                raise runtime.QueryError("QUERY_UNAVAILABLE")
            row_ids, more = _indexed_date_page(session, lookup, args)
        return _project_page(session, lookup, _scope(collection_id, args), row_ids, more)


def _query_arguments(args):
    if "plan_id" in args:
        # One named item is found whatever its lifecycle.
        return {"filters": [{"column": "plan_id", "op": "eq", "value": args["plan_id"]}], "lifecycle": "all", "limit": 1}
    # The window ends before the next day starts, so an item timed during the last day stays in it. The last
    # calendar day has no next day, and nothing lies after it.
    column, last = args["date_column"], dt.date.fromisoformat(args["date_to"])
    after = [] if last == dt.date.max else [{"column": column, "op": "lt", "value": (last + dt.timedelta(days=1)).isoformat()}]
    return {"date_column": column, "date_from": args["date_from"], "sort_by": column, "limit": _limit(args),
            "filters": after}


def _query_store(writer, args):
    with writer.read_collection(args["collection"], facade_profile="planning") as manifest:
        try:
            result = planning.query(writer.root, manifest, **_query_arguments(args), reply_bound=False)
        except CollectionError as error:
            if error.code != "QUERY_COST_LIMIT" or "plan_id" in args:
                raise
            raise CollectionError(error.code, "a date read of a collection this large needs an index on lifecycle, then "
                                  f"{args['date_column']}, and the same access to every item", error.details) from error
        cid, operation = manifest.collection_id, writer._operation
        with closing(writer.connection.execute(
            "SELECT i.item_key,i.row_id FROM json_each(?) p CROSS JOIN items i WHERE i.item_key=p.value AND i.collection_id=?",
            (json.dumps([row["plan_id"] for row in result["rows"]]), cid),
        )) as cursor:
            ids = dict(cursor)
        whole = operation.whole_rows(cid, governance.iter_subjects(
            writer.connection, cid, operation.logical_vault_id, row_ids=list(ids.values())))
        admitted = {key: row_id for key, row_id in ids.items() if row_id in whole}
        bodies = _page_bodies(writer.connection, cid, list(admitted.values()))
        # A reader of part of a row gets a version of what the page releases, as the seek gives.
        owner = operation.field_plan(manifest).owner
        return _page_of(result, manifest, args, (
            (row, row["item_version"] if owner else None, bodies.get(admitted.get(row["plan_id"])),
             row["plan_id"] in admitted)
            for row in result["rows"]
        ))


def _page_of(result, manifest, args, rows):
    """The compact page of one ordinary Planning reply. ``rows`` gives each row, its version, its body and whether
    the caller may read that body."""
    # The ordinary query has admitted the field, so its type tells nothing the caller may not read.
    kind = manifest.schema.fields[args["date_column"]].type if "date_column" in args else "date"
    if kind not in {"date", "datetime"}:  # nosemgrep: ep-word-membership -- Closed schema field types.
        raise CollectionError("INVALID_RECORD_QUERY_FIELD", f"date_column {args['date_column']!r} is not a date; "
                              "name a field of type date or datetime")
    entries = ((row["plan_id"], {name: row[name] for name in manifest.schema.fields if name in row}, version, body, due)
               for row, version, body, due in rows)
    more = bool(result["truncated"] or result["unresolved_links"])
    return _release(_fill(_reply(_scope(manifest.collection_id, args)), manifest.collection_id, entries, more), manifest)


def _reply(scope):
    return {"user_summary": _SUMMARIES["partial"], "state": "partial", "scope": scope, "rows": [],
            "generated_at": dt.datetime.now(dt.UTC).isoformat(), "derived": True}


def _fill(reply, collection_id, entries, more):
    """Add rows in order while they fit the wire.

    The page sizes itself on every route: the ordinary query it reads from runs without its own reply bound. A row
    whose body does not fit keeps its fields; a row too large for any page is left out. Either marks it partial.

    An entry without a version is a partial reader's: its version covers only what the row releases here.
    """
    size = empty = _result_bytes(reply)
    for key, values, version, body, body_due in entries:
        for part in ((body, None) if body is not None else (None,)):
            row = {"collection_id": collection_id, "plan_id": key, "values": values, "item_version": version
                   or governance.released_item_version(collection_id, key, values, body=part)}
            if version is not None:
                row["id"] = collection_refs.row_id("planning", row)
            if part is not None:
                row["body"] = part
            entry_size = record_page.copy_cost(row) + 2
            if size + entry_size <= _WIRE_LIMIT:
                break
        else:
            more = True
            # A row that would not fit even an empty page is left out and the page goes on; a row that only
            # misses the space left ends the page, so the page stays the start of the scope in order.
            if empty + entry_size > _WIRE_LIMIT:
                continue
            break
        more = more or ("body" not in row and (body_due or body is not None))
        reply["rows"].append(row)
        size += entry_size
    reply["state"] = "partial" if more else "items" if reply["rows"] else "none"
    return reply


def _result_bytes(reply):
    # The complete MCP result as sent: after the terminal scrubber, which can lengthen text, and with what the
    # wrapper adds after the reply leaves here. Records measures its page the same way.
    cleaned, _blocked = scrubber.scrub_value(reply)
    return record_page.mcp_bytes(cleaned) + record_page.wrapper_reserve()


def _identity_page(session, lookup, key):
    session.charge_visits(1)
    with closing(governance.iter_subjects(
        session.connection, lookup.collection_id, session._authorization.logical_vault_id, row_key=key,
    )) as subjects:
        subject = next(subjects, None)
    if subject is None or session._authorization.decision(subject).level < egress.LEVEL_FULL:
        return []
    return [subject.row_id]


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


def _page_bodies(connection, collection_id, row_ids):
    """Read only bodies admitted for this page, with one cumulative byte budget."""
    if not row_ids:
        return {}
    with closing(connection.execute(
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
    reply = _reply(scope)
    if not row_ids:
        return _release(_fill(reply, lookup.collection_id, (), more), lookup.manifest)
    metadata, whole = _page_metadata(session, lookup, row_ids)
    fields, unshowable = {}, set()
    field_bytes = 0
    empty = _result_bytes(reply)
    remaining = list(row_ids)
    while remaining:
        last = None
        try:
            with closing(typed_storage.selected_page_values(
                session.connection, lookup.layout, remaining, lookup.plan.fields,
                max_bytes=_WIRE_LIMIT, check=session.check,
            )) as selected:
                for row_id, values in selected:
                    last = row_id
                    if empty + record_page.copy_cost(values) > _WIRE_LIMIT:
                        # No page can show this row: leave it out, so it spends none of the read or body budget.
                        unshowable.add(row_id)
                        more = True
                        continue
                    field_bytes += runtime.wire_bytes(values)
                    if field_bytes > _WIRE_LIMIT:
                        more = True
                        break
                    fields[row_id] = values
            remaining = []
        except runtime.QueryError as error:
            if error.code != "QUERY_RESULT_TOO_LARGE":
                raise
            # The reader refuses a row whose values outgrow a page, so no page can show it: leave it out and read
            # on from the next row. Rows come in page order, and each row is skipped at most once.
            more = True
            position = remaining.index(last) + 1 if last is not None else 0
            unshowable.add(remaining[position])
            remaining = remaining[position + 1:]
    conn, operation = session.connection, session._authorization
    links = record_governance._LinkProjector.create(
        session._root, lookup.manifest, policy=operation.policy, cold_index="never",
        authorize_path=operation.allows_file, authorize_paths=operation.allows_files,
        row_label=reference_resolution.row_labeller(session),
    )
    links.prime(fields.values())
    cid = lookup.collection_id
    bodies = _page_bodies(conn, cid, [row_id for row_id in row_ids if row_id in whole and row_id in fields])

    def entries():
        for row_id in row_ids:
            session.check()
            if row_id in unshowable:
                continue
            if row_id not in fields:
                return
            key, version, digest = metadata[row_id]
            yield (key, links(fields[row_id]), tokens.item_version(cid, key, version, digest) if lookup.plan.owner else None,
                   bodies.get(row_id), row_id in whole)

    reply = _fill(reply, cid, entries(), more)
    if links.unchecked:
        reply["state"] = "partial"
    return _release(reply, lookup.manifest)


def _release(reply, manifest):
    reply["user_summary"] = _SUMMARIES[reply["state"]]
    # Row sizes are estimates, so the measured result has the last word: a row that does not fit leaves the page.
    while reply["rows"] and _result_bytes(reply) > _WIRE_LIMIT:
        reply["rows"].pop()
        reply["state"], reply["user_summary"] = "partial", _SUMMARIES["partial"]
    if _result_bytes(reply) > _WIRE_LIMIT or any(
        row["collection_id"] != manifest.collection_id
        or memory_refs.normalize_id(row["plan_id"]) != row["plan_id"]
        or set(row["values"]) - set(manifest.schema.fields)
        for row in reply["rows"]
    ):
        raise CollectionError("PLAN_RESPONSE_TOO_LARGE", "Planning response is not safely representable")
    return egress.project(planning._PlanningEnvelope(reply), egress.LEVEL_FULL, kind="planning_page")


egress.register_projector("planning_page", _KEYS)
