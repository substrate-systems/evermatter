"""The near categories of a short category search, and the list of the categories in use.

A category search that finds fewer than `SHORT_TOTAL` units names up to `MAX_NEAR` categories in use near
the asked ones. A `list_categories` search counts the `POOL_CAP` most used categories in use, or the ones it
names. Each candidate is one store count (`Store`) on the read that the request's complete list
(`unit_listing`) makes, with only its category clauses changed: the same scope, filters, parents and
released parents, so a count is never fewer than the matches the request could return with that category.
A request whose list the store does not count, such as one with query text, gets candidates without counts.
The categories in use are the ones that the store's statements carry (`usage.categories_in_use`), so a
process's first search can name them. All counting runs on a clock of at most `COUNT_SECONDS` that leaves the reply its delivery reserve.

The rules are fixed and read no model, so another engine can give the same bytes: candidates that an
accepted tie adds to an asked category (`category_ties.expand_categories`), then by close spelling
(`close`), then by vault-wide use; each counted within the request; sorted by source, count
descending, then key. No rule branches on a category key, and no category word is written here.
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import read_door, request_budget
from .structured_filters import MAX_LIST_VALUES

#: A category search with fewer matches than this names near categories.
SHORT_TOTAL = 3
#: The most near categories one reply names.
MAX_NEAR = 5
#: How many of the vault's most used categories join the candidates.
MOST_USED = 16
#: The most candidates one request counts, one store count each: the bound of a category shortcut list.
POOL_CAP = MAX_LIST_VALUES
#: The longest the counts of one request run, on a clock that leaves `request_budget.DELIVERY_RESERVE_SECONDS`.
COUNT_SECONDS = 1.5
#: The shortest whole underscore-separated part that makes two keys close.
SHARED_PART_CHARS = 3
#: The longest shorter key that one edit makes close; a longer pair is close within two.
ONE_EDIT_CHARS = 5

#: Candidate sources, in reply order: a category an accepted tie adds to an asked one comes first.
TIE, SPELLING, USE = 0, 1, 2

#: Why a count is missing, as a reply's `diagnostics` entry names it: the clock ran out, the store could not
#: count just now, or the request's list is not one the store counts.
SKIPPED_FOR_TIME = "skipped_for_time"
UNAVAILABLE = "unavailable"
NOT_COUNTED = "not_counted"

#: The store count of the request with each key as its category, until the callable says to stop;
#: None when the store cannot count just now. A key left out was not counted.
StoreCounts = Callable[[Sequence[str], Callable[[], bool]], "dict[str, int] | None"]


@dataclass(frozen=True)
class Store:
    """The request's own store count, which `find` offers when the store counts its complete list exactly."""

    counts: StoreCounts


@dataclass
class Request:
    """What `search_memory` asks the search in its block for, and what the count found."""

    #: Count the categories of a `list_categories` search instead of naming near categories.
    listing: bool = False
    #: The caller may be withheld pages, so it gets no counts.
    restricted: bool = False
    #: The complete list ran for this request.
    applied: bool = False
    #: The store count that the request's complete list offers; None when the store does not read it.
    store: Store | None = None
    #: The counted categories of a `list_categories` search, by key.
    counts: dict[str, int] | None = None
    #: How many of a `list_categories` search's categories were not counted.
    not_counted: int = 0
    #: The resolved asked categories of a short category search, and its near categories.
    asked: tuple[str, ...] = ()
    near: list[dict[str, Any]] | None = None
    #: The near categories include one that an accepted tie adds to an asked category.
    tied: bool = False
    #: Why some or all counts are missing: `SKIPPED_FOR_TIME`, `UNAVAILABLE` or `NOT_COUNTED`.
    missing: str | None = None
    #: The optional inventory and counts share this budget, even with a search between them.
    budget: request_budget.RequestBudget | None = None


_REQUEST: contextvars.ContextVar[Request | None] = contextvars.ContextVar("category_counts_request", default=None)


@contextlib.contextmanager
def requested(request: Request) -> Iterator[Request]:
    """Ask the search in this block for near categories, or with `listing` for the counts of its categories.

    Only `search_memory` asks; every other reader of `find` counts nothing.
    """
    token = _REQUEST.set(request)
    try:
        yield request
    finally:
        _REQUEST.reset(token)


def current() -> Request | None:
    """The request of the enclosing `requested` block; None for every other reader."""
    return _REQUEST.get()


def edit_distance(left: str, right: str) -> int:
    """Levenshtein distance in code points: insertions, deletions and substitutions, each costing one."""
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for row, char in enumerate(left, start=1):
        current = [row]
        for column, other in enumerate(right, start=1):
            current.append(min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + (char != other)))
        previous = current
    return previous[-1]


def close(left: str, right: str) -> bool:
    """Whether two resolved keys are close in spelling.

    They share a whole `_`-separated part of at least `SHARED_PART_CHARS` characters, or their edit
    distance is at most 1 where the shorter key has at most `ONE_EDIT_CHARS` characters, else at most 2.
    """
    parts = {part for part in left.split("_") if len(part) >= SHARED_PART_CHARS}
    if parts.intersection(part for part in right.split("_") if len(part) >= SHARED_PART_CHARS):
        return True
    allowed = 1 if min(len(left), len(right)) <= ONE_EDIT_CHARS else 2
    return edit_distance(left, right) <= allowed


@dataclass(frozen=True)
class Candidate:
    key: str
    source: int
    #: The asked category a spelling candidate is close to.
    near: str | None = None
    #: Why a tie candidate is near: its tie kind's label and the asked category ("related to goal").
    tied_as: str | None = None


def candidates(
    asked: Sequence[str], in_use: Mapping[str, int], ties: Mapping[str, str] | None = None,
) -> list[Candidate]:
    """The candidate pool of a short search for the resolved keys `asked`, at most `POOL_CAP`.

    `ties` maps each category that an accepted tie adds to an asked one to its reason, in the order the
    ties reach them. Ties come first, then every category in use close to an asked one, then the
    `MOST_USED` most used by vault count, then key. A candidate reached by several sources keeps the first;
    an asked category is never one. The pool is cut by source, vault count, then key.
    """
    wanted = set(asked)
    chosen: dict[str, Candidate] = {}

    def offer(candidate: Candidate) -> None:
        if candidate.key in in_use and candidate.key not in wanted and candidate.key not in chosen:
            chosen[candidate.key] = candidate

    for key, reason in (ties or {}).items():
        offer(Candidate(key, TIE, tied_as=reason))
    for key in sorted(in_use):
        near = next((category for category in asked if close(key, category)), None)
        if near is not None:
            offer(Candidate(key, SPELLING, near))
    for key in sorted(in_use, key=lambda key: (-in_use[key], key))[:MOST_USED]:
        offer(Candidate(key, USE))
    ordered = sorted(chosen.values(), key=lambda item: (item.source, -in_use[item.key], item.key))
    return ordered[:POOL_CAP]


def _why(candidate: Candidate) -> str:
    if candidate.source == TIE and candidate.tied_as:
        return candidate.tied_as
    if candidate.source == SPELLING:
        return f"spelled like {candidate.near}"
    return "often used"


def near(pool: Sequence[Candidate], counts: Mapping[str, int]) -> list[dict[str, Any]]:
    """The near categories of a short search, at most `MAX_NEAR`: the counted candidates, then the ones that
    were not counted, with `count` None.

    A candidate the request counts zero times is left out. Counted entries sort by source, count descending,
    then key; the others keep the pool's order.
    """
    counted = [candidate for candidate in pool if counts.get(candidate.key, 0) > 0]
    counted.sort(key=lambda item: (item.source, -counts[item.key], item.key))
    uncounted = [candidate for candidate in pool if candidate.key not in counts]
    return [
        {"category": candidate.key, "count": counts.get(candidate.key), "why": _why(candidate)}
        for candidate in (counted + uncounted)[:MAX_NEAR]
    ]


#: How the first-line clause on the near categories begins.
NEAR_CLAUSE = "Categories in use near "
#: The first-line sentence of a reply whose near categories include one that a tie adds.
WIDEN_LINE = "To include the tied categories, search again with widen_categories."


def near_line(asked: Sequence[str], entries: Sequence[Mapping[str, Any]], *, tied: bool = False) -> str:
    """The first-line clause that names the near categories with their counts, and says which have none.

    With `tied`, one of them is a category a tie adds, and the clause ends by saying to widen the search.
    """
    named = ", ".join(
        entry["category"] if entry["count"] is None else f"{entry['category']} ({entry['count']})"
        for entry in entries
    )
    line = f"{NEAR_CLAUSE}{' or '.join(asked)}: {named}."
    if all(entry["count"] is None for entry in entries):
        line = f"{line} They were not counted in this search."
    elif any(entry["count"] is None for entry in entries):
        line = f"{line} The ones without a number were not counted in this search."
    return f"{line} {WIDEN_LINE}" if tied else line


def list_pool(in_use: Mapping[str, int]) -> tuple[list[str], int]:
    """The categories a `list_categories` search counts: the `POOL_CAP` most used, by vault count then key,
    and how many categories in use lie beyond them."""
    ordered = sorted(in_use, key=lambda key: (-in_use[key], key))
    return ordered[:POOL_CAP], max(0, len(ordered) - POOL_CAP)


def list_entries(counts: Mapping[str, int]) -> list[dict[str, Any]]:
    """The counted categories by count descending, then key; a category the request counts zero times is left out."""
    return [
        {"category": key, "count": counts[key]}
        for key in sorted((key for key in counts if counts[key] > 0), key=lambda key: (-counts[key], key))
    ]


def list_line(entries: Sequence[Mapping[str, Any]], beyond: int, not_counted: int = 0) -> str:
    """The first line of a `list_categories` reply: the first `MAX_NEAR` entries, and what was not counted."""
    if not entries:
        if not_counted:
            line = "The time ran out before any category in use was counted."
        elif beyond:
            line = "None of the most used categories in the vault is used in this scope."
        else:
            line = "No categories are in use in this scope."
    else:
        shown = ", ".join(f"{entry['category']} ({entry['count']})" for entry in entries[:MAX_NEAR])
        more = ", and more" if len(entries) > MAX_NEAR else ""
        noun = "category" if len(entries) == 1 else "categories"
        line = f"Found {len(entries)} {noun} in use: {shown}{more}."
    if not_counted and entries:
        line += (
            f" The time ran out before {not_counted} more {'was' if not_counted == 1 else 'were'} counted."
        )
    if beyond:
        line += (
            f" {beyond} {'category' if beyond == 1 else 'categories'} less used in the vault"
            f" {'was' if beyond == 1 else 'were'} not counted; name them in categories to count them."
        )
    return line


@dataclass
class Outcome:
    """What a count found, or why it has no answer."""

    #: The counted keys; a key left out was not counted. None when nothing was.
    counts: dict[str, int] | None = None
    #: Why some or all keys were not counted: `SKIPPED_FOR_TIME`, `UNAVAILABLE` or `NOT_COUNTED`.
    missing: str | None = None


@contextlib.contextmanager
def clock() -> Iterator[request_budget.RequestBudget]:
    """Start the count budget on first use and resume it for the rest of the optional work."""
    request = current()
    if request is not None and request.budget is not None:
        token = request_budget.set_current(request.budget)
        try:
            yield request.budget
        finally:
            request_budget.reset_current(token)
        return
    if request_budget.current() is None:
        scope = request_budget.bound_to(COUNT_SECONDS)
    else:
        scope = _within_delivery_reserve()
    with scope as budget:
        if request is not None:
            request.budget = budget
        yield budget


@contextlib.contextmanager
def _within_delivery_reserve() -> Iterator[request_budget.RequestBudget]:
    with request_budget.leaving(request_budget.DELIVERY_RESERVE_SECONDS), request_budget.capped(COUNT_SECONDS):
        budget = request_budget.current()
        assert budget is not None
        yield budget


@dataclass(frozen=True)
class InUse:
    """The categories in use with their units, or why they are not known (`SKIPPED_FOR_TIME`, `UNAVAILABLE`)."""

    counts: Mapping[str, int] | None = None
    missing: str | None = None


def in_use(vault_root: Any, snapshot: Any, scope: str) -> InUse:
    """The categories that the statements of the search's `scope` carry, read on the counts' `clock`."""
    found = _in_use(vault_root, snapshot, scope)
    _tell_cut(found.missing)
    return found


def _in_use(vault_root: Any, snapshot: Any, scope: str) -> InUse:
    from .find import SearchDeadlineReached
    from .vocabulary import usage

    with clock() as budget:
        if budget.remaining() <= 0:
            return InUse(missing=SKIPPED_FOR_TIME)
        try:
            found = usage.categories_in_use(vault_root, snapshot, scope="vault" if scope == "vault" else "kb")
        except (SearchDeadlineReached, request_budget.ReadBudgetExhausted):
            return InUse(missing=SKIPPED_FOR_TIME)
    if not found.available:
        return InUse(missing=SKIPPED_FOR_TIME if found.reason == usage.STORE_DEADLINE else UNAVAILABLE)
    return InUse(counts=found.counts)


def count(store: Store | None, wanted: Sequence[str]) -> Outcome:
    """One store count per key of `wanted`, at most `POOL_CAP`, on the counts' `clock`.

    A count stopped by the clock keeps the keys it counted and names the rest missing. The reply calls no part of
    the search cut, and only a shadow hears that the counts are no measure. Without a `store` nothing is counted.
    """
    outcome = _count(store, wanted)
    _tell_cut(outcome.missing)
    return outcome


def _tell_cut(missing: str | None) -> None:
    """Mark a search whose counts the clock stopped: beside a reader without that clock they are no measure."""
    if missing == SKIPPED_FOR_TIME:
        read_door.left_to_record(read_door.CUT_COUNTS)


def without_counts(reply: Mapping[str, Any]) -> dict[str, Any]:
    """The reply of a search without what the counts gave it. The whole first line of a list is about them."""
    listing = "categories_in_use" in reply
    left = {name: value for name, value in reply.items()
            if name != "near_categories" and not name.startswith("categories_") and not (listing and name == "user_summary")}
    if isinstance(said := left.get("user_summary"), str):
        left["user_summary"] = said.rpartition(f" {NEAR_CLAUSE}")[0] or said
    if isinstance(told := left.pop("diagnostics", None), list):
        others = [line for line in told if not str(line).startswith(("near_categories_", "categories_in_use_"))]
        left.update({"diagnostics": others} if others else {})
    return left


def _count(store: Store | None, wanted: Sequence[str]) -> Outcome:
    from .find import RetrievalIndexWarming, SearchDeadlineReached

    if store is None:
        return Outcome(missing=NOT_COUNTED)
    keys = list(dict.fromkeys(wanted))[:POOL_CAP]
    with clock() as budget:

        def keep_counting() -> bool:
            return budget.remaining() > 0

        if not keep_counting():
            return Outcome(missing=SKIPPED_FOR_TIME)
        try:
            counts = store.counts(keys, keep_counting)
        except (SearchDeadlineReached, request_budget.ReadBudgetExhausted):
            return Outcome(missing=SKIPPED_FOR_TIME)
        except (RetrievalIndexWarming, ValueError):
            # A key the store cannot plan, or a registry it cannot read just now.
            return Outcome(missing=UNAVAILABLE)
    if counts is None:
        return Outcome(missing=UNAVAILABLE)
    return Outcome(counts=counts, missing=None if len(counts) == len(keys) else SKIPPED_FOR_TIME)
