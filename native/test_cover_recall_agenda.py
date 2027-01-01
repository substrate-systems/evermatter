"""Whole recall replies over old and unavailable agenda row storage."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import random
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
import test_recall_day_parity as day
import test_recall_parity as harness
from _public_call import public_call
from test_agenda import NOW, VISITS, VISITS_PATH, visits
from test_recall_parity import (  # noqa: F401
    built_engine,
    engine,
    packets,
    release,
    runtime_dir,
    vault_root,
)
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_page_parity import call
from test_search_parity import serving, settled

from evermatter import agenda, episode_nudge, read_door_recall, time_zone_setting
from evermatter.collection_store import capability, connection, typed_storage

TITLE = "Glass Buoy Calibration"
ROW = "Asterbank Prism"
SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FAW"


def _store(root, pick, monkeypatch, missing_layout):
    migrate = typed_storage.migrate_batch

    def legacy(conn, collection, fields, **options):
        return migrate(conn, collection, fields, **{**options, "encoding": typed_storage.TYPED_V1})

    if not missing_layout:
        monkeypatch.setattr(typed_storage, "migrate_batch", legacy)
    text = visits().replace("title: Visits", f"title: {TITLE}")
    day._write(root, "record_memory", action="create", manifest_path=VISITS_PATH, manifest_text=text)
    day._write(root, "record_memory", action="append", collection=VISITS,
               item={"title": ROW, "begins": NOW.isoformat()})
    for number in range(9):
        at = NOW + dt.timedelta(days=number - 2, hours=pick.randrange(-12, 12))
        item = {"title": f'Gauge {number} · "beam"', "begins": at.isoformat()}
        if number % 2:
            item["finishes"] = (at + dt.timedelta(days=2)).date().isoformat()
        if number % 3 == 2:
            item["phase"] = "cancelled"
        day._write(root, "record_memory", action="append", collection=VISITS, item=item)
    expected = typed_storage.TYPED_V2 if missing_layout else typed_storage.TYPED_V1
    with closing(connection.open_reader(connection.store_path(root))) as conn:
        assert typed_storage.collection_encoding(conn, VISITS) == expected


def _requests(pick, monkeypatch, count):
    for number in range(count):
        now = NOW if number == 0 else NOW + dt.timedelta(hours=pick.randrange(-48, 96))
        zone = "Etc/UTC" if number == 0 else pick.choice(("Etc/UTC", "Asia/Kathmandu", "America/St_Johns"))
        monkeypatch.setattr(agenda, "_now", lambda now=now: now)
        found = SimpleNamespace(name=zone, why=None)
        monkeypatch.setattr(time_zone_setting, "current", lambda _root, found=found: found)
        chars = 12_000 if number == 0 else pick.choice((1800, 3200, 8000, 12_000))
        yield {"turn": f"What is due at the Plumegear Dock? Check {number}.", "max_chars": chars}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("missing_layout", [False, True], ids=["legacy", "missing-layout"])
def test_recall_covers_typed_agenda(vault_root, engine, tmp_path, packets, monkeypatch, missing_layout):  # noqa: F811
    pick = random.Random(int(os.environ.get("EVERMATTER_AGENDA_SEED", "613")))
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})

    async def filled():
        async with serving() as client:
            saved = await call(client, "create_note", {
                "title": "Plumegear Dock", "type": "insight", "unlinked_reason": "standalone",
                "content": "The platform needs oil.\n\n## Observations\n- [finding] The platform is wood #dock",
            })
            await settled(vault_root, [saved["path"]])
            await asyncio.to_thread(_store, vault_root, pick, monkeypatch, missing_layout)
            await asyncio.to_thread(harness.published, vault_root)
            await asyncio.to_thread(day._known, vault_root)

    asyncio.run(filled())
    if missing_layout:
        # The intact date index is what would send these chosen rows to the layout reader on the base.
        with closing(sqlite3.connect(connection.store_path(vault_root))) as conn, conn:
            assert conn.execute("SELECT ready FROM item_date_state WHERE collection_id=?", (VISITS,)).fetchone() == (1,)
            assert conn.execute(
                "UPDATE typed_encoding_mappings SET state='retired' WHERE collection_id=? AND state='ready'", (VISITS,),
            ).rowcount == 1

    async def withheld(client, engine_client):
        from evermatter.governance import connector_boundary

        args = {"turn": "What appointments are due?", "max_chars": 12_000}
        served = await asyncio.to_thread(harness.engine_recall, engine_client, vault_root, args)
        assert served.served, served.reason
        assert any(record["path"] == VISITS_PATH for record in served.records)

        scopes = vault_root / "Knowledge Base/_Governance/scopes"
        scopes.mkdir(parents=True, exist_ok=True)
        (scopes / "calibration.yaml").write_text(
            f'governance_version: 1\nid: {SCOPE}\npaths: ["Records/Visits/**"]\n', encoding="utf-8",
        )
        with monkeypatch.context() as limited:
            limited.setattr(connector_boundary, "ceiling", lambda *_, **__: connector_boundary.Ceiling(frozenset({SCOPE})))
            refused = await asyncio.to_thread(harness.engine_recall, engine_client, vault_root, args)
            assert (refused.reason, refused.reply) == ("connector_boundary", None)
            assert VISITS_PATH in await asyncio.to_thread(read_door_recall.withheld, vault_root, served, args)
            packets.clear()
            episode_nudge.reset_state()
            response = await client.call_tool(*public_call("recall_context", args), raise_on_error=False)
            assert not response.is_error, response
            [kept] = packets
            packet = kept["packet"]
            assert packet["agenda"] == {
                "available": False,
                "reason": "The connector's access ceiling withholds the owner's plans and records from this connection.",
            }
            assert all(hidden not in harness.compact(packet) for hidden in (TITLE, ROW, VISITS_PATH))

    count = 1 if missing_layout else int(os.environ.get("EVERMATTER_AGENDA_ROUNDS", "16"))
    compared = harness.same_parts(
        vault_root, engine, tmp_path, packets, {}, _requests(pick, monkeypatch, count), then=withheld,
    )
    block = compared[0]["agenda"]
    if missing_layout:
        assert block["unchecked"]["unavailable"] == [VISITS]
        assert ROW not in harness.compact(block)
    else:
        assert ROW in harness.compact(block)
