"""The span index of one field of a Records collection: built on demand, kept current by each write.

A large timeline query asks for a field's index (`request`). The serving store thread seeds its state row
(`seed`) and builds it in batches of rows (`backfill`); until then the query is refused as warming. Each
transaction then replaces the spans of the rows it touched (`maintain`). Every entry comes from
`timeline.fold`, the function the direct path and the writes use, so the index holds what the versions say.
A store copy holds no state row, so its indexes warm again rather than trust copied entries.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from ..query_engine import scalars
from . import timeline, typed_storage

#: The format of `value_key`; a change makes every index rebuild.
KEY_FORMAT = 2
#: The tag of a stored value that does not fit the field's declared type.
UNKEYED_TAG = 255
#: The most values a read seeks one by one in the primary key. Past it, one scan of the window costs less than a
#: seek per value, so the read scans instead, and a field of more values lists them from that scan.
SEEK_LIMIT = 256
#: How many requests the in-memory set holds; a full set takes no new one until the next seed drains it.
_REQUEST_LIMIT = 64
#: The most timeline indexes a collection keeps for any reader who may see the field. Past it, only the owner
#: (`timeline_query._owner`) starts another: each index is kept current by every write to the collection.
FIELD_LIMIT = 4
#: Each store's pending (collection_id, field) requests, and whether the owner asked past the limit.
_requests: dict[str, dict[tuple[str, str], bool]] = {}
_requests_guard = threading.Lock()


def keyed(value: Any, kind: str) -> tuple[int, str]:
    """A span value's (tag, key): its scalar tag under the field's declared type, or UNKEYED_TAG when it does not
    fit, and its canonical JSON. `value` reads the key back exactly, so a value predicate decides the stored value
    itself, with its spelling, as a filter does."""
    if value is timeline.MISSING:
        return scalars.MISSING_TAG, ""
    try:
        tag = scalars.scalar_key(value, kind)[0]
    except scalars.ScalarValueError:
        tag = UNKEYED_TAG
    return tag, typed_storage.canonical_json(value)


def value(tag: int, key: str) -> Any:
    """The span value that `keyed` gave this (tag, key)."""
    return timeline.MISSING if tag == scalars.MISSING_TAG else json.loads(key)


def encoding_hash(kind: str) -> str:
    """What the index entries of a field of this type depend on: the type and the key format."""
    return hashlib.sha256(json.dumps({"type": kind, "key_format": KEY_FORMAT}, sort_keys=True).encode()).hexdigest()


def indexable(manifest, field: str) -> str | None:
    """The declared scalar type of a top-level field, or None when the field has no index."""
    spec = manifest.schema.fields.get(field)
    return spec.type if spec is not None and spec.type in scalars.SCALAR_TYPES else None


def _store(store_path) -> str:
    return str(Path(store_path).resolve())


def request(store_path, collection_id: str, field: str, *, past_limit: bool = False) -> None:
    """Ask the serving store thread to build this field's index; `past_limit` lets it pass `FIELD_LIMIT`."""
    with _requests_guard:
        pending = _requests.setdefault(_store(store_path), {})
        if (collection_id, field) in pending or len(pending) < _REQUEST_LIMIT:
            pending[(collection_id, field)] = pending.get((collection_id, field), False) or past_limit


def requested(store_path) -> bool:
    with _requests_guard:
        return bool(_requests.get(_store(store_path)))


def take(store_path) -> list[tuple[str, str, bool]]:
    """The pending (collection_id, field, past_limit) requests of a store, which the caller seeds in its
    transaction."""
    with _requests_guard:
        return sorted((*key, past) for key, past in _requests.pop(_store(store_path), {}).items())


def state(conn, collection_id: str, field: str) -> tuple[int, str, int, bool] | None:
    """(field_key, encoding_hash, built_through, ready) of a field's index, or None when it has none."""
    found = conn.execute("SELECT field_key,encoding_hash,built_through,ready FROM field_span_state "
                         "WHERE collection_id=? AND field_path=?", (collection_id, field)).fetchone()
    return None if found is None else (found[0], found[1], found[2], bool(found[3]))


def held(conn, collection_id: str) -> int:
    """How many timeline indexes the collection keeps, built or building."""
    return conn.execute("SELECT count(*) FROM field_span_state WHERE collection_id=?", (collection_id,)).fetchone()[0]


def ready(conn, manifest, field: str) -> int | None:
    """The field_key of a field's index that answers queries now, else None."""
    found = state(conn, manifest.collection_id, field)
    kind = indexable(manifest, field)
    if found is None or kind is None or not found[3] or found[1] != encoding_hash(kind):
        return None
    return found[0]


def progress(conn, collection_id: str, field: str) -> dict[str, int]:
    """How far a field's build has come, as a share of the collection's current rows.

    A share and not counts: the caller may not read every row, and a count would tell it how many exist.
    """
    found = state(conn, collection_id, field)
    total = conn.execute("SELECT count(*) FROM items WHERE collection_id=?", (collection_id,)).fetchone()[0]
    built = 0 if found is None else conn.execute(
        "SELECT count(*) FROM items WHERE collection_id=? AND row_id<=?", (collection_id, found[2])).fetchone()[0]
    return {"percent_built": 100 if not total else min(99, built * 100 // total)}


def seed(conn, manifest, field: str, *, past_limit: bool = False) -> None:
    """Give a requested field a warming state row, or reset one whose encoding is out of date.

    A field that is no longer a declared scalar gets none, and neither does a field asked for within the limit
    once the collection keeps `FIELD_LIMIT` indexes: two readers that each found room may not both take it. An
    out-of-date index is one that an earlier key format built; a query cannot use it, and without this reset only
    a write to the collection would rebuild it.
    """
    kind = indexable(manifest, field)
    if kind is None:
        return
    found = state(conn, manifest.collection_id, field)
    if found is None:
        if not past_limit and held(conn, manifest.collection_id) >= FIELD_LIMIT:
            return
        conn.execute("INSERT INTO field_span_state(collection_id,field_path,encoding_hash,built_through,ready) "
                     "VALUES(?,?,?,0,0)", (manifest.collection_id, field, encoding_hash(kind)))
    elif found[1] != encoding_hash(kind):
        _reset(conn, found[0], kind)


def folded(conn, field: str, kind: str, row_ids: Iterable[int]) -> Iterator[tuple[int, timeline.Span, int, str]]:
    """(row_id, span, tag, key) of each span of `field` in the current rows among `row_ids`, by row id.

    The direct query path and the index both take their spans from here, from one set-based read of the
    rows' versions, so the two cannot disagree on a span or on how its value compares.
    """
    for _, row_id, span, tag, key in _folded(conn, {field: kind}, row_ids):
        yield row_id, span, tag, key


def _folded(conn, kinds: Mapping[str, str], row_ids: Iterable[int]) -> Iterator[tuple[str, int, timeline.Span, int, str]]:
    """(field, row_id, span, tag, key) of each span of each field in `kinds`, from one read of the rows' versions."""
    current = [row_id for (row_id,) in conn.execute(
        "SELECT row_id FROM items WHERE row_id IN (SELECT value FROM json_each(?)) ORDER BY row_id",
        (json.dumps(sorted(row_ids)),))]
    found = timeline.histories(conn, current)
    for row_id in current:
        versions, facts = found[row_id]
        live = timeline.fold(versions, facts, fields=tuple(kinds)).live
        for field, kind in kinds.items():
            for span in timeline.spans(live[field]):
                yield (field, row_id, span, *keyed(span.value, kind))


_INSERT = ("INSERT INTO field_spans(field_key,value_tag,value_key,start_at,start_seq,end_at,row_id,prior_tag,prior_key,"
           "prior_start_at) VALUES(?,?,?,?,?,?,?,?,?,?)")


def _entry(field_key: int, kind: str, row_id: int, span: timeline.Span, tag: int, key: str,
           prior_start: int | None) -> tuple:
    """One span's index entry, with the value and start (`prior_start`) of the span before it for a link field.

    Only a link can read as absent for want of access, so only a link field's merged reads use the prior span, and
    every other field leaves those columns NULL rather than carry them in the table and the by-start index.
    """
    prior = (None, None, None) if span.first or kind != "link" else (*keyed(span.previous, kind), prior_start)
    return (field_key, tag, key, span.start.order[0], span.start.order[1],
            None if span.end is None else span.end.order[0], row_id, *prior)


def _prior_starts(spans: Iterable[tuple]) -> Iterator[tuple]:
    """Each (..., row_id, span, tag, key) with the start of the span before it in the same row and field."""
    last: dict[tuple, int] = {}
    for item in spans:
        *head, row_id, span, tag, key = item
        at = (*head, row_id)
        yield (*item, None if span.first else last[at])
        last[at] = span.start.order[0]


def _entries(conn, field_key: int, field: str, kind: str, row_ids: Iterable[int]) -> list[tuple]:
    """The index entries of the current rows among `row_ids`."""
    return [_entry(field_key, kind, row_id, span, tag, key, prior_start)
            for row_id, span, tag, key, prior_start in _prior_starts(folded(conn, field, kind, row_ids))]


def _replace(conn, field_key: int, field: str, kind: str, row_ids: list[int]) -> None:
    """Replace the entries of `row_ids` through the writer's accounted `conn`; reads take its raw connection."""
    conn.execute("DELETE FROM field_spans WHERE field_key=? AND row_id IN (SELECT value FROM json_each(?))",
                 (field_key, json.dumps(row_ids)))
    entries = _entries(conn.connection, field_key, field, kind, row_ids)
    if entries:
        conn.executemany(_INSERT, entries)


def _drop(conn, field_key: int) -> None:
    conn.execute("DELETE FROM field_spans WHERE field_key=?", (field_key,))
    conn.execute("DELETE FROM field_span_state WHERE field_key=?", (field_key,))


def _reset(conn, field_key: int, kind: str) -> None:
    conn.execute("DELETE FROM field_spans WHERE field_key=?", (field_key,))
    conn.execute("UPDATE field_span_state SET encoding_hash=?,built_through=0,ready=0 WHERE field_key=?",
                 (encoding_hash(kind), field_key))


def _reconciled(conn, manifest) -> list[tuple[int, str, str, int, bool]]:
    """The collection's indexes after the manifest: a removed field's is dropped, a retyped field's is reset."""
    kept = []
    for field_key, field, stored, built_through, is_ready in conn.execute(
            "SELECT field_key,field_path,encoding_hash,built_through,ready FROM field_span_state "
            "WHERE collection_id=? ORDER BY field_key", (manifest.collection_id,)).fetchall():
        kind = indexable(manifest, field)
        if kind is None:
            _drop(conn, field_key)
            continue
        if stored != encoding_hash(kind):
            _reset(conn, field_key, kind)
            built_through, is_ready = 0, False
        kept.append((field_key, field, kind, built_through, bool(is_ready)))
    return kept


def maintain(conn, manifest, txn_id: int) -> None:
    """Keep each index of the collection current after transaction `txn_id`.

    The rows the transaction touched are the rows of its audit effects. One read of their versions gives
    each row's spans of every indexed field, and only a field whose spans differ from its entries is
    rewritten: a write replaces them, a retraction removes them and a re-admission rebuilds them. A warming
    index takes only the rows its build has passed. Reads take the raw connection of the accounted `conn`.
    """
    refresh(conn, manifest, lambda: [row_id for (row_id,) in conn.execute(
        "SELECT DISTINCT row_id FROM audit_effects WHERE txn_id=? AND row_id IS NOT NULL", (txn_id,))])


def refresh(conn, manifest, rows_touched: Callable[[], Iterable[int]]) -> None:
    """`maintain` for the rows that `rows_touched` names; it is asked only where the collection keeps an index."""
    indexes = _reconciled(conn, manifest)
    if not indexes:
        return
    touched = list(rows_touched())
    kept = {(field_key, row_id) for field_key, _, _, built_through, is_ready in indexes
            for row_id in touched if is_ready or row_id <= built_through}
    if not kept:
        return
    rows = sorted({row_id for _, row_id in kept})
    keys = {field: field_key for field_key, field, *_ in indexes}
    kinds = {field: kind for _, field, kind, *_ in indexes}
    fresh: dict[tuple[int, int], list[tuple]] = {}
    for field, row_id, span, tag, key, prior_start in _prior_starts(_folded(conn.connection, kinds, rows)):
        fresh.setdefault((keys[field], row_id), []).append(
            _entry(keys[field], kinds[field], row_id, span, tag, key, prior_start))
    held: dict[tuple[int, int], list[tuple]] = {}
    for entry in conn.connection.execute(
            "SELECT field_key,value_tag,value_key,start_at,start_seq,end_at,row_id,prior_tag,prior_key,prior_start_at "
            "FROM field_spans "
            "WHERE row_id IN (SELECT value FROM json_each(?))", (json.dumps(rows),)):
        held.setdefault((entry[0], entry[6]), []).append(tuple(entry))
    # An entry is unique by its key, so a field's entries of a row compare as sets.
    changed = sorted(pair for pair in kept if set(fresh.get(pair, ())) != set(held.get(pair, ())))
    if not changed:
        return
    conn.executemany("DELETE FROM field_spans WHERE field_key=? AND row_id=?", changed)
    entries = [entry for pair in changed for entry in fresh.get(pair, ())]
    if entries:
        conn.executemany(_INSERT, entries)


def backfill(conn, manifest, *, limit: int) -> bool:
    """Build one warming index of the collection by up to `limit` rows past `built_through`.

    Returns True when this batch reached the last row and the index is ready.
    """
    pending = [index for index in _reconciled(conn, manifest) if not index[4]]
    if not pending:
        return False
    field_key, field, kind, built_through, _ = min(pending, key=lambda index: index[3])
    rows = [row_id for (row_id,) in conn.execute(
        "SELECT row_id FROM items WHERE collection_id=? AND row_id>? ORDER BY row_id LIMIT ?",
        (manifest.collection_id, built_through, limit + 1))]
    batch, more = rows[:limit], len(rows) > limit
    if batch:
        _replace(conn, field_key, field, kind, batch)
    conn.execute("UPDATE field_span_state SET built_through=?,ready=? WHERE field_key=?",
                 (batch[-1] if batch else built_through, 0 if more else 1, field_key))
    return not more


def due(conn, collection_id: str) -> bool:
    return conn.execute("SELECT 1 FROM field_span_state WHERE collection_id=? AND ready=0 LIMIT 1",
                        (collection_id,)).fetchone() is not None


def listing(conn, collection_id: str, readable: Mapping[str, Any]) -> list[dict[str, str]]:
    """Each index of the collection on a field in `readable`, with its state, for `inspect`."""
    return [{"field": field, "state": "ready" if is_ready else "building"}
            for field, is_ready in conn.execute(
                "SELECT field_path,ready FROM field_span_state WHERE collection_id=? ORDER BY field_path",
                (collection_id,)) if field in readable]


def _window(field_key: int, *, lo: int | None, hi: int | None, changes: bool, rows: list[int] | None,
            by_row: bool = False, touching: bool = False) -> tuple[str, list[str], list]:
    """The entries a read of a window takes, and the SQL conditions on them, as `timeline_query.Request.holds`
    decides a span.

    A span answers when it starts before the window's end and, unless only changes are asked, overlaps the
    window or starts in it. `rows` restricts the entries to some rows; None takes every current row. With
    `by_row`, the read seeks each of those rows in the by-row index, so it costs those rows' entries; SQLite
    would otherwise scan the field's window in the by-start index, whatever the number of rows.
    """
    entries, where, parameters = "field_spans", ["field_key=?"], [field_key]
    if changes:
        if lo is not None:
            where.append("start_at>=?")
            parameters.append(lo)
    elif lo is not None:
        # `touching` also takes a span that ends at the window's start, the span before one that starts there.
        where.append(f"(end_at IS NULL OR end_at{'>=' if touching else '>'}? OR start_at>=?)")
        parameters += [lo, lo]
    if hi is not None:
        where.append("start_at<?")
        parameters.append(hi)
    if rows is not None and by_row:
        entries = "(SELECT value AS picked FROM json_each(?)) CROSS JOIN field_spans INDEXED BY field_spans_by_row"
        where.append("row_id=picked")
        parameters = [json.dumps(rows), *parameters]
    elif rows is not None:
        where.append("row_id IN (SELECT value FROM json_each(?))")
        parameters.append(json.dumps(rows))
    return entries, where, parameters


#: Each distinct (tag, key) of a field, one primary-key seek after another, up to a count. Each step seeks the
#: next key within the tag, else the first key of the next tag: SQLite reads a row-value `>` on the key as a range
#: on the tag alone, and a field's values share a tag, so that form scanned the field once per value.
_NEXT_KEY = "(SELECT min(value_key) FROM field_spans WHERE field_key=?1 AND value_tag=seen.tag AND value_key>seen.key)"
_NEXT_TAG = "(SELECT min(value_tag) FROM field_spans WHERE field_key=?1 AND value_tag>seen.tag)"
_DISTINCT = (
    "WITH RECURSIVE seen(tag,key) AS ("
    "SELECT * FROM (SELECT value_tag,value_key FROM field_spans WHERE field_key=?1 "
    "ORDER BY value_tag,value_key LIMIT 1) UNION ALL "
    f"SELECT CASE WHEN {_NEXT_KEY} IS NOT NULL THEN seen.tag ELSE {_NEXT_TAG} END,"
    f"coalesce({_NEXT_KEY},(SELECT min(value_key) FROM field_spans WHERE field_key=?1 AND value_tag={_NEXT_TAG})) "
    "FROM seen WHERE seen.tag IS NOT NULL LIMIT ?2) "
    "SELECT tag,key FROM seen WHERE tag IS NOT NULL")


def values(conn, field_key: int, *, lo: int | None, hi: int | None, changes: bool, rows: list[int] | None,
           by_row: bool = False, touching: bool = False) -> list[tuple[int, str]]:
    """Each distinct (tag, key) that a read of the window may meet, in one statement.

    A read `by_row` lists those its rows hold. Otherwise a field of up to SEEK_LIMIT values lists them from the
    primary key, one seek each, whatever the window, and a field of more lists those that an entry in the window
    holds, from one scan of the window; `touching` also lists a span that ends at the window's start.
    """
    if not by_row:
        found = conn.execute(_DISTINCT, (field_key, SEEK_LIMIT + 1)).fetchall()
        if len(found) <= SEEK_LIMIT:
            return found
    entries, where, parameters = _window(field_key, lo=lo, hi=hi, changes=changes, rows=rows, by_row=by_row,
                                         touching=touching)
    return conn.execute(f"SELECT DISTINCT value_tag,value_key FROM {entries} WHERE {' AND '.join(where)}",  # noqa: S608
                        parameters).fetchall()


def _reads_absent(tag: str, key: str) -> str:
    """The SQL test that a (tag, key) reads as absent to the caller: no value, or a link among `hid`."""
    return (f"({tag}={scalars.MISSING_TAG} OR ({tag}={scalars.LINK_TAG} AND {key} IN (SELECT key FROM hid)))")


def page(conn, field_key: int, *, lo: int | None, hi: int | None, changes: bool, rows: list[int] | None,
         by_row: bool = False, held: list[tuple[int, str]] | None = None,
         hidden: list[str] | None = None, descending: bool, offset: int, limit: int) -> tuple[int, list[tuple[int, int, int, int | None, int, str]]]:
    """How many entries answer, and the (start_at, start_seq, row_id, end_at, tag, key) of one page of them.

    `held` lists the (tag, key) pairs that answer, or is None when every value does. Unless the read goes
    `by_row`, it seeks up to SEEK_LIMIT of them in the primary key, so it touches only the entries that held one
    of them before the window ends (design D7); it looks more up as it scans the window once. The count and the
    page are one statement each, so a read touches the entries in the window and returns only the page.

    `hidden` lists the link keys the caller reads as absent, or is None when the caller's hidden links do not
    merge. An entry that holds one, or none, right after an entry that also does, continues that entry's run
    (`timeline_query._runs`) and drops out as `Request.absorbs` says. A merging caller's window read sorts as
    `timeline_query.order` does.
    """
    if held is not None and not held:
        return 0, []
    entries, where, parameters = _window(field_key, lo=lo, hi=hi, changes=changes, rows=rows, by_row=by_row)
    if held is not None and len(held) == 1:
        # Equality on both columns reads the primary key in start order, so a page stops at its limit.
        where += ["value_tag=?", "value_key=?"]
        parameters += list(held[0])
    elif held is not None and len(held) <= SEEK_LIMIT and not by_row:
        # SQLite answers a row-value IN list from the by-start index, which reads every span in the window;
        # a join driven by the list seeks the primary key once per value instead.
        entries = ("(SELECT json_extract(value,'$[0]') AS tag,json_extract(value,'$[1]') AS key FROM json_each(?)) "
                   "AS held CROSS JOIN field_spans")
        where += ["value_tag=held.tag", "value_key=held.key"]
        parameters = [json.dumps(held), *parameters]
    elif held is not None:
        where.append("(value_tag,value_key) IN "
                     "(SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?))")
        parameters.append(json.dumps(held))
    prefix, continues, head = "", "", []
    if hidden:
        # The hidden keys are read once into a table that each check probes by key, not parsed per entry. Each
        # entry carries the value and start of its prior span, and the by-start index covers them, so every
        # check is decided in place.
        prefix, head = "WITH hid(key) AS MATERIALIZED (SELECT value FROM json_each(?)) ", [json.dumps(hidden)]
        continues = (f"{_reads_absent('value_tag', 'value_key')} AND prior_tag IS NOT NULL "
                     f"AND {_reads_absent('prior_tag', 'prior_key')}")
        # The prior span answers a window it overlaps or starts in, as `Request.holds` decides; a change read
        # never answers with a continuing entry.
        answers = "" if changes or lo is None else " AND (start_at>? OR prior_start_at>=?)"
        where.append(f"NOT ({continues}{answers})")
        parameters += [] if changes or lo is None else [lo, lo]
        if lo is not None and not changes:
            # A continuing entry that stays answers for its run, which must itself answer. One at the window's
            # start whose run ends there, because a visible value follows at the same instant, does not; one
            # seek of the by-row index, which covers the values, finds that value for this rare entry.
            later = ("SELECT 1 FROM field_spans AS n INDEXED BY field_spans_by_row WHERE n.row_id=field_spans.row_id "
                     "AND n.field_key=field_spans.field_key AND n.start_at=field_spans.start_at "
                     "AND n.start_seq>field_spans.start_seq "
                     f"AND NOT {_reads_absent('n.value_tag', 'n.value_key')}")
            where.append(f"NOT (start_at=? AND {continues} AND EXISTS ({later}))")
            parameters.append(lo)
    condition = " AND ".join(where)
    direction = " DESC" if descending else ""
    columns = "start_at,start_seq,row_id,end_at,value_tag,value_key"
    if hidden is None or lo is None or changes:
        total = conn.execute(f"{prefix}SELECT count(*) FROM {entries} WHERE {condition}",  # noqa: S608
                             [*head, *parameters]).fetchone()[0]
        found = conn.execute(
            f"{prefix}SELECT {columns} FROM {entries} WHERE {condition} "  # noqa: S608 - fixed text
            f"ORDER BY start_at{direction},start_seq{direction},row_id{direction} LIMIT ? OFFSET ?",
            [*head, *parameters, limit, offset]).fetchall()
        return total, found
    # For a caller whose hidden links merge, a span that began before the window sorts at the window's start, by
    # row, so a merged span's place says nothing of a hidden change inside it (`Request.order`); a continuing
    # entry that answers stands for a run that began before the window. The two groups page apart, the first
    # by row and the second by start, so a page sorts at most the spans that began before the window. The
    # planner picks the first group's index: the by-row index covers neither its window nor its prior values.
    began = f"(start_at<? OR (start_at=? AND {continues}))" if continues else "(start_at<?)"
    marks = [lo, lo] if continues else [lo]
    total, before = conn.execute(
        f"{prefix}SELECT count(*),coalesce(sum({began}),0) FROM {entries} WHERE {condition}",  # noqa: S608
        [*head, *marks, *parameters]).fetchone()
    groups = [(began, ("row_id",), before), (f"NOT {began}", ("start_at", "start_seq", "row_id"), total - before)]
    found: list = []
    skip = offset
    for clause, order, size in reversed(groups) if descending else groups:
        if len(found) >= limit:
            break
        if skip >= size:
            skip -= size
            continue
        ordered = ",".join(f"{column}{direction}" for column in order)
        found += conn.execute(
            f"{prefix}SELECT {columns} FROM {entries} WHERE {condition} AND {clause} "  # noqa: S608 - fixed text
            f"ORDER BY {ordered} LIMIT ? OFFSET ?", [*head, *parameters, *marks, limit - len(found), skip]).fetchall()
        skip = 0
    return total, found
