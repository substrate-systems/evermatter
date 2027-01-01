"""The views that a store still has to publish, and the way to have its thread go on with them.

A save leaves the views of its collection `pending`, and the store thread publishes them in turns that end by time. After
two passes it looks at what is left only when the next save wakes it, or after its retry interval. A twin that is read
then holds views that are published in whichever later step the thread finds the time for, and in another one than in the
other twin. So a step is over only when no view is pending, and the thread is asked for its next pass instead of waited
for. A copy of a real store begins with the history pages of every collection pending, which is many passes.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path

#: The name of this work in what a twin says that its store still owes, with the number of views.
OWED = "pending views"


def pending(store: Path) -> int:
    """How many views wait for the store thread. One whose path can never be written waits for nothing."""
    from evermatter.collection_store import views

    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)) as conn:
        paths = conn.execute("SELECT path FROM projection_state WHERE state = 'pending'").fetchall()
    return sum(views.publication_fault(path) is None for (path,) in paths)


def go_on(vault: Path) -> bool:
    """Ask the store thread for another pass over the pending views, as a save does. False while it is still at them."""
    from evermatter.collection_store import runtime

    thread = runtime._SERVERS[vault.resolve()]
    with thread._condition:
        if thread._views_owed or thread._views_after is not None or thread._views_passes < 2:
            return False
        thread._wake_views()
        thread._ticks["views"] = min(thread._ticks["views"], time.monotonic())
        thread._condition.notify_all()
    return True


def owed(store: Path, vault: Path) -> dict[str, int]:
    """The views that are still to be published, under `OWED`, and nothing when there is none.

    A vault whose views are not published keeps them pending, so none of them is owed.
    """
    from evermatter.collection_store import capability

    if not capability.views_published(vault) or not (left := pending(store)):
        return {}
    go_on(vault)
    return {OWED: left}
