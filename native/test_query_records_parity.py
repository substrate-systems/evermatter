"""Query records through Python and through the built read engine at one store revision, and compare the replies.

Python is the oracle: a query that the engine serves gives Python's reply byte for byte, and a query that it does
not port is refused with its named reason.

``PYTHONPATH=tests pytest -p conftest native/test_query_records_parity.py``
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime as dt
import functools
import io
import json
import random
import sqlite3
import time
import uuid
from contextlib import nullcontext
from pathlib import Path

import httpx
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
    command_surface,
    context_refs,
    due_state,
    kbdir,
    measurement_units,
    query_data,
    read_door_records,
    read_engine_client,
    record_currency,
    record_page,
    records,
    row_name_index,
    server_rest,
    server_transfer,
    structured_collections,
)
from evermatter import server as server_module
from evermatter.collection_store import connection, ownership, served_import, typed_storage
from evermatter.collection_store import runtime as store_runtime
from evermatter.governance import egress, lifecycle
from evermatter.governance.principal import owner_principal, request_scope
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


def with_a_list_in_the_key(manifest: str) -> str:
    return manifest.replace("natural_key: [edition]", "natural_key: [edition, tags]").replace(
        "    remark:", "    tags: {type: array, items: {type: string}}\n    remark:")


WORKS = "Knowledge Base/Records/Harbor works/_collection.md"

LOG = "Knowledge Base/Records/Watch log/_collection.md"

PILOTS = "Knowledge Base/Records/Pilots/_collection.md"

LEGS = "Knowledge Base/Records/Voyages/_collection.md"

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


def engine_query(engine_client, root: Path, args: dict, *, rest=False, change=lambda state: state, digests=None, **frame):
    """Ask the engine as the door does: for a call of `query_records`, or for one over REST."""
    surface = server_rest.surface() if rest else PUBLIC
    with capabilities.active_surface(surface), request_scope(owner_principal(surface="rest")) if rest else nullcontext():
        state = read_engine_client.records_frame_state(
            root, leaf(args), flat=command_surface.serves_no_rendered() if rest else True, pending_saves=0,
            unreflected=None if args else read_engine_client.unreflected_counts(root))

    def governed(sent: dict) -> dict:
        return {**sent, "governance": read_engine_client.governance_digest(root)}

    def with_names(store: dict) -> dict:
        """Grant the index of row names, as the door does for a title."""
        names = state["titles"] and state["titles"]["names"]
        path = Path(store["root"]) / names["file"] if names else None
        if path is None or not path.exists():
            return store
        return {**store, "files": {**store["files"], path.name: read_engine_client.file_identity(path)}}

    reply = engine_read(
        engine_client, root, leaf(args), "records", state=lambda _state: {"records": change(state)},
        digests=digests or governed, store=with_names, **frame)
    # The door asks nobody about a call that it knows to go back, so it must know no call that the engine answers.
    known = read_door_records.known_refusal(leaf(args))
    assert known in (None, "full_list", reply.reason), (args, known, reply.reason)
    return reply


def reply_alone(reply: dict) -> dict:
    """A reply without what the server adds to each one."""
    return {key: value for key, value in reply.items() if key not in ("store", "reporting_detail")}


async def with_its_links(ask) -> dict:
    """Python's reply once its index of links is there. For a moment after a save it is not, and Python then leaves out a
    link that it could not look up, or refuses to select on one. The engine reads the stored index and has no such moment."""
    async with asyncio.timeout(60):
        while True:
            reply = await ask()
            # Over REST the reply is one level down, and an error keeps its code in one of two places.
            held = reply.get("data") or reply
            error = reply.get("error") or {}
            if "unresolved_links" not in held and "LINK_INDEX_WARMING" not in json.dumps(error):
                return reply
            await asyncio.sleep(0.2)


async def python_query(client, args: dict) -> dict:
    async def ask() -> dict:
        result = await client.call_tool("query_records", args, raise_on_error=False)
        return reply_alone(result.structured_content)

    return await with_its_links(ask)


def at_no_time(reply: dict) -> dict:
    """A reply over REST without the moment at which its text was made. Both sides write one of now, in one form."""
    if "rendered" not in reply:
        return reply
    made = json.loads(reply["rendered"])["generated_at"]
    moment = dt.datetime.fromisoformat(made)
    assert moment.isoformat().replace("+00:00", "Z") == made
    assert abs(dt.datetime.now(dt.UTC) - moment) < dt.timedelta(minutes=5), made
    return {**reply, "rendered": reply["rendered"].replace(made, "", 1)}


def same_bytes(oracle: dict, served: read_engine_client.EngineReply, shape) -> None:
    """The client gets the same JSON text: the same members in the same order, and 1, 1.0 and true kept apart."""
    assert (served.status, served.reason, served.intents) == ("served", None, []), (shape, oracle)
    assert json.dumps(served.reply) == json.dumps(oracle), shape


class Asker:
    """One question put to Python and to the engine, and once more over REST."""

    def __init__(self, client, query, rest: httpx.AsyncClient):
        self.client, self.query, self.rest = client, query, rest

    async def both(self, args: dict, **frame) -> tuple[dict, read_engine_client.EngineReply]:
        oracle = await python_query(self.client, args)
        served = await asyncio.to_thread(self.query, args, **frame)
        # A continuation belongs to one form of the page. `walk` follows those of each.
        if args and not frame and "more" not in args:
            await self.agree_over_rest(args, flat=served)
        return oracle, served

    async def both_over_rest(self, args: dict) -> tuple[dict, read_engine_client.EngineReply]:
        """The body of Python's response, and the engine's reply to the door."""
        async def ask() -> dict:
            return (await self.rest.post("/api/record_memory", json=leaf(args))).json()

        return await with_its_links(ask), await asyncio.to_thread(self.query, args, rest=True)

    async def agree_over_rest(self, args: dict, *, flat: read_engine_client.EngineReply) -> None:
        """The engine serves Python's reply over REST wherever it serves the ``flat`` one. It may hand back only what
        Python refuses there, or what Python puts a note on: it reads each row of the query, not those of a page alone."""
        oracle, served = await self.both_over_rest(args)
        if served.status == "served":
            assert oracle["success"], (args, oracle)
            same_bytes(at_no_time(reply_alone(oracle["data"])), dataclasses.replace(served, reply=at_no_time(served.reply)),
                       f"over REST: {args}")
        elif flat.status == "served":
            data = oracle.get("data") or {}
            # The door cannot word the refusal of a field over REST, so the engine hands the call back as a bad frame.
            known = {"page_unported": data.get("withheld"), "projected_links": "links_without_page" in data,
                     "bad_frame": "column_note" in data}
            assert not oracle["success"] or known.get(served.reason), (args, served.reason, oracle)

    async def compare_over_rest(self, args: dict, shape: str) -> dict:
        oracle, served = await self.both_over_rest(args)
        assert oracle["success"], (shape, oracle)
        oracle = at_no_time(reply_alone(oracle["data"]))
        assert served.status == "served", (shape, served.reason, oracle)
        same_bytes(oracle, dataclasses.replace(served, reply=at_no_time(served.reply)), f"over REST: {shape}")
        return oracle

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

    async def refusal(self, args: dict) -> str:
        """The code of a refusal that the engine gives in Python's own words."""
        oracle, served = await self.both(args)
        assert list(oracle) == ["error"], (args, oracle)
        same_bytes(oracle, served, args)
        return oracle["error"]["code"]

    async def left(self, args: dict, reason: str, **frame) -> dict:
        """Python's reply to a question that the engine leaves to it for this reason."""
        oracle, served = await self.both(args, **frame)
        assert (served.status, served.reason, served.reply) == ("not_served", reason, None), (args, oracle)
        return oracle


async def walk(asker: Asker, args: dict, rows: int) -> None:
    """Compare every page of a query, which together show ``rows`` rows once each. The pages over REST end elsewhere."""
    for compare in (asker.compare, asker.compare_over_rest):
        seen, more = [], None
        while True:
            page = await compare({**args, **({"more": more} if more else {})}, f"{args} {more}")
            seen += [row["record_id"] for row in page["rows"]]
            if (more := page["continuation"]) is None:
                break
        assert len(seen) == len(set(seen)) == rows, (compare.__name__, args)


@pytest.fixture
def ask(vault_root, engine, monkeypatch):  # noqa: F811
    """Run ``scenario(client, asker)`` against a server on the vault and an engine beside it."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "an-invented-key")

    async def run(scenario):
        server = server_module.build_server(require_auth=False)
        rest = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.http_app(middleware=server_module.http_middleware(server))),
            base_url="http://testserver", timeout=None, headers={"Authorization": "Bearer an-invented-key"})
        async with Client(server) as client, rest:
            await scenario(client, Asker(client, functools.partial(engine_query, engine_client, vault_root), rest))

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
        # Four of the seven vessels have no build date. Fulmar's note is empty, and one note sorts after "zz".
        for column, op, value, count in (("built", "lte", "2026-12-31", 2), ("built", "gt", "1990-01-01", 3), ("note", "lt", "zz", 5)):
            found = await asker.compare({"collection": CID, "filters": [{"column": column, "op": op, "value": value}]}, column)
            assert found["total_matched"] == count, (column, op)
            await asker.compare_over_rest({"collection": "Harbor works", **args}, shape)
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
            {"columns": ["vessel", "parent_record_id"]}, {"sort_by": "record_id"},
            {"filters": [{"column": "item_version", "value": rows[0]["item_version"]}]},
        ):
            assert await asker.agree({"collection": CID, **args}) == "args_unported", args
        for args in ({"columns": ["child_index"]}, {"columns": ["jetty"]}, {"filters": [{"column": "jetty", "value": "north"}]}):
            assert await asker.refusal({"collection": CID, **args}) == "INVALID_RECORD_QUERY_FIELD", args

    ask(scenario)


def test_a_field_named_as_a_rows_id_keeps_its_name_where_the_row_leaves_it_out(ask):
    """A row's own id under the name of an empty field reads as the value of that field."""
    async def scenario(client, asker):
        tagged = HARBOR.replace("    tons: {type: number}", "    tons: {type: number}\n    id: {type: string}")
        await collection(client, WORKS, tagged, [{"vessel": "Dunlin", "id": "Hull mark", "tons": 2}, {"vessel": "Brent", "tons": 1}])
        for args in ({}, {"columns": ["vessel"]}, {"sort_by": "tons"}, {"filters": [{"column": "id", "op": "missing"}]}):
            found = await asker.compare({"collection": CID, **args}, args)
            assert all(row["row_id"] and row.get("id") in (None, "Hull mark") for row in found["rows"]), found
        latest = await asker.compare({"collection": CID, "options": {"aggregate": "latest:vessel"}}, "latest")
        assert latest["aggregate"]["row"]["row_id"], latest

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
        # Python respells an old reference in a filter on a link, and repeats and fingerprints the query respelled.
        old = {"column": "home", "value": page}
        assert await asker.agree({"collection": LINKED, "filters": [old]}) == "args_unported"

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


def test_a_filter_or_sort_by_a_link_reads_what_a_row_shows(ask, vault_root, monkeypatch):  # noqa: F811
    """A row shows a reference in the current scheme, whichever one it stored, and Python selects by what it shows."""
    quay, mole = "00000000-0000-4000-8000-0000000000a1", "00000000-0000-4000-8000-0000000000a2"
    berth = f"[[{INSIGHTS}/Quay]]"

    async def scenario(client, asker):
        await pages(vault_root, {"Quay": quay, "Mole": mole})
        # The store keeps these two references in the old scheme, and a row shows them as they are written here.
        page, other = f"evermatter://memory/{quay}", f"evermatter://memory/{mole}"
        rows = [
            {"pilot": "Wren", "home": berth},
            {"pilot": "Rook", "home": other, "routes": [berth]},
            {"pilot": "Knot", "home": f"[[{INSIGHTS}/Mole]]", "relay": page},
            {"pilot": "Teal"},
            {"pilot": "Smew", "home": page},
        ]
        await collection(client, PILOTS, LINKS, rows)

        def linked(**args):
            return {"collection": LINKED, **args}

        def home(op, value=None):
            return {"column": "home", "op": op, **({} if value is None else {"value": value})}

        # Python refuses to select by a link while it builds its index of links.
        async with asyncio.timeout(120):
            while "error" in await python_query(client, linked(sort_by="home")):
                await asyncio.sleep(0.2)

        for where, pilots in (
            (home("eq", page), ["Smew"]), (home("eq", ""), ["Teal"]), (home("missing"), ["Teal"]),
            (home("contains", "Quay"), ["Wren"]), (home("in", [page, other]), ["Rook", "Smew"]),
            (home("ne", page), ["Knot", "Rook", "Teal", "Wren"]), (home("exists"), ["Knot", "Rook", "Smew", "Wren"]),
            (home("startswith", "[["), ["Knot", "Wren"]), (home("gt", "c"), ["Rook", "Smew"]),
        ):
            shown = await asker.compare(linked(filters=[where]), json.dumps(where))
            assert sorted(row["pilot"] for row in shown["rows"]) == pilots, (where, shown)
        for args in (
            linked(sort_by="home"), linked(sort_by="home", descending=True, columns=["pilot", "home"]),
            linked(sort_by="relay"), linked(filters=[home("exists")], columns=["pilot"]),
            linked(filters=[home("exists")], options={"aggregate": "count"}),
        ):
            await asker.compare(args, json.dumps(args))
        await walk(asker, linked(sort_by="home", limit=2), 5)
        await walk(asker, linked(filters=[home("exists")], limit=1), 4)
        # A group and a list of the values of a link are of what the rows show, also beside another column.
        for aggregate in ("group:home", "distinct:home", "group:relay", "distinct:pilot", "count"):
            await asker.compare(linked(options={"aggregate": aggregate}, filters=[home("ne", berth)]), aggregate)
            await asker.compare(linked(options={"aggregate": aggregate}), aggregate)
        grouped = await asker.compare(linked(options={"aggregate": "group:home"}), "the pages that rows name")
        assert page in [group["value"] for group in grouped["aggregate"]["groups"]], grouped
        # Python reads a number out of a text, and prints a list.
        for aggregate in ("max:home", "sum:home", "group:routes"):
            assert await asker.agree(linked(options={"aggregate": aggregate})) == "args_unported", aggregate
        # Python compares a list of links as it prints a list, which the port does not decide.
        for args in (linked(sort_by="routes"), linked(filters=[{"column": "routes", "op": "contains", "value": "Quay"}])):
            assert await asker.agree(args) == "args_unported", args

        # A caller that something could be withheld from reads a link with no page as no value, and selects by that.
        with monkeypatch.context() as patch:
            patch.setattr(egress, "caller_restricted", lambda *given, **named: True)
            for args in (linked(sort_by="home"), linked(options={"aggregate": "group:home"})):
                served = await asyncio.to_thread(asker.query, args)
                assert (served.status, served.reason, served.reply) == ("not_served", "args_unported", None), args

        for row in ({"pilot": "[[Lost quay]]", "home": berth}, {"pilot": "Dunlin", "relay": "[[Lost quay]]"},
                    {"pilot": "Ruff", "home": "[[Gone berth]]"}):
            await call(client, "record_memory", {
                "action": "append", "collection": LINKED, "item": row, "why": "Register a row"})
        # A link with no page is no missing value: the owner reads its text.
        shown = await asker.compare(linked(filters=[home("missing")], columns=["pilot"]), "a dead link is a value")
        assert sorted(row["pilot"] for row in shown["rows"]) == ["Dunlin", "Teal"], shown
        # A group of a column that holds no dead link text is served, and one that does carries Python's note.
        await asker.compare(linked(options={"aggregate": "group:pilot"}, filters=[home("eq", other)]), "a group of pages")
        seen = {}
        for args in (
            # The dead link is in a field that the query never names, of a row that it does not select. Python read it
            # to select by `home`, and its note names the equal text that a selected row shows. A save may store the page of
            # a link as its reference.
            linked(filters=[home("in", [berth, page])], columns=["pilot"]),
            linked(filters=[home("eq", "[[Gone berth]]")]),
            linked(options={"aggregate": "group:home"}),
            linked(options={"aggregate": "distinct:pilot"}),
        ):
            oracle, served = await asker.both(args)
            noted = (oracle.get("links_without_page") or {}).get("values")
            replied = oracle.get("error") or oracle.get("rows") or oracle.get("aggregate")
            seen[json.dumps(args["filters"] if "filters" in args else args["options"])] = (served.reason, noted, replied)
        assert all(reason == "projected_links" and noted for reason, noted, _ in seen.values()), seen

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
        # A column of the child rows is none of the collection, and what reads the rows themselves stays with Python.
        for args in (
            {"columns": ["port"]}, {"columns": ["goods", "port"]}, {"filters": [{"column": "port", "value": "Mole"}]},
            {"columns": ["child_index"]}, {"options": {"aggregate": "sum:hours"}},
        ):
            assert await asker.refusal({"collection": VOYAGED, **args}) == "INVALID_RECORD_QUERY_FIELD", args
        beside, _ = await asker.both({"collection": VOYAGED, "columns": ["stops", "goods"]})
        assert beside["column_note"].startswith("There is no column 'goods' that you can read"), beside
        assert beside["rows"] and all("goods" not in row for row in beside["rows"]), beside
        for args in (
            {"filters": [{"column": "stops", "op": "exists"}]}, {"sort_by": "cargo"}, {"options": {"aggregate": "profile"}},
        ):
            assert await asker.agree({"collection": VOYAGED, **args}) == "args_unported", args
        for name, value in (("expand_child", "stops"), ("expand_children", True)):
            assert await asker.agree({"collection": VOYAGED, "options": {name: value}}) == f"args_unported_{name}"

    ask(scenario)


def test_the_door_knows_each_argument_that_the_engine_never_reads(ask):
    """A door that asks the engine first lets the caller wait for a save and a place, and then for Python all the same."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS)
        for option in ({"view": "slack"}, {"output_format": "csv"}, {"query": {"version": 1, "sql": "SELECT 1"}},
                       {"include_agent_history": True}, {"expand_child": "stops"}, {"timeline": {}}, {"item_key": ""},
                       {"detail": "brief"}):
            args = {"collection": CID, "options": option}
            served = await asyncio.to_thread(asker.query, args)
            assert served.reason == read_door_records.known_refusal(leaf(args)) == f"args_unported_{next(iter(option))}"

    ask(scenario)


def test_an_export_as_json_is_the_whole_reply_on_the_tool_that_lists_query_records_too(ask):
    """A named output format keeps the text of the rows on every surface, with the whole query around it."""
    asked = (
        {}, {"filters": [{"column": "rig", "value": "sloop"}]}, {"columns": ["vessel", "tons"]},
        {"sort_by": "tons", "descending": True, "limit": 2}, {"options": {"aggregate": "count"}},
        {"filters": [{"column": "vessel", "value": "nobody"}]},
    )
    routed = {"vessel": "Gannet", "extra": {"tool": "record_memory", "arguments": {"action": "query", "collection": CID}}}

    def exported(args: dict) -> dict:
        return {"collection": CID, **args, "options": {**args.get("options", {}), "output_format": "json"}}

    async def scenario(client, asker):
        manifest = HARBOR.replace("    note: {type: string}\n", "    note: {type: string}\n    extra: {type: object}\n")
        await collection(client, WORKS, manifest, VESSELS)

        async def same(args: dict) -> dict:
            oracle, served = await asker.both(args)
            assert served.status == "served", (args, served.reason, oracle)
            same_bytes(at_no_time(oracle), dataclasses.replace(served, reply=at_no_time(served.reply)), args)
            assert "rendered" in oracle, (args, oracle)
            return oracle

        for args in asked:
            await same(exported(args))
        first = await same(exported({"limit": 3}))
        await same({**exported({"limit": 3}), "more": first["continuation"]})

        # Python refuses a detail beside an export, and prints the other two formats itself.
        assert await asker.agree(exported({"options": {"detail": "full"}})) == "args_unported"
        assert await asker.agree({"collection": CID, "options": {"output_format": "markdown"}}) == (
            "args_unported_output_format")

        # Over MCP, Python respells a route in a reply that keeps its rendering, so such a row stays with Python.
        await call(client, "record_memory", {
            "action": "append", "collection": WORKS, "item": routed, "why": "Register a row"})
        oracle = await asker.left(exported({}), "page_unported")
        assert any(row.get("extra", {}).get("tool") == "query_records" for row in oracle["rows"]), oracle
        # The flat page holds the stored values as they are. The row of an aggregate does not: Python respells it too.
        assert await asker.agree({"collection": CID}) is None
        await asker.left({"collection": CID, "options": {"aggregate": "latest:vessel"},
                          "filters": [{"column": "vessel", "value": "Gannet"}]}, "page_unported")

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
            async with asyncio.timeout(60):
                # Right after a save the index of titles may be behind. Python then withholds the link and has no note of it.
                while "links_without_page" not in oracle:
                    await asyncio.sleep(0.2)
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
        monkeypatch.setenv("EVERMATTER_RECALL_ROW_NAMES", "off")
        assert (await asker.compare({"title": "Quay"}, "no collection"))["coverage"] == "complete"
        await collection(client, PILOTS, LINKS, [{"pilot": "Quay"}])
        assert (await asker.compare({"title": "Quay"}, "none is set up"))["coverage"] == "unavailable"
        charts, signals = (f"Knowledge Base/Records/{name}/_collection.md" for name in ("Charts", "Signals"))
        await collection(client, signals, with_a_list_in_the_key(SIGNALS), [{"edition": "a", "tags": ["a", "b"], "name": "Quay"}])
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
            "args_unported": {"title": "Quay", "limit": 0},
        }.items():
            assert await asker.agree(args) == reason, args
        assert await asker.refusal({"title": "Quay", "collection": "Lost register"}) == "COLLECTION_NOT_FOUND"
        assert await asker.agree({"title": "Quay", "collection": "Lost register", "limit": 0}) == "args_unported"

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


CHARTED_AT, SIGNALLED_AT = (f"Knowledge Base/Records/{name}/_collection.md" for name in ("Charts", "Signals"))


@pytest.fixture
def names_at_rest(monkeypatch):
    """The index of row names changes only where a test reads the names."""
    monkeypatch.setattr(row_name_index, "start", lambda _root: None)


async def read_names(root: Path) -> None:
    assert await asyncio.to_thread(row_name_index.run_pass, root), "the names of the rows were not read"


async def add(client, path: str, *rows: dict) -> None:
    for row in rows:
        await call(client, "record_memory", {"action": "append", "collection": path, "item": row, "why": "Register a row"})


async def edit_row(client, action: str, path: str, record: str, **fields) -> None:
    """Change the row whose lasting id is ``record``, by the id of its present version."""
    [row] = [row for row in (await python_query(client, {"collection": path}))["rows"] if row["record_id"] == record]
    await call(client, "record_memory", {
        "action": action, "collection": path, "item_id": row["id"], "why": "The register was wrong", **fields})


def edit_names(root: Path, *statements: str) -> None:
    """Change the index as nothing in the product does, for a state that no test can wait for."""
    with contextlib.closing(sqlite3.connect(row_name_index.sidecar_path(root), isolation_level=None)) as names:
        for statement in statements:
            names.execute(statement)


def damage_names(root: Path, table: str) -> None:
    """Overwrite the first page of one table. Opening the index does not read it, so only a search meets the damage."""
    path = row_name_index.sidecar_path(root)
    with contextlib.closing(sqlite3.connect(path)) as names:
        names.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size, = names.execute("PRAGMA page_size").fetchone()
        page, = names.execute("SELECT rootpage FROM sqlite_schema WHERE name=?", (table,)).fetchone()
    with path.open("r+b") as file:
        file.seek((page - 1) * size)
        file.write(b"\xff" * size)


def cells(store) -> list[str]:
    """The tables that hold the present rows cell by cell."""
    return [name for name, in store.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name GLOB 'cq_*'")]


def change_unindexed(root: Path, old: str, new: str) -> None:
    """Change a cell while the indexes on its table are hidden, so that they still find the row by the old value."""
    with contextlib.closing(sqlite3.connect(connection.store_path(root), isolation_level=None, timeout=20)) as store:
        indexes = "type='index' AND name GLOB 'cq_*' AND sql IS NOT NULL"
        hidden = store.execute(f"SELECT * FROM sqlite_schema WHERE {indexes}").fetchall()
        store.execute("PRAGMA writable_schema=ON")
        store.execute(f"DELETE FROM sqlite_schema WHERE {indexes}")
        store.execute("PRAGMA writable_schema=RESET")
        changed = 0
        for table in cells(store):
            for column in [row[1] for row in store.execute(f'PRAGMA table_info("{table}")') if row[2] != "INTEGER"]:
                changed += store.execute(f'UPDATE "{table}" SET "{column}"=? WHERE "{column}"=?', (new, old)).rowcount
        store.execute("PRAGMA writable_schema=ON")
        store.executemany("INSERT INTO sqlite_schema VALUES (?,?,?,?,?)", hidden)
        store.execute("PRAGMA writable_schema=RESET")
    assert hidden and changed == 1, (len(hidden), changed)


def titles_of(reply: dict) -> list[str]:
    return [row["title"] for row in reply["matches"]]


def test_a_title_search_by_row_names_is_python_s_in_every_state_of_the_index(ask, vault_root, names_at_rest):  # noqa: F811
    """An index that is behind must not turn into "no such row", and one that the engine cannot read must leave the
    search to Python."""
    async def scenario(client, asker):
        async def unread(state: str) -> None:
            found = await asker.left({"title": "Quay"}, "title_names")
            assert found["coverage"] != "complete" and "catching up" in found["summary"], (state, found)

        assert (await asker.left({"title": "Quay"}, "title_names"))["coverage"] == "complete", "no collection"
        await collection(client, PILOTS, LINKS, [{"pilot": "Quay"}])
        await collection(client, CHARTED_AT, CHARTS, [{"edition": "First", "name": "Quay"}, {"edition": "Second", "name": "!!!"}])
        await published(vault_root)
        row_name_index.reset(vault_root)
        await unread("absent")

        await read_names(vault_root)
        found = await asker.compare({"title": "QUAY"}, "current")
        assert titles_of(found) == ["Quay"] * 2 and found["coverage"] == "complete", found
        assert [row["field"] for row in found["matches"]] == ["pilot", "name"]
        missed = await asker.compare({"title": "Gannet"}, "current miss")
        assert missed["coverage"] == "complete" and missed["summary"].startswith("No row has this title")
        for title in ("!!!", "???", "Quay" * 80):
            found = await asker.compare({"title": title}, "no name stands for it")
            assert titles_of(found) == ([title] if title == "!!!" else []), title
            assert found["coverage"] == "partial" and "catching up" not in found["summary"], found

        # One collection behind leaves the other one searched, and the declared title of a row is found all the same.
        await add(client, PILOTS, {"pilot": "Fulmar"})
        found = await asker.compare({"title": "Fulmar"}, "behind")
        assert (found["matches"], found["coverage"]) == ([], "partial") and "catching up" in found["summary"], found
        assert titles_of(await asker.compare({"title": "Quay"}, "behind elsewhere")) == ["Quay"]
        await add(client, CHARTED_AT, {"edition": "Third", "name": "Fulmar"})
        found = await asker.compare({"title": "Fulmar"}, "behind, and declared")
        assert titles_of(found) == ["Fulmar"] and "catching up" in found["summary"], found
        assert (await asker.compare({"title": "fulmar"}, "a declared title has one spelling"))["matches"] == []
        assert (await asker.compare({"title": "!!!"}, "signs while behind"))["coverage"] == "partial"
        assert (await asker.compare({"title": "Fulmar", "collection": "Pilots"}, "behind and named"))["coverage"] == "unavailable"
        await read_names(vault_root)
        assert len((await asker.compare({"title": "fulmar"}, "current again"))["matches"]) == 2

        # A restored store holds another history up to the same count of changes.
        edit_names(vault_root, "UPDATE collections SET head='0', head_txn=head_txn-1")
        assert "catching up" in (await asker.compare({"title": "Quay"}, "another history"))["summary"]
        for change in ("PRAGMA user_version=99", "UPDATE collections SET rules='other'",
                       "DROP TABLE counts", "DROP INDEX by_spelling", "DROP TRIGGER added"):
            row_name_index.reset(vault_root)
            await read_names(vault_root)
            await asker.compare({"title": "Quay"}, "current")
            edit_names(vault_root, change)
            await unread(change)
        for table in ("counts", "names"):
            row_name_index.reset(vault_root)
            await read_names(vault_root)
            damage_names(vault_root, table)
            met = await asyncio.to_thread(asker.query, {"title": "Quay"})
            assert met.reason == "title_names", (table, met)
            # This name has no count, so its search reads no damaged page of the names. Python's mark in the file is all
            # that tells the engine of the damage.
            clean = await asyncio.to_thread(asker.query, {"title": "Gannet"})
            assert clean.served == (table == "names"), (table, clean)
            await unread(f"a damaged page of {table}")
            await asker.left({"title": "Gannet"}, "title_names")
        row_name_index.reset(vault_root)
        await read_names(vault_root)
        row_name_index.reset(vault_root)
        row_name_index.sidecar_path(vault_root).write_bytes(b"This is no database." * 400)
        await unread("damaged")

    ask(scenario)


def test_a_title_search_counts_what_the_index_of_row_names_leaves_out(ask, vault_root, names_at_rest, monkeypatch):  # noqa: F811
    async def scenario(client, asker):
        await collection(client, SAMPLED, SAMPLED_TEXT, [])
        await published(vault_root)
        await asyncio.to_thread(import_days, vault_root)
        await collection(client, PILOTS, LINKS, [{"pilot": "Quay"}, {"pilot": "Wren"}])
        await collection(client, CHARTED_AT, CHARTS, [{"edition": "First", "name": "Quay"}])
        await published(vault_root)
        await read_names(vault_root)
        found = await asker.compare({"title": "quay"}, "derived rows")
        assert len(found["matches"]) == 2 and found["coverage"] == "partial", found
        assert (await asker.compare({"title": "Quay", "collection": DERIVED}, "derived alone"))["coverage"] == "unavailable"

        monkeypatch.setattr(row_name_index, "COLLECTION_ROWS", 1)
        row_name_index.reset(vault_root)
        await read_names(vault_root)
        found = await asker.compare({"title": "Quay"}, "too many rows")
        assert titles_of(found) == ["Quay"] and "declare title_lookup" in found["summary"], found
        await add(client, CHARTED_AT, {"edition": "Second", "name": "Wren"})
        await read_names(vault_root)
        found = await asker.compare({"title": "Wren"}, "too many rows, and a declared title")
        assert titles_of(found) == ["Wren"] and "3 Records collections" in found["summary"], found
        await asker.compare({"title": "Wren", "collection": PILOTS}, "too many rows, named")

        monkeypatch.setattr(records, "require_store_storage", lambda _manifest: None)
        await collection(client, LOG, WATCH, [])
        found = await asker.compare({"title": "Wren"}, "and a file")
        assert "4 Records collections" in found["summary"], found
        assert await asker.agree({"title": "Wren", "collection": "Watch log"}) == "name_unresolved"

    ask(scenario)


def test_a_title_finds_every_spelling_of_a_name_and_the_typed_one_first(ask, vault_root, names_at_rest):  # noqa: F811
    async def scenario(client, asker):
        names = [
            "The Lantern\u2019s Hour", "lanterns hour", "LANTERNS H\u00d3UR", "\u00c9lan", "Elan", "\u0141\u00f3d\u017a", "Stra\u00dfe",
            "\u6f6e\u306e\u706f\u53f0", "1984", "Ship 1984", "One two three four five six seven eight nine ten eleven twelve",
            "\"Mole\" / Quay", "\U0001f6a2 Quay", "of the", "the of the", "Dunlin", "dunlin ", " Dunlin",
            # Names that share a key: the signs, and the end of a run of a script without spaces, are no part of it.
            "V", "V++", "V#", "\u6771\u4eac\u90fd", "\u6771\u4eac \u4eac\u90fd",
        ]
        await collection(client, PILOTS, LINKS, [{"pilot": name} for name in names])
        # The title in two fields of one row, spelled otherwise in the first.
        await collection(client, CHARTED_AT, CHARTS, [
            {"edition": "First", "name": "DUNLIN", "remark": "Dunlin", "checked": "2026-01-02", "sheet": 4},
            {"edition": "dunlin", "name": "Dunlin"}, {"edition": "Third", "name": "Wren", "remark": "1984"}])
        long = "Lanterns' hour " * 30
        await collection(client, SIGNALLED_AT, SIGNALS, [
            {"edition": "First", "name": "Lanterns' hour"}, {"edition": "Second", "name": long}, {"edition": "Third", "name": "\u2026"}])
        await published(vault_root)
        await read_names(vault_root)
        asked = [
            *names, "the lantern's hour", "Lantern\u02bcs H\u00f4ur", "a lanterns hour", "ELAN", "lodz", "STRASSE", "\u6f6e\u306e", "\u706f\u53f0",
            "\u6f6e\u306e\u706f\u53f0 ", "\uff11\uff19\uff18\uff14", "19 84", "mole quay", "quay", "The", "First", "wren", "x" * 300, "x" * 301, "\ud558\ub8e8", "v++",
        ]
        for title in asked:
            found = await asker.compare({"title": title}, title)
            assert title not in names or title in titles_of(found), title
        for title in (long, "\u2026"):
            assert titles_of(await asker.compare({"title": title}, title)) == [title]
            assert titles_of(await asker.compare({"title": title.rstrip() + "."}, title)) == []
        # The rows without the article come after those with the whole title.
        found = await asker.compare({"title": "THE LANTERNS HOUR"}, "a title with its article")
        assert titles_of(found) == ["The Lantern\u2019s Hour", "lanterns hour", "LANTERNS H\u00d3UR", "Lanterns' hour"], found
        for limit, goes_on in ((1, True), (3, True), (4, False)):
            left = await asker.agree({"title": "THE LANTERNS HOUR", "limit": limit})
            assert left == ("title_names" if goes_on else None), limit
        found = await asker.compare({"title": "LANTERNS HOUR"}, "each spelling")
        assert titles_of(found) == ["The Lantern\u2019s Hour", "lanterns hour", "LANTERNS H\u00d3UR", "Lanterns' hour"], found
        found = await asker.compare({"title": "Dunlin"}, "the typed spelling first")
        assert titles_of(found) == ["Dunlin"] * 3 + ["dunlin ", " Dunlin"]
        assert [row["field"] for row in found["matches"]] == ["pilot", "remark", "name", "pilot", "pilot"]
        assert await asker.agree({"title": "Dunlin", "collection": "Charts"}) is None
        # The last page still fits, and one row more does not.
        assert await asker.agree({"title": "Dunlin", "limit": 5}) is None
        assert await asker.agree({"title": "Dunlin", "limit": 4}) == "title_names"
        # The rows with the typed spelling fill the page: with another spelling elsewhere, and with none.
        assert await asker.agree({"title": "Dunlin", "limit": 3}) == "title_names"
        assert await asker.agree({"title": "Elan", "limit": 1}) == "title_names"
        assert await asker.agree({"title": "Wren", "limit": 1}) is None

    ask(scenario)


def test_the_pages_of_namesakes_are_pythons_from_the_first_one(ask, vault_root, names_at_rest):  # noqa: F811
    """A page that goes on holds a token that only Python can make or read."""
    async def scenario(client, asker):
        await collection(client, PILOTS, LINKS, [{"pilot": "QUAY"}])
        await collection(client, CHARTED_AT, CHARTS, [
            {"edition": edition, "name": "Quay"} for edition in ("First", "Second")])
        await collection(client, SIGNALLED_AT, SIGNALS, [{"edition": "a", "name": "quay"}])
        await published(vault_root)
        await read_names(vault_root)
        rows, more = [], {}
        while True:
            page = await asker.left({"title": "Quay", "limit": 1, **more}, "title_names")
            rows += page["matches"]
            if "next_cursor" not in page:
                break
            more = {"more": page["next_cursor"]}
        whole = await asker.compare({"title": "Quay"}, "one page")
        assert rows == whole["matches"] and titles_of(whole) == ["Quay", "Quay", "QUAY", "quay"], rows
        first = await asker.left({"title": "Quay", "limit": 1}, "title_names")
        await add(client, SIGNALLED_AT, {"edition": "b", "name": "Quay"})
        stale = await asker.left({"title": "Quay", "limit": 1, "more": first["next_cursor"]}, "title_names")
        assert "matches" not in stale and "QUERY_CURSOR_STALE" in json.dumps(stale), stale

    ask(scenario)


def test_a_value_that_many_rows_share_is_counted_and_a_part_of_their_key_lists_them(ask, vault_root, names_at_rest):  # noqa: F811
    async def scenario(client, asker):
        remarks = ["Torn", "torn", "TORN", "torn", "T\u00f3rn", "torn"]
        keyed = CHARTS.replace("natural_key: [edition]", "natural_key: [name, edition]").replace(
            "title_lookup:\n  field: name\n  details: [sheet, checked, edition]\n", "")
        await collection(client, CHARTED_AT, keyed, [
            {"edition": f"{n}", "name": "North quay", "remark": remark} for n, remark in enumerate(remarks)] + [
            {"edition": f"{n}", "name": "South quay", "remark": remark}
            for n, remark in enumerate(["Long night"] * 6 + ["The Long Night"])])
        await collection(client, PILOTS, LINKS, [{"pilot": "Wren"}])
        await published(vault_root)
        await read_names(vault_root)
        found = await asker.compare({"title": "north quay"}, "a part of the key")
        assert len(found["matches"]) == 6 and "shared" not in found, found
        found, served = await asker.both({"title": "torn"})
        same_bytes(found, served, "a shared value")
        assert [record["path"] for record in served.records] == [CHARTED_AT], served.records
        [shared] = found["shared"]
        assert (found["matches"], shared["rows"], shared["field"]) == ([], 6, "remark"), found
        assert sorted(shared["filters"][0]["value"]) == sorted(set(remarks))
        listed = await asker.compare({"collection": shared["collection"]["ref"], "filters": shared["filters"]}, "its rows")
        assert listed["total_matched"] == 6
        found = await asker.compare({"title": "Long night"}, "another shared value")
        assert (found["matches"], found["shared"][0]["rows"]) == ([], 7), found
        found = await asker.compare({"title": "The Long Night"}, "a value that adds an article to a shared one")
        assert titles_of(found) == ["The Long Night"] and [item["rows"] for item in found["shared"]] == [7], found
        assert "skips" not in found["summary"], found
        await add(client, PILOTS, {"pilot": "Torn"})
        await read_names(vault_root)
        found = await asker.compare({"title": "torn"}, "a shared value beside a row")
        assert titles_of(found) == ["Torn"] and len(found["shared"]) == 1, found

        def small(size: int):
            return lambda state: {**state, "titles": {**state["titles"], "page_bytes": size}}

        for title in ("torn", "north quay"):
            assert await asker.agree({"title": title}, change=small(300)) == "title_names", title
        # A row that is gone leaves the value to fewer rows than the reply counts apart.
        row = (await asker.compare({"title": "north quay"}, "rows"))["matches"][0]["record_ref"].rsplit("/", 1)[1]
        await edit_row(client, "retract", CHARTED_AT, row)
        await read_names(vault_root)
        found = await asker.compare({"title": "torn"}, "five rows")
        assert len(found["matches"]) == 6 and "shared" not in found, found

    ask(scenario)


def test_shared_values_of_a_collection_stand_together_under_every_key_of_the_title(ask, vault_root, names_at_rest):  # noqa: F811
    """A title that starts with an article has two keys, and each of them can find a value that many rows share."""
    async def scenario(client, asker):
        wide = CHARTS.replace("    remark: {type: string}\n", "    remark: {type: string}\n    aside: {type: string}\n")
        assert wide != CHARTS
        await collection(client, CHARTED_AT, wide, [
            {"edition": f"{n}", "name": f"Chart {n}", "remark": "The Long Night", "aside": "Long Night"} for n in range(6)])
        await collection(client, SIGNALLED_AT, SIGNALS, [
            {"edition": f"{n}", "name": f"Signal {n}", "remark": "The Long Night"} for n in range(6)])
        # Only the second key finds this one, so it comes last whatever its id is.
        third = SIGNALLED_AT.replace("Signals", "Buoys")
        assert third != SIGNALLED_AT
        await collection(client, third, SIGNALS.replace(SIGNALLED, str(uuid.UUID(int=1))).replace("title: Signals", "title: Buoys"), [
            {"edition": f"{n}", "name": f"Buoy {n}", "remark": "Long Night"} for n in range(6)])
        await published(vault_root)
        await read_names(vault_root)
        found = await asker.compare({"title": "The Long Night"}, "two keys")
        where = [item["collection"]["title"] for item in found["shared"]]
        assert sorted(where) == ["Buoys", "Charts", "Charts", "Signals"] and where[-1] == "Buoys", found
        assert abs(where.index("Charts") - (len(where) - 1 - where[::-1].index("Charts"))) == 1, found
        await asker.compare({"title": "Long Night"}, "one key")

    ask(scenario)


def test_a_title_finds_a_row_only_by_the_name_that_it_has_now(ask, vault_root, names_at_rest):  # noqa: F811
    async def scenario(client, asker):
        await collection(client, PILOTS, LINKS, [{"pilot": "Quay"}, {"pilot": "Wren"}])
        await published(vault_root)
        await read_names(vault_root)

        async def write(action: str, title: str, **fields) -> None:
            [found] = (await asker.compare({"title": title}, action))["matches"]
            await edit_row(client, action, PILOTS, found["record_ref"].rsplit("/", 1)[1], **fields)

        async def each(shape: str, **counts: int) -> None:
            behind = [await asker.compare({"title": title}, f"{shape}, behind") for title in counts]
            assert all(not found["matches"] and "catching up" in found["summary"] for found in behind), behind
            await read_names(vault_root)
            for title, count in counts.items():
                found = await asker.compare({"title": title}, shape)
                assert (len(found["matches"]), found["coverage"]) == (count, "complete"), (shape, found)

        await write("retract", "Quay")
        await each("deleted", Quay=0, Wren=1)
        await add(client, PILOTS, {"pilot": "Quay"})
        await each("restored", Quay=1, Wren=1)
        await write("update", "Wren", changes={"pilot": "Fulmar"})
        await each("renamed", Quay=1, Wren=0, Fulmar=1)

    ask(scenario)


def test_a_name_that_the_row_does_not_hold_is_never_shown(ask, vault_root, names_at_rest):  # noqa: F811
    """The value in the store decides, not the index."""
    async def scenario(client, asker):
        await collection(client, PILOTS, LINKS, [{"pilot": "Quay"}, {"pilot": "Wren"}])
        await published(vault_root)
        for change, title in {
            "UPDATE names SET key='fulmar', spelling='Fulmar' WHERE key='quay'": "Fulmar",
            "UPDATE names SET key='fulmar', spelling='Fulmar' WHERE key='wren'": "fulmar",
            "UPDATE names SET spelling='QUAY' WHERE key='quay'": "QUAY",
            "UPDATE names SET spelling='QUAY' WHERE key='quay' AND spelling<>'QUAY'": "Quay",
        }.items():
            row_name_index.reset(vault_root)
            await read_names(vault_root)
            # The counts follow the names, as the index's own triggers keep them.
            edit_names(vault_root, change, "DELETE FROM counts",
                       "INSERT INTO counts SELECT key,collection,field,flags,count(*) FROM names GROUP BY key,collection,field")
            oracle = await asker.left({"title": title}, "title_names")
            assert (oracle["coverage"], oracle["matches"]) == ("unavailable", []), (change, oracle)

    ask(scenario)


def test_a_title_search_shows_no_cells_that_are_not_the_row_s_own(ask, vault_root, names_at_rest):  # noqa: F811
    """A damaged store can hold the cells of another version, or an index that does not follow them."""
    async def scenario(client, asker):
        await collection(client, PILOTS, LINKS, [{"pilot": "Wren"}])
        await collection(client, CHARTED_AT, CHARTS, [
            {"edition": "First", "name": "Quay"}, {"edition": "Second", "name": "Fulmar"}])
        await published(vault_root)
        await read_names(vault_root)
        # The names of this register are behind, so its declared index finds the rows.
        await add(client, CHARTED_AT, {"edition": "Third", "name": "Dunlin"})
        for title in ("Wren", "Quay", "Fulmar"):
            assert titles_of(await asker.compare({"title": title}, "sound")) == [title]

        async def refused(title: str) -> None:
            # Python leaves out the damaged collection, says so, and still searches the other one.
            oracle = await asker.left({"title": title}, "title_names")
            assert (oracle["coverage"], oracle["matches"]) == ("partial", []), oracle

        change_unindexed(vault_root, "Fulmar", "Gannet")
        await refused("Fulmar")
        with contextlib.closing(sqlite3.connect(connection.store_path(vault_root), timeout=20)) as store, store:
            changed = [store.execute(f'UPDATE "{table}" SET row_version=row_version+1').rowcount for table in cells(store)]
        assert sum(changed) == 4, changed
        for title in ("Wren", "Quay"):
            await refused(title)

    ask(scenario)


def test_a_title_search_by_row_names_reads_each_kind_of_register_as_python_does(ask, vault_root, names_at_rest, monkeypatch):  # noqa: F811
    charts = {
        "closed": CHARTS.replace("lifecycle: active", "lifecycle: closed"),
        "keyed by a link": CHARTS.replace("edition: {type: string, required: true}", "edition: {type: link, required: true}").replace(
            "[sheet, checked, edition]", "[sheet, checked]"),
        "dated": CHARTS.replace("natural_key: [edition]", "natural_key: [checked, edition]"),
        "keyed by a list": with_a_list_in_the_key(CHARTS),
        "indexed by a flag": CHARTS.replace("indexes:\n  by_name:\n    keys: [{field: name}]\n", "").replace(
            "    name: {type: string, required: true}", "    name: {type: string, required: true, filterable: true}"),
        "nested": CHARTS.replace("details: [sheet, checked, edition]", "details: [wet, depth, drawn, sheet]").replace(
            "    remark:", (
                "    legend: {type: object, properties: {scale: {type: number}, signs: {type: array, items: {type: string}}}}\n"
                "    depth: {type: number}\n    wet: {type: boolean}\n    drawn: {type: datetime}\n    remark:")),
        "tabled": CHARTS.replace("item_schema:\n", (
            "record_presentation:\n  version: 1\n  tables:\n    - field: calls\n"
            "      columns: [{field: ship, type: link, link_kind: wikilink}]\nitem_schema:\n")).replace(
            "    remark:", "    calls: {type: array, items: {type: object}}\n    remark:"),
        "with a link": CHARTS.replace(
            "name: {type: string, required: true}", "name: {type: string, required: true}\n    home: {type: link}"),
        "keyed by other rows": CHARTS.replace("edition: {type: string, required: true}", (
            f"edition: {{type: string, required: true, references: {{collection: {LINKED}}}}}")).replace(
            "[sheet, checked, edition]", "[sheet, checked]"),
    }

    async def scenario(client, asker):
        await collection(client, PILOTS, LINKS, [{"pilot": "Quay", "home": f"[[{INSIGHTS}/Wren]]"}])
        await published(vault_root)
        await read_names(vault_root)
        for number, (kind, manifest) in enumerate(charts.items(), 21):
            path = f"Knowledge Base/Records/{kind}/_collection.md"
            identity = f"00000000-0000-4000-8000-{number:012}"
            row = {"edition": "First", "name": "Quay", "checked": "2030-05-01", "sheet": 4}
            row |= {"nested": {"legend": {"scale": 1.0, "signs": ["\u00e9", "b"]}, "depth": 12.0, "wet": True,
                               "drawn": "2026-01-02T03:04:05Z"}, "with a link": {"home": "[[Wren]]"},
                    "tabled": {"calls": [{"ship": "[[Wren]]"}]}, "keyed by a link": {"edition": "[[Wren]]"},
                    "keyed by a list": {"tags": ["a", "b"]},
                    "keyed by other rows": {"edition": "Quay"}}.get(kind, {})
            await collection(client, path, manifest.replace(CHARTED, identity).replace("title: Charts", f"title: {kind}"), [row])
        await published(vault_root)

        async def each(shape: str) -> list[dict]:
            replies = [await asker.compare({"title": "Quay", **named}, (shape, named))
                       for named in ({}, *({"collection": kind} for kind in charts))]
            assert replies[0]["matches"], shape
            return replies

        for state in ("behind", "current"):
            if state == "current":
                await read_names(vault_root)
            whole, *_ = await each(state)
            details = {row["collection"]["title"]: row["details"] for row in whole["matches"]}
            keyed = {"edition": "First", "tags": ["a", "b"], "sheet": 4, "checked": "2030-05-01"}
            assert details["keyed by a list"] == keyed, (state, whole)
            assert len(details) > 1, state
        assert details.keys() >= {"Pilots", "closed", "dated", "nested"}, whole
        for title in ("quay", "First", "!!!"):
            await asker.compare({"title": title}, title)
        for args in ({}, {"sort_by": "name"}, {"filters": [{"column": "name", "value": "Quay"}]}):
            await asker.compare({"collection": "indexed by a flag", **args}, json.dumps(args))
        with monkeypatch.context() as patched:
            patched.setattr(record_currency, "owner_day", lambda root, day=record_currency.owner_day: dataclasses.replace(
                day(root), today=dt.date(2031, 1, 1)))
            passed = (await each("a date passed since the change"))[0]
            assert any("date_passed" in row for row in passed["matches"]), passed

        assert await asker.refusal({"title": "Quay", "collection": "Lost register"}) == "COLLECTION_NOT_FOUND"
        assert await asker.agree({"title": "Quay", "limit": 0}) == "args_unported"
        withdrawn = context_refs.stored(whole["matches"][0]["record_ref"])
        with monkeypatch.context() as patched:
            patched.setattr(lifecycle, "tombstoned_paths", lambda _root: frozenset({withdrawn}))
            assert await asker.agree({"title": "Quay"}) == "governance"
        assert await asker.agree({"title": "Quay"}, principal=lambda who: {**who, "is_owner": False}) == "not_owner"

    ask(scenario)


def test_a_title_finds_rows_of_every_format_that_a_store_may_hold(ask, vault_root, names_at_rest, monkeypatch):  # noqa: F811
    """A collection keeps the row format that it was made with until it is migrated. The engine reads documents and the
    present cells, and leaves the cells of the first format to Python."""
    migrate = typed_storage.migrate_batch

    async def older(client, encoding: str, path: str, manifest: str, rows: list[dict]) -> None:
        def installed(conn, collection_id, fields, **kwargs):
            return "ready" if encoding == "json-v1" else migrate(conn, collection_id, fields, **{**kwargs, "encoding": encoding})

        with monkeypatch.context() as before:
            before.setattr(typed_storage, "migrate_batch", installed)
            await collection(client, path, manifest, rows)
            await published(vault_root)

    async def scenario(client, asker):
        await collection(client, CHARTED_AT, CHARTS, [{"edition": "First", "name": "Quay"}])
        signals = with_a_list_in_the_key(SIGNALS)
        rows = [{"edition": "First", "name": "Quay", "tags": ["b", "a"], "sheet": 4, "checked": "2030-05-01"},
                {"edition": "Second", "name": "QUAY", "tags": [], "remark": "Pale"}]
        await older(client, "json-v1", SIGNALLED_AT, signals, rows)
        await read_names(vault_root)
        for named in ({}, {"collection": "Signals"}):
            found = await asker.compare({"title": "Quay", **named}, f"documents {named}")
            assert found["coverage"] == "complete", found
            assert titles_of(found) == ["Quay"] * (1 if named else 2) + ["QUAY"], found
        assert (await asker.compare({"title": "Gannet"}, "a miss"))["coverage"] == "complete"
        # No projection holds a title that no name stands for, so the reply says that it was not looked for.
        assert "Signals" in (await asker.compare({"title": "!!!"}, "signs"))["summary"]

        await older(client, "typed-v1", PILOTS, LINKS, [{"pilot": "Quay"}])
        await read_names(vault_root)
        found = await asker.left({"title": "Quay"}, "title_names")
        assert found["coverage"] == "complete" and len(found["matches"]) == 4, found

    ask(scenario)


@pytest.mark.parametrize("seed", range(3))
def test_any_title_gets_pythons_answer_while_rows_come_and_go(ask, vault_root, names_at_rest, seed):  # noqa: F811
    """The engine leaves a search to Python only where the answer goes on after one page."""
    pick = random.Random(seed)
    words = ["quay", "Quay", "QU\u00c0Y", "the quay", "The Quay", "wren", "Wren's", "wrens", "\u6f6e\u306e", "7", "!!"]
    title = lambda: " ".join(pick.choices(words, k=pick.choice((1, 1, 1, 2))))  # noqa: E731

    async def scenario(client, asker):
        registers = {CHARTED_AT: CHARTS, SIGNALLED_AT: SIGNALS.replace("title_lookup:\n  field: name\n", "")}
        for path, manifest in registers.items():
            await collection(client, path, manifest, [])
        await published(vault_root)
        served = 0
        for step in range(30):
            path = pick.choice(list(registers))
            held = (await python_query(client, {"collection": path}))["rows"]
            if held and pick.random() < 0.3:
                await edit_row(client, "retract", path, pick.choice(held)["record_id"])
            else:
                await add(client, path, {"edition": f"{step} {title()}", "name": title(), "remark": pick.choice(words[:3])})
            if pick.random() < 0.6 or not step:
                await read_names(vault_root)
            for _ in range(4):
                args = {"title": title(), **({"limit": pick.choice((1, 3))} if pick.random() < 0.3 else {})}
                oracle, answer = await asker.both(args)
                if "next_cursor" in oracle:
                    assert (answer.status, answer.reason) == ("not_served", "title_names"), args
                else:
                    same_bytes(oracle, answer, (seed, step, args))
                    served += 1
        assert served > 60, served

    ask(scenario)


def test_a_header_whose_lines_do_not_show_its_keys_is_left_to_python(ask, vault_root, monkeypatch):  # noqa: F811
    """YAML ends a line, and with it a comment, at more characters than a line feed, takes a tab beside a key, and lets
    every key be indented. A quoted text can go on at the first column. A key that the engine misses or invents there
    says "not set up" of a register that a title finds, or shows the long text that a browse leaves out."""
    monkeypatch.setenv("EVERMATTER_RECALL_ROW_NAMES", "off")  # a title is looked up in declared fields alone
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


def test_a_table_of_child_rows_is_seen_wherever_its_header_declares_it(ask, monkeypatch):
    """A table can declare that a text in a child row is a link. An engine that misses the table shows the link as text."""
    monkeypatch.setenv("EVERMATTER_RECALL_ROW_NAMES", "off")  # a title is looked up in declared fields alone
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


def test_a_choice_is_its_whole_words_or_its_number_in_both(ask):
    """A choice read by its leading number serves rows that were not asked for."""
    registers = {
        "Bolts": ('["12 mm hex", "12 mm torx", "8 mm hex"]', ["12 mm hex", "12 mm torx", "8 mm hex"]),
        "Signatures": ('["3 flats", "3 sharps", "none"]', ["3 flats", "3 sharps", "none"]),
        "Cones": ('[0.5, 1.0, 5, "5 or more", "10"]', [0.5, 1.0, 5, "5 or more", "10"]),
    }

    async def scenario(client, asker):
        for number, (name, (choices, held)) in enumerate(registers.items(), 21):
            identity = f"00000000-0000-4000-8000-{number:012}"
            manifest = HARBOR.replace(CID, identity).replace("Harbor works", name).replace("[sloop, ketch]", choices)
            await collection(client, f"Knowledge Base/Records/{name}/_collection.md", manifest, [
                *({"vessel": f"Row {n}", "rig": choice} for n, choice in enumerate(held)), {"vessel": "Bare"}])
            for value in [*held, 1, 5.0, 10, 10.0, "1", "12", "12 mm", "3", ""]:
                for op in ("eq", "ne", "gt", "lte"):
                    args = {"collection": identity, "filters": [{"column": "rig", "op": op, "value": value}]}
                    await asker.compare(args, (name, op, value))

    ask(scenario)


def test_an_aggregate_is_pythons_value_over_the_same_rows(ask, monkeypatch):
    """A sum in another order or a distinct list that is cut without a word is a wrong answer that looks right."""
    monkeypatch.setattr(query_data, "PROFILE_MAX_DISTINCT", 3)

    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, [*VESSELS, *(
            {"vessel": f"Skiff {n}", "tons": 0.1 * n, "rig": "ketch", "note": f"~{n},5 m"} for n in range(8)), *(
            {"vessel": f"Yawl {n}", "note": note} for n, note in enumerate(("1:30:00", "0:45 run", "oak", "5: late", "<5", "1,234", "0,125", "2,5")))])
        by_field = [f"{function}:{field}" for function in ("sum", "avg", "min", "max", "distinct", "group")
                    for field in ("tons", "crew", "note", "vessel", "rig", "afloat", "built")]
        for aggregate in ("count", " count ", " sum : tons ", *by_field):
            found = await asker.compare({"collection": CID, "options": {"aggregate": aggregate}}, aggregate)
            assert found["aggregate"] and not found["rows"], aggregate
            assert (aggregate in ("sum:note", "avg:note")) == ("left out" in found["aggregate"].get("note", "")), aggregate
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
        await asker.compare({"collection": PILOTS, "options": {"aggregate": "group:pilot"}}, "a group beside links")

    ask(scenario)


def test_the_latest_row_is_pythons_row_outside_the_page(ask):
    """A wrong latest row reads as the present state of whatever the register follows."""
    measured = HARBOR.replace("tons: {type: number}", "tons: {type: number, unit: tonne}").replace(
        "crew: {type: integer}", "crew: {type: integer, unit: metre}")
    dated = HARBOR.replace(CID, SIGNALLED).replace("title: Harbor works", "title: Dated works").replace(
        "    built: {type: date}", "    date: {type: date}\n    built: {type: date}")

    def latest(aggregate: str, held: str = CID, **options) -> dict:
        return {"collection": held, "options": {"aggregate": aggregate, **options}}

    async def scenario(client, asker):
        await collection(client, WORKS, measured, VESSELS)
        # No field is named `date`, so the column that the call names orders the rows.
        for aggregate in (" latest : built ", "latest:moored", "latest:note", "latest:vessel", "latest:crew", "latest:rig"):
            found = await asker.compare(latest(aggregate), aggregate)
            assert found["aggregate"]["row"]["id"], found
            await asker.compare_over_rest(latest(aggregate), aggregate)
        # Two rows hold the same number: Python keeps the one that it meets first.
        await asker.compare({**latest("latest:crew"), "filters": [{"column": "crew", "value": 3}]}, "a tie")
        await asker.compare({**latest("latest:built"), "filters": [{"column": "rig", "value": "ketch"}]}, "some rows")
        none = await asker.compare({**latest("latest:built"), "filters": [{"column": "vessel", "value": "Nobody"}]}, "no row")
        assert none["aggregate"]["row"] is None, none
        # Python prints a number or a switch before it compares, and looks inside a list.
        for aggregate in ("latest:tons", "latest:afloat", "latest:berths", "latest"):
            assert await asker.agree(latest(aggregate)) == "args_unported", aggregate
        assert await asker.refusal(latest("latest:hull")) == "INVALID_RECORD_QUERY_FIELD"

        # A field named `date` orders the rows, whatever column the call names; so does a date column of its own.
        await collection(client, "Knowledge Base/Records/Dated works/_collection.md", dated, [
            {"vessel": "Dunlin", "date": "2026-03-01", "crew": 9, "built": "1990-01-01"},
            {"vessel": "Brent", "date": "2026-04-01", "crew": 1, "built": "1980-01-01"},
            {"vessel": "Eider", "crew": 5, "built": "2000-01-01"}])
        for args, by in ((latest("latest:crew", SIGNALLED), "date"), (latest("latest:crew", SIGNALLED, date_column="built"), "built"),
                         (latest("latest:vessel", SIGNALLED, date_to="2026-03-15"), "date")):
            found = await asker.compare(args, by)
            assert found["aggregate"]["latest_by"] == by, found
            await asker.compare_over_rest(args, by)

        await collection(client, PILOTS, LINKS, [{"pilot": "Teal"}, {"pilot": "Wren", "home": "[[Gone berth]]"}])
        # The dead link stands in another row than the one that is returned, then in that row itself.
        await asker.compare({**latest("latest:pilot", LINKED), "filters": [{"column": "pilot", "value": "Teal"}]}, "beside")
        oracle, served = await asker.both(latest("latest:pilot", LINKED))
        assert oracle["links_without_page"]["values"] == ["[[Gone berth]]"], oracle
        assert (served.status, served.reason) == ("not_served", "projected_links"), oracle
        assert await asker.agree(latest("latest:home", LINKED)) == "args_unported"
        # A text that only another row holds as a link: Python's note names it, because it reads the leading rows.
        await call(client, "record_memory", {
            "action": "append", "collection": PILOTS, "item": {"pilot": "[[Gone berth]]"}, "why": "Register a row"})
        texts = {**latest("latest:pilot", LINKED), "filters": [{"column": "pilot", "value": "[[Gone berth]]"}]}
        oracle, served = await asker.both(texts)
        assert oracle["links_without_page"]["values"] == ["[[Gone berth]]"], oracle
        assert (served.status, served.reason) == ("not_served", "projected_links"), oracle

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
            ({"date_from": "2026-01-03", "date_to": "2026-01-05"}, 3), ({"date_to": "2026-01-02"}, 1),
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


def test_a_register_whose_fields_ask_for_an_index_is_read_as_any_other(ask):
    """`filterable` and `sortable` ask the store for an index. Neither changes what a row shows."""
    marked = CHARTS.replace("indexes:\n  by_name:\n    keys: [{field: name}]\n", "").replace(
        "    sheet: {type: integer}", "    sheet: {type: integer, sortable: true}").replace(
        "    name: {type: string, required: true}", "    name: {type: string, required: true, filterable: true}")

    async def scenario(client, asker):
        await collection(client, "Knowledge Base/Records/Charts/_collection.md", marked, [
            {"edition": "First", "name": "Quay", "sheet": 4}, {"edition": "Second", "name": "Mole", "sheet": 2}])
        for args in ({}, {"sort_by": "sheet"}, {"filters": [{"column": "name", "value": "Quay"}]}):
            await asker.compare({"collection": CHARTED, **args}, json.dumps(args))

    ask(scenario)


def test_a_walk_of_the_pages_reads_each_row_once_and_ends_where_pythons_ends(ask):
    """A page that a wrong size cuts elsewhere shows a row twice or skips it when the caller goes on."""
    async def scenario(client, asker):
        rows = [{"vessel": f"Hull {n:02}", "crew": n % 3, "note": "\u00e9 \\ \"" * (n * 40)} for n in range(24)]
        await collection(client, WORKS, HARBOR, rows)
        for args in ({}, {"limit": 5}, {"sort_by": "crew", "descending": True}, {"columns": ["note"], "limit": 9}):
            await walk(asker, {"collection": CID, **args}, len(rows))

    ask(scenario)


def test_a_page_over_rest_ends_where_pythons_ends_and_names_its_whole_query(ask):
    """Python cuts such a page twice: by the rows alone, and by the text that shows them once more beside the query.
    A cut elsewhere, or a query that is repeated in another order of its keys, gives a continuation that is not Python's."""
    cap = query_data.MAX_RESPONSE_BYTES
    rng = random.Random(4118)
    cuts = {"rows": 0, "text": 0}
    size = lambda rows: len(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode())  # noqa: E731

    async def scenario(client, asker):
        words = ["tarred", "\u00e9 \\ \"", "\u2028", "slack\nwater"]
        rows = [{"vessel": f"Hull {n:02}", "crew": rng.randint(0, 5), "tons": rng.choice([None, 0.1 * n, 1e16]),
                 "note": rng.choice(words) * rng.randint(0, 700)} for n in range(40)]
        await collection(client, WORKS, HARBOR, [{k: v for k, v in row.items() if v is not None} for row in rows])
        anything = [{"op": "ne", "value": "~" * rng.randint(200, 900), "column": "vessel"} for _ in range(3)]
        for args in (
            {}, {"filters": anything}, {"filters": anything[:1], "sort_by": "crew", "descending": True},
            {"limit": 7}, {"columns": ["note", "vessel"], "filters": anything[1:]},
            {"sort_by": "vessel", "options": {"detail": "full"}},
        ):
            shown, more, pages = [], None, []
            while True:
                page = await asker.compare_over_rest(
                    {"collection": CID, **args, **({"more": more} if more else {})}, f"{args} {more}")
                pages.append(json.loads(page["rendered"])["rows"])
                shown += [row["record_id"] for row in page["rows"]]
                assert all([*one] == ["op", "value", "column"] for one in page["query"]["filters"]), "control: as written"
                if (more := page["continuation"]) is None:
                    break
            assert len(shown) == len(set(shown)) == len(rows), args
            for page, following in zip(pages, pages[1:], strict=False):
                if len(page) < args.get("limit", 100):
                    cuts["text" if size([*page, following[0]]) <= cap else "rows"] += 1
        assert all(cuts.values()), f"control: both cuts were drawn: {cuts}"

        # A token holds the whole query, and Python refuses a page whose token would be too long.
        long = {"collection": CID, "filters": [{"column": "note", "op": "ne", "value": "~" * 4000}]}
        oracle, served = await asker.both_over_rest({**long, "limit": 2})
        assert (oracle["success"] and not oracle["data"].get("withheld"), served.reason) == (False, "page_unported"), oracle
        await asker.compare_over_rest(
            {**long, "filters": [*long["filters"], {"column": "vessel", "value": "Hull 03"}]}, "a page without a token")

        # Beside a link Python keeps room for its note, which this page does not need.
        await collection(client, PILOTS, LINKS, [
            {"pilot": f"Wren {n:02}", "watch": {"hour": "06:00 " * rng.randint(200, 600)}} for n in range(36)])
        await walk(asker, {"collection": LINKED}, 36)
        await walk(asker, {"collection": LINKED, "sort_by": "pilot", "descending": True, "limit": 30}, 36)

    ask(scenario)


def test_a_query_that_the_engine_does_not_port_is_refused_by_name(ask):
    """An approximate answer to one of these would look right to the caller."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS[:2])
        # What else is wrong with a call decides which refusal Python gives first.
        assert await asker.agree({"collection": "Lost register", "columns": ["sails"]}) == "name_unresolved"
        for args in (
            {"options": {"aggregate": "latest:berths"}}, {"filters": [{"column": "berths", "value": "north"}]},
            {"columns": ["it's"]}, {"columns": ["sails"], "options": {"detail": "full"}}, {"columns": ["parent_record_id"]},
            {"options": {"aggregate": "median:berths"}},
        ):
            assert await asker.agree({"collection": CID, **args}) == "args_unported", args

    ask(scenario)


def test_what_is_wrong_with_a_query_is_said_in_pythons_words(ask):
    """A refusal names what to change, so a wrong one sends the caller the wrong way."""
    async def scenario(client, asker):
        await collection(client, WORKS, HARBOR, VESSELS[:2])
        await collection(client, PILOTS, LINKS, [{"pilot": "Wren"}])
        for name in ("Lost register", "Caf\u00e9 \u6e2f\u53e3", "harbor", "lost  register "):
            assert await asker.refusal({"collection": name}) == "INVALID_COLLECTION_PATH", name
        works = {"collection": "Harbor works"}
        for args in (
            {"columns": ["sails"]}, {"columns": ["Sail area", "sails"]}, {"sort_by": "sails"},
            {"filters": [{"column": "sails.fore", "value": 1}], "columns": ["area"]}, {"columns": ["s" * 80]},
            {"options": {"date_column": "sails", "date_from": "2030-01-01"}}, {"options": {"aggregate": "sum: sails "}},
            {"options": {"aggregate": "median:sails"}}, {"columns": ["sails"], "more": "c1.junk"},
            # Python names the first one that it meets.
            {"columns": ["sails"], "sort_by": "masts"}, {"columns": ["sails"], "filters": [{"column": "masts", "value": 1}]},
            {"sort_by": "sails", "options": {"date_column": "masts", "date_from": "2030-01-01"}},
            {"options": {"date_column": "sails", "date_from": "2030-01-01", "aggregate": "sum:masts"}},
        ):
            assert await asker.refusal({**works, **args}) == "INVALID_RECORD_QUERY_FIELD", args
        # Python answers through a near name, or without a column that only adds to the rows. The engine refuses by
        # name, and no caller sees its refusal: Python reads the call again.
        for args, note in (
            ({"columns": ["berth"]}, "Column 'berth' was read as 'berths'."),
            ({"columns": ["vessel", "Sail area", "sails"]}, "There is no column 'Sail area' or 'sails' that you can read"),
        ):
            oracle, served = await asker.both({**works, **args})
            assert len(oracle["rows"]) == 2 and oracle["column_note"].startswith(note), (args, oracle)
            assert served.reply["error"]["code"] == "INVALID_RECORD_QUERY_FIELD", args
        # It looks at the columns before it reads a filter, a date or a limit.
        for fault in (
            {"filters": [{"column": "tons", "op": "near", "value": 1}]}, {"filters": [{"column": "tons", "op": "in", "value": 1}]},
            {"options": {"date_from": "soon"}}, {"limit": 0},
        ):
            assert await asker.refusal({**works, "columns": ["sails"], **fault}) == "INVALID_RECORD_QUERY_FIELD", fault
        for aggregate in ("median:tons", " median : tons ", "average", "it's:tons", "sum"):
            assert await asker.refusal({**works, "options": {"aggregate": aggregate}}) == "BAD_AGGREGATE", aggregate
        for more in ("c1.junk", "v1..", "x" * 5000):
            assert await asker.refusal({**works, "more": more}) == "INVALID_RECORD_CONTINUATION", more
        # Python can still refuse to select by a link while it builds the index of links.
        for args in ({"sort_by": "home", "columns": ["sails"]}, {"options": {"aggregate": "median:home"}}):
            assert await asker.agree({"collection": "Pilots", **args}) == "args_unported", args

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
            ({"released": False}, "governance"), ({"store_mode": False}, "file_mode"),
            ({"admitted": []}, "store_closed"), ({"file_titles": ["pilots"]}, "name_unresolved"),
        ):
            assert await asker.agree(pilots, change=lambda state, change=change: {**state, **change}) == reason
        _, served = await asker.both(pilots, change=lambda state: {**state, "flat": False})
        assert (served.status, served.reason) == ("error", "bad_frame"), "a frame for REST, asked for over MCP"

    ask(scenario)
