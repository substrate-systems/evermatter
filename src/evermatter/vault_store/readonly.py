"""Open a vault store for reading where nothing may write, such as the backup Job's read-only clone.

One opener serves the commands that read a store-mode vault's mode or pages without the service: the media
manifest, ``cli_fence.require``'s mode check and the vault check's store fallback. The backup Job mounts the
volume read-only, so a plain ``mode=ro`` open of a WAL store fails there whenever SQLite must create ``-shm``.

| The ``-wal`` file                       | The open           | The result               |
|-----------------------------------------|--------------------|--------------------------|
| absent or empty, and no ``-shm``        | ``immutable=1``    | exact                    |
| non-empty, or a ``-shm`` beside it      | ``mode=ro``        | reads the WAL's commits  |
| the open or the first read fails        | none               | unknown, never file mode |

A ``-shm`` means that a connection may still be open: SQLite removes it at the last close. ``immutable=1`` would
then read the database file without the commits that a live writer adds, so such a store opens ``mode=ro``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from ..collection_store import connection, schema

#: The refusal of a store that exists and cannot be read: its mode and its pages are unknown.
UNKNOWN = "VAULT_STORE_READ_UNKNOWN"


def open_reader(path: Path) -> tuple[sqlite3.Connection, int]:
    """The store at ``path`` opened read-only, with its schema version, or the refusal that says it is unknown.

    An absent store raises ``COLLECTION_STORE_ABSENT``, which callers read as no store. A store that a newer
    build wrote keeps its own refusal. Any other failure to open or read is ``UNKNOWN``.
    """
    try:
        immutable = connection.no_live_wal(path)
        return connection._open_read_only(path, connection.BUSY_TIMEOUT_MS, immutable=immutable)
    except (sqlite3.Error, OSError) as error:
        raise _unknown(error) from None


@contextmanager
def clone_reads() -> Iterator[None]:
    """Run a process's work on a clone that nothing writes: every read-only store open follows the opener's rule.

    Only a process whose volume no writer reaches may enter it. A pooled reader that opened ``immutable=1`` beside
    a live writer would never see that writer's commits.
    """
    connection._CLONE_READS = True
    try:
        yield
    finally:
        connection._CLONE_READS = False


def _unknown(error: BaseException) -> connection.CollectionStoreError:
    return connection.CollectionStoreError(
        UNKNOWN, f"the vault store could not be read ({type(error).__name__}), so its mode and pages are unknown")


def holds_page(vault_root: Path, rel: str) -> bool:
    """Whether the vault's store holds a page at ``rel``; False with no store or a store before store mode.

    A store that cannot be read raises ``UNKNOWN``: the caller never reads that as "no page".
    """
    from ..governance import trusted_views

    path = connection.store_path(vault_root)
    if not path.is_file():
        return False
    reader, found = open_reader(path)
    with closing(reader):
        if found < schema.VAULT_STORE_SCHEMA_VERSION:
            return False
        pages = trusted_views.source(reader, "store_pages")
        return reader.execute(f"SELECT 1 FROM {pages} WHERE path = ?", (rel,)).fetchone() is not None
