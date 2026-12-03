"""The bounded path history of canonical vault writes."""

from __future__ import annotations

import json

# A larger delta costs roughly as much as deriving a new corpus.
PAGE_DELTA_LIMIT = 64
# At the designed save rate this keeps nearly a minute of commit history.
_HISTORY = 128
_HEAD = "vault.commit_paths.head"
_SLOT_PREFIX = "vault.commit_paths.slot."


def _slot(point: int) -> str:
    return f"{_SLOT_PREFIX}{point % _HISTORY}"


def point(conn) -> int:
    """Return the canonical commit point the caller's SQLite snapshot reads."""
    row = conn.execute("SELECT value FROM store_meta WHERE key=?", (_HEAD,)).fetchone()
    return 0 if row is None else int(row[0])


def record(conn, paths) -> None:
    """Advance the point and record the affected paths in the caller's write transaction."""
    current = point(conn) + 1
    names = set()
    for path in paths:
        names.add(path)
        if len(names) > PAGE_DELTA_LIMIT:
            break
    recorded = sorted(names) if len(names) <= PAGE_DELTA_LIMIT else None
    entry = json.dumps([current, recorded], separators=(",", ":"))
    conn.executemany(
        "INSERT INTO store_meta(key,value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        ((_HEAD, str(current)), (_slot(current), entry)),
    )


def since(conn, start: int) -> tuple[int, frozenset[str]] | None:
    """Return the point and complete delta in this snapshot, or require a rebuild."""
    end = point(conn)
    if start < 0 or start > end or end - start > _HISTORY:
        return None
    slots = [_slot(at) for at in range(start + 1, end + 1)]
    if not slots:
        return end, frozenset()
    rows = dict(conn.execute(
        "SELECT key,value FROM store_meta WHERE key IN (SELECT value FROM json_each(?))",
        (json.dumps(slots),),
    ))
    changed = set()
    for at, slot in enumerate(slots, start=start + 1):
        try:
            recorded, paths = json.loads(rows[slot])
        except (KeyError, ValueError, TypeError):
            return None
        if (
            recorded != at
            or not isinstance(paths, list)
            or not all(isinstance(path, str) for path in paths)
        ):
            return None
        changed.update(paths)
        if len(changed) > PAGE_DELTA_LIMIT:
            return None
    return end, frozenset(changed)
