"""The dated-row index: each row's start, finish and due value, kept for the recall agenda (schema 24).

``item_dates`` is maintained in the canonical item transaction and built by a backfill, as
``reference_index`` is. It derives entirely from items, so a replica leaves it empty, and a collection
with no ``item_date_state`` row, or one with ``ready=0``, reads as warming: the agenda never reports an
unbuilt index as having no dates.

Every Planning row is indexed, dated or not, because an undated item in a waiting status still belongs
on the agenda. A Records row is indexed only when its collection declares ``dated``. An entry holds no
title: the agenda decodes the rows it serves.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from typing import Any

from .. import structured_collections as collections
from . import typed_storage

#: The row families the index holds. They name the two native row profiles, a fixed protocol and not vocabulary.
PLANNING = "planning"
RECORDS = "records"
#: Why a collection's index is warming, for the agenda to say so: a store upgraded to this schema or assembled
#: without the create path, or a changed `dated` declaration. These are this module's own closed tokens.
UPGRADE = "upgrade"
DECLARATION = "declaration"
_CAUSE_TEXT = {UPGRADE: "indexing its dates after an upgrade or restore",
               DECLARATION: "indexing its dates after its date fields changed"}


def cause_text(cause: str) -> str:
    """The plain words the agenda gives for a warming cause."""
    return _CAUSE_TEXT.get(cause, _CAUSE_TEXT[UPGRADE])


def effective(manifest) -> collections.DatedDeclaration | None:
    """Index a plan's default window when its declaration gives no window roles.

    A Planning row's status always rides along, so a plan that declares only `due` still lists its waiting
    items. Nothing here names a Records field: its declaration does.
    """
    if manifest.derived:
        return None
    if manifest.semantic_profile != "planning":
        return manifest.dated
    from .. import planning

    declared = manifest.dated or collections.DatedDeclaration()
    window = declared
    if declared.starts is None and declared.ends is None:
        window = planning.default_dated(manifest.schema) or declared
    return collections.DatedDeclaration(
        window.starts, window.ends, declared.due, planning.STATUS_FIELD, (), planning.TITLE_FIELD
    )


def family(manifest) -> str:
    return PLANNING if manifest.semantic_profile == "planning" else RECORDS


def _present(conn) -> bool:
    """Whether the store carries schema 24's tables; an older store skips index maintenance."""
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name='item_date_state'").fetchone() is not None


def _state(conn, collection_id: str):
    return conn.execute(
        "SELECT built_through,ready FROM item_date_state WHERE collection_id=?", (collection_id,)
    ).fetchone()


def _instant(value: Any, kind: str) -> str | None:
    """One stored value as the string the index compares: an ISO date, or a UTC instant of fixed width.

    A datetime with no offset reads as UTC. A value that does not parse stores nothing, so one odd row
    cannot stop a build.
    """
    if type(value) is not str:
        return None
    try:
        if kind == "date":
            return dt.date.fromisoformat(value).isoformat()
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC).isoformat(timespec="microseconds")


def day_number(instant: str) -> int:
    return dt.date.fromisoformat(instant[:10]).toordinal()


def _window_pivot(start: str, finish: str) -> int:
    """Split the smallest binary range containing both days, or use their single day."""
    first, last = sorted((day_number(start), day_number(finish)))
    if first == last:
        return first
    split = (first ^ last).bit_length() - 1
    return (last >> split) << split


def window_pivots(day: int) -> set[int]:
    """All pivots of windows that can contain this day."""
    return {day, *(((day >> bit) | 1) << bit for bit in range(dt.date.max.toordinal().bit_length()))}


def _entry(manifest, declaration, row_id: int, values: Mapping[str, Any]) -> tuple | None:
    """The row's ``item_dates`` values, or None when the row has no entry."""
    fields = manifest.schema.fields

    def role(name: str | None) -> tuple[str | None, str | None]:
        if name is None or name not in fields:
            return None, None
        kind = fields[name].type
        instant = _instant(values.get(name), kind)
        return (instant, kind) if instant is not None else (None, None)

    starts, starts_kind = role(declaration.starts)
    ends, ends_kind = role(declaration.ends)
    due, due_kind = role(declaration.due)
    # A start with no end is dated by its start alone: no finish, so it never reads as a window that ended.
    finishes, finishes_kind = ends, ends_kind
    state = values.get(declaration.state) if declaration.state is not None else None
    state = state if type(state) is str else None
    kind = family(manifest)
    if kind == RECORDS and starts is None and finishes is None and due is None:
        return None
    pivot = _window_pivot(starts, finishes) if kind == RECORDS and starts and finishes else None
    return (row_id, manifest.collection_id, kind, state, starts, starts_kind, finishes, finishes_kind, due, due_kind,
            pivot)


def _write(conn, entry: tuple) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO item_dates(row_id, collection_id, family, status, starts, starts_kind,"
        " finishes, finishes_kind, due, due_kind, window_pivot) VALUES(?,?,?,?,?,?,?,?,?,?,?)", entry)


def maintain(conn, manifest, row_id: int, values: Mapping[str, Any]) -> None:
    """Rewrite one row's entry inside the canonical item transaction."""
    maintain_many(conn, manifest, ((row_id, values),))


def maintain_many(conn, manifest, rows) -> None:
    """Rewrite the entry of every ``(row_id, values)`` pair.

    Each row's entry is deleted unconditionally, so deletes and value rewrites stay in step. A new entry is
    written only when the collection's state row is ready or already past the row: an unbackfilled row is
    the backfill's job, not this one's.
    """
    declaration = effective(manifest)
    if declaration is None or not _present(conn):
        return
    rows = [(row_id, values) for row_id, values in rows]
    state = _state(conn, manifest.collection_id)
    for row_id, values in rows:
        conn.execute("DELETE FROM item_dates WHERE row_id=?", (row_id,))
        if state is None or (not state[1] and state[0] < row_id):
            continue
        entry = _entry(manifest, declaration, row_id, values)
        if entry is not None:
            _write(conn, entry)


def forget(conn, row_id: int) -> None:
    """Drop a retracted row's entry, so no agenda list finds it."""
    if _present(conn):
        conn.execute("DELETE FROM item_dates WHERE row_id=?", (row_id,))


def _unchanged(current, old, new) -> bool:
    """Whether every entry stays as it is under the new declaration.

    The fields an entry holds are the three date roles and the state; `closed_states` and `label` are read
    when the agenda is served. A role that moves from nothing to a field the old schema lacked changes no
    entry, since no stored row holds a value for a field its schema did not have: a Planning write that adds
    the window fields relies on this to stay ready at once.
    """
    if old is None or new is None:
        return False
    if old.state != new.state:
        return False
    for name in ("starts", "ends", "due"):
        before, after = getattr(old, name), getattr(new, name)
        if before != after and not (before is None and after not in current.schema.fields):
            return False
    return True


def revise(conn, current, proposed) -> None:
    """Keep the collection's state row in step with a manifest change.

    ``current`` is None for a create, whose empty collection is ready at once. A removed declaration drops the
    rows. A changed one resets the collection to warming, unless the change only names fields that did not
    exist before.
    """
    if not _present(conn):
        return
    cid = proposed.collection_id
    old = None if current is None else effective(current)
    new = effective(proposed)
    if new is None:
        conn.execute("DELETE FROM item_date_state WHERE collection_id=?", (cid,))
        _clear_entries(conn, proposed)
        return
    if current is None:
        conn.execute(
            "INSERT OR REPLACE INTO item_date_state(collection_id, built_through, ready, cause)"
            " VALUES(?,0,1,?)", (cid, DECLARATION))
        return
    if _unchanged(current, old, new):
        if _state(conn, cid) is None:
            _warm(conn, cid, DECLARATION)
        return
    _clear_entries(conn, proposed)
    _warm(conn, cid, DECLARATION)


def _clear_entries(conn, manifest) -> None:
    # The family and collection identify a range on the date indexes, even for an undated collection.
    conn.execute("DELETE FROM item_dates WHERE family=? AND collection_id=?",
                 (family(manifest), manifest.collection_id))


def _warm(conn, collection_id: str, cause: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO item_date_state(collection_id, built_through, ready, cause) VALUES(?,0,0,?)",
        (collection_id, cause))


def backfill(conn, manifest, *, limit: int = 128) -> bool:
    """Advance one warming collection's index by up to ``limit`` rows past ``built_through``.

    Returns True when the batch ran past the last row and the collection is now ready.
    """
    if not _present(conn):
        return False
    declaration = effective(manifest)
    cid = manifest.collection_id
    if declaration is None:
        conn.execute("DELETE FROM item_date_state WHERE collection_id=?", (cid,))
        _clear_entries(conn, manifest)
        return False
    state = _state(conn, cid)
    if state is None:
        # A restored replica holds no state rows: an absent row warms and the backfill builds it.
        _warm(conn, cid, UPGRADE)
        state = (0, 0)
    if state[1]:
        return False
    rows = typed_storage.hydrate(conn, [
        {"row_id": row_id, "item_key": key, "values_json": raw, "encoding": encoding, "collection_id": cid}
        for row_id, key, raw, encoding in conn.execute(
            "SELECT row_id,item_key,values_json,encoding FROM items WHERE collection_id=? AND row_id>? "
            "ORDER BY row_id LIMIT ?", (cid, state[0], limit + 1)).fetchall()])
    batch, more = rows[:limit], len(rows) > limit
    for row in batch:
        conn.execute("DELETE FROM item_dates WHERE row_id=?", (row["row_id"],))
        entry = _entry(manifest, declaration, row["row_id"], json.loads(row["values_json"]))
        if entry is not None:
            _write(conn, entry)
    conn.execute(
        "UPDATE item_date_state SET built_through=?, ready=? WHERE collection_id=?",
        (batch[-1]["row_id"] if batch else state[0], 0 if more else 1, cid))
    return not more


def due(conn) -> tuple[str, ...]:
    """Collections whose date index is warming, for the serving backfill loop."""
    if not _present(conn):
        return ()
    return tuple(cid for (cid,) in conn.execute(
        "SELECT collection_id FROM item_date_state WHERE ready=0 ORDER BY collection_id").fetchall())


#: Whether a manifest needs the index, by its hash. A manifest's text never changes under its hash, so the agenda,
#: which asks on every recall, parses a collection that declares no dates once and not each time.
_NEEDS_INDEX: dict[str, bool] = {}
_NEEDS_INDEX_HELD = 4096


def unseeded(conn) -> list[str]:
    """The collections that need an index and hold no state row; a plain read, so an idle store takes no lease."""
    if not _present(conn):
        return []
    found = []
    for cid, digest in conn.execute(
            "SELECT m.collection_id, m.manifest_hash FROM collection_manifests m "
            "JOIN collections c ON c.collection_id=m.collection_id AND c.manifest_version=m.manifest_version "
            "WHERE NOT EXISTS(SELECT 1 FROM item_date_state s WHERE s.collection_id=m.collection_id) "
            "ORDER BY m.collection_id").fetchall():
        needs = _NEEDS_INDEX.get(digest)
        if needs is None:
            (text,) = conn.execute(
                "SELECT m.manifest_text FROM collection_manifests m JOIN collections c ON "
                "c.collection_id=m.collection_id AND c.manifest_version=m.manifest_version "
                "WHERE m.collection_id=?", (cid,)).fetchone()
            if len(_NEEDS_INDEX) >= _NEEDS_INDEX_HELD:
                _NEEDS_INDEX.clear()
            needs = _NEEDS_INDEX[digest] = _needs_index(text)
        if needs:
            found.append(cid)
    return found


def _needs_index(manifest_text: str) -> bool:
    """Whether a stored manifest is Planning, or a store-mode Records collection that declares `dated`.

    This reads the frontmatter alone, so finding the collections to seed parses no schema. A manifest whose
    declaration is invalid still gets a state row, and the backfill drops it.
    """
    from .. import vault

    data, _, _ = vault.parse_frontmatter(manifest_text, strict=True)
    if data.get("derived") is True:
        return False
    return data.get("semantic_profile") == "planning" or collections.DATED_KEY in data


def seed_missing(conn) -> None:
    """Seed a ``ready=0`` state row for every collection that needs an index and has none.

    A store assembled without the canonical create path, such as a restore, an import or an upgrade, gets
    its state rows here, so its collections always warm and build.
    """
    for cid in unseeded(conn):
        conn.execute(
            "INSERT OR IGNORE INTO item_date_state(collection_id, built_through, ready, cause) VALUES(?,0,0,?)",
            (cid, UPGRADE))
