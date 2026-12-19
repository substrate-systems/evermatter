"""Exact grouped reductions: a ready rollup under uniform release, else a bounded base scan.

OpenSpec add-collection-query-engine §12-§13 (CQ11). The planner reads a
declared rollup only when every row of the collection is released to this
caller (uniform release, or a summary collection whose owner-only release is
complete), no field is projected away and a ready rollup keeps exactly the
requested basis, bucket, groups and reductions, and the requested local-day
window covers whole buckets. Otherwise it reduces the admitted rows
themselves, exactly and within the session's profile bounds, or refuses. A
building rollup is never read, so no answer is stale-complete.

Groups come in pages ordered by (bucket, exact group identity), the rollup
primary-key order. A page holds whole groups only: it stops at the page limit
or the whole-result byte cap and then carries a cursor bound to the query,
caller, manifest version, frozen ``as_of`` and the collection's freshness
basis. A mixed release has no such basis, so an answer longer than one page
is refused there rather than continued unbound. Percentile and
distinct count are refused rather than assembled from scalar statistics. A
session runs one execution profile: interactive by default, or the explicit
synchronous analytics profile, whose whole-call deadline includes admission
and result assembly.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass

from ..collection_store import query_freshness, rollups, typed_storage
from . import cursors, ir
from .buckets import EXTREMES, Accumulator, Basis, bucket_key, declared_kind, group_key
from .reference_resolution import unresolved_values
from .row_predicates import UNRESOLVED
from .runtime import MAX_RESULT_BYTES, QueryError, RecordVisitLimit, wire_bytes

_UNSUPPORTED = frozenset({"percentile", "distinct_count"})
_MAX_DECODE_BYTES = 256 * 1024
#: A field name that a quoted JSON path holds without escapes; any other name takes the row-by-row reader.
_PLAIN_MEMBER = re.compile(r"[A-Za-z0-9_-]+")
#: Rows between deadline and cancellation checks in the Python reduction loop.
_CHECK_EVERY = 512
#: Retained bytes charged for each group's accumulators, beyond held extreme values.
_GROUP_BYTES = 256
#: Result bytes held back for the continuation token and the returned count.
_PAGE_RESERVE = cursors._MAX_TOKEN_BYTES + 8


@dataclass(frozen=True, slots=True)
class _Shape:
    """The requested reduction, bound to the collection's declared fields."""

    timed: ir.GroupKey | None
    basis: Basis | None
    window: tuple[dt.date | None, dt.date | None]
    others: tuple[str, ...]
    sort_kinds: tuple[str, ...]
    fields: tuple[str, ...]
    kinds: tuple[str, ...]
    extremes: tuple[bool, ...]
    latest: bool
    values: tuple[ir.NamedAggregate, ...]
    #: Aggregate names carrying their own filter, keyed to per-aggregate accumulators.
    wheres: tuple = ()

    def reads(self) -> tuple[str, ...]:
        """Every declared field the reduction reads: aggregated values, group keys and the timing basis."""
        timing = () if self.basis is None else (self.basis.field, self.basis.offset)
        return tuple(dict.fromkeys(name for name in (*self.fields, *self.others, *timing) if name is not None))


@dataclass(frozen=True, slots=True)
class _Plan:
    strategy: str
    reason: str
    release: str
    rollup: tuple | None = None

    def describe(self, shape: _Shape) -> dict:
        basis = None
        if shape.basis is not None:
            basis = {"field": shape.basis.field, "bucket": shape.timed.bucket, "offset": shape.basis.offset,
                     "kind": shape.basis.kind, "from": shape.timed.window_from, "to": shape.timed.window_to}
        return {"strategy": self.strategy, "reason": self.reason, "release": self.release,
                "rollup": None if self.rollup is None else self.rollup[1].name, "basis": basis}


def _refuse_request(query, limits) -> None:
    if not isinstance(query, ir.Query) or query.source.domain != "collections" or query.aggregate is None:
        raise QueryError("QUERY_UNSUPPORTED", "only a grouped collection reduction runs here")
    if query.execution_profile != limits.profile:
        raise QueryError("QUERY_PROFILE_UNAVAILABLE", "the request names a profile this session does not run")
    if query.where is not None:
        raise QueryError("QUERY_UNSUPPORTED", "bound a reduction by its local-day window: group_by[n].from and .to")
    if (query.joins or query.having is not None or query.text is not None
            or query.graph is not None or sum(key.bucket is not None for key in query.aggregate.groups) > 1):
        raise QueryError("QUERY_UNSUPPORTED", "this reduction shape is not available")
    if any(value.op in _UNSUPPORTED for value in query.aggregate.values):
        raise QueryError("QUERY_UNSUPPORTED", "percentile and distinct count are not assembled from rollups")


def check_shape(query, manifest, limits) -> None:
    """Every refusal a reduction gets from its request and declaration; compose runs it too."""
    _refuse_request(query, limits)
    _shape(query, manifest)


def _public(field: ir.Field) -> str:
    """A field's result name: the declared path, or ``first.second.name`` through references."""
    return f"{field.alias}.{field.path}" if field.alias is not None else field.path


def _shape(query, manifest, targets=None) -> _Shape:
    declared = manifest.schema.fields
    targets = targets or {}
    aggregate = query.aggregate

    def spec(field):
        if field.alias is None:
            return declared.get(field.path)
        target = targets.get(field.alias)
        return None if target is None else target.schema.fields.get(field.path)

    if any(spec(field) is None for field in
           (*[key.field for key in aggregate.groups],
            *[value.field for value in aggregate.values if value.field is not None])):
        raise QueryError("QUERY_UNSUPPORTED", "reductions address declared top-level fields")
    timed = next((key for key in aggregate.groups if key.bucket is not None), None)
    if timed is not None and timed.field.alias is not None:
        raise QueryError("QUERY_UNSUPPORTED", "bucket a field of the queried collection")
    basis = None if timed is None else rollups.basis(declared, timed.field.path)
    if timed is not None and basis is None:
        raise QueryError("QUERY_UNSUPPORTED", "a time bucket needs a declared date or datetime field")
    window = (None, None) if timed is None else tuple(
        None if day is None else dt.date.fromisoformat(day) for day in (timed.window_from, timed.window_to))
    others = tuple(_public(key.field) for key in aggregate.groups if key.bucket is None)
    fields = tuple(dict.fromkeys(_public(value.field) for value in aggregate.values
                                 if value.field is not None))
    specs = {field.path if field.alias is None else field.alias + "." + field.path: spec(field)
             for field in (*[key.field for key in aggregate.groups],
                           *[v.field for v in aggregate.values if v.field is not None])}
    return _Shape(
        timed, basis, window, others,
        tuple(specs[name].type for name in others), fields,
        tuple(declared_kind(specs[name].type, specs[name].enum) for name in fields),
        tuple(any(value.op in EXTREMES and _public(value.field) == name for value in aggregate.values
                  if value.field is not None) for name in fields),
        any(value.op == "latest" for value in aggregate.values), aggregate.values,
        tuple(value.name for value in aggregate.values if value.where is not None))


def _answers(rollup, shape: _Shape) -> bool:
    if shape.timed is None or rollup.basis != shape.basis or rollup.bucket != shape.timed.bucket:
        return False
    if rollup.groups != shape.others:
        return False
    return all((value.op == "count" and value.field is None) or rollup.reduces(value.field.path, value.op)
               for value in shape.values)


def _aligned(shape: _Shape) -> bool:
    """Whether the window covers whole buckets, so stored buckets answer it exactly."""
    start, end = shape.window
    bucket = shape.timed.bucket
    if start is not None and bucket_key(start, bucket) != start.isoformat():
        return False
    after = None if end is None else end + dt.timedelta(days=1)
    return after is None or bucket_key(after, bucket) == after.isoformat()


def _plan(session, collection_id: str, shape: _Shape, uniform: bool) -> _Plan:
    if not uniform:
        return _Plan("base", "mixed_release", "admitted")
    if session._projected_fields & set(shape.reads()):
        return _Plan("base", "fields_projected", "uniform")
    admitted = session._field_plans[collection_id].whole_fields

    def eligible(definition):
        rollup = definition[1]
        dependencies = (*rollup.groups, *(name for name, _ in rollup.values), rollup.basis.field, rollup.basis.offset)
        return all(name is None or name in admitted for name in dependencies)

    matching = [definition for definition in rollups.definitions(session.connection, collection_id)
                if eligible(definition) and _answers(definition[1], shape)]
    ready = [definition for definition in matching if definition[2] == "ready"]
    if ready and not _aligned(shape):
        return _Plan("base", "window_unaligned", "uniform")
    if ready:
        return _Plan("rollup", "rollup_ready", "uniform", ready[0])
    return _Plan("base", "rollup_building" if matching else "no_matching_rollup", "uniform")


def _charge(session, visits: int) -> None:
    if session._estimated_visits + visits > session.limits.max_row_visits:
        raise QueryError("QUERY_COST_LIMIT")
    session._estimated_visits += visits


def _bounded_count(session, sql: str, parameters) -> int:
    return session.connection.execute(f"SELECT count(*) FROM ({sql} LIMIT ?)",  # noqa: S608 - fixed text
                                      (*parameters, session.limits.max_row_visits + 1)).fetchone()[0]


def _boundary(bucket: str, identity: str) -> str:
    """A page's last group as a short cursor boundary: its bucket and a digest of its identity."""
    return f"{bucket}|{hashlib.sha256(identity.encode()).hexdigest()[:40]}"


def requested_order(query) -> tuple[tuple[str, bool, bool], ...] | None:
    """The caller's group order as ``(result name, descending, nulls first)``, or None for the default.

    Validation appends every group key the request leaves out, ascending, as an implicit tie-breaker;
    a request that names no key keeps the stored (bucket, identity) order.
    """
    if not any(not key.implicit for key in query.order_by.keys):
        return None
    return tuple((_public(key.field), key.direction == "desc", key.nulls == "first")
                 for key in query.order_by.keys)


def _sortable(value):
    """One comparable key for a result value: numbers before text, both in their natural order."""
    if isinstance(value, bool):
        return (2, value)
    if isinstance(value, (int, float)):
        return (0, value)
    if isinstance(value, str):
        return (1, value)
    return (3, repr(value))


def order_groups(order, items, row_of):
    """``items`` stably reordered by ``order``; their incoming order breaks every tie."""
    ordered = list(items)
    for name, descending, nulls_first in reversed(order):
        valued = [item for item in ordered if row_of(item).get(name) is not None]
        empty = [item for item in ordered if row_of(item).get(name) is None]
        valued.sort(key=lambda item: _sortable(row_of(item)[name]), reverse=descending)
        ordered = empty + valued if nulls_first else valued + empty
    return ordered


def _row(shape: _Shape, bucket, tagged, rows: int, accumulators, extra=None) -> dict:
    result = {} if shape.timed is None else {shape.timed.field.path: bucket}
    unresolved = []
    for name, tag in zip(shape.others, tagged, strict=True):
        if tag[0] == "u":
            unresolved.append(name)
        elif tag[0] != "m":
            result[name] = None if tag[0] == "n" else tag[1]
    for value in shape.values:
        if value.where is not None:
            held = extra["filtered"].get(value.name) if extra is not None else None
            if held is None:
                held = Accumulator()  # no row of the group passed the filter: a count of 0, any other value null
            result[value.name] = held if isinstance(held, int) else held.result(value.op)
        elif value.op == "count" and value.field is None:
            result[value.name] = rows
        else:
            result[value.name] = accumulators[_public(value.field)].result(value.op)
    if unresolved:
        result["unresolved"] = unresolved
    if extra is not None:
        result["combined"] = {"count": rows, "unresolved_rows": extra["unresolved_rows"],
                              "unresolved_values": unresolved_values(extra["pairs"])}
    return result


def _from_rollup(session, shape: _Shape, plan: _Plan, after: str | None):
    """Stored groups of the window in primary-key order, from just past ``after``."""
    rollup_id, rollup, _, _ = plan.rollup
    names = [name for name, _ in rollup.values]
    start, end = (None if day is None else day.isoformat() for day in shape.window)
    resume = None if after is None else after.partition("|")[0]
    first = max(start or "", resume or "")
    with closing(rollups.bucket_states(session.connection, rollup_id, first=first, last=end)) as stored:
        for bucket, identity, tagged, rows, accumulators, _ in stored:
            session.check()
            if after is not None:
                if bucket != resume:
                    raise QueryError("QUERY_CURSOR_STALE")
                if _boundary(bucket, identity) == after:
                    after = None
                continue
            yield bucket, identity, tagged, rows, dict(zip(names, accumulators, strict=True)), None
    if after is not None:
        raise QueryError("QUERY_CURSOR_STALE")


def _scan_sql(session, collection_id: str, layout, predicate: str, fields: tuple[str, ...], *,
              semantic_fields=frozenset(), with_row_id=False):
    """Choose released dependencies before decoding any canonical value.

    With ``with_row_id`` every variant selects ``i.row_id`` first and its
    decoder returns ``(row_id, values)``; the raw item key stays at ``row[1]``.
    """
    columns, source, decode, _ = scan_parts(session, collection_id, layout, fields, semantic_fields=semantic_fields)
    head = "i.row_id," if with_row_id else ""
    skip = 1 + with_row_id
    sql = (f"SELECT {head}i.item_key,{','.join(columns)} FROM {source} "  # noqa: S608 - internal membership predicate
           f"WHERE i.collection_id=? AND {predicate}")
    if with_row_id:
        return sql, lambda row: (row[0], decode(row[skip:]))
    return sql, lambda row: decode(row[skip:])


def scan_parts(
    session, collection_id: str, layout, fields: tuple[str, ...], *, semantic_fields=frozenset(),
    allow_row_fallback=True,
):
    """The columns that read released ``fields`` of ``items i``, their source relation, and a decoder of those cells.

    The decoder takes the cells in order and returns the row's values of ``fields``. The final
    result gives the number of leading columns whose storage classes need no packed encoding.
    """
    from ..collection_store.field_admission import WHOLE_SUBTREE

    selection = session._selected_fields(collection_id, fields)

    if layout is not None and layout.encoding == typed_storage.TYPED_V2:
        from ..collection_store.native_rows import prepare_dense_selection

        # A field that a later revise added has no column: its value is in the row's residual JSON. SQLite hands
        # over just that member, so the scan stays one statement and decodes no field the caller may not read.
        added = [name for name in selection if name not in layout.fields]
        whole = all((selection[name] is True or selection[name] is WHOLE_SUBTREE) and _PLAIN_MEMBER.fullmatch(name)
                    for name in added)
        prepared = prepare_dense_selection(
            session.connection, layout, {name: tree for name, tree in selection.items() if name in layout.fields},
            max_bytes=_MAX_DECODE_BYTES, check=session.check, semantic_fields=semantic_fields) if whole else None
        if prepared is not None:
            columns, decode_dense, plain_prefix = prepared
            stored = len(columns)
            members = tuple(enumerate(added, start=stored))
            columns = [*columns, *(f"CASE WHEN t.values_bytes BETWEEN 2 AND {_MAX_DECODE_BYTES} "
                                   f"THEN t.r -> '$.\"{name}\"' END" for name in added)]

            def decode_native(cells):
                values = decode_dense(cells[:stored] if members else cells)
                if values is not None:
                    for at, name in members:
                        if cells[at] is not None:
                            value = json.loads(cells[at])
                            if selection[name] is True and isinstance(value, dict | list):
                                raise QueryError("QUERY_UNAVAILABLE")  # the caller's grant admits a scalar here
                            values[name] = value
                    return values
                if not allow_row_fallback:
                    raise RecordVisitLimit
                return session.selected_values(cells[0], layout, fields, max_bytes=_MAX_DECODE_BYTES, check=session.check)

            return (columns, f"{layout.items} i LEFT JOIN {layout.current_relation} t ON t.row_id=i.row_id",
                    decode_native, plain_prefix)

    if layout is not None and layout.encoding == typed_storage.TYPED_V1 and all(name in layout.fields and (selection.get(name) is True
                                 or selection.get(name) is WHOLE_SUBTREE) for name in fields):
        # Dense admitted scalars share one scan; residuals still need the bounded field-tree reader.
        columns = [(name, layout.fields.index(name)) for name in fields]
        selected = [f"t.{kind}{ordinal}" for _, ordinal in columns for kind in "tvk"]
        # Cell positions of each field's tag, after both row versions; whole scalars must not hold a JSON tree.
        slots = tuple((name, 3 * index - 1) for index, (name, _) in enumerate(columns, start=1))
        scalars_only = tuple(at for name, at in slots if selection[name] is True)
        missing, json_tag = typed_storage.MISSING, typed_storage.JSON
        string, int64, decode_value = typed_storage.STRING, typed_storage.INT64, typed_storage.decode_value

        def decode_typed(row):
            if row[0] != row[1]:
                raise QueryError("QUERY_UNAVAILABLE")
            for at in scalars_only:
                if row[at] == json_tag:
                    raise QueryError("QUERY_UNAVAILABLE")
            values = {}
            for name, at in slots:
                tag = row[at]
                if tag != missing:
                    value = row[at + 1]
                    # typed_storage.decode_value's STRING and INT64 rows, inline to skip a call per row.
                    if (tag == string and type(value) is str) or (tag == int64 and type(value) is int):
                        values[name] = value
                    else:
                        values[name] = decode_value(tag, value, row[at + 2])
            return values

        return (["i.row_version", "t.row_version", *selected],
                f"{layout.items} i LEFT JOIN {layout.current_relation} t ON t.row_id=i.row_id", decode_typed, 2)

    if not allow_row_fallback:
        # No cheap route reads these fields: one has no stored column, such as a field a later revise added.
        # That is a fact about the plan, not a busy store, so the ordinary snapshot read answers instead.
        raise QueryError("QUERY_UNAVAILABLE", "the fast route has no column for one of the fields")

    if layout is None:
        # The scan restricts i.collection_id to this admission. Reuse its proof for the bounded blob read.
        def decode_json(cells):
            return session._selected_json_values(cells[0], selection, max_bytes=_MAX_DECODE_BYTES, check=session.check)

        return ["i.row_id"], "items i", decode_json, 1

    def decode(cells):
        return session.selected_values(cells[0], layout, fields, max_bytes=_MAX_DECODE_BYTES, check=session.check)

    return ["i.row_id"], f"{layout.items} i", decode, 1


def _iter_rows(session, collection_id: str, shape: _Shape, layout, predicate: str):
    """Yield ``(item_key, values)`` of admitted rows, reading only the shape's dependencies."""
    read = shape.reads()
    semantic = frozenset()
    if (session._project_values is None and shape.basis is not None
            and shape.basis.field not in (*shape.fields, *shape.others)
            and layout is not None and layout.encoding == typed_storage.TYPED_V2):
        from ..collection_store.native_layout import Codec

        name = shape.basis.field
        if name in layout.fields and layout.codecs[layout.fields.index(name)] is (
                Codec.DATE if shape.basis.kind == "date" else Codec.DATETIME):
            semantic = frozenset((name,))
    sql, decode = _scan_sql(session, collection_id, layout, predicate, read, semantic_fields=semantic)
    project = session._project_values
    # Resolved once per scan rather than per row: the loop below runs for every admitted row.
    identity = layout.identity if layout is not None and layout.encoding == typed_storage.TYPED_V2 else None
    if identity is not None:
        from ..collection_store.native_identity import decode as decode_identity
    check, check_every, visited = session.check, _CHECK_EVERY, 0
    cursor = session.connection.execute(sql, (collection_id,))
    try:
        # One row at a time: a fetched batch would hold every row's payload before the first is decoded,
        # and no query limit charges that memory.
        for row in cursor:
            visited += 1
            if not visited % check_every:
                check()
            try:
                values = decode(row)
            except (typed_storage.TypedStorageError, ValueError, TypeError) as error:
                raise QueryError("QUERY_UNAVAILABLE") from error
            if project is not None:
                values = project(values)
            item_key = row[0]
            if identity is not None and type(item_key) is bytes:
                item_key = decode_identity(item_key, identity)
            yield item_key, values, None
    finally:
        cursor.close()


def _group_rows(limits, shape: _Shape, rows, after: str | None, *, include=None,
                wheres=None) -> tuple[list, int]:
    """Reduce an iterable of ``(item_key, values, context)`` into groups ordered from just past ``after``.

    ``include`` filters each row on its context: True combines it, False or None drop it
    (None is the caller's excluded_unresolved). ``wheres`` maps an aggregate name to a
    callable of the context, so a filtered aggregate counts or accumulates only accepted rows.
    """
    basis, bucket, timed = shape.basis, "", shape.timed
    start, end = shape.window
    floor = "" if after is None else after.partition("|")[0]
    reduced = tuple(zip(shape.fields, shape.kinds, shape.extremes, strict=True))
    wheres = wheres or {}
    groups, retained, flagged = {}, 0, 0
    empty_group = rollups.group_text({}, ())
    latest, bucket_keys = shape.latest, {}
    # Bound once: this loop runs for every admitted row.
    locate = None if basis is None else basis.locate
    others, group_text, max_state = shape.others, rollups.group_text, limits.max_state_bytes
    filtered_values = tuple(value for value in shape.values if value.where is not None)

    def plain(value):
        return None if value is UNRESOLVED else value

    for item_key, values, context in rows:
        order = None
        if locate is not None:
            located = locate(values, ordered=latest)
            if located is None:
                flagged += 1
                continue
            day, order = located
            if (start is not None and day < start) or (end is not None and day > end):
                continue
            bucket = bucket_keys.get(day)
            if bucket is None:
                bucket = bucket_key(day, timed.bucket)
                if len(bucket_keys) < 4096:
                    bucket_keys[day] = bucket
            if bucket < floor:
                continue
        if include is not None and include(context) is not True:
            continue
        identity = (bucket, group_text(values, others) if others else empty_group)
        group = groups.get(identity)
        if group is None:
            if len(groups) == limits.max_groups:
                raise _group_limit(timed is not None, limits.max_groups)
            group = groups[identity] = [group_key(values, shape.others), 0,
                                        {name: Accumulator() for name in shape.fields},
                                        {"filtered": {}, "unresolved_rows": 0, "pairs": Counter()}
                                        if include is not None else None]
            retained += _GROUP_BYTES
        group[1] += 1
        extra = group[3]
        if context is not None and extra is not None:
            if "unresolved" in getattr(context, "states", {}).values():
                extra["unresolved_rows"] += 1
            extra["pairs"].update(context.pairs)
        accumulators = group[2]
        for name, kind, extremes in reduced:
            retained += accumulators[name].add(plain(values.get(name)), kind, item_key, order, extremes)
        for value in filtered_values:
            if wheres.get(value.name, lambda context: False)(context) is not True:
                continue
            filtered = group[3]["filtered"]
            if value.op == "count" and value.field is None:
                filtered[value.name] = filtered.get(value.name, 0) + 1
                continue
            accumulator = filtered.setdefault(value.name, Accumulator())
            public = _public(value.field)
            kind = shape.kinds[shape.fields.index(public)]
            retained += accumulator.add(plain(values.get(public)), kind, item_key, order,
                                        value.op in EXTREMES)
        if retained > max_state:
            raise QueryError("QUERY_COST_LIMIT")
    return groups, flagged


def _group_limit(bucketed: bool, cap: int) -> QueryError:
    """A group-limit refusal whose repair fits the query's keys: only a bucketed key has a window."""
    if bucketed:
        return QueryError("QUERY_GROUP_LIMIT", "narrow the local-day window or coarsen the bucket",
                          repair="Narrow the local-day window or coarsen the bucket.")
    return QueryError("QUERY_GROUP_LIMIT", f"more than {cap} groups",
                      repair=f"Narrow the rows with where, or group by fewer or coarser fields; "
                             f"a reduction answers at most {cap} groups.")


def _from_rows(session, limits, collection_id: str, shape: _Shape, layout, predicate: str,
               after: str | None) -> tuple[list, int]:
    """Reduce the admitted rows of the window into groups ordered from just past ``after``.

    Flagged rows count whatever the window, since their local day is unknown.
    Rows of buckets before the cursor's bucket are skipped, not retained.
    """
    # Closed here, so a refusal mid-scan releases the cursor before the session's connection closes.
    with closing(_iter_rows(session, collection_id, shape, layout, predicate)) as rows:
        groups, flagged = _group_rows(limits, shape, rows, after)
    session.check()
    if shape.timed is None and not shape.others and not groups:
        # An ungrouped reduction of no rows is one row: zero counts, null values.
        groups["", "[]"] = [(), 0, {name: Accumulator() for name in shape.fields}, None]
    ordered = sorted(groups.items(), key=lambda item: item[0])
    if after is not None:
        resume = next((n for n, ((bucket, identity), _) in enumerate(ordered) if _boundary(bucket, identity) == after),
                      None)
        if resume is None:
            raise QueryError("QUERY_CURSOR_STALE")
        ordered = ordered[resume + 1:]
    return [(bucket, identity, *group) for (bucket, identity), group in ordered], flagged


def _binding(session, query, collection_id: str, manifest, shape: _Shape, uniform: bool, strategy: str) -> dict:
    """What a group page's continuation binds: caller, manifest version and the collection's freshness
    basis over the fields read, or a refusal where no such basis bounds the visible state. A base scan
    also binds a derived collection's row position; a rollup page reads only the store's buckets."""
    read = {*shape.fields, *shape.others}
    if shape.basis is not None:
        read |= {name for name in (shape.basis.field, shape.basis.offset) if name is not None}
    field_plan = session._field_plans[collection_id]
    if uniform and read <= field_plan.whole_fields:
        basis = query_freshness.uniform_basis(session.connection, collection_id, read)
        if basis is None:
            raise QueryError("QUERY_UNAVAILABLE", "continuation needs the collection's freshness basis")
        visible = cursors._hash(asdict(basis))
    else:
        admitted = session.admit(collection_id)
        if admitted.visible_count + session._estimated_visits > session.limits.max_row_visits:
            raise QueryError("QUERY_COST_LIMIT")
        session._estimated_visits += admitted.visible_count
        # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
        digest = hashlib.sha256(b"exomem.group-visible-dependencies.v1\0")
        with closing(session.connection.execute(
                f"SELECT i.row_id,i.item_key FROM {admitted.items} i WHERE i.collection_id=? AND {admitted.membership_sql} "
                "ORDER BY i.row_id", (collection_id,))) as rows:
            for row_id, key in rows:
                values = session.selected_values(row_id, admitted.layout, read,
                                                 max_bytes=_MAX_DECODE_BYTES, check=session.check)
                digest.update(cursors._json([key, values]).encode() + b"\n")
        visible = digest.hexdigest()
    return {**cursors.caller_binding(session, query), "schema": cursors._hash([collection_id,
            manifest.manifest_version.hash]),
            "visible": visible if strategy == "rollup" else cursors.with_rows(session, collection_id, visible)}


def _reordered(limits, shape: _Shape, order, groups, after: str | None) -> list:
    """Every group, at most the session's group cap, in the requested order, from just past ``after``."""
    held = []
    for group in groups:
        if len(held) == limits.max_groups:
            raise _group_limit(shape.timed is not None, limits.max_groups)
        held.append(group)
    rows = [_row(shape, group[0], *group[2:]) for group in held]
    ordered = [held[index] for index in order_groups(order, range(len(held)), lambda index: rows[index])]
    if after is not None:
        resume = next((n for n, group in enumerate(ordered) if _boundary(group[0], group[1]) == after), None)
        if resume is None:
            raise QueryError("QUERY_CURSOR_STALE")
        ordered = ordered[resume + 1:]
    return ordered


def _assemble(session, query, shape: _Shape, ordered, envelope: dict, mint) -> dict:
    """Whole groups up to the page limit and the result byte cap; a stop with groups left mints a cursor."""
    empty = {**envelope, "groups": [], "returned": 0, "has_more": False, "truncated": False,
             "truncation_reason": "limit", "next_cursor": ""}
    rows, used, last, reason = [], wire_bytes(empty) + _PAGE_RESERVE, None, None
    for bucket, identity, tagged, count, accumulators, extra in ordered:
        if len(rows) == query.page.limit:
            reason = "limit"
            break
        row = _row(shape, bucket, tagged, count, accumulators, extra)
        size = wire_bytes(row) + 2
        if used + size > MAX_RESULT_BYTES:
            if not rows:
                raise QueryError("QUERY_RESULT_TOO_LARGE", "one group exceeds the result size cap")
            reason = "bytes"
            break
        rows.append(row)
        used += size
        last = (bucket, identity)
    token = None if reason is None else mint(_boundary(*last))
    result = {**envelope, "groups": rows, "returned": len(rows), "has_more": reason is not None,
              "truncated": reason is not None, "truncation_reason": reason, "next_cursor": token}
    session.check()
    if wire_bytes(result) > MAX_RESULT_BYTES:
        raise QueryError("QUERY_RESULT_TOO_LARGE")
    return result


def reduce(session, query, *, as_of: str | None = None) -> dict:
    """Explain, preview, dry-run or execute one page of a grouped reduction inside ``session``.

    A continuation (``page.after``) keeps its first page's ``as_of``; a different one is refused.
    """
    session.check()
    limits = session.limits
    if getattr(query, "mode", None) == "compose":
        raise QueryError("QUERY_UNSUPPORTED", "compose reads no values")
    _refuse_request(query, limits)
    collection_id = query.source.ref
    codec, payload, frozen = cursors.freeze(session, query, as_of)
    frozen = frozen.isoformat()
    # Admission proves uniform release, including a summary collection's complete owner release.
    with session._manifest(collection_id) as (manifest, _, _, uniform):
        shape = _shape(query, manifest)
    plan = _plan(session, collection_id, shape, uniform)
    result = {"source": asdict(query.source), "query_version": query.version,
              "schema_version": manifest.schema.version, "mode": query.mode, "as_of": frozen,
              "execution_profile": limits.profile, "bounds": limits.bounds(), "plan": plan.describe(shape)}
    binding = after = None
    if payload is not None:
        binding = _binding(session, query, collection_id, manifest, shape, uniform, plan.strategy)
        codec.verify(payload, binding)
        after = payload["boundary"]
    if query.mode == "explain":
        return result
    layout = predicate = None
    if plan.strategy == "rollup":
        start, end = (None if day is None else day.isoformat() for day in shape.window)
        visits = _bounded_count(session, "SELECT 1 FROM rollup_buckets WHERE rollup_id=? AND bucket>=? AND bucket<=?",
                                (plan.rollup[0], start or "", end or "\uffff"))
        _charge(session, visits)
    else:
        # Uniform admission counts rows; mixed admission streams released row ids to bounded temp.
        admitted = session.admit(collection_id)
        visits, layout, predicate = admitted.visible_count, admitted.layout, admitted.membership_sql
    # What the plan reads, exactly: released rows on the base path, stored buckets on the rollup path.
    read = {"rollup_buckets" if plan.strategy == "rollup" else "admitted_rows": visits}
    if query.mode == "preview":
        return {**result, **read}
    if query.mode == "dry_run":
        return {**result, "admitted": True, **read}
    order = requested_order(query)
    # A requested order needs every group before the first page, so the cursor resumes after the sort.
    start = after if order is None else None
    stored = _from_rollup(session, shape, plan, start) if plan.strategy == "rollup" else None

    def mint(boundary: str) -> str:
        nonlocal binding, codec
        codec = codec or cursors._codec(session)
        binding = binding or _binding(session, query, collection_id, manifest, shape, uniform, plan.strategy)
        return codec.mint(binding, as_of=frozen, boundary=boundary)

    try:
        if stored is not None:
            ordered, flagged = stored, plan.rollup[3]
        else:
            ordered, flagged = _from_rows(session, limits, collection_id, shape, layout, predicate, start)
        if order is not None:
            ordered = _reordered(limits, shape, order, ordered, after)
        # Flagged rows have no local day, so they are counted over the released collection, not the window.
        envelope = {**result, "flagged_rows": flagged, "flagged_scope": "collection", **read}
        return _assemble(session, query, shape, ordered, envelope, mint)
    finally:
        if stored is not None:
            stored.close()
