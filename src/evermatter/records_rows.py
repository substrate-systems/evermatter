"""The newest released rows of one Records collection, read within a bound, for recall's `records` block.

One job: read at most a handful of rows of one collection in a stated order, or say why none were read. The block
that serves them (`records_digest`) decides which collections to ask and how the answer reads.

A store-held collection is read through one `ReadSession` the caller owns, never a collection writer. Its rows come
from the query engine, so they pass the engine's own admission and release and equal the first page of the call the
block names. A collection that releases its rows one at a time (`LookupAdmission.uniform` false) is not read: the
engine would admit every row of it first, and a reason that never mentions size cannot hint at a withheld row.
A file collection is read through the governed Records query under a wall-clock bound.

The order is the first of these a collection has: the declared `subject.order` date, the date a declared index
leads with, its only date field. The query engine orders a store collection only by a field its published projection
holds, so a date no declared index covers cannot order it. A store collection with none is read by last write
(`updated_txn`), newest first, and only while it is small enough to order whole (`scan_rows`); a file collection with
none is not read. A collection whose order field is covered by an index it does not lead is read only while it is
small enough to scan. Nothing here knows a field
name or a state value: the collection's own schema decides.

Each row shows its natural key, then its declared non-link scalar fields in schema order. Whatever the caller may not
read is never selected, shown, counted or used to order. When the key holds a link field or a withheld part, a row
of a hashed-key collection shows its record ref in place of the key; under the ordered scheme the ref would spell
the key, so the collection is not read. Link fields are left out, so recall needs no link projection.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
from collections import Counter
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    collection_refs,
    item_keys,
    measurement_units,
    page_ids,
    query_data,
    record_currency,
    record_word_index,
    record_words,
    request_budget,
    row_names,
    structured_collections,
)
from .collection_store import derived_rows, index_migrations, row_ages
from .query_engine import ir, sql_views, typed_rows, typed_sql, validation
from .query_engine.errors import QueryError
from .working_set_state import bounded_statement

log = logging.getLogger(__name__)

READY, PARTIAL, HEADER, UNAVAILABLE = "ready", "partial", "header", "unavailable"
#: The display name of the last-write order. `Read.last_change` distinguishes it from field names.
LAST_CHANGE = "<last change>"
#: A total past this many rows is stated as unknown, never counted whole.
COUNT_CAP = 10_000
#: At most this many fields ride a row, and a value or a key is cut to these lengths (link-safe).
MAX_FIELDS = 12
VALUE_CHARS = 80
KEY_CHARS = 120
#: At most this many of the rows that the turn's words found are read, best first, and the names in the call that
#: returns them hold at most this many characters, so that the call stays short enough to repeat in a reply.
MATCHES_READ = 50
NAMES_CHARS = 600

# The reasons a collection is not read, each as a sentence the agent can repeat. None names a size except `TOO_LARGE`.
ROWS_NOT_READ = "Its rows are not read here."
TOO_LARGE = "It is too large to read within recall's time bound."
NO_ORDER = "It has no date to order its rows by."
KEY_NOT_SHOWN = "Its row keys cannot be shown here."
BUILDING = "Its index is still being built."
UNREADABLE = "It could not be read this time."
BUSY = "The store's readers were busy."
TIMED_OUT = "The read ran out of time."
ROW_TOO_LARGE = "The first row exceeded the query size limit. Request fewer columns."

# Why rows carry no age. A field-limited reader gets none, since a write to a withheld field moves it, and so does a
# reader from whom egress may hold back a link, since a write to that link moves it too; a file collection keeps no
# commit time, and a file's modification time is not the row's.
AGES_WITHHELD, AGES_LINK_HELD, AGES_UNKNOWN = "withheld", "link_held", "unknown"

# The field types the item schema fixes, not vocabulary: a collection's own declaration says which field holds a date.
# nosemgrep: ep-word-set -- the date field types the item schema fixes
_DATE_TYPES = frozenset({"date", "datetime"})


class Row(NamedTuple):
    """One row as served: its natural key or its record ref, its last write time, its readable values in order.

    ``id`` is the row id that `query_records` returns and `edit_record` accepts. Only a caller who may edit the row
    whole gets one: the unrestricted owner (`edits_whole`), on a store row that carries its age or a versioned file
    row; else None, and a derived or dataset row has none. ``basis`` is `row_ages.AT_OR_BEFORE`
    when ``changed`` only bounds the last change from above (a legacy row), else None. ``key_values`` holds the key's
    parts by field, so a date that only the key shows gets its date-passed note; a row shown by its ref holds none.
    """

    key: str | None
    ref: str | None
    changed: str | None
    values: tuple[tuple[str, Any], ...]
    id: str | None = None
    basis: str | None = None
    key_values: tuple[tuple[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class Matched:
    """The rows that hold words of the turn: how many, which words, and the filters that return them."""

    rows: int
    words: tuple[str, ...]
    where: tuple[dict[str, Any], ...]
    #: Whether `where` returns every one of the rows.
    whole: bool
    #: Whether `where` can return so many other rows that these do not all stand on the first page.
    wide: bool = False
    #: The date field that the call orders by, or None for the query's own order.
    order: str | None = None
    title: str = ""
    counts: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class Read:
    """What one collection's read found. A header or unavailable read carries a reason and no rows.

    ``total`` is the exact number of rows the caller may read, or None when it was not counted (`more_than` then
    says how far a bounded count got). ``fields_left`` counts the readable fields that a row does not show.
    """

    state: str
    title: str = ""
    reason: str = ""
    order: str | None = None
    rows: tuple[Row, ...] = ()
    total: int | None = None
    more_than: int | None = None
    fields_left: int = 0
    #: Whether the query engine served the rows, so a version-1 query reads the same page; a file read has no such call.
    engine: bool = False
    #: Why the rows carry no `changed`: `AGES_WITHHELD`, `AGES_LINK_HELD` or `AGES_UNKNOWN`; None when each row carries
    #: its own.
    ages: str | None = None
    #: Every field the caller may read that is typed `date`, shown or not, the key's included. The date-passed note
    #: reads it against the values a row shows.
    dates: frozenset[str] = frozenset()
    #: The read's columns in the order its query selects them, so a call can repeat them.
    select: tuple[str, ...] = ()
    last_change: bool = False
    #: The saved SQL views the caller can run on the collection, as (name, description) (`sql_views.recalled`).
    views: tuple[tuple[str, str], ...] = ()
    #: Each shown field's unit, as (field, symbol), and as (field, unit key) when the vocabulary no longer holds it.
    units: tuple[tuple[str, str], ...] = ()
    unresolved_units: tuple[tuple[str, str], ...] = ()
    #: The rows that hold words of the turn; they come first in ``rows``.
    matched: Matched | None = None


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def read_store(session, collection_id: str, *, rows: int, scan_rows: int) -> Read:
    """The newest ``rows`` of a store-held collection, or the reason none were read.

    A collection the caller may not read raises `QueryError` COLLECTION_NOT_FOUND, which the caller leaves out.
    Any other refusal, such as a spent deadline, propagates to the caller, which reports it as the entry's state.
    """
    lookup = session.admit_lookup(collection_id, visit_rows=False)
    if lookup.manifest.semantic_profile != "records":
        raise QueryError("COLLECTION_NOT_FOUND")
    # A header names the views too: a collection too large to read here is where a saved figure helps most.
    views = sql_views.recalled(session.vault_root, session.authorization, lookup.manifest)
    return replace(_read_store(session, lookup, rows=rows, scan_rows=scan_rows), views=views)


def _read_store(session, lookup, *, rows: int, scan_rows: int) -> Read:
    """`read_store` for an admitted Records collection."""
    collection_id, manifest, plan = lookup.collection_id, lookup.manifest, lookup.plan
    title = manifest.title
    if not lookup.uniform:
        return Read(HEADER, title, ROWS_NOT_READ)
    fields = manifest.schema.fields
    key_parts = _key_parts(session, lookup)
    if key_parts is None:
        return Read(HEADER, title, KEY_NOT_SHOWN)
    by_ref = not key_parts
    shown, fields_left = _shown(manifest, plan, key_parts)
    ready = index_migrations.ready_plan(session.connection, collection_id)
    if ready is None:
        return Read(UNAVAILABLE, title, BUILDING)
    order = _order_field(manifest, ready, readable=plan.whole_fields)
    as_of = _now().isoformat()
    last_change = order is None
    held = _ages_held(session, lookup)
    whole = held is None
    if last_change and (lookup.source is not derived_rows.STORE or not whole):
        return Read(HEADER, title, NO_ORDER)
    selected = set(key_parts) | set(shown)
    select = (*(name for name in fields if name in selected), *(("item_key",) if by_ref else ()))
    query = _query(collection_id, lookup, select, order, rows, last_change=last_change)
    known = None
    if typed_sql.compile_rows(query, ready, as_of=as_of).usable_index is None:
        known = _scan_count(session, lookup, scan_rows)
        if known is None:
            return Read(HEADER, title, TOO_LARGE)
    admitted = session.admit_query(query, as_of=as_of)
    ages = row_ages.for_page(session, collection_id, admitted.items)
    try:
        page = typed_rows.execute_rows(admitted, row_reserve_bytes=ages.reserve_bytes)
    except QueryError as error:
        if error.code == "QUERY_RESULT_TOO_LARGE":
            return Read(UNAVAILABLE, title, ROW_TOO_LARGE)
        raise
    shown_rows = [_row(collection_id, record, key_parts, shown, by_ref) for record in map(session.read_by_view, page.rows)]
    if lookup.source is not derived_rows.STORE:
        # The store keeps no write time for a derived collection's rows (`row_ages.for_page`), so the entry says
        # their ages are unknown; a row with no age carries no id, and no edit accepts a derived row anyway.
        served, ages = tuple(shown_rows), AGES_UNKNOWN
    else:
        served = _aged(session, lookup, shown_rows, page.row_ids, whole=whole)
        ages = held
    read = Read(READY, title, order=LAST_CHANGE if last_change else order, rows=served, fields_left=fields_left,
                engine=True, ages=ages, dates=record_currency.date_fields(fields), select=select,
                last_change=last_change, **_units(session.vault_root, fields, shown))
    return _totalled(session, lookup, read, has_more=page.has_more, known=known)


def _key_parts(session, lookup) -> tuple[str, ...] | None:
    """The fields that spell a row's key, none when its ref stands for the key, or None when neither may be shown.

    The key shows as text only while every part of it is a readable plain value; otherwise the ref stands for it,
    and only a hashed key makes a ref that spells nothing (an ordered one spells the key it replaces).
    """
    scheme = session.connection.execute(
        "SELECT item_key_scheme FROM collections WHERE collection_id=?", (lookup.collection_id,)).fetchone()
    scheme = scheme[0] if scheme is not None else None
    fields, natural, plan = lookup.manifest.schema.fields, lookup.manifest.schema.natural_key, lookup.plan
    by_ref = any(_is_link(fields[name]) or fields[name].type not in structured_collections.NON_LINK_SCALAR_TYPES
                 for name in natural) or plan.natural_key_withheld
    if plan.item_key_withheld or (by_ref and scheme != item_keys.HASHED_V1):
        return None
    return () if by_ref else tuple(natural)


def _matched_names(names: Sequence[row_names.Group], stops: frozenset[str], served: Counter[str],
                   row_count: int = 0) -> Matched:
    # A shorter key covers every spelling under a longer key that strips to it.
    if len(names) > 1:
        held = {(name.field, name.key) for name in names}
        names = [name for name in names if not any(
            (name.field, alias) in held for alias in row_names.keys(name.text, stops)[1:])]
    first = next((name for name in names if name.count > served[name.text]), names[0])
    counts = {}
    for name in names:
        counts[name.text] = max(counts.get(name.text, 0), name.count)
    total = max(row_count, *counts.values())
    if len({name.field for name in names}) == 1 and any(name.counted for name in names):
        total = sum(counts.values())
    return Matched(total, tuple(counts), (), True, title=first.text,
                   counts=tuple(counts.items()) if len(counts) > 1 else ())


def read_matching(session, collection_id: str, found: Sequence[record_words.Match],
                  words: Sequence[record_words.Word], *, rows: int, names: Sequence[row_names.Group] = (),
                  stops: frozenset[str] = frozenset()) -> Read | None:
    """The first ``rows`` of the rows that the turn's words found, best first, or None when none may be shown.

    The index that found them can be behind. A row is served only while its current released values still hold the
    words that it was found by. Its matching fields come first among its values.
    """
    lookup = session.admit_lookup(collection_id, visit_rows=False)
    manifest, plan = lookup.manifest, lookup.plan
    if manifest.semantic_profile != "records" or lookup.source is not derived_rows.STORE:
        return None
    key_parts = _key_parts(session, lookup) if lookup.uniform else None
    if key_parts is None:
        # The words did find rows here. Saying nothing would read as "no row holds them".
        return Read(HEADER, manifest.title, KEY_NOT_SHOWN if lookup.uniform else ROWS_NOT_READ)
    served: Counter[str] = Counter()
    if names:
        if not lookup.uniform or any(group.field not in plan.whole_fields for group in names):
            return None
        if not rows or all(group.counted for group in names):
            matched = _matched_names(names, stops, served)
            reason = "One row matches this name." if matched.rows == 1 else f"{matched.rows} rows match."
            return Read(HEADER, manifest.title, reason, matched=matched)
    shown, beyond = _shown(manifest, plan, key_parts)
    fields_left = 0
    # The two sides must read the same fields the same way, or a row would be found by a value that is not checked.
    named = {name: names_row for name, names_row in record_word_index.indexable_fields(manifest) if plan.admits_path(name)}
    best = found[:MATCHES_READ]
    session.charge_visits(len(best))
    held, row_ids, records, said = [], [], [], {}
    for match in best:
        row_id = match.row.row_id
        current = session.connection.execute(
            "SELECT item_key FROM items WHERE collection_id=? AND row_id=?", (collection_id, row_id)).fetchone()
        if current is None:
            continue
        record = session.lookup_values(collection_id, row_id, {*key_parts, *shown, *named})
        if names:
            current_names = [group for group in names if group.key in match.words
                             and group.holds(record.get(group.field), stops)]
            by_field = {group.field: () for group in current_names}
            if not by_field:
                continue
            titles = dict.fromkeys(group.text for group in current_names)
            said |= titles
            if len(held) < rows:
                served.update(titles.keys())
        else:
            by_field = _words_by_field(record, named, words)
            stems_of: dict[record_words.Word, set[str]] = {}
            for hits in by_field.values():
                for word, stems in hits:
                    stems_of.setdefault(word, set()).update(stems)
            if not set(match.words) <= {record_words.matched_text(word, stems) for word, stems in stems_of.items()}:
                continue
            said |= dict.fromkeys(match.words)
        records.append(record)
        row_ids.append(row_id)
        if len(held) < rows:
            matching = [name for name in by_field if name not in key_parts]
            fields = tuple(dict.fromkeys((*matching, *shown)))[:max(MAX_FIELDS, len(matching))]
            fields_left = max(fields_left, len(shown) + beyond - len(fields))
            held.append(_row(collection_id, record | {"item_key": typed_rows.decode_item_key(lookup.layout, current[0])},
                             key_parts, fields, not key_parts))
    if not held:
        return None
    ages = _ages_held(session, lookup)
    unread = len(found) - len(best)
    if names:
        checked = [group for group in names if group.counted or group.text in said or unread]
        matched = _matched_names(checked, stops, served, len(row_ids) + unread)
    else:
        ready = index_migrations.ready_plan(session.connection, collection_id)
        order = None if ready is None else _order_field(manifest, ready, readable=plan.whole_fields)
        matched = Matched(len(row_ids) + unread, tuple(said), order=order, **_filter_of(key_parts, records, more=unread > 0))
    fields = manifest.schema.fields
    return Read(READY, manifest.title, rows=_aged(session, lookup, held, row_ids[:len(held)], whole=ages is None),
                fields_left=fields_left, engine=True, ages=ages, dates=record_currency.date_fields(fields), matched=matched,
                **_units(session.vault_root, fields, shown))


def _words_by_field(record: dict[str, Any], named: dict[str, bool],
                    words: Sequence[record_words.Word]) -> dict[str, list[tuple[record_words.Word, tuple[str, ...]]]]:
    """By field, the words of the turn that its current text holds, each with its stems there."""
    out: dict[str, list[tuple[record_words.Word, tuple[str, ...]]]] = {}
    for name, names_row in named.items():
        text = record.get(name)
        value = record_words.value_of(text, names_row=names_row) if type(text) is str else None
        for word in words if value is not None else ():
            if stems := record_words.shared(value, word):
                out.setdefault(name, []).append((word, stems))
    return out


def _filter_of(key_parts: tuple[str, ...], records: Sequence[dict[str, Any]], *, more: bool) -> dict[str, Any]:
    """`Matched`'s filters that return these rows by their key, and what they return.

    The query engine searches text only in fields with a declared index, and a key names a row in every collection.
    Each part of the key that all these rows hold has its own filter, so a key of several parts can return more rows
    than were found, never fewer: a filter on a part that a row lacks would lose that row. ``more`` says that rows were
    left unread. The values bound the number of rows only while every part has its filter.
    """
    whole_key = len(key_parts)
    key_parts = tuple(part for part in key_parts if all(record.get(part) is not None for record in records))
    values: dict[str, dict[Any, None]] = {part: {} for part in key_parts}
    room, named = NAMES_CHARS, 0
    for record in records:
        new = [part for part in key_parts if record[part] not in values[part]]
        room -= sum(len(str(record[part])) for part in new)
        if room < 0:
            break
        for part in new:
            values[part][record[part]] = None
        named += 1
    if not key_parts or not named:
        return {"where": (), "whole": False}
    returned = math.prod(len(chosen) for chosen in values.values())
    return {"where": tuple({"column": part, "op": "in", "value": list(chosen)} for part, chosen in values.items()),
            "whole": not more and named == len(records), "wide": len(key_parts) < whole_key or returned > query_data.DEFAULT_LIMIT}


def with_matches(base: Read | None, matching: Read | None, *, rows: int) -> Read | None:
    """``base``, a collection's newest rows, with the rows that hold the turn's words put first.

    A collection whose newest rows could not be read serves its matching rows alone.
    """
    if base is None or matching is None or matching.state != READY:
        return base
    if base.state not in (READY, PARTIAL):
        return replace(matching, views=base.views)
    ids = {row.id or row.ref or row.key for row in matching.rows}
    newest = tuple(row for row in base.rows if (row.id or row.ref or row.key) not in ids)
    return replace(base, rows=(*matching.rows, *newest)[:rows], matched=matching.matched)


def _ages_held(session, lookup) -> str | None:
    """Why the block's rows carry no age for this caller, or None when they carry it: the caller reads every field
    whole, and no link can be held back from it.

    The block never shows a link, so a row cannot show that its links reached the caller (`row_ages.held_links`).
    """
    if not session.reads_every_field(lookup.collection_id):
        return AGES_WITHHELD
    if row_ages.held_links(session.vault_root, lookup.manifest.schema.fields) is not None:
        return AGES_LINK_HELD
    return None


def edits_whole(vault_root: Path) -> bool:
    """Whether a served row may carry its edit id for this caller: only the unrestricted owner, with RAW authority on a
    connection that no connector boundary limits (`egress.caller_restricted`).

    An id names the whole-row version an edit binds. Another reader's would move on an edit it cannot see, and a
    connector that limits the owner confines its writes to the scopes the host grants it, so a row it reads whole may
    still refuse its edit. Either gets no id and queries before it edits.
    """
    from .governance import egress
    from .governance.principal import effective_principal

    return not egress.caller_restricted(vault_root, principal=effective_principal())


def _aged(session, lookup, rows: list[Row], row_ids, *, whole: bool) -> tuple[Row, ...]:
    """``rows`` with, for a reader of whole rows, when each last changed, and for the unrestricted owner its edit id.

    One statement reads the ages; a caller who does not read whole rows gets neither, so it is not run for one.
    """
    if not whole:
        return tuple(rows)
    ages = row_ages.by_row_id(session.connection, row_ids)
    # Not `plan.owner`: the owner through a limiting connector reads whole rows but may not edit them (`edits_whole`).
    editable = edits_whole(session.vault_root)
    out = []
    for row, row_id in zip(rows, row_ids, strict=True):
        age = ages.get(row_id)
        if age is None:
            out.append(row)
            continue
        out.append(row._replace(id=page_ids.part_id(age.item_key, age.version) if editable else None,
                                changed=age.changed, basis=age.basis))
    return tuple(out)


def _is_link(spec) -> bool:
    return spec.type == "link" or spec.references is not None


def _units(vault_root: Path, fields, shown: tuple[str, ...]) -> dict[str, tuple[tuple[str, str], ...]]:
    """The `Read` members for the units the ``shown`` fields declare (`measurement_units.shown`).

    An entry names only the units of the values it serves, so a field a file read leaves out of every row, such as
    one withheld from the caller, is dropped there (`records_digest`).
    """
    found = measurement_units.shown(vault_root, {name: fields[name].unit for name in shown
                                                 if fields[name].unit is not None})
    return {member: tuple(found[member].items()) for member in ("units", "unresolved_units") if member in found}


def _shown(manifest, plan, key_parts: tuple[str, ...]) -> tuple[tuple[str, ...], int]:
    """The readable non-link scalar fields in schema order beyond the key, the first `MAX_FIELDS`, and how many were left out.

    ``plan`` is a store-held read's field plan, which withholds fields; a file collection passes None, and the query
    has already dropped from each row a field the caller may not read.
    """
    eligible = [name for name, spec in manifest.schema.fields.items()
                if spec.type in structured_collections.NON_LINK_SCALAR_TYPES and spec.references is None
                and name not in key_parts and (plan is None or plan.admits_path(name))]
    return tuple(eligible[:MAX_FIELDS]), max(0, len(eligible) - MAX_FIELDS)


def _order_field(manifest, ready, *, readable=None) -> str | None:
    """The date field the newest rows are ordered by, or None when the collection has none to order by.

    A store-held collection's engine orders only by a field its ready projection holds (an index key), so it passes
    ``ready``; a file collection passes None and may order by any date field. None sends a store collection to last write.
    """
    fields = manifest.schema.fields
    projected = None if ready is None else {scalar.field for scalar in ready.scalars}

    def dated(name: str | None) -> bool:
        spec = fields.get(name) if name is not None else None
        return (spec is not None and spec.type in _DATE_TYPES and spec.references is None
                and (readable is None or name in readable))

    def orderable(name: str | None) -> bool:
        return dated(name) and (projected is None or name in projected)

    subject = manifest.subject
    if subject is not None and orderable(subject.order):
        return subject.order
    for index in () if ready is None else ready.indexes:
        if index.keys and dated(index.keys[0].field):
            return index.keys[0].field
    only = [name for name in fields if dated(name)]
    return only[0] if len(only) == 1 and orderable(only[0]) else None


def order_request(order: str | None, *, last_change: bool):
    return ir.LAST_CHANGE_ORDER if last_change else [{"field": order, "direction": "desc"}]


def _query(collection_id: str, lookup, select: tuple[str, ...], order: str | None, limit: int, *, last_change: bool):
    """The version-1 query the block's call repeats: the newest rows by ``order``, the engine's own tie-break."""
    raw = {"version": 1, "select": list(select), "order_by": order_request(order, last_change=last_change),
           "page": {"limit": limit}}
    declaration = typed_rows.declaration(lookup.manifest, lookup.basis, item_key_withheld=lookup.plan.item_key_withheld)
    result = validation.normalize_query(raw, declarations={collection_id: declaration}, collection=collection_id)
    if result.findings:
        raise QueryError("QUERY_UNAVAILABLE", "the block's own query was refused")
    return result.query


def _scan_count(session, lookup, scan_rows: int) -> int | None:
    """The rows of the collection when it holds at most ``scan_rows``, counted from the index only; else None."""
    found = _counted(session, lookup, scan_rows + 1)
    return found if found <= scan_rows else None


def _counted(session, lookup, cap: int) -> int:
    """The rows of the collection, counting no further than ``cap``."""
    with closing(session.connection.execute(
            f"SELECT count(*) FROM (SELECT 1 FROM {lookup.source.items} WHERE collection_id=? LIMIT ?)",  # noqa: S608
            (lookup.collection_id, cap))) as cursor:
        found = cursor.fetchone()[0]
    session.charge_visits(found)
    return found


def _totalled(session, lookup, read: Read, *, has_more: bool, known: int | None = None) -> Read:
    """``read`` with its total: exact when the rows served are all there is or a bounded count was already made.

    Every row of a uniform collection is released alike, so a count of its rows is exact. A count the deadline cuts,
    or one that passes `COUNT_CAP`, leaves the rows served and the total unknown: a partial read, never a zero.
    """
    if known is not None or not has_more:
        return replace(read, total=known if known is not None else len(read.rows))
    if lookup.source is not derived_rows.STORE:
        return replace(read, state=PARTIAL)
    try:
        found = _counted(session, lookup, COUNT_CAP + 1)
    except QueryError as error:
        session.check()  # a spent session fails every later read; one that only failed here keeps its rows
        log.debug("records digest: the total of %s was not counted: %s", lookup.collection_id, error)
        return replace(read, state=PARTIAL)
    if found > COUNT_CAP:
        return replace(read, state=PARTIAL, more_than=COUNT_CAP)
    return replace(read, total=found)


def _row(collection_id: str, record: dict[str, Any], key_parts, shown, by_ref: bool) -> Row:
    """One served row from the values the read selected; a null value is left out, so absence reads as not recorded."""
    key = ref = None
    parts: tuple[tuple[str, Any], ...] = ()
    if by_ref:
        ref = structured_collections.record_ref(collection_id, record["item_key"])
    else:
        parts = tuple((name, record[name]) for name in key_parts if record.get(name) is not None)
        text = " · ".join(str(part) for _, part in parts)
        key = bounded_statement(text, KEY_CHARS) if text else None
    values = tuple((name, _value(record[name])) for name in shown if record.get(name) is not None)
    return Row(key, ref, None, values, key_values=parts)


def _value(value: Any) -> Any:
    """A value as served: a string cut link-safe, a number or boolean as it is, anything else as compact JSON."""
    if isinstance(value, bool) or isinstance(value, int | float):
        return value
    if isinstance(value, str):
        return bounded_statement(value, VALUE_CHARS)
    return bounded_statement(json.dumps(value, ensure_ascii=False, separators=(",", ":")), VALUE_CHARS)


def read_file(vault_root: Path, path: str, *, rows: int, scan_rows: int, seconds: float) -> Read | None:
    """The newest ``rows`` of a file collection by its date, or the reason none were read; None leaves it out.

    Admission and release come first, as the query makes them: a collection the caller may not read is left out,
    and the size check counts only the entries the caller may read, so neither the title nor "too large" can hint
    at what is withheld. The rows then come through the governed Records query under a wall-clock bound of
    ``seconds``, so a large directory of item files is never opened.
    """
    from . import record_governance

    title = ""
    try:
        with request_budget.bound_to(seconds) as budget, request_budget.checking_budget(budget):
            # The pass ends before the query: the query verifies its own release in a scope of its own.
            with record_governance.authorization_pass(vault_root):
                manifest = record_governance.released_collection(vault_root, path)
                if manifest is None or manifest.semantic_profile != "records":
                    return None
                title = manifest.title
                order = _order_field(manifest, None)
                if order is None:
                    return Read(HEADER, title, NO_ORDER)
                if _released_entries_exceed(vault_root, manifest, scan_rows,
                                            lambda relative: record_governance.path_released(vault_root, relative)):
                    return Read(HEADER, title, TOO_LARGE)
            result = record_governance.query_collection(
                vault_root, manifest, semantic_profile="records", sort_by=order, descending=True, limit=rows,
                # No vault-wide link index is built to serve an optional block (see the query's own docstring).
                late_link_projection=True)
    except request_budget.ReadBudgetExhausted:
        return Read(UNAVAILABLE, title, TIMED_OUT) if title else None
    except structured_collections.CollectionError as error:
        return None if error.code == "COLLECTION_NOT_FOUND" or not title else Read(UNAVAILABLE, title, UNREADABLE)
    except Exception:  # noqa: BLE001 - an optional block's read failure is its entry's state, never the request's
        log.debug("records digest: %s could not be read", path, exc_info=True)
        return Read(UNAVAILABLE, title, UNREADABLE) if title else None
    natural = manifest.schema.natural_key
    key_parts = () if any(_is_link(manifest.schema.fields[name]) for name in natural) else tuple(natural)
    shown, fields_left = _shown(manifest, None, key_parts)
    # A file row's version hashes its stored bytes (`edits_whole`). A dataset row has none, so `row_id` gives it no id.
    editable = edits_whole(vault_root)
    served = []
    for record in result.rows:
        # A part the caller may not read is absent from the row, so the key is shown only when every part is there.
        parts = key_parts if all(record.get(name) is not None for name in key_parts) else ()
        served.append(_row(manifest.collection_id, record, parts, shown, False)._replace(
            id=collection_refs.row_id("records", record) if editable else None))
    return Read(READY, title, order=order, rows=tuple(served), total=int(result.total_matched),
                fields_left=fields_left, ages=AGES_UNKNOWN,
                dates=record_currency.date_fields(manifest.schema.fields), select=(*key_parts, *shown),
                **_units(vault_root, manifest.schema.fields, shown))


def _released_entries_exceed(vault_root: Path, manifest, scan_rows: int, may_read) -> bool:
    """Whether a directory of item files holds more than ``scan_rows`` entries the caller may read.

    A withheld entry is never counted, so the answer is the one the caller's own query gives; the request's wall-clock
    bound stops the walk. A single file is bounded by the same clock.
    """
    if manifest.storage.strategy != "markdown-items":
        return False
    source = manifest.storage.source.rstrip("/")
    directory = Path(vault_root) / source
    try:
        if not directory.is_dir():
            return False
        released = 0
        with os.scandir(directory) as entries:
            for entry in entries:
                request_budget.checkpoint()
                if may_read(f"{source}/{entry.name}"):
                    released += 1
                    if released > scan_rows:
                        return True
        return False
    except OSError:
        return False
