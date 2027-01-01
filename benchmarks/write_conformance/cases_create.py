"""The cases of a row that makes its own collection. `cases` adds them to its own."""

from __future__ import annotations

from typing import Any

from .cases import _ALONE, _DELIVERIES, _REFUSED, READ, SAVED, Case, Row, Step, _page


def _first(title: str, key: list[str], item: dict[str, Any], *, expect: str = SAVED, meanwhile: Any = (),
           **more: Any) -> Step:
    return Step("add_record", {"collection": title, "new_collection": {"natural_key": key}, "item": item, "why": _ALONE,
                               **more}, expect, meanwhile=meanwhile)


def _rows(title: str) -> Step:
    return Step("query_records", {"collection": title}, READ)


CASES: tuple[Case, ...] = (
    # The names are in no alphabetical order, since the manifest keeps the order of the row.
    Case("add_record/new_collection_order", (
        _first("Buoy lamps", ["buoy", "date"], {"lit": True, "buoy": "north", "date": "2026-03-06"}), _rows("Buoy lamps"),
        _first("buoy LAMPS", ["buoy", "date"], {"lit": False, "buoy": "south", "date": "2026-03-06"}), _rows("Buoy lamps"),
        Step("add_record", {"collection": "Buoy lamps", "item": {"date": "2026-03-07", "buoy": "west"}, "why": _ALONE}, SAVED),
        _rows("Buoy lamps"),
    )),
    Case("add_record/new_collection_types", (
        _first("Étude: 港口 log", ["name"], {
            "tons": 12.5, "name": "Ölzeug", "crew": 3, "built": "1998-05-04", "afloat": False, "note": "Two lines\nand a \"quote\"",
        }, body="Seen from the pier.\n", effective_at="2026-01-02"),
        _rows("Étude: 港口 log"),
    )),
    # Python lets a vault get ten collections a day from rows. The fixture makes two, and one is left for `cases_fields`,
    # which also goes on with the second one of these.
    Case("add_record/new_collection_twice", (
        _first("2026", ["day"], {"tons": 1, "day": "2026-03-06"}),
        _first("Tool loans", ["tool"], {"tool": "maul", "keeper": "Ines"}), _rows("2026"), _rows("Tool loans"),
    )),
    Case("add_record/new_collection_meanwhile_row", (
        _first("Sail lofts", ["loft"], {"sails": 2, "loft": "east"}, meanwhile=(
            Row(_DELIVERIES, {"item": "canvas", "date": "2026-03-16", "quantity": 1}),)),
        _rows("Sail lofts"), _rows(_DELIVERIES),
    )),
    Case("add_record/new_collection_same_folder", (  # of the collection above
        _first("Sail lofts?", ["loft"], {"loft": "west"}, expect="COLLECTION_STORE_MARKER_CONFLICT"), _rows("Sail lofts"),
    ), python=_REFUSED),
    # Python keeps these names for itself, so a collection that had one would take no row that names it.
    Case("add_record/new_collection_reserved_names", (
        _first("Pier types", ["buoy"], {"buoy": "north", "type": "wooden"}, expect="RESERVED_RECORD_FIELD"),
        _first("Pier versions", ["buoy"], {"buoy": "north", "schema_version": 3}, expect="RESERVED_RECORD_FIELD"),
    ), python=_REFUSED),
    Case("add_record/new_collection_meanwhile_page", (
        _first("Anchor yards", ["yard"], {"yard": "east"}, meanwhile=(_page("Anchor yard notes", 0xED),)), _rows("Anchor yards"),
    )),
)
