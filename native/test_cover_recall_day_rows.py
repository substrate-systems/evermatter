"""Whole recall replies for the collection shapes that reach the dated row reader."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import random
from types import SimpleNamespace

import pytest
from _public_call import public_call
from test_recall_day_parity import _indexes_follow, _known, _LaterDay, _write
from test_recall_parity import (
    at_one_time,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    difference,
    engine,  # noqa: F401
    engine_recall,
    indexed,
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    unread,
    vault_root,  # noqa: F401
    warmed,
)
from test_search_parity import serving

from evermatter import access, due_state, episode_nudge, read_engine_client, record_currency, records_digest
from evermatter.cli_ops import OpError
from evermatter.collection_store import capability
from evermatter.governance.principal import owner_principal, request_scope


def _collection(root, pick, number, shape):
    title = f"Fallowglass book {number}"
    collection = f"9e5e9f02-5c0c-45e0-8d3e-{number:012x}"
    path = f"Knowledge Base/Records/{title}/_collection.md"
    fields = {"z_label": {"type": "string", "required": True}, "observed": {"type": "date"},
              "width": {"type": "number"}, "a_checked": {"type": "boolean"}}
    presentation = ""
    if shape == "dotted":
        fields.update({"width.mm": {"type": "number"}, "unlisted.note": {"type": "string"}})
    if shape == "system":
        # Declared first, so that the limit of shown fields cannot be what leaves it out.
        fields = {"record_id": {"type": "string"}, **fields}
    if shape == "table":
        fields["samples"] = {"type": "array", "items": {"type": "object"}}
        presentation = ("record_presentation:\n  version: 1\n  summary: [z_label]\n  tables:\n"
                        "    - field: samples\n      label: Samples\n      columns:\n"
                        "        - {field: note, type: string}\n")
    if shape == "inline_schema":
        schema = "item_schema: " + json.dumps({"natural_key": ["z_label"], "fields": fields}) + "\n"
    else:
        schema = "item_schema:\n  natural_key: [z_label]\n"
        if shape == "inline_fields":
            schema += "  fields: " + json.dumps(fields) + "\n"
        else:
            schema += "  fields:\n" + "".join(f"    {name}: {json.dumps(spec)}\n" for name, spec in fields.items())
    text = (f"---\ntype: collection\nexomem_id: {collection}\ntitle: {title}\n"
            "semantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: active\n"
            "storage: {strategy: sqlite, source: Items, format_version: 1}\n"
            "indexes:\n  latest: {keys: [{field: observed, direction: desc}]}\n"
            f"{presentation}{schema}---\n")
    _write(root, "record_memory", action="create", manifest_path=path, manifest_text=text)
    for position in range(3):
        row = {"z_label": f"tray {position}", "width": pick.uniform(0, 60), "a_checked": bool(position % 2)}
        if position != 2:
            row["observed"] = f"2030-02-{pick.randrange(10, 22):02d}"
        if shape == "dotted":
            row.update({"width.mm": round(row["width"] * 1000), "unlisted.note": "a sample note"})
        if shape == "table":
            row["samples"] = [{"note": "inside the table"}]
        if shape == "system":
            # A manifest may declare the name, but no row can hold a value under it.
            with pytest.raises(OpError, match="RESERVED_RECORD_FIELD"):
                _write(root, "record_memory", action="append", collection=collection, item={**row, "record_id": "mark"})
        _write(root, "record_memory", action="append", collection=collection, item=row)
    shown = ("observed", "width", "a_checked")
    if shape == "dotted":
        shown += ("width.mm",)
    return title, shown


DRAWS = int(os.environ.get("EVERMATTER_DAY_ROWS_DRAWS", "2"))


async def _python(client, packets, args):  # noqa: F811
    packets.clear()
    episode_nudge.reset_state()
    reply = await client.call_tool(*public_call("recall_context", args), raise_on_error=False)
    assert not reply.is_error
    [kept] = packets
    return kept["packet"]


async def _withheld(root, titles, client, engine_client, packets):  # noqa: F811
    rules = access.access_config_path(root)
    rules.write_text("excluded: " + json.dumps([f"Records/{title}" for title in titles]), encoding="utf-8")
    try:
        for title in titles:
            args = {"turn": title, "max_chars": 8000}
            packet = await _python(client, packets, args)
            assert all(entry["collection"]["title"] != title
                       for entry in packet.get("records", {}).get("entries", ()))
            assert f"Records/{title}/_collection.md" not in json.dumps(packet)
            assert "tray 0" not in json.dumps(packet)
            answer = await asyncio.to_thread(engine_recall, engine_client, root, args)
            assert (answer.status, answer.reason, answer.records) == ("not_served", "governance", [])
    finally:
        rules.unlink()


@pytest.mark.timeout(60 if DRAWS <= 2 else 900)
@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_dated_rows_in_authored_schemas(vault_root, engine, monkeypatch, packets):  # noqa: F811
    seed = int(os.environ.get("EVERMATTER_DAY_ROWS_SEED", "687911"))
    pick = random.Random(seed)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    _indexes_follow(monkeypatch)
    monkeypatch.setattr(records_digest, "dt", SimpleNamespace(datetime=_LaterDay, UTC=dt.UTC))
    monkeypatch.setattr(record_currency, "_now", lambda: _LaterDay.now(dt.UTC))
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)

    async def compare():
        async with serving() as client:
            collections = await asyncio.to_thread(lambda: dict(
                _collection(vault_root, pick, number, shape)
                for number, shape in enumerate(("inline_schema", "inline_fields", "table", "dotted", "system"), 1)
            ))
            await asyncio.to_thread(_known, vault_root)
            await asyncio.to_thread(due_state.reconcile, vault_root)
            await asyncio.to_thread(indexed, vault_root)
            await asyncio.to_thread(warmed, vault_root)
            refused = {}
            turns = [(title, pick.randrange(3500, 8001)) for title in collections for _ in range(DRAWS)]
            pick.shuffle(turns)
            for title, room in turns:
                args = {"turn": f"What is in {title}?", "max_chars": room}
                for _ in range(10):
                    packet = await _python(client, packets, args)
                    if not unread(packet) and "request_budget" not in packet:
                        break
                    await asyncio.sleep(0.1)
                assert not unread(packet) and "request_budget" not in packet, packet
                [entry] = [entry for entry in packet["records"]["entries"] if entry["collection"]["title"] == title]
                assert entry["rows"]
                assert tuple(entry["rows"][0]["values"]) == collections[title]
                for _ in range(50):
                    answer = await asyncio.to_thread(engine_recall, engine_client, vault_root, args)
                    if answer.reason != "warming":
                        break
                    await asyncio.sleep(0.1)
                if answer.status != "served":
                    refused[title] = answer.reason
                    continue
                assert not difference(packet, at_one_time(packet, answer.reply)), difference(packet, answer.reply)
            assert not refused, refused
            await _withheld(vault_root, collections, client, engine_client, packets)

    with request_scope(owner_principal(surface="mcp")):
        asyncio.run(compare())
