"""Evidence for a journey with one test plan. Titles are exact labels supplied by the fixture."""

from __future__ import annotations

import datetime as dt
import json

from fastmcp import Client

from evermatter import agenda, planning_values, recall_summary


async def read_rows(client):
    """Use the live owner. The out-of-process collection reader would need the same store lease."""
    inventory = (await client.call_tool("query_plan_items", {})).structured_content
    if inventory["unreadable_manifests"] or any(inventory["truncated"].values()):
        raise ValueError("incomplete plan inventory")
    rows = []
    for plan in inventory["collections"]:
        result = (await client.call_tool("query_plan_items", {
            "collection": plan["collection_id"], "options": {"lifecycle": "all"},
        })).structured_content
        if result["truncated"]:
            raise ValueError("incomplete plan query")
        rows.extend({**row, "collection_id": plan["collection_id"]} for row in result["rows"])
    return rows


def today(vault):
    return agenda.local_day(vault, dt.datetime.now(dt.UTC)).today


async def read_live(server):
    async with Client({"mcpServers": {"exomem": server}}) as client:
        return await read_rows(client)


async def read_state(server, vault, day):
    rows = await read_live(server)
    return rows, snapshot(vault, rows, day)


def collection(vault, rows):
    """Every plan item as one collection for ``journey.record_rows``, each row with the class of its status."""
    values = planning_values.PlanningValues(vault)
    return {"semantic_profile": "planning", "fields": sorted({name for row in rows for name in row}),
            "rows": [{**row, "_classes": {"status": values.planning_class(row["status"])}} for row in rows]}


def snapshot(vault, rows, day):
    """Key each item by title and read its class, date offset and waiting flag from stored values."""
    values = planning_values.PlanningValues(vault)
    waiting = values.status_values(awaits=True)
    observed = {}
    for row in rows:
        title = row["title"]
        status = values.planning_class(row["status"])
        if status is None:
            raise ValueError("unclassified plan item")
        start = row.get("window_start")
        offset = (dt.date.fromisoformat(start) - day).days if start and start == row.get("window_end") else None
        observed[title] = [status, offset, row["status"] in waiting]
    return observed


def first_reply(calls, tool, turn, operation=None):
    """Read only the first matching call. A retry or a later query cannot repair this observation."""
    for call in calls:
        if call.get("turn") != turn or call["name"] != tool:
            continue
        if operation and (call.get("input") or {}).get("operation") != operation:
            continue
        if call.get("is_error") or call.get("result") is None:
            return None
        try:
            reply = json.loads(call["result"])
        except (TypeError, ValueError):
            return None
        return reply if isinstance(reply, dict) and "error" not in reply else None
    return None


def served(calls, expected):
    """Return a separate verdict for the first turn's actual agenda, independent of the model's answer."""
    reply = first_reply(calls, "recall_context", 1)
    packet = recall_summary.expand(reply or {})
    block = packet.get("agenda")
    evidence = {"served_context_id": packet.get("served_context_id"), "agenda": block}
    if not evidence["served_context_id"] or not isinstance(block, dict) or not block.get("available"):
        return None, evidence
    if block.get("cut") or block.get("unchecked") or not isinstance(block.get("counts"), dict):
        return None, evidence
    for part in agenda.PARTS:
        wanted = sorted(expected.get(part, []))
        if block["counts"].get(part, 0) != len(wanted):
            return False, evidence
        rows = block.get(part, [])
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("title"), str) for row in rows
        ):
            return None, evidence
        if sorted(row["title"] for row in rows) != wanted:
            return False, evidence
    return not block["counts"].get(agenda.ENDED, 0), evidence


def history(calls, rows, entry, vault):
    reply = first_reply(calls, "inspect_memory", entry["turn"], "plans.history")
    if not reply or reply.get("status") != "complete" or rows is None:
        return None, reply
    matches = [row for row in rows if row["title"] == entry["title"]]
    revisions = reply.get("revisions")
    if not isinstance(revisions, list):
        return None, reply
    if len(matches) != 1 or not revisions:
        return False, reply
    row = matches[0]
    if reply.get("collection_id") != row["collection_id"] or reply.get("item_key") != row["plan_id"]:
        return False, reply
    # History is newest first. Later edits can leave the completed status unchanged.
    values = planning_values.PlanningValues(vault)
    current = values.planning_class(row["status"])
    if current is None:
        return None, reply
    for revision in revisions:
        if not isinstance(revision, dict) or not isinstance(revision.get("prior"), dict):
            return None, reply
        prior = revision["prior"].get("values")
        if not isinstance(prior, dict):
            return None, reply
        previous = values.planning_class(prior.get("status"))
        if previous is None:
            return None, reply
        if previous != current:
            return (
                previous == entry["from"] and prior.get("title") == row["title"]
                and bool(revision.get("why"))
            ), reply
    return (None if reply.get("truncated") else False), reply
