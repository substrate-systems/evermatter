"""Exercise the shown page against the Python read at the same store revision."""

from __future__ import annotations

import asyncio
import os
import random

import pytest
from fastmcp import Client
from test_cited_by_parity import index
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_page_links_parity import page
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    INSIGHTS,
    derived,
    engine_read,
    python_read,
    same_reply,
    save,
    vault_root,
)

from evermatter import read_engine_client, server, vault
from evermatter.governance import policy
from evermatter.vault_store import media

REQUESTS = int(os.environ.get("PAGE_SHOWN_COUNT", "16"))
pytestmark = pytest.mark.timeout(max(50, REQUESTS))


@pytest.mark.parametrize("case", ["loose", "inline"])
def test_shown_page(case, vault_root, engine):  # noqa: F811
    rng = random.Random(int(os.environ.get("PAGE_SHOWN_SEED", "3041")))
    _, socket_path = engine
    native = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    native.reopen_store(1)

    async def scenario():
        async with Client(server.build_server(require_auth=False)) as client:
            loose = "Ferry Archive/soundings.md"
            stored = f"{INSIGHTS}/soundings.md"
            target = loose if case == "loose" else stored
            text = page("Depth by the former slip.", title="Old soundings")
            if case == "loose":
                file = vault_root / loose
                file.parent.mkdir()
                file.write_text(text, encoding="utf-8")
                await asyncio.to_thread(index, vault_root, loose)
            else:
                await asyncio.to_thread(save, vault_root, stored, text)
            await derived(vault_root, target)

            if case == "loose":
                links = [
                    "[[Ferry Archive/soundings]]",
                    "[[soundings#Depth]]",
                    "[[old SOUNDINGS|depths]]",
                    "[[FERRY ARCHIVE/SOUNDINGS|survey]]",
                ]
                shown = "[[Old soundings]]"
            else:
                links = [
                    "[[soundings#`é`|depths]]",
                    "[[`chart`soundings]]",
                    "[[`x|y`soundings|survey]]",
                    "[[soundings#Low `tide`]]",
                ]
                shown = "[[Old soundings#`é`|depths]]"
            pages = [f"{INSIGHTS}/{case}-{number}.md" for number in range(6)]
            writes = [
                vault.PlannedWrite(
                    path=vault_root / path,
                    content=page(f"Sounding {rng.randrange(100_000)}. " + ", ".join(rng.sample(links, len(links))) + "."),
                )
                for path in pages
            ]
            await asyncio.to_thread(
                media.on_store_thread, vault_root, lambda: vault.batch_atomic_write(writes, vault_root=vault_root)
            )
            for path in pages:
                await derived(vault_root, path)
            for number in range(REQUESTS):
                asked = rng.choice(pages)
                args = {
                    "page": asked if rng.getrandbits(1) else asked.removesuffix(".md"),
                    "options": {"include_raw": bool(rng.getrandbits(1)), "links": bool(rng.getrandbits(1))},
                }
                expected = await python_read(client, args, current=vault_root if number == 0 else None)
                assert shown in expected["body"]
                actual = await asyncio.to_thread(engine_read, native, vault_root, args)
                same_reply(expected, actual, f"{case} {number}")
                records = {record["path"]: record["revision"] for record in actual.records}
                assert target in records
                if case == "loose":
                    assert records[target] == actual.revision

            asked = pages[0]
            # A closed page must be read by the same Python path as a direct Python request.
            governance = policy.governance_root(vault_root)
            scope = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
            for folder, rule in (
                ("scopes", f'id: {scope}\nname: Closed\npaths: ["Notes/Insights/{case}-0.md"]\n'),
                ("rules", f'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["{scope}"]\naudience: owner\nceiling: 0\n'),
            ):
                target = governance / folder / "closed.yaml"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("governance_version: 1\n" + rule, encoding="utf-8")

            args = {"page": asked}
            withheld = await python_read(client, args, current=vault_root)
            assert "body" not in withheld and "content" not in withheld, withheld
            actual = await asyncio.to_thread(engine_read, native, vault_root, args)
            assert (actual.status, actual.reason, actual.reply, actual.records) == ("not_served", "governance", None, [])

    asyncio.run(scenario())
