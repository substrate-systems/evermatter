"""The state of one look-up over the review queues, which the queues' own readers fill in.

A decision reads the queues to find one item. The reader of a queue that could not be read says so
here (`note_unread`), so the look-up never calls an item missing that it did not see.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class Lookup:
    #: Whether the readers run their own whole pass and leave the held background pass aside.
    own_pass: bool = False
    #: Whether a part of a queue was not read.
    unread: bool = False
    #: Whether a queue was answered from a held pass that is older than the vault.
    older_pass: bool = False


_LOOKUP: ContextVar[Lookup | None] = ContextVar("evermatter_review_lookup", default=None)


def current() -> Lookup | None:
    return _LOOKUP.get()


@contextmanager
def lookup(*, own_pass: bool = False) -> Iterator[Lookup]:
    """Read the review surfaces to find one item: nothing read inside records a surfacing.

    A decision that names an item by id reads every queue whole to find it. Stamping that read
    would record a first surfacing, and arm a quiet offer, for items nobody was shown.
    """
    state = Lookup(own_pass=own_pass)
    token = _LOOKUP.set(state)
    try:
        yield state
    finally:
        _LOOKUP.reset(token)


def note_unread() -> None:
    if (state := _LOOKUP.get()) is not None:
        state.unread = True


def note_older_pass() -> None:
    if (state := _LOOKUP.get()) is not None:
        state.older_pass = True


def checkpoint() -> None:
    """Stop a look-up whose request budget ended. A list keeps its own bounds."""
    if _LOOKUP.get() is not None:
        from . import request_budget

        request_budget.checkpoint()
