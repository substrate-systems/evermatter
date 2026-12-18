"""When each row of one store collection last changed, read in one statement per page of rows.

One job: map a page of current rows to their key, their version guard and the commit time of their last record
write (`items.updated_txn`). A row that the legacy import carried in and that no write changed since points at the
import's checkpoint transaction; that time bounds the row's last change from above and is not the row's own time,
so it is marked `AT_OR_BEFORE`. Who may see an age is the caller's decision, not this module's.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from . import tokens

#: The `changed_basis` of a row whose `changed` is the legacy import's checkpoint, an upper bound.
AT_OR_BEFORE = "at_or_before"

# The legacy checkpoint is the import's own transaction: `legacy_originals.checkpoint` reads it by the same test.
_SELECT = (
    "SELECT i.row_id,i.item_key,i.row_version,i.payload_hash,t.committed_at,"
    "t.operation='legacy_import' AND t.legacy_event_json IS NULL "
    "FROM items i JOIN txns t ON t.txn_id=i.updated_txn WHERE i.collection_id=? AND ")


@dataclass(frozen=True, slots=True)
class Age:
    """One row's key, its whole-row version guard, its last change and that change's basis (None when exact)."""

    item_key: str
    version: str
    changed: str
    basis: str | None


def by_row_id(conn, collection_id: str, row_ids: Iterable[int]) -> dict[int, Age]:
    """The ages of the current rows named by stored row id (the primary key)."""
    return {row_id: age for row_id, age in _read(conn, collection_id, "i.row_id", list(row_ids))}


def by_key(conn, collection_id: str, keys: Iterable[str]) -> dict[str, Age]:
    """The ages of the current rows named by item key (the collection's unique key index)."""
    return {age.item_key: age for _, age in _read(conn, collection_id, "i.item_key", list(keys))}


def _read(conn, collection_id: str, column: str, values: list) -> list[tuple[int, Age]]:
    if not values:
        return []
    rows = conn.execute(_SELECT + f"{column} IN (SELECT value FROM json_each(?))",  # noqa: S608 - a fixed column name
                        (collection_id, json.dumps(values))).fetchall()
    return [(row_id, Age(key, tokens.item_version(collection_id, key, version, payload_hash), str(committed),
                         AT_OR_BEFORE if legacy else None))
            for row_id, key, version, payload_hash, committed, legacy in rows]


def mark_reply(vault_root, writer, manifest, reply):
    """A flat store query ``reply`` with each row's age (`record_currency.mark`), read in one statement.

    A caller whose field plan withholds a field gets no age, since a write to that field would move it; the reply
    says so instead. A row whose link egress may hold back from the caller says so in its own `changed` (`held_links`).
    """
    from .. import record_currency

    rows = reply.get("rows") if isinstance(reply, dict) else None
    if not isinstance(rows, list) or not rows:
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
    """The ages of a version-1 row page of ``collection_id`` read through ``session``.

    A store row gets its last change and notes; a Planning row gets neither, as in the flat Planning query. For a derived file's rows the reply says once that ages are unknown.
    A caller whose field plan withholds a field gets no age, and the reply says so, since a write to that field would
    move it. A row whose link egress may hold back from the caller says so in its own `changed` (`held_links`).
    """
    from .. import record_currency

    if not session.holds_records(collection_id):
        return PageAges(0, lambda rows, ids: {})
    fields = session.full_fields(collection_id)
    if fields is None:
        return PageAges(0, lambda rows, ids: {"row_ages": record_currency.WHOLE_ROWS_ONLY} if rows else {})
    if items != _STORE_ITEMS:
        return PageAges(0, lambda rows, ids: {"row_ages": record_currency.UNKNOWN} if rows else {})

    links = held_links(session.vault_root, fields)

    def aged(rows, ids):
        found = by_row_id(session.connection, collection_id, ids)
        record_currency.mark(rows, [found.get(row_id) for row_id in ids], fields,
                             record_currency.owner_day(session.vault_root), links)
        return {}

    return PageAges(_added_bytes(record_currency.widest(fields)), aged)


# The relation a store-backed query reads; a derived file collection reads its own.
_STORE_ITEMS = "main.items"


def _added_bytes(addition: dict) -> int:
    # The members' bytes inside an existing JSON object, with the comma before each.
    return len(json.dumps(addition, ensure_ascii=False, separators=(",", ":")).encode()) - 2 + len(addition)
