"""One recall request's scope: one policy, the request's own store readers and its per-request answers.

A recall (``activate_context``, ``search``, ``ask_memory``) asks the same governance questions about many
paths. Without this scope each check loaded and validated the policy again, opened and parsed the store
again, and repeated answers that cannot change inside one read. The scope holds them for the request
and drops them when it ends, so a change made between two requests is what the next one reads.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

_T = TypeVar("_T")

#: The thread that opened the current recall request, or None outside one.
_OWNER: ContextVar[int | None] = ContextVar("evermatter_recall_request_owner", default=None)


@contextmanager
def request() -> Iterator[None]:
    """Run one recall request in its scope; a nested call joins the scope already open.

    Every check inside one request sees one policy, the one its first check loads; a policy change
    takes effect at the next request. Only a read opens this scope, as for
    ``policy.request_policy_snapshot``. The request's readers hold no transaction between reads, so a
    read that follows a commit, one the request made included, sees it.
    """
    if _OWNER.get() is not None:
        yield
        return
    from .collection_store import connection
    from .governance import policy

    with ExitStack() as scope:
        scope.callback(_OWNER.reset, _OWNER.set(threading.get_ident()))
        scope.enter_context(policy.request_policy_snapshot())
        scope.enter_context(connection.request_readers())
        yield


def active() -> bool:
    """Whether this thread runs inside the recall request that it opened."""
    return _OWNER.get() == threading.get_ident()


def memo(key: tuple[Any, ...], compute: Callable[[], _T]) -> _T:
    """``compute()`` once per key for the rest of this recall request, and every time outside one.

    The answer lives in the request's policy snapshot (``policy.request_snapshot_memo``), so a write's
    decisions, which leave that snapshot, compute afresh. Only the thread that opened the request keeps
    an answer; a failure is never kept.
    """
    from .governance import policy

    if not active():
        return compute()
    return policy.request_snapshot_memo(key, compute)
