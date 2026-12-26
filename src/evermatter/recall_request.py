"""Reuse policy loads and derived answers while computing recall candidates."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

_T = TypeVar("_T")

#: The thread that opened the current computation scope, or None outside one.
_OWNER: ContextVar[int | None] = ContextVar("evermatter_recall_request_owner", default=None)


@contextmanager
def request() -> Iterator[None]:
    """Share one policy while selecting candidates or compiling an activation packet.

    Release and reply attachments need live policy after this scope closes. A
    slice compiled inside a map must suspend the snapshot for its own guard.
    """
    if _OWNER.get() is not None:
        yield
        return
    from .governance import policy

    token = _OWNER.set(threading.get_ident())
    try:
        with policy.request_policy_snapshot():
            yield
    finally:
        _OWNER.reset(token)


def active() -> bool:
    """Whether this thread opened the current computation scope."""
    return _OWNER.get() == threading.get_ident()


def memo(key: tuple[Any, ...], compute: Callable[[], _T]) -> _T:
    """``compute()`` once per key inside this computation, and every time outside one.

    The answer lives in the policy snapshot (``policy.request_snapshot_memo``), so a write's
    decisions, which leave that snapshot, compute afresh. Only the thread that opened the request keeps
    an answer; a failure is never kept.
    """
    from .governance import policy

    if not active():
        return compute()
    return policy.request_snapshot_memo(key, compute)
