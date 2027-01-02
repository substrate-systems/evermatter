"""Whole search replies for generated filter shortcuts, against real temporary stores.

Run with PYTHONPATH=tests uv run python -m pytest -p conftest native/test_cover_search_filters.py.
FILTER_SEED and FILTER_REQUESTS select another sample without changing the fixed default.
"""

from __future__ import annotations

import asyncio
import json
import os
import random

import pytest

from test_read_page_parity import (  # noqa: F401
    built_engine,
    call,
    coordinator_url,
    engine,
    release,
    runtime_dir,
    save,
    vault_root,
)
from test_search_parity import engine_search, file_page, python_search, serving, settled

from evermatter import access, kbdir, read_engine_client


@pytest.mark.parametrize("case", ("spelling", "plan_size", "codepoints"))
def test_search_filter_shortcuts(vault_root, engine, case):  # noqa: F811
    seed = int(os.environ.get("FILTER_SEED", "21847"))
    count = int(os.environ.get("FILTER_REQUESTS", "12"))
    rng = random.Random(seed)
    asker = read_engine_client.ReadEngineClient(engine[1])
    asker.reopen_store(1)

    managed = kbdir.managed_root(vault_root)
    serial = rng.randrange(100_000)
    title = f"Zavrel {case} sounding {serial:05d}"
    path = (managed / "Notes" / "Insights" / f"{title}.md").relative_to(vault_root)
    tag = f"velstren{rng.randrange(100_000):05d}"
    sharp_s = f"farnstraße{serial:05d}"
    cherokee = f"Ꮳꮃ{serial:05d}"
    project = f"Fenvré {rng.randrange(100_000):05d}"
    wide = "𐌀" * 1024
    bulk = (f"zaprel{serial:05d}" * 90)[:1024]
    # Repeated values still count in the raw input, even when the canonical plan keeps one.
    many = {
        "types": ["insight"] * 64, "projects": [project] * 64,
        "tags": [tag] * 64, "file_types": ["note"] * 64,
    }
    cases, refused = {
        "spelling": ((
            {"options": {"file_types": None}},
            {"tags": [sharp_s]}, {"tags": [cherokee.lower()]}, {"types": [" inſIGHT "]},
            {"file_types": ["\u00a0NOTE\u2003"]}, {"options": {"file_types": ["\u00a0NOTE\u2003"]}},
            {"options": {"exclude_file_types": ["\u00a0ſurvey\u2003"]}},
        ), ()),
        "plan_size": ((
            {"tags": [tag, bulk, bulk]},
            {"tags": [tag, *(f"{at:02d}{bulk[2:]}" for at in range(15))]},
            {"options": {"exclude_file_types": [bulk] * 14}}, many,
        ), (
            ({"tags": [bulk] * 17}, "FILTER_TOO_LARGE"),
            ({"tags": ["ΐ" * 1023 + str(at) for at in range(3)]}, "FILTER_TOO_LARGE"),
            ({**many, "options": {"exclude_file_types": ["x"]}}, "FILTER_TOO_COMPLEX"),
        )),
        "codepoints": ((
            {"tags": [tag, "é" * 513]}, {"tags": [tag, wide]}, {"projects": [project, wide]},
        ), (({"tags": [wide + "x"]}, "FILTER_TOO_LARGE"),)),
    }[case]

    def request(shortcut, *, query="zavrel", limit=3, detail="compact"):
        return {
            "query": query, "limit": limit, "detail": detail, "projects": [f" \u00a0{project} "],
            **shortcut,
        }

    async def scenario():
        async with serving() as client:
            await call(client, "create_note", {
                "title": "Veltrin board", "type": "insight", "unlinked_reason": "standalone",
                "content": "The board names the berth.\n\n## Observations\n- [finding] A board was kept.",
            })
            await asyncio.to_thread(save, vault_root, path.as_posix(), file_page(
                9270, title, "Zavrel measures the shoal.", type="insight", tags=[tag, sharp_s, cherokee], project=project,
            ))
            await settled(vault_root, [path.as_posix()])

            async def compare(args):
                oracle = await python_search(client, args)
                native = await asyncio.to_thread(engine_search, asker, vault_root, args)
                assert (native.status, native.reason) == ("served", None), (seed, args, oracle)
                assert json.dumps(native.reply) == json.dumps(oracle), (seed, args, native.reply, oracle)
                return oracle

            for shortcut in cases:
                oracle = await compare(request(shortcut))
                assert [hit["title"] for hit in oracle["hits"]] == [title]
            for at in range(count):
                await compare(request(
                    cases[at % len(cases)], query=rng.choice(("", "zavrel", "veltrin")),
                    limit=rng.randint(1, 100), detail=rng.choice(("compact", "full")),
                ))

            for shortcut, code in refused:
                args = request(shortcut)
                oracle = await python_search(client, args)
                native = await asyncio.to_thread(engine_search, asker, vault_root, args)
                assert oracle["error"]["code"] == code
                assert (native.reason, native.reply, native.records) == ("args_unported", None, [])

            # The same page matched every filter above before the owner withheld it.
            relative = (vault_root / path).relative_to(managed).as_posix()
            (managed / access.ACCESS_FILENAME).write_text(
                f"excluded: [{json.dumps(relative)}]\n", encoding="utf-8",
            )
            for shortcut in cases:
                args = request(shortcut)
                oracle = await python_search(client, args)
                native = await asyncio.to_thread(engine_search, asker, vault_root, args)
                assert (native.reason, native.reply, native.records) == ("governance", None, [])
                assert oracle["hits"] == [] and title not in json.dumps(oracle)

    asyncio.run(scenario())
