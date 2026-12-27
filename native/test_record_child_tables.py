"""The engine saves a row of a collection whose manifest declares child tables as Python does.

A child table is a field with a list of objects. The manifest says how its rows are shown and what a query may name in
them. It captures and compares as `test_record_saves` does.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_child_tables.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from typing import Any

import pytest
import test_record_saves as saves
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import collection
from test_read_page_parity import save, vault_root  # noqa: F401
from test_record_links import OTHER, PAGE, PIER, QUAY, ROW, STORED, manifest
from test_record_saves import (  # noqa: F401
    RECORDS,
    Case,
    add,
    change,
    compared,
    edit,
    pages,
)

pytestmark = pytest.mark.timeout(900)

_LISTED = "{type: array, items: {type: object}}"
_CHECKED = "{type: array, items: {type: object, properties: {name: {type: string}, depth: {type: number}}}}"
#: A table whose rows have a link, one of each other type, and one whose columns are named alone.
_SOUNDINGS = """    - field: soundings
      label: Soundings
      columns:
        - {field: name, label: Name, type: string}
        - {field: depth, label: Depth, type: number}
        - {field: casts, label: Casts, type: integer}
        - {field: sure, label: Sure, type: boolean}
        - {field: source, label: Source, type: link, link_kind: note}
"""
_CREW = """    - field: crew
      label: Crew
      columns:
        - {field: name, type: string}
        - {field: since, type: date}
"""
_SHOWN = "record_presentation:\n  version: 1\n  summary:\n    - {field: vessel, label: Vessel}\n    - day\n  tables:\n"
_VIEWS = """views:
  Depths:
    query: {expand_child: soundings, columns: [name, depth]}
  Vessels:
    query: {columns: [vessel, day]}
"""
_TOTALS = """rollups:
  by_day:
    bucket: day
    timestamp: day
    values:
      weight: [count, sum, min, max, latest]
"""
_FIELDS = """    vessel: {type: string, required: true}
    day: {type: date}
    weight: {type: number}
    home: {type: link}
    note: {type: string}
"""
ONE, TWO, VIEWED, COUNTED = "Survey trips", "Crewed trips", "Viewed trips", "Counted trips"
REGISTERS = {
    ONE: manifest("b1", ONE, f"{_FIELDS}    soundings: {_LISTED}\n", more=_SHOWN + _SOUNDINGS),
    TWO: manifest("b2", TWO, f"{_FIELDS}    soundings: {_CHECKED}\n    crew: {_LISTED}\n", more=_SHOWN + _SOUNDINGS + _CREW),
    VIEWED: manifest("b3", VIEWED, f"{_FIELDS}    soundings: {_LISTED}\n", more=_SHOWN + _SOUNDINGS + _VIEWS),
    COUNTED: manifest("b4", COUNTED, f"{_FIELDS}    soundings: {_LISTED}\n", more=_SHOWN + _SOUNDINGS + _TOTALS),
}

EAST = {"name": "east", "depth": 4.5, "casts": 3, "sure": True, "source": "[[Quay]]"}
#: Its cells are not in the order of the alphabet, nor in the order of the columns.
WEST = {"source": QUAY, "depth": 7, "name": "west \"b\"", "sure": False}
#: What the manifest has no column for, and a cell of another type than its column.
ODD = {"name": 5, "Name": "Étude", "remark": {"zone": "x", "at": [1, None]}, "depth": None}


def trip(name: str, vessel: str, title: str = ONE, reason: str | None = None, /, *, at: str | None = None, **item: Any) -> Case:
    dated = {} if at is None else {"effective_at": at}
    return add(name, reason, collection=title, item={"vessel": vessel, **item}, **dated)


def amend(name: str, vessel: str, title: str = ONE, reason: str | None = None, /, *, corrects: str | None = None,
          at: str | None = None, **changes: Any) -> Case:
    dated = {} if at is None else {"effective_at": at}
    return edit(name, vessel, reason, collection=title, corrects=corrects, changes=changes, **dated)


CASES = [
    trip("no_rows_inside", "Heron", day="2026-03-02"),
    trip("one_row_inside", "Tern", soundings=[EAST]),
    trip("many_rows_inside", "Skua", soundings=[EAST, WEST, EAST, {}], day="2026-03-02", weight=1.5),
    trip("an_empty_list", "Knot", soundings=[]),
    trip("a_null_for_the_list", "Brent", soundings=None),
    trip("a_long_list", "Avocet", soundings=[{**WEST, "name": f"cast {number}", "casts": number} for number in range(80)]),
    # A link in a table is the text that it is. A link in a field beside it names its page.
    trip("links_in_and_beside", "Gannet", home="[[Quay]]", soundings=[
        {"source": "[[Quay]]"}, {"source": f"{STORED}memory/{PAGE}"}, {"source": "[[Lost quay]]"},
        {"source": f"evermatter://record/{OTHER}/{ROW}"}, {"source": "Twin"}]),
    trip("a_text_for_a_row", "Fulmar", ONE, "args_unported", soundings=["east"]),
    trip("a_text_for_the_list", "Fulmar", ONE, "args_unported", soundings="east"),
    amend("a_first_row_inside", "Heron", soundings=[WEST]),
    amend("another_row_inside", "Heron", soundings=[WEST, EAST]),
    amend("only_the_order_of_the_rows", "Heron", soundings=[EAST, WEST]),
    amend("only_a_link_inside", "Tern", soundings=[{**EAST, "source": PIER}]),
    amend("beside_the_list", "Skua", weight=2, note="Seen."),
    amend("no_list_left", "Skua", soundings=None),
    amend("a_list_of_the_past", "Heron", soundings=[], at="2026-01-20"),
    amend("a_corrected_list", "Heron", corrects="another_row_inside", soundings=[WEST, WEST]),
    change("taken_back", "retract", collection=ONE, row="Gannet"),
    trip("back_with_other_rows", "Gannet", soundings=[EAST]),
    # From here on Python answers no query of this collection, so no case after it looks a row up there.
    trip("other_cells_than_columns", "Eider", soundings=[ODD, WEST]),
    # Two tables.
    trip("both_lists", "Heron", TWO, soundings=[{"name": "east", "depth": 4.5}], crew=[{"name": "Ines", "since": "2024-02-29"}, {}]),
    trip("the_second_list_alone", "Tern", TWO, crew=[{"name": "Ada"}], home=QUAY),
    trip("a_cell_that_the_schema_refuses", "Skua", TWO, "args_unported", soundings=[{"depth": "deep"}]),
    amend("one_of_two_lists", "Heron", TWO, crew=[{"name": "Ines"}]),
    amend("each_of_two_lists", "Heron", TWO, soundings=[], crew=[]),
    change("one_of_two_taken_back", "retract", collection=TWO, row="Tern"),
    trip("a_column_of_dates_without_one", "Knot", TWO, crew=[{"since": "soon"}]),  # the last one here, as above
    # A page shows the rows of the table.
    trip("a_row_that_a_page_shows", "Heron", VIEWED, soundings=[EAST, WEST], day="2026-03-02"),
    amend("a_row_that_a_page_shows_changes", "Heron", VIEWED, soundings=[WEST]),
    amend("beside_what_the_page_shows", "Heron", VIEWED, note="Seen."),
    change("a_row_leaves_the_page", "retract", collection=VIEWED, row="Heron"),
    # Totals beside a table.
    trip("a_total_beside_a_list", "Heron", COUNTED, soundings=[EAST], day="2026-03-02", weight=0.1),
    trip("a_second_in_the_total", "Tern", COUNTED, soundings=[WEST], day="2026-03-02", weight=0.2),
    amend("a_total_and_a_list", "Heron", COUNTED, soundings=[EAST, WEST], weight=0.3),
    amend("a_list_beside_a_total", "Heron", COUNTED, soundings=[]),
    change("out_of_the_total", "retract", collection=COUNTED, row="Tern"),
]


@pytest.fixture
def served(vault_root, tmp_path, monkeypatch):  # noqa: F811
    async def prepare(server: Client) -> None:
        for title, text in REGISTERS.items():
            await collection(server, f"{RECORDS}/{title}/_collection.md", text, [])
        for name, title, page in (("Quay", "Quay", PAGE), ("Pier", "Pier", OTHER)):
            text = f"---\ntype: insight\nexomem_id: {page}\ntitle: {title}\n---\n# {title}\n\n## Berths\n\nNine.\n"
            await asyncio.to_thread(save, vault_root, f"Knowledge Base/Notes/Insights/{name}.md", text)

    return saves.captured(vault_root, tmp_path / "saves", monkeypatch, CASES, prepare)


def test_a_save_beside_child_tables_stores_what_python_stores(served, binary):  # noqa: F811
    """Catches a row of a table that loses a cell or the order of its cells, a link in one that the engine resolves or
    indexes, a page or a total that Python moves otherwise, and a save that goes back because the manifest has a table."""
    asked = [binary, "--exact", saves.DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(served)})  # noqa: S603
    calls = {case.name: json.loads((served / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    found = {case.name: compared(calls[case.name], case, served) for case in CASES}
    assert not any(found.values()), "\n\n".join(f"{name}\n{text}" for name, text in found.items() if text)

    # The comparison said something of each: a page for the view on the table, a total, and the manifest's own tables.
    with closing(sqlite3.connect(served / "a_row_that_a_page_shows.sqlite")) as conn:
        shown = [path for (path,) in conn.execute("SELECT path FROM projection_state")]
        kept = [text for (text,) in conn.execute("SELECT manifest_text FROM collection_manifests")]
    assert any("depths" in path.casefold() for path in shown), shown
    assert sum(_SOUNDINGS in text for text in kept) == len(REGISTERS)
    with closing(sqlite3.connect(served / "a_total_and_a_list.sqlite")) as conn:
        assert conn.execute("SELECT count(*) FROM rollup_definitions WHERE state='ready'").fetchone() == (1,)
