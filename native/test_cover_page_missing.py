"""Compare complete public read_page errors for names the engine can prove absent.

On an overlay checkout, use TMPDIR=/dev/shm so qualified misses can reuse the vault listing.
"""

from __future__ import annotations

import asyncio
import os
import random
from uuid import UUID

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_missing_names_parity import page
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    call,
    derived,
    engine_read,
    gone,
    python_read,
    same_reply,
    save,
    vault_root,
)
from test_root_layout_pages_parity import root_vault  # noqa: F401

from evermatter import access, kbdir, read_engine_client
from evermatter import server as server_module


def uuid_for(rng: random.Random) -> UUID:
    return UUID(int=rng.getrandbits(128), version=4)


@pytest.mark.parametrize("layout", ("nested", "root"))
def test_missing_page(layout, request, engine, subtests):  # noqa: F811
    root = request.getfixturevalue("vault_root" if layout == "nested" else "root_vault")
    rng = random.Random(int(os.environ.get("EVERMATTER_PAGE_MISSING_SEED", "349021")))
    trials = int(os.environ.get("EVERMATTER_PAGE_MISSING_TRIALS", "6"))
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            async def both(name, **options):
                args = {"page": name, **options}
                oracle = await python_read(client, args)
                native = await asyncio.to_thread(engine_read, engine_client, root, args)
                return oracle, native

            async def put(path, title, page_id=None):
                await asyncio.to_thread(save, root, path, page(title, page_id))
                await derived(root, path)

            token = f"Belvori-{rng.getrandbits(48):012x}"
            hidden_id = uuid_for(rng)
            folder = kbdir.managed_join("Notes/Insights")
            hidden_folder = f"{folder}/Veil"
            hidden_path = f"{hidden_folder}/{token}.md"
            hidden_dotted = f"{hidden_folder}/{token}.draft.md"
            withheld_names = {
                "dotted_leaf": hidden_dotted,
                "directory": hidden_path.removesuffix(".md"),
                "prior_stem_elsewhere": hidden_path,
                "bare_uuid": str(hidden_id),
            }
            absent = {}
            for case, name in withheld_names.items():
                absent[case] = await python_read(client, {"page": name})
                assert absent[case]["error"]["code"] == "NOT_FOUND", absent[case]

            await put(hidden_path, f"{token} vellum", str(hidden_id))
            await put(hidden_dotted, f"{token} draft")
            prior = f"{folder}/{token}.md"
            moved = f"{folder}/{token}-arrived.md"
            await put(prior, f"{token} transfer")
            await call(client, "manage_memory_file", {
                "operation": "move", "old_path": prior, "new_path": moved,
            })
            await derived(root, moved)
            await gone(root, prior)
            assert (await python_read(client, {"page": prior}))["path"] == moved
            same_reply(*await both("Vellum absent"), "warm the listing")

            for case in withheld_names:
                with subtests.test(case=case):
                    for trial in range(trials):
                        name = f"Belvori-{rng.getrandbits(48):012x}"
                        if case == "dotted_leaf":
                            leaf = f"{name}.draft.md"
                            asked = (leaf, f"{folder}/{leaf}", f"Notes/Insights/{leaf}")[trial % 3]
                        elif case == "directory":
                            asked = (name, f"{folder}/{name}", f"Notes/Insights/{name}")[trial % 3]
                            (root / asked).mkdir(parents=True)
                        elif case == "prior_stem_elsewhere":
                            leaf = token + (".md" if trial % 2 else "")
                            asked = f"{folder}/{name}/{leaf}"
                        else:
                            value = uuid_for(rng)
                            asked = (str(value), value.hex, str(value).upper(), value.hex.upper())[trial % 4]
                        options = ({}, {"options": {"frontmatter_only": True}}, {"part": "units"})[trial % 3]
                        oracle, native = await both(asked, **options)
                        assert oracle["error"]["code"] == "NOT_FOUND", (case, asked, oracle)
                        same_reply(oracle, native, f"{case} {asked!r}")

            (root / withheld_names["directory"]).mkdir(parents=True, exist_ok=True)
            for case, name in withheld_names.items():
                expected_path = hidden_dotted if case == "dotted_leaf" else hidden_path
                assert (await python_read(client, {"page": name}))["path"] == expected_path
            access.access_config_path(root).write_text(
                "excluded: [Notes/Insights/Veil]\n", encoding="utf-8",
            )
            for case, name in withheld_names.items():
                with subtests.test(withheld=case):
                    oracle, native = await both(name)
                    assert oracle == absent[case]
                    assert (native.status, native.reason, native.reply) == ("not_served", "governance", None)

    asyncio.run(scenario())
