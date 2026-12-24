"""Read one unit whose links only the store holds, through Python and through the built read engine.

An agent that saved a link reads the unit to see whether it was kept. A link that the engine left out would look lost, and
one to a page that is gone or replaced would look alive.
``PYTHONPATH=tests pytest -p conftest native/test_unit_links_parity.py``
"""

from __future__ import annotations

import asyncio

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    INSIGHTS,
    call,
    derived,
    engine_read,
    landed,
    python_read,
    same_reply,
    save,
    vault_root,
)
from test_read_units_parity import OVERLAYS, execute, header, identity

from evermatter import read_engine_client
from evermatter import server as server_module
from evermatter.vault_store import derivation

pytestmark = pytest.mark.timeout(400)

LIGHTS = f"{INSIGHTS}/Harbour lights.md"
PIERS = [f"{INSIGHTS}/Pier {number:02d}.md" for number in range(12)]
TWINS = f"{INSIGHTS}/Twin piers.md"
BARE = f"{INSIGHTS}/Bare pier.md"


def ref(number: int) -> str:
    """A page's reference as the store keeps it."""
    return f"exomem://memory/{identity(number)}"


#: The links of each unit of one line: the relation, the page, the reference that the page had, and the unit there. Then how
#: many Python shows.
LINKS: dict[str, tuple[list[tuple[str, str, str | None, str | None]], int]] = {
    "none": ([], 0),
    "one": ([("supports", PIERS[0], ref(100), None)], 1),
    "no-reference": ([("supports", PIERS[0], None, None)], 1),
    "to-a-page-without-an-id": ([("supports", BARE, None, None)], 1),
    "to-a-unit": ([("supports", PIERS[1], ref(101), "floods")], 1),
    "three-kinds": ([("supports", PIERS[0], ref(100), None), ("x.retires", PIERS[2], ref(102), None),
                     ("contradicts", PIERS[0], ref(100), "floods")], 3),
    "many": ([("supports", pier, ref(100 + number), None) for number, pier in enumerate(PIERS)], 12),
    "one-of-two-gone": ([("supports", PIERS[0], ref(100), None), ("supports", f"{INSIGHTS}/Gone.md", ref(98), None)], 1),
    "another-page-there-now": ([("supports", PIERS[0], ref(99), None)], 0),
    "to-a-unit-that-is-gone": ([("supports", PIERS[1], ref(101), "ebbs")], 0),
    "to-a-name-of-two": ([("supports", TWINS, ref(120), "twin")], 0),
    "of-an-unknown-kind": ([("x.unheard", PIERS[0], ref(100), None)], 0),
}
#: Units with rows of their own, each with one link. A date of the unit is one of its links too.
DATED = {
    "to-a-month": (("as_of: 2026-02-01", "as_of_precision: month"), {"as_of": "2026-02-01", "as_of_precision": "month"}),
    "to-a-day": (("as_of: 2026-02-03",), {"as_of": "2026-02-03"}),
}
PAGES = {
    LIGHTS: header(1, "Harbour lights", "type: insight", "status: active") + "# Harbour lights\n\n"
    + "".join(f"- [fact] A lamp with links {name} ^{name}\n" for name in (*LINKS, "retired", "outside", "replaced"))
    + "".join("\n## Claim\n\n" + "".join(f"- {row}\n" for row in (f"id: {name}", *rows)) + "\nThe lamp is lit.\n"
              for name, rows in (*((name, rows) for name, (rows, _) in DATED.items()), ("ended", ("until: 2026-03-01",)))),
    **{pier: header(100 + number, f"Pier {number:02d}", "type: insight") + "- [fact] The pier floods ^floods\n"
       for number, pier in enumerate(PIERS)},
    TWINS: header(120, "Twin piers", "type: insight") + "- [fact] The north one ^twin\n- [fact] The south one ^twin\n",
    BARE: "---\ntype: insight\ntitle: Bare pier\n---\n\n- [fact] The pier floods ^floods\n",
}


def link(root, name: str, links, *, retired: int | None = None) -> None:
    """Give a unit of the page of lights these links, as the store keeps them."""
    source = f"unit-{name}"
    execute(root, ("INSERT INTO store_unit_ids VALUES (?, ?, ?, ?)", (source, LIGHTS, ref(1), name)))
    for at, (kind, path, parent, anchor) in enumerate(links):
        if anchor is not None:
            execute(root, ("INSERT OR IGNORE INTO store_unit_ids VALUES (?, ?, ?, ?)",
                           (f"end-{path}-{anchor}", path, parent, anchor)))
        ends = (f"end-{path}-{anchor}", None, None) if anchor is not None else (None, path, parent)
        execute(root, ("INSERT INTO store_relationships VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                       (f"edge-{name}-{at:02d}", source, kind, *ends, retired)))


def test_a_unit_shows_the_links_that_only_the_store_holds(vault_root, engine, monkeypatch):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path)
    engine_client.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            def asked(name: str) -> dict:
                return {"page": LIGHTS, "options": {"unit_ref": f"evermatter://memory/{identity(1)}#{name}"}}

            async def python(name: str) -> dict:
                oracle = await python_read(client, asked(name), current=vault_root)
                assert oracle["status"] == "found" and "stored_relationships_unchecked" not in oracle, (name, oracle)
                return oracle

            async def rust(name: str):
                return await asyncio.to_thread(engine_read, engine_client, vault_root, asked(name))

            async def same(name: str) -> dict:
                oracle, served = await python(name), await rust(name)
                same_reply(oracle, served, name)
                links = oracle.get("stored_relationships")
                # The door decides the release of each page that the reply names or counts.
                shown = {item["target_path"] for item in links["items"]} if links else set()
                if links and links["next_after"]:
                    shown |= {path for _, path, *_ in LINKS[name][0]}
                assert [record["path"] for record in served.records][0] == LIGHTS, name
                assert {record["path"] for record in served.records} == {LIGHTS, *shown}, name
                return links

            async def refused(name: str) -> None:
                served = await rust(name)
                assert (served.status, served.reason) == ("not_served", "unit_links"), name

            for rel, text in {**OVERLAYS, **PAGES}.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in PAGES:
                await derived(vault_root, rel)

            for name, (links, total) in LINKS.items():
                link(vault_root, name, links)
                shown = await same(name)
                assert (shown["total"] if shown else 0) == total, (name, shown)
            many = await same("many")
            assert len(many["items"]) == 10 and many["next_after"] == ["supports", "edge-many-09"]

            to_a_pier = LINKS["one"][0]
            link(vault_root, "retired", to_a_pier, retired=1)
            assert await same("retired") is None
            for name, (_, dates) in DATED.items():
                link(vault_root, name, to_a_pier)
                item, = (await same(name))["items"]
                assert dates.items() <= item.items() and "as_of_precision" in item, (name, item)

            # Whether the end of a unit has passed depends on the worker's day, and a page outside the library is no page
            # of the store.
            link(vault_root, "ended", to_a_pier)
            assert (await python("ended"))["stored_relationships"]["items"][0]["history"] is True
            await refused("ended")
            link(vault_root, "outside", [("supports", "Elsewhere/Pier.md", None, None)])
            await python("outside")
            await refused("outside")

            # A Source that another one stands for is no end that a reply names.
            first = await call(client, "save_source", {
                "title": "Pier survey", "source_kind": "manual-documentation", "detail": "full", "content": "It floods.",
            })
            await derived(vault_root, first["path"])
            link(vault_root, "replaced", [("supports", first["path"], None, None)])
            assert (await same("replaced"))["total"] == 1
            before = await python_read(client, {"page": first["path"]}, current=vault_root)
            corrected = await call(client, "save_source", {
                "title": "Pier survey of 2026", "source_kind": "manual-documentation", "detail": "full",
                "content": "It stays dry.",
                "options": {"correction": {
                    "supersedes": before["ref"], "expected_hash": before["content_hash"], "reason": "the wrong pier"}},
            })
            await derived(vault_root, corrected["path"])
            assert await same("replaced") is None

            # The graph has the page at the other end as it was until the derivation has run.
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await asyncio.to_thread(save, vault_root, PIERS[0], PAGES[PIERS[0]].replace("floods ^", "stays dry ^"))
                await landed(vault_root, PIERS[0])
                await refused("one")

    asyncio.run(scenario())
