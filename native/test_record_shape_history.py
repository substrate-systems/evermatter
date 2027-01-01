"""The engine saves a row in a store that keeps the history of each collection's shape as it does in one without.

From schema 26 on every change of a collection's fields, and every new collection, writes a row of
`collection_shape_history`, and a collection can be retired. A plain save of a row writes nothing there. Python answers
each call here on the store that it has now. Then the statements of schema 26 are applied to both copies of the store, so
what a later release writes otherwise is not proven here. It captures and compares as `test_record_saves` does.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_shape_history.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from functools import partial
from pathlib import Path

import pytest
import test_record_saves as saves
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import HARBOR, WORKS, collection
from test_read_page_parity import vault_root  # noqa: F401
from test_record_saves import (  # noqa: F401
    BOOK,
    SMALL,
    TIDES,
    add,
    change,
    compared,
    edit,
    pages,
    plan,
    plans,
)

from evermatter.collection_store import connection

pytestmark = pytest.mark.timeout(900)

#: What the store has from schema 26 on.
SHAPES = """
CREATE TABLE IF NOT EXISTS collection_shape_history(
  entry_id TEXT PRIMARY KEY, collection_id TEXT NOT NULL REFERENCES collections(collection_id),
  txn_id INTEGER NOT NULL UNIQUE REFERENCES txns(txn_id) DEFERRABLE INITIALLY DEFERRED,
  committed_at TEXT NOT NULL, origin TEXT NOT NULL, undoes TEXT, adds_only INTEGER NOT NULL CHECK(adds_only IN (0,1)),
  entry_json TEXT NOT NULL CHECK(json_valid(entry_json))
) STRICT, WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS collection_shape_history_by_time ON collection_shape_history(collection_id,committed_at,txn_id);
UPDATE store_meta SET value='26' WHERE key='schema_version';
"""
CASES = [
    add("a_row", item={"vessel": "Brent", "crew": 2}),
    edit("a_change", "Heron", changes={"crew": 3}),
    change("a_row_taken_back", "retract", row="Tern"),
    plan("an_item", "Dredge the basin"),
    add("a_field", "shape_history", item={"vessel": "Skua", "sails": 2}, options={"new_fields": ["sails"]}),
    edit("a_field_beside_a_change", "Heron", "shape_history", changes={"crew": 5, "draught": "deep"},
         options={"new_fields": ["draught"]}),
    plan("a_window_that_the_plan_lacks", "Paint the rail", "shape_history", collection=SMALL, window_end="2027-01-02"),
    # The engine takes no collection that is not active, whatever the store keeps, and Python says where the row can go.
    add("in_a_retired_collection", "collection_shape", collection="Tide book", item={"vessel": "Skua", "built": "2026-01-02"}),
]
#: Those that the engine saves itself in the store of today.
ADDING = ("a_field", "a_window_that_the_plan_lacks")


@pytest.fixture
def served(vault_root, tmp_path, monkeypatch):  # noqa: F811
    async def prepare(server: Client) -> None:
        await collection(server, WORKS, HARBOR, [{"vessel": "Heron", "crew": 1}, {"vessel": "Tern", "crew": 4}])
        await collection(server, BOOK, TIDES.replace("lifecycle: active", "lifecycle: retired"), [])
        await plans(server)

    def are_written() -> bool:
        with closing(sqlite3.connect(f"{connection.store_path(vault_root).as_uri()}?mode=ro", uri=True)) as conn:
            return conn.execute("SELECT NOT EXISTS(SELECT 1 FROM projection_state WHERE state!='current')").fetchone() == (1,)

    # A save that adds a field goes on from the page of the collection, and goes back while that is not published.
    ahead = dict.fromkeys(ADDING, partial(saves.until, are_written, 60))
    return saves.captured(vault_root, tmp_path / "saves", monkeypatch, CASES, prepare, ahead)


def _shaped(store: Path) -> None:
    with closing(sqlite3.connect(store)) as conn:
        conn.executescript(SHAPES)


def _made(served: Path, name: str) -> dict[str, str]:
    return json.loads((served / f"{name}.made").read_text(encoding="utf-8"))


def test_a_store_with_a_history_of_shapes_takes_rows_and_no_new_shape(served, binary):  # noqa: F811
    """Catches a new field that leaves no entry in the history, so that nobody can undo it, and a row in a collection
    that was retired. Catches a store of schema 26 in which every row goes back to Python."""
    for name in ADDING:
        # The store of today takes the same call, so the history alone is what sends it back.
        saves._again(served, f"{name}_before", name)  # noqa: SLF001
    # The store is moved to the new schema between the decision of a save and its turn.
    saves._again(served, "moved_meanwhile", "a_field", between=SHAPES)  # noqa: SLF001
    for case in CASES:
        for store in (served / f"{case.name}.sqlite", served / f"{case.name}.after"):
            if store.exists():
                _shaped(store)
    refused = {case.name for case in CASES if case.reason is not None} | {"moved_meanwhile"}
    for name in refused:
        shutil.copyfile(served / f"{name}.sqlite", served / f"{name}.was")
    _shaped(served / "moved_meanwhile.was")
    asked = [binary, "--exact", saves.DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(served)})  # noqa: S603
    calls = {case.name: json.loads((served / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    found = {case.name: compared(calls[case.name], case, served) for case in CASES}
    assert not any(found.values()), "\n\n".join(f"{name}\n{text}" for name, text in found.items() if text)
    assert _made(served, "moved_meanwhile") == {"refused": "conflict"}
    for name in refused:
        assert not saves.difference(served / f"{name}.was", served / f"{name}.sqlite"), name
    for name in ADDING:
        assert "terminal" in _made(served, f"{name}_before"), name
