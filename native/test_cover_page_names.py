"""Whole page replies from invented stores. EVERMATTER_PAGE_NAMES gives a seed and repeat count."""

from __future__ import annotations

import asyncio
import json
import os
import random
from uuid import UUID

from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    HEADER,
    INSIGHTS,
    derived,
    engine_read,
    python_read,
    vault_root,
)

from evermatter import access, kbdir, read_engine_client, vault
from evermatter import server as server_module
from evermatter.vault_store import media


def examples(rng):
    stem = f"Fenn-{rng.randrange(10**8)}"
    title = f"Örlin {rng.randrange(10**8)}"
    direct = f"Spindle-{rng.randrange(10**8)}"
    labelled = f"Rill-{rng.randrange(10**8)}.md"

    def note(name):
        return f"---\ntype: insight\ntitle: {name}\n---\n\n# Heading\n\nValue {rng.randrange(10000)}.\n"

    pages = {
        f"{INSIGHTS}/{stem}.md": note(title),
        f"{INSIGHTS}/Label.md": note(labelled),
        f"{INSIGHTS}/Other.md": note(direct),
        f"Knowledge Base/{direct}.md": note("Overlapping name"),
    }
    names = [f"  {title.lower()} ", f"\t{stem} ", f" {stem}.md ", labelled, direct, f"{direct}.md"]
    shared = f"Thrum {rng.randrange(10**8)}"
    for index in range(7):
        stamp = f"2026-03-0{rng.randint(1, 4)}"
        pages[f"{INSIGHTS}/Part-{index}.md"] = (
            f"---\ntitle: {shared if index % 2 else shared.lower()}\ncreated: {stamp}\n---\n\nText.\n")
    copied = f"Vell-{rng.randrange(10**8)}"
    identity = UUID(int=rng.getrandbits(128), version=4)
    for index in range(2):
        pages[f"{INSIGHTS}/Set-{index}/{copied}.md"] = (
            f"---\ntype: insight\nevermatter_id: {identity}\ntitle: A copy\n---\n\nText.\n")
    ambiguous = [shared, copied, f"{copied}.md"]
    scalar = rng.randrange(10000, 99999)
    forms = {
        "Lines": note("Line endings").replace("\n", "\r\n"),
        "Mark": "\ufeff" + note("Marked"),
        "Empty": "---\n---\n\n# Empty\n",
        "Rule": "---\n\n# Section\n",
        "Date": note("2026-03-04"),
        "Number": note(scalar),
        "Decimal": note(f"{scalar}.125"),
        "Flag": note("true"),
    }
    pages.update({f"{INSIGHTS}/{stem}.md": text for stem, text in forms.items()})
    return pages, names + ambiguous + list(forms), direct, ambiguous


def test_page_names(vault_root, engine):  # noqa: F811
    seed, repeats = map(int, os.environ.get("EVERMATTER_PAGE_NAMES", "7817 1").split())
    rng = random.Random(seed)
    reader = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    reader.reopen_store(1)

    async def scenario():
        pages, names, direct, ambiguous = examples(rng)
        async with Client(server_module.build_server(require_auth=False)) as client:
            # An excluded page must leave exactly the reply it did before it existed.
            absent = {name: await python_read(client, {"page": name}) for name in names}
            writes = [vault.PlannedWrite(path=vault_root / path, content=text) for path, text in pages.items()]
            await asyncio.to_thread(
                media.on_store_thread, vault_root, lambda: vault.batch_atomic_write(writes, vault_root=vault_root))
            for path in pages:
                await derived(vault_root, path)

            async def compare(args, withheld=False):
                oracle = await python_read(client, args, current=vault_root)
                actual = await asyncio.to_thread(engine_read, reader, vault_root, args)
                if withheld:
                    assert (actual.status, actual.reason, actual.reply, actual.records) == (
                        "not_served", "governance", None, [])
                    assert oracle["error"]["code"] == "NOT_FOUND", (args, oracle)
                    reply = absent[args["page"]]
                else:
                    assert (actual.status, actual.reason) == ("served", None), (args, oracle)
                    if args["page"].strip() in ambiguous:
                        assert oracle["error"]["code"] == "AMBIGUOUS_REFERENCE"
                    else:
                        assert "error" not in oracle, (args, oracle)
                    reply = actual.reply
                assert json.dumps(reply) == json.dumps(oracle), (seed, args)

            for draw in range(repeats):
                rng.shuffle(names)
                for name in names:
                    for extra in ({}, HEADER, {"options": {"include_raw": True}}):
                        asked = name if not draw else " " * rng.randrange(1, 8) + name + " " * rng.randrange(8)
                        await compare({"page": asked, **extra})
            rules = kbdir.managed_root(vault_root) / access.ACCESS_FILENAME
            rules.write_text(f"excluded: [Notes, {direct}.md]\n", encoding="utf-8")
            for name in names:
                await compare({"page": name}, withheld=True)

    asyncio.run(scenario())
