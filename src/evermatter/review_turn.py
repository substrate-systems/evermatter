"""One listing's turn at a whole-vault review scan: it stops before the deadline, and the next listing goes on there.

The relation queue and the activation listing measure every page inside the request. In a large vault that takes
longer than the request may, so a turn ends a reserve before the deadline and names the cut on the request's budget.
A scan that always started at the first page would then never reach the last ones, so the place where a turn was cut
is kept for the process. It is a position in the walk, not a page: pages added or removed since shift it by a few,
and they are read on the next round.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import TypeVar

from . import request_budget

_T = TypeVar("_T")

#: Kept back from the page loop for what must follow it: the candidate queries over at most 200 pages or the ranking
#: of every finding, the review state, and the delivery.
RESERVE_SECONDS = request_budget.DELIVERY_RESERVE_SECONDS + 10.0
#: The largest share of the request's budget that the reserve may take, so a short budget still reads some pages.
RESERVE_SHARE = 0.5

#: What a cut listing's reply adds beside its counts.
MINIMUMS = {"counts_are": "at least"}


def summary(found: int, one: str, many: str) -> str:
    """What a cut listing says first: that it is not complete, what it holds, and how to go on."""
    held = f"At least {found} {one if found == 1 else many} found so far" if found else "Nothing found so far"
    return (
        "This list is not complete: time ran out before every page was read. "
        f"{held}; the pages that were not read can hold more. Ask for the list again to go on with those pages."
    )


_LOCK = threading.Lock()
#: Per vault and stage, the position of the first page that the last cut turn did not read.
_NEXT: dict[tuple[str, str], int] = {}


class Turn:
    """One scan. `cut` says, once its pages are read, whether the deadline ended it.

    Only a `bounded` turn under a request budget is cut or starts anywhere but at the first page: a lookup that must
    see every page, the background pass and a call without a deadline read the whole vault in its order.
    """

    def __init__(self, vault_root: Path, stage: str, *, bounded: bool) -> None:
        budget = request_budget.current() if bounded else None
        self.cut = False
        self._stage = stage
        self._key = (str(Path(vault_root).resolve()), stage)
        self._reserve = None if budget is None else min(RESERVE_SECONDS, budget.seconds * RESERVE_SHARE)
        with _LOCK:
            self._start = 0 if budget is None else _NEXT.get(self._key, 0)

    def rows(self, rows: Sequence[_T]) -> Iterator[_T]:
        """Each row from the turn's start on, then the rows before it, until the deadline."""
        start = self._start if self._start < len(rows) else 0
        for position in (*range(start, len(rows)), *range(start)):
            if self._ends_at(position):
                return
            yield rows[position]
        self._finished()

    def walked(self, walk: Callable[[Callable[[], bool]], Iterable[_T]]) -> Iterator[_T]:
        """The same turn over a walk whose length nobody knows: `walk(takes)` asks `takes()` once for each page it meets."""
        try:
            for wanted in (range(self._start, sys.maxsize), range(self._start)):
                if wanted:
                    yield from walk(self._takes(wanted))
        except request_budget.StageCut:
            if not self.cut:
                raise
            return
        self._finished()

    def _takes(self, wanted: range) -> Callable[[], bool]:
        met = 0

        def takes() -> bool:
            nonlocal met
            position, met = met, met + 1
            if position not in wanted:
                return False
            if self._ends_at(position):
                # The walk is too deep to return early, and the pages after this one need no look.
                raise request_budget.StageCut()
            return True

        return takes

    def _ends_at(self, position: int) -> bool:
        if self._reserve is None or not request_budget.cut_at_deadline(self._stage, reserve=self._reserve):
            return False
        self.cut = True
        with _LOCK:
            _NEXT[self._key] = position
        return True

    def _finished(self) -> None:
        if self._reserve is not None:
            with _LOCK:
                _NEXT.pop(self._key, None)
