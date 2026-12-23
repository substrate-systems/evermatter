"""Read pages with links through Python and through the built read engine, and compare the replies.

An agent sees `[[Title]]` where the page's file holds a path, so a wrong resolution names another page than the
author did. ``PYTHONPATH=tests pytest -p conftest native/test_page_links_parity.py``
"""

from __future__ import annotations

import asyncio
import random

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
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
from evermatter.vault_store import derivation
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
    engine_client = read_engine_client.ReadEngineClient(socket_path)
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

            # A file outside the store answers a link too, and the engine has no row of it.
            loose = vault_root / "Outside" / "loose-note.md"
            loose.parent.mkdir()
            loose.write_text(page("Plain.", title="Loose note"), encoding="utf-8")
            await asyncio.to_thread(save_all, {"to-loose": page("See [[loose-note]]."), "beside": page("See [[tide-table]].")})
            for name in ("to-loose", "beside"):
                await derived(vault_root, f"{INSIGHTS}/{name}.md")
            assert "[[Loose note]]" in (await oracle("to-loose"))["body"]
            await refused("to-loose", "page_unported")
            same_reply(await oracle("beside"), await served("beside"), "a loose file that no link names")

            # The title of a page whose derivation has not run is the old one in the catalogue.
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await asyncio.to_thread(save, vault_root, f"{INSIGHTS}/tide-table.md", page("# Heading", title="Ebb table"))
                assert underived(vault_root, f"{INSIGHTS}/tide-table.md")
                await refused("beside", "derivation_behind")

    asyncio.run(scenario())
