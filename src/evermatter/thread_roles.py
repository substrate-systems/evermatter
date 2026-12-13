"""Which threads of this process run reads on behalf of many requests.

A thread such as the collection store's runs work that any request may be waiting on. Its CPU
during a slow command is not that command's own, and a reader of the call ledger should not
mistake it for a runaway helper. A thread registers itself at the start of its run loop; the
call ledger's CPU sample asks by native id. This module holds only that one fact and imports
nothing from the package, so a low-level thread can use it without a cycle.
"""

from __future__ import annotations

import threading

_lock = threading.Lock()
_shared: set[int] = set()


def mark_shared() -> None:
    """Record the calling thread as one that serves many requests."""
    with _lock:
        _shared.add(threading.get_native_id())


def is_shared(native_id: int) -> bool:
    """Whether a thread with this native id registered itself with `mark_shared`."""
    with _lock:
        return native_id in _shared
