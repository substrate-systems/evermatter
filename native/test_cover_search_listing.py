"""Compare complete queryless listing replies against the Python MCP tool."""

from __future__ import annotations

import asyncio
import json
import os
import random

from evermatter import access, kbdir, read_engine_client, vault
from evermatter.vault_store import media as store_media

from test_read_page_parity import (
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    vault_root,  # noqa: F401
)
from test_search_paging_parity import current
from test_search_parity import FOLDER, engine_search, file_page, python_search, serving, settled


def requests(rng, cycles):
    for _ in range(cycles):
        kind = {"kinds": ["observation"]}
        category = {"categories": ["fact"]}
        args = {
            "limit": rng.randint(1, 3),
            "query": rng.choice([None, "", " \t\n", "\u2003"]),
            "options": rng.choice([category, kind, category | kind]),
        }
        options = args["options"]
        yield "file types", {**args, "file_types": rng.choice([["note"], [" NOTE "], ["note", "image"]])}
        yield "legacy file types", {**args, "options": options | {"file_types": ["note"]}}
        yield "excluded file types", {**args, "options": options | {"exclude_file_types": ["image"]}}
        yield "explicit options", {
            **args,
            "deep": rng.choice([False, None]),
            "options": options | {
                "prefer_active": rng.choice([False, True]), "temporal": rng.choice([False, True]),
                "graph": True, "graph_enrich": False, "explain": False, "include_timings": False,
                "prefer_used": False, "widen_outside_kb": False, "purpose": None,
            },
        }
        yield "page metadata", {
            **args,
            "options": options | {"speakers": [], "domains": ["tether-check"], "source_kinds": ["soundings"]},
            "filters": {"page.type": {"$eq": "insight"}},
        }
        yield "category spelling", {**args, "options": {"categories": [rng.choice(["ＣＡＦÉ", "Café"])]}}
        yield "kind spelling", {**args, "options": {"kinds": [rng.choice(["ＯＢＳＥＲＶＡＴＩＯＮ", "Observation:"])]}}
        yield "empty category or kind", {
            **args,
            "options": rng.choice([category | {"kinds": []}, kind | {"categories": []}]),
        }


def test_queryless_lists_keep_pythons_replies(vault_root, engine, monkeypatch):  # noqa: F811
    seed = int(os.environ.get("EVERMATTER_LISTING_SEED", "2039"))
    cycles = int(os.environ.get("EVERMATTER_LISTING_CYCLES", "1"))
    rng = random.Random(seed)
    reader = read_engine_client.ReadEngineClient(engine[1])
    reader.reopen_store(1)
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ASK_MEMORY", "off")

    async def scenario():
        async with serving() as client:
            writes = []
            for number in range(1, 7):
                title = f"Valve survey {number:02}"
                path = f"{FOLDER}/{title}.md"
                text = file_page(
                    number, title, f"- [fact, café] The dial reads {rng.randrange(100)} units.",
                    type="insight", updated=f"2026-03-{rng.randint(1, 12):02}",
                    speakers=["Solir"] if number != 1 else ["Amelun"],
                    domain="tether-check" if number != 2 else "tether-draft", source_type="soundings",
                    **({"media_type": "image"} if number == 6 else {}),
                )
                writes.append(vault.PlannedWrite(path=vault_root / path, content=text))
            withheld = f"{FOLDER}/Withdrawn survey.md"
            removed = file_page(
                70, "Withdrawn survey", "- [fact, café] A reading held back.",
                type="insight", updated="2026-12-01",
                speakers=["Solir"], domain="tether-check", source_type="soundings",
            )
            writes.append(vault.PlannedWrite(path=vault_root / withheld, content=removed))
            await asyncio.to_thread(
                store_media.on_store_thread, vault_root,
                lambda: vault.batch_atomic_write(writes, vault_root=vault_root),
            )
            await settled(vault_root, [str(write.path.relative_to(vault_root)) for write in writes])
            await call(client, "manage_memory", {
                "operation": "files.delete", "arguments": {
                    "path": withheld, "confirm": True, "allow_curated": True, "force_orphan": True,
                },
            })
            await settled(vault_root, [])
            await current(vault_root)

            failures = {}
            compared = 0

            async def compare(case, args):
                nonlocal compared
                oracle = await python_search(client, args)
                assert oracle.get("hits"), (case, args, oracle)
                assert all(hit["parent_path"] != withheld for hit in oracle["hits"]), oracle
                engine_reply = await asyncio.to_thread(engine_search, reader, vault_root, args)
                compared += 1
                if (engine_reply.status, engine_reply.reason) != ("served", None):
                    failures.setdefault(case, (args, engine_reply.status, engine_reply.reason))
                elif json.dumps(engine_reply.reply) != json.dumps(oracle):
                    failures.setdefault(case, (args, engine_reply.reply, oracle))
                else:
                    assert all(record["path"] != withheld for record in engine_reply.records)
                return oracle

            for number, (case, args) in enumerate(requests(rng, cycles)):
                oracle = await compare(case, args)
                if number < 8 or rng.randrange(4) == 0:
                    await compare(case, {**args, "more": oracle["continuation"]})
            print(f"Compared {compared} requests with seed {seed}")
            assert not failures, json.dumps(failures, ensure_ascii=False, indent=2)

            # Python also finds the speakers that a voice profile links to the named person, so a name goes back to it.
            for named in ({"categories": ["fact"]}, {"list_categories": True}):
                said = await asyncio.to_thread(
                    engine_search, reader, vault_root, {"limit": 3, "options": named | {"speakers": ["Solir"]}})
                assert (said.status, said.reason) == ("not_served", "args_unported"), (named, said)

            # An active access rule must send each shape back without a hit or a count from the engine.
            closed = f"{FOLDER}/Valve survey 03.md"
            rules = kbdir.managed_root(vault_root) / access.ACCESS_FILENAME
            rules.write_text(f"excluded: [{closed.removeprefix('Knowledge Base/')!r}]\n", encoding="utf-8")
            for case, args in requests(rng, 1):
                args = {**args, "limit": 100}
                oracle = await python_search(client, args)
                assert oracle.get("hits"), (case, oracle)
                assert all(hit["parent_path"] != closed for hit in oracle["hits"]), (case, oracle)
                denied = await asyncio.to_thread(engine_search, reader, vault_root, args)
                assert (denied.status, denied.reason, denied.reply, denied.records) == (
                    "not_served", "governance", None, [],
                ), (case, denied)

    asyncio.run(scenario())
