"""The state of one look-up over the review queues, which the queues' own readers fill in.

A decision reads the queues to find one item. The reader of a queue that could not be read says so
here (`note_unread`), so the look-up never calls an item missing that it did not see.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Unread:
    """Why a part of the queues was not read. With no text, the state of the review pass says it."""

    why: str = ""
    #: What helps where the same call would end the same way. Empty where a retry can succeed soon.
    fix: str = ""


#: Pages were committed that the rows or entries behind a queue do not hold yet.
INDEXING = Unread("Recently saved pages are still being indexed.")


@dataclass
class Lookup:
    unread: Unread | None = None
    #: The checks that the held review pass did not finish, as far as a read asked for them.
    unfinished: frozenset[str] = frozenset()
    #: Which of them the reads run themselves: `only` these, or all with `finish`.
    only: frozenset[str] = frozenset()
    finish: bool = False
    #: The checks that this look-up ran, each with the report it is in, so its next read runs none twice.
    ran: dict[str, Any] = field(default_factory=dict)
    #: Whether time ended for a check that this look-up ran. The version that the caller named is then
    #: still proved when a read shows it, but no miss and no other version is.
    cut: bool = False

    def read_more(self, shown_by: Callable[[], str | None]) -> bool:
        """Let the next read run more of the unfinished checks. False when the last read left none out.

        The check that showed the item (`shown_by`) runs first and alone, so that no slow one takes its
        time. The others then run in one audit, as each audit reads the pages again.
        """
        if self.finish or not self.unfinished:
            return False
        if not self.only:
            self.only = self.unfinished & {shown_by()}
        else:
            self.only = frozenset()
        self.finish = not self.only
        return True


_LOOKUP: ContextVar[Lookup | None] = ContextVar("evermatter_review_lookup", default=None)


def current() -> Lookup | None:
    return _LOOKUP.get()


@contextmanager
def lookup(*, finish: bool = False) -> Iterator[Lookup]:
    """Read the review surfaces to find one item: nothing read inside records a surfacing.

    A decision that names an item by id reads every queue whole to find it. Stamping that read
    would record a first surfacing, and arm a quiet offer, for items nobody was shown.
    """
    state = Lookup(finish=finish)
    token = _LOOKUP.set(state)
    try:
        yield state
    finally:
        _LOOKUP.reset(token)


def note_unread(reason: Unread) -> None:
    """Keep the first reason. One that a retry can end wins, as the retry then tells what remains."""
    state = _LOOKUP.get()
    if state is not None and (state.unread is None or state.unread.fix and not reason.fix):
        state.unread = reason


def checkpoint() -> None:
    """Stop a look-up whose request budget ended. A list keeps its own bounds."""
    if _LOOKUP.get() is not None:
        from . import request_budget

        request_budget.checkpoint()
