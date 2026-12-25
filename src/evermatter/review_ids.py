"""The short id an agent names one review item by, and how a decision binds it.

A review item carries a `ref` that names it and a `fingerprint` that names the signal as read. A held
pack item keeps both for direct lookup across pages. The usual id is `<head of ref>.<tail of fingerprint>`. Triage binds it before writer admission: the item that
still holds the ref and the fingerprint supplies the guards the decision needs, and a stale id is
refused with the current one. A stored due entry binds its own id (`bind_decision`); the review
queues are read for any other id (`bind`).

A reply hands out the `ref` beside the id, so a decision takes either. A ref names no version. The
ref of a page's item (`is_item_ref`) is not bound here: the decision takes the item that the review
surface lists, with every signal of its page. Any other ref binds to its item as it is now (`bind`).
"""

from __future__ import annotations

import functools
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import attention, context_refs, page_ids, relation_queue, review_state
from .cli_ops import OpError
from .public_tools import REVIEW_QUEUES

#: The queues a decision scans for an id: every queue that list_review_items lists, so an id that a
#: listing gave is found where it came from. One source: the listing's own queue table.
QUEUE_MODES: tuple[str, ...] = tuple(dict.fromkeys(REVIEW_QUEUES.values()))
RELATION_QUEUE_MODES: tuple[str, ...] = (REVIEW_QUEUES["relation_suggestions"],)
#: The limit of a whole read: each queue lists every item, or clamps to its own maximum page.
_WHOLE = sys.maxsize


def item_id(item: Mapping[str, Any]) -> str | None:
    ref, fingerprint = item.get("ref"), item.get("fingerprint")
    if isinstance(ref, str) and isinstance(fingerprint, str):
        if context_refs.parse_ref(ref, attention.HOLD_REVIEW_NAMESPACE) is not None:
            return f"{ref}#{fingerprint}"
        return page_ids.part_id(ref, fingerprint)
    return None


def head_of(item: str) -> str:
    """The part of an item's id that names the item, from its id or its ref."""
    return page_ids.part_head(item) if _is_ref(item) else item.partition(".")[0]


def _is_ref(item: str) -> bool:
    return context_refs.parse_ref(item) is not None


def is_item_ref(item: str) -> bool:
    """Whether `item` is the ref of a page's review item, which several signals of the page can share."""
    rest = context_refs.parse_ref(item, review_state.REVIEW_NAMESPACE)
    return rest is not None and "/" not in rest  # a further path segment names another kind of item


def mark_items(result: Any) -> Any:
    """`result` with an `id` on every review item in it, at any depth (queues nest items in groups)."""
    if isinstance(result, dict):
        if (found := item_id(result)) is not None:
            result["id"] = found
        for value in result.values():
            mark_items(value)
    elif isinstance(result, list):
        for value in result:
            mark_items(value)
    return result


def marks_items(read: Callable[..., Any]) -> Callable[..., Any]:
    """Decorate a review reader so each item it returns carries its id."""

    @functools.wraps(read)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return mark_items(read(*args, **kwargs))

    return wrapper


def _items(result: Any) -> list[Mapping[str, Any]]:
    found: list[Mapping[str, Any]] = []
    if isinstance(result, Mapping):
        if item_id(result) is not None:
            found.append(result)
        for value in result.values():
            found += _items(value)
    elif isinstance(result, list):
        for value in result:
            found += _items(value)
    return found


def bind(
    read: Callable[..., Any], *, item: str, modes: tuple[str, ...] = QUEUE_MODES
) -> dict[str, str]:
    """The `ref`, `expected_fingerprint` and `source_path` (a relation suggestion's page) that `item` stands for.

    `read(mode=..., limit=..., [state=...])` is the review reader. It reads each queue whole, so
    an item ranked anywhere binds, and records no surfacing. The first queue of `modes` that holds
    the id's head decides; a held head with another version is stale. After every queue, the
    families that no listing shows are read by name: a save's own question hands out their ids.
    """
    head = head_of(item)
    queues: list[dict[str, Any]] = [{"mode": mode} for mode in modes]
    if modes == QUEUE_MODES:
        queues.append({"mode": REVIEW_QUEUES["due"], "categories": list(attention.UNLISTED_CATEGORIES)})
    for queue in queues:
        try:
            # `state="all"` lets a dismissed or snoozed item be found to reopen; a queue without
            # states ignores it.
            with attention.lookup():
                reply = read(**queue, limit=_WHOLE, state="all")
        except (ValueError, OpError):
            # A queue this principal or vault cannot read holds no item to bind; the next one may.
            continue
        if modes == RELATION_QUEUE_MODES and isinstance(reply, Mapping) and reply.get("retryable") is True:
            raise OpError(
                "REVIEW_REFRESH_REQUIRED",
                "The relation queue cannot confirm candidates yet. List the relation suggestions again and retry.",
            )
        held = [
            candidate for candidate in _items(reply)
            if page_ids.part_head(str(candidate["ref"])) == head
        ]
        if not held:
            continue
        return _bound(item, held[0])
    raise OpError(
        "ITEM_NOT_FOUND",
        f"review item {item} is on no review queue; list the review items for the current ids.",
    )


def _bound(item: str, current: Mapping[str, Any]) -> dict[str, str]:
    """What `item` stands for, given the item that its head names now; another version is stale."""
    same_ref = _is_ref(item) and context_refs.stored(item) == context_refs.stored(str(current["ref"]))
    if item_id(current) != item and not same_ref:
        raise OpError(
            "STALE_ITEM",
            f"review item {item} is stale; it now has id {item_id(current)}. "
            "List the review items again and retry with the current id.",
            details={"current_id": item_id(current)},
        )
    bound = {"ref": str(current["ref"]), "expected_fingerprint": str(current["fingerprint"])}
    if relation_queue.is_relation_ref(bound["ref"]) and isinstance(current.get("from"), str):
        bound["source_path"] = current["from"]
    return bound


def bind_shown(vault_root: Path, item: str) -> dict[str, str] | None:
    """`bind` for a relation suggestion that a listing cut at the deadline showed, from its own page.

    A whole read shows only the first pages in rank, so it can miss a suggestion that such a listing
    showed. None when no such listing showed it, or its page offers it no longer.
    """
    current = relation_queue.shown_review(vault_root, head_of(item))
    return None if current is None else _bound(item, current)


def bind_decision(
    read: Callable[..., Any], *, item: str, stored: list[tuple[str, str]]
) -> dict[str, str]:
    """What a triage decision's `item` stands for: its stored due entry, else what `bind` finds.

    `stored` holds the `(ref, fingerprint)` of each stored due entry with the item's head
    (`due_state.stored_by_head`). A due entry's id is given out by responses that are not review
    listings, for families that no listing holds, so only the stored entry can bind it.

    Only the entry's own id binds here. A listed item can fuse a stored entry with other signals
    of its page under the same reference, and only its queue knows that fingerprint, so an id
    that is not a stored entry's exact id binds from the queues as before.
    """
    for ref, fingerprint in stored:
        if page_ids.part_id(ref, fingerprint) == item:
            return {"ref": ref, "expected_fingerprint": fingerprint}
    return bind(read, item=item)
