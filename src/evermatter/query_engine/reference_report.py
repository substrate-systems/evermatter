"""Reference resolution reports for writes, imports and inspection.

A write commits whether or not its references resolve — resolution happens at
read time. These helpers count what did not resolve under the writer's or
inspector's own view so the result can say so plainly, and they never fail the
underlying operation: a session-level refusal becomes an ``incomplete`` report
and a declaration the caller cannot check reads ``unavailable``, never
"unresolved".
"""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from functools import partial

from .. import context_refs
from ..collection_store import connection, reference_index, typed_storage
from ..structured_collections import (
    ReferenceValue,
    _profile_item_ref,
    declared_links,
    declared_references,
    indexed_fields,
    reference_sort_key,
    reference_text,
)
from . import reductions, reference_resolution, runtime
from .errors import QueryError
from .reference_resolution import rest_calls, unresolved_values

_WARN_VALUES = 5
_EXAMPLE_VALUES = 5
_UNAVAILABLE = {"COLLECTION_NOT_FOUND", "QUERY_FIELD_UNAVAILABLE", "QUERY_UNAVAILABLE"}


def _check(session, collection_id, rows) -> dict | None:
    """Resolve every declaration the caller can check and count unresolved (reference, value) pairs."""
    manifest = session.admit_lookup(collection_id).manifest
    declarations = declared_references(manifest.schema)
    pairs: Counter = Counter()
    unavailable, chains = [], []
    for declaration in declarations:
        try:
            bound = reference_resolution.bind(session, collection_id, declaration.dotted)
        except QueryError as error:
            if error.code in _UNAVAILABLE:
                unavailable.append(declaration.dotted)
                continue
            raise
        chains.append((declaration.dotted, (bound,)))
        resolved = bound.resolve([value for row in rows for value in declaration.values(row)])
        for row in rows:
            pairs.update((declaration.dotted, value) for value in declaration.values(row)
                         if resolved.get(value) is None)
    if not pairs and not unavailable:
        return None
    report = {}
    if pairs:
        report["unresolved_values"] = unresolved_values(pairs, partial(rest_calls, manifest, chains))
    if unavailable:
        report["unavailable"] = unavailable
    return report


def check_values(root, store_path, collection_id, rows) -> dict | None:
    """The reference report of one committed write: unresolved values and unavailable declarations."""
    try:
        with runtime.read_session(root, store_path) as session:
            return _check(session, collection_id, rows)
    except QueryError as error:
        return {"incomplete": error.code}


def _session(root, store_path, handle, collection_id, *, limits=None):
    """The report's query session: at the commit that ``handle`` pinned when the report runs inside a read (design D6).

    A commit on the collection, or on one it resolves a reference into, moves the report. A commit elsewhere does not.
    """
    if handle is None:
        return runtime.read_session(root, store_path, limits=limits)
    return connection.session_at_pin(handle, root, collections=(collection_id,), limits=limits)


def check_collection(root, store_path, collection_id, *, handle=None) -> list:
    """Resolution counts for every declaration of a collection, under the caller's view.

    A session-level refusal (busy readers, the deadline, the visit bound) reads as one ``incomplete``
    entry, so the inspect or import status that asked still answers.
    """
    try:
        with _session(root, store_path, handle, collection_id) as session:
            return list(_check_collection(session, collection_id))
    except QueryError as error:
        return [{"incomplete": error.code}]


def _check_collection(session, collection_id):
    """Yield the ordinary inspection result for each reference declaration."""
    manifest = session.admit_lookup(collection_id).manifest
    for declaration in declared_references(manifest.schema):
        try:
            bound = reference_resolution.bind(session, collection_id, declaration.dotted)
        except QueryError as error:
            if error.code not in _UNAVAILABLE:
                raise
            yield {"reference": declaration.dotted, "state": "unavailable"}
            continue
        yield _check_reference(session, manifest, declaration, bound)


def _check_reference(session, manifest, declaration, bound, *, sample_rows=0):
    """Read one declared reference, with optional row examples for the audit."""
    args = session, manifest.collection_id, declaration.sources, declaration.values
    # Rows holding the same values collapse, so the first scan keeps only distinct value sets.
    held: Counter = Counter()
    state_bytes = 0
    for _, _, values in _field_rows(*args):
        if values:
            if sample_rows and values not in held:
                state_bytes += sum(
                    64 + len(reference_text(value).encode("utf-8"))
                    + (sum(len(key.encode("utf-8")) + len((part or "").encode("utf-8"))
                           for key, part in value.parts) if isinstance(value, ReferenceValue) else 0)
                    for value in values
                )
                if state_bytes > session.limits.max_state_bytes:
                    raise QueryError("QUERY_COST_LIMIT")
            held[values] += 1
    distinct = {value for values in held for value in values}
    resolved = bound.resolve(sorted(distinct, key=reference_sort_key))
    pairs: Counter = Counter()
    unresolved_rows = 0
    for values, rows in held.items():
        failed = [value for value in values if resolved[value] is None]
        if not sample_rows:
            pairs.update({(declaration.dotted, value): rows for value in failed})
        unresolved_rows += rows if failed else 0
    with_values = sum(held.values())
    entry = {"reference": declaration.dotted, "collection": bound.collection_id,
             "state": "available", "rows_with_values": with_values,
             "resolved_rows": with_values - unresolved_rows, "unresolved_rows": unresolved_rows}
    if sample_rows:
        failed_values = {value for value in resolved if resolved[value] is None}
        entry["row_ids"], entry["rows"] = _failing_rows(
            manifest, _field_rows(*args, with_row_id=True) if failed_values else (),
            lambda values: [value for value in values if value in failed_values], sample_rows,
        )
    else:
        entry.update(distinct_values=len(distinct), unresolved_values=unresolved_values(
            pairs, partial(rest_calls, manifest, [(declaration.dotted, (bound,))])))
    session.check()
    return entry


def _field_rows(session, collection_id, fields, extract, *, with_row_id=False):
    """Stream one admitted field, optionally carrying the stable key as well as the internal row id."""
    admitted = session.admit(collection_id)
    sql, decode = reductions._scan_sql(
        session, collection_id, admitted.layout, admitted.membership_sql, fields, with_row_id=with_row_id)
    with closing(session.connection.execute(sql, (collection_id,))) as cursor:
        for visited, raw in enumerate(cursor, 1):
            if not visited % reductions._CHECK_EVERY:
                session.check()
            try:
                decoded = decode(raw)
                if with_row_id:
                    row_id, decoded = decoded
                    yield row_id, raw[1], extract(decoded)
                else:
                    yield None, None, extract(decoded)
            except (typed_storage.TypedStorageError, ValueError, TypeError) as error:
                raise QueryError("QUERY_UNAVAILABLE") from error
    session.check()


def _failing_rows(manifest, rows, failed, limit):
    """Count each failing row once and retain only the first `limit` openable examples."""
    row_ids, examples = set(), []
    for row_id, key, values in rows:
        if bad := failed(values):
            row_ids.add(row_id)
            if len(examples) < limit:
                ref = _profile_item_ref(manifest.semantic_profile, manifest.collection_id, key)
                distinct = list(dict.fromkeys(bad))
                example = {"row": context_refs.emitted(ref), "values": [
                    dict(value.parts) if isinstance(value, ReferenceValue) else value
                    for value in distinct[:_EXAMPLE_VALUES]
                ]}
                if len(distinct) > _EXAMPLE_VALUES:
                    example["values_omitted"] = len(distinct) - _EXAMPLE_VALUES
                examples.append(example)
    return row_ids, examples


def check_links(root, store_path, collection_id, *, handle=None) -> list:
    """Per link field: the values the citation index holds and the values it does not, under the caller's view.

    A title or a path is not indexed (`reference_index.link_match`), so a field's ``not_indexed`` count
    says how many of its values no inbound-citation read can find. A built field's counts come from the
    index in one statement, when every row releases alike for the caller (`reference_index.link_counts`).
    Otherwise the report reads the field's visible values. ``indexed`` is None while the index is
    warming, because the partly built index is not the count of what it will hold. A field the index
    never holds, such as one of a derived collection, reads ``not_indexed`` and counts every value there.
    """
    try:
        with _session(root, store_path, handle, collection_id) as session:
            return _check_links(session, collection_id)
    except QueryError as error:
        return [{"incomplete": error.code}]


def _check_links(session, collection_id) -> list:
    lookup = session.admit_lookup(collection_id, visit_rows=False)
    manifest = lookup.manifest
    held = {declaration.dotted for declaration in indexed_fields(manifest.schema, derived=manifest.derived)}
    declarations = declared_links(manifest.schema)
    ready = {field for field, built in session.connection.execute(
        "SELECT field_path, ready FROM item_reference_state WHERE collection_id=?", (collection_id,)) if built}
    counted = {declaration.dotted for declaration in declarations if lookup.uniform
               and declaration.dotted in held & ready and lookup.plan.admits_member_path(declaration.path)}
    counts = reference_index.link_counts(session.connection, collection_id, counted) if counted else {}
    report = []
    for declaration in declarations:
        entry = {"link": declaration.dotted,
                 **({"relation": declaration.relation} if declaration.relation is not None else {})}
        if declaration.dotted in counted:
            indexed, not_indexed = counts.get(declaration.dotted, (0, 0))
            report.append({**entry, "state": "ready", "indexed": indexed, "not_indexed": not_indexed})
            continue
        scanned = _scan_links(session, collection_id, declaration, indexed=declaration.dotted in held)
        if scanned is None:
            report.append({**entry, "state": "unavailable"})
        elif declaration.dotted not in held:
            report.append({**entry, "state": "not_indexed", "indexed": 0, "not_indexed": scanned[1]})
        else:
            built = declaration.dotted in ready
            report.append({**entry, "state": "ready" if built else "warming",
                           "indexed": scanned[0] if built else None, "not_indexed": scanned[1]})
    return report


def _scan_links(session, collection_id, declaration, *, indexed: bool) -> tuple[int, int] | None:
    """``(indexed, not_indexed)`` of one link field over the rows the caller may read, or None when it is withheld."""
    admitted = session.admit(collection_id)
    try:
        sql, decode = reductions._scan_sql(
            session, collection_id, admitted.layout, admitted.membership_sql, (declaration.path[0],))
    except QueryError as error:
        if error.code not in _UNAVAILABLE:
            raise
        return None
    found = missed = 0
    with closing(session.connection.execute(sql, (collection_id,))) as cursor:
        for visited, raw in enumerate(cursor, 1):
            if not visited % reductions._CHECK_EVERY:
                session.check()
            try:
                values = declaration.values(decode(raw))
            except (typed_storage.TypedStorageError, ValueError, TypeError) as error:
                raise QueryError("QUERY_UNAVAILABLE") from error
            for value in values:
                if indexed and reference_index.link_match(value) is not None:
                    found += 1
                else:
                    missed += 1
    return found, missed


def link_warnings(report) -> list[str]:
    """The warnings of a ``check_links`` report: a field holding values that no citation read can find."""
    out = []
    for entry in report:
        if "incomplete" in entry:
            out.append(_incomplete(entry["incomplete"]))
        elif entry.get("not_indexed"):
            out.append(f"LINK_UNRESOLVED: link field {entry['link']!r} holds {entry['not_indexed']} values "
                       "that are not page or row refs, so no page lists them as citations.")
    return out


def _incomplete(code: str) -> str:
    return f"REFERENCE_CHECK_INCOMPLETE: the reference check stopped ({code}); run inspect to see resolution counts."


def _unavailable(dotted: str) -> str:
    return f"REFERENCE_UNAVAILABLE: {dotted} is unavailable to you, so its values were not checked."


def _unresolved(unresolved: dict, *, whole_collection: bool) -> str:
    shown = [f"{item['reference']} {item['value']!r}"
             # A composite value names its row by every key field, so the warning shows each.
             + "".join(f", {name}={text!r}" if text is not None else f", {name} is empty"
                       for name, text in item.get("key", {}).items())
             for item in unresolved["values"][:_WARN_VALUES]]
    rest = unresolved["total"] - len(shown)
    listed = ", ".join(shown) + (f", and {rest} more in reference_check.unresolved_values" if rest > 0 else "")
    if unresolved.get("rest"):
        listed += ", whose rest names the call for those it leaves out"
    if whole_collection:
        # A collection report counts every row, so it cannot say which of them an import wrote.
        return (f"REFERENCE_UNRESOLVED: the collection has {unresolved['total']} distinct value(s) that name "
                f"no row you can read: {listed}. Each reads unresolved until a matching row exists.")
    return (f"REFERENCE_UNRESOLVED: {unresolved['total']} value(s) name no row you can read: {listed}. "
            "The rows are saved; each reference reads unresolved until a matching row exists.")


def warnings(report) -> list[str]:
    """The plain-language warnings a write result carries for its reference report.

    ``report`` is one ``check_values`` result or the ``check_collection`` list of per-declaration entries.
    """
    if report is None:
        return []
    out = []
    whole_collection = isinstance(report, list)
    for entry in report if whole_collection else [report]:
        if "incomplete" in entry:
            out.append(_incomplete(entry["incomplete"]))
        if entry.get("state") == "unavailable":
            out.append(_unavailable(entry["reference"]))
        out.extend(_unavailable(dotted) for dotted in entry.get("unavailable", ()))
        if entry.get("unresolved_values", {}).get("total"):
            out.append(_unresolved(entry["unresolved_values"], whole_collection=whole_collection))
    return out
