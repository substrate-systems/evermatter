"""The end of what a save of the save core leaves beside its pages: its journal, and its result in the store.

A journal holds the earlier text of each page that its save replaced, so it is a private copy that has to end. The core
removes the old ones, but only while it saves. The daily audit removes them here as well, also after the owner took the
saves back (OpenSpec change `move-the-evermatter-core-to-rust`, D12). It alone removes a result, which only a claim that
is still open asks for, so it stops at the oldest one (`IdempotencyStore.settled_below`).

Nothing removes an outcome. Without it a token reads as a save that never landed, and its call would be made again.

A journal without an outcome stays: nothing says that its save landed, and it may be the only copy of what that save was
about to replace.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from . import save_settle

#: No audit looks at a save this old (`KEPT_SECONDS`).
ENDS_AFTER_SECONDS = 30 * 86_400.0
#: How many saves one transaction forgets, and how long it may wait for the store's thread.
_BATCH = 200
_WAIT_SECONDS = 10.0


def remove(vault: Path, journals: Path, now: float, *, stop: threading.Event) -> int:
    """Remove what the saves of more than 30 days before ``now`` left, and return how many saves that were."""
    from .collection_store import preview, runtime

    server = runtime._server(vault)
    if server is None:  # no service has this vault's store, so nothing here may write to it
        return 0
    ends = min(f"{max(0, int((now - ENDS_AFTER_SECONDS) * 1000)):012x}", server.manager.idempotency.settled_below())
    old = sorted(path.stem for path in journals.glob("*.jsonl") if path.stem < ends)
    removed = 0
    while not stop.is_set():
        some, old = old[:_BATCH], old[_BATCH:]
        batch = server.call(lambda some=some: _forget(preview.bound_writer(vault), journals, ends, some),
                            wake_maintenance=False, _accept_until=time.monotonic() + _WAIT_SECONDS)
        removed += batch
        if not old and batch < _BATCH:
            break
    return removed


def _forget(writer: Any, journals: Path, ends: str, old: list[str]) -> int:
    """Remove the journals ``old`` whose outcome is known, and the first results below ``ends``."""
    outcome, result = save_settle.OUTCOME, save_settle.RESULT
    with writer.handle.transaction(collection_free=True) as tx:
        tokens = {token for token in old
                  if tx.execute("SELECT 1 FROM store_meta WHERE key = ?", (outcome + token,)).fetchone()}
        tokens.update(token for (token,) in tx.execute(
            "SELECT substr(key, ?) FROM store_meta WHERE key >= ? AND key < ? ORDER BY key LIMIT ?",
            (len(result) + 1, result, result + ends, _BATCH)).fetchall())
        for token in tokens:
            (journals / f"{token}.jsonl").unlink(missing_ok=True)
        tx.executemany("DELETE FROM store_meta WHERE key = ?", [(result + token,) for token in tokens])
    return len(tokens)
