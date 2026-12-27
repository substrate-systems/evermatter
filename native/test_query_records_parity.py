"""Query records through Python and through the built read engine at one store revision, and compare the replies.

Python is the oracle: a query that the engine serves gives Python's reply byte for byte, and a query that it does
not port is refused with its named reason.

``PYTHONPATH=tests pytest -p conftest native/test_query_records_parity.py``
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import functools
import io
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import pytest
from _public_call import public_call
from fastmcp import Client
from test_collection_claims import _write_observation
from test_collection_store_derived import DAYS, DERIVED, _archive
from test_collection_store_derived import PATH as SAMPLED
from test_collection_store_derived import TEXT as SAMPLED_TEXT
from test_collection_store_import_exports import SAMPLES
from test_collection_store_service import imported
from test_governance_egress import write_rule, write_scope
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    INSIGHTS,
    call,
    engine_read,
    save,
    underived,
    vault_root,
)

from evermatter import (
    access,
    capabilities,
    context_refs,
    due_state,
    kbdir,
    measurement_units,
    query_data,
    read_door_records,
    read_door_serve,
    read_engine_client,
    record_currency,
    record_page,
    records,
    server_transfer,
    structured_collections,
)
from evermatter import server as server_module
from evermatter.collection_store import ownership, served_import
from evermatter.collection_store import runtime as store_runtime
from evermatter.governance import lifecycle
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine import runtime, sql_policy
from evermatter.vault_store import mode

pytestmark = pytest.mark.timeout(400)

#: The surface that lists `query_records`. The door builds a frame while it serves a call of it.
PUBLIC = capabilities.ActiveSurfaceDescriptor(
    surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public")

CID = "00000000-0000-4000-8000-000000000001"
LINKED = "00000000-0000-4000-8000-000000000002"
LOGGED = "00000000-0000-4000-8000-000000000003"
CHARTED = "00000000-0000-4000-8000-000000000004"
SIGNALLED = "00000000-0000-4000-8000-000000000005"
VOYAGED = "00000000-0000-4000-8000-000000000006"
CALLED = "00000000-0000-4000-8000-000000000007"

#: One field of each type, with the fields out of alphabetical order, since a row shows them in the written order.
HARBOR = f"""---
type: collection
exomem_id: {CID}
title: Harbor works
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [vessel]
  fields:
    vessel: {{type: string, required: true}}
    built: {{type: date}}
    moored: {{type: datetime}}
    tons: {{type: number}}
    crew: {{type: integer}}
    afloat: {{type: boolean}}
    rig: {{type: enum, enum: [sloop, ketch]}}
    berths:
      type: array
      items: {{type: string}}
    keeper:
      type: object
      properties:
        name: {{type: string, required: true}}
        since: {{type: date}}
    note: {{type: string}}
---
"""

LINKS = f"""---
type: collection
exomem_id: {LINKED}
title: Pilots
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [pilot]
  fields:
    pilot: {{type: string, required: true}}
    home: {{type: link}}
    relay: {{type: link}}
    routes:
      type: array
      items: {{type: link}}
    watch:
      type: object
      properties:
        berth: {{type: link}}
        relief: {{type: link}}
        hour: {{type: string}}
---
"""

#: An instant whose offset stands in a field of its own, and a reference to a row of another collection.
BELLS = f"""---
type: collection
exomem_id: {CALLED}
title: Calls
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [call]
  fields:
    call: {{type: string, required: true}}
    rung: {{type: datetime, offset: zone}}
    zone: {{type: string}}
    vessel: {{type: string, references: {{collection: {CID}}}}}
---
"""

#: A register whose rows hold rows of their own. Its schema says nothing of what a child row holds; the tables do. They
#: stand in another order than the fields.
VOYAGES = f"""---
type: collection
exomem_id: {VOYAGED}
title: Voyages
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
record_presentation:
  version: 1
  summary:
    - {{field: voyage, label: Voyage}}
  tables:
    - field: cargo
      label: Cargo
      columns: [{{field: goods, type: string}}, {{field: crates, label: Crates, type: integer}}]
    - field: stops
      columns:
        - {{field: port, type: string}}
        - {{field: hours, type: number}}
        - {{field: arrived, type: date}}
        - {{field: sure, type: boolean}}
item_schema:
  natural_key: [voyage]
  fields:
    voyage: {{type: string, required: true}}
    stops: {{type: array, items: {{type: object}}}}
    tons: {{type: number}}
    cargo: {{type: array, items: {{type: object}}}}
    rig: {{type: string}}
---
"""

#: The same register, with a link in a child row and one beside the tables.
ESCORTED = VOYAGES.replace("        - {field: port, type: string}\n", (
    "        - {field: pilot, type: link, link_kind: note}\n        - {field: port, type: string}\n")).replace(
    "    rig: {type: string}\n", "    rig: {type: string}\n    home: {type: link}\n")

#: The same register with a file for each row, whose recipe calls the note long text.
FILED = HARBOR.replace("strategy: sqlite", "strategy: markdown-items").replace(
    "item_schema:\n", "item_presentation:\n  version: 1\n  title: vessel\n  summary: [rig]\n  long_text:\n    - {field: note, label: Remarks}\nitem_schema:\n")

#: A register whose rows are the entries of one file, the newest first.
WATCH = f"""---
type: collection
exomem_id: {LOGGED}
title: Watch log
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-log
  source: Log.md
  format_version: 1
  section: {{level: 2, title: Entries}}
  item_heading:
    level: 3
    fields: [{{name: day, type: date, format: '%Y-%m-%d'}}, {{name: berth, type: string}}]
    separator: ' \u00b7 '
    note: {{field: remark, open: ' (', close: ')'}}
  child_rows: {{prefix: '- ', delimiter: '|', fields: [ship, hour], container_field: calls}}
  insertion: newest-first
item_schema:
  natural_key: [day, berth]
  fields:
    berth: {{type: string, required: true}}
    day: {{type: date, required: true}}
    remark: {{type: string}}
    calls:
      type: array
      items:
        type: object
        properties:
          ship: {{type: string, required: true}}
          hour: {{type: string, required: true}}
---
"""

#: Two registers that a title is looked up in, each with its own details.
CHARTS = f"""---
type: collection
exomem_id: {CHARTED}
title: Charts
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
indexes:
  by_name:
    keys: [{{field: name}}]
title_lookup:
  field: name
  details: [sheet, checked, edition]
item_schema:
  natural_key: [edition]
  fields:
    edition: {{type: string, required: true}}
    checked: {{type: date}}
    sheet: {{type: integer}}
    name: {{type: string, required: true}}
    remark: {{type: string}}
---
"""

SIGNALS = CHARTS.replace(CHARTED, SIGNALLED).replace("title: Charts", "title: Signals").replace(
    "  details: [sheet, checked, edition]\n", "")

WORKS = "Knowledge Base/Records/Harbor works/_collection.md"

LOG = "Knowledge Base/Records/Watch log/_collection.md"

PILOTS = "Knowledge Base/Records/Pilots/_collection.md"

LEGS = "Knowledge Base/Records/Voyages/_collection.md"

CALLS = "Knowledge Base/Records/Calls/_collection.md"

TRIPS = [
    # The cells of a child row stand in another order than the columns, and two of them have none.
    {"voyage": "Autumn", "rig": "sloop", "tons": 3, "cargo": [{"crates": 4, "goods": "Rope"}, {"goods": "Tar"}],
     "stops": [{"sealed": "for the master alone", "hours": 1.5, "port": "Quay", "arrived": "2026-01-02", "sure": True},
               {"port": "Mole", "watch": [{"name": "Ines"}]}, {}]},
    {"voyage": "Brisk", "rig": "ketch", "stops": [{"port": None, "hours": 2}]},
    {"voyage": "Calm", "tons": 5, "cargo": [{"goods": "\u00c9toffe \"fine\"", "crates": 0}]},
    {"voyage": "Dawn", "rig": "sloop", "tons": 1, "stops": [], "cargo": []},
    {"voyage": "Ebb", "stops": None, "rig": "sloop"},
]

VESSELS = [
    {"vessel": "Dunlin", "built": "1998-05-04", "moored": "2026-01-02T03:04:05Z", "tons": 12.5, "crew": 3, "afloat": True,
     "rig": "sloop", "berths": ["north", "south"], "keeper": {"name": "Ines", "since": "2024-02-29"}, "note": "10"},
    {"vessel": "avocet", "built": "2999-12-31", "moored": "2026-01-02 03:04:05.120+02:00", "tons": 12, "crew": -3,
     "afloat": False, "rig": "ketch", "note": "9 \"quoted\"\\ and\ttabbed"},
    {"vessel": "\u00c9tude", "tons": 9.965896606445312e-05, "crew": 2**53 + 1, "note": "\u2028 \u00e9 \U0001f6a2"},
    {"vessel": "Brent", "tons": 1e16, "crew": 0, "afloat": True, "berths": [], "note": "10.0"},
    {"vessel": "Curlew", "tons": -0.0, "note": "2026-01-02"},
    {"vessel": "Eider", "tons": 12.0, "crew": 3, "note": "TRUE"},
    {"vessel": "Fulmar", "built": "2026-01-02", "note": ""},
]


async def collection(client, path: str, manifest: str, rows: list[dict]) -> None:
    await call(client, "record_memory", {
        "action": "create", "manifest_path": path, "manifest_text": manifest, "why": "Start a register"})
    for row in rows:
        await call(client, "record_memory", {"action": "append", "collection": path, "item": row, "why": "Register a row"})


async def revise(client, path: str, manifest: str) -> None:
    state = await call(client, "record_memory", {"action": "inspect", "collection": path})
    await call(client, "record_memory", {
        "action": "revise", "collection": path, "manifest_text": manifest, "why": "Change the register's header",
        **state["lifecycle_guards"]})


async def published(root: Path) -> None:
    """Wait until every new collection is published. A slow create answers before that, and until then the engine
    refuses a list."""
    async with asyncio.timeout(120):
        while True:
            owned = await asyncio.to_thread(ownership.current, root)
            if len(owned.admitted) == len(owned.entries):
                return
            await asyncio.sleep(0.1)


def import_files(root: Path) -> None:
    """Take the vault's file collections into its store, as the owner's import job does."""
    with request_scope(owner_principal(surface="mcp")):
        plan = served_import.preview(root, {})["plan_id"]
        done = served_import.apply(root, plan_id=plan, why="Keep the old registers in the store")
    assert {row["status"] for row in done["collections"]} == {"admitted"}, done


async def written(root: Path) -> None:
    """Wait until the store has written its files out. The import reads the log of changes from its file, and refuses a
    collection whose last change is not there yet."""
    async with asyncio.timeout(120):
        while await asyncio.to_thread(mode.projections_queued, root):
            await asyncio.sleep(0.1)


async def pages(root: Path, names: dict[str, str]) -> None:
    """Save a page with an id for each title, and wait until the store has derived them."""
    for title, page_id in names.items():
        await asyncio.to_thread(save, root, f"{INSIGHTS}/{title}.md", (
            f"---\ntype: insight\nexomem_id: {page_id}\ntitle: {title}\nstatus: active\ncreated: 2026-01-02\n"
            f"updated: 2026-01-02\n---\n# {title}\n\nWhere the pilots wait.\n"))
    async with asyncio.timeout(120):
        while any([await asyncio.to_thread(underived, root, f"{INSIGHTS}/{title}.md") for title in names]):
            await asyncio.sleep(0.1)


def leaf(args: dict) -> dict:
    """The leaf arguments that the door's translation makes of a public call."""
    if not args:
        return {"action": "inspect"}
    args = dict(args)
    options = args.pop("options", {})
    renamed = {"more": "continuation"}
    return {"action": "find_title" if "title" in args else "query", **{renamed.get(name, name): value for name, value in args.items()}, **options}


def engine_query(
    engine_client, root: Path, args: dict, *, change=lambda state: state, digests=None, compared=False, **frame,
):
    with capabilities.active_surface(PUBLIC):
        state = read_engine_client.records_frame_state(
            root, leaf(args), flat=True, pending_saves=0,
            unreflected=None if args else read_engine_client.unreflected_counts(root), compared=compared)

    def governed(sent: dict) -> dict:
        return {**sent, "governance": read_engine_client.governance_digest(root)}

    reply = engine_read(
        engine_client, root, leaf(args), "records", state=lambda _state: {"records": change(state)},
        digests=digests or governed, **frame)
    # The door asks nobody about a call that it knows to go back, so it must know no call that the engine answers.
    known = read_door_records.known_refusal(leaf(args))
    assert known in (None, "full_list", reply.reason), (args, known, reply.reason)
    return reply


async def python_query(client, args: dict) -> dict:
    asked = functools.partial(client.call_tool, "query_records", args, raise_on_error=False)
    reply = (await asked()).structured_content
    if reply.get("sources"):
        reply = (await asked()).structured_content  # The first answer to a statement keeps the copies that the second names.
    return {key: value for key, value in reply.items() if key not in ("store", "reporting_detail")}


def same_bytes(oracle: dict, served: read_engine_client.EngineReply, shape) -> None:
    """The client gets the same JSON text: the same members in the same order, and 1, 1.0 and true kept apart."""
    assert (served.status, served.reason, served.intents) == ("served", None, []), (shape, oracle)
    assert json.dumps(served.reply) == json.dumps(oracle), shape


class Asker:
    """One question put to Python and to the engine."""

    def __init__(self, client, query):
        self.client, self.query = client, query

    async def both(self, args: dict, **frame) -> tuple[dict, read_engine_client.EngineReply]:
        return await python_query(self.client, args), await asyncio.to_thread(self.query, args, **frame)

    async def compare(self, args: dict, shape: str) -> dict:
        oracle, served = await self.both(args)
        same_bytes(oracle, served, shape)
        return oracle

    async def agree(self, args: dict, **frame) -> str | None:
        """None when the engine served Python's reply, else the reason of its refusal. It must not serve an error."""
        oracle, served = await self.both(args, **frame)
        if served.status == "not_served":
            return served.reason
        same_bytes(oracle, served, args)
        assert not oracle.get("error"), args
        return None


async def walk(asker: Asker, args: dict, rows: int) -> None:
    """Compare every page of a query, which together show ``rows`` rows once each."""
    seen, more = [], None
    while True:
        page = await asker.compare({**args, **({"more": more} if more else {})}, f"{args} {more}")
        seen += [row["record_id"] for row in page["rows"]]
        if (more := page["continuation"]) is None:
            break
    assert len(seen) == len(set(seen)) == rows, args


@pytest.fixture
def ask(vault_root, engine):  # noqa: F811
    """Run ``scenario(client, asker)`` against a server on the vault and an engine beside it."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    async def run(scenario):
        async with Client(server_module.build_server(require_auth=False)) as client:
            await scenario(client, Asker(client, functools.partial(engine_query, engine_client, vault_root)))

    return lambda scenario: asyncio.run(run(scenario))


def test_a_filtered_page_of_one_collection_is_pythons_page(ask):
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        shapes = {
            "filter and limit": {"filters": [{"column": "rig", "op": "eq", "value": "sloop"}], "limit": 1},
            "limit": {"limit": 3},
            "whole collection": {},
            "sorted": {"sort_by": "tons", "descending": True, "limit": 4},
            "columns": {"columns": ["note", "vessel", "keeper"], "filters": [{"column": "tons", "op": "gte", "value": 12}]},
            "named twice": {"columns": ["vessel", "vessel"]},
            "no columns named": {"columns": []},
            "full rows": {"options": {"detail": "full"}},
            "no row": {"filters": [{"column": "vessel", "value": "Gannet"}]},
            "no limit": {"limit": 0},
            "negative limit": {"limit": -1},
            "past the cap": {"limit": 5_000},
        }
        for shape, args in shapes.items():
            await asker.compare({"collection": "Harbor works", **args}, shape)
        for named in (CID, f"evermatter://memory/{CID}", WORKS, "  HARBOR works "):
            await asker.compare({"collection": named, "limit": 1}, named)

    ask(scenario)


def test_a_row_is_found_by_its_id_and_shows_what_stands_beside_every_row_where_it_is_named(ask):
    """An agent that saved a row reads it again by its id, and names the id or the version among the columns."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        rows = (await python_query(client, {"collection": CID}))["rows"]
        ids = [row["record_id"] for row in rows]
        for op, value, count in (
            ("eq", ids[0], 1), ("ne", ids[0], 6), ("in", ids[2:5], 3), ("nin", ids[2:5], 4), ("in", ids[1], 1),
            ("startswith", ids[1].upper(), 1), ("contains", ids[1][9:], 1), ("contains", "-", 7), ("eq", ids[0].upper(), None),
            ("gte", ids[3], None), ("gt", 12, 0), ("eq", 12, 0), ("eq", None, 0), ("exists", None, 7), ("missing", None, 0),
        ):
            found = await asker.compare({"collection": CID, "filters": [{"column": "record_id", "op": op, "value": value}]}, op)
            assert count is None or found["total_matched"] == count, (op, value)
        known = {"column": "record_id", "value": ids[0]}
        await asker.compare({"collection": CID, "filters": [known, {"column": "vessel", "value": "Gannet"}]}, "and another")
        others = {"filters": [{**known, "op": "ne"}]}
        for args in ({"sort_by": "tons", "limit": 2}, {"columns": ["note", "record_id"], "limit": 4}):
            await walk(asker, {"collection": CID, **others, **args}, 6)
        for aggregate in ("count", "sum:tons", "group:rig"):
            await asker.compare({"collection": CID, **others, "options": {"aggregate": aggregate}}, aggregate)

        for columns in (
            ["record_id", "vessel"], ["vessel", "ambiguous"], ["item_version"], ["vessel", "record_id", "vessel", "record_id"],
            ["item_version", "ambiguous", "note", "inferred", "record_id", "collection_id"],
        ):
            shown = await asker.compare({"collection": CID, "columns": columns, "sort_by": "vessel"}, str(columns))
            assert list(shown["rows"][0])[:len(set(columns))] == list(dict.fromkeys(columns)), "control"
        for args in (
            {"columns": ["vessel", "parent_record_id"]}, {"columns": ["child_index"]}, {"columns": ["berth"]},
            {"sort_by": "record_id"}, {"filters": [{"column": "item_version", "value": rows[0]["item_version"]}]},
            {"filters": [{"column": "berth", "value": "north"}]},
        ):
            assert await asker.agree({"collection": CID, **args}) == "args_unported", args

    ask(scenario)


def test_rows_with_files_keep_their_order_their_sources_and_the_note_on_what_a_browse_left_out(ask, vault_root, monkeypatch):  # noqa: F811
    """Rows in the store's order, a row without the file that it came from, or a browse that hides its cut."""
    async def scenario(client, asker):
        # The store keeps the files of a collection that it took in, but it creates no such collection.
        monkeypatch.setattr(records, "require_store_storage", lambda _manifest: None)
        # A file cannot hold every number that the store can.
        rows = [{**row, "vessel": f"{row['vessel']} {n % 5}{n}", "tons": n / 4, "note": "\u00e9 \\ " * (n * 30)}
                for n, row in enumerate(VESSELS * 2)]
        await collection(client, WORKS, FILED, rows)
        entries = [{"day": f"2026-01-{day:02}", "berth": berth, "remark": f"wind {day}" if day % 2 else None,
                    "calls": [{"ship": "Dunlin", "hour": "06:00"}] * (day % 3)}
                   for day in (5, 2, 9) for berth in ("north", "south")]
        await collection(client, LOG, WATCH, [{name: value for name, value in row.items() if value} for row in entries])
        await written(vault_root)
        await asyncio.to_thread(import_files, vault_root)

        sorting = {"sort_by": "crew"}
        filtering = {"filters": [{"column": "note", "op": "contains", "value": "\u00e9"}], "columns": ["vessel", "note"]}
        browse = await asker.compare({"collection": CID, "limit": 3}, "browse")
        assert browse["projection"]["omitted"] == ["note"] and len(browse["source_versions"]) == 4
        for args in ({}, sorting, filtering, {"options": {"detail": "full"}}, {"sort_by": "tons", "descending": True, "limit": 4}):
            await walk(asker, {"collection": CID, **args}, len(rows) - ("filters" in args))

        listed = await asker.compare({"collection": LOGGED}, "log")
        assert [row["day"] for row in listed["rows"]] == ["2026-01-09"] * 2 + ["2026-01-02"] * 2 + ["2026-01-05"] * 2
        every = {"column": "record_id", "op": "exists"}
        await walk(asker, {"collection": LOGGED, "filters": [every], "limit": 4}, 6)
        await walk(asker, {"collection": CID, "filters": [every], "columns": ["record_id", "note"]}, len(rows))
        # To compare a key, Python reads every row, and it names the files in that order, however the rows are sorted.
        for args in ({"sort_by": "tons", "descending": True}, {"sort_by": "vessel", "limit": 3, "columns": ["vessel"]}):
            await walk(asker, {"collection": CID, "filters": [every], **args}, len(rows))
        for args in ({"limit": 4}, {"sort_by": "berth"}, {"filters": [{"column": "day", "op": "gte", "value": "2026-01-05"}]}):
            await walk(asker, {"collection": LOGGED, **args}, 4 if "filters" in args else 6)
        await asker.compare({"collection": LOGGED, "filters": [{"column": "berth", "value": "west"}]}, "no entry")

        # Beside a policy, the snapshot in each reply and each continuation stays the one that a write compares.
        write_scope(vault_root, paths="Records/**")
        write_rule(vault_root, ceiling=0)
        for named, count in ((CID, len(rows)), (LOGGED, 6)):
            await walk(asker, {"collection": named, "sort_by": "tons" if named == CID else "day", "limit": 4}, count)

    ask(scenario)


@pytest.mark.parametrize("given", [{"nope": None}, {"options": {"nope": False}}, {"options": {"scaffold": False}}],
                         ids=["a_name", "an_option", "an_option_of_another_action"])
def test_a_name_that_no_query_has_is_left_to_python_whatever_it_holds(ask, given):
    """Catches rows that leave for a caller who misspelled what would have kept some of them back."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        await asker.compare({"collection": CID, "limit": 2, "options": {"view": None, "expand_children": False}}, "known names")
        oracle, served = await asker.both({"collection": CID, "limit": 2, **given})
        assert "rows" not in oracle, oracle
        assert (served.status, served.reason, served.reply) == ("not_served", "args_unported", None)

    ask(scenario)


def test_links_show_as_python_shows_them_or_leave_the_reply_to_python(ask, vault_root):  # noqa: F811
    """A row that hides a link, spells one in the old scheme, or shows a dead one without Python's note on it."""
    quay, mole = "00000000-0000-4000-8000-0000000000a1", "00000000-0000-4000-8000-0000000000a2"

    async def scenario(client, asker):
        await pages(vault_root, {"Quay": quay, "Mole": mole})
        await collection(client, WORKS, HARBOR, VESSELS[:1])
        vessel = (await python_query(client, {"collection": CID}))["rows"][0]["record_id"]
        row, page = f"exomem://record/{CID}/{vessel}", f"exomem://memory/{quay}"
        proved = [
            {"pilot": "Wren", "home": f"[[{INSIGHTS}/Quay]]"},
            {"pilot": "Rook", "home": f"[[{INSIGHTS.partition('/')[2]}/Mole|the mole]]", "routes": []},
            {"pilot": "Knot", "home": page, "routes": [page, f"[[{INSIGHTS}/Mole#Tide]]", row]},
            {"pilot": "Teal", "home": row, "watch": {"berth": page, "relief": None, "hour": "06:00"}},
            {"pilot": "Smew"},
        ]
        await collection(client, PILOTS, LINKS, proved)
        shown = await asker.compare({"collection": LINKED}, "every row")
        assert "exomem://" not in json.dumps(shown["rows"]) and "links_without_page" not in shown, shown
        for args in ({"columns": ["routes", "home"]}, {"sort_by": "pilot", "limit": 2}, {"options": {"detail": "full"}}):
            await asker.compare({"collection": LINKED, **args}, json.dumps(args))
        for args in ({"filters": [{"column": "home", "value": page}]}, {"sort_by": "home"}):
            assert await asker.agree({"collection": LINKED, **args}) == "args_unported", args

        # No other row holds `relay`, so Python reads this one's to infer the columns of every reply.
        for row in ({"pilot": "Dunlin", "relay": "[[Lost quay]]"}, {"pilot": "[[Lost quay]]", "home": f"[[{INSIGHTS}/Quay]]"}):
            await call(client, "record_memory", {
                "action": "append", "collection": LINKED, "item": row, "why": "Register a row"})

        def picked(pilot):
            return {"collection": LINKED, "filters": [{"column": "pilot", "value": pilot}]}

        for args in ({"collection": LINKED}, picked("Dunlin")):
            assert await asker.agree(args) == "projected_links", args
        await asker.compare(picked("Wren"), "a dead link that no shown row holds")
        assert await asker.agree({**picked("[[Lost quay]]"), "columns": ["pilot"]}) is None
        # Python read the dead link in another row, and its note names the same text here.
        oracle, served = await asker.both(picked("[[Lost quay]]"))
        assert oracle["links_without_page"]["values"] == ["[[Lost quay]]"] and served.reason == "projected_links"
        # To find a row by its id Python reads the links of other rows, whatever columns the caller names.
        lost = {"column": "record_id", "value": oracle["rows"][0]["record_id"]}
        oracle, served = await asker.both({"collection": LINKED, "filters": [lost], "columns": ["pilot"]})
        assert oracle["links_without_page"]["values"] == ["[[Lost quay]]"] and served.reason == "projected_links"

    ask(scenario)


def test_a_child_row_shows_the_columns_that_its_table_declares_and_no_other_cell(ask):
    """A child row that shows a cell which no column declares tells what the owner's table leaves out."""
    async def scenario(client, asker):
        await collection(client, LEGS, VOYAGES, TRIPS)
        shown = (await asker.compare({"collection": VOYAGED}, "every row"))["rows"]
        assert "sealed" not in json.dumps(shown) and "Ines" not in json.dumps(shown)
        first = next(row for row in shown if row["voyage"] == "Autumn")
        assert first["stops"][1:] == [
            {"port": "Mole", "hours": None, "arrived": None, "sure": None},
            {"port": None, "hours": None, "arrived": None, "sure": None}]
        assert [list(row) for row in first["stops"]] == [["port", "hours", "arrived", "sure"]] * 3
        for name, fields in {
            # A table without rows shows as one, behind the fields that the row holds and in the order of the tables.
            "Brisk": ["voyage", "stops", "rig", "cargo"], "Calm": ["voyage", "tons", "cargo", "stops"],
            "Dawn": ["voyage", "tons", "rig", "cargo", "stops"], "Ebb": ["voyage", "rig", "cargo", "stops"],
        }.items():
            row = next(row for row in shown if row["voyage"] == name)
            assert list(row)[:len(fields)] == fields and [] in (row["cargo"], row["stops"]), row
        sloop = {"column": "rig", "value": "sloop"}
        for args in (
            {"columns": ["stops"]}, {"columns": ["tons", "cargo", "record_id", "voyage", "stops"]}, {"limit": 2},
            {"sort_by": "tons", "descending": True, "limit": 3}, {"filters": [sloop]}, {"options": {"detail": "full"}},
            {"filters": [{"column": "record_id", "value": first["record_id"]}]},
            {"filters": [{"column": "voyage", "value": "Flood"}]},
        ):
            await asker.compare({"collection": VOYAGED, **args}, json.dumps(args))
        for args in ({"limit": 2}, {"limit": 1, "columns": ["cargo", "voyage"]}, {"limit": 3, "sort_by": "voyage"}):
            await walk(asker, {"collection": VOYAGED, **args}, 5)
        for aggregate in ("count", "sum:tons", "group:rig", "distinct:voyage", "max:tons"):
            await asker.compare({"collection": VOYAGED, "options": {"aggregate": aggregate}}, aggregate)
        # What names a child row, or one of its cells, stays with Python.
        for args in (
            {"columns": ["port"]}, {"columns": ["stops", "goods"]}, {"filters": [{"column": "port", "value": "Mole"}]},
            {"filters": [{"column": "stops", "op": "exists"}]}, {"sort_by": "cargo"}, {"columns": ["child_index"]},
            {"options": {"aggregate": "sum:hours"}}, {"options": {"aggregate": "profile"}},
        ):
            assert await asker.agree({"collection": VOYAGED, **args}) == "args_unported", args
        for name, value in (("expand_child", "stops"), ("expand_children", True)):
            assert await asker.agree({"collection": VOYAGED, "options": {name: value}}) == f"args_unported_{name}"

    ask(scenario)


def test_the_door_knows_each_argument_that_the_engine_never_reads(ask):
    """A door that asks the engine first lets the caller wait for a save and a place, and then for Python all the same."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        for option in ({"view": "slack"}, {"output_format": "csv"}, {"query": {"version": 1, "sql": "SELECT 1", "mode": "explain"}},
                       {"include_agent_history": True}, {"expand_child": "stops"}, {"timeline": {}}, {"item_key": ""},
                       {"detail": "brief"}):
            args = {"collection": CID, "options": option}
            served = await asyncio.to_thread(asker.query, args)
            assert served.reason == read_door_records.known_refusal(leaf(args)) == f"args_unported_{next(iter(option))}"

    ask(scenario)


def test_a_child_row_that_python_cannot_show_withholds_every_reply_of_its_collection(ask):
    """Python reads every row before it selects one. An engine that looks at the shown rows alone answers where Python
    says that the collection needs repair."""
    asked = ({}, {"filters": [{"column": "voyage", "value": "Autumn"}]}, {"columns": ["voyage"]},
             {"options": {"aggregate": "count"}})

    async def scenario(client, asker):
        broken = {
            "a cell of another type": (VOYAGES, {"voyage": "Flood", "stops": [{"port": "Quay"}, {"hours": "many"}]}),
            "a date that is none": (VOYAGES, {"voyage": "Flood", "stops": [{"arrived": "2026-02-30"}]}),
            "a needed table without rows": (
                VOYAGES.replace("cargo: {type: array,", "cargo: {type: array, required: true,"), {"voyage": "Flood", "cargo": []}),
        }
        for number, (name, (manifest, row)) in enumerate(broken.items(), 21):
            identity = f"00000000-0000-4000-8000-{number:012}"
            path = f"Knowledge Base/Records/Voyages {number}/_collection.md"
            await collection(client, path, manifest.replace(VOYAGED, identity).replace("title: Voyages", f"title: Voyages {number}"), [
                {**trip, "cargo": [{"goods": "Rope"}]} for trip in TRIPS])
            for args in asked:
                assert await asker.agree({"collection": identity, **args}) is None, "control"
            await call(client, "record_memory", {
                "action": "append", "collection": path, "item": row, "why": "Register a row"})
            for args in asked:
                assert await asker.agree({"collection": identity, **args}) == "page_unported", (name, args)

    ask(scenario)


@pytest.mark.parametrize("storage", ["sqlite", "markdown-items"])
@pytest.mark.parametrize("gap", ["required", "size"])
def test_python_checks_the_child_rows_that_the_table_shows(ask, vault_root, monkeypatch, storage, gap):  # noqa: F811
    """The table drops a required cell or adds enough nulls to exceed the node limit."""
    manifest = VOYAGES.replace("strategy: sqlite", f"strategy: {storage}")
    if gap == "required":
        manifest = manifest.replace("items: {type: object}", (
            "items: {type: object, properties: {seal: {type: string, required: true}}}"), 1)
        stops = [{"port": "Pier", "seal": "closed"}]
    else:
        # Isolate the node limit from page byte sizing. Each object gains four nulls.
        monkeypatch.setattr(record_page, "BUDGET_BYTES", 256 * 1024)
        stops = [{} for _ in range(820)]

    async def scenario(client, asker):
        if storage == "markdown-items":
            monkeypatch.setattr(records, "require_store_storage", lambda _manifest: None)
        await collection(client, LEGS, manifest, [{"voyage": "Early"}, {"voyage": "Late", "stops": stops}])
        if storage == "markdown-items":
            await written(vault_root)
            await asyncio.to_thread(import_files, vault_root)
        args = {"collection": VOYAGED, "sort_by": "voyage"}
        oracle, served = await asker.both(args)
        assert oracle.get("withheld") or (
            oracle.get("truncated") and oracle.get("continuation") and [row["voyage"] for row in oracle["rows"]] == ["Early"]
        ), oracle
        assert (served.status, served.reason) == ("not_served", "page_unported"), list(oracle)

    ask(scenario)


def test_drawn_child_table_queries_match_python_or_go_back_to_it(ask):
    """Draw manifests, rows, and requests while including each shape that can change the projection."""
    rng = random.Random(7283)
    shapes = ["optional", "required", "hidden required", "enum", "parent name", "null row", "wrong type"]
    rng.shuffle(shapes)

    async def scenario(client, asker):
        equal = asked = 0
        for number, shape in enumerate(shapes, 31):
            identity = f"00000000-0000-4000-8000-{number:012}"
            title = f"Crossings {number}"
            field = "voyage" if shape == "parent name" else rng.choice(["pier", "dock"])
            options = rng.sample(["Cove", "Pier", "Mole"], 2)
            properties = {field: {"type": "string"}}
            if shape == "required":
                properties[field]["required"] = True
            elif shape == "hidden required":
                properties["seal"] = {"type": "string", "required": True}
            elif shape == "enum":
                properties[field] = {"type": "enum", "enum": options}
            item = json.dumps({"type": "object", "properties": properties})
            manifest = (
                VOYAGES.replace(VOYAGED, identity).replace("title: Voyages", f"title: {title}")
                .replace("{field: port, type: string}", f"{{field: {field}, type: string}}")
                .replace("items: {type: object}", f"items: {item}", 1)
            )
            path = f"Knowledge Base/Records/{title}/_collection.md"
            rows = []
            for index in range(rng.randint(3, 5)):
                children = []
                for _ in range(rng.randint(1, 4)):
                    child = {field: rng.choice(options), "hours": rng.choice([None, 0, 2.5])}
                    if shape == "hidden required":
                        child["seal"] = "closed"
                    if shape not in {"required", "enum"} and rng.choice([False, True]):
                        child.pop(field)
                    children.append(child)
                rows.append({"voyage": f"Passage {index}", "tons": rng.randint(1, 20), "stops": children})
            if shape == "null row":
                rows[-1]["stops"].append(None)
            elif shape == "wrong type":
                rows[-1]["stops"][0]["hours"] = "late"
            await collection(client, path, manifest, rows)

            # Include an ordinary browse and draw both requests the engine ports and requests for Python.
            requests = [{}]
            for _ in range(8):
                choices = [
                    {"columns": rng.choice([["stops"], ["voyage", "stops"], ["voyage"]])},
                    {"sort_by": rng.choice(["voyage", "tons", "stops"]), "descending": rng.choice([True, False])},
                    {"filters": [{"column": "voyage", "value": rng.choice(rows)["voyage"]}]},
                    {"options": {"expand_child": "stops"}},
                ]
                requests.append({"limit": rng.randint(1, len(rows)), **rng.choice(choices)})
            for args in requests:
                reason = await asker.agree({"collection": identity, **args})
                assert reason in {None, "args_unported", "args_unported_expand_child", "page_unported"}, (shape, args, reason)
                equal += reason is None
                asked += 1
        print(f"Child table parity: {equal} of {asked} replies equal")
        assert equal >= asked // 3, (equal, asked)

    ask(scenario)


def test_a_link_in_a_child_row_shows_only_where_it_names_something(ask, vault_root, monkeypatch):  # noqa: F811
    """Python leaves a link that names nothing out of a child row and says nothing of it. The engine must not show it."""
    monkeypatch.setattr(query_data, "INFERENCE_ROWS", 1)  # so that a link in a later row is read for the note alone
    page = "00000000-0000-4000-8000-0000000000a1"

    async def scenario(client, asker):
        await pages(vault_root, {"Quay": page})
        await collection(client, LEGS, ESCORTED, [
            {"voyage": "Autumn", "stops": [{"port": "Quay", "pilot": f"exomem://memory/{page}"}, {"port": "Mole"}]},
            {"voyage": "Brisk", "stops": [{"pilot": f"[[{INSIGHTS}/Quay|the quay]]"}], "home": f"[[{INSIGHTS}/Quay]]"},
        ])
        shown = await asker.compare({"collection": VOYAGED}, "each link names a page")
        assert f"evermatter://memory/{page}" in json.dumps(shown["rows"]) and "exomem://memory" not in json.dumps(shown["rows"])
        for args in ({"columns": ["stops"]}, {"sort_by": "voyage", "limit": 1}, {"options": {"aggregate": "count"}}):
            await asker.compare({"collection": VOYAGED, **args}, json.dumps(args))

        async def add(row):
            await call(client, "record_memory", {
                "action": "append", "collection": LEGS, "item": row, "why": "Register a row"})

        def picked(voyage, **more):
            return {"collection": VOYAGED, "filters": [{"column": "voyage", "value": voyage}], **more}

        await add({"voyage": "Calm", "stops": [{"port": "Mole", "pilot": "[[Lost pilot]]"}]})
        oracle, served = await asker.both(picked("Calm"))
        assert "pilot" not in oracle["rows"][0]["stops"][0] and served.reason == "projected_links", oracle
        # In a row that no page shows, such a link changes nothing, also where another row has the same text.
        await add({"voyage": "Dawn", "rig": "[[Lost pilot]]"})
        for args in (picked("Autumn"), picked("Dawn"), picked("Calm", columns=["voyage"])):
            assert "links_without_page" not in await asker.compare(args, json.dumps(args))
        # A link beside the tables is read in every row, not in the first ones alone, so Python's note names it here.
        await add({"voyage": "Ebb", "rig": "[[Lost quay]]"})
        await add({"voyage": "Flood", "home": "[[Lost quay]]"})
        for args in (picked("Ebb"), picked("Ebb", columns=["rig"])):
            oracle, served = await asker.both(args)
            assert oracle["links_without_page"]["values"] == ["[[Lost quay]]"] and served.reason == "projected_links", args
        await asker.compare(picked("Autumn"), "a dead link that no shown row holds")

    ask(scenario)


def test_a_table_of_rows_with_files_shows_as_python_shows_it(ask, vault_root, monkeypatch):  # noqa: F811
    """The rows of an old register keep their files, and the table stands in the text of each."""
    async def scenario(client, asker):
        monkeypatch.setattr(records, "require_store_storage", lambda _manifest: None)
        await collection(client, LEGS, VOYAGES.replace("strategy: sqlite", "strategy: markdown-items"), TRIPS)
        await written(vault_root)
        await asyncio.to_thread(import_files, vault_root)
        shown = await asker.compare({"collection": VOYAGED}, "every row")
        # The manifest stands among the sources too.
        assert len(shown["rows"]) == len(shown["source_versions"]) - 1 == 5 and "sealed" not in json.dumps(shown["rows"])
        await walk(asker, {"collection": VOYAGED, "limit": 2}, 5)
        await asker.compare({"collection": VOYAGED, "columns": ["stops", "voyage"], "sort_by": "voyage"}, "columns")

    ask(scenario)


def test_a_number_shows_with_its_unit_and_a_unit_the_vocabulary_lost_is_not_shown_as_a_symbol(ask, monkeypatch):
    """A number without its unit, or beside a unit's key, is read as another quantity."""
    monkeypatch.setattr(query_data, "INFERENCE_ROWS", 2)  # so that a third row holds a column of its own
    manifest = HARBOR.replace("tons: {type: number}", "tons: {type: number, unit: tonne}").replace(
        "crew: {type: integer}", "crew: {type: integer}\n    length: {type: integer, unit: metre}\n"
        "    draught: {type: number, unit: metre, units: [m]}\n    boiler: {type: number, unit: bar}")

    async def scenario(client, asker):
        await collection(client, WORKS, manifest, [
            {"vessel": "Avocet", "length": 9}, {"vessel": "Brent", "tons": 2, "boiler": 1.5},
            {"vessel": "Curlew", "draught": 1.25}])
        shipped = measurement_units.units
        monkeypatch.setattr(measurement_units, "units", lambda root: {
            key: unit for key, unit in shipped(root).items() if key != "bar"})
        whole = await asker.compare({"collection": CID}, "every row")
        assert whole["units"] == {"length": "m", "tons": "t", "draught": "m"}
        assert whole["unresolved_units"] == {"boiler": "bar"}
        for args in (
            {"limit": 1}, {"columns": ["draught", "vessel", "tons"], "limit": 1}, {"columns": ["vessel"]},
            {"filters": [{"column": "vessel", "value": "Curlew"}]}, {"filters": [{"column": "vessel", "value": "Dunlin"}]},
            {"sort_by": "tons", "descending": True}, {"options": {"detail": "full"}},
            {"options": {"aggregate": "max:length"}}, {"options": {"aggregate": "sum:boiler"}}, {"options": {"aggregate": "distinct:tons"}},
        ):
            await asker.compare({"collection": CID, **args}, json.dumps(args))

    ask(scenario)


def test_a_title_finds_its_rows_and_says_which_collections_were_not_searched(ask, monkeypatch):
    """A miss that does not say so reads as "you do not have it", and a namesake without its details as the wrong row."""
    async def scenario(client, asker):
        assert (await asker.compare({"title": "Quay"}, "no collection"))["coverage"] == "complete"
        await collection(client, PILOTS, LINKS, [{"pilot": "Quay"}])
        assert (await asker.compare({"title": "Quay"}, "none is set up"))["coverage"] == "unavailable"
        charts, signals = (f"Knowledge Base/Records/{name}/_collection.md" for name in ("Charts", "Signals"))
        await collection(client, signals, SIGNALS, [{"edition": "a", "name": "Quay"}])
        await collection(client, charts, CHARTS, [
            {"edition": "First", "name": "Quay", "checked": "2030-05-01", "sheet": 4, "remark": "torn"},
            {"edition": "Second", "name": "Quay", "sheet": None},
            {"edition": "Third", "name": "quay"},
            {"edition": "Fourth", "name": "Quay \u00e9\U0001f6a2 \"north\""},
        ])
        await revise(client, charts, CHARTS.replace("[sheet, checked, edition]", "[scale, sheet, checked, edition]").replace(
            "    remark:", "    scale: {type: string}\n    remark:"))
        await call(client, "record_memory", {
            "action": "append", "collection": charts, "why": "A chart with a scale",
            "item": {"edition": "Fifth", "name": "Quay", "scale": "1:500", "checked": "2026-01-02"}})

        found = await asker.compare({"title": "Quay"}, "every collection")
        assert [row["collection"]["title"] for row in found["matches"]] == ["Charts"] * 3 + ["Signals"]
        assert {row["details"].get("scale") for row in found["matches"]} == {None, "1:500"}
        assert found["coverage"] == "partial" and "1 Records collection is not set up" in found["summary"]
        for args in (
            {"title": "Quay \u00e9\U0001f6a2 \"north\""}, {"title": "QUAY"}, {"title": "Quay", "limit": 4},
            {"title": "Quay", "collection": "charts"}, {"title": "Quay", "collection": SIGNALLED},
            {"title": "Quay", "collection": PILOTS},
        ):
            await asker.compare(args, args)
        for reason, args in {
            "page_unported": {"title": "Quay", "limit": 3},
            "name_unresolved": {"title": "Quay", "collection": "Lost register"},
            "args_unported": {"title": "Quay", "limit": 0},
        }.items():
            assert await asker.agree(args) == reason, args

        with monkeypatch.context() as patched:
            patched.setattr(record_currency, "owner_day", lambda root, day=record_currency.owner_day: dataclasses.replace(
                day(root), today=dt.date(2031, 1, 1)))
            passed = await asker.compare({"title": "Quay", "collection": "Charts"}, "a date passed since the change")
            assert sum("date_passed" in row for row in passed["matches"]) == 1
        withdrawn = context_refs.stored(structured_collections.record_ref(SIGNALLED, found["matches"][-1]["record_ref"].rsplit("/", 1)[1]))
        with monkeypatch.context() as patched:
            patched.setattr(lifecycle, "tombstoned_paths", lambda _root: frozenset({withdrawn}))
            assert await asker.agree({"title": "Quay"}) == "governance"
            assert await asker.agree({"title": "Quay", "collection": "Charts"}) is None, "a tombstone elsewhere"

        def small(state: dict) -> dict:
            return {**state, "titles": {**state["titles"], "page_bytes": 1000}}

        assert await asker.agree({"title": "Quay"}, change=small) == "page_unported"

    ask(scenario)


def test_a_header_whose_lines_do_not_show_its_keys_is_left_to_python(ask, vault_root, monkeypatch):  # noqa: F811
    """YAML ends a line, and with it a comment, at more characters than a line feed, takes a tab beside a key, and lets
    every key be indented. A quoted text can go on at the first column. A key that the engine misses or invents there
    says "not set up" of a register that a title finds, or shows the long text that a browse leaves out."""
    charts, signals = (f"Knowledge Base/Records/{name}/_collection.md" for name in ("Charts", "Signals"))
    lookup = "title_lookup:\n  field: name\n"
    indented = SIGNALS.replace("\n", "\n  ").removesuffix("  ---\n  ") + "---\n"
    shapes = {
        "indented": indented,
        "indented and quoted": indented.replace(
            "  title_lookup:", '  summary: "Written as\nlifecycle: active\nand: read"\n  title_lookup:'),
        "indented below a mark": indented.replace("---\n", "---\n--- # The signals\n", 1),
        "tab before a comment": SIGNALS.replace("title_lookup:", "title_lookup:\t# As one says: by name"),
        "tab in a key": SIGNALS.replace("title_lookup:", "title_lookup\t:"),
        **{f"line end {ord(end):x}": SIGNALS.replace(lookup, f"# Names are looked up.{end}{lookup}") for end in "\r\x85\u2028\u2029"},
        "quoted": SIGNALS.replace(lookup, 'summary: "Written as\ntitle_lookup: {field: name}\nand: read"\n'),
    }

    async def scenario(client, asker):
        await collection(client, charts, CHARTS, [{"edition": "First", "name": "Quay"}])
        await collection(client, signals, SIGNALS, [{"edition": "a", "name": "Quay"}])
        for name, manifest in shapes.items():
            assert manifest != SIGNALS, name
            await revise(client, signals, manifest.replace("title: Signals", f"title: Signals {name}"))
            # The one other register is plain, so each refusal is this header's own.
            found = await python_query(client, {"title": "Quay"})
            assert (found["coverage"], len(found["matches"])) == (("partial", 1) if name == "quoted" else ("complete", 2)), name
            assert await asker.agree({"title": "Quay"}) == "collection_shape", name
            assert await asker.agree({"title": "Quay", "collection": SIGNALLED}) == "collection_shape", name
            # A query reads the declared fields from the same lines. The invented key is none of them.
            assert await asker.agree({"collection": SIGNALLED}) == (None if name == "quoted" else "collection_shape"), name
        await revise(client, signals, SIGNALS)
        assert len((await asker.compare({"title": "Quay"}, "both are plain"))["matches"]) == 2

        monkeypatch.setattr(records, "require_store_storage", lambda _manifest: None)
        filed = FILED.replace("item_presentation:", "# The remarks are long.\u2028item_presentation:")
        await collection(client, WORKS, filed, [{"vessel": "Dunlin", "note": "Tarred in May"}])
        await written(vault_root)
        await asyncio.to_thread(import_files, vault_root)
        assert (await python_query(client, {"collection": CID}))["projection"]["omitted"] == ["note"]
        assert await asker.agree({"collection": CID}) == "collection_shape"

    ask(scenario)


def test_a_table_of_child_rows_is_seen_wherever_its_header_declares_it(ask):
    """A table can declare that a text in a child row is a link. An engine that misses the table shows the link as text."""
    calls = HARBOR.replace("    note: {type: string}\n", """    note: {type: string}
    calls:
      type: array
      items:
        type: object
        properties:
          ship: {type: string}
""")
    tables = "  tables:\n    - field: calls\n      columns: [{field: ship, type: link, link_kind: wikilink}]\n"
    label = '  summary:\n    - {field: rig, label: "Rigged\nand: ready"}\n'
    recipes = {
        "plain": f"record_presentation:\n  version: 1\n{tables}",
        "named elsewhere": f"kept: &kept\n  version: 1\n{tables}record_presentation: *kept\n",
        "below a quoted text": f"record_presentation:\n  version: 1\n{label}{tables}",
        "none": "",
    }
    # The link names no page, so a reading that finds the table leaves the row to Python. A header that this reading is
    # not sure of leaves the collection.
    reasons = {"plain": "projected_links", "named elsewhere": "collection_shape", "below a quoted text": "collection_shape"}

    async def scenario(client, asker):
        titled = CHARTS.replace("item_schema:\n", f"{recipes['plain']}item_schema:\n").replace(
            "    remark: {type: string}\n", "    calls: {type: array, items: {type: object}}\n")
        await collection(client, "Knowledge Base/Records/Charts/_collection.md", titled, [
            {"edition": "first", "name": "Quay", "calls": [{"ship": "Dunlin"}]}])
        assert await asker.agree({"title": "Quay"}) == "collection_shape"
        for number, (name, recipe) in enumerate(recipes.items(), 11):
            identity = f"00000000-0000-4000-8000-{number:012}"
            manifest = calls.replace(CID, identity).replace("Harbor works", f"Calls {name}").replace("item_schema:\n", f"{recipe}item_schema:\n")
            await collection(client, f"Knowledge Base/Records/Calls {name}/_collection.md", manifest, [
                {"vessel": "Dunlin", "calls": [{"ship": f"[[{INSIGHTS}/Quay]]"}]}])
            assert await asker.agree({"collection": identity}) == reasons.get(name), name
        # This one looks no title up, so a lookup that names it ends before it reads a title.
        assert await asker.agree({"title": "Quay", "collection": "00000000-0000-4000-8000-000000000011"}) == "collection_shape"

    ask(scenario)


def test_an_aggregate_is_pythons_value_over_the_same_rows(ask, monkeypatch):
    """A sum in another order or a distinct list that is cut without a word is a wrong answer that looks right."""
    monkeypatch.setattr(query_data, "PROFILE_MAX_DISTINCT", 3)

    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, [*VESSELS, *(
            {"vessel": f"Skiff {n}", "tons": 0.1 * n, "rig": "ketch", "note": f"~{n},5 m"} for n in range(8))])
        by_field = [f"{function}:{field}" for function in ("sum", "avg", "min", "max", "distinct", "group")
                    for field in ("tons", "crew", "note", "vessel", "rig", "afloat", "built")]
        for aggregate in ("count", " count ", " sum : tons ", *by_field):
            found = await asker.compare({"collection": CID, "options": {"aggregate": aggregate}}, aggregate)
            assert found["aggregate"] and not found["rows"], aggregate
        ketch = {"value": "ketch", "op": "eq", "column": "rig"}
        for args in (
            {"filters": [ketch], "options": {"aggregate": "sum:tons"}},
            {"filters": [ketch, {"column": "vessel", "value": "Gannet"}], "options": {"aggregate": "count"}},
            {"sort_by": "tons", "descending": True, "limit": 2, "options": {"aggregate": "distinct:rig"}},
            {"options": {"aggregate": "count", "date_from": "2000-01-01", "date_column": "built"}},
        ):
            await asker.compare({"collection": CID, **args}, args)
        for args in (
            {"options": {"aggregate": "profile"}}, {"options": {"aggregate": "sum:berths"}},
            {"columns": ["vessel"], "options": {"aggregate": "count"}},
        ):
            assert await asker.agree({"collection": CID, **args}) == "args_unported", args
        await collection(client, PILOTS, LINKS, [{"pilot": "Wren", "home": "[[Quay]]"}])
        await asker.compare({"collection": PILOTS, "options": {"aggregate": "count"}}, "a count beside links")
        assert await asker.agree({"collection": PILOTS, "options": {"aggregate": "group:pilot"}}) == "args_unported"

    ask(scenario)


def test_a_number_that_no_reply_of_the_engine_holds_is_left_to_python(ask):
    """A whole number of 2^63 or more has no place in the engine's reply. Asked for the values of its field, the engine
    must say so by name: a reply that is no answer also turns every other read away from the engine for a while."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, [{"vessel": "Dunlin", "crew": 3}, {"vessel": "Brent", "crew": 2**63 - 1}])
        for function in ("distinct", "group"):
            assert await asker.agree({"collection": CID, "options": {"aggregate": f"{function}:crew"}}) is None, "control"
        await call(client, "record_memory", {
            "action": "append", "collection": WORKS, "item": {"vessel": "Avocet", "crew": 2**63}, "why": "Register a row"})
        for function in ("distinct", "group"):
            asked = {"collection": CID, "options": {"aggregate": f"{function}:crew"}}
            assert str(2**63) in json.dumps(await python_query(client, asked)), "control: Python answers with the number"
            assert await asker.agree(asked) == "page_unported", function
            assert await asker.agree({"collection": CID, "options": {"aggregate": f"{function}:vessel"}}) is None, "the next read"

    ask(scenario)


def test_date_bounds_read_the_named_column_or_the_date(ask):
    """A bound on another column, or one that is dropped, shows rows from outside the asked days."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR.replace("    built: {type: date}", "    date: {type: date}\n    built: {type: date}"), [
            {**row, **({"date": f"2026-01-0{n + 1}"} if n else {})} for n, row in enumerate(VESSELS)])
        for bounds, count in (
            ({"date_from": "2026-01-03", "date_to": "2026-01-05"}, 3), ({"date_to": "2026-01-02"}, 2),
            ({"date_column": "built", "date_from": "2000-01-01"}, 2), ({"date_column": "moored", "date_from": "2026-01-02"}, None),
            ({"date_column": "built"}, 7),
        ):
            page = await asker.compare({"collection": CID, "columns": ["vessel"], "options": bounds}, json.dumps(bounds))
            assert count is None or page["total_matched"] == count, bounds
        await asker.compare({"collection": CID, "options": {"date_from": "2026-01-03"}}, "every column")
        await collection(client, PILOTS, LINKS, [{"pilot": "Wren"}])
        assert await asker.agree({"collection": "Pilots", "options": {"date_from": "2026-01-03"}}) == "args_unported", \
            "Python drops a bound that has no column, and says so"

    ask(scenario)


def test_every_filter_and_sort_picks_the_rows_that_python_picks(ask):
    """A coercion that differs in one operator, for one type, answers with a wrong set of rows."""
    values = {
        "vessel": ["avocet", "O", "\u00e9"],
        "built": ["1998-05-04", "2026"],
        "moored": ["2026-01-02T03:04:05Z", "2026-01-02"],
        "tons": [12, "12.0", 1e16, "9.965896606445312e-05"],
        "crew": [3, "-3"],
        "afloat": [True, "true"],
        "rig": ["sloop"],
        "note": ["10", 10, "2026-01-02", "true", ""],
    }
    refused = {}

    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        asked = 0

        async def agree(**args):
            nonlocal asked
            asked += 1
            if (reason := await asker.agree({"collection": CID, "columns": ["vessel"], **args})) is not None:
                refused[json.dumps(args)] = reason

        for column, samples in values.items():
            for op in ("eq", "ne", "gt", "gte", "lt", "lte", "contains", "icontains", "startswith"):
                for value in samples:
                    await agree(filters=[{"column": column, "op": op, "value": value}])
            for op in ("in", "nin"):
                await agree(filters=[{"column": column, "op": op, "value": samples}])
            for op in ("exists", "missing"):
                await agree(filters=[{"column": column, "op": op}])
            for descending in (False, True):
                await agree(sort_by=column, descending=descending)
        await agree(filters=[{"column": "tons", "op": "gt", "value": 1}, {"column": "crew", "op": "lt", "value": 3}])
        assert set(refused.values()) <= {"args_unported"}, refused
        assert len(refused) < asked / 10, refused

    ask(scenario)


def test_a_walk_of_the_pages_reads_each_row_once_and_ends_where_pythons_ends(ask):
    """A page that a wrong size cuts elsewhere shows a row twice or skips it when the caller goes on."""
    async def scenario(client, asker):
        rows = [{"vessel": f"Hull {n:02}", "crew": n % 3, "note": "\u00e9 \\ \"" * (n * 40)} for n in range(24)]
        await collection(client, WORKS, HARBOR, rows)
        for args in ({}, {"limit": 5}, {"sort_by": "crew", "descending": True}, {"columns": ["note"], "limit": 9}):
            await walk(asker, {"collection": CID, **args}, len(rows))

    ask(scenario)


def test_a_query_that_the_engine_does_not_port_is_refused_by_name(ask):
    """An approximate answer to one of these would look right to the caller."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS[:2])
        for reason, args in {
            "name_unresolved": {"collection": "Lost register"},
            "args_unported": {"collection": CID, "options": {"aggregate": "latest:moored"}},
        }.items():
            assert await asker.agree(args) == reason, args
        for args in (
            {"columns": ["sails"]}, {"sort_by": "sails"}, {"filters": [{"column": "sails", "value": 1}]},
            {"filters": [{"column": "berths", "value": "north"}]}, {"more": "c1.junk"},
        ):
            assert await asker.agree({"collection": CID, **args}) == "args_unported", args

    ask(scenario)


def test_a_read_whose_time_ends_is_refused_whole(ask, engine):  # noqa: F811
    """The first rows of a sort over a part of the collection, a page cut short where the time ended, or an answer
    without a save that the caller just sent, read as the whole answer."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, [{"vessel": f"Hull {n:02}", "note": f"Berth {n}"} for n in range(24)])
        args = {"collection": CID, "columns": ["vessel"], "sort_by": "vessel", "descending": True, "limit": 3,
                "filters": [{"column": "note", "op": "icontains", "value": "berth"}]}
        # The time ends at the first look at the clock, then at the second, until the read ends before it.
        looks = engine[1].with_name("looks")
        whole, refused = await python_query(client, args), 0
        while True:
            looks.write_text(str(refused))
            served = await asyncio.to_thread(asker.query, args)
            if served.status == "served":
                same_bytes(whole, served, refused)
                break
            assert (served.status, served.reason, served.reply) == ("not_served", "deadline", None), refused
            refused += 1
        looks.unlink()
        assert refused >= 24 + 3, "the time ended at each row that is read and at each row of the page"

        for args in ({}, {"title": "Hull 01"}, {"collection": CID}, {"collection": CID, "options": {"aggregate": "count"}}):
            assert await asker.agree(args, change=lambda state: {**state, "pending_saves": 2}) == "saves_pending", args

    ask(scenario)


def test_a_withheld_row_leaves_no_trace(ask, vault_root, monkeypatch):  # noqa: F811
    """A count, a page or a cursor that shows a withheld row tells the caller that the row exists."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        await collection(client, PILOTS, LINKS, [{"pilot": "Wren"}])
        pilots = {"collection": "Pilots", "columns": ["pilot"]}
        page = await asker.compare({"collection": CID, "limit": 1}, "nothing withheld")
        assert page["total_matched"] == len(VESSELS)
        hidden = page["rows"][0]["record_id"]
        row = context_refs.stored(structured_collections.record_ref(CID, hidden))
        for withdrawn in (row, WORKS):
            with monkeypatch.context() as patched:
                patched.setattr(lifecycle, "tombstoned_paths", lambda _root, value=withdrawn: frozenset({value}))
                oracle, served = await asker.both({"collection": CID})
                assert hidden not in json.dumps(oracle), withdrawn
                assert (served.status, served.reason, served.reply) == ("not_served", "governance", None), withdrawn
                assert await asker.agree(pilots) is None, "a tombstone of another collection"
        with monkeypatch.context() as patched:
            patched.setattr(lifecycle, "tombstoned_paths", lambda _root: frozenset({lifecycle.FAIL_CLOSED_TOMBSTONE}))
            assert await asker.agree(pilots) == "governance"

        write_scope(vault_root, paths="Records/Harbor works/**")
        write_rule(vault_root, ceiling=0)
        assert await asker.agree({"collection": CID}) is None, "a rule for another audience"
        write_rule(vault_root, ceiling=0, audience="owner")
        assert await asker.agree({"collection": CID}) == "governance"

    ask(scenario)


def test_a_query_is_pythons_while_the_access_file_cannot_be_used(ask, vault_root):  # noqa: F811
    """Python puts a warning to the owner on each reply then, and a reply of the engine has none."""
    async def scenario(client, asker):
        await collection(client, PILOTS, LINKS, [{"pilot": "Wren"}])
        await published(vault_root)
        rules = kbdir.managed_root(vault_root) / access.ACCESS_FILENAME
        for text, reason in (("readonly: [Notes]", None), ("readonly: [Notes]\nmine: 1", "governance"), (": [", "governance")):
            rules.write_text(f"{text}\n", encoding="utf-8")
            for args in ({}, {"collection": "Pilots", "columns": ["pilot"]}):
                assert ("access_warning" in await python_query(client, args)) == (reason is not None), (text, args)
                assert await asker.agree(args) == reason, (text, args)

    ask(scenario)


def test_the_list_of_collections_is_pythons_list(ask, vault_root, tmp_path, monkeypatch):  # noqa: F811
    """A collection left out, or a count of 0 for one that was not counted, reads as "you have none of these"."""
    async def scenario(client, asker):
        await asker.compare({}, "no collection")
        await collection(client, WORKS, HARBOR, VESSELS[:3])
        await collection(client, PILOTS, LINKS.replace("lifecycle: active\n", (
            "lifecycle: active\nclaims:\n  terms: [account, subscriptions]\n  match: {tags: [subscriptions]}\n")), [])
        await published(vault_root)
        # While a create is finishing, the client sends the list without its collection among the admitted ones.
        creating = {"change": lambda state: {**state, "admitted": state["admitted"][1:]}}
        assert await asker.agree({}, **creating) == "store_closed"
        assert await asker.agree({}) is None, "the create has finished"
        for withdrawn, reason in {f"{INSIGHTS}/Gone.md": None, WORKS: "governance"}.items():
            with monkeypatch.context() as patched:
                patched.setattr(lifecycle, "tombstoned_paths", lambda _root, value=withdrawn: frozenset({value}))
                assert await asker.agree({}) == reason, withdrawn
        held = await client.call_tool(*public_call("record_memory", {
            "action": "append", "collection": WORKS, "item": {"vessel": "Gannet", "crew": "many"}, "why": "A new hull"}),
            raise_on_error=False)
        assert "held candidate" in held.structured_content["error"]["message"]
        await call(client, "add_record", {
            "collection": "Tide readings", "item": {"mark": "Pier", "read": "2026-01-02"}, "why": "A first reading",
            "new_collection": {"natural_key": ["mark", "read"]}})
        await published(vault_root)
        for name, text in {
            "Old tracker.md": "---\ntype: tracker\ntitle: Old tracker\n---\n\n| day | mark |\n|---|---|\n| 1 | low |\n",
            "Broken/_collection.md": "---\ntype: collection\n---\n",
        }.items():
            path = vault_root / "Knowledge Base" / "Records" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        note, _ref = _write_observation(tmp_path / "draft")
        save(vault_root, note, (tmp_path / "draft" / note).read_text(encoding="utf-8"))
        # A note counts a day after it was first seen.
        seen = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
        store_runtime.read_slice(vault_root, lambda: due_state.reconcile(vault_root, now=seen))

        listed = await asker.compare({}, "each kind of member")
        rows = {row["title"]: row for row in listed["collections"]}
        assert [(row["committed"], row["held"], row["created_automatically"]) for row in rows.values()] \
            == [(3, 1, False), (0, 0, False), (1, 0, True)]
        assert rows["Pilots"]["unreflected"] == 1 and rows["Harbor works"]["unreflected"] is None
        assert listed["unreadable_manifests"] and listed["legacy_trackers"]

        # The door's time ended before it had compared the notes with the rows.
        late = {"change": lambda state: {**state, "list": {**state["list"], "unreflected": None}}}
        assert await asker.agree({}, **late) == "deadline"

    ask(scenario)


def import_days(root: Path) -> None:
    """Fill the derived collection as its owner does: upload an archive of three days, and import its files."""
    data = _archive(DAYS)
    with request_scope(owner_principal(surface="mcp")):
        kept, _ = server_transfer._preserve_members_under_guard(  # noqa: SLF001
            root, scope="harbor", category="export", filename="days.zip", stream=io.BytesIO(data), max_bytes=len(data),
            verified="upload")
    job = imported(root, collection=DERIVED, mode="start", source_ref=kept["path"], format="json-document",
                   members="samples/*", mapping=SAMPLES)
    given_up = time.monotonic() + 120
    while (state := imported(root, collection=DERIVED, mode="status", continuation=job["continuation"]))["state"] != "complete":
        assert time.monotonic() < given_up, state
        time.sleep(0.1)


def test_the_list_counts_the_rows_of_a_derived_collection_as_python_does(ask, vault_root):  # noqa: F811
    """Catches a collection that imports fill and that reads as empty in the list: its rows lie in a file of their own, not
    beside the rows of every other collection."""
    async def scenario(client, asker):
        await collection(client, SAMPLED, SAMPLED_TEXT, [])
        await published(vault_root)
        committed = lambda listed: [row["committed"] for row in listed["collections"]]  # noqa: E731
        assert committed(await asker.compare({}, "before the first import")) == [0]
        await asyncio.to_thread(import_days, vault_root)
        assert committed(await asker.compare({}, "three days of four rows")) == [12]
        assert await asker.agree({"collection": DERIVED}) == "collection_shape", "Python answers a query of it"

    ask(scenario)


def test_a_frame_without_the_governance_that_it_was_read_under_is_refused(ask):
    """The door checks the reply against this digest, so without it a change of policy would go unnoticed."""
    async def scenario(client, asker):
        await collection(client, PILOTS, LINKS, [{"pilot": "Wren"}])
        pilots = {"collection": "Pilots", "columns": ["pilot"]}
        assert await asker.agree(pilots, digests=lambda digests: digests) == "governance"
        for change, reason in (
            ({"released": False}, "governance"), ({"flat": False}, "surface"), ({"store_mode": False}, "file_mode"),
            ({"admitted": []}, "store_closed"), ({"file_titles": ["pilots"]}, "name_unresolved"),
        ):
            assert await asker.agree(pilots, change=lambda state, change=change: {**state, **change}) == reason

    ask(scenario)


def statement(text: str, **query) -> dict:
    return {"options": {"query": {"version": 1, "sql": text, **query}}}


@pytest.fixture
def ask_sql(ask, tmp_path, monkeypatch):
    """`ask`, where the owner's settings let a query bring its own SELECT."""
    if not sql_policy.STRICT_NAMES:
        pytest.skip("Python answers a statement from 3.12 on")
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"collections": {"sql_queries": True}}))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(settings))
    return ask


#: A sequence as long as its last number, from a table that the statement makes itself.
NUMBERS = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < {}) "


def test_a_statement_over_one_collection_is_pythons_answer(ask_sql):
    measured = HARBOR.replace("tons: {type: number}", "tons: {type: number, unit: tonne}")

    async def scenario(client, asker):
        await collection(client, WORKS, measured, VESSELS)
        await collection(client, LEGS, VOYAGES, TRIPS)
        whole = await asker.compare(statement('SELECT vessel, crew, tons, note FROM "Harbor works" ORDER BY vessel'), "fields")
        assert (whole["returned"], whole["units"]) == (len(VESSELS), {"tons": "t"}), "control"
        assert whole["sources"][0]["cached"] is True, "control: Python keeps the copy of a statement"
        for text in (
            f'SELECT item_key, vessel FROM "ref:{CID}" ORDER BY item_key',
            'SELECT vessel FROM "Harbor works" LIMIT 2 OFFSET 1',
            'SELECT vessel, built, moored, afloat FROM "harbor WORKS" WHERE built < \'2100\' OR afloat ORDER BY moored, vessel',
            'SELECT vessel FROM "Harbor works" WHERE vessel = \'Gannet\'',
            'SELECT count(*) FROM "Harbor works"',
            'SELECT count(*), 1 AS one FROM "Harbor works" AS h -- the rows alone',
            'SELECT rig, count(*) AS n, sum(tons) AS total, avg(crew), max(tons) FROM "Harbor works" GROUP BY rig ORDER BY n DESC, rig',
            'SELECT vessel, tons, sum(tons) OVER (ORDER BY vessel) AS running FROM "Harbor works" ORDER BY vessel;',
            'SELECT upper(vessel), round(tons, 1), length(note), typeof(crew), tons / 3, tons FROM "Harbor works" ORDER BY vessel',
            'SELECT vessel AS name, tons AS name, tons, tons FROM "Harbor works" ORDER BY vessel',
            'SELECT vessel, b.value FROM "Harbor works", json_each(berths) AS b ORDER BY vessel, b.value',
            'SELECT vessel, berths, keeper, keeper ->> \'$.name\' AS keeper_name FROM "Harbor works" WHERE keeper IS NOT NULL',
            'WITH named AS (SELECT vessel, crew FROM "Harbor works") SELECT max(crew), min(vessel) FROM named',
            'WITH idle AS (SELECT * FROM Voyages) SELECT vessel FROM "Harbor works" ORDER BY vessel DESC',
            "SELECT * FROM Voyages ORDER BY voyage",
            'SELECT * FROM "Harbor works" ORDER BY vessel',
            'SELECT moored__day, count(*) AS calls FROM "Harbor works" GROUP BY moored__day ORDER BY moored__day',
            "SELECT 1 AS one, 2.50 AS two, NULL, '\u00c9 \"' AS four",
            "VALUES (1, 'a'), (2, NULL)",
            'SELECT vessel, tons FROM "Harbor works" UNION ALL VALUES (\'none\', 0.5) ORDER BY 1',
        ):
            await asker.compare(statement(text), text)
        # SQLite names the type of one SELECT only, so Python shows no unit for the rows of two.
        both = 'SELECT vessel, tons FROM "Harbor works" UNION ALL SELECT vessel, tons FROM "Harbor works" WHERE crew = 3 ORDER BY 1'
        assert await asker.agree(statement(both), compared=True) is None
        await asker.compare(statement('SELECT crew FROM "Harbor works"', execution_profile="analytics", mode="execute"), "profile")

    ask_sql(scenario)


def test_a_statement_names_a_kept_copy_only_while_python_holds_it(ask_sql, vault_root):  # noqa: F811
    """A caller who is told of a copy that is not there, and a copy that is never made because nobody asks the worker."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        await collection(client, CALLS, BELLS, [{"call": "dawn", "rung": "2026-01-02T23:30:00Z"}])

        async def stands(text: str, **said) -> bool:
            served = await asyncio.to_thread(asker.query, statement(text))
            assert served.served, (text, served.reason)
            with (request_scope(owner_principal(surface="mcp")),
                  read_door_serve._store_view(vault_root) as store):  # noqa: SLF001 - the view of the door itself
                sources = [{**source, **said} for source in served.reply["sources"]]
                return read_door_records.copies_stand(store, {**served.reply, "sources": sources})

        async def python(text: str) -> bool:
            return (await client.call_tool("query_records", statement(text))).structured_content["sources"][0]["cached"]

        for text in ('SELECT vessel, tons FROM "Harbor works" ORDER BY vessel', 'SELECT count(*) FROM "Harbor works"',
                     'SELECT vessel FROM "Harbor works"'):
            assert [await stands(text), await python(text), await stands(text), await python(text)] == [False, False, True, True], text
        await call(client, "record_memory", {
            "action": "append", "collection": WORKS, "item": {**VESSELS[0], "vessel": "Gannet"}, "why": "Register a row"})
        assert [await stands(text), await python(text), await stands(text)] == [False, False, True], "a row came"
        assert not await stands(text, cached=False), "the answer says of a kept copy that nobody kept it"
        day = "SELECT rung__day FROM Calls"
        assert [await stands(day), await python(day), await python(day)] == [True, False, False], "a day is copied each time"

    ask_sql(scenario)


def test_a_statement_reads_the_day_of_the_place_where_an_instant_was_written(ask_sql):
    """A row counted on the wrong day, or on a day that nobody wrote, changes every sum by day."""
    late = "2026-01-02T23:30:00"
    rung = [("shifted", f"{late}Z", "+02:00"), ("open", f"{late}Z", None), ("written", f"{late}+02:00", None),
            ("moved", f"{late}-05:00", "+05:00"), ("same", f"{late}-05:00", "-05:00"), ("unknown", f"{late}+02:00", "-00:00"),
            ("zulu", f"{late}+02:00", "Z"), ("odd", f"{late}+02:00", "east"), ("unsaid", f"{late}-00:00", None),
            ("silent", None, "+02:00")]

    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS[:1])
        await collection(client, CALLS, BELLS, [
            {"call": call, **{name: value for name, value in (("rung", at), ("zone", zone)) if value is not None}}
            for call, at, zone in rung])
        shown = await asker.compare(statement("SELECT call, rung__day, rung FROM Calls ORDER BY call"), "each call")
        assert {call: day for call, day, _ in shown["rows"] if day is not None} == {
            "shifted": "2026-01-03", "written": "2026-01-02", "moved": "2026-01-03", "same": "2026-01-02"}, "control"
        for text in ("SELECT rung__day, count(*) FROM Calls GROUP BY 1 ORDER BY 1", "SELECT count(rung__day), max(zone) FROM Calls"):
            await asker.compare(statement(text), text)

    ask_sql(scenario)


def test_a_statement_shows_links_as_python_shows_them_or_leaves_them_to_python(ask_sql, vault_root):  # noqa: F811
    """A row that hides a link, or shows a dead one without Python's note on it."""
    quay, mole = "00000000-0000-4000-8000-0000000000a1", "00000000-0000-4000-8000-0000000000a2"

    async def scenario(client, asker):
        await pages(vault_root, {"Quay": quay, "Mole": mole})
        page = f"exomem://memory/{quay}"
        await collection(client, PILOTS, LINKS, [
            {"pilot": "Wren", "home": f"[[{INSIGHTS}/Quay]]"},
            {"pilot": "Rook", "home": f"[[{INSIGHTS}/Mole|the mole]]", "routes": []},
            {"pilot": "Knot", "home": page, "routes": [page, f"[[{INSIGHTS}/Mole#Tide]]"]},
            {"pilot": "Teal", "watch": {"berth": page, "relief": None, "hour": "06:00"}},
        ])
        shown = await asker.compare(statement("SELECT * FROM Pilots ORDER BY pilot"), "every column")
        assert "exomem://" not in json.dumps(shown["rows"]) and "evermatter://" in json.dumps(shown["rows"]), "control"
        for text in (
            "SELECT home, count(*) FROM Pilots GROUP BY home ORDER BY home",
            "SELECT pilot FROM Pilots WHERE routes IS NULL ORDER BY pilot",
            "SELECT pilot, r.value FROM Pilots, json_each(routes) AS r ORDER BY pilot, r.value",
            "SELECT watch ->> '$.berth', length(home) FROM Pilots ORDER BY pilot",
        ):
            await asker.compare(statement(text), text)

        for row in ({"pilot": "Dunlin", "relay": "[[Lost quay]]"}, {"pilot": "Eider", "routes": ["[[Lost mole]]"]},
                    {"pilot": "[[Lost quay]]"}):
            await call(client, "record_memory", {
                "action": "append", "collection": LINKED, "item": row, "why": "Register a row"})
        for text, reason in {
            "SELECT relay FROM Pilots": "projected_links",
            "SELECT routes FROM Pilots": "projected_links",
            "SELECT pilot FROM Pilots WHERE relay IS NULL": "projected_links",
            "SELECT count(relay), count(DISTINCT routes) FROM Pilots": None,
            "SELECT pilot FROM Pilots WHERE relay IS NOT NULL": None,
            "SELECT pilot FROM Pilots ORDER BY pilot": None,
        }.items():
            assert await asker.agree(statement(text)) == reason, text
        # Python keeps room for its note when it cuts the page, also where the page then needs none.
        text = NUMBERS.format(900) + "SELECT x, printf('%.80c', 'x'), home FROM n, Pilots WHERE home IS NOT NULL ORDER BY x, home"
        assert await asker.agree(statement(text)) == "projected_links", "a page that is full"

    ask_sql(scenario)


def test_a_statement_that_reads_two_tables_is_pythons_answer(ask_sql):
    """The two releases of SQLite may read the tables of a join in another order, so the caller gets Python's rows."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        await collection(client, LEGS, VOYAGES, TRIPS)
        for text in (
            'SELECT h.vessel, v.voyage, h.tons + v.tons FROM "Harbor works" AS h JOIN Voyages AS v ON v.rig = h.rig ORDER BY 1, 2',
            f'SELECT a.vessel, b.crew FROM "ref:{CID}" AS a JOIN "Harbor works" AS b USING (item_key) ORDER BY a.vessel',
            'SELECT vessel FROM "Harbor works" WHERE rig IN (SELECT rig FROM Voyages WHERE tons > 1) ORDER BY vessel',
            'SELECT count(*) FROM "Harbor works" NATURAL JOIN Voyages',
            'SELECT vessel AS name FROM "Harbor works" UNION SELECT voyage FROM Voyages ORDER BY name LIMIT 9',
            'SELECT vessel, tons FROM "Harbor works" UNION ALL SELECT voyage, tons FROM Voyages ORDER BY 1',
        ):
            assert await asker.agree(statement(text), compared=True) is None, text

        def older(state: dict) -> dict:
            return {**state, "sql": {**state["sql"], "sqlite": "3.0.0"}}

        assert await asker.agree(statement(text), change=older) == "sqlite_version"
        assert await asker.agree(statement("SELECT voyage FROM Voyages"), change=older) is None, "one table"

        def fewer(state: dict) -> dict:
            most = {"max_row_visits": len(VESSELS) + len(TRIPS) - 1}
            bounds = {name: json.dumps({**json.loads(text), **most}, separators=(",", ":"))
                      for name, text in state["sql"]["bounds"].items()}
            return {**state, "sql": {**state["sql"], "bounds": bounds}}

        assert await asker.agree(statement(text), change=fewer, compared=True) == "statement_refused", "a row too many"

    ask_sql(scenario)


def test_a_long_result_of_a_statement_is_cut_where_python_cuts_it(ask_sql):
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        rows = await asker.compare(statement(NUMBERS.format(1500) + "SELECT x FROM n"), "rows")
        assert (rows["returned"], rows["has_more"]) == (1000, True)
        for width in (59, 60, 61, 200):
            text = (NUMBERS.format(900) + f"SELECT x, printf('%.{width}c', 'x') AS \"\u00e9\", h.vessel, h.tons "
                    'FROM n, "Harbor works" AS h ORDER BY x, h.vessel')
            cut = await asker.compare(statement(text), text)
            assert cut["has_more"] and 0 < cut["returned"] < 1000, "control: the bytes end the page"
        assert await asker.agree(statement("SELECT printf('%.70000c', 'x')")) == "statement_refused"

    ask_sql(scenario)


def test_a_statement_that_the_engine_does_not_answer_is_refused_by_name(ask_sql):
    """Python names what to change in a statement, and looks up the row that a reference names."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS[:2])
        await collection(client, CALLS, BELLS, [{"call": "first", "vessel": "Dunlin"}])
        for reason, texts in {
            "statement_refused": (
                'SELECT sails FROM "Harbor works"', 'SELECT "vessels" FROM "Harbor works"', 'DELETE FROM "Harbor works"',
                "CREATE TABLE kept AS SELECT 1", 'PRAGMA table_info("Harbor works")', "SELECT load_extension('x')",
                "SELECT random()", "SELECT sqlite_version()", "SELECT count(*) FROM sqlite_schema",
                "QUERY PLAN SELECT 1", "SELECT count(*) FROM pragma_compile_options", "SELECT name FROM sqlite_schema",
                'SELECT vessel FROM "Harbor works:text"', "SELECT 1; SELECT 2", 'SELECT 1; DROP TABLE "Harbor works"', "SELECT x'00'",
                "SELECT ?", 'SELECT vessel FROM main."Harbor works"', "SELECT", "SELECT 9e999",
            ),
            "statement_column": ("SELECT vessel__ref FROM Calls", "SELECT * FROM Calls"),
            "name_unresolved": ("SELECT 1 FROM Wharf", f'SELECT 1 FROM "ref:{LOGGED}"'),
        }.items():
            for text in texts:
                assert await asker.agree(statement(text)) == reason, text
        plain = 'SELECT vessel FROM "Harbor works"'
        for query in ({"version": 2}, {"mode": "preview"}, {"execution_profile": "fast"}, {"sql": "  "}, {"sails": 1}, {"sql": 3},
                      {"sql": plain + " " * 70_000}):
            assert await asker.agree(statement(plain, **query) if "sql" not in query else {
                "options": {"query": {"version": 1, **query}}}) == "args_unported_query", query
        for beside in ({"limit": 1}, {"collection": CID}, {"columns": ["vessel"]}):
            assert await asker.agree({**statement(plain), **beside}) == "args_unported", beside

    ask_sql(scenario)


def test_a_statement_reads_no_collection_that_withholds_a_row(ask_sql, vault_root, monkeypatch):  # noqa: F811
    """A sum or a missing key tells the caller of a withheld row as clearly as the row does."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        await collection(client, LEGS, VOYAGES, TRIPS)
        single, other = statement('SELECT count(*) FROM "Harbor works"'), statement("SELECT count(*) FROM Voyages")
        joined = [statement(f"SELECT count(*) FROM {tables}") for tables in (
            '"Harbor works" JOIN Voyages USING (rig)', f'Voyages JOIN "ref:{CID}" USING (rig)')]
        hidden = (await python_query(client, {"collection": CID, "limit": 1}))["rows"][0]["record_id"]
        row = context_refs.stored(structured_collections.record_ref(CID, hidden))
        for withdrawn in (row, WORKS):
            with monkeypatch.context() as patched:
                patched.setattr(lifecycle, "tombstoned_paths", lambda _root, value=withdrawn: frozenset({value}))
                for args in (single, *joined):
                    assert await asker.agree(args, compared=True) == "governance", (withdrawn, args)
                assert await asker.agree(other) is None, withdrawn

        write_scope(vault_root, paths="Records/Harbor works/**")
        write_rule(vault_root, ceiling=0)
        assert await asker.agree(single) is None, "a rule for another audience"
        write_rule(vault_root, ceiling=0, audience="owner")
        for args in (single, *joined):
            assert await asker.agree(args, compared=True) == "governance", args

    ask_sql(scenario)


def children(pid: int) -> list[Path]:
    """The processes that a process started and that did not end yet."""
    started = [task.read_text().split() for task in Path(f"/proc/{pid}/task").glob("*/children")]
    return [Path("/proc", child) for children in started for child in children]


@pytest.mark.skipif(sys.platform != "linux", reason="the test reads the process from /proc")
def test_a_statement_runs_in_a_bounded_process_that_ends_with_its_read(
    ask_sql, engine, monkeypatch, _query_deadline_off_the_runner_clock,  # noqa: F811
):
    """No clock of SQLite stops every statement, and the engine holds the store and the caller's other reads."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS[:1])
        process, socket_path = engine
        endless = statement(NUMBERS.format("x + 1") + "SELECT count(*) FROM n")
        with monkeypatch.context() as shipped:
            shipped.setitem(runtime.PROFILES, "interactive", _query_deadline_off_the_runner_clock["interactive"])
            read = asyncio.create_task(asyncio.to_thread(asker.query, endless))
            async with asyncio.timeout(60):
                while True:
                    assert not read.done(), read.result()
                    bounded = [child for child in children(process.pid) if _limits(child).get("Max cpu time") == "1"]
                    if bounded:
                        break
                    await asyncio.sleep(0.005)
            child, limits = bounded[0], _limits(bounded[0])
            assert (limits["Max file size"], limits["Max core file size"]) == ("0", "0")
            assert limits["Max address space"] == str(1024**3)
            assert (child / "environ").read_bytes() == b""
            assert {name.name for name in (child / "fd").iterdir()} == {"0", "1", "2"}
            refused = await read
        assert (refused.status, refused.reason) == ("not_served", "statement_refused")
        assert children(process.pid) == []

        # The time of the read ends while the process still works.
        looks = socket_path.with_name("looks")
        looks.write_text("12")
        refused = await asyncio.to_thread(asker.query, endless)
        looks.unlink()
        assert (refused.status, refused.reason) == ("not_served", "deadline")
        assert children(process.pid) == []
        assert await asker.agree(statement("SELECT 1 AS one")) is None, "the next read"

    ask_sql(scenario)


@pytest.mark.skipif(sys.platform != "linux", reason="the test reads the process from /proc")
@pytest.mark.skipif(not sql_policy.STRICT_NAMES, reason="Python answers a statement from 3.12 on")
@pytest.mark.parametrize(("counted", "told"), [(False, ["Answer"]), (True, [])])
def test_the_process_of_a_statement_does_not_trust_the_engine_that_starts_it(built_engine, counted, told):  # noqa: F811
    """A mistake of the engine: it leaves a file open, or sends a statement a table without the column that it reads."""
    start = {
        "sql": "SELECT vessel FROM works", "functions": [], "table_functions": [], "cpu_seconds": 5,
        "discovery_limits": sql_policy.DISCOVERY_LIMITS, "run_limits": sql_policy.SANDBOX_LIMITS}
    table = {"names": ["works"], "columns": [["vessel", ""]], "unread": counted}
    run = {"types": [], "beside": 0, "most_bytes": 1000, "most_rows": 10}
    inherited, other = os.pipe()
    with subprocess.Popen([built_engine, "run-statement"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={},
                          pass_fds=(inherited,)) as process:
        os.close(inherited)
        os.close(other)

        def send(*lines) -> None:
            process.stdin.write(b"".join(json.dumps(line).encode() + b"\n" for line in lines))
            process.stdin.flush()

        send(start)
        assert json.loads(process.stdout.readline()) == {"Missing": "works"}
        assert {name.name for name in Path(f"/proc/{process.pid}/fd").iterdir()} == {"0", "1", "2"}
        send({"Table": table})
        assert ["works", "vessel"] in json.loads(process.stdout.readline())["Compiled"]["reads"]
        send({"Table": table}, {"Rows": [["Dunlin"]]}, {"Run": run})
        process.stdin.close()
        assert [name for line in process.stdout for name in json.loads(line)] == told


def _limits(process: Path) -> dict[str, str]:
    """The hard limits of a process by their names, or none where it ended."""
    try:
        lines = (process / "limits").read_text().splitlines()[1:]
    except OSError:
        return {}
    return {line[:26].strip(): line[26:].split()[1] for line in lines}
