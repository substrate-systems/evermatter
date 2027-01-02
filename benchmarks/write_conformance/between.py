"""Another writer's commit: in the core's twin between its plan and its commit, and in Python's twin before the save begins.

In the service the store thread waits while the core saves, so only a process that shares the lease can come between.
Here the store thread makes that commit itself, and derives its rows. What the core stores must then be what Python
stores after it, or the core must hand the save back.
"""

from __future__ import annotations

import contextvars
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest import mock

from .cases import BACK, TIDE, Edit, Row

if TYPE_CHECKING:
    from evermatter.vault_store.write import StoreChange

_OPERATION = "write_conformance"
_INDEX_SECONDS = 20.0

#: The path and the text of each page that an edit of this name removed.
_removed: dict[str, tuple[str, str]] = {}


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
        if new == BACK:
            path, text = _removed[name]
            puts.append(PagePut(path, text.encode()))
            continue
        if old is None and new is not None:
            is_path = name.startswith("Sources/")
            puts.append(PagePut(managed_join(f"{name}.md") if is_path else beside(stored(TIDE)[0], name), new.encode()))
            continue
        path, text = stored(name)
        if new is None:
            _removed[name] = path, text
            deletes.append(PageDelete(path))
            continue
        if old not in text:
            raise ValueError(f"{name} does not say {old!r}, so the other writer would change nothing")
        body = text.replace(old, new, 1).encode()
        put = PagePut(path, body) if to is None else PageMove(path, beside(path, to), body=body)
        (moves if to else puts).append(put)
    return StoreChange(Origin.GOVERNED, "another writer", puts=tuple(puts), deletes=tuple(deletes), moves=tuple(moves))


def _save(writer: Any, row: Row) -> None:
    from evermatter.governance import principal

    why = "An invented save of another writer."
    [(collection,)] = writer.connection.execute(
        "SELECT collection_id FROM collections WHERE manifest_path LIKE '%/' || ? || '/_collection.md'", (row.collection,)).fetchall()
    with principal.library_scope():
        if row.of is None:
            writer.append_record(collection, item=row.values, why=why)
            return
        [(key,)] = writer.connection.execute(
            "SELECT item_key FROM items WHERE collection_id = ? AND natural_key LIKE '%' || ? || '%'", (collection, row.of)).fetchall()
        container, version = writer.current_guards(collection, key)
        writer.update_record(
            collection, item_key=key, changes=row.values, expected_container_hash=container, expected_item_version=version, why=why)


def _commit(writer: Any, edits: Sequence[Edit | Row]) -> None:
    from evermatter.vault_store import write

    pages = [edit for edit in edits if isinstance(edit, Edit)]
    if pages:
        write.commit(writer, _change(writer.connection, pages))
    for edit in edits:
        if isinstance(edit, Row):
            _save(writer, edit)


def with_writer(vault: Path, work: Callable[[Any], None]) -> None:
    """Do ``work`` with the writer on the store thread, once the service's background work lets the vault boundary go."""
    from evermatter.collection_store import preview
    from evermatter.vault_store import media

    media.on_store_thread(vault, lambda: work(preview.bound_writer(vault)), operation=_OPERATION)


def before(vault: Path, edits: Sequence[Edit | Row]) -> None:
    """Commit ``edits`` now, on the store thread."""
    with_writer(vault, lambda writer: _commit(writer, edits))


@contextmanager
def as_the_save_begins(vault: Path, edits: Sequence[Edit | Row]) -> Iterator[None]:
    """Commit ``edits`` when a call in this context has named what it changes and its save begins.

    Python refuses the old id of an item whose page changed before the call. An item that changes after its id was read gets
    another refusal, and only that one can come from both twins."""
    from evermatter import find, save_route

    run, left = save_route.run, [edits]

    def saving(*arguments: Any, **options: Any) -> Any:
        if left:
            # The service begins each save on the store thread. Another writer has nothing of the request that waits here.
            contextvars.Context().run(on_store_thread(vault, left.pop()))
            if find.await_query_resolver_build(vault, _INDEX_SECONDS) is None:
                raise RuntimeError("Python's title index did not come up to the store after another writer's commit")
        return run(*arguments, **options)

    with mock.patch.object(save_route, "run", saving):
        yield
    if left:
        raise RuntimeError("the call began no save, so no other writer came between")


def on_store_thread(vault: Path, edits: Sequence[Edit | Row]) -> Callable[[], None]:
    """The same commit for a caller that is the store thread already, in the middle of a request."""
    from evermatter.collection_store import preview
    from evermatter.governance import principal
    from evermatter.vault_store import media, projector

    writer = preview.bound_writer(vault)

    def commit() -> None:
        # Background work holds the boundary for one unit at a time. The service waits as long for its own commits.
        for left in reversed(range(round(media.BUSY_WAIT_SECONDS / media.BUSY_POLL_SECONDS))):
            try:
                with principal.library_scope(), projector._holding_boundary(vault, _OPERATION):
                    return _commit(writer, edits)
            except projector.BoundaryBusy:
                if not left:
                    raise
                time.sleep(media.BUSY_POLL_SECONDS)

    return commit
