"""The short id an agent names one review item by, and how a decision binds it.

A review item carries a `ref` that names it and a `fingerprint` that names the signal as read. A held
pack item keeps both for direct lookup across pages. The usual id is `<head of ref>.<tail of fingerprint>`. Triage binds it before writer admission: the item that
still holds the ref and the fingerprint supplies the guards the decision needs, and a stale id is
refused with the current one.

A decision looks for its item in the stored due entries first, and checks what it finds on the item's
own page. Any other id takes one look-up on the request thread, within the request's budget
(`request_side`): the pages that were committed a moment ago (`due_state.check_newer_pages`), then a
complete read of the review queues. The leaf checks the item's pages again before it records anything
(`item_to_decide`).

Accepting a relation suggestion is a save that the intake can queue, so its look-up cannot come back
to the request thread. The thread that sends the save finds the suggestion's page first
(`suggestion_look_up`), and the leaf checks that one suggestion on its page (`bind_suggestion`).
"""

from __future__ import annotations

import functools
import sys
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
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
#: queues of `REVIEW_QUEUES` are parts of the last, or list what this decision does not take. The small
#: queues come first: a whole-vault pass can take the whole budget.
DECISION_READS: tuple[tuple[str, dict[str, Any]], ...] = (
    (REVIEW_QUEUES["upkeep"], {}),
    (REVIEW_QUEUES["imports"], {}),
    (REVIEW_QUEUES["relation_suggestions"], {}),
    (REVIEW_QUEUES["activation"], {}),
    (REVIEW_QUEUES["due"], {"categories": list(attention.DECIDABLE_CATEGORIES)}),
)
#: The reads of `DECISION_READS` that walk the whole vault. They share the plain review reference.
_WHOLE_VAULT = frozenset({REVIEW_QUEUES["activation"], REVIEW_QUEUES["due"]})
#: The limit of a whole read: each queue lists every item, or clamps to its own maximum page.
_WHOLE = sys.maxsize
#: One whole-vault look-up at a time per vault, as several side by side only slow each other down.
_WHOLE_VAULT_TURNS: dict[str, threading.Lock] = {}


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
        details={"current_id": current, "committed": False},
    )


def bind(
    read: Callable[..., Any], *, vault_root: Path, item: str, modes: tuple[str, ...]
) -> dict[str, str]:
    """The `ref`, `expected_fingerprint` and `source_path` (a relation suggestion's page) that `item` stands for.

    `read(mode=..., limit=..., [state=...])` is the review reader. It reads each queue whole, so
    an item ranked anywhere binds, and records no surfacing. The first queue of `modes` that holds
    the id's head decides; a held head with another version is stale.
    """
    head = item.partition(".")[0]
    unread: review_lookup.Unread | None = None
    for mode in modes:
        try:
            # `state="all"` lets a dismissed or snoozed item be found to reopen; a queue without
            # states ignores it.
            with review_lookup.lookup() as seen:
                reply = read(mode=mode, limit=_WHOLE, state="all")
        except (ValueError, OpError) as error:
            if modes == RELATION_QUEUE_MODES:
                raise _list_unreadable(vault_root, error) from error
            # A queue this principal or vault cannot read holds no item to bind; the next one may.
            continue
        if modes == RELATION_QUEUE_MODES and isinstance(reply, Mapping) and reply.get("retryable") is True:
            raise OpError(
                "REVIEW_REFRESH_REQUIRED",
                "The relation queue cannot confirm candidates yet. List the relation suggestions again and retry.",
                # A list that is only being built is ready soon. One that is never built is not.
                details={"status": "retryable"} if seen.unread is not None else None,
            )
        held = [row for row in _items(reply) if page_ids.part_head(str(row["ref"])) == head]
        if not held:
            unread = unread or seen.unread
            continue
        if item_id(held[0]) != item:
            raise _stale(item, item_id(held[0]))
        return _bound(held[0])
    if unread is not None:
        raise _warming(vault_root, unread)
    raise _not_found(item)


def _list_unreadable(vault_root: Path, error: Exception) -> OpError:
    """The refusal of an acceptance whose list read failed: that proves no suggestion missing."""
    passing = isinstance(error, OpError) and error.details.get("status") == "retryable"
    return _warming(vault_root, review_lookup.Unread(
        "The list of relation suggestions could not be read.",
        "" if passing else "Retry the same call once. If that ends the same way, check the memory "
        "for damaged pages before you try again.",
    ))


def _warming(vault_root: Path, unread: review_lookup.Unread | None) -> OpError:
    refusal = attention.queues_warming(vault_root, unread)
    refusal.details.setdefault("committed", False)
    return refusal


def _bound(row: Mapping[str, Any]) -> dict[str, str]:
    bound = {"ref": str(row["ref"]), "expected_fingerprint": str(row["fingerprint"])}
    if relation_queue.is_relation_ref(bound["ref"]) and isinstance(row.get("from"), str):
        bound["source_path"] = row["from"]
    return bound


@dataclass(frozen=True)
class _Found:
    """What a decision binds, with the item and the versions of its pages where the leaf needs them."""

    bound: dict[str, str]
    item: attention.AttentionItem | None = None
    pages: Mapping[str, str | None] = field(default_factory=dict)


def _page_versions(vault_root: Path, item: attention.AttentionItem) -> dict[str, str | None]:
    """The content hash of each page that the item names; None for one that is no readable page."""
    from . import find

    paths = {item.path, *(path for reason in item.reasons for path in reason.get("related_paths") or ())}
    versions: dict[str, str | None] = {}
    for path in sorted(paths):
        page = find._CACHE.get(Path(vault_root) / path, Path(vault_root))
        versions[path] = (relation_queue._page_content_hash(page) or None) if page is not None else None
    return versions


def _found_item(vault_root: Path, ref: str, item: attention.AttentionItem) -> _Found:
    bound = {"ref": ref, "expected_fingerprint": str(item.fingerprint)}
    return _Found(bound, item, _page_versions(vault_root, item))


def bind_decision(vault_root: Path, read: Callable[..., Any], *, item: str) -> dict[str, str]:
    """What a triage decision's `item`, a short id or a review ref, stands for.

    Due entries answer first: responses that are not review listings give their ids out, and an entry
    that its page still yields is current. Only the entry's own id binds there. A listed item can fuse
    an entry with other signals of its page under the same reference, and only a queue read knows that
    fingerprint.

    A restricted audience is served fingerprints recomposed over what it may see, and the stored
    entries are the owner's. Its ids bind only from the queues it can read.
    """
    from .governance import egress

    if context_refs.parse_ref(item, review_state.REVIEW_NAMESPACE) is not None:
        found = _by_reference(vault_root, item, None, named=item)
        # Each other family finds its own item by its reference.
        return dict(found.bound) if found is not None else {"ref": item}
    owner = not egress.caller_restricted(Path(vault_root))
    found = _stored_entry(vault_root, item) if owner else None
    if found is None:
        if (ref := _vocabulary_item(vault_root, item)) is not None:
            return {"ref": ref}  # its decision carries the fingerprint itself
        found = _look_up(vault_root, ("id", item), lambda: _read_for_id(vault_root, read, item, owner=owner))
    return dict(_kept(vault_root, found, named=item).bound)


def _stored_entry(vault_root: Path, item: str) -> _Found | None:
    """The item of the stored due entry with this id, proved on its page. It reads no queue."""
    from . import due_state

    stored = due_state.stored_by_head(vault_root, item.partition(".")[0])
    for ref, fingerprint in stored:
        if page_ids.part_id(ref, fingerprint) != item:
            continue
        if not _page_item(ref):
            return _Found({"ref": ref, "expected_fingerprint": fingerprint})
        now = attention.item_from_page(vault_root, ref, expected_fingerprint=fingerprint)
        if now is not None:
            return _found_item(vault_root, ref, now)
    for ref, _fingerprint in stored:
        # A family that one page's check settles shares its reference with no other queue, so
        # what the page yields now is the item's current state.
        now = attention.item_from_page(vault_root, ref) if _page_item(ref) else None
        if now is None or now.fingerprint is None:
            continue
        if (current := page_ids.part_id(ref, now.fingerprint)) != item:
            raise _stale(item, current)
        return _found_item(vault_root, ref, now)
    return None


def _vocabulary_item(vault_root: Path, item: str) -> str | None:
    """The ref of the vocabulary item with this id. The review state holds them all, so no queue is read."""
    from . import vocabulary_review

    held = vocabulary_review.by_id_head(vault_root, item.partition(".")[0])
    if held is None:
        return None
    if item_id(held) != item:
        raise _stale(item, item_id(held))
    return str(held["ref"])


def _look_up(vault_root: Path, named: tuple[Any, ...], work: Callable[[], _Found]) -> _Found:
    """The result of `work`, a read of the queues, off the store thread and within the request's budget."""

    def looked_up() -> _Found:
        try:
            with attention.whole_lookup(vault_root):
                try:
                    found, refusal = work(), None
                except OpError as error:
                    # Raised below: a budget that cut a queue short takes the place of what was concluded.
                    found, refusal = _Found({}), error
            if refusal is not None:
                raise refusal
            return found
        except OpError as error:
            if error.code == "REVIEW_QUEUES_WARMING":
                error.details.setdefault("committed", False)
            raise

    return request_side.off_store_thread(vault_root, ("look-up", str(vault_root), *named), looked_up)


def _decision_key(vault_root: Path, ref: str, fingerprint: str | None) -> tuple[Any, ...]:
    return ("decision", str(vault_root), context_refs.stored(ref), fingerprint)


def _kept(vault_root: Path, found: _Found, *, named: str | None) -> _Found:
    """`found`, held for the leaf with what the caller named."""
    if found.item is not None:
        key = _decision_key(vault_root, found.bound["ref"], found.bound["expected_fingerprint"])
        request_side.keep(key, (found, named))
    return found


def _by_reference(
    vault_root: Path, ref: str, fingerprint: str | None, *, named: str | None
) -> _Found | None:
    """The item that a reference names, held for the leaf. None where its own family finds it without a queue read.

    `named` is the reference where an id is taken: a missing item then refuses here. Without it the
    leaf refuses, or clears the stance that a reference to a pair no queue lists still names.
    """
    if relation_queue.is_relation_ref(ref):
        return _look_up(vault_root, ("ref", ref), lambda: _relation_candidate(vault_root, ref))
    if not _page_item(ref):
        return None
    now = attention.item_from_page(vault_root, ref, expected_fingerprint=fingerprint)
    if now is not None:
        found = _found_item(vault_root, ref, now)
    else:
        found = _look_up(
            vault_root, ("ref", ref, fingerprint), lambda: _read_for_reference(vault_root, ref, fingerprint, named)
        )
    if named is None:
        request_side.keep(_decision_key(vault_root, ref, fingerprint), (found, None))
        return found
    return _kept(vault_root, found, named=named)


def _relation_candidates(
    vault_root: Path, refs: Sequence[str]
) -> dict[str, dict[str, str] | Exception]:
    """What each reference stands for, from one read of the list, or its refusal."""
    with review_lookup.lookup() as seen:
        # The leaf checks the suggestion on its page; a second read here could miss a page that
        # another save changed since the list was read.
        listed = relation_queue.listed_items(vault_root, refs)
    found: dict[str, dict[str, str] | Exception] = {}
    for ref in refs:
        if (item := listed.get(ref)) is not None:
            found[ref] = {
                "ref": str(item["ref"]),  # as the list spells it: a caller can hold the older scheme
                "expected_fingerprint": str(item["fingerprint"]),
                "source_path": str(item["from"]),
            }
        elif seen.unread is not None:
            # A list that is cut or not ready proves no suggestion missing.
            found[ref] = _warming(vault_root, seen.unread)
        else:
            found[ref] = relation_queue._refresh_required(ref)
    return found


def _relation_candidate(vault_root: Path, ref: str) -> _Found:
    found = _relation_candidates(vault_root, (ref,))[ref]
    if isinstance(found, Exception):
        raise found
    return _Found(found)


def _suggestion_key(vault_root: Path, named: str) -> tuple[str, str, str]:
    return ("suggestion", str(vault_root), named)


def suggestion_look_up(
    vault_root: Path, read: Callable[..., Any], arguments: Mapping[str, Any]
) -> tuple[Any, Callable[[], dict[str, str]]] | None:
    """The key and the read that finds the suggestion an acceptance names without its page.

    None where the call names the page, or where its leaf refuses it before any suggestion is found:
    another audience learns nothing here, not even by the time that a read takes.
    """
    from .governance import egress

    if arguments.get("operation") != "accept-relation":
        return None
    item, ref = arguments.get("item_id"), arguments.get("ref")
    if item is not None:
        guards = ("ref", "expected_hash", "expected_fingerprint")
        if any(arguments.get(name) is not None for name in guards):
            return None
    elif arguments.get("path") or not relation_queue.is_relation_ref(ref or ""):
        return None
    named = ref if item is None else item
    if not isinstance(named, str) or egress.owner_only_aggregate(vault_root) is not None:
        return None

    def work() -> dict[str, str]:
        try:
            with attention.whole_lookup(vault_root):
                if item is None or relation_queue.is_relation_ref(named):
                    return _relation_candidate(vault_root, named).bound
                return bind(read, vault_root=vault_root, item=named, modes=RELATION_QUEUE_MODES)
        except OpError as error:
            error.details.setdefault("committed", False)
            raise

    return _suggestion_key(vault_root, named), work


def plan_look_up(
    vault_root: Path, steps: Any
) -> tuple[Any, Callable[[], dict[str, dict[str, str] | Exception]]] | None:
    """The key and the read that finds the pages of the suggestions that plan steps accept.

    A refusal waits for the step that asks (`suggestion_page`): a plan can be refused before that
    step, and a proposal that is sent again may hold a step that is already done.
    """
    from .governance import egress

    refs = [
        step["args"]["ref"] for step in (steps if isinstance(steps, list) else ())
        if isinstance(step, Mapping) and step.get("kind") == "accept-relation"
        and isinstance(step.get("args"), Mapping) and isinstance(step["args"].get("ref"), str)
        and relation_queue.is_relation_ref(step["args"]["ref"])
    ]
    if not refs or egress.owner_only_aggregate(vault_root) is not None:
        return None

    def work() -> dict[str, dict[str, str] | Exception]:
        try:
            with attention.whole_lookup(vault_root):
                return _relation_candidates(vault_root, refs)
        except (ValueError, OpError) as error:
            if isinstance(error, OpError):
                error.details.setdefault("committed", False)
            return dict.fromkeys(refs, error)

    return _plan_key(vault_root), work


def _plan_key(vault_root: Path) -> tuple[str, str]:
    return ("plan suggestions", str(vault_root))


def suggestion_page(vault_root: Path, ref: Any) -> str | None:
    """The page of the suggestion `ref`, where the thread that sent this save looked it up."""
    if not isinstance(ref, str):
        return None
    held = request_side.sent(_suggestion_key(vault_root, ref))
    if held is None:
        held = (request_side.sent(_plan_key(vault_root)) or {}).get(ref)
    if isinstance(held, Exception):
        raise held
    return held["source_path"] if held is not None else None


def bind_suggestion(vault_root: Path, read: Callable[..., Any], item: str) -> dict[str, str]:
    """What an acceptance's `item`, a short id or the suggestion's ref, stands for, checked now on its page.

    A ref names no version, so it takes the suggestion as its page yields it now. A direct caller,
    which no thread looked up for, reads the list here.
    """
    from .governance import egress

    if egress.owner_only_aggregate(vault_root) is not None:
        raise _not_found(item)
    held = request_side.sent(_suggestion_key(vault_root, item))
    if held is None:
        relation_queue.refuse_list_on_store_thread(vault_root)
        if relation_queue.is_relation_ref(item):
            return _relation_candidate(vault_root, item).bound
        return bind(read, vault_root=vault_root, item=item, modes=RELATION_QUEUE_MODES)
    try:
        now = relation_queue.resolve_candidate(vault_root, held["ref"], source_path=held["source_path"])
    except ValueError as error:
        code, _, message = str(error).partition(": ")
        if code != "REVIEW_REFRESH_REQUIRED":
            raise
        # Its page or its target went after the look-up; nothing is written yet.
        raise OpError(code, message, details={"committed": False}) from error
    current = item_id({"ref": now.ref, "fingerprint": now.fingerprint})
    if current != item and not relation_queue.is_relation_ref(item):
        raise _stale(item, current)
    return {**held, "expected_fingerprint": now.fingerprint}


def bind_reference(vault_root: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    """The arguments of a decision that names its item by `ref`, with what that reference needs looked up."""
    ref = arguments.get("ref")
    if not isinstance(ref, str) or relation_queue.is_relation_ref(ref) and arguments.get("source_path") is not None:
        return arguments
    found = _by_reference(vault_root, ref, arguments.get("expected_fingerprint"), named=None)
    if found is not None and "source_path" in found.bound:
        return {**arguments, "source_path": found.bound["source_path"]}
    return arguments


def item_to_decide(
    vault_root: Path, ref: str, *, expected_fingerprint: str | None = None
) -> attention.AttentionItem:
    """The item that a decision's leaf records on, checked again now. It reads the item's own pages only.

    A caller that bound nothing, such as a direct one, takes the whole look-up here.
    """
    from .governance import egress

    if not _page_item(ref):
        # Another family's item is found by its own reference, without a queue read.
        return attention.item_by_ref(vault_root, ref, expected_fingerprint=expected_fingerprint)
    key = _decision_key(vault_root, ref, expected_fingerprint)
    if request_side.recall(key) is None and not request_side.in_leaf():
        with request_side.binding():
            _by_reference(vault_root, ref, expected_fingerprint, named=None)
            return item_to_decide(vault_root, ref, expected_fingerprint=expected_fingerprint)
    found, named = request_side.recall(key) or (None, None)
    if found is not None:
        visible = egress.visible_page_filter(Path(vault_root))
        if found.item is None or visible is not None and not all(map(visible, found.pages)):
            if named is not None:
                raise _not_found(named)
            raise ValueError(f"REVIEW_ITEM_NOT_FOUND: no current review item for {ref}")
        if _page_versions(vault_root, found.item) == found.pages:
            return found.item
    item = attention.item_from_page(vault_root, ref, expected_fingerprint=expected_fingerprint)
    if item is not None:
        return item
    raise ValueError(
        "REVIEW_ITEM_CHANGED: a page of this item changed while the decision was being saved, so "
        f"nothing was decided; refresh the worklist and inspect {ref} again"
    )


@contextmanager
def _whole_vault_turn(vault_root: Path) -> Iterator[None]:
    """Wait for this vault's other whole-vault look-up, at most as long as the request's budget."""
    with request_budget.locked(_WHOLE_VAULT_TURNS.setdefault(str(vault_root), threading.Lock())):
        yield


def _read_for_reference(vault_root: Path, ref: str, fingerprint: str | None, named: str | None) -> _Found:
    from . import due_state
    from .governance import egress
    from .vault_store import read as store_read

    # The newer pages are checked as the owner's, so only the owner asks for them.
    entries_whole = egress.caller_restricted(Path(vault_root)) or due_state.check_newer_pages(vault_root)
    now = attention.item_from_page(vault_root, ref, expected_fingerprint=fingerprint)
    if now is not None:
        return _found_item(vault_root, ref, now)
    # With no fingerprint nothing says which list showed the item, so it is read with all its reasons.
    with review_lookup.lookup(finish=fingerprint is None) as seen, _whole_vault_turn(vault_root):
        try:
            item = attention.item_by_ref(vault_root, ref, expected_fingerprint=fingerprint)
        except ValueError:
            unread = seen.unread
            if unread is None and (not entries_whole or store_read.request_held_back(vault_root)):
                unread = review_lookup.INDEXING
            if unread is not None:
                raise attention.queues_warming(vault_root, unread) from None
            if named is not None:
                raise _not_found(named) from None
            return _Found({})
    return _found_item(vault_root, ref, item)


def _read_for_id(vault_root: Path, read: Callable[..., Any], item: str, *, owner: bool) -> _Found:
    """Find `item` in the newer pages and in the queues that a decision can take, or refuse it for what
    the read proved.

    ITEM_NOT_FOUND and STALE_ITEM need a complete read; any part that was not read refuses with the
    retryable REVIEW_QUEUES_WARMING.
    """
    from . import due_state
    from .vault_store import read as store_read

    entries_whole = True
    if owner:
        entries_whole = due_state.check_newer_pages(vault_root)
        if (found := _stored_entry(vault_root, item)) is not None:
            return found
    head = item.partition(".")[0]
    current: str | None = None
    failed: Exception | None = None
    unread, vault_unread = [], []
    for mode, arguments in DECISION_READS:
        request_budget.checkpoint()
        whole_vault = mode in _WHOLE_VAULT
        try:
            with review_lookup.lookup() as seen, _whole_vault_turn(vault_root) if whole_vault else nullcontext():
                while True:
                    # `state="all"` lets a dismissed or snoozed item be found to reopen; a queue without
                    # states ignores it.
                    reply = read(mode=mode, limit=_WHOLE, state="all", **arguments)
                    listed: dict[str | None, Mapping[str, Any]] = {}
                    for row in _items(reply):
                        if page_ids.part_head(str(row["ref"])) == head:
                            for candidate in _as_listed(vault_root, row, ordinary=mode == REVIEW_QUEUES["due"]):
                                listed.setdefault(item_id(candidate), candidate)
                    if item in listed or not seen.read_more(
                        lambda: review_state.surfaced_family_of(attention._review_state_payload(vault_root), item)
                    ):
                        break
        except (ValueError, OpError) as error:
            # A queue that another audience cannot read holds nothing for it to bind.
            if owner or isinstance(error, OpError) and error.details.get("status") == "retryable":
                failed = failed or error
            continue
        if item in listed:
            return _listed_item(vault_root, listed[item])
        here = next(iter(listed), None)
        if seen.cut:
            # Time ended for a check, so neither a miss nor another version is proved.
            vault_unread.append(review_lookup.Unread())
        if here is not None and not whole_vault:
            # No other queue holds this reference, so its row is the whole answer.
            raise _stale(item, here)
        current = here or current
        if seen.unread is not None:
            (vault_unread if whole_vault else unread).append(seen.unread)
    if store_read.request_held_back(vault_root):
        # A check can read rows that the store derives after a commit.
        vault_unread.append(review_lookup.INDEXING)
    if failed is None and current is not None and not vault_unread:
        raise _stale(item, current)
    reasons = [*vault_unread, *unread, *(() if entries_whole else (review_lookup.INDEXING,))]
    if reasons:
        raise attention.queues_warming(vault_root, min(reasons, key=lambda reason: bool(reason.fix)))
    raise failed or _not_found(item)


def _listed_item(vault_root: Path, row: Mapping[str, Any]) -> _Found:
    bound = _bound(row)
    if not isinstance(row.get("reasons"), list) or not _page_item(bound["ref"]):
        return _Found(bound)
    return _found_item(vault_root, bound["ref"], attention.AttentionItem(
        path=str(row["path"]), score=float(row.get("score") or 0.0), severity=str(row.get("severity") or ""),
        categories=list(row["categories"]), reasons=list(row["reasons"]),
        proposed_fix=str(row.get("proposed_fix") or ""), item_id=review_state.parse_review_ref(bound["ref"]),
        ref=bound["ref"], target_ref=str(row["target_ref"]), related_refs=list(row.get("related_refs") or ()),
        fingerprint=bound["expected_fingerprint"], state=row.get("state"),
        triage_components=row.get("triage_components"), page_changed=bool(row.get("page_changed")),
    ))


def _as_listed(vault_root: Path, row: Mapping[str, Any], *, ordinary: bool) -> Iterator[Mapping[str, Any]]:
    """`row` as the ordinary list shows it, then whole, then as the list of each single queue shows it.

    One page's findings of several queues fuse into one item, and a list of some of those queues shows
    the same reference with the fingerprint of those alone.
    """
    categories, reasons = row.get("categories"), row.get("reasons")
    if not (_page_item(str(row["ref"])) and isinstance(categories, list) and isinstance(reasons, list)):
        yield row
        return
    usual = [name for name in categories if not ordinary or name in attention.DEFAULT_ATTENTION_CATEGORIES]
    if usual and usual != categories:
        listed = _part(vault_root, row, usual)
        if len(usual) > 1:
            # As a decision by reference does (`attention.item_by_ref`), one on a fused item also puts
            # down the signals that share its reference. An item of one queue stands for itself.
            whole = _listed_item(vault_root, row).item
            listed["triage_components"] = [
                pair for pair in review_state.component_fingerprints(vault_root, whole, with_category=True)
                if pair[0] not in usual
            ]
        yield listed
    yield row
    if len(categories) > 1:
        for name in categories:
            yield _part(vault_root, row, [name])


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
