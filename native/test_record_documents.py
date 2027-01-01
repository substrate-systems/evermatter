"""The engine saves a row that is kept as one document (`json-v1`) as Python does, with the keys of its index.

An older release made such a collection. The store goes on with it until Python converts it, and after that it still keeps
the older versions of a row as documents. `test_record_saves.py` captures and compares, and it saves its own cases into
such collections too.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_documents.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import record_index_vectors
import test_record_saves as saves
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import collection
from test_read_page_parity import save, vault_root  # noqa: F401
from test_record_links import PAGE, STORED, manifest
from test_record_saves import (  # noqa: F401
    RECORDS,
    Case,
    add,
    change,
    compared,
    edit,
    pages,
)
from write_conformance import between

from evermatter.collection_store import connection, typed_storage

pytestmark = pytest.mark.timeout(900)

_KINDS = """    vessel: {type: string, required: true}
    built: {type: date}
    moored: {type: datetime}
    tons: {type: number}
    crew: {type: integer}
    afloat: {type: boolean}
    rig: {type: enum, enum: [sloop, "2", 2, 2.5, true]}
    home: {type: link}
    gear: {type: object}
    marks: {type: array, items: {type: string}}
    note: {type: string}
"""
#: Every type that an index may name, some in two of them, in another order than the fields have.
_INDEXES = """indexes:
  by_size:
    keys: [{field: tons, direction: desc}, {field: crew}]
  by_when:
    keys: [{field: moored}, {field: built}, {field: tons}]
  by_state:
    keys: [{field: rig}, {field: afloat}]
  by_home:
    keys: [{field: home}, {field: note}]
"""
_TOTALS = """rollups:
  by_day:
    bucket: day
    timestamp: day
    values:
      weight: [count, sum, min, max, latest]
"""
_COUNTED = "    vessel: {type: string, required: true}\n    day: {type: date}\n    weight: {type: number}\n    gear: {type: object}\n"
ROPES, LOADS, SLIPS = "Rope lofts", "Loading days", "Slip ways"
SLIPS_ID = "00000000-0000-4000-8000-0000000000d3"
REGISTERS = {
    ROPES: manifest("d1", ROPES, _KINDS, more=_INDEXES),
    LOADS: manifest("d2", LOADS, _COUNTED, more=_TOTALS),
    #: Python converts this one between two cases.
    SLIPS: manifest("d3", SLIPS, _KINDS, more=_INDEXES),
}


def new(name: str, vessel: str, title: str = ROPES, reason: str | None = None, /, *, at: str | None = None, options: Any = None,
        **item: Any) -> Case:
    more = {"effective_at": at, "options": options}
    return add(name, reason, collection=title, item={"vessel": vessel, **item}, **{key: value for key, value in more.items() if value})


def amend(name: str, vessel: str, title: str = ROPES, reason: str | None = None, /, *, corrects: str | None = None,
          at: str | None = None, options: Any = None, **changes: Any) -> Case:
    more = {"effective_at": at, "options": options}
    return edit(name, vessel, reason, collection=title, corrects=corrects, changes=changes,
                **{key: value for key, value in more.items() if value})


FULL = {"built": "1998-05-04", "moored": "2026-01-02T03:04:05Z", "tons": 12.5, "crew": 3, "afloat": True, "rig": "sloop",
        "home": f"{STORED}memory/{PAGE}", "note": "Two lines\nand a \"quote\"", "marks": ["b", "a"]}
#: A cell keeps the parts of such an object apart. The document keeps it as one text.
GEAR = {"zone": {"at": [1, None, {"y": -0.0, "x": 1.0}], "Zone": 0.0001}, "Ropes": {}, "anchors": [], "étai": "é"}

CASES = [
    new("every_kind", "Heron", **FULL, gear=GEAR),
    new("the_key_alone", "Tern"),
    new("null_for_each", "Knot", **dict.fromkeys([*FULL, "gear"])),
    new("other_spellings", "Skua", built="20260102", moored="2026-01-02 03:04:05,120+02:00", tons=-0.0, crew=-9007199254740993,
        afloat=False, rig=2.5, home="[[Lost quay]]", note="\U00010348 e\u0301", gear={"b": 1, "a": {"d": 2, "c": 3}}),
    new("a_whole_number_for_a_number", "Brent", tons=2, rig=2, moored="2026-01-02T03:04:05.5-00:00", note=""),
    new("the_text_of_a_number", "Eider", tons=2.0, rig="2", crew=0),
    new("a_truth_among_the_choices", "Avocet", rig=True, tons=1e14),
    # Python alone writes a number that YAML writes with an exponent.
    new("a_small_number", "Dunlin", ROPES, "args_unported", gear={"a": 1e-7}),
    # A field takes these, and an index has no key for them.
    new("a_time_without_seconds", "Fulmar", ROPES, "index_value", moored="2026-01-02T03:04Z"),
    new("a_time_without_an_offset", "Fulmar", ROPES, "index_value", moored="2026-01-02T03:04:05"),
    amend("a_time_that_loses_its_offset", "Heron", ROPES, "index_value", moored="2026-01-02T03:04:05"),
    amend("each_key", "Heron", built="1998-05-05", moored="2026-01-03T03:04:05Z", tons=-12.5, crew=4, afloat=False, rig="2",
          home="[[Lost quay]]", note="One line"),
    amend("beside_each_key", "Heron", gear={**GEAR, "anchors": [2]}, marks=[]),
    amend("only_the_sign_of_zero", "Skua", tons=0.0),
    amend("only_another_spelling", "Skua", moored="2026-01-02T01:04:05.12Z", built="2026-01-02"),
    amend("no_value_left", "Brent", tons=None, moored=None, rig=None),
    amend("another_name", "Brent", vessel="Brent II"),
    amend("a_later_day", "Tern", at="2026-02-01", crew=5, tons=1.5),
    amend("a_day_before_it", "Tern", at="2026-01-10", crew=4),
    amend("a_corrected_value", "Tern", corrects="a_later_day", crew=6),
    amend("a_corrected_time", "Tern", corrects="a_day_before_it", at="2026-01-12"),
    change("taken_back", "retract", collection=ROPES, row="Tern"),
    new("back_again", "Tern", crew=7, gear={"a": 1.0}),
    change("taken_back_again", "retract", collection=ROPES, row="Tern"),
    # `test_record_fields.py` adds fields to documents too. A manifest that names an index or a total is Python's to revise.
    new("a_new_field", "Fulmar", ROPES, "collection_shape", sails=2, options={"new_fields": ["sails"]}),
    amend("a_new_field_beside_a_change", "Heron", ROPES, "collection_shape", crew=5, draught="deep", options={"new_fields": ["draught"]}),

    new("a_total", "Heron", LOADS, day="2026-03-02", weight=0.1, gear=GEAR),
    new("a_second_in_the_total", "Tern", LOADS, day="2026-03-02", weight=0.2),
    amend("another_part_of_the_total", "Heron", LOADS, weight=0.3),
    amend("in_another_total", "Heron", LOADS, day="2026-03-03"),
    amend("beside_the_total", "Heron", LOADS, gear={}),
    change("out_of_the_total", "retract", collection=LOADS, row="Tern"),
    new("in_the_total_again", "Tern", LOADS, day="2026-03-02", weight=5),

    new("a_document", "Heron", SLIPS, at="2026-01-02", **FULL, gear=GEAR),
    amend("its_second_version", "Heron", SLIPS, at="2026-02-01", crew=5, tons=1.5),
    new("another_document", "Tern", SLIPS, crew=1, gear=GEAR),
    change("taken_back_as_a_document", "retract", collection=SLIPS, row="Tern"),
    new("a_third_document", "Skua", SLIPS, tons=-0.0, moored="2026-01-02T03:04:05.120+02:00"),
    # From here on the store keeps a cell for each value, and the versions above stay documents.
    amend("the_first_version_in_cells", "Heron", SLIPS, note="Seen."),
    amend("between_two_documents", "Heron", SLIPS, at="2026-01-10", crew=4),
    amend("a_corrected_document", "Heron", SLIPS, corrects="its_second_version", crew=6),
    amend("beside_what_the_document_said", "Skua", SLIPS, crew=2),
    new("back_from_a_document", "Tern", SLIPS, crew=2),
    change("a_document_taken_back", "retract", collection=SLIPS, row="Skua"),
    new("a_row_without_a_document", "Knot", SLIPS, **FULL),
]


@pytest.fixture
def served(vault_root, tmp_path, monkeypatch):  # noqa: F811
    async def prepare(server: Client) -> None:
        quay = f"---\ntype: insight\nexomem_id: {PAGE}\ntitle: Quay\n---\n# Quay\n\n## Berths\n\nNine.\n"
        await asyncio.to_thread(save, vault_root, "Knowledge Base/Notes/Insights/Quay.md", quay)
        with saves.documents(monkeypatch):
            for title, text in REGISTERS.items():
                await collection(server, f"{RECORDS}/{title}/_collection.md", text, [])

    def converted() -> None:
        def convert(writer: Any) -> None:
            while (state := writer.migrate_typed_encoding(SLIPS_ID)) == "building":
                pass
            assert state == "ready"

        between.with_writer(vault_root, convert)
        with closing(sqlite3.connect(connection.store_path(vault_root))) as conn:
            assert _encodings(conn) == {ROPES: typed_storage.JSON_V1, LOADS: typed_storage.JSON_V1, SLIPS: typed_storage.TYPED_V2}

    return saves.captured(
        vault_root, tmp_path / "saves", monkeypatch, CASES, prepare, {"the_first_version_in_cells": converted})


def _encodings(conn: sqlite3.Connection) -> dict[str, str]:
    return {Path(path).parent.name: encoding for path, encoding in conn.execute("SELECT manifest_path,encoding FROM collections")}


def _spoiled(served: Path, name: str, of: str, change: str) -> None:
    """The case ``of`` as the case ``name``, on a store where another writer began ``change`` before the call came."""
    saves._again(served, name, of)  # noqa: SLF001
    with closing(sqlite3.connect(served / f"{name}.sqlite")) as conn:
        assert conn.execute(change).rowcount > 0
        conn.commit()


def test_a_save_of_a_document_stores_what_python_stores(served, binary):  # noqa: F811
    """Catches a wrong byte in the document of a row or in a key of its index, a second identity for a version beside the
    one that the store's trigger makes, an older version that the engine reads in the encoding of the newest one, and a
    call that Python alone can go on with but that comes back without the name of its reason."""
    under_way = {"an_index_under_way": saves.OVERTAKEN["next_table"], "a_conversion_under_way": saves.OVERTAKEN["next_encoding"]}
    for name, begun in under_way.items():
        _spoiled(served, name, "beside_each_key", begun)
    asked = [binary, "--exact", saves.DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(served)})  # noqa: S603
    calls = {case.name: json.loads((served / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    found = {case.name: compared(calls[case.name], case, served) for case in CASES}
    assert not any(found.values()), "\n\n".join(f"{name}\n{text}" for name, text in found.items() if text)
    for name in under_way:
        assert json.loads((served / f"{name}.made").read_text(encoding="utf-8")) == {"refused": "index_building"}, name

    # The comparison saw documents, a key for each kind of value, and one row with a version in each of the two encodings.
    with closing(sqlite3.connect(served / "a_corrected_document.sqlite")) as conn:
        kept = "SELECT values_json FROM item_versions WHERE values_json LIKE ?"
        assert all(conn.execute(kept, (f"%{part}%",)).fetchone() for part in ('"y":-0.0', '"tons":-0.0', "2026-01-02 03:04:05,120+02:00"))
        tags = {tag for (tag,) in conn.execute(
            f"SELECT json_extract(k.value,'$[0]') FROM {_table(conn, ROPES)} t, json_each(t.keys_json) k")}  # noqa: S608
        assert tags == set(range(8))
        both = conn.execute(
            "SELECT count(DISTINCT v.encoding) FROM version_identity v JOIN item_rows i USING(row_id) "
            "WHERE i.collection_id=? GROUP BY row_id ORDER BY 1 DESC", (SLIPS_ID,)).fetchone()
        assert both == (2,)


def _table(conn: sqlite3.Connection, title: str) -> str:
    found = ("SELECT 'cq_'||replace(collection_id,'-','')||'_'||m.generation FROM query_projection_mappings m "
             "JOIN collections USING(collection_id) WHERE m.state='ready' AND manifest_path LIKE ?")
    [(name,)] = conn.execute(found, (f"%/{title}/%",)).fetchall()
    return name


def test_the_engine_checks_its_keys_against_what_python_makes_now():
    """Catches a change of Python's keys that the file, and so the engine's own unit test, does not have yet."""
    assert record_index_vectors.FILE.read_text(encoding="utf-8").split("\n") == [*record_index_vectors.lines(), ""]
