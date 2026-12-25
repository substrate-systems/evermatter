"""Read a page into which others were merged through Python and through the built read engine, and compare the replies.

The page answers for the names, the paths and the ids of the pages that went into it (OpenSpec
merge-two-pages-in-one-call). An engine that does not count them names another page than Python does, or says that a
page is gone. ``PYTHONPATH=tests pytest -p conftest native/test_merged_page_parity.py``
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_page_citations import publish
from test_page_links_parity import page
from test_query_records_parity import INSIGHTS, LINKS, PILOTS, collection
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    derived,
    engine_read,
    python_read,
    same_reply,
    save,
    vault_root,
)

from evermatter import page_ids, read_engine_client
from evermatter import server as server_module

pytestmark = pytest.mark.timeout(400)

# A short id takes its head from the first digits of the id, so each page here has its own.
WEST, EAST, STONE, SHARED = (f"{digit * 8}-0000-4000-8000-0000000000d{digit}" for digit in "1234")


def went_in(identity: str, title: str, name: str, *left: str) -> dict:
    """The entry that a merge leaves on the kept page."""
    return {"id": identity, "title": title, "path": f"{INSIGHTS}/{name}.md", "paths": [f"{INSIGHTS}/{old}.md" for old in left]}


def kept(title: str, identity: str, *merged: dict) -> str:
    return page("Plain.", title=title, exomem_id=identity, merged_from=json.dumps(list(merged)))


PAGES = {
    "berth-west": kept(
        "West berth", WEST, went_in(STONE, "Stone berth", "Old/stone", "first-stone"),
        # Another page took each of these names, so a bare one names two pages.
        went_in("00000000-0000-4000-8000-0000000000d5", "Tide table", "Old/twin"), went_in(SHARED, "Low mole", "Old/mole"),
    ),
    "berth-east": kept("East berth", EAST, went_in(SHARED, "Low mole", "Older/mole")),
    "Harbour/twin": page("Plain.", title="First twin"),
    "tides": page("Plain.", title="Tide table"),
    # A page of its own at the path of a merged one, with an id: the full path names it.
    "first-stone": page("Plain.", title="New stone", exomem_id="00000000-0000-4000-8000-0000000000d6"),
    "rules": page(f"""# Rules

- [[{INSIGHTS}/Old/stone]] [[Notes/Insights/Old/stone.md|the stone]] [[{INSIGHTS}/first-stone]] [[first-stone]]
- [[stone]] [[STONE]] [[stone.md]] [[Stone berth]] [[stone BERTH]] [[Old/stone]] [[old/STONE.md]] [[Elsewhere/stone]]
- [[twin]] [[Old/twin]] [[Harbour/twin]] [[{INSIGHTS}/Old/twin]] [[Tide table]] [[tides]]
- [[mole]] [[Low mole]] [[Old/mole]] [[Older/mole]] [[{INSIGHTS}/Older/mole]] [[berth-west]] [[East berth]] [[nowhere]]
""", title="Rules", sources="['[[stone]]']"),
}


def test_a_page_that_others_went_into_reads_as_python_shows_it(vault_root, engine, corpus_cache_on):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    def ref(identity: str) -> str:
        return f"evermatter://memory/{identity}"

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def served(name: str):
                return await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": name})

            async def same(name: str) -> dict:
                oracle = await python_read(client, {"page": name}, current=vault_root)
                same_reply(oracle, await served(name), name)
                return oracle

            for name, text in PAGES.items():
                await asyncio.to_thread(save, vault_root, f"{INSIGHTS}/{name}.md", text)
            for name in PAGES:
                await derived(vault_root, f"{INSIGHTS}/{name}.md")

            shown = (await same(f"{INSIGHTS}/rules.md"))["body"]
            assert "- [[West berth]] [[West berth|the stone]] [[New stone]]" in shown, shown
            assert "- [[West berth]] [[West berth]] [[West berth]] [[West berth]] [[West berth]] [[West berth]]" in shown, shown
            assert "- [[twin]] [[West berth]]" in shown and "- [[mole]] [[Low mole]] [[West berth]] [[East berth]]" in shown, shown

            # Python says into which page the one that is asked for went. The engine says nothing itself.
            for name in (ref(STONE), page_ids.page_id(STONE, "", "a" * 64), "stone", "Stone berth", f"{INSIGHTS}/Old/stone.md"):
                reply = await python_read(client, {"page": name})
                assert (reply.get("ref"), "merged_page" in reply) == (ref(WEST), True), (name, reply)
                handed = await served(name)
                assert (handed.status, handed.reason) == ("not_served", "name_unresolved"), name
            handed = await served(ref(SHARED))
            assert (handed.status, handed.reason) == ("not_served", "name_unresolved"), "two pages claim the id"

            # A row keeps the id that it was saved with. One that names both pages is one citation.
            await collection(client, PILOTS, LINKS, [
                {"pilot": "Älva", "home": ref(STONE)},
                {"pilot": "Brent", "routes": [ref(WEST), ref(STONE)]},
                {"pilot": "Curlew", "home": ref(WEST), "relay": ref(SHARED)},
                {"pilot": "Dunlin", "home": ref(EAST)},
            ])
            west = ref(WEST)
            async with asyncio.timeout(60):
                while (await python_read(client, {"page": west}))["cited_by"]["state"] != "ready":
                    await asyncio.to_thread(publish, vault_root)
            cited = (await same(west))["cited_by"]
            assert (cited["count"], len(cited["items"])) == (3, 3), cited
            # Two pages claim the id of the low mole, so a row that names it cites neither.
            assert (await same(ref(EAST)))["cited_by"]["count"] == 1

    asyncio.run(scenario())
