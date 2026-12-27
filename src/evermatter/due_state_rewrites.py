"""Refresh what is due for pages that a machine-owned write changed, many pages at a time.

A media step or an extraction writes a kept file's page again after the save that made it. The
delta of that save described the text before, so without a refresh the page's due item and its
artifact-role row name a text that is gone: a dismissal of the page as it now reads does not
match the item, and the role state answers "unknown". No person made such a write, so it moves
no count of saves (`count_write=False`).

On the S1 arm each commit appends one item to the projection queue, which carries the commit's
points and saves at most once per interval. Elsewhere a delta saves the whole projection file.
There the pages wait here instead: a worker refreshes the first ones at once, and then takes
what gathered in the meantime once per interval. A pass over thousands of files so pays for a
save per interval and not for one per file.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from pathlib import Path

log = logging.getLogger(__name__)

#: Pages that one delta takes. The delta holds the projection's lock, which a foreground save
#: waits for where no queue serves the vault. An allowance.
BATCH_PAGES = 64

#: The pages that wait for the worker, by vault, in the order they were first written. The key's
#: presence means that one worker runs for that vault and will take them. Guarded by `_LOCK`.
_WAITING: dict[str, dict[str, None]] = {}
_LOCK = threading.Lock()


def refresh(vault_root: Path, paths: Iterable[Path]) -> None:
    """Refresh the due items and role rows of pages whose machine-owned write has committed.

    It never raises and, where no queue serves the vault, never waits for the projection.
    """
    root = Path(vault_root)
    base = root.absolute()
    written = (path.absolute() for path in paths if path.suffix.lower() == ".md")
    pages = [path.relative_to(base).as_posix() for path in written if path.is_relative_to(base)]
    if not pages:
        return
    from . import due_state, due_state_queue

    if due_state_queue.serves(root) or due_state._sync_due_state_warm():  # noqa: SLF001 -- the suite's inline seam
        _apply(root, pages)
        return
    key = str(root)
    with _LOCK:
        waiting = _WAITING.get(key)
        if waiting is not None:
            waiting.update(dict.fromkeys(pages))
            return
        _WAITING[key] = dict.fromkeys(pages)
    try:
        # Not a daemon: a one-shot process, such as a backfill on the command line, ends with pages
        # still waiting, and nothing else would refresh them before the next reconcile.
        threading.Thread(target=_run, args=(root, key), name="exomem-due-state-rewrites").start()
    except RuntimeError:
        with _LOCK:
            _WAITING.pop(key, None)
        log.warning("could not start the due-state refresh of rewritten pages for %s", root, exc_info=True)


def _apply(root: Path, pages: Iterable[str]) -> None:
    from . import due_state

    due_state.refresh_after_writes(root, [due_state.PageWrite(page) for page in pages], count_write=False)


def _run(root: Path, key: str) -> None:
    from . import due_state_queue
    from .foreground_activity import background_scope
    from .governance.principal import library_scope

    try:
        # An owner-local worker: a request's principal does not cross into this thread.
        with background_scope(root), library_scope():
            while pages := _take(key):
                for start in range(0, len(pages), BATCH_PAGES):
                    _apply(root, pages[start : start + BATCH_PAGES])
                # Returns at once when the process ends, so its exit waits for the pages but not for the interval.
                threading.main_thread().join(due_state_queue.SAVE_INTERVAL_SECONDS)
    except Exception:  # noqa: BLE001 -- advisory work; the next reconcile repairs the rows
        log.warning("due-state refresh of rewritten pages failed for %s", root, exc_info=True)
        with _LOCK:
            _WAITING.pop(key, None)


def _take(key: str) -> list[str]:
    """The pages that wait. With none the vault's entry goes in the same step, so a write from now on starts a worker."""
    with _LOCK:
        pages = list(_WAITING[key])
        if pages:
            _WAITING[key] = {}
        else:
            del _WAITING[key]
        return pages
