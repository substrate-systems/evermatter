"""Read a page into which others were merged through Python and through the built read engine, and compare the replies.

The page answers for the names, the paths and the ids of the pages that went into it (OpenSpec
merge-two-pages-in-one-call). An engine that does not count them names another page than Python does, or says that a
page is gone. ``PYTHONPATH=tests pytest -p conftest native/test_merged_page_parity.py``
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest
from _public_call import public_call
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_page_citations import publish
from test_page_links_parity import page
from test_query_records_parity import INSIGHTS, LINKS, PILOTS, collection
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    call,
    derived,
    engine_read,
    python_read,
    same_reply,
    save,
    stored,
    vault_root,
)

from evermatter import page_ids, read_engine_client
from evermatter import server as server_module

pytestmark = pytest.mark.timeout(400)

# A short id takes its head from the first digits of the id, so each page here has its own.
WEST, EAST, STONE, SHARED = (f"{digit * 8}-0000-4000-8000-0000000000d{digit}" for digit in "1234")


def went_in(identity: str, title: str, name: str, *left: str, **more: object) -> dict:
    """The entry that a merge leaves on the kept page."""
    paths = [f"{INSIGHTS}/{old}.md" for old in left]
    return {"id": identity, "title": title, "path": f"{INSIGHTS}/{name}.md", "paths": paths, **more}


def kept(title: str, identity: str, *merged: dict, body: str = "Plain.") -> str:
    return page(body, title=title, exomem_id=identity, merged_from=json.dumps(list(merged)))


PAGES = {
    "berth-west": kept(
        "West berth", WEST,
        # The mast stands here under another name, and the pile of that name here is another one.
        went_in(STONE, "Stone berth", "Old/stone", "first-stone", anchors={"mast": "spar", "pile": None}),
        # Another page took each of these names, so a bare one names two pages.
        went_in("00000000-0000-4000-8000-0000000000d5", "Tide table", "Old/twin"), went_in(SHARED, "Low mole", "Old/mole"),
        body="- [rule] Check the mast in spring. ^spar\n- [rule] Paint the pile. ^pile",
    ),
    "berth-east": kept("East berth", EAST, went_in(SHARED, "Low mole", "Older/mole")),
    "Harbour/twin": page("Plain.", title="First twin"),
    "tides": page("Plain.", title="Tide table"),
    # A page of its own at the path of a merged one, with an id: the full path names it.
    "first-stone": page("Plain.", title="New stone", exomem_id="00000000-0000-4000-8000-0000000000d6"),
    "marks": page("# Marks\n\n- [[stone#^mast]] [[stone#^pile]] [[stone]]", title="Marks"),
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

            async def same_fact(unit_ref: str) -> dict:
                args = {"page": f"{INSIGHTS}/berth-west.md", "options": {"unit_ref": unit_ref}}
                oracle = await python_read(client, args, current=vault_root)
                same_reply(oracle, await asyncio.to_thread(engine_read, engine_client, vault_root, args), unit_ref)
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

            # A fact of the merged page: Python finds it under its name here, or says that it stayed behind.
            assert (await same_fact(f"{ref(WEST)}#pile"))["unit"]["content"] == "Paint the pile."
            for name, status in (("mast", "found"), ("pile", "missing")):
                fact = {"page": f"{INSIGHTS}/berth-west.md", "options": {"unit_ref": f"{ref(STONE)}#{name}"}}
                assert (await python_read(client, fact))["status"] == status, name
                handed = await asyncio.to_thread(engine_read, engine_client, vault_root, fact)
                assert (handed.status, handed.reason) == ("not_served", "name_unresolved"), name
            marks = await python_read(client, {"page": f"{INSIGHTS}/marks.md"})
            assert "- [[stone#^mast]] [[stone#^pile]] [[West berth]]" in marks["body"], marks["body"]
            handed = await served(f"{INSIGHTS}/marks.md")
            assert (handed.status, handed.reason) == ("not_served", "page_unported")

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


def test_the_merge_that_the_skill_describes_answers_alike_in_both_engines_and_comes_apart_again(vault_root, engine):  # noqa: F811
    """On a running service, one engine opens the merged page while the other opens the kept one, before or after the undo."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    people = "Knowledge Base/Entities/People"
    kept, merged, archived = f"{people}/Bryony Vale.md", f"{people}/Bryony.md", f"{people}/_archive/Bryony.md"
    linker = f"{INSIGHTS}/clock-repairs.md"
    addresses = (merged, f"evermatter://memory/{STONE}", page_ids.page_id(STONE, "", "a" * 64))

    def person(title: str, identity: str, body: str) -> str:
        front = {"entity_type": "person", "status": "active", "title": title, "exomem_id": identity}
        return page(f"# {title}\n\n{body}", **front, created="2026-05-01", updated="2026-05-01").replace("insight", "entity", 1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def opened(name: str) -> str | None:
                """The page that a read opens: the engine's answer, or Python's when the engine hands the read over."""
                asked = {"page": name}
                oracle = await python_read(client, asked, current=vault_root)
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, asked)
                if served.status == "served":
                    same_reply(oracle, served, name)
                return oracle.get("path")

            async def moved(old: str, new: str, *pages: str, **more: str) -> dict:
                reply = await call(client, "manage_memory_file", {"operation": "move", "old_path": old, "new_path": new, **more})
                for rel in pages:
                    await derived(vault_root, rel)
                return reply

            first = {
                kept: person("Bryony Vale", WEST, "- [fact] She repairs clocks."),
                merged: person("Bryony", STONE, "- [fact] Met at the harbour fair."),
                linker: page("Ask [[Bryony]] about the tower clock.", title="Clock repairs"),
            }
            for rel, text in first.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in first:
                await derived(vault_root, rel)
            assert {name: await opened(name) for name in ("Bryony", *addresses)} == dict.fromkeys(("Bryony", *addresses), merged)

            joined = await moved(merged, archived, kept, archived, merged_into=kept)
            assert joined["user_summary"].startswith("\u201cBryony\u201d is now part of \u201cBryony Vale\u201d."), joined
            assert {name: await opened(name) for name in ("Bryony", *addresses)} == dict.fromkeys(("Bryony", *addresses), kept)
            assert await opened(linker) == linker
            shown = await python_read(client, {"page": linker}, current=vault_root)
            assert "Ask [[Bryony Vale]] about" in shown["body"] and stored(vault_root, linker) == first[linker], shown

            await call(client, "observe_memory", {
                "path": kept, "operation": "add", "category": "fact", "content": "She moved to Hull."})
            await derived(vault_root, kept)
            assert "She moved to Hull." in stored(vault_root, kept)

            # A second person gets the old name, once the assistant was asked whether it is the same person.
            second = {"operation": "create-entity", "entity_type": "person", "name": "Bryony", "summary": "Another person."}
            asked = await client.call_tool(*public_call("connect_memory", second), raise_on_error=False)
            question = json.dumps(asked.structured_content)
            fingerprint = re.search(r'candidate_fingerprint[\\": ]+([0-9a-f]{16,})', question)
            assert "Bryony Vale" in question and fingerprint is not None, question
            await call(client, "connect_memory", {
                **second, "identity_decision": {"outcome": "distinct", "candidate_fingerprint": fingerprint[1]}})
            numbered = f"{people}/Bryony-2.md"
            await derived(vault_root, numbered)
            assert await opened(numbered) == numbered
            assert {name: await opened(name) for name in addresses} == dict.fromkeys(addresses, kept)
            both = await python_read(client, {"page": "Bryony"})
            assert [item["title"] for item in both["error"]["candidates"]] == ["Bryony Vale", "Bryony"], both

            back = await moved(archived, merged, kept, merged)
            assert back["user_summary"].startswith("\u201cBryony\u201d is a page of its own again"), back
            assert {name: await opened(name) for name in addresses} == dict.fromkeys(addresses, merged)
            assert stored(vault_root, merged) == first[merged]
            alone = stored(vault_root, kept)
            assert "merged_from" not in alone and "aliases" not in alone and "She moved to Hull." in alone, alone

    asyncio.run(scenario())
