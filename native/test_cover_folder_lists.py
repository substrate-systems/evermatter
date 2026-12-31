"""Compare read_page through Python and Rust when a folder holds an undecodable attachment name.

Run with PYTHONPATH=tests uv run python -m pytest -p conftest native/test_cover_folder_lists.py.
Set FOLDER_LIST_SEED and FOLDER_LIST_REQUESTS to extend the seeded run.
"""

from __future__ import annotations

import asyncio
import os
import random
import sys

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    HEADER,
    INSIGHTS,
    WITH_LINKS,
    derived,
    engine_read,
    python_read,
    same_reply,
    save,
    vault_root,
)

from evermatter import access, kbdir, read_engine_client
from evermatter import server as server_module

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux filenames can contain non-UTF-8 bytes")


def test_a_non_markdown_attachment_never_decides_a_page_lookup(vault_root, engine):  # noqa: F811
    seed = int(os.environ.get("FOLDER_LIST_SEED", "20261229"))
    requests = int(os.environ.get("FOLDER_LIST_REQUESTS", "24"))
    draw = random.Random(seed)
    _, socket_path = engine
    reader = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    reader.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            title = f"Veyran folio {draw.randrange(1 << 32):08x}"
            page = f"{INSIGHTS}/folio.md"
            shelf = f"{INSIGHTS}/shelf.md"
            save(vault_root, page, f"---\ntype: insight\ntitle: {title}\n---\n\nA measured leaf.\n")
            save(vault_root, shelf, f"---\ntype: insight\n---\n\nSee [[{title}]].\n")
            await derived(vault_root, page)
            await derived(vault_root, shelf)

            async def compare(args, *, current=None):
                oracle = await python_read(client, args, current=current)
                reply = await asyncio.to_thread(engine_read, reader, vault_root, args)
                same_reply(oracle, reply, f"seed {seed}, {args!r}")
                return oracle

            assert (await compare({"page": title}, current=vault_root))["path"] == page
            managed = kbdir.managed_root(vault_root)
            outside = vault_root / "Annexe"
            outside.mkdir()
            for step in range(requests):
                folder = draw.choice((outside, managed / "Notes", vault_root))
                stem = f"folio-{step}-{draw.randrange(1 << 32):08x}".encode()
                bad_byte = bytes([draw.randrange(128, 256)])
                suffix = draw.choice((b".png", b".PDF", b".md.zip", b".m" + bad_byte))
                attachment = os.path.join(os.fsencode(folder), stem + bad_byte + suffix)
                with open(attachment, "wb") as file:
                    file.write(b"invented attachment")
                try:
                    args, field, expected = draw.choice((
                        ({"page": title}, "path", page),
                        ({"page": title, **HEADER}, "title", title),
                        ({"page": shelf, **WITH_LINKS}, "path", shelf),
                    ))
                    assert (await compare(args))[field] == expected
                finally:
                    os.unlink(attachment)

            hidden = {"page": title}
            rules = managed / access.ACCESS_FILENAME
            rules.write_text("excluded: [Notes]\n", encoding="utf-8")
            try:
                baseline = await python_read(client, hidden)
                assert baseline["error"]
                attachment = os.path.join(os.fsencode(outside), b"hidden-\xff.png")
                with open(attachment, "wb") as file:
                    file.write(b"invented attachment")
                try:
                    refused = await asyncio.to_thread(engine_read, reader, vault_root, hidden)
                    assert (refused.status, refused.reason, refused.reply, refused.records) == (
                        "not_served", "governance", None, [],
                    )
                    assert await python_read(client, hidden) == baseline
                finally:
                    os.unlink(attachment)
            finally:
                rules.unlink()

    asyncio.run(scenario())
