"""Long reads that a write needs before it commits, run on the request thread.

A write to a store-mode vault runs on the store thread, which serves every such write in turn. A read
that grows with the vault must not run there. The binding of a write (`Command.prepare_arguments`)
passes that read to `off_store_thread`. Where the store thread runs the write, the call raises
`HandedBack`: the attempt ends before its leaf and before any commit, the request thread runs the read
(`serve`), and the write is attempted again. The next attempt finds the result under the same key.

The binding therefore stays where it was, after the replay check of the idempotent claim. A repeated
call replays its stored outcome and binds nothing.

A result stays with its request, so the leaf can check it again before it commits (`recall`). A read
that refuses ends the write on the request thread.

A command that the save intake queues or receipts must not hand back: a caller that left during the first
attempt has no request thread that runs the read. Such a command declares its read
(`Command.look_up_first`), and the thread that sends the save runs it before the save is timed or
queued (`before_sending`). For a queued save that is the worker that applies it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, NamedTuple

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
        #: What names this call in a refusal, which the write adds on its way out.
        self.details: dict[str, Any] = {}


class _Side:
    """The results that one request holds for its write."""

    __slots__ = ("results", "hands_back", "in_leaf")

    def __init__(self, results: dict[Any, Any], *, hands_back: bool) -> None:
        self.results = results
        #: Whether the caller of this attempt can take a read back.
        self.hands_back = hands_back
        #: True from the end of the binding: the leaf may have committed, so nothing is handed back.
        self.in_leaf = False


_SIDE: ContextVar[_Side | None] = ContextVar("evermatter_request_side", default=None)


class LookUp(NamedTuple):
    """A read that a write declares (`Command.look_up_first`) and the key under which its leaf asks for it."""

    key: Any
    work: Callable[[], Any]
    #: Whether the read joins one snapshot of the store, as a list of the review queues does.
    snapshot: bool = True


#: What the sending thread read for its write, by key. The store thread runs in a copy of its
#: context.
_SENT: ContextVar[dict[Any, Any] | None] = ContextVar("evermatter_request_sent", default=None)


@contextmanager
def before_sending() -> Iterator[None]:
    """Hold what this thread reads for the write it sends next, until that write has answered."""
    token = _SENT.set({})
    try:
        yield
    finally:
        _SENT.reset(token)


def keep_sent(key: Any, result: Any) -> None:
    """Hold `result` for the write. A refusal in its place is raised where the write asks for it."""
    if (held := _SENT.get()) is not None:
        held[key] = result


def sent(key: Any) -> Any:
    """What the sending thread read under `key`, or None where it read nothing."""
    result = (_SENT.get() or {}).get(key)
    if isinstance(result, Exception):
        raise result
    return result


def off_store_thread(vault_root: Path, key: Any, work: Callable[[], Any]) -> Any:
    """The result of the read `work`, which never runs on the vault's store thread.

    `key` names the read within its request. A result that the request already holds answers at once.
    """
    from .collection_store import runtime

    side = _SIDE.get()
    if side is not None and key in side.results:
        return side.results[key]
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
    result = work()
    keep(key, result)
    return result


def keep(key: Any, result: Any) -> None:
    """Hold `result` under `key` for the leaf of this request."""
    if (side := _SIDE.get()) is not None:
        side.results[key] = result


def recall(key: Any) -> Any:
    """What this request holds under `key`, or None."""
    side = _SIDE.get()
    return side.results.get(key) if side is not None else None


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
        side = _Side({}, hands_back=False)
    token = _SIDE.set(side)

    def bound() -> None:
        side.in_leaf = True

    try:
        yield bound
    finally:
        side.in_leaf = False
        _SIDE.reset(token)


def serve(
    vault_root: Path,
    attempt: Callable[[], Any],
    *,
    on_refusal: Callable[[Exception, float], None],
    results: dict[Any, Any] | None = None,
    before_read: Callable[[], None] | None = None,
) -> Any:
    """Run `attempt`, a write on the store thread, and each read that it hands back, on this thread.

    `results` holds what the reads found. A caller that attempts its write several times passes the
    same one each time. A read that refuses ends the write here: the store may have no time left to
    take it again, and would then answer busy in place of the refusal. `on_refusal` gets that refusal
    and the seconds that the read took.
    """
    from .vault_store import read

    side = _Side({} if results is None else results, hands_back=True)
    token = _SIDE.set(side)
    try:
        while True:
            try:
                return attempt()
            except HandedBack as handed_back:
                owed = handed_back
            if before_read is not None:
                before_read()
            started = time.monotonic()
            try:
                # The same snapshot that a list of the review queues reads.
                with read.request_snapshot(vault_root, catch_up=True, holder="review_decision"):
                    side.results[owed.key] = owed.work()
            except Exception as error:
                if isinstance(error, OpError):
                    error.details.update(owed.details)
                on_refusal(error, time.monotonic() - started)
                raise
    finally:
        _SIDE.reset(token)
