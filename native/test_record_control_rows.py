"""The engine saves a row as Python does after a transaction that changed no row.

The end of an import and a reconcile write one transaction into the chain of each collection. It moves neither the
collection's generation nor its audit head, and Python's check reads on through it. It captures and compares as
`test_record_saves` does.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_control_rows.py``.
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
import test_record_saves as saves
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import WORKS, collection
from test_read_page_parity import vault_root  # noqa: F401
from test_record_saves import (  # noqa: F401
    SMALL,
    VESSELS,
    add,
    change,
    compared,
    edit,
    pages,
    plan,
    plans,
)
from write_conformance import between

from evermatter.collection_store import connection

pytestmark = pytest.mark.timeout(900)

CASES = [
    add("a_row_after_a_reconcile", item={"vessel": "Brent", "crew": 2}),
    # The two transactions lie between two saves now.
    edit("a_change_after_that_row", "Heron", changes={"crew": 3}),
    change("a_row_taken_back", "retract", row="Tern"),
    plan("an_item_after_a_reconcile", "Dredge the basin"),
    plan("in_a_plan_after_an_import", "Paint the rail", collection=SMALL, priority="low"),
]
#: The case that comes first in its collection, and the last transaction there.
FIRST = {
    "a_row_after_a_reconcile": "store_reconcile", "an_item_after_a_reconcile": "store_reconcile",
    "in_a_plan_after_an_import": "import_job_complete",
}
#: The newest transaction of a collection, and whether it is the audit head and the one that Python's check reached.
NEWEST = ("SELECT t.operation,t.event_hash=c.audit_head,t.txn_id=c.verified_through_txn FROM collections c JOIN txns t "
          "ON t.txn_id=(SELECT max(txn_id) FROM txns WHERE collection_id=c.collection_id) WHERE c.collection_id=?")


@pytest.fixture
def served(vault_root, tmp_path, monkeypatch):  # noqa: F811
    def moved() -> None:
        with closing(sqlite3.connect(connection.store_path(vault_root))) as conn:
            kept = dict(conn.execute("SELECT manifest_path,collection_id FROM collections"))

        def control(writer: Any) -> None:
            writer.record_control_transition(
                "import_job_complete", {each: {"counts": {"imported": 1}} for each in kept.values()}, why="An import ended.")
            writer.record_control_transition("store_reconcile", {
                each: {"counts": {"held": 0}} for path, each in kept.items() if path != SMALL}, why="Two stores met.")

        between.with_writer(vault_root, control)

    async def prepare(server: Client) -> None:
        await collection(server, WORKS, VESSELS, [{"vessel": "Heron", "crew": 1}, {"vessel": "Tern", "crew": 4}])
        await plans(server)
        await asyncio.to_thread(moved)

    return saves.captured(vault_root, tmp_path / "saves", monkeypatch, CASES, prepare)


def _collection(served: Path, name: str) -> str:
    return json.loads((served / f"{name}.json").read_text(encoding="utf-8"))["terminal"]["leaf_result"]["collection_id"]


def test_a_save_after_a_row_of_control_stores_what_python_stores(served, binary):  # noqa: F811
    """Catches a save that goes back because the last transaction of the collection moved no generation, an event that
    names that transaction as its predecessor, and a save after one that Python has not checked."""
    for name, operation in FIRST.items():
        with closing(sqlite3.connect(served / f"{name}.sqlite")) as conn:
            assert conn.execute(NEWEST, [_collection(served, name)]).fetchone() == (operation, 0, 1), name
    unread = "UPDATE collections SET verified_through_txn=(SELECT txn_id FROM txns WHERE event_hash=audit_head)"
    saves._again(served, "unread", "a_row_after_a_reconcile", between=unread)  # noqa: SLF001
    asked = [binary, "--exact", saves.DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(served)})  # noqa: S603
    calls = {case.name: json.loads((served / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    found = {case.name: compared(calls[case.name], case, served) for case in CASES}
    assert not any(found.values()), "\n\n".join(f"{name}\n{text}" for name, text in found.items() if text)
    assert json.loads((served / "unread.made").read_text(encoding="utf-8")) == {"refused": "collection_shape"}
