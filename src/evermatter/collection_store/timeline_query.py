"""Answer `query_records` with `timeline`: the spans of one field over the rows that `filters` select.

A field whose span index is ready answers from it, whatever the selection. Without a ready index, a selection
whose rows hold at most `DIRECT_BOUND` versions is folded from its versions, and a larger one is refused as
warming while the store builds the index. Both paths decide a value predicate as `filters` decide a current value
(`query_compat.match`), once per distinct value (`timeline_index.keyed`), and take the details of a page from
`timeline.fold`, so they return the same spans, totals and order.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from .. import (
    collection_profiles,
    collection_refs,
    context_refs,
    query_data,
    record_formats,
    state_paths,
)
from .. import structured_collections as collections
from ..governance import egress
from ..query_compat import DEFAULT_OP, OPS, match
from ..query_engine import ir, legacy, runtime, scalars, validation
from ..vault_store import mode as store_mode
from ..vault_store import read as store_read
from . import ownership, timeline, timeline_index

#: The keys of a `timeline` argument: closed names that the tool schema fixes.
KEYS = frozenset({"field", "value", "at", "from", "to", "changes"})  # nosemgrep: ep-word-set -- tool-schema keys
#: The query arguments that a timeline answer honours; the tool schema fixes these names.
# nosemgrep: ep-word-set -- closed query_records argument names, fixed by the tool schema
COMPANIONS = frozenset({"collection", "filters", "columns", "descending", "limit", "continuation", "timeline"})
#: The query flags whose default (False) a facade may send with any query.
_FLAGS = frozenset({"expand_children", "include_agent_history"})  # nosemgrep: ep-word-set -- tool-schema names
#: The selected rows' summed versions up to which a timeline is folded from the versions (design D7). The
#: benchmark's direct bound cases set it, so a direct answer fits its 300 ms budget on either encoding with margin.
DIRECT_BOUND = 2_500
#: How long a warming query waits before it asks again; one build batch takes well under it.
RETRY_AFTER_MS = 2_000
#: Rows read in one statement while `filters` select rows by their current values.
_SELECT_BATCH = 500
_DAY_US = 86_400 * 1_000_000
# The filter grammar's closed operators that take a list (`query_compat.OPS`).
_LISTS = frozenset({"in", "nin"})  # nosemgrep: ep-word-set -- closed filter operators fixed by the query grammar
# nosemgrep: ep-word-set -- the reply envelope's keys, fixed by the records spec
_FIELDS = ("collection_id", "snapshot", "timeline", "spans", "returned", "total_matched", "truncated", "continuation")
_SHAPE = ('Send timeline as {"field": a field, "value": {"op": ..., "value": ...}}, with "at" (a date or an RFC 3339 '
          'instant) or with "from" and "to", and "changes": true to list the changes that took effect in the window.')
egress.register_projector("record_timeline", _FIELDS)


def invalid(argument: str, reason: str, remediation: str = _SHAPE) -> collections.CollectionError:
    return collections.CollectionError("TIMELINE_ARGUMENT_INVALID", f"{argument} {reason}",
                                       {"argument": argument, "remediation": remediation})


def conflicts(arguments: Mapping[str, Any]) -> None:
    """Refuse each query argument that a timeline answer does not honour, naming it."""
    offending = sorted(name for name, value in arguments.items()
                       if value is not None and name not in COMPANIONS
                       and not (name == "output_format" and value == "json")
                       and not (name in _FLAGS and value is False))
    if offending:
        raise invalid(offending[0], "is not taken with timeline" + (
            f" (nor {', '.join(offending[1:])})" if offending[1:] else ""),
            "Remove " + ", ".join(offending) + ". A timeline lists spans by effective time and selects rows with "
            "filters only; descending reverses its order.")


@dataclass(frozen=True, slots=True)
class Request:
    field: str
    op: str | None
    literal: Any
    at: str | None
    start: str | None
    end: str | None
    changes: bool
    lo: int | None  # the window's first instant, UTC microseconds, or None when it has no start
    hi: int | None  # the instant after the window, or None when it has no end

    def identity(self) -> dict[str, Any]:
        """What a continuation binds: the request as it was sent."""
        return {"field": self.field, "op": self.op, "value": self.literal, "at": self.at, "from": self.start,
                "to": self.end, "changes": self.changes}

    def window(self) -> dict[str, str | None] | None:
        if self.lo is None and self.hi is None:
            return None
        return {"from": None if self.lo is None else _instant(self.lo),
                "to": None if self.hi is None else _instant(self.hi)}

    def holds(self, start: int, end: int | None) -> bool:
        """Whether a span from `start` to `end` answers: it starts in the window, or overlaps it."""
        if self.hi is not None and start >= self.hi:
            return False
        if self.changes:
            return self.lo is None or start >= self.lo
        return self.lo is None or end is None or end > self.lo or start >= self.lo

    def absorbs(self, prior_start: int, prior_end: int) -> bool:
        """Whether a span that continues a hidden run (`_runs`) gives way to the span before it: always when only
        changes answer, since it is no change the caller can see, and otherwise when that span also answers."""
        return self.changes or self.holds(prior_start, prior_end)

    def order(self, entry: tuple, *, merging: bool, continues: bool = False) -> tuple[int, int, int]:
        """The sort key of an index entry (start_at, start_seq, row_id, ...): its start, or, for a caller whose
        hidden links merge, the window's start for a span that began before it. A merged span starts at its run's
        first span but may answer through a later one, so that one's start would place it by a hidden change; an
        entry that `continues` a hidden run and answers began, as its run, before the window."""
        start_at, start_seq, row_id = entry[:3]
        if merging and self.lo is not None and not self.changes:
            began = start_at < self.lo or continues
            return (max(start_at, self.lo), -1 if began else start_seq, row_id)
        return (start_at, start_seq, row_id)


def _instant(micros: int) -> str:
    return timeline.ordered_at(micros).text


def _time(argument: str, value: Any) -> timeline.Effective:
    try:
        return timeline.parse(value)
    except ValueError as error:
        raise invalid(argument, "is not a calendar date or an RFC 3339 instant with an offset",
                      "Send a date such as 2026-03-01 or an instant such as 2026-03-01T14:00:00Z.") from error


def parse(value: Any) -> Request:
    """The `timeline` argument, checked for shape; the field and its values are checked against the collection."""
    if not isinstance(value, Mapping) or not all(type(key) is str for key in value):
        raise invalid("timeline", "must be an object")
    unknown = sorted(set(value) - KEYS)
    if unknown:
        raise invalid(f"timeline.{unknown[0]}", "is not a timeline key")
    field = value.get("field")
    if type(field) is not str or not field:
        raise invalid("timeline.field", "must name a field")
    op = literal = None
    if value.get("value") is not None:
        predicate = value["value"]
        # nosemgrep: ep-word-set -- the predicate's two tool-schema keys
        if not isinstance(predicate, Mapping) or set(predicate) - {"op", "value"}:
            raise invalid("timeline.value", 'must be {"op": ..., "value": ...}')
        op = predicate.get("op", DEFAULT_OP)
        if op not in OPS:
            raise invalid("timeline.value.op", "is not a filter operator",
                          "Use one of " + ", ".join(sorted(OPS)) + ".")
        if op not in ir.PRESENCE_OPS and "value" not in predicate:
            raise invalid("timeline.value.value", f"is required with {op}")
        literal = predicate.get("value")
    at, start, end = value.get("at"), value.get("from"), value.get("to")
    changes = value.get("changes")
    if changes is not None and type(changes) is not bool:
        raise invalid("timeline.changes", "must be true or false")
    changes = changes is True
    if at is not None and (start is not None or end is not None or changes):
        raise invalid("timeline.at", "excludes from, to and changes",
                      "Send at alone for one instant or day, or from and to for a window.")
    if changes and start is None and end is None:
        raise invalid("timeline.changes", "needs from, to or both", "Name the window the changes took effect in.")
    lo = hi = None
    if at is not None:
        moment = _time("timeline.at", at)
        lo, hi = moment.order, moment.order + (1 if moment.at is not None else _DAY_US)
    else:
        if start is not None:
            lo = _time("timeline.from", start).order
        if end is not None:
            moment = _time("timeline.to", end)
            hi = moment.order + (1 if moment.at is not None else _DAY_US)
        if lo is not None and hi is not None and hi <= lo:
            raise invalid("timeline.to", "is before from", "Send a window whose to is at or after its from.")
    for name, bound in (("at" if at is not None else "from", lo), ("at" if at is not None else "to", hi)):
        try:
            if bound is not None:
                _instant(bound)
        except (OverflowError, ValueError) as error:
            raise invalid(f"timeline.{name}", "is outside the calendar a window can name",
                          "Send a time between the years 1 and 9999.") from error
    return Request(field, op, literal, at, start, end, changes, lo, hi)


def field_kind(readable, field: str) -> str:
    """The declared scalar type of the field, refusing a field the caller cannot name or that is not scalar.

    `readable` is the manifest after the caller's field plan, so a withheld field is refused exactly as an
    undeclared one, and the refusal never names the field it was sent.
    """
    root = field.split(".", 1)[0]
    if root not in readable.schema.fields:
        raise collections.CollectionError(
            "QUERY_FIELD_UNKNOWN", "timeline.field names no declared field of this collection",
            {"argument": "timeline.field", "allowed": sorted(readable.schema.fields),
             "remediation": "Name one of the fields in allowed."})
    kind = readable.schema.fields[root].type
    if "." in field or kind not in scalars.SCALAR_TYPES:
        raise collections.CollectionError(
            "TIMELINE_FIELD_NOT_SCALAR", f"{field} is not a top-level scalar field; {root} is of type {kind}",
            {"argument": "timeline.field",
             "remediation": "Name a top-level field of type " + ", ".join(sorted(scalars.SCALAR_TYPES)) + "."})
    return kind


def _check_literal(request: Request, kind: str) -> None:
    """Refuse a value predicate whose literal is not of the field's type, or a list past the membership limit."""
    op, literal = request.op, request.literal
    if op is None or op in ir.PRESENCE_OPS:
        return
    if op in ir.TEXT_OPS:
        if type(literal) is not str:
            raise invalid("timeline.value.value", f"must be a string with {op}")
        return
    if op in _LISTS and not isinstance(literal, list):
        raise invalid("timeline.value.value", f"must be a list with {op}")
    if op in _LISTS and len(literal) > (most := validation.LIMITS["membership_values"]):
        raise invalid("timeline.value.value", f"holds {len(literal)} values; {op} takes at most {most}",
                      f"Send at most {most} values with {op}, as a where clause takes, and query the rest separately.")
    for item in literal if op in _LISTS else [literal]:
        try:
            tag, _ = scalars.scalar_key(item, kind)
        except scalars.ScalarValueError as error:
            raise invalid("timeline.value.value", f"holds {json.dumps(item)}, which is not a {kind} value",
                          f"Send values of the field's type, {kind}; exists and missing test for an absent "
                          "value.") from error
        if tag in (scalars.MISSING_TAG, scalars.NULL_TAG):
            raise invalid("timeline.value.value", "holds null, which compares with nothing",
                          "Use op exists or missing to test for an absent value.")


def _string_fields(manifest) -> frozenset[str]:
    """The fields whose filters compare their values as the strings they are (`query_compat.match`)."""
    return frozenset(name for name, spec in manifest.schema.fields.items() if spec.type == "string")


def _decider(request: Request, readable, shown) -> Callable[[int, str], bool]:
    """Whether a span value, by its (tag, key), answers the value predicate.

    The same predicate in `filters` decides it, with the same matching code, on the value as the caller sees it, so
    a timeline selects a value exactly as a filter does. Each distinct value is decided once.
    """
    if request.op is None:
        return lambda tag, key: True
    # A link value reads in the current scheme, so a literal in either scheme names the same page.
    literal = request.literal if shown.links is None else context_refs.emitted_values(request.literal)
    test = {"column": "value", "op": request.op, "value": literal}
    as_string = request.field in _string_fields(readable)
    decided: dict[tuple[int, str], bool] = {}

    def decide(tag: int, key: str) -> bool:
        if (tag, key) not in decided:
            value = shown.value(timeline_index.value(*shown.key(tag, key)))
            decided[(tag, key)] = match({} if value is timeline.MISSING else {"value": value}, test,
                                        as_string=as_string)
        return decided[(tag, key)]

    return decide


_NARROW = ("This read checks access to every page its links name. Select fewer rows with filters, or narrow "
           "from and to.")
#: Each cause, after the cause itself, of filters that read every row the caller may read (`_scanned`).
_EVERY_ROW = ", so the filters read every row you may read to select rows. "
_WITHOUT_FILTERS = "Ask without filters, and narrow the spans with the timeline's value, from and to."
#: The remediation of an engine scan that ran out of the budget: the filters themselves cost too much.
_SCAN_SPENT = "The filters' scan used the Records budget, and narrower filters scan the same rows. " + _WITHOUT_FILTERS


def _within(deadline, remediation: str = _NARROW) -> None:
    """Stop a read that has spent its Records budget deciding links, naming what makes it cheaper."""
    if (expired := deadline.expired()) is not None:
        refusal = runtime.records_refusal(expired, deadline)
        refusal.details["remediation"] = remediation
        raise refusal


@contextlib.contextmanager
def _remedied(remediation: str):
    """Name `remediation` on a budget refusal that a page decision raised without one, as `_within` names it."""
    try:
        yield
    except collections.CollectionError as refusal:
        if refusal.code == "QUERY_TIMEOUT" and refusal.details.get("remediation") in (None, runtime.RECORDS_SPENT):
            refusal.details["remediation"] = remediation
        raise


class _Shown:
    """A field's values as the caller sees them: a link the caller may not follow reads as absent, and a text of a
    restricted caller has its unanswered references marked (`by_view`).

    Deciding a link may check its page's access, and a read can meet a link per row, so every decision of one
    read spends that read's Records `deadline` and stops it past the budget.
    """

    def __init__(self, field: str, links, deadline, by_view=None) -> None:
        self.field, self.links, self.keys, self.deadline = field, links, {}, deadline
        self.by_view = by_view

    def key(self, tag: int, key: str) -> tuple[int, str]:
        if self.links is None or tag != scalars.LINK_TAG:
            return tag, key
        if (tag, key) not in self.keys:
            shown = self.value(timeline_index.value(tag, key))
            self.keys[(tag, key)] = (tag, key) if shown is not timeline.MISSING else (scalars.MISSING_TAG, "")
        return self.keys[(tag, key)]

    def value(self, value: Any) -> Any:
        """`value` as the caller reads it: a ref in the current scheme, as a row shows it, or MISSING."""
        if type(value) is not str:
            return value
        if self.links is None:
            return value if self.by_view is None else self.by_view([value])[0]
        _within(self.deadline)
        shown = self.links({self.field: value}).get(self.field)
        return timeline.MISSING if shown is None else shown


def _prime_links(shown: _Shown, pairs: list[tuple[int, str]]) -> None:
    """Decide together, for the caller, the pages that the link values among `pairs`, each a (tag, key), name.

    It only readies what `_Shown` decides later, a batch of values per check of the read's Records budget.
    """
    if shown.links is None:
        return
    found: dict[str, None] = {}
    for tag, key in pairs:
        if tag == scalars.LINK_TAG and type(value := timeline_index.value(tag, key)) is str:
            found[value.strip()] = None
    values = list(found)
    for start in range(0, len(values), _SELECT_BATCH):
        _within(shown.deadline)
        shown.links.prime_links(values[start:start + _SELECT_BATCH])


def _runs(spans: list[tuple[int, timeline.Span]], shown: _Shown) -> dict[tuple[int, int, int], tuple[bool, timeline.Span]]:
    """Each span, by (row_id, start order), with whether it continues a hidden run, and its run's span.

    Back-to-back spans of a row that the caller reads as absent are one span to the caller, from the first one's
    start, previous value and change to the last one's end, so a reader learns nothing of a change between values
    it may not see. `spans` holds every span of each row it names, in order, as `timeline_index.folded` gives them.
    """
    found: dict[tuple[int, int, int], tuple[bool, timeline.Span]] = {}
    members: list[tuple[int, int, int]] = []

    def close() -> None:
        if members:
            merged = replace(found[members[0]][1], end=found[members[-1]][1].end)
            for index, member in enumerate(members):
                found[member] = (index > 0, merged)
            members.clear()

    for row_id, span in spans:
        at = (row_id, *span.start.order)
        found[at] = (False, span)
        hidden = shown.value(span.value) is timeline.MISSING
        if not (hidden and members and members[-1][0] == row_id and not span.first
                and shown.value(span.previous) is timeline.MISSING):
            close()
        if hidden:
            members.append(at)
    close()
    return found


def _links(writer, manifest, field: str, filters, columns):
    """The caller's link projector, when the field, a filter or a column can read a link, and those link fields."""
    from .. import record_governance

    carrying = {name for name, spec in manifest.schema.fields.items()
                if record_governance._LinkProjector.carries_links(spec)}
    named = {field} | {str(predicate.get("column", "")).split(".", 1)[0] for predicate in filters or ()
                       if isinstance(predicate, Mapping)} | set(columns or ())
    if not (linked := sorted(carrying & named)):
        return None, linked
    # As in query_records: walk for the link index only when no published one is coming, since a walk
    # inside the query deadline outran the Records budget. A timeline selects on its field, so it refuses
    # while the index is coming rather than show a link as absent for want of it.
    links = record_governance._LinkProjector.create(
        writer.root, manifest, policy=writer._operation.policy, cold_index="unless_corpus_coming",
        authorize_path=writer._operation.allows_file, visible_path=None,
        authorize_paths=writer._operation.allows_files)
    if links.awaits_corpus():
        raise record_governance._link_index_warming(linked)
    return links, linked


def _current(writer, manifest, row_ids: list[int], snapshot: str, links, by_view) -> list[tuple[dict, dict]]:
    """Each row's `items` record and its current values as the caller reads them, with the system columns."""
    operation = writer._operation
    cursor = writer.connection.execute(
        "SELECT * FROM items WHERE row_id IN (SELECT value FROM json_each(?)) ORDER BY row_id", (json.dumps(row_ids),))
    names = [column[0] for column in cursor.description]
    items, _ = operation.field_rows(manifest.collection_id, [dict(zip(names, row, strict=True)) for row in cursor],
                                    snapshot)
    key_column = collection_profiles.profile_for(manifest.semantic_profile).item_id_property
    loaded = [(item, json.loads(item["values_json"])) for item in items]
    if links is not None:
        query_data.prime_rows(links, [values for _, values in loaded])
    found = []
    for item, values in loaded:
        if links is not None:
            values = links(values)
        if by_view is not None:
            values = by_view([values])[0]
        version = item.get("public_version") or writer._version(item)
        found.append((item, {**values, "collection_id": manifest.collection_id, key_column: item["item_key"],
                             "item_version": version}))
    return found


def _scanned(writer, manifest, filters, strings: frozenset[str]) -> tuple[list[int] | None, str]:
    """The ids of the rows that `filters` select, from the query engine's scan of the fields they name, or None
    with why the engine could not select them and what the caller can change, for a read that runs out of budget.

    The gate is the one `query_records` takes before it selects rows this way (`record_formats._selection_roots`
    and `StoreAdapter.selecting`): None for a collection with child tables, a caller other than the owner, a link,
    list or object field or a system column, whose filters only the rows as that caller reads them decide.
    """
    from ..governance import raw_protection
    from ..query_engine import sqlite
    from .reader import StoreAdapter

    cannot = "The query engine cannot select rows by these filters" + _EVERY_ROW + _WITHOUT_FILTERS
    # Neither of the first two causes changes with the filters, so they are named before a filter's.
    if manifest.child_tables:
        return None, "This collection has child tables" + _EVERY_ROW + _WITHOUT_FILTERS
    operation = writer._operation
    if not raw_protection.has_unrestricted_access(operation.root, operation.who):
        return None, ("You are not this collection's owner" + _EVERY_ROW + _WITHOUT_FILTERS
                      + " Or ask the collection's owner.")
    # A link, list or object field is the last cause that `_selection_roots` meets, so it is named only alone.
    roots = record_formats._selection_reads(manifest, filters=filters, sort_by=None, date_column=None,
                                            date_from=None, date_to=None, aggregate=None, expand_children=False,
                                            expand_child=None)
    if roots is None:
        return None, cannot
    if projected := record_formats.projected_roots(manifest, roots):
        fields = "fields" if len(projected) > 1 else "field"
        return None, (f"These filters name the link, list or object {fields} {', '.join(projected)}" + _EVERY_ROW
                      + "Filter on a field that holds plain values instead.")
    if system := sorted(roots & record_formats._profile_system_fields(manifest)):
        return None, (f"These filters name {', '.join(system)}, which is not a field of the collection" + _EVERY_ROW
                      + "Filter on a field that the collection declares instead.")
    busy = "The store is busy" + _EVERY_ROW + "Ask again when the store is less busy."
    adapter = StoreAdapter(writer, manifest, None)
    adapter.begin_query()
    try:
        with adapter.selecting() as store:
            if store is None:
                # The owner's scan is declined while queued reads wait, or for rows kept in an older layout.
                return None, busy if runtime.current_queued_checkpoint() is not None else cannot
            return sqlite.selected_rows(store.admitted, legacy.normalize(columns_available=(), filters=filters,
                                                                         string_columns=strings)), ""
    except runtime.QueryError as error:
        if error.code in {"QUERY_TIMEOUT", "QUERY_CANCELLED"}:
            refusal = runtime.records_refusal(error, adapter.deadline)
            if error.code == "QUERY_TIMEOUT":
                refusal.details["remediation"] = _SCAN_SPENT
            raise refusal from error
        # Busy readers, or a value past the decode cap: the rows as read decide, as query_records does.
        return None, busy if error.code == "QUERY_BUSY" else cannot


def _selection(writer, manifest, filters, released: Callable[[int, str], bool], snapshot: str,
               links, deadline, by_view) -> tuple[list[tuple[int, int]], bool]:
    """(row_id, row_version) of each current row the caller may read that `filters` select, by row id, and
    whether they are every current row of the collection.

    The rows' current values are read only where the query engine cannot select them (`_scanned`).
    """
    conn = writer.connection

    def readable(where: str, parameter) -> tuple[list[tuple[int, int]], int]:
        found = conn.execute(
            f"SELECT row_id,item_key,row_version FROM items WHERE {where} ORDER BY row_id",  # noqa: S608 - fixed
            (parameter,)).fetchall()
        return [(row_id, version) for row_id, key, version in found if released(row_id, key)], len(found)

    if not filters:
        rows, current = readable("collection_id=?", manifest.collection_id)
        return rows, len(rows) == current
    if links is not None:
        # The rows' link values read in the current scheme, so a filter in either scheme names the same page.
        filters = record_formats._emitted_link_filters(manifest, filters)
    strings = _string_fields(manifest)
    scanned, remediation = _scanned(writer, manifest, filters, strings)
    if scanned is not None:
        return readable("row_id IN (SELECT value FROM json_each(?))", json.dumps(scanned))[0], False
    rows = readable("collection_id=?", manifest.collection_id)[0]
    checks = [(predicate, predicate["column"] in strings)
              for predicate in json.loads(legacy.normalize(columns_available=(), filters=filters).filters_json)]
    versions = dict(rows)
    kept = []
    # Page decisions check the budget too, and their refusal names the cause that makes the filters read every row.
    with _remedied(remediation):
        for offset in range(0, len(rows), _SELECT_BATCH):
            # Reading a link value decides its page's access, so each batch spends the read's budget.
            _within(deadline, remediation)
            for item, values in _current(writer, manifest, [row for row, _ in rows[offset:offset + _SELECT_BATCH]],
                                         snapshot, links, by_view):
                if all(match(values, predicate, as_string=as_string) for predicate, as_string in checks):
                    kept.append((item["row_id"], versions[item["row_id"]]))
    return kept, False


def _owner(operation) -> bool:
    """Whether the caller is the collection's owner. A connector boundary limits what the owner reads, not what the
    owner's store keeps, so it does not take away the owner's place past the index limit."""
    from ..governance import raw_protection

    return raw_protection.has_unrestricted_access(operation.root, operation.who)


def _warming(writer, manifest, field: str) -> collections.CollectionError:
    """The refusal of a large selection before its field's index is ready, which asks the store to build it.

    Any reader who may name the field starts its index while the collection keeps fewer than
    `timeline_index.FIELD_LIMIT`; past that, only the owner does, and anyone else is told to ask the owner.
    """
    conn, cid = writer.connection, manifest.collection_id
    owner = _owner(writer._operation)
    if (not owner and timeline_index.state(conn, cid, field) is None
            and timeline_index.held(conn, cid) >= timeline_index.FIELD_LIMIT):
        return collections.CollectionError(
            "TIMELINE_INDEX_LIMIT",
            f"this collection already keeps its maximum of {timeline_index.FIELD_LIMIT} timeline indexes",
            {"limit": timeline_index.FIELD_LIMIT,
             "remediation": "Ask the collection's owner to read this timeline; the owner's read starts its index. A "
                            f"selection whose rows hold up to {DIRECT_BOUND} versions is read without an index, "
                            "but a query without narrowing filters reads every row you may read, so on a "
                            "large collection it can run out of the Records budget too."})
    timeline_index.request(writer.handle.path, cid, field, past_limit=owner)
    return collections.CollectionError(
        "TIMELINE_WARMING", f"the {field} timeline index is building for this selection",
        {"retry_after_ms": RETRY_AFTER_MS,
         "progress": timeline_index.progress(writer.connection, manifest.collection_id, field),
         "remediation": "Retry the same query after retry_after_ms. A filter that selects fewer rows is answered "
                        f"now: a selection whose rows hold up to {DIRECT_BOUND} versions reads them directly."})


def _whole(writer, cid: str, row_ids: list[int]) -> set[int]:
    """The page rows that the caller reads whole, decided from one read of their subjects."""
    operation = writer._operation
    if not row_ids:
        return set()
    return operation.whole_rows(cid, list(operation.iter_subjects(cid, row_ids=row_ids)))


def _provenance(writer, spans: list[tuple[int, timeline.Span]]) -> tuple[dict[int, str | None], dict]:
    """The `why` of each span's transaction and the sources of its version, one statement each."""
    conn = writer.connection
    whys = dict(conn.execute("SELECT txn_id,why FROM txns WHERE txn_id IN (SELECT value FROM json_each(?))",
                             (json.dumps(sorted({span.start.txn_id for _, span in spans})),)))
    sources: dict[tuple[int, int], list[str]] = {}
    pairs = json.dumps(sorted({(row_id, span.start.row_version) for row_id, span in spans}))
    for row_id, row_version, ref in conn.execute(
            "SELECT s.row_id,s.row_version,s.source_ref FROM json_each(?) p JOIN item_sources s "
            "ON s.row_id=json_extract(p.value,'$[0]') AND s.row_version=json_extract(p.value,'$[1]') "
            "ORDER BY s.row_id,s.row_version,s.ordinal", (pairs,)):
        sources.setdefault((row_id, row_version), []).append(ref)
    return whys, sources


def read(writer, readable, request: Request, *, filters=None, columns=None, descending=False, limit=None,
         continuation=None) -> dict[str, Any]:
    """The page of spans that answers `request`, bound to the caller's snapshot of the collection.

    One Records deadline covers the whole read, so the query engine's selection and every link decision share it.
    """
    deadline = runtime.current_deadline() or runtime.Deadline(runtime.QueryLimits(profile="records").timeout_ms)
    # Every page decision reads the same host configuration, vault mode and collection ownership, each answered
    # once for the read; the ownership binding is proved again when the read ends, as a flat query proves it.
    root = writer._operation.root
    with runtime.deadline_scope(deadline), state_paths.resolution_scope(), store_mode.read_mode_scope(root), \
            store_read.request_snapshot(root), ownership.read_scope(root, finalize=True), _remedied(_NARROW):
        # A page decision's budget refusal names no remediation of its own, so it takes the read's.
        return _read(writer, readable, request, deadline, filters=filters, columns=columns, descending=descending,
                     limit=limit, continuation=continuation)


def _read(writer, readable, request: Request, deadline, *, filters, columns, descending, limit,
          continuation) -> dict[str, Any]:
    from .. import record_governance

    operation, conn, cid = writer._operation, writer.connection, readable.collection_id
    kind = field_kind(readable, request.field)
    _check_literal(request, kind)
    try:
        record_formats._validate_query_projection_fields(readable, selected_child=None, filters=filters,
                                                         columns=columns, sort_by=None, aggregate=None,
                                                         date_column=None)
    except collections.CollectionError as error:
        if error.code != "INVALID_RECORD_QUERY_FIELD":
            raise
        raise record_governance._with_readable_columns(error, readable, {}) from error
    limit = query_data._bounded_limit(limit)
    released, snapshot = operation.row_release(cid)
    identity = {"timeline": request.identity(), "filters": filters, "columns": columns,
                "descending": bool(descending), "limit": limit}
    offset = record_formats._continuation_offset(continuation, readable, snapshot, identity)
    links, linked = _links(writer, readable, request.field, filters, columns)
    by_view = egress.stored_values_by_view(writer.root, policy=operation.policy, rows=True)
    shown = _Shown(request.field, links if kind == "link" else None, deadline, by_view)
    rows, every = _selection(writer, readable, filters, released, snapshot, links, deadline, by_view)
    decide = _decider(request, readable, shown)
    # An owner may open every page, so it reads each change as it was made; only another caller's hidden links merge.
    from ..governance import raw_protection

    merging = shown.links is not None and not raw_protection.has_unrestricted_access(operation.root, operation.who)
    details: dict[tuple[int, int, int], timeline.Span] = {}
    # A ready index is current through the last write, and it answers any selection faster than its versions fold.
    field_key = timeline_index.ready(conn, readable, request.field)
    small = sum(version for _, version in rows) <= DIRECT_BOUND
    if field_key is None and not small:
        raise _warming(writer, readable, request.field)
    runs: dict[tuple[int, int, int], tuple[bool, timeline.Span]] = {}
    if field_key is None:
        source, entries = "versions", []
        folded = list(timeline_index.folded(conn, request.field, kind, [row for row, _ in rows]))
        _prime_links(shown, [(tag, key) for _, _, tag, key in folded])
        if merging:
            runs = _runs([(row_id, span) for row_id, span, _, _ in folded], shown)
        for index, (row_id, span, tag, key) in enumerate(folded):
            start_at, start_seq = span.start.order
            details[(row_id, start_at, start_seq)] = span
            prior = folded[index - 1][1] if index and folded[index - 1][0] == row_id else None
            continues, merged = runs.get((row_id, start_at, start_seq), (False, span))
            if continues and request.absorbs(prior.start.order[0], start_at):
                continue
            # A continuing span that stays answers for its run, so the run itself must answer: a zero-length span
            # at the window's start answers by its start alone though its run ended there.
            if continues and not request.holds(merged.start.order[0], None if merged.end is None
                                               else merged.end.order[0]):
                continue
            entries.append((start_at, start_seq, row_id, None if span.end is None else span.end.order[0], tag, key))
        kept = sorted((entry for entry in entries if request.holds(entry[0], entry[3]) and decide(entry[4], entry[5])),
                      key=lambda entry: request.order(
                          entry, merging=merging, continues=runs.get((entry[2], entry[0], entry[1]), (False,))[0]),
                      reverse=bool(descending))
        total, page = len(kept), kept[offset:offset + limit]
    else:
        source = "index"
        # A selection small enough to fold is small enough to read row by row.
        window = {"lo": request.lo, "hi": request.hi, "changes": request.changes,
                  "rows": None if every else [row for row, _ in rows], "by_row": small and not every}
        # The read seeks the values that answer, each decided once, never each span.
        held = None
        if request.op is not None:
            met = timeline_index.values(conn, field_key, **window)
            _prime_links(shown, met)
            held = sorted(pair for pair in met if decide(*pair))
        hidden = None
        if merging:
            # The link values the caller reads as absent, so the index drops the spans `_runs` merges. The list
            # takes every span before one that answers: a changes read lists the values before its window, and a
            # window read also lists a span that ends at the window's start.
            seen = timeline_index.values(conn, field_key, **{**window, "lo": None}) if request.changes else \
                timeline_index.values(conn, field_key, **window, touching=True)
            _prime_links(shown, seen)
            # Only a link reads as absent for want of access (`_Shown.key`).
            hidden = [key for tag, key in seen
                      if tag == scalars.LINK_TAG and shown.key(tag, key)[0] == scalars.MISSING_TAG]
        total, page = timeline_index.page(conn, field_key, **window, held=held, hidden=hidden,
                                          descending=bool(descending), offset=offset, limit=limit)
    page_rows = sorted({entry[2] for entry in page})
    if source == "index":
        folded = list(timeline_index.folded(conn, request.field, kind, page_rows))
        _prime_links(shown, [(tag, key) for _, _, tag, key in folded])
        if merging:
            runs = _runs([(row_id, span) for row_id, span, _, _ in folded], shown)
        for row_id, span, _, _ in folded:
            details[(row_id, *span.start.order)] = span
    try:
        spans = [(entry[2], details[(entry[2], entry[0], entry[1])]) for entry in page]
        # A span that answers for its hidden run reads as the run, whichever of its spans the window took.
        spans = [(row_id, runs[(row_id, *span.start.order)][1] if runs else span) for row_id, span in spans]
    except KeyError as error:
        raise RuntimeError("the timeline index disagrees with the versions it was built from") from error
    current = {item["row_id"]: values for item, values in _current(writer, readable, page_rows, snapshot, links, by_view)}
    whole = _whole(writer, cid, page_rows)
    whys, sources = _provenance(writer, [(row_id, span) for row_id, span in spans if row_id in whole])
    # A source's release depends on its path alone, so each distinct source on the page is decided once.
    shown_sources = {ref: operation.allows_history_path(ref) for ref in sorted({ref for refs in sources.values()
                                                                                for ref in refs})}
    rendered = []
    for row_id, span in spans:
        values = current[row_id]
        found: dict[str, Any] = {"id": collection_refs.row_id(readable.semantic_profile, values)}
        value = shown.value(span.value)
        found.update({"missing": True} if value is timeline.MISSING else {"value": value})
        if span.first:
            found["first"] = True
        else:
            previous = shown.value(span.previous)
            found.update({"previous_missing": True} if previous is timeline.MISSING else {"previous": previous})
        found.update({"effective_from": timeline.shown(span.start),
                      "effective_to": None if span.end is None else timeline.shown(span.end),
                      "effective_basis": span.start.basis, "written_at": span.start.written_at})
        if row_id in whole:
            refs = sources.get((row_id, span.start.row_version), [])
            readable_refs = [ref for ref in refs if shown_sources[ref]]
            found.update({"transition_id": span.start.transition_id, "why": whys.get(span.start.txn_id),
                          "sources": readable_refs,
                          **({"sources_withheld": len(refs) - len(readable_refs)} if len(refs) > len(readable_refs)
                             else {})})
        if columns is not None:
            found["columns"] = {name: values[name] for name in columns if name in values}
        rendered.append(found)
    if links is not None and links.unchecked_values:
        # A walk that stopped at its cap withheld a link for want of the index, not by governance.
        from .. import record_governance

        raise record_governance._link_index_refusal(links, linked)
    rendered, _ = query_data._bounded_response_rows(rendered, overhead=1024)
    returned = len(rendered)
    truncated = offset + returned < total
    result = {
        "collection_id": cid, "snapshot": snapshot,
        "timeline": {"field": request.field, "window": request.window(), "source": source},
        "spans": rendered, "returned": returned, "total_matched": total, "truncated": truncated,
        "continuation": record_formats._encode_continuation(
            {"collection_id": cid, "snapshot": snapshot, "query": identity, "offset": offset + returned})
        if truncated else None,
    }
    return egress.project(record_governance._RecordEnvelope(result), egress.LEVEL_FULL, kind="record_timeline") or {}
