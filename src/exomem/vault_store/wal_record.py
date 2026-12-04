"""The store thread's record of the WAL frames that a reader keeps it from copying (task 2.13).

``status`` reads the store out of process, and only the service knows which read snapshot is the
oldest, so the store thread writes this record to ``store_meta`` while frames wait past its limit
and once more when they are back under it. It is no derived row, so writing it moves no revision.
"""

from __future__ import annotations

import json
from sqlite3 import Connection
from typing import Any

from . import mode

#: The ``store_meta`` key: ``{"pending_frames", "limit_frames", "oldest_pin_seconds", "oldest_pin", "at"}``.
KEY = "vault_store_wal"


def record(handle: Any, *, pending_frames: int, limit_frames: int, pin: tuple[float, str] | None) -> None:
    """Write the frames that the last copy left in the WAL and the oldest read snapshot of the process.

    ``pin`` is that snapshot's age in seconds and holder, or None when no snapshot of this process is open.
    """
    from .write import timestamp

    value = {
        "pending_frames": pending_frames,
        "limit_frames": limit_frames,
        "oldest_pin_seconds": None if pin is None else round(pin[0], 1),
        "oldest_pin": None if pin is None else pin[1],
        "at": timestamp(),
    }
    # The key is the vault store's own record, like the unowned sweep's: no collection reads it.
    with handle.transaction(collection_free=True) as tx:
        tx.execute(
            "INSERT INTO store_meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (KEY, json.dumps(value, sort_keys=True)),
        )


def read(conn: Connection) -> dict | str | None:
    """The last record, None when the store has none, and "unknown" for one that cannot be read."""
    row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (KEY,)).fetchone()
    if row is None:
        return None
    try:
        found = json.loads(row[0])
    except ValueError:
        return mode.UNKNOWN
    return found if isinstance(found, dict) else mode.UNKNOWN


def holds_frames(found: dict | str | None) -> bool:
    """Whether a record says that frames wait past the limit; one that cannot be read counts as saying so.

    A record that cannot be read is replaced by the next turn's own state, as a record that waits is.
    """
    if found is None:
        return False
    if not isinstance(found, dict):
        return True
    try:
        return found["pending_frames"] > found["limit_frames"]
    except (KeyError, TypeError):
        return True
