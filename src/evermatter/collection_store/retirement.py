"""Whether the store holds a retired collection or field, for a reader that cannot treat one as retired.

Such a reader answers a retired collection or field like any other, so the read door asks this before each read and again once
it has the reply. The answer is kept per process and names the commit that it was worked out at. A read at the same commit
costs one look at the store's head. After other commits only the collections that they name are looked at again, and
only a manifest that is new is read.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .. import structured_collections as collections
from . import connection, schema

#: What names a commit of one store. A copy that took the store's place has another instance id.
_HEAD = (schema.META_STORE_ID, schema.META_INSTANCE_ID, schema.META_COMMIT_SEQ, schema.META_STORE_HEAD_HASH)
_VERSIONS = "SELECT collection_id, manifest_version FROM collections"
_SINCE = " WHERE collection_id IN (SELECT collection_id FROM txns WHERE commit_seq > ?)"


@dataclass(frozen=True)
class _Known:
    head: tuple[str | None, ...]
    versions: dict[str, int]
    retired: frozenset[str]


#: The last answer. A process reads one store; a read of another one works its answer out afresh.
_known: _Known | None = None


def any_retired(root: Path, reader: sqlite3.Connection | None = None) -> bool:
    """Whether a collection of the store at ``root``, or a field of one, is retired as of the store's last commit, or as of the snapshot that
    ``reader`` holds. A vault without a store has none. Raises where the store or a manifest cannot be read: the caller
    must not take that for a no."""
    from . import runtime

    if reader is not None:
        return _any_retired(reader)
    path = connection.store_path(root)
    if not path.exists():
        return False
    with connection.store_reader(path, runtime.reader_pool(root, path)) as conn:
        conn.execute("BEGIN")
        try:
            return _any_retired(conn)
        finally:
            conn.execute("ROLLBACK")


def _any_retired(conn: sqlite3.Connection) -> bool:
    global _known

    found = dict(conn.execute("SELECT key, value FROM store_meta WHERE key IN (?, ?, ?, ?)", _HEAD))
    head, known = tuple(found.get(key) for key in _HEAD), _known
    # A store without a commit has no head, and then nothing proves that an earlier answer is about it.
    if known is None or known.head[-1] is None or head[-1] is None or known.head[:2] != head[:2]:
        known = None
    elif known.head == head:
        return bool(known.retired)
    elif conn.execute("SELECT store_head_hash FROM txns WHERE commit_seq = ?",
                      (int(known.head[2]),)).fetchone() != (known.head[-1],):
        known = None  # The store went back to before that commit, and on from there.
    current = conn.execute(_VERSIONS) if known is None else conn.execute(_VERSIONS + _SINCE, (int(known.head[2]),))
    versions = {} if known is None else dict(known.versions)
    retired = set() if known is None else set(known.retired)
    for collection_id, version in current.fetchall():
        if versions.get(collection_id) == version:
            continue
        row = conn.execute("SELECT manifest_text FROM collection_manifests WHERE collection_id = ? "
                           "AND manifest_version = ?", (collection_id, version)).fetchone()
        gone = collections.sets_aside(row[0] if row else "")
        (retired.add if gone else retired.discard)(collection_id)
        versions[collection_id] = version
    _known = _Known(head, versions, frozenset(retired))
    return bool(retired)
