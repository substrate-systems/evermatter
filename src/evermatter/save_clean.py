"""Take the words that a removal forgets out of what the save core keeps of its saves.

The core keeps the request of each save and the pages that it replaced in a journal beside the store, and the save's
reply in its result row (`save_settle`). A removal cleans the pages and the rows, so both would keep the words for a
week. The save's outcome never changes, because it alone stops a save that is sent again from landing twice. Such a
save is then answered as saved without its reply.

No forgotten word goes into a log or an error here. An error of the JSON parser holds its text, so none leaves.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

from . import save_audit
from .save_settle import BY_PYTHON, CLEANED, OUTCOME, RESULT

logger = logging.getLogger(__name__)


def clean(root: Path, holds: Callable[[str], bool]) -> tuple[int, list[str]]:
    """Take out what ``holds`` finds. Returns how many saves were cleaned, and the tokens whose journal had to stay.

    The caller runs on the store's own thread and holds the vault's write boundary, so no save of the core commits
    meanwhile. A journal without an outcome may be of a save that still lands: it stays until the core or
    `save_settle.settle` has decided the save, and another call then takes it. The rows change before the first journal
    goes, because the audit takes a result without its journal for a save that lost it. So a call that ended between
    the two leaves only journals, and the next call takes them.

    The words stay in the free pages of the store until the removal compacts it.
    """
    from .collection_store import connection, preview
    from .governance.transaction import fsync_directory
    from .vault_store import projector

    store = connection.store_path(root)
    folder = store.with_name(save_audit.JOURNAL_DIRNAME)
    journals = {path.stem: path for path in folder.glob("*.jsonl")}
    writer = preview.bound_writer(root)
    if writer is None:
        if journals or store.exists():
            raise projector.StoreNotServed("the save core's journals are cleaned on the thread of the vault's store")
        return 0, []
    writer.handle.require_owner_thread()
    held = {token for token, path in journals.items() if _in_file(path, holds)}
    with writer.handle.transaction(collection_free=True) as tx:
        outcomes = {key.removeprefix(OUTCOME) for (key,) in tx.execute(
            "SELECT key FROM store_meta WHERE key GLOB ?", (f"{OUTCOME}*",))}
        # As bytes: SQLite's own error about a text that is not UTF-8 holds that text.
        results = {key.removeprefix(RESULT): value for key, value in tx.execute(
            "SELECT key, CAST(value AS BLOB) FROM store_meta WHERE key GLOB ?", (f"{RESULT}*",))}
        ended = held & (outcomes | _expired(journals, outcomes))
        emptied = {token for token, value in results.items() if value not in (BY_PYTHON.encode(), CLEANED.encode())
                   and (token in ended or _in_line(value, holds))}
        tx.executemany("UPDATE store_meta SET value = ? WHERE key = ?", [(CLEANED, RESULT + token) for token in emptied])
    waiting = held - ended
    for token in ended:
        try:
            journals[token].unlink(missing_ok=True)
        except OSError as error:
            logger.warning("a journal of the save core could not be removed (%s)", type(error).__name__)
            waiting.add(token)
    if ended:
        fsync_directory(folder)
    return len((ended | emptied) - waiting), sorted(waiting)


def _expired(tokens: Iterable[str], outcomes: set[str]) -> set[str]:
    """The tokens of which no save can land any more: the core itself drops their journals at its next save
    (`journal::prune`)."""
    oldest = min([f"{int((time.time() - save_audit.KEPT_SECONDS) * 1000):012x}", *outcomes])
    return {token for token in tokens if token < oldest}


def _in_file(path: Path, holds: Callable[[str], bool]) -> bool:
    try:
        # Not `splitlines`: the core writes a line separator inside a text as it is.
        return any(_in_line(line, holds) for line in path.read_bytes().split(b"\n") if line)
    except FileNotFoundError:
        return False
    except OSError:  # it may hold the words
        return True


def _in_line(line: bytes, holds: Callable[[str], bool]) -> bool:
    """Whether a text of this JSON value holds the words. The escapes of JSON hide where a word begins, so ``holds``
    gets each text as it was. A line that does not parse may hold them."""
    try:
        value = json.loads(line, parse_int=str, parse_float=str)
    except (ValueError, RecursionError):
        return True
    return any(holds(text) for text in _texts(value))


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for name, each in value.items():
            yield name
            yield from _texts(each)
    elif isinstance(value, list):
        for each in value:
            yield from _texts(each)
