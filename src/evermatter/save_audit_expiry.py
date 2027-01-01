"""The end of what a save of the save core leaves beside its pages: its outcome and its result in the store, and its journal.

A journal holds the earlier text of each page that its save replaced, so it is a private copy that has to end. The core
removes the old ones, but only while it saves. The daily audit removes them here as well, also after the owner took the
saves back (OpenSpec change `move-the-evermatter-core-to-rust`, D12).

A journal goes before its outcome does, so a run that is killed in between is finished by the next one. A journal without
an outcome stays: nothing says that its save landed, and it may be the only copy of what that save was about to replace.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from . import save_settle

#: No claim is settled from a token this old (`save_settle.CLAIM_SECONDS`), and no audit looks at one (`KEPT_SECONDS`).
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
    ends = f"{max(0, int((now - ENDS_AFTER_SECONDS) * 1000)):012x}"
    removed = 0
    while not stop.is_set():
        batch = server.call(lambda: _forget(preview.bound_writer(vault), journals, ends), wake_maintenance=False,
                            _accept_until=time.monotonic() + _WAIT_SECONDS)
        removed += batch
        if batch < _BATCH:
            break
    return removed


def _forget(writer: Any, journals: Path, ends: str) -> int:
    outcome = save_settle.OUTCOME
    with writer.handle.transaction(collection_free=True) as tx:
        tokens = [token for (token,) in tx.execute(
            "SELECT substr(key, ?) FROM store_meta WHERE key >= ? AND key < ? ORDER BY key LIMIT ?",
            (len(outcome) + 1, outcome, outcome + ends, _BATCH)).fetchall()]
        for token in tokens:
            (journals / f"{token}.jsonl").unlink(missing_ok=True)
        for kind in (outcome, save_settle.RESULT):
            tx.executemany("DELETE FROM store_meta WHERE key = ?", [(kind + token,) for token in tokens])
    return len(tokens)
