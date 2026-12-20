"""`record_memory(action="refresh_source")`: fetch a connected source's new items into its Records collection.

One call reads the collection's newest cursor value, steps back the row's overlap, fetches newer pages in ascending
cursor order, keeps the raw answers as one Evidence file and starts one import of that file through the collection's
saved import. The natural key absorbs the overlap, so a call that stops early loses nothing: the next one starts from
the stored cursor again, and no window is kept between calls (OpenSpec `connected-sources`, design D2).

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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    automatic_collection,
    connected_sources,
    preserve,
    provider_request,
    request_budget,
    structured_collections,
    vault,
)
from . import client_artifacts as artifacts
from .cli_ops import OpError
from .collection_store import importer

REFRESHED, IMPORTING, UP_TO_DATE = "refreshed", "importing", "up_to_date"
RETRY_LATER, IMPORT_FAILED = "retry_later", "import_failed"
#: Why paging stopped before the newest items, so a later call has more to fetch.
_STOPPED_SHORT = frozenset({"cap", "time", "rate_limited", "unreadable"})  # nosemgrep: ep-word-set -- _fetch's own stop reasons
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
_SLUG = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class _Connected:
    collection_id: str
    manifest_path: str
    account: str
    #: The collection declares the descending cursor index that every refresh reads through (`_cursor_index`).
    indexed: bool = True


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
        raise _refuse("INVALID_ARGUMENT", f"account is the person's {row.account}, on one line",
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
            return _Connected(cid, manifest.path, connection["account"], _cursor_index(front, row) is not None), []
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
        raise _refuse("CONNECTED_SOURCE_NEEDS_STORE",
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


def _count(vault_root: Path, collection_id: str) -> int:
    """The stored rows, counted by the store up to its items ceiling rather than by a query over every row."""
    from .collection_store import inventory, writer

    return _served(vault_root, lambda: inventory.item_count(vault_root, collection_id, writer.ITEMS_MODE_MAX_ROWS))


def _identity(row: connected_sources.Provider) -> list[tuple[str, str]] | None:
    """For each natural-key field, the item path that fills it: the cursor for the time instant, else a plain path.

    None when a key field comes from anything else, so the refresh cannot tell a stored item and always imports.
    """
    mapping = row.import_spec["mapping"]
    fields, time = mapping.get("fields") or {}, mapping.get("time") or {}
    paths = []
    for name in row.item_schema["natural_key"]:
        if name == time.get("instant") and name == row.cursor.field:
            paths.append((name, row.cursor.item))
        elif isinstance(fields.get(name), str):
            paths.append((name, fields[name]))
        else:
            return None
    return paths


def _at(item: Any, path: str) -> Any:
    for part in path.split("."):
        item = item.get(part) if isinstance(item, Mapping) else None
    return item


def _key(row: connected_sources.Provider, item: Mapping[str, Any], paths: list[tuple[str, str]]) -> tuple | None:
    """The item's natural key, or None when a key value is missing or not a scalar the importer could accept."""
    values = []
    for name, path in paths:
        value = _at(item, path)
        if name == row.cursor.field:
            number = _cursor_value(value, row.cursor.per_second)
            value = int(number // row.cursor.per_second) if number is not None else None
        elif not isinstance(value, (str, int, float)) or isinstance(value, bool):
            value = None
        if value is None:
            return None
        values.append(value)
    return tuple(values)


def _unstored(vault_root: Path, collection_id: str, row: connected_sources.Provider,
              paths: list[tuple[str, str]], keys: set[tuple]) -> set[tuple]:
    """The natural keys in `keys` that no stored row has.

    The stored rows are read in the fetched items' time window, on the descending cursor index, a page at a time, so
    the read is charged by the rows in that window. When no ready index serves it, every key counts as new: the
    import's natural key absorbs the repeats.
    """
    from . import structured_collections as collections
    from .query_engine import ir
    from .record_memory import collection_manifest

    manifest, _text = _served(vault_root, lambda: collection_manifest(vault_root, collection_id))
    names = [name for name, _path in paths]
    at = names.index(row.cursor.field)
    by_item: dict[str, tuple] = {}
    for key in keys:
        values = {name: (_instant(value) if name == row.cursor.field else value) for name, value in zip(names, key,
                                                                                                        strict=True)}
        item_key = collections.derived_item_key(manifest, values)
        if item_key is None:
            return set(keys)  # a key the store cannot derive: import them all, and the natural key settles it
        by_item[item_key] = key
    if not by_item:
        return set()
    times = [key[at] for key in keys]
    field = row.cursor.field
    query: dict[str, Any] = {
        "where": {"field": field, "op": "between", "value": {"lower": _instant(min(times)), "upper": _instant(max(times))}},
        "select": [ir.ITEM_KEY_FIELD], "order_by": [{"field": field, "direction": "desc"}], "page": {"limit": 1000}}
    while True:
        try:
            reply = _query(vault_root, collection_id, query)
        except OpError as refusal:
            if refusal.code not in _NOT_INDEXED:
                raise
            return set(keys)
        for stored in reply.get("rows") or ():
            by_item.pop(stored.get(ir.ITEM_KEY_FIELD), None)
        after = reply.get("next_cursor")
        if not after or not by_item:
            return set(by_item.values())
        query["page"] = {"limit": 1000, "after": after}


def _instant(seconds: int) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- Fetching -----------------------------------------------------------------------------------------------------


@dataclass
class _Fetched:
    #: Pages read; their bodies are parsed into `items` and not kept.
    pages: int
    items: list[Mapping[str, Any]]
    #: Why paging stopped: `end` (a short page), `cap`, `time`, `rate_limited` or `stuck`.
    stopped: str
    wait_seconds: int | None = None
    stuck_at: int | None = None
    requests: int = 0


def _items(body: bytes, path: str) -> list[Mapping[str, Any]] | None:
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):  # RecursionError: nesting deeper than the parser's stack
        return None
    parts = path.removesuffix("[]").split(".")
    found = _at(document, ".".join(parts))
    return [item for item in found if isinstance(item, Mapping)] if isinstance(found, list) else None


def _budget_seconds() -> float:
    budget = request_budget.current()
    left = FETCH_SECONDS if budget is None else budget.remaining() - WRITE_RESERVE_SECONDS
    return max(0.0, min(FETCH_SECONDS, left))


def _unreadable(row: connected_sources.Provider, detail: str, **diagnostics: Any) -> OpError:
    return _refuse("CONNECTED_SOURCE_UNREADABLE", f"{row.label} did not answer as expected, so nothing was saved.",
                   "Try again later; if it keeps failing, the provider may have changed its service.",
                   provider=row.key, reason=detail, **diagnostics)


def _fetch(row: connected_sources.Provider, account: str, lower: int | None) -> _Fetched:
    try:
        base = row.address(account)
    except ValueError as error:
        raise _refuse("INVALID_ARGUMENT", f"That {row.account} cannot be used.",
                      f"Send the {row.account} exactly as the person spells it on {row.label}.") from error
    fetched = _Fetched(0, [], "end")
    # One absolute deadline on the fetcher's clock bounds every request and the pauses between them, so a slow answer
    # cannot spend the time held back for the writes.
    deadline = artifacts._monotonic() + _budget_seconds()  # noqa: SLF001 - the clock provider_request reads
    bound = lower
    while True:
        query = f"{row.page_param}={row.page_size}" + ("" if bound is None else f"&{row.cursor.param}={bound}")
        pause = row.interval_ms / 1000 if fetched.requests else 0.0
        if artifacts._monotonic() + pause >= deadline:  # noqa: SLF001
            fetched.stopped = "time"
            return fetched
        if pause:
            time.sleep(pause)
        try:
            answer = provider_request.send(f"{base}?{query}", host=row.host, port=row.port, max_bytes=row.max_bytes,
                                           wait_header=row.wait_header, deadline=deadline)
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
            raise _refuse("CONNECTED_SOURCE_ACCOUNT_NOT_FOUND",
                          f"{row.label} has no account named {account!r}, so nothing was saved.",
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
        items = _items(answer.body, row.items)
        if items is None:
            raise _unreadable(row, "shape", status=answer.status)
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


def _invoke(name: str, vault_root: Path, key: str, **arguments: Any) -> Any:
    """One keyed write through the dispatcher, as the caller: it takes the writer boundary as a direct call does."""
    from . import write_intake, writer_lease
    from .collection_store import ownership
    from .governance.principal import current_principal

    command = write_intake.command_named(name)
    scope = getattr(current_principal(), "audience_id", None)
    # `legacy` hands back the leaf's own reply: the ids and paths the next step needs, not the person's summary.
    # Never queued: the next step needs this step's reply, so a busy boundary refuses at once (`refresh` answers
    # retry_later) instead of a queued receipt that carries none of it.
    with ownership.outside_read_scope(), write_intake.never_queued():
        reply = writer_lease.invoke_command(command, vault_root, idempotency_key=key,
                                            idempotency_principal_scope=scope, response_detail="legacy", **arguments)
    _WROTE.set(True)
    return reply


def _saved_import(row: connected_sources.Provider, account: str) -> dict[str, Any]:
    return {"format": row.import_spec["format"], "mapping": json.loads(json.dumps(row.import_spec["mapping"])),
            "connection": {"provider": row.key, "account": account}}


def _create(vault_root: Path, row: connected_sources.Provider, account: str, key: str) -> _Connected:
    from . import envelope

    # The capture setting decides a create, so it is part of the key: a resend under another setting is a new
    # request, not a reuse of the key with other input. The id derives from the key, so a resend sends the same manifest.
    key = f"{key}:create:{envelope.active().get('proactive_capture')}"
    schema = json.loads(json.dumps(row.item_schema))
    natural_key = schema["natural_key"]
    fields = {name: {k: v for k, v in spec.items() if k != "required"} for name, spec in schema["fields"].items()}
    front = automatic_collection._minimal_front(  # noqa: SLF001 - the one shape an automatic create may declare
        row.collection_title, str(uuid.uuid5(uuid.NAMESPACE_URL, key)),
        automatic_collection.create_storage(vault_root), natural_key, fields,
        imports={row.key: _saved_import(row, account)})
    for name, spec in schema["fields"].items():
        if spec.get("required"):
            front["item_schema"]["fields"][name]["required"] = True
    path = automatic_collection.manifest_path(vault.sanitize_title_filename(row.collection_title))
    text = automatic_collection.manifest_text(front)
    why = f"Connect {row.label} so new items can be refreshed into this collection"
    try:
        created = _invoke("record_memory", vault_root, key, action="create", manifest_path=path,
                          manifest_text=text, why=why, automatic=True)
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
    # An automatic create declares no index, so the cursor index follows in its own revise (`_index`).
    return _Connected(created["collection_id"], path, account, indexed=False)



def _adopt(vault_root: Path, row: connected_sources.Provider, account: str, entry: Mapping[str, Any],
           key: str) -> _Connected:
    front, text, drafted_from = _saved(vault_root, entry["collection_id"])
    declared = ((front.get("item_schema") or {}).get("fields") or {})
    connected = _claimed(row, account, front, entry)
    if connected is not None:
        return connected
    mapping = row.import_spec["mapping"]
    targets = {*(mapping.get("fields") or {}), *(value for name, value in (mapping.get("time") or {}).items()
                                                 if name != "from")}
    if missing := sorted(name for name in targets if name not in declared):
        raise _refuse("CONNECTED_SOURCE_FIELDS_MISSING",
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
        raise _refuse("CONNECTED_SOURCE_FIELDS_MISMATCH",
                      f"The {entry.get('title')} collection does not identify {row.label} items as the template does.",
                      "Revise the collection so its natural key and these field types match the template, then "
                      "refresh again.", natural_key=list(template["natural_key"]), declared_natural_key=natural,
                      types={name: template["fields"][name].get("type") for name in wrong},
                      collection=entry["collection_id"])
    # One revise saves the import and declares the cursor index that every later refresh reads through.
    revised = _with_cursor_index(automatic_collection.with_saved_import(text, row.key, _saved_import(row, account)),
                                 front, row)
    _revise(vault_root, row, entry["collection_id"], revised, drafted_from, f"{key}:connect")
    return _Connected(entry["collection_id"], entry["manifest_path"], account)


def _account_changed(row: connected_sources.Provider, collection_id: str) -> OpError:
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
        if connection.get("account") != account:
            raise _account_changed(row, entry["collection_id"])
        return _Connected(entry["collection_id"], entry["manifest_path"], account, _cursor_index(front, row) is not None)
    raise _refuse("CONNECTED_SOURCE_IMPORT_TAKEN",
                  f"The {entry.get('title')} collection already has its own saved import named {row.key}.",
                  f"Rename that saved import in a revise of the collection, then refresh again; {row.label} saves "
                  "its own import under that name.", collection=entry["collection_id"])


def _index(vault_root: Path, row: connected_sources.Provider, connected: _Connected, key: str) -> None:
    """Declare the cursor index on a connected collection that lacks it: after a create, or after a person removed it."""
    front, text, drafted_from = _saved(vault_root, connected.collection_id)
    revised = _with_cursor_index(text, front, row)
    if revised != text:
        _revise(vault_root, row, connected.collection_id, revised, drafted_from, f"{key}:index")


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
                manifest_text=revised, why=why, **guards)
    except OpError as refusal:
        if _saved(vault_root, collection_id)[2] != drafted_from:
            raise _refuse("CONNECTED_SOURCE_COLLECTION_CHANGED",
                          "The collection changed while it was being connected, so nothing was changed.",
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
    kept = _invoke(
        "preserve_evidence", vault_root, f"{key}:preserve", scope=EVIDENCE_SCOPE, category=row.key,
        filename=filename, content=document.decode("utf-8"),
        description=f"{row.label} items for the account {account}, oldest first, as a refresh fetched them.")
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
                           import_request={"mode": "start", "source_ref": source_ref, "mapping": row.key})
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


#: Whether a write of this refresh committed, so a reply after a busy refusal says truly whether anything was saved.
_WROTE: contextvars.ContextVar[bool] = contextvars.ContextVar("source_refresh_wrote", default=False)


def refresh(vault_root: Path, connection: Any) -> dict[str, Any]:
    """Fetch the connected source's new items into its collection; see the module docstring."""
    from . import write_intake
    from .collection_store import ownership
    from .governance.principal import effective_principal, request_scope

    row = _row(connection)
    connected_sources.available(row)
    connected_sources.require_owner(vault_root, row)
    if ownership.file_only(vault_root):
        # The importer runs only on a store collection, so a fetch here would keep pages that nothing can import.
        raise _refuse("CONNECTED_SOURCE_NEEDS_STORE",
                      f"This vault keeps its collections as files, so {row.label} cannot refresh into it; nothing "
                      "was fetched.", "Add the items as rows one at a time instead.", provider=row.key)
    # This call's writes can create a collection, so no read in it rests on the ownership proof that the dispatcher
    # took before the body: each read proves ownership itself, as a direct call does, and the reply is released on a
    # proof taken after the writes.
    # Bind the same caller to every nested dispatch, including the restrictive default for an unbound call.
    token = _WROTE.set(False)
    try:
        with request_scope(effective_principal()), ownership.outside_read_scope():
            return _refresh(vault_root, row, connection)
    except OpError as refusal:
        if refusal.code not in write_intake.ACCEPTED_REFUSALS:
            raise
        # A busy store refused a step with nothing of that step committed; a resend repeats the steps by their keys.
        return {"outcome": RETRY_LATER, "saved_to_vault": _WROTE.get(), "more_available": True,
                "retry_after_seconds": 30,
                "message": "Evermatter was busy saving, so this refresh stopped part-way. Refresh again in a minute to "
                           "finish; steps already done are kept.",
                "diagnostics": {"provider": row.key, "cause": refusal.code}}
    finally:
        _WROTE.reset(token)


def _refresh(vault_root: Path, row: connected_sources.Provider, connection: Mapping[str, Any]) -> dict[str, Any]:
    connected, titled = _served(vault_root, lambda: _lookup(vault_root, row))
    first = connected is None
    account = connection.get("account")
    if connected is not None:
        if account is not None and account != connected.account:
            raise _account_changed(row, connected.collection_id)
        account, target = connected.account, {"collection_id": connected.collection_id}
    else:
        if account is None:
            raise _refuse("CONNECTED_SOURCE_ACCOUNT_NEEDED", f"{row.label} is not connected yet.",
                          f"Ask the person for their {row.account} and send it as connection.account.")
        target = _candidate(row, titled)
    key = f"source-refresh:{row.key}:{account}"
    if connected is not None and not connected.indexed:
        _index(vault_root, row, connected, key)
    newest = _newest(vault_root, target["collection_id"], row) if target is not None else None
    if newest is NOT_READY and connected is not None:
        return {"outcome": RETRY_LATER, "saved_to_vault": False, "account": account, "more_available": True,
                # The refusal can mean an index still being built or a busy store, so the sentence names no cause.
                "message": "Evermatter could not read this collection quickly enough just now; refresh again in a "
                           "minute. Nothing was fetched or saved.", "retry_after_seconds": 60,
                "diagnostics": {"provider": row.key, "collection": connected.collection_id,
                                "newest_read": "not_served"}}
    lower = None if newest in (None, NOT_READY) else (newest - row.overlap_seconds) * row.cursor.per_second
    fetched = _fetch(row, account, lower)
    storable = [item for item in fetched.items if _storable(item)]
    unkept, fetched.items = len(fetched.items) - len(storable), storable
    paths = _identity(row)
    keys = {_key(row, item, paths) for item in fetched.items} if paths is not None else {None}
    new = keys
    if target is not None and lower is not None and paths is not None:
        # An item without a valid key stays new: the importer applies the collection's skip policy and counts it.
        valid = {key for key in keys if key is not None}
        new = _unstored(vault_root, target["collection_id"], row, paths, valid) | (keys - valid)
    diagnostics: dict[str, Any] = {"provider": row.key, "requests": fetched.requests, "pages": fetched.pages,
                                   "items": len(fetched.items), "stopped": fetched.stopped,
                                   **({"unkept": unkept} if unkept else {})}
    if not fetched.pages and fetched.stopped in {"rate_limited", "time"}:
        # Nothing was fetched, so nothing is known about what is new.
        waited = (f"{row.label} asked to wait {fetched.wait_seconds} seconds" if fetched.stopped == "rate_limited"
                  else f"This call ran out of time before {row.label} answered")
        return {"outcome": RETRY_LATER, "saved_to_vault": False,
                "message": f"{waited}; nothing was fetched or saved.", "account": account, "more_available": True,
                **({"retry_after_seconds": fetched.wait_seconds} if fetched.wait_seconds else {}),
                "diagnostics": diagnostics}
    document = _document(row, fetched.items)
    key = f"source-refresh:{row.key}:{hashlib.sha256(document + account.encode()).hexdigest()[:32]}"
    if connected is None:
        connected = (_adopt(vault_root, row, account, target, key) if target is not None
                     else _create(vault_root, row, account, key))
        if not connected.indexed:
            _index(vault_root, row, connected, key)
    diagnostics["collection"] = connected.collection_id
    if newest is NOT_READY:
        # A large collection adopted without the cursor index: the fetch proved the account, and the index now builds.
        reply = _reply(RETRY_LATER, f"Connected {row.label}; Evermatter is indexing the items already stored. "
                       "Refresh again in a minute to save new ones.", connected, fetched, diagnostics, more=True)
        return {**reply, "retry_after_seconds": reply.get("retry_after_seconds") or 60}
    if not new or not fetched.items:
        sentence = (f"Connected {row.label}; it has no items to save yet." if first and not fetched.items
                    else f"Nothing new from {row.label} since the last refresh." if fetched.stopped not in _STOPPED_SHORT
                    else f"Nothing new in the part of {row.label} fetched so far.")
        return _reply(UP_TO_DATE, sentence, connected, fetched, diagnostics, saved_to_vault=first)
    from .collection_store import writer

    room = writer.ITEMS_MODE_MAX_ROWS - (_count(vault_root, connected.collection_id) if target is not None else 0)
    if len(new) > room:
        raise _refuse("COLLECTION_ITEM_LIMIT", "The collection has no room for the new items, so nothing was saved.",
                      "Keep older items in another collection, or ask for help to summarise them, then refresh again.",
                      room=room, new=len(new), collection=connected.collection_id)
    newest = max((value for item in fetched.items
                  if (value := _cursor_value(_at(item, row.cursor.item), row.cursor.per_second)) is not None),
                 default=None)
    source_ref = _preserve(vault_root, row, account, document, newest, key)
    job = _start(vault_root, connected, row, source_ref, key)
    status = _settled(vault_root, connected, job)
    rows = status.get("rows") if isinstance(status.get("rows"), Mapping) else {}
    diagnostics["import"] = {name: status.get(name) for name in ("state", "continuation", "reason", "rows")
                             if status.get(name) is not None}
    diagnostics["evidence"] = source_ref
    state = status.get("state")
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


def contract() -> dict[str, Any]:
    """What `read_instructions(topic="records.refresh_source")` adds: the sources, the outcomes and the limits."""
    return {
        **connected_sources.contract("source"),
        "connection": "{provider, account?}. Send account once, on the first refresh; later calls leave it out.",
        "outcomes": {
            REFRESHED: "the new items are saved; the message says how many",
            IMPORTING: "still saving; refresh again in a minute, or poll records.import status with "
                       "import.continuation",
            UP_TO_DATE: "nothing new in what was fetched; nothing was written",
            RETRY_LATER: "the provider asked to wait retry_after_seconds; nothing was fetched or saved",
            IMPORT_FAILED: "saving stopped part-way; what was saved stays, and refreshing again retries the rest",
        },
        "more_available": "true when the call stopped before the newest items: refresh again",
        "never": [
            "stores a password or token: the account is a public username",
            "removes a stored item when the source deletes one",
            "keeps a window between calls: the next call starts from the newest stored item, less the overlap",
            "fetches an item that reaches the source more than the overlap after its own time, such as a late "
            "back-fill",
            "fetches history older than the newest page on a first refresh",
        ],
        "overlap": "each call fetches again from shortly before the newest stored item, so a late item is kept; an "
                   "item that the source changed there is updated only when the same call saves a new item",
        "limits": [
            "items in one second beyond one page stall paging at that second",
            "an overlap holding more items than one call fetches is fetched again by every call",
            "a call sent again with the same items repeats the first reply's import count",
            "a long call can end before its import settles; sending it again finishes it",
        ],
    }
