"""Which threads of this process run reads on behalf of many requests.

A thread such as the collection store's runs work that any request may be waiting on. Its CPU
during a slow command is not that command's own, and a reader of the call ledger should not
mistake it for a runaway helper. A thread registers itself at the start of its run loop; the
call ledger's CPU sample asks by native id and start time, because Linux gives an exited
thread's native id to a new thread. This module holds that one fact, and the parser of the
`/proc` task line that gives a thread's start time. It imports nothing from the package, so a
low-level thread can use it without a cycle.
"""

from __future__ import annotations

import threading
from typing import NamedTuple

_lock = threading.Lock()
_shared: set[tuple[int, int]] = set()
# Answers "is the calling thread one of these" from inside the thread, where a reused native id cannot confuse it.
_here = threading.local()


class TaskStat(NamedTuple):
    started_ticks: int
    cpu_ticks: int
    os_name: str


def parse_task_stat(text: str) -> TaskStat:
    """One task's start time, user plus system CPU ticks and OS-level name from its `/proc` `stat` line.

    Raises ValueError or IndexError on a line that does not have that layout.
    """
    # The name sits in parentheses and may itself hold spaces or parentheses, so split on the last one.
    name = text[text.index("(") + 1 : text.rindex(")")]
    fields = text[text.rindex(")") + 1 :].split()
    return TaskStat(started_ticks=int(fields[19]), cpu_ticks=int(fields[11]) + int(fields[12]), os_name=name)


def mark_shared() -> None:
    """Record the calling thread as one that serves many requests."""
    _here.shared = True
    native_id = threading.get_native_id()
    try:
        with open(f"/proc/self/task/{native_id}/stat", encoding="utf-8") as handle:
            started = parse_task_stat(handle.read()).started_ticks
    except (OSError, ValueError, IndexError):
        # Without a start time a later thread that reuses this id would read as shared; leave it unmarked.
        return
    with _lock:
        _shared.add((native_id, started))


def is_shared(native_id: int, started_ticks: int) -> bool:
    """Whether the thread with this native id and start time registered itself with `mark_shared`."""
    with _lock:
        return (native_id, started_ticks) in _shared


def marked_shared() -> bool:
    """Whether the calling thread registered itself with `mark_shared`."""
    return getattr(_here, "shared", False)
