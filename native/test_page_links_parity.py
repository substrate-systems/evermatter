"""Read pages with links through Python and through the built read engine, and compare the replies.

An agent sees `[[Title]]` where the page's file holds a path, so a wrong resolution names another page than the
author did. ``PYTHONPATH=tests pytest -p conftest native/test_page_links_parity.py``
"""

from __future__ import annotations

import asyncio
import random
import sqlite3
from contextlib import closing

import pytest
from fastmcp import Client
from test_cited_by_parity import index
from test_frontmatter_link_targets import _derive_as_before
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_page_citations import publish
from test_query_records_parity import LINKED, LINKS, LOG, LOGGED, PILOTS, collection, published
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    INSIGHTS,
    derived,
    engine_read,
    python_read,
    same_reply,
    save,
    underived,
    vault_root,
)

from evermatter import read_engine_client, vault
from evermatter import server as server_module
from evermatter.collection_store import connection
from evermatter.vault_store import derivation, projector, rederive
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(400)


def page(body: str, **front: str) -> str:
    lines = "".join(f"{key}: {value}\n" for key, value in {"type": "insight", **front}.items())
    return f"---\n{lines}---\n\n{body}\n"


def left(name: str) -> str:
    return f"[{{path: {INSIGHTS}/{name}.md}}]"


#: The pages that links name, by the rule that finds each.
TARGETS = {
    "tide-table": page("# Heading", title="Tide table"),
    "Harbour/spit": page("# Spit of land"),
    "Harbour/twin": page("Plain.", title="First twin"),
    "Archive/twin": page("Plain.", title="Second twin"),
    # Each has a file name of its own and the title of the other, so the title names neither.
    "berth-a": page("Plain.", title="Same berth"),
    "berth-b": page("Plain.", title="same BERTH"),
    "low": page("Plain.", title='"Low #1"'),
    # A title that is another page's file name would lead there.
    "moon": page("Plain.", title="tide-table"),
    "new-berth": page("Plain.", title="New berth", moved_from=left("old-berth")),
    # A page without an id at a path that another page left gives way to it; one with an id does not.
    "taken": page("Plain.", title="Newcomer"),
    "was-taken": page("Plain.", title="First tenant", moved_from=left("taken")),
    "kept": page("Plain.", title="Settled", exomem_id="00000000-0000-4000-8000-0000000000c1"),
    "was-kept": page("Plain.", title="Gone tenant", moved_from=left("kept")),
    "dated.v2": page("Plain.", title="Dated"),
    "Höhe": page("Plain.", title="Höhe der Mole"),
}

LINKING = {
    "rules": page(f"""# Rules

- [[tide-table]] [[tide-table|the table]] [[tide-table#Low water]] ![[tide-table]] [[ tide-table | the table ]]
- [[{INSIGHTS}/tide-table]] [[Notes/Insights/tide-table.md]] [[/{INSIGHTS}/tide-table.md]] [[Tide table]] [[tide TABLE]]
- [[Harbour/spit]] [[spit]] [[Spit of land]] [[HARBOUR/SPIT]] [[TIDE-TABLE]] [[tide-table.MD]]
- [[twin]] [[Harbour/twin]] [[berth-a]] [[Same berth]] [[low]] [[moon]] [[nowhere]] [[Nowhere/twin]]
- [[old-berth]] [[{INSIGHTS}/old-berth]] [[Notes/Insights/old-berth.md]]
- [[taken]] [[{INSIGHTS}/taken]] [[kept]] [[Notes/Insights/kept]]
- [[dated.v2]] [[Höhe]] [[höhe]] [[Ho\u0308he]] [[#Rules]] [[|x]] [[a|b|c]] [[tide-table|]]
""", title="Rules", sources="['[[tide-table]]']"),
    "heading": page("# About [[tide-table|tides]]\n\nPlain."),
    "comments": page(
        '# Comments\n\n<!-- [[tide-table]] -->\n\n<!-- exomem-origin:v1 {"reason":"Seen on the quay"} -->\n\nSee [[tide-table]].'),
}


def scrap(seed: int) -> str:
    """A body of link and code marks in no order: where code starts and ends decides which links Python shows."""
    marks = random.Random(seed)
    parts = ["[[tide-table]]", "[[tide-table]]", "[[tide-table|t]]", "[[", "]]", "`", "``", "```", "~~~", "~~~~", "\n",
             "\n", "\n```\n", "\n  ~~~\n", "\n    ```", " ", "a", "|", "#", "<!-- ", " -->", "\\"]
    return "# Scrap\n\n" + "".join(marks.choice(parts) for _ in range(30)) + "\n\nEnd [[tide-table]]."


def test_a_page_with_links_reads_as_python_shows_it(vault_root, engine, monkeypatch):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    scraps = {f"scrap-{seed}": page(scrap(seed)) for seed in range(40)}

    def save_all(pages: dict[str, str]) -> None:
        writes = [vault.PlannedWrite(path=vault_root / INSIGHTS / f"{name}.md", content=text) for name, text in pages.items()]
        store_media.on_store_thread(vault_root, lambda: vault.batch_atomic_write(writes, vault_root=vault_root))

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def served(name: str):
                return await asyncio.to_thread(
                    engine_read, engine_client, vault_root, {"page": f"{INSIGHTS}/{name}.md"})

            async def oracle(name: str):
                return await python_read(client, {"page": f"{INSIGHTS}/{name}.md"}, current=vault_root)

            async def refused(name: str, reason: str) -> None:
                reply = await served(name)
                assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), name

            await asyncio.to_thread(save_all, {**TARGETS, **LINKING, **scraps})
            for name in (*TARGETS, *LINKING, *scraps):
                await derived(vault_root, f"{INSIGHTS}/{name}.md")
            odd = {name for name, text in scraps.items() if any("`" in link[1] for link in vault.find_body_wikilinks(text))}
            assert len(odd) < len(scraps) / 2, "too few scraps to compare"
            for name in odd:
                # Python reads a code mark in a link's target one way for the title and another way for the picture.
                await refused(name, "page_unported")
            for name in (*LINKING, *(name for name in scraps if name not in odd)):
                expected = await oracle(name)
                assert "pictures_unchecked" not in expected, (name, expected)
                same_reply(expected, await served(name), name)
            shown = (await oracle("rules"))["body"]
            assert "- [[Tide table]] [[Tide table|the table]] [[Tide table#Low water]] ![[Tide table]]" in shown
            assert "[[New berth]]" in shown and "[[First tenant]]" in shown and "[[Settled]]" in shown
            assert (await oracle("heading"))["title"] == "About [[Tide table|tides]]"

            # Python points at a linked picture beside the text, which the engine does not do.
            pictured = {
                "photo": page("Plain.", title="Photo", media_type="image", evidence_file="Knowledge Base/Evidence/photo.png"),
                "points": page("See [[photo]]."),
            }
            await asyncio.to_thread(save_all, pictured)
            for name in pictured:
                await derived(vault_root, f"{INSIGHTS}/{name}.md")
            assert {"pictures", "pictures_unchecked"} & set(await oracle("points"))
            await refused("points", "page_unported")

            # A file outside the managed root answers a link too, from its own bytes, once the watcher has indexed it. One
            # has the file name of a stored page.
            loose = {
                "Outside/loose-note.md": page("Plain.", title="Loose note"),
                "Outside/low lights.md": page("# Lights at low water"),
                "Outside/spit.md": page("Plain.", title="Another spit"),
                # Python reads a file in a dot-named folder by a rule that is left to it.
                ".kept/hidden-note.md": page("Plain.", title="Hidden note"),
            }
            for rel, text in loose.items():
                (vault_root / rel).parent.mkdir(exist_ok=True)
                (vault_root / rel).write_text(text, encoding="utf-8")
            linking = {
                "to-loose": page("See [[loose-note]], [[Outside/loose-note]], [[Loose note|the note]] and [[low lights#Red]]."),
                "to-both": page("See [[spit]] and [[Outside/spit]], or [[Another spit]]."),
                "to-hidden": page("See [[hidden-note]]."),
                "beside": page("See [[tide-table]]."),
            }
            await asyncio.to_thread(save_all, linking)
            for name in linking:
                await derived(vault_root, f"{INSIGHTS}/{name}.md")
            await refused("to-loose", "derivation_behind")
            same_reply(await oracle("beside"), await served("beside"), "a loose file that no link names")
            indexed = [rel for rel in loose if rel.startswith("Outside/")]
            await asyncio.to_thread(index, vault_root, *indexed)
            async with asyncio.timeout(60):
                while any([await asyncio.to_thread(underived, vault_root, rel) for rel in indexed]):
                    await asyncio.sleep(0.05)
            for name in ("to-loose", "to-both"):
                same_reply(await oracle(name), await served(name), name)
            assert "See [[Loose note]]," in (await oracle("to-loose"))["body"]
            await refused("to-hidden", "page_unported")
            # Python shows the old title of an edited file until the watcher has seen the edit.
            (vault_root / "Outside/loose-note.md").write_text(page("Plain.", title="Newer note"), encoding="utf-8")
            await refused("to-loose", "derivation_behind")

            # The title of a page whose derivation has not run is the old one in the catalogue.
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await asyncio.to_thread(save, vault_root, f"{INSIGHTS}/tide-table.md", page("# Heading", title="Ebb table"))
                assert underived(vault_root, f"{INSIGHTS}/tide-table.md")
                await refused("beside", "derivation_behind")

    asyncio.run(scenario())


def test_a_link_to_a_collection_shows_the_title_of_the_collection(vault_root, engine):  # noqa: F811
    """Catches a link shown as the title of a collection that the title does not lead back to, and an engine that
    refuses each page that links a collection. The store holds no page of a manifest: Python reads its file."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    pages = {
        "tide-table": page("Plain.", title="Tide table"),
        "register": page(f"""# Register

[[{PILOTS}]] [[Records/Pilots/_collection|the pilots]] [[Pilots/_collection#Rows]] [[Pilots]] [[pilots]] [[_collection]]

The collection has the title of a page: [[{LOG.removesuffix(".md")}]] [[Tide table]] [[tide-table]]"""),
        "one": page(f"[[{PILOTS}]]"),
    }
    twin = LINKS.replace(LINKED, LOGGED).replace("title: Pilots", "title: Tide table")

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            await collection(client, PILOTS, LINKS, [])
            await collection(client, LOG, twin, [])
            await published(vault_root)
            for name, text in pages.items():
                await asyncio.to_thread(save, vault_root, f"{INSIGHTS}/{name}.md", text)
                await derived(vault_root, f"{INSIGHTS}/{name}.md")
            # Python says that it could not check the linked files for pictures until the watcher has indexed them.
            early = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": f"{INSIGHTS}/one.md"})
            assert (early.status, early.reason) == ("not_served", "derivation_behind")
            await asyncio.to_thread(index, vault_root, PILOTS, LOG)
            async with asyncio.timeout(60):
                while any([await asyncio.to_thread(underived, vault_root, manifest) for manifest in (PILOTS, LOG)]):
                    await asyncio.sleep(0.05)
            for name in pages:
                args = {"page": f"{INSIGHTS}/{name}.md"}
                expected = await python_read(client, args, current=vault_root)
                same_reply(expected, await asyncio.to_thread(engine_read, engine_client, vault_root, args), name)
                if name == "register":
                    assert "[[Pilots]] [[Pilots|the pilots]]" in expected["body"], expected["body"]
                    assert f"[[{LOG.removesuffix('.md')}]] [[Tide table]] [[tide-table]]" in expected["body"]

    asyncio.run(scenario())


def test_a_store_of_the_build_before_gives_the_same_replies_as_a_renewed_one(  # noqa: F811
        vault_root, engine, monkeypatch, corpus_cache_on):  # noqa: F811
    """Catches a page read that changes with the version of the graph's rows. Version 16 of the owners' rows ends the
    edge of a short frontmatter link at the page that it names, and a release starts on the rows of the build before.
    A record cites both pages: a renewal of the graph neither loses nor doubles a citation."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    spit, short = (f"00000000-0000-4000-8000-0000000000c{digit}" for digit in "23")
    pages = {
        "Harbour/spit": page("Plain.", title="Spit of land", exomem_id=spit),
        "short": page("See [[spit]].", title="Short links", exomem_id=short,
                      sources="['[[spit]]']"),
    }

    def of_the_store(sql: str, *values: str) -> list:
        with closing(sqlite3.connect(f"file:{connection.store_path(vault_root)}?mode=ro", uri=True)) as store:
            return [value for (value,) in store.execute(sql, values)]

    def ends() -> list[str]:
        return of_the_store("SELECT dst_key FROM graph_edges WHERE source_path = ? AND origin = 'frontmatter'",
                            f"{INSIGHTS}/short.md")

    def of_the_build_before(writer) -> None:
        with writer.handle.transaction() as tx:
            tx.execute("UPDATE store_meta SET value = ? WHERE key = ?",
                       (str(rederive.FRONTMATTER_LINKS_OWNER_VERSION - 1), rederive.OWNER_SCHEMA))
            tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.REGISTRY_REVISION,))

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def both() -> list[dict]:
                replies = []
                for name in pages:
                    args = {"page": f"{INSIGHTS}/{name}.md"}
                    async with asyncio.timeout(60):
                        while (reply := await python_read(client, args, current=vault_root))["cited_by"]["state"] != "ready":
                            await asyncio.to_thread(publish, vault_root)
                    replies.append(reply)
                    same_reply(replies[-1], await asyncio.to_thread(engine_read, engine_client, vault_root, args), name)
                return replies

            with monkeypatch.context() as held:
                held.setattr(rederive, "pending", lambda *_a, **_k: rederive.IDLE)
                with monkeypatch.context() as before:
                    _derive_as_before(before)
                    for name, text in pages.items():
                        await asyncio.to_thread(save, vault_root, f"{INSIGHTS}/{name}.md", text)
                        await derived(vault_root, f"{INSIGHTS}/{name}.md")
                await collection(client, PILOTS, LINKS, [
                    {"pilot": "Wren", "home": f"evermatter://memory/{spit}", "relay": f"evermatter://memory/{short}"}])
                run = projector.store_thread_runner(vault_root, operation="test_older_store")
                await asyncio.to_thread(run, of_the_build_before)
                assert ends() == ["file:spit.md"]
                older = await both()
                assert "[[Spit of land]]" in older[1]["body"]
                assert [reply["cited_by"]["count"] for reply in older] == [1, 1]
            async with asyncio.timeout(120):
                while of_the_store("SELECT value FROM store_meta WHERE key = ?", rederive.OWNER_SCHEMA) != [
                        str(rederive.OWNER_SCHEMA_VERSION)]:
                    await asyncio.sleep(0.1)
            assert ends() == [f"file:{INSIGHTS}/Harbour/spit.md"]
            assert await both() == older

    asyncio.run(scenario())
