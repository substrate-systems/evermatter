"""The target of a covered save: its key, and the check of an unknown outcome against it.

A target key names what a save writes, so a later save to the same target finds a kept row with
one point lookup (OpenSpec keep-every-write-attempt, decision 15). A collection row's key is its
collection id and its row's head; any other target's key is its declared target values.

Does the target already hold what the save set?

A save whose outcome is unknown (`MUTATION_OUTCOME_UNKNOWN`) may or may not have committed. Where its operation entry
names a collection row and the argument that holds the values it sets (`operation_entries.Custody.profile`, `values`),
one read of that row settles the question for `update` and `append`: every sent field holds exactly the sent value, so
the save is inferred applied. Anything else answers `unknown`: a row that is missing or differs may still be a commit
that a later write changed, and a target without a reader is checked by the owner.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from typing import Any, Literal

from . import collection_profiles, collection_refs, memory_refs, operation_entries, page_ids
from .cli_ops import OpError

log = logging.getLogger(__name__)

Verdict = Literal["match", "unknown"]
#: A target key: the collection part and the item part. The item part is `WHOLE` where the target is
#: one value, and None where no item could be derived: no lookup matches that row.
Key = tuple[str, str | None]
WHOLE = ""


def key(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
        result: Mapping[str, Any] | None = None, *, for_resend: bool = False) -> Key | None:
    """The target key of the save `leaf` makes, from its committed `result` where that names a row.

    None where the call names no target. Never raises: an unreadable collection gives no key.
    """
    try:
        return _key(vault_root, custody, leaf, result or {}, for_resend=for_resend)
    except Exception:  # noqa: BLE001 - a key that cannot be read only leaves the row to the owner
        log.debug("a save's target key could not be read", exc_info=True)
        return None


def _key(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
         result: Mapping[str, Any], *, for_resend: bool) -> Key | None:
    if custody.binding == "relation_review":
        # A committed acceptance names the canonical source and review ref. A kept
        # acceptance passes the same fields from the explicit binding it saved.
        path, ref = result.get("path"), result.get("ref")
        return (path, ref) if isinstance(path, str) and isinstance(ref, str) else None
    values = custody.target_values(leaf)
    # The resend index uses the argument key for saves without a row-values projection.
    if custody.profile is None or for_resend and custody.values is None:
        if values[0] is None:
            return None
        rest = values[1:]
        item = WHOLE if not rest else _text(rest[0]) if len(rest) == 1 else _text(list(rest))
        return _text(values[0]), item
    named = dict(zip((path[0] for path in custody.target), values, strict=True))
    collection, item_key = result.get("collection_id"), result.get("item_key")
    if isinstance(collection, str) and isinstance(item_key, str):
        return collection, page_ids.part_head(item_key)
    return _row_key(vault_root, custody, leaf, named)


def _row_key(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
             named: Mapping[str, Any]) -> Key | None:
    """A collection row's key from the call alone: its collection's id and its row's head."""
    from . import record_governance, structured_collections

    selector = named.get("collection")
    if not isinstance(selector, str) or not selector:
        return None
    kind, value = _named_row(named, custody.profile or "")
    if kind == "key":
        head: str | None = page_ids.part_head(value)
    elif kind == "item_id":
        head = collection_refs.id_head(value)
    else:
        head = None
    collection = memory_refs.normalize_id(selector.strip())
    if collection is not None and head is not None:
        return collection, head
    path = collection_refs.resolve_collection(vault_root, selector, profile=custody.profile or "")
    manifest = record_governance.resolve_collection_without_receipt(vault_root, path)
    if head is None:
        sent = leaf.get(custody.values) if custody.values else None
        # A row the call names by no key or id: the natural key its values derive, as the save does.
        derive = structured_collections.derived_item_key
        derived = derive(manifest, sent) if isinstance(sent, Mapping) else None
        head = page_ids.part_head(derived) if derived else None
    return manifest.collection_id, head


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def check(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> Verdict:
    """Read the target of `custody` once. Never raises: an unreadable target is `unknown`."""
    try:
        return _check(vault_root, custody, leaf)
    except Exception:  # noqa: BLE001 - a failed read leaves the outcome for the owner
        log.debug("a target check could not read its row", exc_info=True)
        return "unknown"


def _check(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> Verdict:
    if custody.effect == "create" or custody.profile is None or custody.values is None:
        return "unknown"
    sent = leaf.get(custody.values)
    if not isinstance(sent, Mapping) or not sent:
        return "unknown"
    wanted = [str(field) for field in sent]
    row = find_row(vault_root, custody, leaf, wanted)
    if row is None:
        return "unknown"
    return "match" if all(row.get(field) == sent[field] for field in wanted) else "unknown"


def find_row(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
             columns: list[str] | None) -> Mapping[str, Any] | None:
    """The row that `leaf` names, read with its key column and `columns` by the profile's own query.

    None where no readable row matches. An incomplete read or ambiguous match raises, as the row
    binder does. With no projection, the query returns only the fields the caller may read.
    """
    if custody.profile is None:
        return None
    named = dict(zip((path[0] for path in custody.target), custody.target_values(leaf), strict=True))
    collection = named.get("collection")
    kind, value = _named_row(named, custody.profile)
    if not isinstance(collection, str) or kind is None:
        return None
    answered, row = _store_row(vault_root, collection, kind, value, custody.profile, columns)
    if answered:
        return row
    is_row = _row_matcher(named, custody.profile)
    assert is_row is not None
    column = collection_profiles.profile_for(custody.profile).item_id_property
    query = _query(vault_root, custody.profile)
    projection = None if columns is None else list(dict.fromkeys((column, *columns)))
    limit = collection_refs._SCAN_LIMIT  # noqa: SLF001 - the page size used by bind_item
    found = None
    continuation: str | None = None
    for _ in range(collection_refs._MAX_SCAN_PAGES):  # noqa: SLF001 - the one scan bound `bind_item` uses
        reply = query(collection=collection, columns=projection, limit=limit,
                      continuation=continuation)
        rows = reply.get("rows")
        if reply.get("withheld") or not isinstance(rows, (list, tuple)):
            break
        for row in rows:
            if isinstance(row, Mapping) and isinstance(row.get(column), str) and is_row(row[column]):
                if found is not None:
                    raise OpError(
                        "AMBIGUOUS_ITEM", "The id names more than one row of this collection."
                    )
                found = row
        continuation = reply.get("continuation")
        if not continuation:
            if not reply.get("truncated"):
                return found
            break
    raise OpError("ITEM_SCAN_INCOMPLETE", "Evermatter could not finish reading the target row.")


def _store_row(vault_root, collection, kind, value, profile, columns):
    """Use a store point read only when the served collection owns this target."""
    from . import request_budget
    from .collection_store import ownership, preview, runtime

    if preview.bound_writer(vault_root) is None:
        # A file collection does not need to borrow the writer or wait for it to open.
        if collection_refs.names_a_manifest(collection.strip()):
            if ownership.current(vault_root).selected(vault_root, collection) is None:
                return False, None
        elif not runtime.writer_admitted(vault_root):
            return False, None

    def read():
        writer = preview.bound_writer(vault_root)
        if writer is None:
            return False, None
        with writer.read_snapshot():
            selector = collection_refs.resolve_collection(vault_root, collection, profile=profile)
            key = value
            if kind == "item_id":
                try:
                    bound = preview.bind_row(vault_root, selector, value, profile=profile, stale_ok=True)
                except OpError as error:
                    if error.code == collection_refs.ROW_NOT_FOUND:
                        return True, None
                    raise
                if bound is None:
                    return False, None
                key = bound["item_key"]
            return preview.read_keyed_row(vault_root, selector, key, profile=profile, columns=columns)

    answer = runtime.read_served(vault_root, read)
    request_budget.checkpoint()
    return answer


def _query(vault_root: Any, profile: str) -> Callable[..., Mapping[str, Any]]:
    """The profile command's own leaf query, as `collection_refs.bind_item` reads a row."""
    from . import plan_memory, record_memory

    if profile == "planning":
        return lambda **kw: plan_memory.plan_memory(vault_root, "query", lifecycle="all", **kw)
    return lambda **kw: record_memory.record_memory(vault_root, "query", **kw)


def _row_matcher(named: Mapping[str, Any], profile: str) -> Callable[[str], bool] | None:
    """Whether a row's key is the one the save named: by its key argument, else its id's head."""
    kind, value = _named_row(named, profile)
    if kind == "key":
        return lambda row_key: row_key == value
    if kind == "item_id":
        head = collection_refs.id_head(value)
        return lambda row_key: page_ids.part_head(row_key) == head
    return None


def _named_row(
    named: Mapping[str, Any], profile: str,
) -> tuple[Literal["key", "item_id", None], str]:
    """How the save names its row: as a row reference or an explicit key.

    The custody target of a row save is its collection, its versioned id and its key argument (`item_key` or
    `plan_id`), so any other string among them is the key.
    """
    item_id = named.get("item_id")
    if isinstance(item_id, str) and item_id:
        reference = collection_refs.row_reference(item_id, profile=profile)
        key = memory_refs.normalize_id(reference)
        return ("item_id", reference) if key is None else ("key", key)
    key = next((value for name, value in named.items()
                if name not in ("collection", "item_id") and isinstance(value, str) and value), None)
    if key is not None:
        return "key", key
    return None, ""
