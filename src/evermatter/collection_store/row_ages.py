"""When each store row of one reply last changed, read in one statement per page of rows.

One job: map a page of current rows to their key, their version guard and the commit time of their last record
write (`items.updated_txn`), and put that time on the rows that a reply shows. A row that the legacy import carried
in and that no write changed since points at the import's checkpoint transaction; that time bounds the row's last
change from above and is not the row's own time, so it is marked `AT_OR_BEFORE`. `by_row_id` and `by_key` answer for
any row; `mark_rows` and `mark_reply` hold back the ages that the caller may not see.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

from .. import page_ids
from . import tokens

#: The `changed_basis` of a row whose `changed` is the legacy import's checkpoint, an upper bound.
AT_OR_BEFORE = "at_or_before"

# The legacy checkpoint is the import's own transaction: `legacy_originals.checkpoint` reads it by the same test.
_SELECT = (
    "SELECT i.row_id,i.collection_id,i.item_key,i.row_version,i.payload_hash,t.committed_at,"
    "t.operation='legacy_import' AND t.legacy_event_json IS NULL "
    "FROM items i JOIN txns t ON t.txn_id=i.updated_txn WHERE ")


@dataclass(frozen=True, slots=True)
class Age:
    """One row's key, its whole-row version guard, its last change and that change's basis (None when exact)."""

    item_key: str
    version: str
    changed: str
    basis: str | None


def by_row_id(conn, row_ids: Iterable[int]) -> dict[int, Age]:
    """The ages of the current rows named by stored row id, the primary key that every collection's rows share."""
    return dict(_read(conn, "i.row_id IN (SELECT value FROM json_each(?))", (), row_ids))


def by_key(conn, collection_id: str, keys: Iterable[str]) -> dict[str, Age]:
    """The ages of the current rows named by item key (the collection's unique key index)."""
    return {age.item_key: age for _, age in _read(
        conn, "i.collection_id=? AND i.item_key IN (SELECT value FROM json_each(?))", (collection_id,), keys)}


def _read(conn, where: str, bound: tuple, names: Iterable) -> list[tuple[int, Age]]:
    names = list(names)
    if not names:
        return []
    rows = conn.execute(_SELECT + where, (*bound, json.dumps(names))).fetchall()
    return [(row_id, Age(key, tokens.item_version(collection_id, key, version, payload_hash), str(committed),
                         AT_OR_BEFORE if legacy else None))
            for row_id, collection_id, key, version, payload_hash, committed, legacy in rows]


def edit_ids(session, collection_id: str, ages: Mapping[int, Age]) -> dict[int, str]:
    """The id that `edit_record` accepts from this caller for each row of ``ages``, by stored row id.

    It is the id that the flat query shows the caller (`collection_refs.row_id`). The owner's names the stored
    version, which the age statement already read; any other reader's names the version of the values released to it.
    """
    released = session.released_versions(collection_id, ages)
    return {row_id: page_ids.part_id(age.item_key, version) for row_id, age in ages.items()
            if (version := age.version if released is None else released.get(row_id))}


class Shown(NamedTuple):
    """The rows of one collection that a reply shows, for `mark_rows`."""

    #: The collection's declared fields, or None for a caller whose field plan withholds one.
    fields: Mapping[str, Any] | None
    row_ids: Sequence[int]
    rows: Sequence[dict]
    #: Each row's shown fields where the reply nests them in their own object (`record_currency.mark`).
    values: Sequence[Mapping[str, Any]] | None = None


def mark_rows(session, shown: Sequence[Shown]) -> tuple[dict[str, str], dict[int, Age]]:
    """Put on each store row of ``shown`` its age (`record_currency.mark`), with one statement for all collections.

    A caller whose field plan withholds a field gets no age, since a write to that field would move it. A row whose
    link egress may hold back from the caller says so in its own `changed` (`held_links`). Returns what the reply
    says once, and the age of each row that shows it.
    """
    from .. import record_currency

    whole = [part for part in shown if part.fields is not None]
    said = {"row_ages": record_currency.WHOLE_ROWS_ONLY} if any(
        part.fields is None and part.rows for part in shown) else {}
    ages = by_row_id(session.connection, [row_id for part in whole for row_id in part.row_ids])
    if not ages:
        return said, {}
    told, day = {}, record_currency.owner_day(session.vault_root)
    for part in whole:
        found = [ages.get(row_id) for row_id in part.row_ids]
        reached = record_currency.mark(part.rows, found, part.fields, day,
                                       held_links(session.vault_root, part.fields), values=part.values)
        told.update((row_id, age) for row_id, age, seen in zip(part.row_ids, found, reached, strict=True) if seen)
    return said, told


def mark_reply(vault_root, writer, manifest, reply):
    """A flat store query ``reply`` with each row's age (`record_currency.mark`), read in one statement.

    A caller whose field plan withholds a field gets no age, since a write to that field would move it; the reply
    says so instead. A row whose link egress may hold back from the caller says so in its own `changed` (`held_links`).
    """
    from .. import record_currency

    rows = record_currency.returned_rows(reply)
    if not rows:
        return reply
    operation = writer._operation
    if operation is not None and not operation.holds_every_field(operation.field_manifest(manifest.collection_id)):
        return {**reply, "row_ages": record_currency.WHOLE_ROWS_ONLY}
    keys = [row.get("record_id") if isinstance(row, dict) else None for row in rows]
    ages = by_key(writer.connection, manifest.collection_id, [key for key in keys if isinstance(key, str)])
    fields = manifest.schema.fields
    record_currency.mark(rows, [ages.get(key) if isinstance(key, str) else None for key in keys],
                         fields, record_currency.owner_day(vault_root), held_links(vault_root, fields))
    return reply


def held_links(vault_root, fields) -> dict[str, bool] | None:
    """For a caller from whom egress can hold back a link, the fields of ``fields`` that can hold one, each with
    whether a served row shows all of it: a top-level link does, an array or object of links may not. None when the
    collection holds no link or nothing can be held back from the caller (`record_currency.mark`)."""
    from ..governance import egress
    from ..governance.principal import effective_principal
    from ..record_governance import _LinkProjector

    links = {name: spec.type == "link" for name, spec in fields.items() if _LinkProjector.carries_links(spec)}
    # The projector holds a link back from exactly the callers that this asks about (`LinkText.allowed`).
    if not links or not egress.caller_restricted(vault_root, principal=effective_principal()):
        return None
    return links


@dataclass(frozen=True, slots=True)
class PageAges:
    """How a version-1 row page gets its ages: the bytes to hold back per row, and the marking itself."""

    reserve_bytes: int
    mark: Any  # (rows, row_ids) -> the reply's own additions


def for_page(session, collection_id: str, items: str) -> PageAges:
    """The ages and the row ids of a version-1 row page of ``collection_id`` read through ``session``.

    A store row gets its last change, its notes and its id; a Planning row gets none of them, as it did before. For a
    derived file's rows, which no edit reaches, the reply says once that ages are unknown.
    """
    from .. import collection_refs, record_currency

    if not session.holds_records(collection_id):
        return PageAges(0, lambda rows, ids: {})
    fields = session.full_fields(collection_id)
    if fields is not None and items != _STORE_ITEMS:
        return PageAges(0, lambda rows, ids: {"row_ages": record_currency.UNKNOWN} if rows else {})

    def aged(rows, ids):
        said, told = mark_rows(session, [Shown(fields, ids, rows)])
        # A row id moves with every write to its row, as the age does, so it goes only to the rows that show one:
        # an id beside a withheld age would tell the caller of the write that the age keeps from it.
        named = edit_ids(session, collection_id, told)
        for row, row_id in zip(rows, ids, strict=True):
            if row_id in named:
                collection_refs.place_row_id(row, named[row_id], declared=fields)
        return said

    return PageAges(reserve_bytes(fields, row_id=True), aged)


def reserve_bytes(fields: Mapping[str, Any] | None, *, row_id: bool = False) -> int:
    """The most bytes that an age, with a row id where the reply adds one, puts on one row (`Shown.fields`)."""
    from .. import record_currency

    if fields is None:
        return 0
    added = record_currency.widest(fields)
    if row_id:
        added[page_ids.ROW_ID_SLOTS[-1]] = page_ids.part_id("", "")
    # The members' bytes inside an existing JSON object, with the comma before each.
    return len(json.dumps(added, ensure_ascii=False, separators=(",", ":")).encode()) - 2 + len(added)


# The relation a store-backed query reads; a derived file collection reads its own.
_STORE_ITEMS = "main.items"
