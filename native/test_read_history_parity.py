"""Read a page with its history, through Python and through the built read engine.

The history says why a page changed and what it said before. A reason of another page, or an earlier version that Python
would keep back, makes a caller believe or see what the page's own history does not hold.
``PYTHONPATH=tests pytest -p conftest native/test_read_history_parity.py``
"""

from __future__ import annotations

import asyncio

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_query_records_parity import published
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    INSIGHTS,
    PATIENT,
    call,
    derived,
    engine_read,
    python_read,
    same_reply,
    save,
    vault_root,
)

from evermatter import read_engine_client
from evermatter import server as server_module

pytestmark = pytest.mark.timeout(400)

ALONE = {"unlinked_reason": "Invented page that stands alone."}
#: A note without an observation is not saved.
UNIT = "\n## Observations\n\n- [operating constraint] Keep a spare rope aboard #harbor\n"


def test_a_page_shows_the_history_that_python_shows(vault_root, engine):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            async def created(title: str, body: str, **more) -> str:
                page = await call(client, "create_note", {
                    "title": title, "type": "insight", "content": f"# {title}\n\n{body}\n{UNIT}", **more})
                await derived(vault_root, page["path"])
                return page["path"]

            async def changed(page: str, old: str, new: str, **more) -> None:
                await call(client, "edit_note", {
                    "note": page, "action": "replace_text", "old_text": old, "new_text": new,
                    "why": f"Invented reason: {new}", **more})
                await derived(vault_root, page)

            async def same(shape: str, page: str) -> tuple[dict, read_engine_client.EngineReply]:
                args = {"page": page, "part": "history"}
                oracle = await python_read(client, args, current=vault_root)
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                same_reply(oracle, served, shape)
                return oracle, served

            async def refused(reason: str, args: dict, **frame) -> None:
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, args, **frame)
                assert (served.status, served.reason, served.reply) == ("not_served", reason, None), args

            buoy = await created("Buoy care", "Paint the buoy in spring. Ünïcode 港口.", **ALONE)
            new, _ = await same("a page as it was created", buoy)
            assert len(new["history"]) == 1 and new["revision_history"]["status"] == "unavailable"

            # The log keeps the entries of a page whose name starts alike beside those of the first.
            night = await created("Buoy care at night", "Hang a lamp on it.", **ALONE)
            await changed(buoy, "in spring", "in autumn", **ALONE)
            await changed(buoy, "in autumn", "in winter", **ALONE)
            twice, served = await same("a page that changed twice", buoy)
            assert ["Invented reason: in winter" in entry["summary"] for entry in twice["history"]] == [True, False, False]
            assert "Invented reason: in autumn" in twice["history"][1]["summary"]
            kept = twice["revision_history"]
            assert (kept["status"], kept["returned"], "lookup" in kept) == ("retained", 2, False)
            assert ["in autumn" in one["prior"]["source"] for one in kept["revisions"]] == [True, False]
            assert [intent.get("include_history") for intent in served.intents] == [True, None, False, None]
            other, _ = await same("a page whose name starts alike", night)
            assert len(other["history"]) == 1

            linked = await created("Lamp duty", "Trim the lamp by the rule of [[Buoy care]] at dusk.")
            await changed(linked, "at dusk", "at dawn")
            before, _ = await same("a version with a link by a title", linked)
            assert before["revision_history"]["returned"] == 1

            letter = (await call(client, "save_source", {
                "title": "Keeper's letter", "source_kind": "session", "content": "The lamp is lit."}))["path"]
            await derived(vault_root, letter)
            captured, _ = await same("a captured page", letter)
            assert captured["history"], captured

            # Python shows no versions of a page without a ref.
            bare = f"{INSIGHTS}/No id buoys.md"
            await asyncio.to_thread(save, vault_root, bare, "---\ntype: insight\n---\n\nNobody logged this page.\n")
            await derived(vault_root, bare)
            nothing, _ = await same("a page without an id", bare)
            assert nothing["history"] == [] and "revision_history" not in nothing

            both = {"page": buoy, "part": "history"}
            await refused("args_unported", {**both, "options": {"unit_ref": f"{twice['ref']}#paint"}})
            await refused("args_unported", {**both, "options": {"history_limit": 1}})
            await refused("registry_skew", both, state=lambda state: {"read": {**state["read"], "history": None}})
            # More versions than one read shows: Python then says where the next read goes on.
            await refused("page_unported", both, state=lambda state: {"read": {
                **state["read"], "history": {**state["read"]["history"], "page": 1}}})

            # A vault with a collection decides a link by the index of names, which Python never has in this mode.
            await call(client, "add_record", {
                "collection": "Buoy checks", "new_collection": {"natural_key": ["buoy", "date"]},
                "item": {"buoy": "north", "date": "2026-01-02", "result": "sound"}, "why": "Invented check."})
            await published(vault_root)
            after, _ = await same("a version with a link by a title, beside a collection", linked)
            assert (after["revision_history"]["returned"], after["revision_history"]["lookup"]) == (0, "unavailable")
            still, _ = await same("versions without a link, beside a collection", buoy)
            assert (still["revision_history"]["returned"], still["revision_history"]["lookup"]) == (2, "unavailable")

    asyncio.run(scenario())
