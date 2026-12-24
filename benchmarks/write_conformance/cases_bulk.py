"""The saves of many rows in one call, which go through the write door.

Each row cites a letter that another writer left. Python keeps the custody of a source that it saved itself, and saves
the rows that cite one."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .cases import (
    _DELIVERIES,
    READ,
    SAVED,
    Case,
    Edit,
    Replies,
    Row,
    Step,
    _deliver,
    _letter,
    _read,
    _rows,
    _search,
)


def _written(*letters: Edit) -> Step:
    """A save of a row, while another writer leaves these letters."""
    return _deliver(f"post of {letters[0].page.rpartition('/')[2]}", "2026-04-01", len(letters), meanwhile=letters)


def _state() -> Step:
    return Step("inspect_memory", {"operation": "records.inspect", "arguments": {"collection": _DELIVERIES}}, READ)


def _row(item: str, quantity: Any, date: str = "2026-04-02", **more: Any) -> dict[str, Any]:
    """``letter`` is the step that read the page which this row alone cites."""
    return {"item": {"quantity": quantity, "item": item, "date": date}, **more}


def _bulk(
    letter: int | None, state: int, rows: Sequence[dict[str, Any]], expect: str = READ, *, meanwhile: Sequence[Edit | Row] = (),
    **more: Any,
) -> Step:
    """Save the rows from the page that the step ``letter`` read, on the collection as the step ``state`` saw it.

    The reply names no row unless it left one out, and the scorer proves a save by a name in its reply. So such a save is
    no claim, and the reads after it and the stores show what it did."""
    def arguments(replies: Replies) -> dict[str, Any]:
        cited = [{**row, **({"source": replies[row["source"]]["path"]} if "source" in row else {})} for row in rows]
        whole = {} if letter is None else {"source": replies[letter]["path"]}
        return {"operation": "records.bulk_upsert", "arguments": {
            "collection": _DELIVERIES, "why": "An invented post.", "rows": cited, **whole, **more,
            "expected_container_hash": replies[state]["lifecycle_guards"]["expected_container_hash"]}}

    return Step("manage_memory", arguments, expect, meanwhile=meanwhile)


#: Rows of this collection may lack a part of their natural key, and then each gets a random one.
_LOFT = "Rope loft"
_LOFT_TEXT = """---
type: collection
exomem_id: 00000000-0000-4000-8000-0000000000b9
title: Rope loft
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
view_mode: summary
storage: {strategy: sqlite, source: Items, format_version: 1}
item_schema:
  natural_key: [rope, hook]
  fields:
    rope: {type: string, required: true}
    metres: {type: integer}
    hook: {type: string}
---
"""


def _loft_made(replies: Replies) -> dict[str, Any]:
    """The collection comes beside the one that the third step looked at, whose folder says how the vault is laid out."""
    records = replies[2]["contract"]["path"].rsplit("/", 2)[0]
    return {"operation": "records.create", "arguments": {
        "manifest_path": f"{records}/{_LOFT}/_collection.md", "manifest_text": _LOFT_TEXT, "why": "An invented loft."}}


def _loft(rows: Sequence[dict[str, Any]], state: int, letter: int) -> Step:
    return Step("manage_memory", lambda replies: {"operation": "records.bulk_upsert", "arguments": {
        "collection": _LOFT, "why": "An invented count.", "rows": [{"item": row} for row in rows], "source": replies[letter]["path"],
        "expected_container_hash": replies[state]["lifecycle_guards"]["expected_container_hash"]}}, READ)


def _look() -> Step:
    return Step("inspect_memory", {"operation": "records.inspect", "arguments": {"collection": _LOFT}}, READ)


CASES: tuple[Case, ...] = (
    # More random keys than each save of the door gets, and then a save of one row on them.
    Case("change_records/bulk_random_keys", (
        _written(_letter("Loft letter", 0xB8)), _read("Loft letter"), _state(), Step("manage_memory", _loft_made, READ),
        _look(), _loft([{"rope": f"Rope {number % 7}", "metres": 50 - number} for number in range(40)], 4, 1),
        _look(), _loft([{"rope": "Zigzag", "hook": "b"}, {"metres": 3, "rope": "Arc"}], 6, 1),
        Step("add_record", {"collection": _LOFT, "why": "An invented count.", "item": {"rope": "Last", "metres": 1}}, SAVED),
        Step("query_records", {"collection": _LOFT, "limit": 50}, READ),
    )),
    Case("change_records/bulk", (
        _written(_letter("Rope letter", 0xB1)), _read("Rope letter"), _state(),
        _bulk(1, 2, [_row("rope", 4), _row("anchor", 1, body="It is rusty.\n"), _row("Ölzeug", 2.5)]), _rows(), _search("rope post"),
        _state(), _bulk(1, 6, [_row("block", 2)]), _deliver("tallow", "2026-04-03", 1), _rows(),
    )),
    # New, changed, unchanged and returned rows, and rows that the call leaves out, from two letters.
    Case("change_records/bulk_mixed", (
        _written(_letter("Tar letter", 0xB2), _letter("Oar letter", 0xB3)), _read("Tar letter"), _read("Oar letter"),
        _deliver("oar", "2026-04-04", 1, body="One is short.\n"), _deliver("sail", "2026-04-04", 2), _deliver("mast", "2026-04-04", 3),
        Step("manage_memory", lambda replies: {"operation": "records.retract", "arguments": {
            "collection": _DELIVERIES, "why": "An invented second look.", "item_id": replies[5]["id"]}}, SAVED),
        _state(), _bulk(1, 7, [
            _row("oar", 5, "2026-04-04"), _row("sail", 2, "2026-04-04", source=2), _row("mast", 4, "2026-04-04"), _row("oar", 6, "2026-04-04"),
            _row("keel", 1, "2026-04-04", source=2)], on_reject="skip"),
        _rows(), _state(), _bulk(2, 10, [_row("sail", 3, "2026-04-04"), _row("rudder", 1, "2026-04-04")], effective_at="2026-03-09"),
        _rows(),
    )),
    Case("change_records/bulk_early", (
        _written(_letter("Bell letter", 0xB4)), _read("Bell letter"), _deliver("bell", "2026-04-06", 1, effective_at="2026-03-06"), _state(),
        _bulk(1, 3, [_row("bell", 2, "2026-04-06", effective_at="2026-03-05"), _row("gong", 1, "2026-04-06")], on_reject="skip"), _rows(),
    )),
    # Python answers for a call that stores nothing.
    Case("change_records/bulk_nothing", (
        _written(_letter("Lamp letter", 0xB5)), _read("Lamp letter"), _state(),
        _bulk(None, 2, [_row("lamp", 1), _row("wick", 1, source=1)]), _rows(),
        _bulk(1, 2, [_row("lamp", 1)]), _state(), _bulk(1, 6, [_row("lamp", 1)]),
        _bulk(1, 2, [_row("lamp", 2)], expect="STALE_RECORD"), _rows(),
    )),
    Case("change_records/bulk_meanwhile", (
        _written(_letter("Net letter", 0xB6)), _read("Net letter"), _state(),
        _bulk(1, 2, [_row("net", 1), _row("cork", 1)], expect="STALE_RECORD",
              meanwhile=(Row(_DELIVERIES, {"item": "lead", "date": "2026-04-07", "quantity": 1}),)), _rows(),
    )),
    Case("change_records/bulk_meanwhile_letter", (
        _written(_letter("Pitch letter", 0xB7)), _read("Pitch letter"), _state(),
        _bulk(1, 2, [_row("pitch", 1), _row("oakum", 1)],
              meanwhile=(Edit("Sources/Ice letters/Pitch letter", "a foot thick", "two feet thick"),)),
        _rows(), _read("Pitch letter"),
    )),
)
