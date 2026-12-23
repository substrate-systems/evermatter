"""The near categories of a short category search, and the list of the categories in use.

A category search that finds fewer than `SHORT_TOTAL` units names up to `MAX_NEAR` categories in use near
the asked ones. A `list_categories` search counts the `POOL_CAP` most used categories in use, or the ones it
names. Each count is one union search over the candidates that reads the complete list of the owner's unit
search (`unit_listing`) with the same filters, scope and caller as the request, so a count is never more
than the request could return.

The rules are fixed and read no model, so another engine can give the same bytes: candidates by close
spelling (`close`), then by vault-wide use; each counted within the request; sorted by source, count
descending, then key. No rule branches on a category key, and no category word is written here.
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import request_budget, unit_listing
from .structured_filters import MAX_LIST_VALUES

#: A category search with fewer matches than this names near categories.
SHORT_TOTAL = 3
#: The most near categories one reply names.
MAX_NEAR = 5
#: How many of the vault's most used categories join the candidates.
MOST_USED = 16
#: The most candidates one scoped count reads: the bound of a category shortcut list.
POOL_CAP = MAX_LIST_VALUES
#: Seconds the counts leave on the request's clock for the reply; with less left they do not start.
RESERVE_SECONDS = 1.0
#: The shortest whole underscore-separated part that makes two keys close.
SHARED_PART_CHARS = 3
#: The longest shorter key that one edit makes close; a longer pair is close within two.
ONE_EDIT_CHARS = 5

#: Candidate sources, in reply order. A tie (`relate-signals-and-widen-search`) would come first.
TIE, SPELLING, USE = 0, 1, 2

#: The `diagnostics` entries a reply carries when a count did not finish.
SKIPPED_FOR_TIME = "skipped_for_time"
UNAVAILABLE = "unavailable"


@dataclass
class Request:
    """What `search_memory` asks the search in its block for, and what the count found."""

    #: Count the categories of a `list_categories` search instead of naming near categories.
    listing: bool = False
    #: The caller may be withheld pages, so it gets no counts.
    restricted: bool = False
    #: The complete list ran for this request.
    applied: bool = False
    #: The counted categories of a `list_categories` search, by key.
    counts: dict[str, int] | None = None
    #: The resolved asked categories of a short category search, and its near categories.
    asked: tuple[str, ...] = ()
    near: list[dict[str, Any]] | None = None
    #: Why the counts are missing: `SKIPPED_FOR_TIME` or `UNAVAILABLE`.
    missing: str | None = None


_REQUEST: contextvars.ContextVar[Request | None] = contextvars.ContextVar("category_counts_request", default=None)


@contextlib.contextmanager
def requested(*, listing: bool = False) -> Iterator[Request]:
    """Ask the search in this block for near categories, or with `listing` for the counts of its categories.

    Only `search_memory` asks; every other reader of `find` counts nothing.
    """
    request = Request(listing=listing)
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


def candidates(asked: Sequence[str], in_use: Mapping[str, int], ties: Iterable[str] = ()) -> list[Candidate]:
    """The candidate pool of a short search for the resolved keys `asked`, at most `POOL_CAP`.

    Ties come first (none until ties ship), then every category in use close to an asked one, then the
    `MOST_USED` most used by vault count, then key. A candidate reached by several sources keeps the first;
    an asked category is never one. The pool is cut by source, vault count, then key.
    """
    wanted = set(asked)
    chosen: dict[str, Candidate] = {}

    def offer(candidate: Candidate) -> None:
        if candidate.key not in wanted and candidate.key not in chosen:
            chosen[candidate.key] = candidate

    for key in ties:
        offer(Candidate(key, TIE))
    for key in sorted(in_use):
        near = next((category for category in asked if close(key, category)), None)
        if near is not None:
            offer(Candidate(key, SPELLING, near))
    for key in sorted(in_use, key=lambda key: (-in_use[key], key))[:MOST_USED]:
        offer(Candidate(key, USE))
    ordered = sorted(chosen.values(), key=lambda item: (item.source, -in_use.get(item.key, 0), item.key))
    return ordered[:POOL_CAP]


def _why(candidate: Candidate) -> str:
    if candidate.source == SPELLING:
        return f"spelled like {candidate.near}"
    return "often used"


def near(pool: Sequence[Candidate], counts: Mapping[str, int]) -> list[dict[str, Any]]:
    """The near categories of a short search: the pool's counted candidates, at most `MAX_NEAR`.

    A candidate the request counts zero times is left out. Entries sort by source, count descending, then key.
    """
    counted = [candidate for candidate in pool if counts.get(candidate.key, 0) > 0]
    counted.sort(key=lambda item: (item.source, -counts[item.key], item.key))
    return [
        {"category": candidate.key, "count": counts[candidate.key], "why": _why(candidate)}
        for candidate in counted[:MAX_NEAR]
    ]


def near_line(asked: Sequence[str], entries: Sequence[Mapping[str, Any]]) -> str:
    """The first-line clause that names the near categories with their counts."""
    named = ", ".join(f"{entry['category']} ({entry['count']})" for entry in entries)
    return f"Categories in use near {' or '.join(asked)}: {named}."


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


def list_line(entries: Sequence[Mapping[str, Any]], beyond: int) -> str:
    """The first line of a `list_categories` reply: the first `MAX_NEAR` entries, and what was not counted."""
    if not entries:
        line = "No categories are in use in this scope."
    else:
        shown = ", ".join(f"{entry['category']} ({entry['count']})" for entry in entries[:MAX_NEAR])
        more = ", and more" if len(entries) > MAX_NEAR else ""
        noun = "category" if len(entries) == 1 else "categories"
        line = f"Found {len(entries)} {noun} in use: {shown}{more}."
    if beyond:
        line += (
            f" {beyond} less used {'category was' if beyond == 1 else 'categories were'} not counted;"
            " name them in categories to count them."
        )
    return line


#: One page of the complete list: `(cursor) -> (hits, next cursor, whether the complete list ran)`.
PageReader = Callable[[unit_listing.Cursor | None], tuple[Sequence[Any], unit_listing.Cursor | None, bool]]


def unit_categories(hit: Any) -> tuple[str, ...]:
    """Every resolved category of a unit hit, primary first."""
    several = getattr(hit, "categories", None) or ()
    return tuple(several) or (str(getattr(hit, "category", "") or ""),)


@dataclass
class Outcome:
    """What a count found, or why it has no answer."""

    counts: dict[str, int] | None = None
    #: Why there are no counts: `SKIPPED_FOR_TIME` or `UNAVAILABLE`; None when there are.
    missing: str | None = None


def count(read_page: PageReader, wanted: Iterable[str]) -> Outcome:
    """Count each unit of the complete list once under each `wanted` category it carries.

    The pages run within the request's time budget less `RESERVE_SECONDS`, on a budget of their own so that a
    count stopped at the deadline marks no part of the search as cut: it only leaves its answer out.
    """
    from .find import RetrievalIndexWarming, SearchDeadlineReached

    keep = set(wanted)
    parent = request_budget.current()
    if parent is not None and not parent.can_afford(RESERVE_SECONDS):
        return Outcome(missing=SKIPPED_FOR_TIME)
    own = None if parent is None else request_budget.RequestBudget(seconds=parent.remaining() - RESERVE_SECONDS)
    token = request_budget.set_current(own) if own is not None else None
    counts: dict[str, int] = {}
    try:
        cursor: unit_listing.Cursor | None = None
        while True:
            if own is not None and own.remaining() <= 0:
                return Outcome(missing=SKIPPED_FOR_TIME)
            hits, cursor, applied = read_page(cursor)
            if not applied:
                # The request's own list ran, so the same request with other categories runs it too.
                return Outcome(missing=UNAVAILABLE)
            for hit in hits:
                for key in set(unit_categories(hit)):
                    if key in keep:
                        counts[key] = counts.get(key, 0) + 1
            if cursor is None:
                return Outcome(counts=counts)
    except SearchDeadlineReached:
        return Outcome(missing=SKIPPED_FOR_TIME)
    except request_budget.ReadBudgetExhausted:
        return Outcome(missing=SKIPPED_FOR_TIME)
    except RetrievalIndexWarming:
        return Outcome(missing=UNAVAILABLE)
    finally:
        if token is not None:
            request_budget.reset_current(token)
