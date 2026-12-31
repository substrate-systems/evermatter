"""The state of one look-up over the review queues, which the queues' own readers fill in.

A decision reads the queues to find one item. The reader of a queue that could not be read says so
here (`note_unread`), so the look-up never calls an item missing that it did not see.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class Unread:
    """Why a part of the queues was not read. With no text, the state of the review pass says it."""

    why: str = ""
    #: What helps where the same call would end the same way. Empty where a retry can succeed soon.
    fix: str = ""
    #: The held pass did not finish a check that this read asked for, so no list can hold its items yet.
    unfinished: bool = False


#: Pages were committed that the rows or entries behind a queue do not hold yet.
INDEXING = Unread("Recently saved pages are still being indexed.")


@dataclass
class Lookup:
    unread: Unread | None = None
    #: Whether a reason said `unfinished`, also when another one was kept.
    unfinished: bool = False


_LOOKUP: ContextVar[Lookup | None] = ContextVar("evermatter_review_lookup", default=None)


def current() -> Lookup | None:
    return _LOOKUP.get()


@contextmanager
def lookup() -> Iterator[Lookup]:
    """Read the review surfaces to find one item: nothing read inside records a surfacing.

    A decision that names an item by id reads every queue whole to find it. Stamping that read
    would record a first surfacing, and arm a quiet offer, for items nobody was shown.
    """
    state = Lookup()
    token = _LOOKUP.set(state)
    try:
        yield state
    finally:
        _LOOKUP.reset(token)


def note_unread(reason: Unread) -> None:
    """Keep the first reason. One that a retry can end wins, as the retry then tells what remains."""
    state = _LOOKUP.get()
    if state is None:
        return
    state.unfinished |= reason.unfinished
    if state.unread is None or state.unread.fix and not reason.fix:
        state.unread = reason


def checkpoint() -> None:
    """Stop a look-up whose request budget ended. A list keeps its own bounds."""
    if _LOOKUP.get() is not None:
        from . import request_budget

        request_budget.checkpoint()
