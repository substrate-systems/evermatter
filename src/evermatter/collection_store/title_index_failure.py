"""Why a collection's last targeted title-index build failed: one `store_meta` entry that a publish removes.

The entry sits under its own key prefix. The store head hash chains `txns`, and the published-replica evidence
reads named keys, so neither sees it; a release that does not know the prefix ignores it.
"""

from __future__ import annotations

import json

# This namespace, its record version and its cause codes are a closed storage protocol, not vocabulary.
PREFIX = "title-index-build:"
#: A stored row is larger than one build batch can copy.
ROW_TOO_LARGE = "ROW_TOO_LARGE"
#: The index expression raised while it folded a stored row.
FOLD_FAILED = "FOLD_FAILED"


def put(conn, collection_id: str, code: str, item_key: str | None) -> None:
    """Record the cause of a failed build and the item key of the row that failed it, when one row did."""
    value = json.dumps({"version": 1, "code": code, "item_key": item_key}, sort_keys=True, separators=(",", ":"))
    conn.execute("INSERT INTO store_meta(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (PREFIX + collection_id, value))


def clear(conn, collection_id: str) -> None:
    """Forget the cause once a build of the collection publishes."""
    conn.execute("DELETE FROM store_meta WHERE key=?", (PREFIX + collection_id,))


def read(conn, collection_id: str) -> dict | None:
    """The recorded cause (`code`, `item_key`), or None when the last build did not fail."""
    row = conn.execute("SELECT value FROM store_meta WHERE key=?", (PREFIX + collection_id,)).fetchone()
    return None if row is None else json.loads(row[0])
