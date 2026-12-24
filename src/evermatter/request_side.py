"""Long reads that a write needs before it commits, run on the request thread.

A write to a store-mode vault runs on the store thread, which serves every such write in turn. A read
that grows with the vault must not run there. The binding of a write (`Command.prepare_arguments`)
passes that read to `off_store_thread`. Where the store thread runs the write, the call raises
`HandedBack`: the attempt ends before its leaf and before any commit, the request thread runs the read
(`serve`), and the write is attempted again. The next attempt finds the result under the same key.

The binding therefore stays where it was, after the replay check of the idempotent claim. A repeated
call replays its stored outcome and binds nothing.

A result stays with its request, so the leaf can check it again before it commits (`recall`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from .cli_ops import OpError


class HandedBack(BaseException):
    """A write attempt that stops before its leaf, so that the request thread can run one read.

    It is no failure and no `Exception`: a handler of a write's failures must neither answer it nor
    record it.
    """

    def __init__(self, key: Any, work: Callable[[], Any]) -> None:
        super().__init__("a read runs on the request thread")
        self.key = key
        self.work = work


class _Side:
    """The results that one request holds for its write."""

    __slots__ = ("results", "hands_back", "in_leaf")

    def __init__(self, *, hands_back: bool) -> None:
        self.results: dict[Any, tuple[Any, Exception | None]] = {}
        #: Whether the caller of this attempt can take a read back.
        self.hands_back = hands_back
        #: True from the end of the binding: the leaf may have committed, so nothing is handed back.
        self.in_leaf = False


_SIDE: ContextVar[_Side | None] = ContextVar("evermatter_request_side", default=None)


def _answer(kept: tuple[Any, Exception | None]) -> Any:
    result, error = kept
    if error is not None:
        raise error
    return result


def _run(side: _Side | None, key: Any, work: Callable[[], Any]) -> Any:
    try:
        kept = (work(), None)
    except Exception as error:  # noqa: BLE001 - the write raises it again where it asked for the read
        kept = (None, error)
    if side is not None:
        side.results[key] = kept
    return _answer(kept)


def off_store_thread(vault_root: Path, key: Any, work: Callable[[], Any]) -> Any:
    """The result of the read `work`, which never runs on the vault's store thread.

    `key` names the read within its request. A result or an error that the request already holds for
    it answers at once.
    """
    from .collection_store import runtime

    side = _SIDE.get()
    if side is not None and key in side.results:
        return _answer(side.results[key])
    if side is not None and side.hands_back and not side.in_leaf:
        raise HandedBack(key, work)
    if runtime.on_store_thread(vault_root):
        # A call that another write made inside its leaf: no request thread can take the read.
        raise OpError(
            "REVIEW_QUEUES_WARMING",
            "This decision could not look its review item up here, so nothing was decided.",
            "Send the decision as a call of its own.",
            details={"committed": False},
        )
    return _run(side, key, work)


def keep(key: Any, result: Any) -> None:
    """Hold `result` under `key` for the leaf of this request."""
    if (side := _SIDE.get()) is not None:
        side.results[key] = (result, None)


def recall(key: Any) -> Any:
    """What this request holds under `key`, or None. A read that failed raises its error again."""
    side = _SIDE.get()
    return _answer(side.results[key]) if side is not None and key in side.results else None


def in_leaf() -> bool:
    """Whether a binding ran before this call, in the same write."""
    side = _SIDE.get()
    return side is not None and side.in_leaf


@contextmanager
def binding() -> Iterator[Callable[[], None]]:
    """Hold the results of one write from its binding to the end of its leaf.

    Yields the call that ends the binding. A write that another leaf calls gets results of its own.
    """
    side = _SIDE.get()
    if side is None or side.in_leaf:
        side = _Side(hands_back=False)
    token = _SIDE.set(side)

    def bound() -> None:
        side.in_leaf = True

    try:
        yield bound
    finally:
        side.in_leaf = False
        _SIDE.reset(token)


def serve(vault_root: Path, attempt: Callable[[], Any], *, before_read: Callable[[], None] | None = None) -> Any:
    """Run `attempt`, a write on the store thread, and each read that it hands back, on this thread."""
    from .vault_store import read

    side = _Side(hands_back=True)
    token = _SIDE.set(side)
    try:
        while True:
            try:
                return attempt()
            except HandedBack as owed:
                key, work = owed.key, owed.work
            if before_read is not None:
                before_read()
            try:
                # The same snapshot that a list of the review queues reads.
                with read.request_snapshot(vault_root, catch_up=True, holder="review_decision"):
                    _run(side, key, work)
            except Exception as error:  # noqa: BLE001 - the next attempt raises it, so the write records its refusal
                side.results.setdefault(key, (None, error))
    finally:
        _SIDE.reset(token)
