"""The target check of an unknown outcome: does the target already hold what the save set?

A save whose outcome is unknown (`MUTATION_OUTCOME_UNKNOWN`) may or may not have committed. Where its operation entry
names a collection row and the argument that holds the values it sets (`operation_entries.Custody.profile`, `values`),
one read of that row settles the question for `update` and `append`: every sent field holds exactly the sent value, so
the save is inferred applied. Anything else answers `unknown`: a row that is missing or differs may still be a commit
that a later write changed, and a target without a reader is checked by the owner.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, Literal

from . import collection_profiles, collection_refs, operation_entries, page_ids

log = logging.getLogger(__name__)

Verdict = Literal["match", "unknown"]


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
    named = dict(zip((path[0] for path in custody.target), custody.target_values(leaf), strict=True))
    collection, is_row = named.get("collection"), _row_matcher(named)
    if not isinstance(collection, str) or is_row is None:
        return "unknown"
    column = collection_profiles.profile_for(custody.profile).item_id_property
    wanted = [str(field) for field in sent]
    query = _query(vault_root, custody.profile)
    continuation: str | None = None
    for _ in range(collection_refs._MAX_SCAN_PAGES):  # noqa: SLF001 - the one scan bound `bind_item` uses
        reply = query(collection=collection, columns=[column, *wanted], limit=collection_refs._SCAN_LIMIT,  # noqa: SLF001
                      continuation=continuation)
        for row in reply.get("rows", ()):
            if isinstance(row, Mapping) and isinstance(row.get(column), str) and is_row(row[column]):
                return "match" if all(row.get(field) == sent[field] for field in wanted) else "unknown"
        continuation = reply.get("continuation")
        if not continuation:
            break
    return "unknown"


def _query(vault_root: Any, profile: str) -> Callable[..., Mapping[str, Any]]:
    """The profile command's own leaf query, as `collection_refs.bind_item` reads a row."""
    from . import plan_memory, record_memory

    if profile == "planning":
        return lambda **kw: plan_memory.plan_memory(vault_root, "query", lifecycle="all", **kw)
    return lambda **kw: record_memory.record_memory(vault_root, "query", **kw)


def _row_matcher(named: Mapping[str, Any]) -> Callable[[str], bool] | None:
    """Whether a row's key is the one the save named: by its key argument, else by its versioned id's head.

    The custody target of a row save is its collection, its versioned id and its key argument (`item_key` or
    `plan_id`), so any other string among them is the key.
    """
    key = next((value for name, value in named.items()
                if name not in ("collection", "item_id") and isinstance(value, str) and value), None)
    if key is not None:
        return lambda row_key: row_key == key
    item_id = named.get("item_id")
    if isinstance(item_id, str) and item_id:
        head = collection_refs.id_head(item_id)
        return lambda row_key: page_ids.part_head(row_key) == head
    return None
