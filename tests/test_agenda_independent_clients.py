"""One store, separate MCP conversations. Each client knows only what the service returns to it."""

import asyncio
import shutil
from contextlib import AsyncExitStack
from datetime import timedelta
from pathlib import Path

from conftest import FIXTURE_VAULT
from fastmcp import Client
from test_agenda import NOW, dated_plan
from test_collection_store_service import RELEASE_PLAN_ID
from test_collection_store_service import service as service
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID
from test_single_purpose_tools_mcp import _call
from test_write_intake import _mcp_server

from evermatter import agenda


async def call(client, tool, **args):
    reply = await _call(client, tool, args)
    assert "error" not in reply and not reply.get("is_error"), str(reply)
    return reply


async def outstanding(client):
    packet = await call(client, "recall_context", turn="What's on my agenda today?", max_chars=8000)
    assert packet.get("served_context_id"), packet.keys()
    block = packet["agenda"]
    assert block["available"] and not block.get("cut"), block
    return block


def test_a_fresh_client_can_finish_a_dated_item_and_another_can_verify_its_history(service, monkeypatch, tmp_path):
    """A closed item can fall off an agenda because the entire plan vanished or its rows stopped indexing."""
    schema = Path("Knowledge Base/_Schema")
    shutil.copytree(FIXTURE_VAULT / schema, service.root / schema, dirs_exist_ok=True)
    monkeypatch.setattr(agenda, "_now", lambda: NOW)
    server = _mcp_server(monkeypatch, tmp_path)
    plan = "Studio"
    today = NOW.date().isoformat()
    tomorrow = (NOW.date() + timedelta(days=1)).isoformat()

    async def scenario():
        async with AsyncExitStack() as stack:
            a = await stack.enter_async_context(Client(server))
            manifest = sqlite_text(dated_plan()).replace(CID, RELEASE_PLAN_ID).replace("title: Work", "title: Studio")
            await call(a, "manage_memory", operation="plans.create", arguments={
                "manifest_path": "Knowledge Base/Planning/Studio/_collection.md", "manifest_text": manifest,
                "why": "Keep track of studio jobs",
            })
            for title, day in (("Return the gallery keys", today), ("Inspect the lift", tomorrow)):
                await call(a, "add_plan_item", collection=plan, item={
                    "title": title, "kind": "outcome", "status": "active", "commitment": "committed",
                    "horizon": "week", "window_start": day, "window_end": day,
                }, why="Agreed at the site meeting")

            b = await stack.enter_async_context(Client(server))
            block = await outstanding(b)
            [row] = block["today"]
            assert row["title"] == "Return the gallery keys" and row["starts"] == today
            await call(b, "edit_plan_item", collection=row["in"], plan_item=row["id"],
                       status="completed", why="Keys handed back at reception")

            c = await stack.enter_async_context(Client(server))
            block = await outstanding(c)
            assert block["counts"]["today"] == 0 and not block.get("today"), block
            [other] = block["next_days"]
            assert other["title"] == "Inspect the lift"
            result = await call(c, "query_plan_items", collection=other["in"])
            [closed] = [item for item in result["rows"] if item["title"] == "Return the gallery keys"]
            assert closed["status"] == "completed"
            history = await call(c, "inspect_memory", operation="plans.history", arguments={
                "collection": other["in"], "plan_id": closed["plan_id"],
            })
            [revision] = history["revisions"]
            assert revision["prior"]["values"]["status"] == "active"
            assert revision["why"] == "Keys handed back at reception"

    asyncio.run(scenario())
