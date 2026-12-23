"""Another writer's commit: in the core's twin between its plan and its commit, and in Python's twin before the save.

In the service the store thread waits while the core saves, so only a process that shares the lease can come between.
Here the store thread makes that commit itself, and derives its rows. What the core stores must then be what Python
stores after it, or the core must hand the save back.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .cases import TIDE, Edit

if TYPE_CHECKING:
    from evermatter.vault_store.write import StoreChange

_OPERATION = "write_conformance"


def _change(conn: sqlite3.Connection, edits: Sequence[Edit]) -> StoreChange:
    from evermatter.kbdir import managed_join
    from evermatter.vault_store.write import Origin, PageDelete, PageMove, PagePut, StoreChange

    def stored(name: str) -> tuple[str, str]:
        """The page at this path, or else the only one of this file name."""
        found = "SELECT path, CAST(body AS TEXT) FROM store_pages WHERE "
        path = managed_join(name if Path(name).suffix else f"{name}.md")
        [page] = conn.execute(f"{found} path = ?", (path,)).fetchall() or conn.execute(
            f"{found} '/' || path LIKE '%/' || ? || '.md'", (name,)).fetchall()
        return page

    def beside(path: str, name: str) -> str:
        return f"{path.rpartition('/')[0]}/{name}.md"

    puts, deletes, moves = [], [], []
    for name, old, new, to in edits:
        if old is None and new is not None:
            is_path = name.startswith("Sources/")
            puts.append(PagePut(managed_join(f"{name}.md") if is_path else beside(stored(TIDE)[0], name), new.encode()))
            continue
        path, text = stored(name)
        if new is None:
            deletes.append(PageDelete(path))
            continue
        if old not in text:
            raise ValueError(f"{name} does not say {old!r}, so the other writer would change nothing")
        body = text.replace(old, new, 1).encode()
        put = PagePut(path, body) if to is None else PageMove(path, beside(path, to), body=body)
        (moves if to else puts).append(put)
    return StoreChange(Origin.GOVERNED, "another writer", puts=tuple(puts), deletes=tuple(deletes), moves=tuple(moves))


def _commit(writer: Any, edits: Sequence[Edit]) -> None:
    from evermatter.vault_store import write

    write.commit(writer, _change(writer.connection, edits))


def before(vault: Path, edits: Sequence[Edit]) -> None:
    """Commit ``edits`` now, on the store thread."""
    from evermatter.vault_store import projector

    projector.store_thread_runner(vault, operation=_OPERATION)(lambda writer: _commit(writer, edits))


def on_store_thread(vault: Path, edits: Sequence[Edit]) -> Callable[[], None]:
    """The same commit for a caller that is the store thread already, in the middle of a request."""
    from evermatter.collection_store import preview
    from evermatter.governance import principal
    from evermatter.vault_store import projector

    writer = preview.bound_writer(vault)

    def commit() -> None:
        with principal.library_scope(), projector._holding_boundary(vault, _OPERATION):
            _commit(writer, edits)

    return commit
