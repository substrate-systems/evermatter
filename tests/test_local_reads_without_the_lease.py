"""Two open chats of one local vault read beside each other (make-vault-store-canonical, design D15).

Both cases run the real command and real stdio servers in an empty home.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time

import pytest
from test_local_store_lease import install  # noqa: F401
from test_vault_folder_moved_or_copied import COLLECTION, MANIFEST, _done
from test_vault_folder_without_a_server import _file_of

pytestmark = [pytest.mark.timeout(400),
              pytest.mark.skipif(sys.platform != "linux", reason="only a new vault on Linux brings its own coordinator")]


def test_reads_leave_the_lease_with_the_chat_that_holds_it(install):  # noqa: F811
    """Defect: every read took the lease over, so two chats that only read made each other wait on every request."""
    _done(install.command("init", "--vault", str(install.vault)))

    async def two_chats() -> None:
        async with install.chat("one") as one, install.chat("two") as two:
            await one.save("copper kettle")
            held = install.lease()
            assert held[0] is not None
            page = _file_of(install, "copper kettle")
            deadline = time.monotonic() + 30
            while page is None and time.monotonic() < deadline:
                await asyncio.sleep(0.2)
                page = _file_of(install, "copper kettle")
            for _ in range(3):
                shown = await two._call("read_page", {"page": str(page.relative_to(install.vault))})
                assert "is in the hall" in shown, shown[:900]
            await two.finds("copper kettle")
            assert install.lease() == held, "a read took the lease from the chat that holds it"
            await two.save("green lamp")
            assert install.lease()[0] not in (None, held[0]), "a save needs the lease, and asks for it"
            await one.finds("green lamp")

    asyncio.run(two_chats())


def test_a_chat_without_the_lease_reads_records_in_full(install):  # noqa: F811
    """A read of records proves its answer beside this process's own writer, so it asks for the lease.

    Without that it refused, and a search left the collection out.
    """
    _done(install.command("init", "--vault", str(install.vault)))
    _done(install.command("record_memory", "--action", "create", "--manifest-path", "Records/Garden/_collection.md",
                          "--manifest-text", MANIFEST, "--why", "start a log"))
    _done(install.command("record_memory", "--action", "append", "--collection", COLLECTION,
                          "--item", json.dumps({"title": "tomato bed"}), "--why", "a row"))

    async def two_chats() -> None:
        async with install.chat("one") as one, install.chat("two") as two:
            await one.save("copper kettle")
            held = install.lease()[0]
            found = await two._call("search_memory", {"query": "garden log"})
            assert "Garden log" in found.split('"next_action"')[0], found[:900]
            await one.save("green lamp")
            rows = await two._call("query_records", {"collection": COLLECTION})
            assert "tomato bed" in rows, rows[:900]
            assert install.lease()[0] not in (None, held)
            assert "tomato bed" in await one._call("query_records", {"collection": COLLECTION})

    asyncio.run(two_chats())
