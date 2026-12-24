"""A save of many rows that cite a page whose custody Python keeps goes back to Python, which writes that custody itself.

Python writes the manifest of the page in commits of its own, two before the rows and one after them. One turn of the
engine holds the vault's boundary for one commit, so it takes no such call. These tests hold what that asks for: the call
comes back by its name and leaves nothing, Python then saves it whole, and both go on from there.

Run it as `test_record_bulk.py`: ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_bulk_custody.py``.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_query_records_parity import call
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_record_bulk import FOG, ICE, SLIP, SLIPS, TIDE, WHY, bulk, container, prepare, row
from test_record_saves import store, tables  # noqa: F401
from test_save_protocol import client, grant  # noqa: F401

from evermatter import context_refs, memory_refs, save_protocol, source_custody
from evermatter import server as server_module
from evermatter.collection_store import chain, history, preview
from evermatter.vault_store import media

pytestmark = pytest.mark.timeout(900)



def reference(end: str) -> str:
    """The reference of one of the letters, as the store spells it."""
    return context_refs.stored(memory_refs.memory_ref(f"00000000-0000-4000-8000-0000000000f{end}"))


KEPT = reference("1")  # the ice letter's


def enroll(vault: Path) -> None:
    """Have Python keep the custody of the ice letter, as it does of a source that a capture of its own saved."""
    def work() -> None:
        writer = preview.bound_writer(vault)
        (held,) = writer.connection.execute("SELECT sha256 FROM store_pages WHERE path=?", (ICE,)).fetchone()
        with preview.source_metadata_phase(vault).source_metadata():
            source_custody.publish(vault, source_custody.prepare_enrollment(vault, reference=KEPT, source_hash=held))

    media.on_store_thread(vault, work, operation="an invented enrollment")


def kept(path: Path) -> dict[str, Any]:
    """The manifest of the ice letter, as the store holds it."""
    with closing(sqlite3.connect(path)) as conn:
        (body,) = conn.execute("SELECT body FROM store_pages WHERE path LIKE '%0000000000f1.json'").fetchone()
    return json.loads(bytes(body))


def quiet(path: Path) -> dict[str, list[str]]:
    """Every table, once the service has written the files of its last commit and stores nothing by itself any more."""
    found = tables(path)
    for _ in range(60):
        time.sleep(1)
        found, last = tables(path), found
        if found == last:
            return found
    raise AssertionError("the store never came to rest")


def cited(path: Path) -> list[tuple[str, bool]]:
    """What the citations of the last transaction name, and whether each has an epoch of a manifest."""
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT canonical_ref, dep_epoch IS NOT NULL FROM version_source_bindings "
                            "WHERE auth_txn_id=(SELECT max(txn_id) FROM txns) ORDER BY auth_effect_ordinal").fetchall()


def test_rows_from_a_page_in_custody_are_pythons_to_save(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches rows that the engine stores without the epoch that lets nobody erase their page, also where one row of
    many cites it or where a row that the call replaces did, and a call that comes back with a part of it stored."""
    (tmp_path / "journal").mkdir()

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await prepare(vault_root, server, [SLIPS])
            await asyncio.to_thread(enroll, vault_root)

            async def asked(rows: list[dict[str, Any]], **more: Any) -> save_protocol.SaveReply:
                assert await asyncio.to_thread(grant) is None
                return await asyncio.to_thread(bulk, vault_root, client, store, SLIP, rows, **more)

            async def goes_back(rows: list[dict[str, Any]], references: list[tuple[str, bool]], **more: Any) -> None:
                before = await asyncio.to_thread(quiet, store[0])
                reply = await asked(rows, **more)
                assert (reply.status, reply.reason) == (save_protocol.REFUSED, "page_unported")
                assert tables(store[0]) == before
                said = await call(server, "manage_memory", {"operation": "records.bulk_upsert", "arguments": {
                    "collection": SLIP, "why": WHY, "rows": rows, "expected_container_hash": container(store[0], SLIP), **more}})
                assert said["user_summary"].startswith("Saved") and "source_dependency_pending" not in said["warnings"], said
                assert cited(store[0]) == references

            fog, tide = map(reference, "23")
            began = kept(store[0])
            await goes_back([row(boat="Smew", crew=2), row(boat="Brent", crew=1)], [(KEPT, True)] * 2, source=ICE)
            assert kept(store[0]) != began
            # One row of the call cites it, and it stands last.
            await goes_back([row(boat="Knot"), row(ICE, boat="Avocet")], [(fog, False), (KEPT, True)], source=FOG)
            # The row that is replaced cited it, and the new one does not.
            await goes_back([row(boat="Teal"), row(boat="Smew", crew=3)], [(tide, False)] * 2, source=TIDE)
            # Beside them the engine saves, and Python goes on from its rows.
            reply = await asked([row(boat="Smew", crew=4), row(boat="Dunlin")], source=FOG)
            assert reply.status == save_protocol.SAVED, reply
            assert cited(store[0]) == [(fog, False)] * 2
            await goes_back([row(boat="Dunlin", crew=5)], [(KEPT, True)], source=ICE)

    asyncio.run(run())
    with closing(sqlite3.connect(store[0])) as conn:
        conn.row_factory = sqlite3.Row
        chain.verify_store_chain(conn)
        history.verify(conn, "00000000-0000-4000-8000-0000000000e0")
