"""Read pages by title and by file name through Python and through the built read engine, and compare the replies.

``PYTHONPATH=tests pytest -p conftest native/test_title_parity.py``
"""

from __future__ import annotations

import asyncio

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    INSIGHTS,
    derived,
    engine_read,
    landed,
    python_read,
    same_reply,
    save,
    underived,
    vault_root,
)

from evermatter import read_engine_client
from evermatter import server as server_module
from evermatter.vault_store import derivation

pytestmark = pytest.mark.timeout(400)


def page(title: str) -> str:
    return f"---\ntype: insight\ntitle: {title}\n---\n\n# Heading\n\nPlain body.\n"


def test_a_page_is_found_by_its_name_exactly_when_python_finds_that_one_page(vault_root, engine, monkeypatch):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def both(name: str):
                oracle = await python_read(client, {"page": name})
                return oracle, await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": name})

            async def same(*names: str) -> None:
                for name in names:
                    oracle, served = await both(name)
                    assert "error" not in oracle, (name, oracle)
                    same_reply(oracle, served, name)

            async def refused(name: str, code: str, reason: str = "name_unresolved") -> None:
                oracle, served = await both(name)
                assert oracle["error"]["code"] == code, (name, oracle)
                assert (served.status, served.reason) == ("not_served", reason), name

            quay, tide = f"{INSIGHTS}/quay-log.md", f"{INSIGHTS}/Tide.md"
            for rel, title in {
                quay: "Harbour log",
                # Its file name is another page's title, and a title goes before a file name.
                tide: "Moon table", f"{INSIGHTS}/moon.md": "Tide",
                f"{INSIGHTS}/spit.md": "Höhe der Mole",
                f"{INSIGHTS}/twin-a.md": "Twin", f"{INSIGHTS}/twin-b.md": "twin",
            }.items():
                await asyncio.to_thread(save, vault_root, rel, page(title))
                await derived(vault_root, rel)
            await same(
                "Harbour log", "harbour LOG", "quay-log", "quay-log.md", "Notes/Insights/quay-log.md",
                "Notes/Insights/quay-log", f"{INSIGHTS}/quay-log",
                "Tide", "Tide.md", "Moon table", "Ho\u0308he der Mole",
            )
            for name, code in (("Twin", "AMBIGUOUS_REFERENCE"), ("Harbour", "NOT_FOUND")):
                refusal, served = await both(name)
                assert refusal["error"]["code"] == code, refusal
                same_reply(refusal, served, name)

            # A page saved a moment ago answers to the title it has now, before its derivation ran.
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                fresh = f"{INSIGHTS}/fresh-page.md"
                await asyncio.to_thread(save, vault_root, fresh, page("Fresh page"))
                await asyncio.to_thread(save, vault_root, quay, page("Quay diary"))
                assert underived(vault_root, fresh) and underived(vault_root, quay)
                for rel in (fresh, quay):
                    await landed(vault_root, rel)
                await same("Fresh page", "fresh-page", "Quay diary", "quay-log")
                await refused("Harbour log", "VAULT_STORE_DERIVED_BEHIND", "derivation_behind")

            # A file that the store does not own shares the title: Python counts it, so the engine must see it too.
            loose = vault_root / "Outside" / "note.md"
            row = vault_root / "Knowledge Base" / "Records" / "Tides" / "Items" / "r-1.md"
            for file in (loose, row):
                file.parent.mkdir(parents=True, exist_ok=True)
                for title in ("Moon table", "Something else"):
                    file.write_text(page(title), encoding="utf-8")
                    # Python looks at these files again only after the next save; the engine looks each time.
                    await asyncio.to_thread(save, vault_root, f"{INSIGHTS}/moon.md", page("Tide"))
                    await derived(vault_root, f"{INSIGHTS}/moon.md")
                    if title == "Moon table":
                        await refused("Moon table", "AMBIGUOUS_REFERENCE")
                    else:
                        await same("Moon table")
            # Python reads no header that holds a character which YAML refuses, so this page is called by its heading.
            loose.write_text(page("Something\x7felse").replace("# Heading", "# Moon table"), encoding="utf-8")
            await asyncio.to_thread(save, vault_root, f"{INSIGHTS}/moon.md", page("Tide"))
            await derived(vault_root, f"{INSIGHTS}/moon.md")
            await refused("Moon table", "AMBIGUOUS_REFERENCE")

    asyncio.run(scenario())
