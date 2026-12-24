"""Inspect one collection through Python and through the built read engine at one store revision, and compare the
replies.

Python is the oracle: an inspection that the engine serves is Python's reply byte for byte, and one that it does not
port is refused by its named reason. An agent takes the guards of its next save from this reply.

``PYTHONPATH=tests pytest -p conftest native/test_collection_inspect_parity.py``
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import functools
import json
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing
from pathlib import Path

import pytest
import test_read_page_parity
from _public_call import public_call
from fastmcp import Client
from test_collection_claims import _write_observation
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_query_records_parity import (
    CID,
    FILED,
    HARBOR,
    LINKED,
    LINKS,
    PILOTS,
    PUBLIC,
    VESSELS,
    WORKS,
    collection,
    import_files,
    published,
    revise,
    written,
)
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import call, engine_read, save, vault_root  # noqa: F401

from evermatter import capabilities, read_engine_client, read_engine_collection_state, records
from evermatter import server as server_module
from evermatter.collection_store import connection, preview
from evermatter.collection_store import runtime as store_runtime
from evermatter.vault_store import mode

pytestmark = pytest.mark.timeout(400)

GARDEN = "00000000-0000-4000-8000-000000000011"
SHEDS = "00000000-0000-4000-8000-000000000012"
SOWING = "00000000-0000-4000-8000-000000000013"

#: A register with no declaration beside its fields, which come out of alphabetical order.
PLANTS = f"""---
type: collection
exomem_id: {GARDEN}
title: Garden plants
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [plant]
  fields:
    plant: {{type: string, required: true}}
    bed: {{type: string}}
    height: {{type: number}}
    planted: {{type: date}}
    kind: {{type: enum, enum: [shrub, herb]}}
---
"""

#: A register that names the plants, so that an inspection of the plants tells of it.
SHED = PLANTS.replace(GARDEN, SHEDS).replace("Garden plants", "Sheds").replace("natural_key: [plant]", "natural_key: [shed]").replace(
    "    plant: {type: string, required: true}\n",
    f"    shed: {{type: string, required: true}}\n    grows: {{type: string, references: {{collection: {GARDEN}}}}}\n")

#: A plan, which its own tool shows with fewer members.
PLAN = (PLANTS.split("item_schema:")[0].replace(GARDEN, SOWING).replace("Garden plants", "Sowing").replace(
    "semantic_profile: records", "semantic_profile: planning") + """item_schema:
  natural_key: [title]
  fields:
    title: {type: string, required: true}
    kind: {type: string}
    status: {type: string}
---
""")

BEDS = "Knowledge Base/Records/Garden plants/_collection.md"
SHED_PATH = "Knowledge Base/Records/Sheds/_collection.md"
PLAN_PATH = "Knowledge Base/Planning/Sowing/_collection.md"

ROWS = [
    {"plant": "Yarrow", "bed": "north", "height": 0.5, "planted": "2026-01-02", "kind": "herb"},
    {"plant": "aster", "bed": "east"},
    {"plant": "\u00c9pic\u00e9a", "height": 12, "kind": "shrub"},
]


def with_keys(manifest: str, keys: str) -> str:
    return manifest.replace("lifecycle: active\n", f"lifecycle: active\n{keys}")


def engine_inspect(engine_client, root: Path, args: dict, *, profile="records", change=lambda state: state, digests=None, **frame):
    with capabilities.active_surface(PUBLIC):
        state = read_engine_collection_state.collection_frame_state(root, args, profile=profile, pending_saves=0)

    def governed(sent: dict) -> dict:
        return {**sent, "governance": read_engine_client.governance_digest(root)}

    return engine_read(
        engine_client, root, args, "collection", state=lambda sent: {**sent, "collection": change(state)},
        digests=digests or governed, **frame)


async def python_inspect(client, args: dict, profile: str = "records") -> dict:
    tool = {"records": "record_memory", "planning": "plan_memory"}[profile]
    result = await client.call_tool(*public_call(tool, args), raise_on_error=False)
    if result.structured_content is None:
        return {"error": result.content[0].text}
    return {key: value for key, value in result.structured_content.items() if key not in ("store", "reporting_detail")}


def finished(reply: dict, oracle: dict) -> dict:
    """The leaf's reply as the server finishes it: after the leaf, the server spells the one route that the reply holds by
    the names of its public tools (`capabilities.project_call_routes`), for the engine's reply as for Python's."""
    reply = json.loads(json.dumps(reply))
    route, spelled = reply["field_release_basis"]["release"], oracle["field_release_basis"]["release"]
    assert route.pop("tool") == "govern_memory" and spelled["tools"]
    route["tools"] = spelled["tools"]
    return reply


def same_bytes(oracle: dict, served, shape) -> None:
    assert (served.status, served.reason, served.intents) == ("served", None, []), (shape, oracle)
    assert json.dumps(finished(served.reply, oracle)) == json.dumps(oracle), shape


class Inspector:
    """One inspection put to Python and to the engine."""

    def __init__(self, client, engine_client, root: Path):
        self.client, self.engine_client, self.root = client, engine_client, root

    async def engine(self, args: dict, **frame):
        return await asyncio.to_thread(engine_inspect, self.engine_client, self.root, args, **frame)

    async def compare(self, collection: str, shape: str, profile: str = "records") -> dict:
        args = {"action": "inspect", "collection": collection}
        oracle = await python_inspect(self.client, args, profile)
        assert not oracle.get("error"), (shape, oracle)
        served = await self.engine(args, profile=profile)
        same_bytes(oracle, served, shape)
        assert collection_of(oracle) in {record["unit"] for record in served.records}, "the door decides the manifest again"
        return oracle

    async def refusal(self, collection: str, profile: str = "records", **frame) -> str | None:
        """The reason of the engine's refusal. An answer of the engine must be Python's."""
        args = {"action": "inspect", "collection": collection}
        served = await self.engine(args, profile=profile, **frame)
        if served.status != "served":
            assert served.reply is None
            return served.reason
        same_bytes(await python_inspect(self.client, args, profile), served, collection)
        return None


def collection_of(reply: dict) -> str:
    return reply["contract"]["collection_id"]


def pending_views(root: Path) -> int:
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
        return store.execute("SELECT count(*) FROM projection_state WHERE state='pending'").fetchone()[0]


async def shown(root: Path) -> None:
    """Wait until every view of the collections is published."""
    await published(root)
    async with asyncio.timeout(120):
        while await asyncio.to_thread(pending_views, root) or await asyncio.to_thread(mode.projections_queued, root):
            await asyncio.sleep(0.1)


async def built(root: Path) -> None:
    """Wait until every index of links is built. Until then the engine leaves their counts to Python."""
    def missing() -> int:
        with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
            built, = store.execute("SELECT count(*) FROM item_reference_state WHERE ready").fetchone()
            return 4 - built

    async with asyncio.timeout(120):
        while await asyncio.to_thread(missing):
            await asyncio.sleep(0.1)


@pytest.fixture
def ask(vault_root, engine):  # noqa: F811
    """Run ``scenario(client, inspector)`` against a server on the vault and an engine beside it."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    async def run(scenario):
        async with Client(server_module.build_server(require_auth=False)) as client:
            await scenario(client, Inspector(client, engine_client, vault_root))

    return lambda scenario: asyncio.run(run(scenario))


@contextlib.contextmanager
def started(release):  # noqa: F811
    """A client of an engine that was just started."""
    with tempfile.TemporaryDirectory() as folder:
        socket_path = Path(folder) / read_engine_client.SOCKET_NAME
        process = subprocess.Popen(
            [read_engine_client.engine_binary(release), "--socket", socket_path, "--memory-grant-bytes", "1", "--watch-stdin"],
            stdin=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 30
            while not socket_path.exists():
                assert process.poll() is None and time.monotonic() < deadline, "the engine did not start"
                time.sleep(0.01)
            fresh = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
            fresh.reopen_store(1)
            yield fresh
        finally:
            process.stdin.close()
            process.wait(timeout=30)


async def saved(client, path: str, row: dict) -> None:
    await call(client, "record_memory", {"action": "append", "collection": path, "item": row, "why": "Register a row"})


def test_an_inspection_of_one_collection_is_pythons_inspection(ask, vault_root):  # noqa: F811
    async def scenario(client, inspector):
        await collection(client, BEDS, PLANTS, [])
        await shown(vault_root)
        empty = await inspector.compare(GARDEN, "no row")
        assert empty["coverage"]["committed"] == 0
        for count, row in enumerate(ROWS, 1):
            await saved(client, BEDS, row)
            await shown(vault_root)
            reply = await inspector.compare(GARDEN, f"{count} rows, on an engine that proved the ones before")
            assert reply["coverage"]["committed"] == count and reply["snapshot"] != empty["snapshot"]
        for named in (GARDEN, f"evermatter://memory/{GARDEN}", BEDS, "Garden plants", "  GARDEN plants "):
            await inspector.compare(named, named)
        # The guards of the engine's own reply admit the next save.
        args = {"action": "inspect", "collection": GARDEN}
        guards = (await inspector.engine(args)).reply["lifecycle_guards"]
        await call(client, "record_memory", {
            "action": "revise", "collection": BEDS, "why": "Tell where the plants stand", **guards,
            "manifest_text": PLANTS.replace("    height:", "    spot: {type: string}\n    height:")})
        await shown(vault_root)
        revised = await inspector.compare(GARDEN, "a revised manifest")
        assert "spot" in revised["field_release_basis"]["fields"]
        # Another collection is written last, so the store's chain ends in a transaction of that one.
        await collection(client, WORKS, HARBOR, VESSELS[:2])
        await shown(vault_root)
        await inspector.compare(GARDEN, "another collection was written last")
        await inspector.compare(CID, "the one that was written last")

    ask(scenario)


VIEWS = """views:
  tall:
    query: {filters: [{column: height, op: gte, value: 1.5}, {column: kind, value: shrub}], columns: [plant, height]}
    sort: [height, desc]
  by bed:
    query: {filters: {bed: north}, sort_by: planted, descending: false, limit: 5, aggregate: count}
  bound:
    query: {columns: [plant], date_column: planted, date_from: "2026-01-01", date_to: "2026-02-01"}
    source_snapshot: "%s"
  engine:
    query: {version: 1, select: [plant, bed], order_by: [{field: plant}]}
""" % ("0" * 64)

RECIPES = """record_presentation:
  version: 1
  summary: [{field: bed}]
  tables:
    - {field: visits, label: Visits, columns: [{field: day, label: Day, type: string}]}
"""


async def declared(client, inspector, keys: str, shape: str, manifest: str = PLANTS) -> dict:
    """Give the register other declarations, then compare."""
    await revise(client, BEDS, with_keys(manifest, keys))
    await shown(inspector.root)
    return await inspector.compare(GARDEN, shape)


def test_each_declaration_of_a_manifest_shows_as_python_shows_it(ask, vault_root):  # noqa: F811
    async def scenario(client, inspector):
        await collection(client, BEDS, PLANTS, ROWS[:2])
        claims = await declared(client, inspector, "claims:\n  terms: [beds, plants]\n", "claims")
        assert claims["contract"]["claims"] and claims["coverage"]["state"] == "unknown"
        views = await declared(client, inspector, VIEWS, "saved views")
        assert [view["name"] for view in views["saved_views"]] == ["tall", "by bed", "bound"]
        assert [found["code"] for found in views["diagnostics"]] == ["STALE_SAVED_VIEW", "SAVED_VIEW_UNAVAILABLE"]
        await revise(client, BEDS, PLANTS)
        await call(client, "record_memory", {
            "action": "save_view", "collection": BEDS, "name": "zones", "description": "Plants for each bed",
            "sql": f'SELECT bed, count(*) AS n FROM "ref:{GARDEN}" GROUP BY bed'})
        await shown(vault_root)
        sql = await inspector.compare(GARDEN, "a view in SQL")
        assert sql["sql_views"][0]["relation"].endswith(GARDEN) and sql["saved_views"] == []
        visits = PLANTS.replace("    height:", (
            "    visits:\n      type: array\n      items: {type: object, properties: {day: {type: string}}}\n    height:"))
        recipes = await declared(client, inspector, RECIPES, "recipes that the summary mode ignores", visits)
        assert recipes["diagnostics"][0]["code"] == "SUMMARY_IGNORES_ITEM_RECIPES"

        for shape, keys in {
            "a template": "templates:\n  - {path: Knowledge Base/Templates/plant.md}\n",
            "a capture method": "capture: {method: Knowledge Base/Notes/How to log a plant.md}\n",
        }.items():
            await revise(client, BEDS, with_keys(PLANTS, keys))
            await shown(vault_root)
            assert await inspector.refusal(GARDEN) == "collection_shape", shape

    ask(scenario)


def test_changed_and_retracted_rows_leave_a_history_that_both_prove(ask, vault_root, release):  # noqa: F811
    async def scenario(client, inspector):
        await collection(client, BEDS, PLANTS, ROWS)
        # At once, while the views of the save wait: Python's reply, or a refusal for the page of the history.
        soon = {await inspector.refusal(GARDEN)}
        await shown(vault_root)
        found = await client.call_tool("query_records", {"collection": GARDEN, "options": {"detail": "full"}})
        first, second = [row["id"] for row in found.structured_content["rows"]][:2]
        for action, args in (
            ("update", {"item_id": first, "changes": {"bed": "west", "height": 2.25}}),
            ("retract", {"item_id": second}),
        ):
            await call(client, "record_memory", {"action": action, "collection": BEDS, "why": "The bed was dug over", **args})
            soon.add(await inspector.refusal(GARDEN))
            await shown(vault_root)
            reply = await inspector.compare(GARDEN, action)
        assert soon <= {None, "collection_shape", "due_state_behind"}, soon
        assert reply["coverage"]["committed"] == len(ROWS) - 1
        with started(release) as fresh:
            args = {"action": "inspect", "collection": GARDEN}
            same_bytes(await python_inspect(client, args),
                       await asyncio.to_thread(engine_inspect, fresh, vault_root, args), "an engine without a proof")

    ask(scenario)


def test_a_collection_with_a_file_for_each_row_is_left_to_python(ask, vault_root, monkeypatch):  # noqa: F811
    async def scenario(client, inspector):
        # The store keeps the files of a collection that it took in, but it creates no such collection.
        monkeypatch.setattr(records, "require_store_storage", lambda _manifest: None)
        await collection(client, WORKS, FILED, [{**row, "tons": 1.5} for row in VESSELS[:1]])
        assert await inspector.refusal(WORKS) == "name_unresolved", "the store does not have it yet"
        await written(vault_root)
        await asyncio.to_thread(import_files, vault_root)
        assert await inspector.refusal(CID) == "collection_shape"

    ask(scenario)


def test_both_layouts_of_a_vault_show_their_own_paths(tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(test_read_page_parity, "init_vault", functools.partial(
        test_read_page_parity.init_vault, vault_layout="root"))

    async def scenario(root, engine_client):
        async with Client(server_module.build_server(require_auth=False)) as client:
            inspector = Inspector(client, engine_client, root)
            path = BEDS.removeprefix("Knowledge Base/")
            await collection(client, path, PLANTS, ROWS[:2])
            await collection(client, SHED_PATH.removeprefix("Knowledge Base/"), SHED, [])
            await shown(root)
            for named in (GARDEN, path, "Garden plants"):
                reply = await inspector.compare(named, named)
                assert (reply["contract"]["path"], reply["inbound"]["total"]) == (path, 1)
            assert await inspector.refusal(BEDS) == "name_unresolved", "the path of the other layout"

    with test_read_page_parity.store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
        engine_client.reopen_store(1)
        asyncio.run(scenario(root, engine_client))


def test_an_unusual_header_is_read_as_python_reads_it_or_goes_back(ask, vault_root):  # noqa: F811
    async def scenario(client, inspector):
        await collection(client, BEDS, PLANTS, ROWS[:1])
        outcomes = {}
        for shape, manifest in {
            "a list item below an empty line": with_keys(PLANTS, "claims:\n  terms:\n    - beds\n\n    - plants\n"),
            "an anchor and its alias": with_keys(PLANTS, "claims:\n  terms: &names [beds]\nother: *names\n"),
            "a folded title": PLANTS.replace("title: Garden plants", "title: >-\n  Garden\n  plants"),
            "no last line end": PLANTS.rstrip("\n"),
            "text below the header": PLANTS + "\n# Garden plants\n\nWhere each plant stands.\n",
            "a title in decomposed letters": PLANTS.replace("title: Garden plants", 'title: "Ve\u0301ge\u0301tal"'),
            "a quoted key": with_keys(PLANTS, "'claims': {terms: ['beds']}\n"),
        }.items():
            await revise(client, BEDS, manifest)
            await shown(vault_root)
            outcomes[shape] = await inspector.refusal(GARDEN)
        assert set(outcomes.values()) <= {None, "collection_shape"}, outcomes
        assert outcomes["an anchor and its alias"] == "collection_shape"
        assert outcomes["text below the header"] is None and outcomes["no last line end"] is None, outcomes
        # A name in one form of its letters finds the title in the other, as in Python.
        await revise(client, BEDS, PLANTS.replace("title: Garden plants", 'title: "Ve\u0301ge\u0301tal"'))
        await shown(vault_root)
        assert await inspector.refusal("V\u00e9g\u00e9tal") is None

    ask(scenario)


def test_references_and_links_between_collections(ask, vault_root):  # noqa: F811
    """A declaration of another collection shows in the inspection of the one that it names."""
    async def scenario(client, inspector):
        await collection(client, BEDS, PLANTS, ROWS[:1])
        await collection(client, SHED_PATH, SHED, [{"shed": "Low shed", "grows": "Yarrow"}])
        await collection(client, PILOTS, LINKS, [{"pilot": "Wren", "home": f"evermatter://memory/{SOWING}", "routes": ["Pier", "Quay"]}])
        await shown(vault_root)
        plants = await inspector.compare(GARDEN, "named by another collection")
        assert plants["inbound"]["total"] == 1 and plants["inbound"]["declarations"][0]["collection"] == SHEDS
        args = {"action": "inspect", "collection": GARDEN}
        units = {record["unit"] for record in (await inspector.engine(args)).records}
        assert units == {GARDEN, SHEDS}, "the collection that is only named decides a part of the reply too"
        await built(vault_root)
        links = await inspector.compare(LINKED, "links")
        assert {entry["link"]: (entry["indexed"], entry["not_indexed"]) for entry in links["links"]} \
            == {"home": (1, 0), "relay": (0, 0), "routes": (0, 2)}
        # How the values of a reference resolve is left to Python.
        assert await inspector.refusal(SHEDS) == "collection_shape"

    ask(scenario)


def test_held_writes_and_pages_that_wait_for_a_row(ask, vault_root, tmp_path):  # noqa: F811
    async def scenario(client, inspector):
        await collection(client, BEDS, PLANTS, ROWS[:1])
        for n in range(22):
            held = await client.call_tool(*public_call("record_memory", {
                "action": "append", "collection": BEDS, "why": "A new plant",
                "item": {"plant": f"Sedge {n}", **({"height": "tall"} if n % 2 else {"colour": "green", "scent": "none"})},
            }), raise_on_error=False)
            assert held.structured_content.get("error"), n
        await shown(vault_root)
        blocked = (await inspector.compare(GARDEN, "held writes"))["coverage"]
        assert (blocked["state"], blocked["held"], len(blocked["held_refs"])) == ("blocked", 22, 20)
        assert len({entry["diagnostics"] for entry in blocked["held_refs"]}) == 2

        await collection(client, PILOTS, with_keys(LINKS, "claims:\n  match: {tags: [subscriptions]}\n"), [])
        note, _ref = _write_observation(tmp_path / "draft")
        save(vault_root, note, (tmp_path / "draft" / note).read_text(encoding="utf-8"))
        from evermatter import due_state

        # A note counts a day after it was first seen.
        seen = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
        store_runtime.read_slice(vault_root, lambda: due_state.reconcile(vault_root, now=seen))
        await shown(vault_root)
        waiting = (await inspector.compare(LINKED, "a page without a row"))["coverage"]
        assert (waiting["state"], waiting["unreflected"]) == ("partial", 1)

        # What Python counted at another commit says nothing about the rows of this one.
        def earlier(state):
            counted = state["observations"]
            return {**state, "observations": {**counted, "revision": counted["revision"] - 1}}

        assert await inspector.refusal(LINKED, change=earlier) == "due_state_behind"

    ask(scenario)


def test_a_plan_shows_the_closed_set_of_a_plan_to_its_own_tool(ask, vault_root):  # noqa: F811
    async def scenario(client, inspector):
        await call(client, "plan_memory", {
            "action": "create", "manifest_path": PLAN_PATH, "manifest_text": PLAN, "why": "Plan the sowing"})
        await shown(vault_root)
        plan = await inspector.compare(SOWING, "a plan", "planning")
        assert "coverage" not in plan and "plans" not in plan["contract"]
        await inspector.compare("Sowing", "a plan by its title", "planning")
        assert {view["name"] for view in plan["saved_views"]} >= {"inbox", "week"}
        unknown = {"change": lambda state: {**state, "forms": {**state["forms"], "planned_values": []}}}
        assert await inspector.refusal(SOWING, "planning", **unknown) == "collection_shape", "a value left the registry"
        whole = await inspector.compare(SOWING, "a plan, asked as a record")
        assert whole["coverage"]["state"] == "complete" and "timeline_indexes" not in whole
        await collection(client, BEDS, PLANTS, [])
        await shown(vault_root)
        assert await inspector.refusal(GARDEN, "planning") == "args_unported", "a register is no plan"

    ask(scenario)


def test_describe_gives_back_the_text_that_python_rendered(ask, vault_root):  # noqa: F811
    async def scenario(client, inspector):
        args = {"action": "describe"}
        with capabilities.active_surface(PUBLIC):
            oracle = store_runtime.read_slice(vault_root, lambda: preview.dispatch(
                vault_root, "records", "describe", {"collection": None}))
        assert oracle[0] is True
        served = await inspector.engine(args)
        assert (served.status, served.reason, served.records) == ("served", None, [])
        assert json.dumps(served.reply) == json.dumps(oracle[1])
        served = await inspector.engine(args, change=lambda state: {**state, "describe": None})
        assert (served.status, served.reason) == ("not_served", "not_ported")

    ask(scenario)


def test_a_store_whose_history_does_not_hold_is_never_answered(ask, vault_root, release):  # noqa: F811
    """One changed byte in an effect, in a transaction or in the head: Python names the damage, and the engine refuses."""
    store = connection.store_path(vault_root)
    mine = f"(SELECT min(txn_id) FROM txns WHERE collection_id='{GARDEN}' AND operation='append')"
    damages = {
        "an effect": ("audit_effects", "hash_after", f"txn_id={mine}"),
        "a transaction": ("txns", "event_hash", f"txn_id={mine}"),
        "a transaction of another collection": (
            "txns", "event_hash", f"txn_id=(SELECT min(txn_id) FROM txns WHERE collection_id='{CID}')"),
        "the head": ("collections", "audit_head", f"collection_id='{GARDEN}'"),
        "the generation": ("collections", "generation", f"collection_id='{GARDEN}'"),
        "the head of the store": ("store_meta", "value", "key='store_head_hash'"),
    }

    def changed(value):
        return value + 1 if isinstance(value, int) else ("0" if value[0] != "0" else "1") + value[1:]

    async def scenario(client, inspector):
        await collection(client, BEDS, PLANTS, ROWS[:2])
        await collection(client, WORKS, HARBOR, VESSELS[:1])
        await shown(vault_root)
        for damage, (table, column, where) in damages.items():
            with closing(sqlite3.connect(store, timeout=30)) as writer:
                (value,), = writer.execute(f"SELECT {column} FROM {table} WHERE {where}").fetchall()

                def write(value, writer=writer, table=table, column=column, where=where):
                    # The store refuses a change of a written event, so its guards are off for the one statement.
                    with writer:
                        guards = writer.execute(
                            "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,)).fetchall()
                        for name, _sql in guards:
                            writer.execute(f'DROP TRIGGER "{name}"')
                        assert writer.execute(f"UPDATE {table} SET {column}=? WHERE {where}", (value,)).rowcount == 1
                        for _name, sql in guards:
                            writer.execute(sql)

                write(changed(value))
                try:
                    # An engine that was just started has no proof of an earlier state.
                    with started(release) as fresh:
                        served = await asyncio.to_thread(
                            engine_inspect, fresh, vault_root, {"action": "inspect", "collection": GARDEN},
                            change=lambda state: {**state, "observations": None})
                    assert (served.status, served.reason, served.reply) == ("error", "store_error", None), damage
                    oracle = await python_inspect(client, {"action": "inspect", "collection": GARDEN})
                    assert oracle.get("error"), damage
                finally:
                    write(value)
        await inspector.compare(GARDEN, "the store as it was")

    ask(scenario)


def test_an_inspection_whose_time_ends_is_refused_whole(ask, engine, vault_root):  # noqa: F811
    async def scenario(client, inspector):
        await collection(client, BEDS, PLANTS, ROWS)
        await shown(vault_root)
        args = {"action": "inspect", "collection": GARDEN}
        oracle, looks, refused = await python_inspect(client, args), engine[1].with_name("looks"), 0
        while True:
            looks.write_text(str(refused))
            served = await inspector.engine(args)
            if served.status == "served":
                same_bytes(oracle, served, refused)
                break
            assert (served.status, served.reason, served.reply) == ("not_served", "deadline", None), refused
            refused += 1
        looks.unlink()
        assert refused >= 4, "the time ended between the events of the history too"

    ask(scenario)


def test_what_the_engine_does_not_decide_is_refused_by_name(ask, vault_root):  # noqa: F811
    async def scenario(client, inspector):
        await collection(client, BEDS, PLANTS, ROWS[:1])
        await collection(client, SHED_PATH, SHED.replace("title: Sheds", "title: garden PLANTS"), [])
        await shown(vault_root)
        assert await inspector.refusal("Garden plants") == "name_unresolved", "two collections have the title"
        for named in ("Nowhere", "Records/Garden plants/_collection.md", BEDS.replace("Garden", "garden"),
                      BEDS.replace(".md", ".MD"), BEDS.replace("/_", "/./_"), "e\u0301.md", CID):
            assert await inspector.refusal(named) == "name_unresolved", named
        for change, reason in (
            ({"released": False}, "governance"), ({"tombstones": None}, "governance"),
            ({"tombstones": [BEDS.casefold()]}, "governance"), ({"pending_saves": 1}, "saves_pending"),
            ({"admitted": []}, "store_closed"),
        ):
            assert await inspector.refusal(GARDEN, change=lambda state, change=change: {**state, **change}) == reason, change
        assert await inspector.refusal(GARDEN, digests=lambda digests: digests) == "governance"
        for action in ("create", "validate", "revise", "append"):
            served = await inspector.engine({"action": action, "collection": GARDEN})
            assert (served.status, served.reason) == ("not_served", "not_ported"), action
        served = await inspector.engine({"action": "inspect"})
        assert (served.status, served.reason) == ("not_served", "args_unported"), "the list is another operation"
        owner = await inspector.engine(
            {"action": "inspect", "collection": GARDEN}, principal=lambda sent: {**sent, "is_owner": False})
        assert (owner.status, owner.reason) == ("not_served", "not_owner")

        # A policy that is written after the frame was made is seen where the engine looks at its folder.
        folder = vault_root / "Knowledge Base" / "_Governance"

        def arrives(state):
            folder.mkdir(exist_ok=True)
            (folder / "policy.yaml").write_text("version: 1\n", encoding="utf-8")
            return state

        try:
            assert await inspector.refusal(GARDEN, change=arrives) == "governance"
        finally:
            (folder / "policy.yaml").unlink()
        assert await inspector.refusal(GARDEN) is None

    ask(scenario)
