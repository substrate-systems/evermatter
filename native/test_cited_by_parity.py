"""Read cited pages through Python and through the built read engine at one store revision, and compare the replies.

``PYTHONPATH=tests pytest -p conftest native/test_cited_by_parity.py``
"""

from __future__ import annotations

import asyncio
import json
import random

import pytest
from fastmcp import Client
from lifecycle_fixtures import PLANNING_ID, planning_manifest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_page_citations import publish
from test_query_records_parity import (
    HARBOR,
    INSIGHTS,
    LINKS,
    PILOTS,
    WORKS,
    call,
    collection,
    pages,
)
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    engine_read,
    landed,
    python_read,
    same_reply,
    save,
    underived,
    vault_root,
)

from evermatter import freshness, read_engine_client, semantic_contract
from evermatter import server as server_module
from evermatter.collection_store import reference_index
from evermatter.governance import egress
from evermatter.governance.principal import library_scope
from evermatter.vault_store import derivation, projector, write

pytestmark = pytest.mark.timeout(400)

QUAY, MOLE, SPIT = (f"00000000-0000-4000-8000-0000000000a{digit}" for digit in "123")
#: A register whose key has a part of each type that a label must spell, and whose link names its relation.
TIDES = """---
type: collection
exomem_id: 00000000-0000-4000-8000-000000000009
title: "Tides: höhe"
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [hour, metres, spring, mark]
  fields:
    hour: {type: integer, required: true}
    metres: {type: number, required: true}
    spring: {type: boolean, required: true}
    mark: {type: string}
    höhe_quay: {type: link, relation: cites}
---
"""
PLAN = "Knowledge Base/Planning/Delivery/_collection.md"
TIDE_TABLE = "Knowledge Base/Records/Tides/_collection.md"


def index(root, *files: str) -> None:
    """Index files that the store does not hold, as the file watcher does: this server runs without one."""
    change = write.StoreChange(write.Origin.OUTSIDE_EDITOR, "a new file", refresh=files)
    projector.store_thread_runner(root, operation="test_index")(lambda writer: write.commit(writer, change))


def test_a_cited_page_shows_the_rows_and_plan_items_that_python_shows(vault_root, engine, monkeypatch, corpus_cache_on):  # noqa: F811
    """A lost, doubled or misordered citation, a label that spells a value another way, or a cursor that Python rejects."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    def ref(page: str) -> str:
        return f"evermatter://memory/{page}"

    async def scenario() -> None:
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def both(name: str) -> tuple[dict, read_engine_client.EngineReply]:
                args = {"page": f"{INSIGHTS}/{name}.md"}
                return await python_read(client, args), await asyncio.to_thread(engine_read, engine_client, vault_root, args)

            async def compare(name: str) -> tuple[dict, list]:
                async with asyncio.timeout(60):
                    while (await both(name))[0]["cited_by"]["state"] != "ready":
                        await asyncio.to_thread(publish, vault_root)
                await landed(vault_root, f"{INSIGHTS}/{name}.md")
                oracle, served = await both(name)
                same_reply(oracle, served, name)
                assert json.dumps(served.reply["cited_by"]) == json.dumps(oracle["cited_by"]), name
                return oracle["cited_by"], served.records

            await pages(vault_root, {"Quay": QUAY, "Mole": MOLE, "Spit": SPIT})
            await collection(client, WORKS, HARBOR, [])
            nothing, _ = await compare("Quay")
            assert (nothing["state"], nothing["count"]) == ("ready", 0), "no collection has a link field"

            with monkeypatch.context() as parked:
                parked.setattr(reference_index, "backfill", lambda *_a, **_k: False)
                await collection(client, PILOTS, LINKS, [
                    {"pilot": f"Pilot {number:02}", "home": ref(QUAY), "routes": [ref(MOLE), ref(QUAY)] if number % 2 else []}
                    for number in range(9)
                ] + [{"pilot": "Älva / 1", "home": ref(MOLE)}, {"pilot": "Wren"}])
                # Rows that the index has not read may cite the page, so an empty list would be wrong.
                oracle, served = await both("Quay")
                assert oracle["cited_by"] == {"state": "warming"}
                same_reply(oracle, served, "warming")
                assert PILOTS in {record["path"] for record in served.records}
                seed = 0xC17E
                print(f"warming citation seed {seed}")
                rng = random.Random(seed)
                for _ in range(60):
                    name = rng.choice(("Quay", "Mole", "Spit"))
                    args = {"page": rng.choice((f"{INSIGHTS}/{name}.md", ref({"Quay": QUAY, "Mole": MOLE, "Spit": SPIT}[name])))}
                    oracle = await python_read(client, args)
                    served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                    same_reply(oracle, served, name)
                    assert oracle["cited_by"] == {"state": "warming"}
                    assert PILOTS in {record["path"] for record in served.records}
            await collection(client, TIDE_TABLE, TIDES, [
                {"hour": 6, "metres": 1.50, "spring": True, "mark": "low", "höhe_quay": ref(SPIT)},
                {"hour": 7, "metres": 2, "spring": False, "höhe_quay": ref(SPIT)},
                {"hour": 8, "metres": 1e21, "spring": False, "mark": "", "höhe_quay": ref(SPIT)},
            ])
            linked_plan = planning_manifest().replace("markdown-items", "sqlite").replace("    parent:\n      type: string\n", (
                "    parent:\n      type: string\n    berth:\n      type: link\n      relation: cites\n"))
            await call(client, "plan_memory", {
                "action": "create", "manifest_path": PLAN, "manifest_text": linked_plan, "why": "Start a plan"})
            await call(client, "plan_memory", {
                "action": "add", "collection": PLANNING_ID, "why": "Plan a row",
                "item": {"title": "Dredge the spit", "status": "candidate", "commitment": "uncommitted", "berth": ref(SPIT)}})
            await call(client, "plan_memory", {
                "action": "add", "collection": PLANNING_ID, "why": "Plan another row",
                "item": {"title": "Paint the quay", "status": "candidate", "commitment": "uncommitted", "berth": ref(QUAY)}})
            quay, records = await compare("Quay")
            assert quay["count"] == 14 and len(quay["items"]) == 10 and quay["more"], quay
            assert PLAN in {record["path"] for record in records}, "a plan that is only counted is decided too"
            assert len(records) == 1 + 1 + 10 + 1, "the page, the collection, each shown row and the plan"
            # Python needs its published index only to find the cited page. The citations come from the store on both sides.
            freshness.clear()
            semantic_contract.reset_corpus_context_cache()
            oracle, served = await both("Quay")
            assert oracle["cited_by"] == {"state": "unavailable"}
            assert served.reply["cited_by"] == quay
            mole, _ = await compare("Mole")
            assert mole["count"] == 5 and mole["more"] is None, mole
            spit, records = await compare("Spit")
            assert {item["profile"] for item in spit["items"]} == {"records", "planning"}, spit
            # The door asks Python to release each record, and Python decides a collection by its file, which follows the save.
            async with asyncio.timeout(60):
                while not all([await asyncio.to_thread((vault_root / record["path"]).exists) for record in records]):
                    await asyncio.sleep(0.1)
            with library_scope():
                levels = {record["path"]: egress.release_level_for(vault_root, record["path"]) for record in records}
            assert set(levels.values()) == {egress.LEVEL_FULL}, levels

            # A manifest is read from its file, by its path and by its id, and nothing else in its folder is.
            manifest_ref = ref("00000000-0000-4000-8000-000000000009")
            # Before the watcher has indexed the file, nothing says yet that no other file has its id.
            early = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": TIDE_TABLE})
            assert (early.status, early.reason) == ("not_served", "page_unported")
            await asyncio.to_thread(index, vault_root, WORKS, PILOTS, TIDE_TABLE, PLAN)
            async with asyncio.timeout(60):
                while any([await asyncio.to_thread(underived, vault_root, page) for page in (WORKS, PILOTS, TIDE_TABLE, PLAN)]):
                    await asyncio.sleep(0.05)
            for page in (WORKS, PILOTS, TIDE_TABLE, PLAN, manifest_ref):
                for option in (None, "frontmatter_only", "include_raw"):
                    args = {"page": page, **({"options": {option: True}} if option else {})}
                    oracle = await python_read(client, args)
                    served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                    same_reply(oracle, served, f"{page} {option}")
            # The store holds no units of a manifest, and Python reads them from its text.
            units = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": TIDE_TABLE, "part": "units"})
            assert (units.status, units.reason) == ("not_served", "page_unported")
            beside = vault_root / TIDE_TABLE.replace("_collection", "tide")
            await asyncio.to_thread(beside.write_text, "# Tide table\n")
            stray = await asyncio.to_thread(
                engine_read, engine_client, vault_root, {"page": beside.relative_to(vault_root).as_posix()})
            assert (stray.status, stray.reason) == ("not_served", "name_unresolved")

            # An edit that the store has not derived yet changes the page and not who cites it.
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                rel = f"{INSIGHTS}/Quay.md"
                await asyncio.to_thread(save, vault_root, rel, (
                    f"---\ntype: insight\nexomem_id: {QUAY}\ntitle: Quay\nstatus: active\ncreated: 2026-01-02\n"
                    "updated: 2026-01-03\n---\n# Quay\n\nThe crane is out of use.\n"))
                assert await asyncio.to_thread(underived, vault_root, rel)
                assert (await compare("Quay"))[0] == quay

    asyncio.run(scenario())
