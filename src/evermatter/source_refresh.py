"""`record_memory(action="refresh_source")`: fetch a connected source's new items into its Records collection.

One call reads the collection's newest cursor value, steps back the row's overlap, reads the provider's count, fetches
newer pages in ascending cursor order, and keeps only the items that are new or changed, compared through the saved
import's own mapping, as one Evidence file. It starts one import of that file through the collection's saved import.
A call that stops early loses nothing: the next one starts from the stored cursor again, and no window is kept between
calls (OpenSpec `connected-sources`, design D2 and D3). What each call did goes to the connection's host-local run
state (`source_runs`), and every reply carries the collection's coverage (design D4). One refresh of a connection runs
at a time, asked for or scheduled (`source_schedule`).

On Cloud a cell fetches through the platform's broker, and only for a connection that the person made in Home
(OpenSpec `connect-listenbrainz-on-cloud`). The call that turns a schedule on answers there before any fetch.

The outer call holds no writer boundary, because it waits on the network (`commands.invocation_dispatches_write`).
Every write is its own keyed `invoke_command`, under the caller's own principal: the manifest create or revise that
connects the collection, the Evidence preserve and the import start (design D1).
"""

from __future__ import annotations

import contextvars
import datetime as dt
import hashlib
import json
import math
import re
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import (
    automatic_collection,
    cloud_address,
    cloud_source_transport,
    connected_sources,
    preserve,
    provider_request,
    request_budget,
    source_duplicates,
    source_runs,
    source_schedule,
    structured_collections,
    vault,
)
from . import client_artifacts as artifacts
from .cli_ops import OpError
from .collection_store import importer

REFRESHED, IMPORTING, UP_TO_DATE = "refreshed", "importing", "up_to_date"
RETRY_LATER, IMPORT_FAILED = "retry_later", "import_failed"
#: On Cloud: the connection and its schedule are saved, and the schedule's first run fetches.
SCHEDULED = "scheduled"
#: On Cloud, why paging stopped: the broker named a wait, or the connection ended.
HELD, ENDED = "held", "ended"
#: Why paging stopped before the newest items, so a later call has more to fetch.
_STOPPED_SHORT = frozenset({"cap", "time", "rate_limited", "unreadable", HELD, ENDED})  # nosemgrep: ep-word-set -- _fetch's own stop reasons
#: Where the kept answers live: Evidence/<scope>/<provider>/.
EVIDENCE_SCOPE = "connected-sources"
#: The longest a refresh spends on the network, whatever the call's own budget allows.
FETCH_SECONDS = 30.0
#: The longest a refresh waits for its own import before it answers `importing` with the job's ref.
IMPORT_WAIT_SECONDS = 10.0
#: How many failed imports of one fetch a refresh starts again; a resend walks the same chain from its start.
MAX_IMPORT_RESTARTS = 10
#: The longest a refresh retries its import start while a collection it created is still publishing.
SERVED_WAIT_SECONDS = 15.0
#: The time a call keeps for its writes after the fetch.
WRITE_RESERVE_SECONDS = 15.0
#: The time a call keeps after its waits to answer within the request budget.
REPLY_RESERVE_SECONDS = 2.0
#: The wait a reply asks for after a store or a step refused as busy.
BUSY_RETRY_SECONDS = 30
#: The wait a reply asks for while another refresh runs or a collection's index builds.
WORK_RETRY_SECONDS = 60
#: On Cloud, the longest that a refresh waits for the broker's word about its connection, with the way there and back.
LOOK_UP_SECONDS = 10.0
#: From this long before a connection runs out, each reply says so.
EXPIRY_NOTICE_SECONDS = 30 * 86_400
_SLUG = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class _Connected:
    collection_id: str
    manifest_path: str
    account: str
    #: The collection declares what every refresh relies on (`_completed`): the cursor index, the export preset and
    #: the duplicate marks' fields.
    complete: bool = True


@dataclass
class _Link:
    """On Cloud, the person's connection that this refresh fetches for. No `repr` shows its identifier."""

    identifier: str = field(repr=False)
    live: cloud_source_transport.Live | None = None


NOT_CONNECTED = "CONNECTED_SOURCE_NOT_CONNECTED"
ACCOUNT_NOT_FOUND = "CONNECTED_SOURCE_ACCOUNT_NOT_FOUND"
NEEDS_STORE = "CONNECTED_SOURCE_NEEDS_STORE"
#: On Cloud, a file collection holds the template's title. Its own code, because Home tells the person to rename it.
TITLE_TAKEN = "CONNECTED_SOURCE_TITLE_TAKEN"
#: The collection with the template's title cannot take the source's items as it is.
FIELDS_MISSING, FIELDS_MISMATCH = "CONNECTED_SOURCE_FIELDS_MISSING", "CONNECTED_SOURCE_FIELDS_MISMATCH"
IMPORT_TAKEN = "CONNECTED_SOURCE_IMPORT_TAKEN"
#: The refusals that stop a schedule on Cloud until the person connects the account in Home again, with its reason.
# nosemgrep: ep-word-dict -- closed refusal codes of this module
STOPS_SCHEDULE = {NOT_CONNECTED: source_schedule.CONNECTION_ENDED, ACCOUNT_NOT_FOUND: source_schedule.ACCOUNT_UNKNOWN}
#: The refusals on Cloud that no further run can change by itself; the schedule looks again a cadence later.
# nosemgrep: ep-word-set -- closed refusal codes of this module
WAITS_FOR_CHANGE = frozenset({"CONNECTED_SOURCE_OFF", NEEDS_STORE, TITLE_TAKEN, "COLLECTION_AMBIGUOUS",
                              "CONNECTED_SOURCE_ACCOUNT_CHANGED", FIELDS_MISSING, FIELDS_MISMATCH, IMPORT_TAKEN})


def _refuse(code: str, message: str, remediation: str, **details: Any) -> OpError:
    return OpError(code, message, remediation, details={"committed": False, **details})


def _row(connection: Any) -> connected_sources.Provider:
    if not isinstance(connection, Mapping) or set(connection) - {"provider", "account"} or "provider" not in connection:
        raise _refuse("INVALID_ARGUMENT", "connection is {provider, account?} for refresh_source",
                      "Send connection with the provider's name, and the account on the first call.")
    row = connected_sources.provider(connection["provider"], "source")
    if row is None:
        names = ", ".join(connected_sources.keys("source")) or "none"
        raise _refuse("CONNECTED_SOURCE_UNKNOWN", "Evermatter does not refresh from that provider.",
                      f"Name one of these providers: {names}.", providers=connected_sources.keys("source"))
    account = connection.get("account")
    if account is not None and not importer.connection_name_valid(account):
        raise _refuse("INVALID_ARGUMENT", f"account is the person's {row.account}: one line of text of up to "
                      f"{importer.MAX_CONNECTION_NAME_BYTES} bytes, with no control character and no space at either end",
                      f"Send account as the {row.account}, exactly as the person spells it there.")
    return row


def _served(vault_root: Path, work: Callable[[], Any]) -> Any:
    """Run a read on one snapshot of the store's last commit, so it sees the writes this call has made.

    A refresh dispatches its writes, so the dispatcher binds it to no store snapshot: without this, a read of a store
    collection would take file authority and miss it.
    """
    from .collection_store import runtime

    # queue: a read just after this call's create waits for the store to open its writer instead of refusing as busy.
    return runtime.read_served(vault_root, work, queue=True)


def _lookup(vault_root: Path, row: connected_sources.Provider) -> tuple[_Connected | None, list[Mapping[str, Any]]]:
    """Find a saved connection or visible collections with the template title, without a census of their rows."""
    from . import record_governance
    from .collection_store import ownership, preview

    proof = ownership.current(vault_root)
    entries = {entry["manifest_path"]: entry["collection_id"] for entry in proof.entries
               if entry["collection_id"] in proof.admitted and entry.get("semantic_profile") == "records"}
    if len(entries) > structured_collections._MAX_DISCOVERY_CANDIDATES:
        raise _refuse("COLLECTION_DISCOVERY_LIMIT", "Too many collection manifests to inspect.",
                      "Reduce the number of collections before refreshing.")
    # Ownership alone grants no read. Check the paths, then release the current declarations in one batch.
    paths = record_governance.released_manifest_paths(vault_root, sorted(entries))
    ids = [entries[path] for path in paths]
    manifests = preview.export_manifests(vault_root, proof, ids, limit=structured_collections._MAX_MANIFEST_BYTES)
    titled = []
    for cid in ids:
        manifest, text = manifests[cid]
        if manifest.title == row.collection_title:
            titled.append({"title": manifest.title, "collection_id": cid, "manifest_path": manifest.path,
                           "storage_strategy": manifest.storage.strategy})
        if manifest.storage.strategy != structured_collections.SQLITE_STORAGE:
            continue
        front = vault.parse_frontmatter(text, strict=True)[0]
        spec = (front.get(automatic_collection.IMPORTS_KEY) or {}).get(row.key)
        connection = spec.get("connection") if isinstance(spec, Mapping) else None
        if isinstance(connection, Mapping) and connection.get("provider") == row.key:
            return _Connected(cid, manifest.path, connection["account"], _completed_text(text, front, row) == text), []
    for title, path, cid in record_governance.visible_file_collections(vault_root, proof, semantic_profile="records"):
        if title == row.collection_title:
            titled.append({"title": title, "collection_id": cid, "manifest_path": path})
    return None, titled


def _saved(vault_root: Path, collection: str) -> tuple[Mapping[str, Any], str, str]:
    """The manifest's front matter, its text and the hash of that same text, read once."""
    from .record_memory import collection_manifest

    manifest, text = _served(vault_root, lambda: collection_manifest(vault_root, collection))
    return vault.parse_frontmatter(text, strict=True)[0], text, manifest.manifest_version.hash


def _candidate(row: connected_sources.Provider, titled: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The collection a first refresh adopts: the one titled as the row's template, else None to create it.

    The call takes no collection argument: the dispatcher would prove ownership of a named collection before the
    call, and the create this call can make would then change what it proved.
    """
    if any(entry.get("storage_strategy") != structured_collections.SQLITE_STORAGE for entry in titled):
        # The importer serves only store collections, so a file collection under this title cannot be refreshed.
        if connected_sources.through_broker():
            raise _refuse(TITLE_TAKEN,
                          f"A collection named {row.collection_title} already exists and keeps its rows as files, so "
                          f"{row.label} cannot save into it; nothing was fetched.",
                          f"Rename that collection, then start {row.label} again in Home: {cloud_address.HOME_URL}",
                          collection=titled[0].get("collection_id"))
        raise _refuse(NEEDS_STORE,
                      f"The {row.collection_title} collection keeps its rows as files, so {row.label} cannot refresh "
                      "into it; nothing was fetched.",
                      f"Retitle that collection, then refresh {row.label} again to create a new one.",
                      collection=titled[0].get("collection_id"))
    if len(titled) > 1:
        raise _refuse("COLLECTION_AMBIGUOUS", f"More than one collection is titled {row.collection_title}.",
                      f"Rename all but one, then refresh {row.label} again.")
    return titled[0] if titled else None


# --- The cursor and the stored keys -------------------------------------------------------------------------------


def _query(vault_root: Path, collection_id: str, query: Mapping[str, Any]) -> Mapping[str, Any]:
    from .record_memory import record_memory

    return _served(vault_root, lambda: record_memory(vault_root, "query", collection=collection_id,
                                                     query={"version": 1, **query}))


def _seconds(value: Any) -> int | None:
    """A stored datetime as whole unix seconds, or None."""
    from .query_engine import scalars

    try:
        return int(scalars.parse_instant(value).timestamp()) if isinstance(value, str) else None
    except scalars.ScalarValueError:
        return None


#: The newest stored cursor value could not be read on an index: one is missing or still being built.
NOT_READY = object()


def _cursor_index(front: Mapping[str, Any], row: connected_sources.Provider) -> str | None:
    """The name of a declared index with one key, the cursor field descending, or None.

    The refresh reads the newest item first, and the query engine serves a sort only from an index whose whole key list
    matches it: a composite index that starts with the cursor field does not serve that read.
    """
    for name, spec in (front.get("indexes") or {}).items():
        keys = spec.get("keys") if isinstance(spec, Mapping) else None
        if (isinstance(keys, list) and len(keys) == 1 and isinstance(keys[0], Mapping)
                and keys[0].get("field") == row.cursor.field and keys[0].get("direction") == "desc"):
            return name
    return None


def _with_cursor_index(text: str, front: Mapping[str, Any], row: connected_sources.Provider) -> str:
    if _cursor_index(front, row) is not None:
        return text
    taken = set(front.get("indexes") or {})
    name = f"{row.key}_newest"
    while name in taken:
        name = f"{name}_"
    return automatic_collection.with_index(text, name, {"keys": [{"field": row.cursor.field, "direction": "desc"}]})


def _completed_text(text: str, front: Mapping[str, Any], row: connected_sources.Provider) -> str:
    """The manifest with what every refresh relies on: the cursor index, the export preset and the marks' fields, and
    with the row's indexes and rollups (`_with_query_shape`).

    Each part is added only when missing, so a connected collection gets them through one additive revise. A saved
    import already named as the export preset is the person's own and stays. Fields written in flow style cannot be
    extended in place, so the duplicate marks then wait for a confirmed revise that declares them.
    """
    revised = _with_cursor_index(text, front, row)
    if row.export_spec is not None and row.export_spec["name"] not in (front.get(automatic_collection.IMPORTS_KEY) or {}):
        revised = automatic_collection.with_saved_import(revised, row.export_spec["name"], _saved_export(row))
    declared = (front.get("item_schema") or {}).get("fields") or {}
    marks = (row.duplicates.counted, row.duplicates.of) if row.duplicates is not None else ()
    if added := {name: dict(row.item_schema["fields"][name]) for name in marks if name not in declared}:
        try:
            revised = automatic_collection.with_added_fields(revised, added)
        except structured_collections.CollectionError:
            pass
    return _with_query_shape(revised, row)


def _with_query_shape(text: str, row: connected_sources.Provider) -> str:
    """The manifest with each of the row's indexes and rollups that it lacks and that the store's budgets admit, and
    with an index on the cursor field oldest first.

    Coverage reads the oldest stored item on every reply, and without that index the read walks the whole collection.

    One is present under its own name, or as an index with the same keys or a rollup with the same definition under
    any name, so the person's own stays. One that the store would refuse, such as one past its budget of indexes or
    rollups or one that names a field the collection lacks, is left out: the refresh goes on, and the queries it would
    serve read rows instead.
    """
    from .collection_store import rollups
    from .query_engine.indexes import IndexDeclarationError, normalize_indexes

    front = vault.parse_frontmatter(text, strict=True)[0]
    schema = front.get("item_schema") or {}
    fields = schema.get("fields") or {}
    indexes = dict(front.get("indexes") or {})
    try:
        present = {index.keys for index in normalize_indexes(fields, indexes)}
    except IndexDeclarationError:
        present = None  # the store refuses the collection's own indexes, so none is added beside them
    oldest = {f"{row.key}_oldest": {"keys": [{"field": row.cursor.field}]}}
    for name, spec in {**oldest, **(row.indexes or {})}.items() if present is not None else ():
        if name in indexes:
            continue
        try:
            # The whole set, flagged fields included, meets the store's budgets or the index is left out.
            keys = next(index.keys for index in normalize_indexes(fields, {**indexes, name: spec}) if index.name == name)
        except IndexDeclarationError:
            continue
        if keys not in present:
            text = automatic_collection.with_index(text, name, spec)
            indexes[name] = spec
            present.add(keys)
    declared = dict(front.get("rollups") or {})
    try:
        # The private parser is the one a manifest's item_schema goes through; a rollup reads its parsed fields.
        parsed = structured_collections._parse_schema(1, schema).fields  # noqa: SLF001
        defined = {rollup.encoded() for rollup in rollups.normalize(parsed, declared)}
    except structured_collections.CollectionError:
        return text
    for name, spec in (row.rollups or {}).items():
        if name in declared:
            continue
        try:
            encoded = rollups.normalize(parsed, {**declared, name: spec})[-1].encoded()
        except structured_collections.CollectionError:
            continue
        if encoded not in defined:
            text = automatic_collection.with_rollup(text, name, spec)
            declared[name] = spec
            defined.add(encoded)
    return text


def _newest(vault_root: Path, collection_id: str, row: connected_sources.Provider) -> Any:
    """The newest stored cursor value as unix seconds, None when nothing is stored, or NOT_READY.

    The read is one row on the descending cursor index (`_cursor_index`), charged by the page, not by the collection.
    A collection without that index, which is not connected yet, gets one aggregate read, which the store admits only
    while the collection is small; a larger one, or one whose index is still being built, answers NOT_READY.
    """
    field = row.cursor.field
    try:
        # A stored listen stamped far ahead never becomes the cursor (FUTURE_SKEW_SECONDS); the filter stays on the index.
        reply = _query(vault_root, collection_id, {
            "where": {"field": field, "op": "lte", "value": _instant(int(time.time()) + FUTURE_SKEW_SECONDS)},
            "select": [field], "order_by": [{"field": field, "direction": "desc"}], "page": {"limit": 1}})
        rows = reply.get("rows") or [{}]
        return _seconds(rows[0].get(field))
    except OpError as refusal:
        if refusal.code not in _NOT_INDEXED:
            raise
    try:
        reply = _query(vault_root, collection_id, {
            "where": {"field": field, "op": "lte", "value": _instant(int(time.time()) + FUTURE_SKEW_SECONDS)},
            "aggregates": {"newest": {"op": "max", "field": field}}})
    except OpError as refusal:
        if refusal.code not in _NOT_INDEXED:
            raise
        return NOT_READY
    return _seconds((reply.get("groups") or [{}])[0].get("newest"))


#: The query refusals that mean no ready index serves the read: none is declared, or the read would visit too many
#: rows or outlast the interactive deadline, which bounds a scan of a large collection before the row budget does.
_NOT_INDEXED = frozenset({"QUERY_UNSUPPORTED", "QUERY_COST_LIMIT", "QUERY_TIMEOUT"})  # nosemgrep: ep-word-set -- closed query error codes.


def _rows_and_limit(vault_root: Path, collection_id: str, served: bool = True) -> tuple[int, int | None]:
    """The stored rows and the collection's row limit, None for none, both read from the store, not by a query.

    The store's view mode decides the limit, as it does for the writer that enforces it (`writer.row_limit`).
    `served` reads through the store's last commit (`_served`).
    """
    from .collection_store import inventory

    def work() -> tuple[int, int | None]:
        return inventory.rows_and_limit(vault_root, collection_id)

    return _served(vault_root, work) if served else work()


def _whole_release(vault_root: Path, collection_id: str, served: bool = True) -> bool:
    """Whether the caller sees every row of the collection, decided from the policy without visiting a row.

    A stored-row count moves with rows that the caller may not see, so coverage gives it only to a caller that sees
    them all, as `egress.owner_only_aggregate` does for a whole-vault count; that check walks the vault, this one is
    one decision per collection. Without a bound store nothing proves it, and the count is withheld.
    """
    from .collection_store import preview
    from .governance import egress

    def work() -> bool:
        writer = preview.bound_writer(vault_root)
        if writer is None:
            return False
        try:
            with writer.read_snapshot():
                operation = writer._operation
                return egress.unrestricted_content_access(vault_root, operation.who) and (
                    operation.uniform_release() or operation.summary_uniform(collection_id))
        except structured_collections.CollectionError:
            return False

    return _served(vault_root, work) if served else work()


def _at(item: Any, path: str) -> Any:
    for part in path.split("."):
        item = item.get(part) if isinstance(item, Mapping) else None
    return item


#: The source an item is mapped under for the comparison. It fills only `sources`, which is never compared: an import
#: adds its own file there when it changes a row.
_COMPARED_SOURCE = f"Evidence/{EVIDENCE_SCOPE}/compared.json"


def _mapper(vault_root: Path, row: connected_sources.Provider, collection_id: str) -> importer.ItemMapping | None:
    """The saved import's mapping of one item on this collection, or None when the collection cannot take it.

    A collection that cannot take it is one being adopted without the mapped fields; its connect step refuses with
    the fix, so every item counts as new until then.
    """
    from .record_memory import collection_manifest
    from .structured_collections import CollectionError

    manifest, _text = _served(vault_root, lambda: collection_manifest(vault_root, collection_id))
    try:
        return importer.ItemMapping(row.import_spec["mapping"], manifest, row.import_spec["format"], root=vault_root)
    except CollectionError:
        return None


@dataclass
class _Kept:
    """The fetched items a refresh keeps: new, changed, or invalid and fetched for the first time."""

    items: list[Mapping[str, Any]]
    #: Digests of the kept items that the import skips or cannot name a row for, remembered once the file is kept.
    invalid: list[str]
    #: Invalid items an earlier refresh kept, left out now.
    repeated: int = 0
    #: Items whose stored row already holds every value the import would write.
    unchanged: int = 0


def _keep(vault_root: Path, row: connected_sources.Provider, collection_id: str | None,
          mapper: importer.ItemMapping | None, items: Sequence[Mapping[str, Any]], stored: bool) -> _Kept:
    """The items that are new or changed, each invalid one only on the first refresh that fetches it.

    Without a mapper (a collection this call creates) nothing is stored to compare with, so every item but a known
    invalid one is kept; the invalid ones among them are named after the create (`_invalid_among`).
    """
    seen = source_runs.invalid_digests(vault_root, row.key)
    kept = _Kept([], [])
    keyed: dict[str, list[tuple[Mapping[str, Any], dict[str, Any]]]] = {}
    for item in items:
        key, values = mapper.map(item, _COMPARED_SOURCE) if mapper is not None else (None, None)
        if key is None or values is None:
            digest = source_runs.digest(item)
            if digest in seen:
                kept.repeated += 1
                continue
            if mapper is not None:
                kept.invalid.append(digest)
            kept.items.append(item)
            continue
        keyed.setdefault(key, []).append((item, values))
    same = (_unchanged(vault_root, row, collection_id, mapper.targets, keyed)
            if mapper is not None and collection_id is not None and stored and keyed else set())
    for key, entries in keyed.items():
        if key in same:
            kept.unchanged += len(entries)
        else:
            kept.items.extend(item for item, _values in entries)
    return kept


def _invalid_among(mapper: importer.ItemMapping | None, items: Sequence[Mapping[str, Any]]) -> list[str]:
    if mapper is None:
        return []
    return [source_runs.digest(item) for item in items if mapper.map(item, _COMPARED_SOURCE)[0] is None]


def _unchanged(vault_root: Path, row: connected_sources.Provider, collection_id: str, targets: frozenset[str],
               keyed: Mapping[str, list[tuple[Mapping[str, Any], dict[str, Any]]]]) -> set[str]:
    """The item keys whose stored row already holds every value that the import would write for each fetched item.

    The stored rows are read in the fetched items' time window, on the descending cursor index, a page at a time, so
    the read is charged by the rows in that window. When no ready index serves it, nothing counts as unchanged: the
    import writes nothing for a row that it would not change. A field the item lacks is compared as empty, because
    the import clears a mapped field that its file row lacks.
    """
    from .query_engine import ir

    field = row.cursor.field
    times = [seconds for entries in keyed.values() for _item, values in entries
             if (seconds := _seconds(values.get(field))) is not None]
    if not times:
        return set()
    query: dict[str, Any] = {
        "where": {"field": field, "op": "between", "value": {"lower": _instant(min(times)), "upper": _instant(max(times))}},
        "select": [ir.ITEM_KEY_FIELD, *sorted(targets)], "order_by": [{"field": field, "direction": "desc"}],
        "page": {"limit": 1000}}
    pending, same = set(keyed), set()
    while True:
        try:
            reply = _query(vault_root, collection_id, query)
        except OpError as refusal:
            if refusal.code not in _NOT_INDEXED:
                raise
            return set()
        for stored in reply.get("rows") or ():
            key = stored.get(ir.ITEM_KEY_FIELD)
            if key not in pending:
                continue
            pending.discard(key)
            if all(stored.get(name) == values.get(name) for _item, values in keyed[key] for name in targets):
                same.add(key)
        after = reply.get("next_cursor")
        if not after or not pending:
            return same
        query["page"] = {"limit": 1000, "after": after}


def _instant(seconds: int) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- Fetching -----------------------------------------------------------------------------------------------------


@dataclass
class _Fetched:
    #: Pages read; their bodies are parsed into `items` and not kept.
    pages: int
    items: list[Mapping[str, Any]]
    #: Why paging stopped: `end` (a short page), `cap`, `time`, `rate_limited`, `stuck`, `held` or `ended`.
    stopped: str
    wait_seconds: int | None = None
    #: On Cloud, what a `held` fetch waits for (`cloud_source_transport.WAIT_TURN` or `WAIT_CHECK`).
    waits_for: str | None = None
    stuck_at: int | None = None
    requests: int = 0
    #: Whether the provider's count was asked for, and its answer: None when the read failed.
    count_read: bool = False
    provider_count: int | None = None
    #: The provider's oldest item, as unix seconds, from the first answer that names it.
    provider_oldest: int | None = None


def _parsed(body: bytes) -> Any:
    try:
        return json.loads(body)
    except (ValueError, RecursionError):  # RecursionError: nesting deeper than the parser's stack
        return None


def _items(document: Any, path: str) -> list[Mapping[str, Any]] | None:
    found = _at(document, path.removesuffix("[]"))
    return [item for item in found if isinstance(item, Mapping)] if isinstance(found, list) else None


#: The longest the count read may take, so a slow count leaves the fetch its time.
COUNT_SECONDS = 5.0


def _ask(row: connected_sources.Provider, account: str, link: _Link | None, ask: str, after: int | None,
         deadline: float) -> provider_request.Answer:
    """One count or page: straight from the provider, or on Cloud through the platform's broker for the connection."""
    if link is not None:
        return cloud_source_transport.fetch(row.key, link.identifier, ask, after, most=row.max_bytes,
                                            seconds=deadline - artifacts._monotonic())  # noqa: SLF001
    url = (row.address(account, row.count_url) if ask == cloud_source_transport.ASK_COUNT
           else row.page_url(account, after))
    return provider_request.send(url, host=row.host, port=row.port, max_bytes=row.max_bytes,
                                 wait_header=row.wait_header, deadline=deadline)


def _read_count(row: connected_sources.Provider, account: str, link: _Link | None, deadline: float,
                fetched: _Fetched) -> None:
    """Ask the provider's count before the fetch; a failed read leaves the count unknown and the fetch goes on."""
    if not row.count_url:
        return
    allowed = COUNT_SECONDS + (0.0 if link is None else cloud_source_transport.GRACE_SECONDS)
    until = min(deadline, artifacts._monotonic() + allowed)  # noqa: SLF001 - the clock provider_request reads
    if until <= artifacts._monotonic():  # noqa: SLF001
        return  # no time for any request: the fetch sends none either
    fetched.count_read = True
    try:
        answer = _ask(row, account, link, cloud_source_transport.ASK_COUNT, None, until)
    except (artifacts.SafeFetchError, ValueError):
        return
    except (cloud_source_transport.NotLive, cloud_source_transport.SwitchedOff, cloud_source_transport.Waits):
        fetched.count_read = False  # nothing asked the provider, so its last count stands; the page meets the same cause
        return
    value = _at(_parsed(answer.body), row.count_value) if answer.status == 200 else None
    if type(value) is int and value >= 0:
        fetched.provider_count = value


def _budget_seconds() -> float:
    budget = request_budget.current()
    left = FETCH_SECONDS if budget is None else budget.remaining() - WRITE_RESERVE_SECONDS
    return max(0.0, min(FETCH_SECONDS, left))


def _unreadable(row: connected_sources.Provider, detail: str, **diagnostics: Any) -> OpError:
    return _refuse("CONNECTED_SOURCE_UNREADABLE", f"{row.label} did not answer as expected, so nothing was saved.",
                   "Try again later; if it keeps failing, the provider may have changed its service.",
                   provider=row.key, reason=detail, **diagnostics)


def _fetch(row: connected_sources.Provider, account: str, lower: int | None, link: _Link | None = None) -> _Fetched:
    try:
        row.address(account)
    except ValueError as error:
        raise _refuse("INVALID_ARGUMENT", f"That {row.account} cannot be used.",
                      f"Send the {row.account} exactly as the person spells it on {row.label}.") from error
    fetched = _Fetched(0, [], "end")
    # One absolute deadline on the fetcher's clock bounds every request and the pauses between them, so a slow answer
    # cannot spend the time held back for the writes.
    deadline = artifacts._monotonic() + _budget_seconds()  # noqa: SLF001 - the clock provider_request reads
    _read_count(row, account, link, deadline, fetched)
    bound = lower
    while True:
        # The broker keeps the pace of all cells, so on Cloud a pause here would only lose the turn.
        pause = row.interval_ms / 1000 if link is None and (fetched.requests or fetched.count_read) else 0.0
        if artifacts._monotonic() + pause >= deadline:  # noqa: SLF001
            fetched.stopped = "time"
            return fetched
        if pause:
            time.sleep(pause)
        try:
            answer = _ask(row, account, link, cloud_source_transport.ASK_PAGE, bound, deadline)
        except cloud_source_transport.Waits as wait:
            fetched.stopped, fetched.wait_seconds, fetched.waits_for = HELD, wait.wait_seconds, wait.cause
            return fetched
        except (cloud_source_transport.NotLive, cloud_source_transport.SwitchedOff) as ended:
            if fetched.pages:
                fetched.stopped = ENDED
                return fetched
            raise (_not_connected(row) if isinstance(ended, cloud_source_transport.NotLive)
                   else connected_sources.off(row)) from None
        except artifacts.SafeFetchError as error:
            if error.cause == "timeout":
                fetched.stopped = "time"
                return fetched
            if fetched.pages:
                fetched.stopped = "unreadable"
                return fetched
            raise _unreadable(row, error.cause or "network", status=error.status) from error
        fetched.requests += 1
        if answer.status == 404:
            raise _refuse(ACCOUNT_NOT_FOUND,
                          f"{row.label} has no account named {account!r}, so nothing was saved.",
                          "If the account has a new name, the person connects it again in Home: "
                          f"{cloud_address.HOME_URL}" if link is not None else
                          f"Ask the person to check their {row.account} and send it exactly as it is spelled there.",
                          provider=row.key)
        if answer.status == 429:
            fetched.stopped, fetched.wait_seconds = "rate_limited", answer.wait_seconds or 60
            return fetched
        if answer.status != 200:
            if fetched.pages:
                fetched.stopped = "unreadable"
                return fetched
            raise _unreadable(row, "status", status=answer.status)
        document = _parsed(answer.body)
        items = _items(document, row.items)
        if items is None:
            raise _unreadable(row, "shape", status=answer.status)
        if row.oldest and fetched.provider_oldest is None:
            oldest = _cursor_value(_at(document, row.oldest), row.cursor.per_second)
            # A provider with no items for the account may name zero; that is no item's time.
            fetched.provider_oldest = int(oldest // row.cursor.per_second) if oldest and oldest > 0 else None
        fetched.pages += 1
        fetched.items.extend(items)
        if len(items) < row.page_size:
            return fetched
        if bound is None:
            # The first page of an empty collection is the newest one; a full history comes from the provider's export.
            fetched.stopped = "history"
            return fetched
        values = [number for item in items
                  if (number := _cursor_value(item.get(row.cursor.item), row.cursor.per_second)) is not None
                  and _not_future(number, row)]
        newest = max(values) if values else None
        if newest is None or newest - 1 <= bound:
            fetched.stopped, fetched.stuck_at = "stuck", newest
            return fetched
        bound = int(newest) - 1
        if fetched.pages >= row.max_pages:
            fetched.stopped = "cap"
            return fetched


# --- Writes ---------------------------------------------------------------------------------------------------------


def _invoke(name: str, vault_root: Path, key: str, *, saved: str, **arguments: Any) -> Any:
    """One keyed write through the dispatcher, as the caller: it takes the writer boundary as a direct call does.

    `saved` says what the write keeps, as a clause after "this refresh", for a reply that a later step stops.
    """
    from . import needed_pages, write_intake, write_intake_kept, writer_lease
    from .collection_store import ownership
    from .governance.principal import current_principal

    command = write_intake.command_named(name)
    scope = getattr(current_principal(), "audience_id", None)
    # `legacy` hands back the leaf's own reply: the ids and paths the next step needs, not the person's summary.
    # Never queued: the next step needs this step's reply, so a busy boundary refuses at once (`refresh` answers
    # retry_later) instead of a queued receipt that carries none of it.
    with ownership.outside_read_scope(), write_intake.never_queued(), write_intake_kept.faults_as_raised():
        reply = writer_lease.invoke_command(command, vault_root, idempotency_key=key,
                                            idempotency_principal_scope=scope, response_detail="legacy", **arguments)
    if saved not in (done := _SAVED.get()):
        _SAVED.set((*done, saved))
    if isinstance(reply, Mapping):
        _NOTICES.set(tuple(dict.fromkeys((*_NOTICES.get(), *needed_pages.notices(reply.get("warnings"))))))
    return reply


def _saved_import(row: connected_sources.Provider, account: str) -> dict[str, Any]:
    return {"format": row.import_spec["format"], "mapping": json.loads(json.dumps(row.import_spec["mapping"])),
            "connection": {"provider": row.key, "account": account}}


def _saved_export(row: connected_sources.Provider) -> dict[str, Any]:
    """The export preset: the refresh's own mapping and natural key, read from the export's item files in path order.

    The mapping is the pack's one import mapping; only its rows path, which names the refresh's kept document, is
    left out, because each export line is one item.
    """
    mapping = {name: value for name, value in json.loads(json.dumps(row.import_spec["mapping"])).items()
               if name != "rows"}
    return {"format": row.export_spec["format"], "members": row.export_spec["members"], "mapping": mapping}


def _create(vault_root: Path, row: connected_sources.Provider, account: str, key: str,
            link: _Link | None = None) -> _Connected:
    """Create the collection from the row's template: as an automatic one, or on Cloud as the one that the person asked
    for when they connected the account in Home, which no engagement level holds back."""
    from . import envelope

    # The capture setting decides a create, so it is part of the key: a resend under another setting is a new
    # request, not a reuse of the key with other input. The id derives from the key, so a resend sends the same manifest.
    key = f"{key}:create:{envelope.active().get('proactive_capture')}"
    schema = json.loads(json.dumps(row.item_schema))
    natural_key = schema["natural_key"]
    fields = {name: {k: v for k, v in spec.items() if k != "required"} for name, spec in schema["fields"].items()}
    imports = {row.key: _saved_import(row, account)}
    if row.export_spec is not None:
        imports[row.export_spec["name"]] = _saved_export(row)
    front = automatic_collection._minimal_front(  # noqa: SLF001 - the one shape an automatic create may declare
        row.collection_title, str(uuid.uuid5(uuid.NAMESPACE_URL, key)),
        automatic_collection.create_storage(vault_root), natural_key, fields, imports=imports)
    for name, spec in schema["fields"].items():
        if spec.get("required"):
            front["item_schema"]["fields"][name]["required"] = True
    path = automatic_collection.manifest_path(vault.sanitize_title_filename(row.collection_title))
    text = automatic_collection.manifest_text(front)
    why = f"Connect {row.label} so new items can be refreshed into this collection"
    try:
        created = _invoke("record_memory", vault_root, key, action="create", manifest_path=path,
                          manifest_text=text, why=why,
                          **({"automatic": True} if link is None else {}), saved=f"created the {row.collection_title} collection")
    except OpError as refusal:
        if refusal.code != "AUTOMATIC_CREATION_REFUSED":
            raise
        retry = {"action": "create", "manifest_path": path, "manifest_text": text, "why": why}
        raise OpError(
            refusal.code,
            f"Evermatter needs the person's yes to create the {row.collection_title} collection.",
            f"Ask the person whether to keep their {row.label} items in a new collection; on yes, send retry_call, then refresh "
            "again.", details={**refusal.details, "committed": False, "retry_call": retry},
        ) from refusal
    # An automatic create declares no index, so the cursor index follows in its own revise (`_complete`).
    return _Connected(created["collection_id"], path, account, complete=False)



def _adopt(vault_root: Path, row: connected_sources.Provider, account: str, entry: Mapping[str, Any],
           key: str) -> _Connected:
    front, text, drafted_from = _saved(vault_root, entry["collection_id"])
    connected = _adoptable(row, account, front, entry)
    if connected is not None:
        return connected
    # One revise saves the import and completes the connection (`_completed_text`).
    revised = _completed_text(automatic_collection.with_saved_import(text, row.key, _saved_import(row, account)),
                              front, row)
    _revise(vault_root, row, entry["collection_id"], revised, drafted_from, f"{key}:connect")
    return _Connected(entry["collection_id"], entry["manifest_path"], account)


def _adoptable(row: connected_sources.Provider, account: str, front: Mapping[str, Any],
               entry: Mapping[str, Any]) -> _Connected | None:
    """Refuse a collection that cannot take the source's items as it is; else the connection that it already holds."""
    connected = _claimed(row, account, front, entry)
    if connected is not None:
        return connected
    declared = ((front.get("item_schema") or {}).get("fields") or {})
    mapping = row.import_spec["mapping"]
    targets = {*(mapping.get("fields") or {}), *(value for name, value in (mapping.get("time") or {}).items()
                                                 if name != "from")}
    if missing := sorted(name for name in targets if name not in declared):
        raise _refuse(FIELDS_MISSING,
                      f"The {entry.get('title')} collection lacks fields that {row.label} fills.",
                      "Add these fields to the collection with a revise, then refresh again.",
                      missing=missing, collection=entry["collection_id"])
    template = row.item_schema
    # The natural key must name one item as the template's does, or the overlap's refetch would merge distinct items.
    wrong = sorted(name for name in targets if isinstance(declared.get(name), Mapping)
                   and name in template["fields"]
                   and declared[name].get("type") != template["fields"][name].get("type"))
    natural = list((front.get("item_schema") or {}).get("natural_key") or ())
    if natural != list(template["natural_key"]) or wrong:
        raise _refuse(FIELDS_MISMATCH,
                      f"The {entry.get('title')} collection does not identify {row.label} items as the template does.",
                      "Revise the collection so its natural key and these field types match the template, then "
                      "refresh again.", natural_key=list(template["natural_key"]), declared_natural_key=natural,
                      types={name: template["fields"][name].get("type") for name in wrong},
                      collection=entry["collection_id"])
    return None


def _account_changed(row: connected_sources.Provider, collection_id: str | None) -> OpError:
    if connected_sources.through_broker():
        return _refuse("CONNECTED_SOURCE_ACCOUNT_CHANGED",
                       f"The connection made in Home is for another {row.label} account, so nothing was fetched.",
                       "To refresh the connected account, leave account out. Only the person changes the account, in "
                       f"Home: {cloud_address.HOME_URL}", collection=collection_id)
    return _refuse("CONNECTED_SOURCE_ACCOUNT_CHANGED", f"This vault is connected to another {row.label} account.",
                   f"To change it, revise the collection's saved import imports.{row.key}.connection; to refresh the "
                   "connected account, leave account out.", collection=collection_id)


def _claimed(row: connected_sources.Provider, account: str, front: Mapping[str, Any],
             entry: Mapping[str, Any]) -> _Connected | None:
    """The connection that another call saved after this one looked, or None when the import name is free.

    A saved import of the row's name is never replaced: one with this connection is reused, one with another
    account refuses as a changed account does, and one without a connection is the person's own.
    """
    spec = (front.get(automatic_collection.IMPORTS_KEY) or {}).get(row.key)
    if spec is None:
        return None
    connection = spec.get("connection") if isinstance(spec, Mapping) else None
    if isinstance(connection, Mapping) and connection.get("provider") == row.key:
        saved = connection.get("account")
        if not row.same_account(saved, account):
            raise _account_changed(row, entry["collection_id"])
        return _Connected(entry["collection_id"], entry["manifest_path"], saved, complete=False)
    raise _refuse(IMPORT_TAKEN,
                  f"The {entry.get('title')} collection already has its own saved import named {row.key}.",
                  f"Rename that saved import in a revise of the collection, then refresh again; {row.label} saves "
                  "its own import under that name.", collection=entry["collection_id"])


def _complete(vault_root: Path, row: connected_sources.Provider, connected: _Connected, key: str) -> None:
    """Complete a connected collection in one revise (`_completed_text`): after a create, after a release adds a part,
    or after a person removed one."""
    front, text, drafted_from = _saved(vault_root, connected.collection_id)
    revised = _completed_text(text, front, row)
    if revised != text:
        _revise(vault_root, row, connected.collection_id, revised, drafted_from, f"{key}:complete")


def _revise(vault_root: Path, row: connected_sources.Provider, collection_id: str, revised: str, drafted_from: str,
            key: str) -> None:
    from .record_memory import record_memory

    guards = dict(_served(vault_root, lambda: record_memory(vault_root, "inspect", collection=collection_id))[
        "lifecycle_guards"])
    # The manifest guard names the text the revision was drafted from, not a later read: if another call changed the
    # manifest in between, the revise is refused as stale instead of writing the older text over the newer one.
    guards["expected_manifest_hash"] = drafted_from
    why = f"Connect {row.label} so new items can be refreshed into this collection"
    try:
        # The guards are arguments, so the key covers them: a revise after the manifest changed is a new step.
        _invoke("record_memory", vault_root, f"{key}:{drafted_from[:16]}", action="revise", collection=collection_id,
                manifest_text=revised, why=why, saved=f"connected the collection to {row.label}", **guards)
    except OpError as refusal:
        if _saved(vault_root, collection_id)[2] != drafted_from:
            raise _refuse("CONNECTED_SOURCE_COLLECTION_CHANGED",
                          "The collection changed while it was being connected, so this refresh did not change it.",
                          "Refresh again; the next refresh reads the collection as it is now.",
                          collection=collection_id, cause=refusal.code) from refusal
        raise


def _cursor_value(value: Any, per_second: int) -> int | float | None:
    """A cursor value that can order and bound items: a finite number that names an instant, else None.

    The importer refuses the others (a bool, text, NaN, an infinity, a time outside the calendar), so they are left
    for its skip policy and never compared, hashed or converted here.
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    # Every int is finite; math.isfinite would convert one beyond a float and raise (as the importer's `_finite`).
    if type(value) is float and not math.isfinite(value):
        return None
    try:
        dt.datetime.fromtimestamp(value / per_second, dt.UTC)
    except (OverflowError, ValueError, OSError):
        return None
    return value


#: How far past now a listen's own time may be and still move the cursor: a device clock a little fast is common.
#: A time further ahead (a clock set years off) would pass every real listen, so it never bounds a fetch or the cursor.
FUTURE_SKEW_SECONDS = 86_400


def _not_future(value: int | float, row: connected_sources.Provider) -> bool:
    return value / row.cursor.per_second <= time.time() + FUTURE_SKEW_SECONDS


def _order(value: Any, per_second: int) -> tuple[int, int | float]:
    # Items without a usable cursor go last, after every valid item in time order; the importer skips and counts them.
    number = _cursor_value(value, per_second)
    return (0, number) if number is not None else (1, 0)


def _document(row: connected_sources.Provider, items: Sequence[Mapping[str, Any]]) -> bytes:
    """The fetched items, oldest first, each once: the file that a refresh keeps and imports.

    An import commits a prefix of its file. Oldest first, a stopped import leaves every fetched item older than the
    newest stored one stored, so the next refresh's cursor passes no item it missed. Pages arrive newest first.
    """
    seen, ordered = set(), []
    for item in sorted(items, key=lambda item: _order(_at(item, row.cursor.item), row.cursor.per_second)):
        text = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:  # a lone surrogate the provider escaped: keep the item, escaped as it came
            text = json.dumps(item, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if text not in seen:  # a refetched tie across a page boundary
            seen.add(text)
            ordered.append(text)
    return ('{"items":[' + ",".join(ordered) + "]}").encode("utf-8")


def _storable(item: Mapping[str, Any]) -> bool:
    """Whether strict JSON can hold the item. The importer reads its file strictly, so one NaN or infinity anywhere
    would fail the whole import; such an item is left out of the file and counted instead."""
    try:
        json.dumps(item, allow_nan=False)
    except ValueError:
        return False
    return True


def _preserve(vault_root: Path, row: connected_sources.Provider, account: str, document: bytes, newest: Any,
              key: str) -> str:
    # Every part of the name comes from the content, so a resend of the same fetch sends the same arguments.
    stamp = (dt.datetime.fromtimestamp(newest / row.cursor.per_second, dt.UTC).strftime("%Y-%m-%dT%H%M%SZ")
             if isinstance(newest, (int, float)) else "undated")
    slug = _SLUG.sub("-", account.lower()).strip("-")[:40] or "account"
    digest = hashlib.sha256(document).hexdigest()
    filename = f"{stamp}-{slug}-{digest[:8]}.json"
    # State-derived, as create and revise are: a resend from another client, or after the idempotency receipt lapsed,
    # finds the file an earlier attempt kept instead of a refusal of its taken name. Other bytes there still refuse.
    stored = preserve.stored_artifact(vault_root, scope=EVIDENCE_SCOPE, category=row.key, filename=filename,
                                      sha256=digest)
    if stored is not None:
        return stored.path
    artifact, _protected = preserve.evidence_artifact(vault_root, scope=EVIDENCE_SCOPE, category=row.key,
                                                      filename=filename)
    taken = preserve.taken_name_refusal(vault_root, artifact)
    if taken is not None and taken.code == "ARTIFACT_EXISTS":  # The save below refuses a protected folder itself.
        # A hand edit or a sync conflict changed the file; Evidence is append-only, so only the person can free the name.
        where = artifact.relative_to(vault_root).as_posix()
        raise _refuse("ARTIFACT_EXISTS",
                      f"The Evidence file {where} that keeps these {row.label} items already exists with other content "
                      "or without its page, so the new items were not saved.",
                      f"Move {where}, and the page of the same name beside it, out of that folder; then refresh again "
                      "to keep the items in a new copy.", path=where)
    kept = _invoke(
        "preserve_evidence", vault_root, f"{key}:preserve", scope=EVIDENCE_SCOPE, category=row.key,
        filename=filename, content=document.decode("utf-8"),
        description=f"{row.label} items for the account {account}, oldest first, as a refresh fetched them.",
        saved=f"kept the fetched items in the Evidence file {filename}")
    return kept["path"]


#: The refusals a collection gives while its create is still publishing; a fresh call sees it once it is served.
# nosemgrep: ep-word-set -- closed refusal codes of the collection store, not vocabulary.
_PUBLISHING = frozenset({"COLLECTION_NOT_FOUND", "COLLECTION_STORE_BUSY", "IMPORT_UNAVAILABLE", "QUERY_UNAVAILABLE"})


def _start(vault_root: Path, connected: _Connected, row: connected_sources.Provider, source_ref: str,
           key: str) -> Mapping[str, Any]:
    job = _start_once(vault_root, connected, row, source_ref, f"{key}:import")
    for restarts in range(MAX_IMPORT_RESTARTS + 1):
        # A resend replays the start's first reply, and a job runs between requests, so its state is read now.
        job = _current(vault_root, connected, job)
        # `spent`: this is the chain's last job, so no refresh of this fetch starts another.
        if job.get("state") != "failed" or restarts == MAX_IMPORT_RESTARTS:
            return {**job, "spent": restarts == MAX_IMPORT_RESTARTS}
        # The importer starts a new job for a file whose last job failed; a key of its own keeps the resend apart.
        job = _start_once(vault_root, connected, row, source_ref, f"{key}:import:after:{job.get('continuation')}")
    raise AssertionError("unreachable")


def _current(vault_root: Path, connected: _Connected, job: Mapping[str, Any]) -> Mapping[str, Any]:
    if not job.get("continuation"):
        return job
    return _read(vault_root, action="import", collection=connected.collection_id,
                 import_request={"mode": "status", "continuation": job["continuation"]})


def _wait_until(seconds: float) -> float:
    """A wait's deadline: `seconds` from now, cut to what the call's request budget leaves for the reply."""
    budget = request_budget.current()
    if budget is not None:
        seconds = min(seconds, max(0.0, budget.remaining() - REPLY_RESERVE_SECONDS))
    return time.monotonic() + seconds


def _start_once(vault_root: Path, connected: _Connected, row: connected_sources.Provider, source_ref: str,
                key: str) -> Mapping[str, Any]:
    deadline = _wait_until(SERVED_WAIT_SECONDS)
    for attempt in range(1_000):
        try:
            # Each attempt has its own key, so a refused attempt and a later one are never confused in the receipts.
            return _invoke("record_memory", vault_root, f"{key}:import:{attempt}", action="import",
                           collection=connected.collection_id,
                           import_request={"mode": "start", "source_ref": source_ref, "mapping": row.key},
                           saved=f"started the import of {source_ref}")
        except OpError as error:
            if error.code not in _PUBLISHING or time.monotonic() > deadline:
                raise
        time.sleep(0.25)
    raise AssertionError("unreachable")


def _read(vault_root: Path, **arguments: Any) -> Any:
    """A read through the dispatcher, so it takes its own preflight and sees what this call's writes committed.

    This outer call's own preflight predates them: a collection it created is not yet among the ones it can read.
    """
    from . import write_intake, writer_lease
    from .collection_store import ownership

    with ownership.outside_read_scope():
        return writer_lease.invoke_command(write_intake.command_named("record_memory"), vault_root, **arguments)


def _settled(vault_root: Path, connected: _Connected, job: Mapping[str, Any]) -> Mapping[str, Any]:
    deadline = _wait_until(IMPORT_WAIT_SECONDS)
    status = job
    while status.get("state") == "running" and time.monotonic() < deadline:
        time.sleep(0.25)
        status = _read(vault_root, action="import", collection=connected.collection_id,
                       import_request={"mode": "status", "continuation": job["continuation"]})
    return status


# --- The call -------------------------------------------------------------------------------------------------------


#: What this refresh's saves said of a list that was missing (`needed_pages.notices`).
_NOTICES: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar("source_refresh_notices", default=())
#: What this refresh's committed writes keep, so a reply that a later step stops says truly what was saved.
_SAVED: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar("source_refresh_saved", default=())
SCHEDULE_OFF = "schedule_off"
#: The outcomes that count as a successful refresh: the run state's last success, and a schedule's failures reset.
SUCCEEDED = frozenset({REFRESHED, IMPORTING, UP_TO_DATE})  # nosemgrep: ep-word-set -- this module's own outcomes
#: Another refresh of the connection holds its lock.
REFRESH_RUNNING = "CONNECTED_SOURCE_REFRESH_RUNNING"


def busy(reply: Mapping[str, Any]) -> bool:
    """Whether a `retry_later` reply means Evermatter was busy (a store, an index or another refresh), not the provider."""
    diagnostics = reply.get("diagnostics") if isinstance(reply.get("diagnostics"), Mapping) else {}
    return diagnostics.get("cause") is not None or diagnostics.get("newest_read") == "not_served"


def _again(seconds: int) -> str:
    """When to refresh again, in words, from the reply's own `retry_after_seconds`, so the two never disagree."""
    if seconds % 60:
        return "in a second" if seconds == 1 else f"in {seconds} seconds"
    return "in a minute" if seconds == 60 else f"in {seconds // 60} minutes"


def provider_waits(reply: Mapping[str, Any]) -> bool:
    """Whether a reply stopped because the provider asked to wait (`retry_after_seconds`)."""
    diagnostics = reply.get("diagnostics") if isinstance(reply.get("diagnostics"), Mapping) else {}
    return diagnostics.get("stopped") == "rate_limited"


@dataclass
class _Run:
    """What one refresh did, for the connection's host-local run state (`source_runs.record_run`)."""

    attempted_at: str
    collection_id: str | None = None
    manifest_path: str | None = None
    fetched: int | None = None
    kept: int | None = None
    inserted: int | None = None
    updated: int | None = None
    skipped: int | None = None
    count_read: bool = False
    provider_count: int | None = None
    provider_oldest: int | None = None
    #: Items no file can hold, seen for the first time: counted as skipped once.
    unstorable: int = 0
    import_ref: str | None = None
    import_rejected: int | None = None
    import_pending: dict[str, Any] | None = None
    settled: list[str] = field(default_factory=list)
    settled_tallies: dict[str, int] = field(default_factory=dict)
    #: The time range, `{from, to}` in unix seconds, whose plays still wait for duplicate marking; None for none.
    sweep: dict[str, int] | None = None
    #: Where the next read of the export imports starts (`_settle_exports`).
    exports: dict[str, Any] | None = None


def refresh(vault_root: Path, connection: Any, schedule: Any = None) -> dict[str, Any]:
    """Fetch the connected source's new items into its collection, and turn its schedule on or off; see the docstring."""
    from . import write_intake
    from .collection_store import ownership
    from .governance.principal import effective_principal, request_scope

    row = _row(connection)
    cadence = source_schedule.parse(schedule, row) if schedule is not None else None
    connected_sources.available(row)
    connected_sources.require_owner(vault_root, row)
    if ownership.file_only(vault_root):
        # The importer runs only on a store collection, so a fetch here would keep pages that nothing can import.
        if connected_sources.through_broker():
            raise _refuse(NEEDS_STORE,
                          f"{row.label} can start once Evermatter has moved this vault to its new storage; nothing was "
                          "fetched or saved.", "The person has nothing to do for the move. After it, they connect "
                          f"{row.label} in Home: {cloud_address.HOME_URL}", provider=row.key)
        raise _refuse(NEEDS_STORE,
                      f"This vault keeps its collections as files, so {row.label} cannot refresh into it; nothing "
                      "was fetched.", "Add the items as rows one at a time instead.", provider=row.key)
    principal = effective_principal()
    owner = None
    if cadence is not None and cadence is not source_schedule.OFF:
        # A schedule runs later as this caller, so only a caller whose authority may be replayed can turn one on.
        owner = write_intake.principal_record(principal)
        if owner is None:
            raise _refuse("CONNECTED_SOURCE_OWNER_ONLY",
                          f"Only the owner, calling directly, can turn on a schedule for {row.label}; nothing was saved.",
                          "Ask the owner to turn the schedule on from their own connection.", provider=row.key)
    # This call's writes can create a collection, so no read in it rests on the ownership proof that the dispatcher
    # took before the body: each read proves ownership itself, as a direct call does, and the reply is released on a
    # proof taken after the writes.
    # Bind the same caller to every nested dispatch, including the restrictive default for an unbound call.
    token, noticed = _SAVED.set(()), _NOTICES.set(())
    try:
        with request_scope(principal), ownership.outside_read_scope():
            if cadence is source_schedule.OFF:
                source_schedule.turn_off(vault_root, row.key)
                reply: dict[str, Any] = {
                    "outcome": SCHEDULE_OFF, "saved_to_vault": False, "more_available": False,
                    "message": f"{row.label} no longer refreshes on a schedule; nothing was fetched.",
                    "diagnostics": {"provider": row.key}}
            elif connected_sources.through_broker():
                reply = _on_cloud(vault_root, row, connection, schedule, cadence, owner)
            else:
                # One refresh of a connection at a time, asked for or scheduled, so no item is kept twice.
                with source_runs.refreshing(vault_root, row.key) as held:
                    reply = _recorded(vault_root, row, connection) if held else _running(row)
                if cadence is not None:
                    _schedule(vault_root, row, reply, cadence, owner)
            reply = _covered(vault_root, row, reply)
            if notices := _NOTICES.get():
                reply = {**reply, "warnings": [*(reply.get("warnings") or ()), *notices]}
            return reply
    finally:
        _SAVED.reset(token)
        _NOTICES.reset(noticed)


def _running(row: connected_sources.Provider) -> dict[str, Any]:
    return {"outcome": RETRY_LATER, "saved_to_vault": False, "more_available": True,
            "retry_after_seconds": WORK_RETRY_SECONDS,
            "message": f"Another refresh of {row.label} is running now, so this one fetched and saved nothing. "
                       f"Refresh again {_again(WORK_RETRY_SECONDS)}.",
            "diagnostics": {"provider": row.key, "cause": REFRESH_RUNNING}}


# --- On Cloud ---------------------------------------------------------------------------------------------------------


def _not_connected(row: connected_sources.Provider) -> OpError:
    return _refuse(NOT_CONNECTED, f"{row.label} is not connected for this vault, so nothing was fetched.",
                   f"The person connects it in Home: {cloud_address.HOME_URL} If Home does not offer {row.label}, it is "
                   "not available for this account yet.", provider=row.key,
                   connect_at=cloud_address.HOME_URL)


def _soon(seconds: int) -> str:
    """A wait in words, never shorter than the wait itself."""
    return _again(seconds if seconds < 60 else math.ceil(seconds / 60) * 60)


def _held(row: connected_sources.Provider, cause: str | None, wait_seconds: int, **diagnostics: Any) -> dict[str, Any]:
    """The reply of a refresh that the platform held back before it fetched anything."""
    why = (f"{row.label} takes only so many requests at a time, and this vault's turn is not here yet"
           if cause == cloud_source_transport.WAIT_TURN
           else f"Evermatter could not check the {row.label} connection just now")
    return {"outcome": RETRY_LATER, "saved_to_vault": False, "more_available": True,
            "retry_after_seconds": wait_seconds,
            "message": f"{why}, so nothing was fetched or saved. Refresh again {_soon(wait_seconds)}.",
            "diagnostics": {"provider": row.key, **diagnostics, "stopped": HELD, "waits_for": cause}}


def _on_cloud(vault_root: Path, row: connected_sources.Provider, connection: Mapping[str, Any], schedule: Any,
              cadence: int | None, owner: Mapping[str, Any] | None) -> dict[str, Any]:
    """The call on a Cloud cell: for a live connection it saves a schedule and answers, or it refreshes now."""
    try:
        identifier = source_schedule.run_connection()
        asked = identifier is None
        if asked:
            identifier = cloud_source_transport.arrived()
        if cadence is not None:
            return _scheduled(vault_root, row, connection, schedule, cadence, owner, identifier)
    except cloud_source_transport.Waits as wait:
        return _held(row, wait.cause, wait.wait_seconds)
    if not identifier:
        raise _not_connected(row)
    if asked:
        source_schedule.renew(vault_root, row.key, identifier)
    with source_runs.refreshing(vault_root, row.key) as held:
        return _recorded(vault_root, row, connection, _Link(identifier)) if held else _running(row)


def _scheduled(vault_root: Path, row: connected_sources.Provider, connection: Mapping[str, Any],
               schedule: Mapping[str, Any], cadence: int, owner: Mapping[str, Any] | None,
               identifier: str | None) -> dict[str, Any]:
    """Save the connection with a schedule that is due now, and answer before any fetch.

    Home shows "connected" on this answer, so each reason why no item could ever arrive refuses here and saves nothing.
    The same call again replaces the schedule by an equal one, so Home may send it at any time.
    """
    from . import write_intake

    try:
        connected, titled = _served(vault_root, lambda: _lookup(vault_root, row))
        target = _candidate(row, titled) if connected is None else None
        front = _saved(vault_root, target["collection_id"])[0] if target is not None else None
    except OpError as refusal:
        if refusal.code not in write_intake.ACCEPTED_REFUSALS:
            raise
        return {"outcome": RETRY_LATER, "saved_to_vault": False, "more_available": True,
                "retry_after_seconds": BUSY_RETRY_SECONDS,
                "message": "Evermatter was busy, so the schedule was not saved. Send it again "
                           f"{_again(BUSY_RETRY_SECONDS)}.",
                "diagnostics": {"provider": row.key, "cause": refusal.code}}
    if not identifier:
        raise _not_connected(row)
    # When the broker cannot tell, this waits too and saves nothing: a schedule for another account or for a source that is
    # off would show as connected in Home and never fetch.
    live = _look_up(row, identifier)
    _agreed(row, live, connection.get("account"), connected)
    if target is not None:
        _adoptable(row, live.account, front, target)
    if schedule.get("every") is None:
        # Home sends no cadence: "start again" keeps the one that the person chose.
        cadence = max(source_schedule.cadence_seconds(vault_root, row.key), source_schedule.cadences(row)[1])
    shown = source_schedule.turn_on(vault_root, row.key, cadence, owner, write_intake.surface_record(), identifier)
    then = ("Scheduled refreshes are turned off on this service at the moment, so nothing is fetched yet."
            if shown.get("held") else
            f"The newest items arrive within a few minutes, and new ones every {shown['every']}.")
    return {"outcome": SCHEDULED, "saved_to_vault": False, "more_available": False,
            "message": f"{row.label} is connected and its schedule is saved. {then}", "schedule": shown,
            "diagnostics": {"provider": row.key}}


def _look_up(row: connected_sources.Provider, identifier: str) -> cloud_source_transport.Live:
    try:
        return cloud_source_transport.look_up(row.key, identifier, seconds=LOOK_UP_SECONDS)
    except cloud_source_transport.NotLive:
        raise _not_connected(row) from None
    except cloud_source_transport.SwitchedOff:
        raise connected_sources.off(row) from None


def _agreed(row: connected_sources.Provider, live: cloud_source_transport.Live, named: str | None,
            connected: _Connected | None) -> None:
    """Refuse when the call or the collection names another account than the connection.

    The collection may still hold the earlier name of the account, once the person has confirmed the new one in Home.
    """
    if named is not None and not row.same_account(named, live.account):
        raise _account_changed(row, connected.collection_id if connected is not None else None)
    if connected is not None and not any(
            row.same_account(connected.account, name) for name in (live.account, live.earlier_account)):
        raise _account_changed(row, connected.collection_id)


def _renamed(vault_root: Path, row: connected_sources.Provider, connected: _Connected, account: str) -> _Connected:
    """The connected collection under the account's name as the provider spells it now: a new name that the person
    confirmed in Home, or the same name in another letter case. Its rows stay."""
    front, text, drafted_from = _saved(vault_root, connected.collection_id)
    spec = {**front[automatic_collection.IMPORTS_KEY][row.key], "connection": {"provider": row.key, "account": account}}
    _revise(vault_root, row, connected.collection_id, automatic_collection.with_saved_import(text, row.key, spec),
            drafted_from, f"source-refresh:{row.key}:{account}:rename")
    return replace(connected, account=account)


def _with_expiry(row: connected_sources.Provider, link: _Link | None, reply: dict[str, Any]) -> dict[str, Any]:
    """The reply with the day on which the connection runs out, from `EXPIRY_NOTICE_SECONDS` before it."""
    ends = _seconds(link.live.expires_at) if link is not None and link.live is not None else None
    if ends is not None and ends - time.time() <= EXPIRY_NOTICE_SECONDS:
        reply["message"] += (f" The {row.label} connection runs out on {_iso(ends)[:10]}. The person can connect it "
                             f"again before then, in Home: {cloud_address.HOME_URL}")
    return reply


def _recorded(vault_root: Path, row: connected_sources.Provider, connection: Mapping[str, Any],
              link: _Link | None = None) -> dict[str, Any]:
    """Run the refresh and record what it did in the connection's run state, a refusal included."""
    from . import write_intake

    state = source_runs.run_state(vault_root, row.key)
    run = _Run(source_runs.now(), exports=state.get("exports"))
    if isinstance(waiting := state.get("sweep"), Mapping):
        _widen(run, waiting.get("from"), waiting.get("to"))
    _settle_pending(vault_root, row, run)
    _settle_exports(vault_root, row, run, state.get("collection_id"))
    try:
        reply = _with_expiry(row, link, _refresh(vault_root, row, connection, run, link))
    except OpError as refusal:
        if refusal.code not in write_intake.ACCEPTED_REFUSALS:
            _record(vault_root, row, run, None, refusal.code)
            if not (done := _SAVED.get()):
                raise
            # The refusal speaks for its own step; the caller also needs what the steps before it kept.
            raise OpError(refusal.code, f"{refusal.message.rstrip('.')}. Before it stopped, this refresh "
                          f"{_listed(done)}; that stays saved.{''.join(f' {said}' for said in _NOTICES.get())}", refusal.remediation,
                          details={**refusal.details, "committed": True}) from refusal
        # A busy store refused a step with nothing of that step committed; a resend repeats the steps by their keys.
        reply = {"outcome": RETRY_LATER, "saved_to_vault": bool(_SAVED.get()), "more_available": True,
                 "retry_after_seconds": BUSY_RETRY_SECONDS,
                 "message": f"Evermatter was busy saving, so this refresh stopped part-way. Refresh again "
                            f"{_again(BUSY_RETRY_SECONDS)} to finish; steps already done are kept.",
                 "diagnostics": {"provider": row.key, "cause": refusal.code}}
    if not busy(reply):
        _mark_duplicates(vault_root, row, run, reply)
    diagnostics = reply.get("diagnostics") or {}
    _record(vault_root, row, run, reply, diagnostics.get("code") or diagnostics.get("cause"))
    return reply


def _listed(clauses: Sequence[str]) -> str:
    return clauses[0] if len(clauses) == 1 else f"{', '.join(clauses[:-1])} and {clauses[-1]}"


def _record(vault_root: Path, row: connected_sources.Provider, run: _Run, reply: Mapping[str, Any] | None,
            error: str | None) -> None:
    outcome = reply.get("outcome") if reply is not None else "refused"
    try:
        source_runs.record_run(vault_root, row.key, {
            **{name: getattr(run, name) for name in run.__dataclass_fields__},
            "outcome": outcome, "error": error, "succeeded": outcome in SUCCEEDED})
    except OSError:
        # The refresh stands; only its coverage misses this run.
        import logging

        logging.getLogger(__name__).warning("the run state of %s was not recorded", row.key, exc_info=True)


def _settle_pending(vault_root: Path, row: connected_sources.Provider, run: _Run) -> None:
    """Read the skip tallies of imports that were still running when an earlier refresh answered."""
    for entry in source_runs.run_state(vault_root, row.key).get("pending") or ():
        if not isinstance(entry, Mapping) or not entry.get("continuation") or not entry.get("collection_id"):
            continue
        try:
            status = _read(vault_root, action="import", collection=entry["collection_id"],
                           import_request={"mode": "status", "continuation": entry["continuation"]})
        except OpError:
            continue  # read again on a later refresh
        if status.get("state") == "running":
            continue
        run.settled.append(entry["continuation"])
        _widen(run, entry.get("lower"), entry.get("upper"))
        rejected = (status.get("rows") or {}).get("rejected") if isinstance(status.get("rows"), Mapping) else None
        if isinstance(rejected, int) and entry.get("source_ref"):
            run.settled_tallies[entry["source_ref"]] = rejected


# --- Export imports and duplicate plays ------------------------------------------------------------------------------


#: How long a scheduled refresh marks duplicate plays after its own work; the next run goes on from where it stopped.
MARK_SECONDS = 10.0
#: The marking budget of a refresh that a person or agent waits on: the sweep goes on, and the schedule does the bulk.
ASKED_MARK_SECONDS = 0.5
#: The time range that one marking step reads, so each read is a bounded set of pages on the cursor index.
MARK_STEP_SECONDS = 7 * 86_400
#: The most export import jobs one refresh reads; the next refresh reads on from the oldest unread.
EXPORT_JOBS = 64
#: How long before a read a job's row may have been stamped yet not committed: a read moves its start no later than
#: this, and the jobs it reads again are in `done`.
EXPORT_COMMIT_MARGIN_SECONDS = 86_400


def _widen(run: _Run, lower: Any, upper: Any) -> None:
    """Add a time range, in whole unix seconds, to the range whose plays wait for duplicate marking."""
    if type(lower) is not int or type(upper) is not int or lower > upper:
        return
    if run.sweep is not None:
        lower, upper = min(run.sweep["from"], lower), max(run.sweep["to"], upper)
    run.sweep = {"from": lower, "to": upper}


def _settle_exports(vault_root: Path, row: connected_sources.Provider, run: _Run, collection_id: Any) -> None:
    """Read the export imports of the connected collection since the last read.

    A person starts an export import with `records.import` under any login, and an import calls nothing back when it
    stops, so each refresh reads the jobs here; a scheduled refresh reads them within one cadence. Each job's
    rejected rows join the cumulative skipped count once (`source_runs.count_skipped`). A job that stopped for good
    queues the stored range for duplicate marking. A job still able to add rows (running, or paused until continued)
    is kept in `open` and read again by its key, so the range read moves on past it.
    """
    if row.export_spec is None or not isinstance(collection_id, str):
        return
    read = run.exports if isinstance(run.exports, Mapping) else {}
    done = {name: at for name, at in (read.get("done") or {}).items() if isinstance(at, str)}
    waiting = [name for name in read.get("open") or () if isinstance(name, str)]
    floor = importer.stamp_at(time.time() - EXPORT_COMMIT_MARGIN_SECONDS)

    def jobs_read() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return (importer.saved_import_jobs(vault_root, collection_id, row.export_spec["name"],
                                           since=read.get("since"), limit=EXPORT_JOBS),
                importer.saved_import_jobs_named(vault_root, collection_id, waiting))

    try:
        scanned, named = _served(vault_root, jobs_read)
    except Exception:  # noqa: BLE001 - the jobs are read again by the next refresh; this one stands
        import logging

        logging.getLogger(__name__).warning("the export imports of %s were not read", row.key, exc_info=True)
        return
    # Each open job is one key read: a job a person started and has neither finished nor cancelled.
    still_open = []
    for job in {job["continuation"]: job for job in (*named, *scanned)}.values():
        if job["continuation"] in done:
            continue
        if isinstance(job["rejected"], int):
            run.settled_tallies[job["source_ref"]] = job["rejected"]
        if not job["stopped"]:
            still_open.append(job["continuation"])
            continue
        try:
            oldest, newest = _edge(vault_root, collection_id, row, "asc", True), _edge(vault_root, collection_id, row,
                                                                                       "desc", True)
        except OpError:
            still_open.append(job["continuation"])  # its range is queued by the next refresh
            continue
        _widen(run, oldest, newest)
        done[job["continuation"]] = job["created_at"]
    # The next range read starts at the newest job read, which stays in `done`, or at the margin when that is later:
    # every refresh adds a job, and a read from the newest export job would walk each one since. A full page reads on
    # from its newest job instead, so no job is passed unread.
    newest = max((job["created_at"] for job in scanned), default=read.get("since"))
    since = newest if len(scanned) >= EXPORT_JOBS else max((at for at in (newest, floor) if isinstance(at, str)),
                                                           default=None)
    run.exports = {"since": since, "open": sorted(still_open),
                   "done": {name: at for name, at in done.items() if since is None or at >= since}}


def _sweep_rows(vault_root: Path, collection_id: str, row: connected_sources.Provider, lower: int,
                upper: int) -> list[Mapping[str, Any]]:
    """The stored rows whose time is within [lower, upper] seconds, on the cursor index, a page at a time.

    Each row holds its item key and the fields that matching reads.
    """
    from .query_engine import ir

    spec, field = row.duplicates, row.cursor.field
    read = {ir.ITEM_KEY_FIELD, field, *row.item_schema["natural_key"], spec.client, spec.recording, *spec.text,
            spec.counted, spec.of}
    query: dict[str, Any] = {
        "where": {"field": field, "op": "between", "value": {"lower": _instant(lower), "upper": _instant(upper)}},
        "select": sorted(read), "order_by": [{"field": field, "direction": "desc"}], "page": {"limit": 1000}}
    rows: list[Mapping[str, Any]] = []
    while True:
        reply = _query(vault_root, collection_id, query)
        rows.extend(reply.get("rows") or ())
        if not (after := reply.get("next_cursor")):
            return rows
        query["page"] = {"limit": 1000, "after": after}


def _row_guards(vault_root: Path, collection_id: str, key: str) -> tuple[str, str] | None:
    """The container hash and row version that an update of row `key` must carry, or None with no store writer here.

    Two point reads on the store's keys. A keyed query filters rows and an id binds through a head map that a
    collection over 100,000 rows does not keep, so both walk a large history and stop at the query cost limit.
    The update itself checks the guards and the caller's authority again.
    """
    from .collection_store import preview

    def read() -> tuple[str, str] | None:
        writer = preview.bound_writer(vault_root)
        return None if writer is None else writer.current_guards(collection_id, key)

    return _served(vault_root, read)


def _natural_order(row: connected_sources.Provider) -> Callable[[Mapping[str, Any]], tuple]:
    """A stored row's natural key as a comparable tuple: a datetime part by its instant, a number by its value."""
    declared = row.item_schema["fields"]

    def part(name: str, value: Any) -> Any:
        kind = declared[name].get("type")
        if kind == "datetime":
            return _seconds(value) or 0
        if kind in ("integer", "number"):  # nosemgrep: ep-word-set -- the schema's own numeric field types
            return value if isinstance(value, (int, float)) else 0
        return "" if value is None else str(value)

    return lambda stored: tuple(part(name, stored.get(name)) for name in row.item_schema["natural_key"])


def _mark_duplicates(vault_root: Path, row: connected_sources.Provider, run: _Run, reply: dict[str, Any]) -> None:
    """Mark the plays in the waiting range that two submission paths reported (design D6), for up to MARK_SECONDS
    on a scheduled run and ASKED_MARK_SECONDS on a refresh that someone waits on.

    The range is read oldest first, a step of MARK_STEP_SECONDS at a time with two windows on each side, so every
    match of a row in the step and every earlier mark around it are seen. Each mark is one keyed update of the
    duplicate row, written in time order. When time runs out or the store is busy, the rest of the range waits in
    the run state for the next refresh. A mark that is refused for another reason is counted, and the range moves on.
    """
    from . import write_intake
    from .query_engine import ir

    spec, collection_id = row.duplicates, run.collection_id
    if spec is None or run.sweep is None or not collection_id:
        return
    from . import foreground_priority

    deadline = _wait_until(MARK_SECONDS if foreground_priority.in_bulk() else ASKED_MARK_SECONDS)
    window, order = spec.window_seconds, _natural_order(row)

    def at(stored: Mapping[str, Any]) -> int | None:
        return _seconds(stored.get(row.cursor.field))

    marked = failed = 0
    refused: str | None = None  # the first refusal's code, so a failed mark is not only a count
    start, end = run.sweep["from"], run.sweep["to"]
    while start <= end and time.monotonic() < deadline:
        last = min(start + MARK_STEP_SECONDS - 1, end)
        try:
            rows = _sweep_rows(vault_root, collection_id, row, start - 2 * window, last + 2 * window)
        except OpError:
            break  # a busy store, an index still being built: the next refresh reads the range again
        rows = [stored for stored in rows if at(stored) is not None and isinstance(stored.get(ir.ITEM_KEY_FIELD), str)]
        matched = source_duplicates.pairs(
            spec, rows, key=ir.ITEM_KEY_FIELD, at=at, order=order,
            eligible=lambda stored, lower=start, upper=last: lower - window <= at(stored) <= upper + window,
            anchored=lambda stored, lower=start, upper=last: lower <= at(stored) <= upper)
        stopped = None
        for counted, duplicate in matched:
            if time.monotonic() >= deadline:
                stopped = at(duplicate)
                break
            key = duplicate[ir.ITEM_KEY_FIELD]
            try:
                # A range query carries no row version, so the guards an update takes are read by the row's key.
                if (guards := _row_guards(vault_root, collection_id, key)) is None:
                    stopped = at(duplicate)  # no store writer serves this process now: the range waits
                    break
                container, version = guards
                _invoke("record_memory", vault_root, f"source-duplicate:{row.key}:{key}:{version}", action="update",
                        collection=collection_id, item_key=key, expected_item_version=version,
                        expected_container_hash=container,
                        changes={spec.counted: False, spec.of: counted[ir.ITEM_KEY_FIELD]},
                        why=f"Mark a {row.label} play that a second submission path reported again",
                        saved="marked plays that a second app reported as repeats")
                marked += 1
            except OpError as refusal:
                if refusal.code in write_intake.ACCEPTED_REFUSALS:
                    stopped = at(duplicate)
                    break
                failed += 1
                refused = refused or refusal.code
            except structured_collections.CollectionError as missing:  # the row went between the read and the mark
                failed += 1
                refused = refused or missing.code
        if stopped is not None:
            start = stopped
            break
        start = last + 1
    run.sweep = {"from": start, "to": end} if start <= end else None
    if marked or failed or run.sweep is not None:
        reply.setdefault("diagnostics", {})["duplicates"] = {
            "marked": marked, **({"failed": failed, "first_refusal": refused} if failed else {}),
            **({"waiting_from": _instant(start)} if run.sweep is not None else {})}
    if marked:
        reply["saved_to_vault"] = True
        reply["message"] += f" Plays that two apps both reported now count once ({marked} marked)."


def _schedule(vault_root: Path, row: connected_sources.Provider, reply: dict[str, Any], cadence: int,
              owner: Mapping[str, Any] | None) -> None:
    """Save the schedule after the refresh that turned it on, once the connection exists."""
    from . import write_intake

    connected = reply.get("collection") is not None or source_runs.run_state(vault_root, row.key).get("collection_id")
    if not connected or owner is None:
        reply["message"] += (f" The schedule was not saved, because {row.label} is not connected yet; send it again "
                             "after a refresh connects it.")
        return
    shown = source_schedule.turn_on(vault_root, row.key, cadence, owner, write_intake.surface_record())
    if shown.get("held"):
        reply["message"] += (f" The schedule of every {shown['every']} is saved, but scheduled refreshes are turned "
                             "off on this service.")
    else:
        reply["message"] += f" {row.label} now refreshes every {shown['every']}; the next run is at {shown['next_run']}."
        if not source_schedule.running_here(vault_root):
            reply["message"] += (" This server process runs no scheduled refreshes: they run while the personal "
                                 "Evermatter service runs.")


def _refresh(vault_root: Path, row: connected_sources.Provider, connection: Mapping[str, Any],
             run: _Run, link: _Link | None = None) -> dict[str, Any]:
    connected, titled = _served(vault_root, lambda: _lookup(vault_root, row))
    first = connected is None
    account = connection.get("account")
    if link is not None:
        try:
            link.live = _look_up(row, link.identifier)
        except cloud_source_transport.Waits as wait:
            return _held(row, wait.cause, wait.wait_seconds)
        _agreed(row, link.live, account, connected)
        account = link.live.account
        if connected is not None and connected.account != account:
            connected = _renamed(vault_root, row, connected, account)
    if connected is not None:
        if account is not None and not row.same_account(account, connected.account):
            raise _account_changed(row, connected.collection_id)
        account, target = connected.account, {"collection_id": connected.collection_id}
        run.collection_id, run.manifest_path = connected.collection_id, connected.manifest_path
    else:
        if account is None:
            raise _refuse("CONNECTED_SOURCE_ACCOUNT_NEEDED", f"{row.label} is not connected yet.",
                          f"Ask the person for their {row.account} and send it as connection.account.")
        target = _candidate(row, titled)
    key = f"source-refresh:{row.key}:{account}"
    if connected is not None and not connected.complete:
        _complete(vault_root, row, connected, key)
    newest = _newest(vault_root, target["collection_id"], row) if target is not None else None
    if newest is NOT_READY and connected is not None:
        return {"outcome": RETRY_LATER, "saved_to_vault": False, "account": account, "more_available": True,
                # The refusal can mean an index still being built or a busy store, so the sentence names no cause.
                "message": "Evermatter could not read this collection quickly enough just now; refresh again "
                           f"{_again(WORK_RETRY_SECONDS)}. Nothing was fetched or saved.",
                "retry_after_seconds": WORK_RETRY_SECONDS,
                "diagnostics": {"provider": row.key, "collection": connected.collection_id,
                                "newest_read": "not_served"}}
    lower = None if newest in (None, NOT_READY) else (newest - row.overlap_seconds) * row.cursor.per_second
    fetched = _fetch(row, account, lower, link)
    run.fetched, run.count_read = len(fetched.items), fetched.count_read
    run.provider_count, run.provider_oldest = fetched.provider_count, fetched.provider_oldest
    storable = [item for item in fetched.items if _storable(item)]
    seen = source_runs.invalid_digests(vault_root, row.key)
    unkept = [digest for item in fetched.items if not _storable(item)
              if (digest := source_runs.digest(item)) not in seen]
    # No file can hold such an item, so it is counted as skipped the first time it is fetched, and never again.
    source_runs.add_invalid(vault_root, row.key, unkept)
    run.unstorable = run.skipped = len(unkept)
    diagnostics: dict[str, Any] = {"provider": row.key, "requests": fetched.requests, "pages": fetched.pages,
                                   "items": len(fetched.items), "stopped": fetched.stopped,
                                   **({"unkept": len(unkept)} if unkept else {})}
    if not fetched.pages and fetched.stopped == HELD:
        return {**_held(row, fetched.waits_for, fetched.wait_seconds, **diagnostics), "account": account}
    if not fetched.pages and fetched.stopped in {"rate_limited", "time"}:
        # Nothing was fetched, so nothing is known about what is new.
        waited = (f"{row.label} asked to wait {fetched.wait_seconds} seconds" if fetched.stopped == "rate_limited"
                  else f"This call ran out of time before {row.label} answered")
        return {"outcome": RETRY_LATER, "saved_to_vault": False,
                "message": f"{waited}; nothing was fetched or saved.", "account": account, "more_available": True,
                **({"retry_after_seconds": fetched.wait_seconds} if fetched.wait_seconds else {}),
                "diagnostics": diagnostics}
    mapper = _mapper(vault_root, row, target["collection_id"]) if target is not None else None
    kept = _keep(vault_root, row, target["collection_id"] if target is not None else None, mapper, storable,
                 stored=newest not in (None, NOT_READY))
    run.kept = len(kept.items)
    diagnostics.update(kept=len(kept.items), unchanged=kept.unchanged,
                       **({"kept_before": kept.repeated} if kept.repeated else {}))
    document = _document(row, kept.items)
    key = f"source-refresh:{row.key}:{hashlib.sha256(document + account.encode()).hexdigest()[:32]}"
    if connected is None:
        connected = (_adopt(vault_root, row, account, target, key) if target is not None
                     else _create(vault_root, row, account, key, link))
        if not connected.complete:
            _complete(vault_root, row, connected, key)
        if mapper is None:
            kept.invalid = _invalid_among(_mapper(vault_root, row, connected.collection_id), kept.items)
    run.collection_id, run.manifest_path = connected.collection_id, connected.manifest_path
    diagnostics["collection"] = connected.collection_id
    if newest is NOT_READY:
        # A large collection adopted without the cursor index: the fetch proved the account, and the index now builds.
        wait = fetched.wait_seconds or WORK_RETRY_SECONDS
        reply = _reply(RETRY_LATER, f"Connected {row.label}; Evermatter is indexing the items already stored. "
                       f"Refresh again {_again(wait)} to save new ones.", connected, fetched, diagnostics, more=True)
        return {**reply, "retry_after_seconds": wait}
    if not kept.items:
        run.inserted = run.updated = 0
        sentence = (f"Connected {row.label}; it has no items to save yet." if first and not fetched.items
                    else f"Nothing new from {row.label} since the last refresh." if fetched.stopped not in _STOPPED_SHORT
                    else f"Nothing new in the part of {row.label} fetched so far.")
        return _reply(UP_TO_DATE, sentence, connected, fetched, diagnostics, saved_to_vault=first)
    stored, limit = _rows_and_limit(vault_root, connected.collection_id)
    if limit is not None and len(kept.items) > limit - stored:
        raise _refuse("COLLECTION_ITEM_LIMIT",
                      f"The collection is at its limit of {limit} rows, so new {row.label} items are not being saved.",
                      "Keep older items in another collection, or ask for help to summarise them, then refresh again.",
                      room=limit - stored, new=len(kept.items), collection=connected.collection_id)
    times = [value for item in kept.items
             if (value := _cursor_value(_at(item, row.cursor.item), row.cursor.per_second)) is not None]
    source_ref = _preserve(vault_root, row, account, document, max(times, default=None), key)
    # The file that holds them is kept, so no later refresh keeps these invalid items again.
    source_runs.add_invalid(vault_root, row.key, kept.invalid)
    job = _start(vault_root, connected, row, source_ref, key)
    status = _settled(vault_root, connected, job)
    rows = status.get("rows") if isinstance(status.get("rows"), Mapping) else {}
    diagnostics["import"] = {name: status.get(name) for name in ("state", "continuation", "reason", "rows")
                             if status.get(name) is not None}
    diagnostics["evidence"] = source_ref
    state = status.get("state")
    run.import_ref = source_ref
    run.inserted, run.updated = rows.get("inserted"), rows.get("updated")
    # The kept items' time range waits for duplicate marking until its import stops writing (`_mark_duplicates`).
    lower = int(min(times) // row.cursor.per_second) if times else None
    upper = int(-(-max(times) // row.cursor.per_second)) if times else None
    if state == "running":
        run.import_pending = {"continuation": job.get("continuation"), "source_ref": source_ref,
                              "collection_id": connected.collection_id, "lower": lower, "upper": upper}
    else:
        _widen(run, lower, upper)
    if state != "running" and isinstance(rows.get("rejected"), int):
        run.import_rejected = rows["rejected"]
        run.skipped = run.unstorable + rows["rejected"]
    if state == "complete":
        added = rows.get("inserted")
        # A resend replays the first start's reply, so the count is the import's own, not this call's.
        sentence = (f"The new {row.label} items are saved; their import added {added} rows." if isinstance(added, int)
                    else f"The new {row.label} items are saved.")
        return _reply(REFRESHED, sentence, connected, fetched, diagnostics)
    if state == "running":
        return _reply(IMPORTING, f"Still saving the new {row.label} items; refresh again in a minute to finish.",
                      connected, fetched, diagnostics, continuation=job.get("continuation"))
    # A failed import starts again on the next refresh until its chain is spent. A paused or otherwise stopped import
    # keeps its file's job, and nothing here resumes it, so the rest is saved by a refresh whose fetch differs.
    retry = ("refreshing again retries the rest" if state == "failed" and not job.get("spent")
             else f"the rest is saved by a refresh after {row.label} has a newer item")
    return _reply(IMPORT_FAILED, f"Saving the new {row.label} items stopped ({status.get('reason') or state}); "
                  f"what was saved stays, and {retry}.", connected, fetched, diagnostics,
                  continuation=job.get("continuation"), more=True)


def _reply(outcome: str, sentence: str, connected: _Connected, fetched: _Fetched, diagnostics: dict[str, Any],
           *, continuation: str | None = None, more: bool = False, saved_to_vault: bool = True) -> dict[str, Any]:
    more = more or fetched.stopped in _STOPPED_SHORT
    if fetched.stopped == "rate_limited":
        sentence += f" The provider asked to wait {fetched.wait_seconds} seconds before the rest."
    elif fetched.stopped == "unreadable":
        sentence += " The provider stopped answering part-way; refresh again later for the rest."
    elif fetched.stopped in {"cap", "time"}:
        sentence += " More are waiting: refresh again to fetch them."
    elif fetched.stopped == HELD:
        sentence += f" More are waiting: refresh again {_soon(fetched.wait_seconds)} to fetch them."
    elif fetched.stopped == ENDED:
        more = False
        sentence += " The connection ended or was turned off part-way, so the rest was not fetched."
    if fetched.stopped == "stuck":
        diagnostics["code"] = "CONNECTED_SOURCE_PAGE_STUCK"
        diagnostics["stuck_at"] = fetched.stuck_at
        sentence += " More items share one time than one page holds, so later items cannot be fetched."
    if fetched.stopped == "history":
        sentence += " Only the newest page was fetched; earlier history is not fetched by a refresh."
    if diagnostics.get("unkept"):
        sentence += (f" {diagnostics['unkept']} items were left out because the provider sent numbers in them that "
                     "cannot be stored.")
    return {
        "outcome": outcome, "message": sentence, "collection": connected.manifest_path,
        "account": connected.account, "more_available": more, "saved_to_vault": saved_to_vault,
        **({"retry_after_seconds": fetched.wait_seconds} if fetched.wait_seconds else {}),
        **({"import": {"continuation": continuation}} if continuation else {}),
        "diagnostics": diagnostics,
    }


# --- Coverage -------------------------------------------------------------------------------------------------------


#: A coverage value that no source states. Never 0: a zero would claim a count.
UNKNOWN = "unknown"
#: A count that moves with rows the caller may not see (`_whole_release`), in place of the number.
WITHHELD = "withheld"


def _iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _edge(vault_root: Path, collection_id: str, row: connected_sources.Provider, direction: str,
          served: bool) -> int | None:
    """The newest (`desc`) or oldest (`asc`) stored cursor value as unix seconds, None when nothing is stored.

    One row on the cursor index, or on the oldest-first index for `asc` (`_with_query_shape`); a collection without a
    ready index gets one aggregate read, which the store admits only while the collection is small. A refusal of both
    propagates, and the coverage field shows `unknown`.
    """
    from .record_memory import record_memory

    def run(query: Mapping[str, Any]) -> Mapping[str, Any]:
        def work() -> Mapping[str, Any]:
            return record_memory(vault_root, "query", collection=collection_id, query={"version": 1, **query})

        return _served(vault_root, work) if served else work()

    field = row.cursor.field
    # Unlike `_newest`, no future-skew filter: coverage reports what is stored, and only the cursor must not jump ahead.
    try:
        rows = run({"select": [field], "order_by": [{"field": field, "direction": direction}],
                    "page": {"limit": 1}}).get("rows") or [{}]
        return _seconds(rows[0].get(field))
    except OpError as refusal:
        if refusal.code not in _NOT_INDEXED:
            raise
    groups = run({"aggregates": {"edge": {"op": "max" if direction == "desc" else "min", "field": field}}}).get("groups")
    return _seconds((groups or [{}])[0].get("edge"))


def _known(read: Callable[[], Any]) -> Any:
    try:
        return read()
    except Exception:  # noqa: BLE001 - a coverage read that fails shows `unknown`; the reply it rides on stands
        return UNKNOWN


def coverage(vault_root: Path, row: connected_sources.Provider, collection_id: str, *,
             served: bool = True, known: Callable[[Callable[[], Any]], Any] = _known) -> dict[str, Any]:
    """What the connected collection holds against what the provider reports, computed now.

    `served` reads through the store's last commit, as a refresh must (`_served`); a query's own dispatch reads in
    the snapshot it already holds. `known` runs each read of the store, and decides what one that fails gives.
    """
    state = source_runs.run_state(vault_root, row.key)
    now = time.time()
    room = known(lambda: _rows_and_limit(vault_root, collection_id, served))
    stored, limit = (UNKNOWN, UNKNOWN) if room == UNKNOWN else room
    if type(stored) is int and known(lambda: _whole_release(vault_root, collection_id, served)) is not True:
        stored = WITHHELD
    newest = known(lambda: _edge(vault_root, collection_id, row, "desc", served))
    oldest = known(lambda: _edge(vault_root, collection_id, row, "asc", served))
    last = state.get("last_success")
    succeeded = _seconds(last) if isinstance(last, str) else None
    age = now - succeeded if succeeded is not None else None
    cadence = source_schedule.cadence_seconds(vault_root, row.key)
    count = state.get("provider_count") if type(state.get("provider_count")) is int else None
    skipped = state.get("skipped_total") if type(state.get("skipped_total")) is int else None
    provider_oldest = state.get("provider_oldest") if type(state.get("provider_oldest")) is int else None

    def instant(value: Any) -> Any:
        return value if value in (UNKNOWN, None) else _iso(value)

    block: dict[str, Any] = {
        "computed_at": _iso(now),
        "last_success": last if isinstance(last, str) else UNKNOWN,
        "last_success_age_seconds": int(age) if age is not None else UNKNOWN,
        # Two cadences without a success: one late run is ordinary, two mean the schedule is not landing.
        "stale": age > 2 * cadence if age is not None else UNKNOWN,
        # None: the collection stores no item; `unknown`: the store did not answer.
        "newest_stored": instant(newest), "oldest_stored": instant(oldest),
        "provider_oldest": _iso(provider_oldest) if provider_oldest is not None else UNKNOWN,
        "stored": stored,
        "skipped": skipped if skipped is not None else UNKNOWN,
        # Since when skips are counted, shown only beside a skip: beside zero, models read the date as missing items.
        **({"skipped_since": state.get("counting_since") or UNKNOWN} if skipped else {}),
        "provider_count": count if count is not None else UNKNOWN,
        "provider_count_read_at": state.get("provider_count_read_at") or UNKNOWN,
        "schedule": source_schedule.status(vault_root, row.key),
        **({"count_plays": _count_rule(row)} if row.duplicates is not None else {}),
        # Where the duplicate sweep still waits, shown only while it does: totals count those pairs twice until then.
        **({"unmarked_duplicates_from": _iso(sweep["from"])} if isinstance(sweep := state.get("sweep"), Mapping)
           and isinstance(sweep.get("from"), int) else {}),
        # None: the collection's view mode has no row limit; `unknown`: the store did not answer.
        "row_limit": limit, "rows_used": stored,
    }
    attempt = state.get("last_attempt")
    # The last attempt's outcome and error code, so a refused run (such as one stopped by the row limit) shows here.
    block["last_attempt"] = ({name: attempt.get(name) for name in ("attempted_at", "outcome", "error")}
                             if isinstance(attempt, Mapping) else UNKNOWN)
    if stored == WITHHELD:
        block["missing_at_least"] = WITHHELD
    elif count is None or type(stored) is not int or skipped is None:
        block["missing_at_least"] = UNKNOWN
    elif count - stored - skipped > 0:
        # Only above zero: the collection may hold rows that the provider does not count, so a lower figure proves
        # no completeness.
        block["missing_at_least"] = count - stored - skipped
    if provider_oldest is None or oldest == UNKNOWN:
        block["older_history_missing"] = UNKNOWN
    else:
        block["older_history_missing"] = oldest is None or oldest > provider_oldest
    return block


def _count_rule(row: connected_sources.Provider) -> str:
    """How to count plays so that a play two apps reported counts once, and which groups the stored totals answer."""
    spec = row.duplicates
    # A where filter on the field compares SQL NULL: `ne false` drops every row that lacks it, and those are plays.
    rule = (f"Group by {spec.counted} beside the other groups and add up every group except {spec.counted} false: a "
            f"row without {spec.counted} is a play. A where filter on {spec.counted} leaves out the rows without it.")
    # A rollup answers only its bucket first and then its own groups in their order (`reductions._answers`), so each
    # shape is named exactly; any other shape walks every row in its window.
    shapes: dict[tuple[str, tuple[str, ...]], set[str]] = {}
    for rollup in (row.rollups or {}).values():
        if spec.counted in (rollup.get("group_by") or ()):
            shapes.setdefault((rollup["timestamp"], tuple(rollup["group_by"])), set()).add(rollup["bucket"])
    if not shapes:
        return rule
    named = "; ".join(f"a {' or '.join(sorted(buckets))} bucket of {stamp}, then {', '.join(groups)}"
                      for (stamp, groups), buckets in sorted(shapes.items()))
    every = " or ".join(sorted(set().union(*shapes.values())))
    return (f"{rule} Counts per {every} come from the stored totals only for these groups, in this order: {named}. "
            f"To rank or total across a longer window, leave the bucket out: a bucket ranks each {every} on its own.")


def _gap(row: connected_sources.Provider, block: Mapping[str, Any]) -> str:
    """The sentence that names a gap and its fix, or "" when coverage shows none."""
    missing = block.get("missing_at_least")
    parts = []
    if type(missing) is int:
        parts.append(f"{row.label} counts at least {missing} more items than this collection stores")
    if block.get("older_history_missing") is True:
        parts.append(f"older {row.label} history is not stored")
    if not parts:
        return ""
    said = "; ".join(parts)
    return (f" {said[0].upper()}{said[1:]}. A refresh fetches only new items: import the {row.label} export file to "
            "fill the history.")


def _stale(row: connected_sources.Provider, block: Mapping[str, Any]) -> str:
    """The sentence that says the collection is behind its schedule, or "" when it is not known to be."""
    if block.get("stale") is not True:
        return ""
    return (f" {row.label} was last refreshed at {block['last_success']}, so items after that may be missing from this "
            "collection.")


def _unmarked(row: connected_sources.Provider, block: Mapping[str, Any]) -> str:
    """The sentence that says play totals may count some listens twice, or "" when no duplicate sweep waits."""
    since = block.get("unmarked_duplicates_from")
    if not isinstance(since, str):
        return ""
    spec = row.duplicates
    # The matching rule in one clause: without it, models test for identical timestamps and report no repeats.
    rule = (f": two apps report one listen of the same track up to {spec.window_seconds} seconds apart, each naming "
            f"its own {spec.client}" if spec is not None else "")
    return (f" Some {row.label} plays from {since} on may still count twice in totals{rule}; each refresh marks more "
            "of them.")


def _lead(row: connected_sources.Provider, block: Mapping[str, Any]) -> str:
    """One sentence that says which way a count from the collection may be off and why, or "" when coverage shows none.

    It leads the note, and the note leads the reply: an agent told to skip caveats keeps little, mostly what it met
    first. It names the direction because "a floor" is wrong once some plays may count twice.
    """
    low, high = [], []
    if block.get("stale") is True:
        low.append(f"it was last refreshed at {block['last_success']}")
    if type(missing := block.get("missing_at_least")) is int:
        low.append(f"at least {missing} {row.label} items are not stored")
    elif block.get("older_history_missing") is True:
        low.append(f"older {row.label} history is not stored")
    if isinstance(block.get("unmarked_duplicates_from"), str):
        high.append("some plays may count twice")
    parts = ([f"too low ({'; '.join(low)})"] if low else []) + ([f"too high ({'; '.join(high)})"] if high else [])
    return f"Counts from this collection may be {' and '.join(parts)}." if parts else ""


def _covered(vault_root: Path, row: connected_sources.Provider, reply: dict[str, Any]) -> dict[str, Any]:
    """The reply with the coverage of the connected collection, and the gap named in its message."""
    diagnostics = reply.get("diagnostics") if isinstance(reply.get("diagnostics"), Mapping) else {}
    collection_id = diagnostics.get("collection") or source_runs.run_state(vault_root, row.key).get("collection_id")
    if not collection_id:
        return reply  # nothing is connected, so nothing is covered
    block = coverage(vault_root, row, collection_id)
    reply["coverage"] = block
    reply["message"] = reply.get("message", "") + _gap(row, block)
    return reply


def of_first_page(vault_root: Path, row: connected_sources.Provider, collection_id: str,
                  known: Callable[[Callable[[], Any]], Any] = _known) -> dict[str, Any]:
    """The coverage that leads the first page of a query read, with its note."""
    block = coverage(vault_root, row, collection_id, served=False, known=known)
    note = _lead(row, block) + (_stale(row, block) + _gap(row, block) + _unmarked(row, block))
    # The note leads the block and the block leads the reply: an agent reads a long page of rows top
    # down and, asked for a bare number, keeps what it met first.
    return {"note": note, **block} if note else block


#: What a later page of a query read on a connected collection holds in place of coverage.
ON_FIRST_PAGE = "on the first page of this read"


def with_coverage(vault_root: Path, result: dict[str, Any], *, later_page: bool = False) -> dict[str, Any]:
    """A query reply on a connected collection, with its coverage; any other reply as it is.

    Coverage reads the collection, so only a read's first page computes it: a read of many pages would otherwise pay
    for it on each page. A page read with a cursor says that the first page has it.

    Inside a dispatched call the reply keeps its own bytes: a store query's reply is sealed by a digest that the
    dispatcher checks after the command, so adding a key here would refuse the read. The block then waits on the
    invocation, and `attach_coverage` adds it once the dispatcher has released the reply.
    """
    from .governance.principal import invocation_served

    connected = connected_source(vault_root, result)
    if connected is None:
        return result
    row, collection_id = connected
    block: Any = ON_FIRST_PAGE if later_page else of_first_page(vault_root, row, collection_id)
    invocation = invocation_served()
    if invocation is None:
        return {"coverage": block, **result}
    invocation[_HELD_COVERAGE] = (collection_id, block)
    return result


def connected_source(vault_root: Path, result: Mapping[str, Any]) -> tuple[connected_sources.Provider, str] | None:
    """The source that keeps the collection of a query reply, with the collection's id, or None for any other reply."""
    source = result.get("source")
    # A typed query names its collection in `source`; the plain query_records form, which agents use most, answers
    # with `collection_id` only.
    if isinstance(source, Mapping) and source.get("domain") == "collections":
        collection_id = source.get("ref")
    else:
        collection_id = result.get("collection_id")
    if not isinstance(collection_id, str) or not collection_id:
        return None
    for state in source_runs.records(vault_root, "run"):
        if (state.get("collection_id") == collection_id
                and (row := connected_sources.provider(state["provider"], "source")) is not None):
            return row, collection_id
    return None


#: The invocation's key for coverage that waits for the dispatcher to release its reply (`attach_coverage`).
_HELD_COVERAGE = object()


def attach_coverage(released: Any) -> Any:
    """The released reply with the coverage that its command computed (`with_coverage`), or the reply as it is."""
    from .governance.principal import invocation_served

    invocation = invocation_served()
    held = invocation.pop(_HELD_COVERAGE, None) if invocation is not None else None
    if held is None or not isinstance(released, dict) or "error" in released or released.get("withheld"):
        return released
    collection_id, block = held
    source = released.get("source")
    named = source.get("ref") if isinstance(source, Mapping) else released.get("collection_id")
    # First, before the rows, for the reason `with_coverage` gives.
    return {"coverage": block, **released} if named == collection_id else released


def contract() -> dict[str, Any]:
    """What `read_instructions(topic="records.refresh_source")` adds: the sources, the outcomes and the limits."""
    shown = _contract()
    if connected_sources.through_broker():
        shown.update(connection=_CLOUD_CONNECTION, schedule=_CLOUD_SCHEDULE)
        shown["outcomes"][SCHEDULED] = ("the connection and its schedule are saved and nothing is fetched yet; the first "
                                        "items arrive within a few minutes")
    return shown


#: What `contract` says in place of the two texts for a personal server.
_CLOUD_CONNECTION = (
    "{provider}. The person connects the account once in Home, at the provider's connect_at address, by signing in "
    "there: never ask for a token, a password or an account name in the chat. account is optional, and a name other than "
    "the connected one is refused.")
_CLOUD_SCHEDULE = (
    "a connection made in Home turns on a schedule by itself, every few hours. {every: <duration>} changes how often, at "
    "least 1h; schedule: \"off\" stops it. A call with schedule answers scheduled before any fetch; a call without it "
    "fetches now. A schedule paused with connection_ended or account_unknown starts again when the person connects the "
    "account in Home")


def _contract() -> dict[str, Any]:
    return {
        **connected_sources.contract("source"),
        "connection": "{provider, account?}. Send account once, on the first refresh; later calls leave it out.",
        "outcomes": {
            REFRESHED: "the new items are saved; the message says how many",
            IMPORTING: "still saving; refresh again in a minute, or poll records.import status with "
                       "import.continuation",
            UP_TO_DATE: "nothing new in what was fetched; no item was saved, though duplicate marks may be, as "
                        "saved_to_vault says",
            RETRY_LATER: "the provider asked to wait, Evermatter was busy, or another refresh of the connection was "
                         "running; refresh again after retry_after_seconds",
            IMPORT_FAILED: "saving stopped part-way; what was saved stays, and refreshing again retries the rest",
            SCHEDULE_OFF: "schedule: off removed the schedule; nothing was fetched",
        },
        "schedule": "{every: <duration>} beside the connection turns on scheduled refreshes, such as {every: \"1h\"}, "
                    "after one refresh now; {} takes the service default; at least 15m. Send it again to resume a "
                    "paused schedule, or schedule: \"off\" to stop it. The personal service's HTTP process runs "
                    "the schedule; coverage.schedule.overdue is true when no process ran a due refresh",
        "coverage": "every reply that is not a refusal, and the first page of a query_records read on the "
                    "collection, carries coverage; a page read with a cursor says that the first page has it. On a "
                    "read, coverage.note opens with one sentence that says whether a count may be too low (stale, a gap) "
                    "or too high (plays that may count twice), then says how each resolves: tell the person, even when "
                    "asked for a bare number. Coverage holds the last success and whether it is stale, the newest "
                    "and oldest stored items, the stored and provider counts, skipped counting the items no file "
                    "could hold (since skipped_since, shown when any were), missing_at_least when the provider "
                    "counts more, older_history_missing, the schedule, unmarked_duplicates_from while the duplicate "
                    "sweep has plays left to mark, and rows_used against row_limit, which is "
                    "null when the collection has no row limit, and count_plays where two apps can report one play. "
                    "A value with no source is unknown, never 0; stored, rows_used and missing_at_least are withheld "
                    "from a caller who cannot see every row",
        "more_available": "true when the call stopped before the newest items: refresh again",
        "export": "a provider with export_mapping fills older history from its export file: preserve the zip with "
                  "preserve_artifacts archive=members, then start records.import on the connected collection with "
                  "that source_ref and mapping set to export_mapping. Items already stored are not added again. When "
                  "the import completes, refresh once before counting plays: that refresh adds its skipped rows to "
                  "coverage and starts marking the plays that two apps both reported, and coverage shows "
                  "unmarked_duplicates_from until every one is marked",
        "duplicates": "for a provider with duplicate_fields, an item that two apps both reported is kept as two "
                      "rows: the second gets its counted field false and its of field set to the item_key of the "
                      "row that counts. coverage.count_plays says how to count plays: group by the counted field and leave "
                      "out its false group, since a where filter on it drops the rows without it, which are plays",
        "never": [
            "stores a password or token: the account is a public username",
            "pages backwards to fill older history: the provider's export file fills it",
            "removes a stored item when the source deletes one",
            "keeps a window between calls: the next call starts from the newest stored item, less the overlap",
            "fetches an item that reaches the source more than the overlap after its own time, such as a late "
            "back-fill",
            "fetches history older than the newest page on a first refresh",
        ],
        "overlap": "each call fetches again from shortly before the newest stored item, so a late item is kept and an "
                   "item that the source changed there, such as a late mapping, is updated",
        "limits": [
            "items in one second beyond one page stall paging at that second",
            "an overlap holding more items than one call fetches is fetched again by every call",
            "a call sent again with the same items repeats the first reply's import count",
            "a long call can end before its import settles; sending it again finishes it",
        ],
    }
