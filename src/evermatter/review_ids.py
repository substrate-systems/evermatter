"""The short id an agent names one review item by, and how a decision binds it.

A review item carries a `ref` that names it and a `fingerprint` that names the signal as read. A held
pack item keeps both for direct lookup across pages. The usual id is `<head of ref>.<tail of fingerprint>`. Triage binds it before writer admission: the item that
still holds the ref and the fingerprint supplies the guards the decision needs, and a stale id is
refused with the current one.

A decision looks for its item in the stored due entries first, which also know the pages that were
committed a moment ago (`due_state.stored_by_head`), and checks what it finds on the item's own page.
Any other id takes one complete read of the review queues, on the request thread and within the
request's budget (`request_side`). The leaf checks the item's pages again before it records anything
(`item_to_decide`).
"""

from __future__ import annotations

import functools
import itertools
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    attention,
    context_refs,
    page_ids,
    relation_queue,
    request_budget,
    request_side,
    review_lookup,
    review_state,
)
from .cli_ops import OpError
from .public_tools import REVIEW_QUEUES

RELATION_QUEUE_MODES: tuple[str, ...] = (REVIEW_QUEUES["relation_suggestions"],)
#: The reads that together hold every item a decision can put down, as `(mode, arguments)`. The other
#: queues of `REVIEW_QUEUES` are parts of the first, or list what this decision does not take.
DECISION_READS: tuple[tuple[str, dict[str, Any]], ...] = (
    (REVIEW_QUEUES["due"], {"categories": list(attention.DECIDABLE_CATEGORIES)}),
    (REVIEW_QUEUES["activation"], {}),
    (REVIEW_QUEUES["relation_suggestions"], {}),
    (REVIEW_QUEUES["imports"], {}),
    (REVIEW_QUEUES["upkeep"], {}),
)
#: The limit of a whole read: each queue lists every item, or clamps to its own maximum page.
_WHOLE = sys.maxsize
#: The most queues of one page whose combinations are tried. An allowance: each more doubles them.
_COMBINED_QUEUES_CAP = 10


def item_id(item: Mapping[str, Any]) -> str | None:
    """The id of one review item, or None for what no decision by id can take."""
    ref, fingerprint = item.get("ref"), item.get("fingerprint")
    if isinstance(ref, str) and isinstance(fingerprint, str):
        if context_refs.parse_ref(ref, attention.HOLD_REVIEW_NAMESPACE) is not None:
            return f"{ref}#{fingerprint}"
        categories = item.get("categories")
        if _page_item(ref) and isinstance(categories, list) and not attention.decidable(categories):
            return None
        return page_ids.part_id(ref, fingerprint)
    return None


def _page_item(ref: str) -> bool:
    """Whether `ref` is the plain review reference of an attention or activation item."""
    try:
        review_state.parse_review_ref(ref)
    except ValueError:
        return False
    return True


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


def _not_found(item: str) -> OpError:
    return OpError(
        "ITEM_NOT_FOUND",
        f"review item {item} is on no review queue; list the review items for the current ids.",
    )


def _stale(item: str, current: str | None) -> OpError:
    return OpError(
        "STALE_ITEM",
        f"review item {item} is stale; it now has id {current}. "
        "List the review items again and retry with the current id.",
        details={"current_id": current},
    )


def bind_relation(vault_root: Path, read: Callable[..., Any], *, item: str) -> dict[str, str]:
    """The `ref`, `expected_fingerprint` and `source_path` that a relation suggestion's id or ref stands for.

    `read(mode=..., limit=..., state=...)` is the review reader, which reads the queue off the store thread.
    """
    if relation_queue.is_relation_ref(item):
        found = _relation_candidate(vault_root, item)
        return {
            "ref": item, "expected_fingerprint": found.fingerprint, "source_path": str(found.candidate["from"]),
        }
    return request_side.off_store_thread(
        vault_root, ("relation-item", str(vault_root), item), lambda: _within_budget(vault_root, lambda: _bind_relation(read, item)),
    )


def _relation_candidate(vault_root: Path, ref: str) -> relation_queue.ResolvedCandidate:
    return request_side.off_store_thread(
        vault_root, ("relation-ref", str(vault_root), ref),
        lambda: _within_budget(vault_root, lambda: relation_queue.resolve_candidate(vault_root, ref)),
    )


def _within_budget(vault_root: Path, work: Callable[[], Any]) -> Any:
    """`work` under the request's budget. A read that the budget stopped refuses as not finished.

    A caller that bound its own allowance keeps it, with its store bounds, and hears of its end itself.
    """
    if request_budget.current_checkpoint() is not None:
        return work()
    try:
        with attention.whole_lookup(vault_root):
            return work()
    except OpError as error:
        if error.code == "REVIEW_QUEUES_WARMING":
            error.details.setdefault("committed", False)
        raise


def _passing(error: Exception) -> bool:
    """Whether a queue's refusal ends by itself, so that the queue was not read."""
    return isinstance(error, OpError) and error.details.get("status") == "retryable"


def _bind_relation(read: Callable[..., Any], item: str) -> dict[str, str]:
    head = item.partition(".")[0]
    for mode in RELATION_QUEUE_MODES:
        try:
            with review_lookup.lookup():
                reply = read(mode=mode, limit=_WHOLE, state="all")
        except (ValueError, OpError) as error:
            if _passing(error):
                raise
            # A queue this principal or vault cannot read holds no item to bind.
            continue
        if isinstance(reply, Mapping) and reply.get("retryable") is True:
            raise OpError(
                "REVIEW_REFRESH_REQUIRED",
                "The relation queue cannot confirm candidates yet. List the relation suggestions again and retry.",
            )
        held = [row for row in _items(reply) if page_ids.part_head(str(row["ref"])) == head]
        if not held:
            continue
        if item_id(held[0]) != item:
            raise _stale(item, item_id(held[0]))
        return _bound(held[0])
    raise _not_found(item)


def _bound(row: Mapping[str, Any]) -> dict[str, str]:
    bound = {"ref": str(row["ref"]), "expected_fingerprint": str(row["fingerprint"])}
    if relation_queue.is_relation_ref(bound["ref"]) and isinstance(row.get("from"), str):
        bound["source_path"] = row["from"]
    return bound


@dataclass(frozen=True)
class _Found:
    """One item that a complete read held, with the versions of its pages at that read."""

    bound: dict[str, str]
    item: attention.AttentionItem | None = None
    pages: Mapping[str, str | None] | None = None


def _page_versions(vault_root: Path, item: attention.AttentionItem) -> dict[str, str | None]:
    """The content hash of each page that the item names; None for one that is no readable page."""
    from . import find

    paths = {item.path, *(path for reason in item.reasons for path in reason.get("related_paths") or ())}
    versions: dict[str, str | None] = {}
    for path in sorted(paths):
        page = find._CACHE.get(Path(vault_root) / path, Path(vault_root))
        versions[path] = (relation_queue._page_content_hash(page) or None) if page is not None else None
    return versions


def _decision_key(vault_root: Path, ref: str, fingerprint: str | None) -> tuple[Any, ...]:
    return ("decision", str(vault_root), context_refs.stored(ref), fingerprint)


def _index_behind() -> OpError:
    return OpError(
        "REVIEW_QUEUES_WARMING",
        "The list of open review items does not hold the newest pages yet, so nothing was decided.",
        "Retry the same call with the same arguments.",
        details={
            "committed": False,
            "user_summary": "That review item could not be opened yet. Nothing was decided.",
            "retry_after_ms": attention.QUEUES_WARMING_RETRY_MS,
        },
    )


def bind_decision(vault_root: Path, read: Callable[..., Any], *, item: str) -> dict[str, str]:
    """What a triage decision's `item`, a short id or a review ref, stands for.

    Due entries answer first: responses that are not review listings give their ids out, and an entry
    that its page still yields is current. Only the entry's own id binds there. A listed item can fuse
    an entry with other signals of its page under the same reference, and only a queue read knows that
    fingerprint.

    A restricted audience is served fingerprints recomposed over what it may see, and the stored
    entries are the owner's. Its ids bind only from the queues it can read.
    """
    from . import due_state
    from .governance import egress

    if context_refs.parse_ref(item, review_state.REVIEW_NAMESPACE) is not None:
        return _bind_named(vault_root, item)
    behind = False
    if not egress.caller_restricted(Path(vault_root)):
        try:
            stored = due_state.stored_by_head(vault_root, item.partition(".")[0])
        except due_state.IndexBehind:
            stored, behind = [], True
        for ref, fingerprint in stored:
            if page_ids.part_id(ref, fingerprint) == item and (
                not _page_item(ref)
                or attention.item_from_page(vault_root, ref, expected_fingerprint=fingerprint) is not None
            ):
                return {"ref": ref, "expected_fingerprint": fingerprint}
        for ref, _fingerprint in stored:
            # A family that one page's check settles shares its reference with no other queue, so
            # what the page yields now is the item's current state.
            now = attention.item_from_page(vault_root, ref) if _page_item(ref) else None
            if now is None or now.fingerprint is None:
                continue
            current = page_ids.part_id(ref, now.fingerprint)
            if current != item:
                raise _stale(item, current)
            return {"ref": ref, "expected_fingerprint": now.fingerprint}
    if (ref := _vocabulary_item(vault_root, item)) is not None:
        return {"ref": ref}  # its decision carries the fingerprint itself
    if behind:
        raise _index_behind()
    found = _off_store_thread(vault_root, ("item", str(vault_root), item), lambda: _complete_read(vault_root, read, item))
    if found.item is not None:
        ref, fingerprint = found.bound["ref"], found.bound["expected_fingerprint"]
        request_side.keep(_decision_key(vault_root, ref, fingerprint), found)
    return dict(found.bound)


def _vocabulary_item(vault_root: Path, item: str) -> str | None:
    """The ref of the vocabulary item with this id. The review state holds them all, so no queue is read."""
    from . import vocabulary_review

    held = vocabulary_review.by_id_head(vault_root, item.partition(".")[0])
    if held is None:
        return None
    if item_id(held) != item:
        raise _stale(item, item_id(held))
    return str(held["ref"])


def _off_store_thread(vault_root: Path, key: Any, work: Callable[[], _Found]) -> _Found:
    try:
        return request_side.off_store_thread(vault_root, key, work)
    except OpError as error:
        if error.code == "REVIEW_QUEUES_WARMING":
            error.details.setdefault("committed", False)
        raise


def _look_up(vault_root: Path, ref: str, fingerprint: str | None) -> _Found:
    """The item that a plain review ref names, kept for the leaf under that ref and fingerprint."""

    def work() -> _Found:
        item = attention.item_for_decision(vault_root, ref, expected_fingerprint=fingerprint)
        return _Found(
            {"ref": ref, "expected_fingerprint": str(item.fingerprint)}, item, _page_versions(vault_root, item)
        )

    return _off_store_thread(vault_root, _decision_key(vault_root, ref, fingerprint), work)


def _bind_named(vault_root: Path, ref: str) -> dict[str, str]:
    """A decision by reference: it binds the item as it stands now."""
    if relation_queue.is_relation_ref(ref):
        found = _relation_candidate(vault_root, ref)
        return {
            "ref": ref, "expected_fingerprint": found.fingerprint, "source_path": str(found.candidate["from"]),
        }
    if not _page_item(ref):
        return {"ref": ref}  # each other family finds its own item by its reference
    current = attention.item_from_page(vault_root, ref)
    if current is not None:
        return {"ref": ref, "expected_fingerprint": str(current.fingerprint)}
    try:
        found = _look_up(vault_root, ref, None)
    except ValueError:
        raise _not_found(ref) from None
    request_side.keep(_decision_key(vault_root, ref, found.bound["expected_fingerprint"]), found)
    return dict(found.bound)


def bind_reference(vault_root: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    """The arguments of a decision that names its item by `ref`, with what that reference needs looked up.

    An item that is missing is no refusal here: the leaf refuses it, or clears the stance that a
    reference to a pair no queue lists still names.
    """
    ref = arguments.get("ref")
    if not isinstance(ref, str):
        return arguments
    if relation_queue.is_relation_ref(ref) and arguments.get("source_path") is None:
        found = _relation_candidate(vault_root, ref)
        return {**arguments, "source_path": str(found.candidate["from"])}
    if _page_item(ref):
        fingerprint = arguments.get("expected_fingerprint")
        if attention.item_from_page(vault_root, ref, expected_fingerprint=fingerprint) is None:
            try:
                _look_up(vault_root, ref, fingerprint)
            except ValueError:
                pass
    return arguments


def item_to_decide(
    vault_root: Path, ref: str, *, expected_fingerprint: str | None = None
) -> attention.AttentionItem:
    """The item that a decision's leaf records on, checked again now. It reads the item's own pages only.

    A caller that bound nothing, such as a direct one, takes the whole look-up here.
    """
    if not _page_item(ref):
        # Another family's item is found by its own reference, without a queue read.
        return attention.item_by_ref(vault_root, ref, expected_fingerprint=expected_fingerprint)
    found = request_side.recall(_decision_key(vault_root, ref, expected_fingerprint))
    if found is None:
        item = attention.item_from_page(vault_root, ref, expected_fingerprint=expected_fingerprint)
        if item is not None:
            return item
        if not request_side.in_leaf():
            return attention.item_for_decision(vault_root, ref, expected_fingerprint=expected_fingerprint)
    elif not found.pages or _page_versions(vault_root, found.item) == found.pages:
        return found.item
    raise ValueError(
        "REVIEW_ITEM_CHANGED: a page of this item changed while the decision was being saved, so "
        f"nothing was decided; refresh the worklist and inspect {ref} again"
    )


def _complete_read(vault_root: Path, read: Callable[..., Any], item: str) -> _Found:
    """Find `item` in the queues that a decision can take, or refuse it for what the read proved.

    The read runs within the request's budget, checked between queues. ITEM_NOT_FOUND and STALE_ITEM
    need a complete read; any part that was not read refuses with the retryable REVIEW_QUEUES_WARMING.
    """
    with attention.whole_lookup(vault_root):
        found, refusal, older_pass = _read_queues(vault_root, read, item, own_pass=False)
        if found is None and older_pass:
            # The held pass can predate the page that raised, changed or closed the item.
            found, refusal, _older = _read_queues(vault_root, read, item, own_pass=True)
    if found is not None:
        return found
    raise refusal or _not_found(item)


def _read_queues(
    vault_root: Path, read: Callable[..., Any], item: str, *, own_pass: bool
) -> tuple[_Found | None, Exception | None, bool]:
    from .governance import egress

    head = item.partition(".")[0]
    current: str | None = None
    failed: Exception | None = None
    restricted = egress.caller_restricted(Path(vault_root))
    with review_lookup.lookup(own_pass=own_pass) as seen:
        for mode, arguments in DECISION_READS:
            request_budget.checkpoint()
            try:
                # `state="all"` lets a dismissed or snoozed item be found to reopen; a queue without
                # states ignores it.
                reply = read(mode=mode, limit=_WHOLE, state="all", **arguments)
            except (ValueError, OpError) as error:
                # A queue that another audience cannot read holds nothing for it to bind.
                if not restricted or _passing(error):
                    failed = failed or error
                continue
            for row in _items(reply):
                if page_ids.part_head(str(row["ref"])) != head:
                    continue
                for candidate in _as_listed(vault_root, row, ordinary=mode == REVIEW_QUEUES["due"]):
                    if item_id(candidate) == item:
                        return _found(vault_root, candidate), None, seen.older_pass
                    current = current or item_id(candidate)
    if seen.unread:
        return None, attention.queues_warming(vault_root), seen.older_pass
    if failed is not None:
        return None, failed, seen.older_pass
    return None, _stale(item, current) if current is not None else None, seen.older_pass


def _found(vault_root: Path, row: Mapping[str, Any]) -> _Found:
    bound = _bound(row)
    if not isinstance(row.get("reasons"), list) or not _page_item(bound["ref"]):
        return _Found(bound)
    item = attention.AttentionItem(
        path=str(row["path"]), score=float(row.get("score") or 0.0), severity=str(row.get("severity") or ""),
        categories=list(row["categories"]), reasons=list(row["reasons"]),
        proposed_fix=str(row.get("proposed_fix") or ""), item_id=review_state.parse_review_ref(bound["ref"]),
        ref=bound["ref"], target_ref=str(row["target_ref"]), related_refs=list(row.get("related_refs") or ()),
        fingerprint=bound["expected_fingerprint"], state=row.get("state"),
        triage_components=row.get("triage_components"), page_changed=bool(row.get("page_changed")),
    )
    return _Found(bound, item, _page_versions(vault_root, item))


def _as_listed(vault_root: Path, row: Mapping[str, Any], *, ordinary: bool) -> Iterator[Mapping[str, Any]]:
    """`row` as each list of its queues shows it, the ordinary list first.

    One page's findings of several queues fuse into one item, and a list of some of those queues shows
    the same reference with the fingerprint of those alone. The whole read holds them all, so each
    combination is composed from it.
    """
    categories, reasons = row.get("categories"), row.get("reasons")
    if not (_page_item(str(row["ref"])) and isinstance(categories, list) and isinstance(reasons, list)):
        yield row
        return
    usual = [name for name in categories if not ordinary or name in attention.DEFAULT_ATTENTION_CATEGORIES]
    item = _found(vault_root, row).item if usual != categories else None
    if usual and item is not None:
        listed = _part(vault_root, row, usual)
        # The usual item shares its reference with signals that its list does not show. A decision on
        # it puts those down too, as one by reference does.
        listed["triage_components"] = [
            pair for pair in review_state.component_fingerprints(vault_root, item, with_category=True)
            if pair[0] not in usual and pair[1] != listed["fingerprint"]
        ] or None
        yield listed
    yield row
    if len(categories) > _COMBINED_QUEUES_CAP:
        review_lookup.note_unread()
        return
    for size in range(1, len(categories)):
        for chosen in itertools.combinations(categories, size):
            if list(chosen) != usual:
                yield _part(vault_root, row, list(chosen))


def _part(vault_root: Path, row: Mapping[str, Any], categories: list[str]) -> dict[str, Any]:
    reasons = [reason for reason in row["reasons"] if reason.get("category") in categories]
    paths = sorted({
        path for reason in reasons for path in reason.get("related_paths") or () if path != row["path"]
    })
    refs = review_state.refs_for_paths(vault_root, paths) if paths else {}
    related = [refs[path] for path in paths if path in refs]
    return {
        **row, "categories": categories, "reasons": reasons, "related_refs": related,
        "fingerprint": review_state.fingerprint(
            target_ref=str(row["target_ref"]), categories=categories, reasons=reasons, related_refs=related,
        ),
    }
