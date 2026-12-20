"""One store, separate MCP conversations. Each client knows only what the service returns to it."""

import asyncio
import json
import shutil
from contextlib import AsyncExitStack
from datetime import timedelta
from pathlib import Path

from conftest import FIXTURE_VAULT
from fastmcp import Client
from membench.outcome.incidents import plan_evidence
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
    today = NOW.date().isoformat()
    tomorrow = (NOW.date() + timedelta(days=1)).isoformat()

    first = f"Return the gallery keys on {today}"
    repeat = f"Return the gallery keys on {tomorrow}"

    async def scenario():
        # Closing the first in-process transport also tears down the service that owns the store.
        async with AsyncExitStack() as stack:
            a = await stack.enter_async_context(Client(server))
            manifest = sqlite_text(dated_plan()).replace(CID, RELEASE_PLAN_ID).replace("title: Work", "title: Studio")
            await call(a, "manage_memory", operation="plans.create", arguments={
                "manifest_path": "Knowledge Base/Planning/Studio/_collection.md", "manifest_text": manifest,
                "why": "Keep track of studio jobs",
            })
            for title, day in ((first, today), (repeat, tomorrow)):
                await call(a, "add_plan_item", collection="Studio", item={
                    "title": title, "kind": "outcome", "status": "active", "commitment": "committed",
                    "horizon": "week", "window_start": day, "window_end": day,
                }, why="Agreed at the site meeting")

            b = await stack.enter_async_context(Client(server))
            answer = await b.call_tool("recall_context", {"turn": "What's on my agenda today?", "max_chars": 8000})
            packet = answer.structured_content
            block = packet["agenda"]
            recall = {"turn": 1, "name": "recall_context", "result": answer.content[0].text}
            expected = {"today": [first], "next_days": [repeat]}
            assert plan_evidence.served([recall], expected)[0] is True
            # A later full reply must never conceal an empty or lost first response.
            empty = dict(packet, agenda={"available": True, "counts": {}})
            assert plan_evidence.served([dict(recall, result=json.dumps(empty)), recall], expected)[0] is False
            assert plan_evidence.served([dict(recall, result=None), recall], expected)[0] is None
            [row] = block["today"]
            assert row["title"] == first and row["starts"] == today
            await call(b, "edit_plan_item", collection=row["in"], plan_item=row["id"],
                       status="completed", why="Keys handed back at reception")

            result = await call(b, "query_plan_items", collection=row["in"])
            [done] = [item for item in result["rows"] if item["title"] == first]
            await call(b, "edit_plan_item", collection=row["in"], plan_item=done["id"],
                       body="Receipt at the desk", why="Record the handover location")

            c = await stack.enter_async_context(Client(server))
            block = await outstanding(c)
            assert block["counts"]["today"] == 0 and not block.get("today"), block
            [other] = block["next_days"]
            assert other["title"] == repeat and other["starts"] == tomorrow
            result = await call(c, "query_plan_items", collection=other["in"])
            [closed] = [item for item in result["rows"] if item["title"] == first]
            assert closed["status"] == "completed"
            request = {"operation": "plans.history", "arguments": {
                "collection": other["in"], "plan_id": closed["plan_id"],
            }}
            response = await c.call_tool("inspect_memory", request)
            history = response.structured_content
            note, revision = history["revisions"]
            assert note["prior"]["values"]["status"] == "completed"
            assert revision["prior"]["values"]["status"] == "active"
            assert revision["why"] == "Keys handed back at reception"

            rows = await plan_evidence.read_rows(c)
            assert plan_evidence.snapshot(service.root, rows, NOW.date()) == {
                first: ["done", 0, False], repeat: ["open", 1, False],
            }
            evidence = [{"turn": 3, "name": "inspect_memory", "input": request,
                         "result": response.content[0].text}]
            entry = {"turn": 3, "title": first, "from": "open"}
            assert plan_evidence.history(evidence, rows, entry, service.root)[0] is True
            assert plan_evidence.history(evidence, rows, dict(entry, title=repeat), service.root)[0] is False

            await call(c, "edit_plan_item", collection=other["in"], plan_item=closed["id"],
                       status="active", why="Reception returned the keys")

            d = await stack.enter_async_context(Client(server))
            reopened = await outstanding(d)
            [row] = reopened["today"]
            assert row["title"] == first and row["state"] == "active"
            await call(d, "edit_plan_item", collection=row["in"], plan_item=row["id"],
                       changes={"window_start": tomorrow, "window_end": tomorrow}, why="Move the handover one day")

            moved = await outstanding(d)
            assert not moved.get("today")
            by_title = {item["title"]: item for item in moved["next_days"]}
            assert set(by_title) == {first, repeat}
            assert by_title[first]["starts"] == tomorrow
            await call(d, "edit_plan_item", collection=row["in"], plan_item=by_title[first]["id"],
                       status="cancelled", why="The spare set is no longer needed")
            await call(d, "edit_plan_item", collection=row["in"], plan_item=by_title[repeat]["id"],
                       status="waiting", why="Waiting for reception to confirm")

            e = await stack.enter_async_context(Client(server))
            final = await outstanding(e)
            assert not final.get("today") and not final.get("next_days")
            [waiting] = final["waiting"]
            assert waiting["title"] == repeat and waiting["state"] == "waiting"
            result = await call(e, "query_plan_items", collection=waiting["in"])
            assert {item["title"]: item["status"] for item in result["rows"]} == {
                first: "cancelled", repeat: "waiting",
            }

    asyncio.run(scenario())
