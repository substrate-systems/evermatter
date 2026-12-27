"""Review the plans that name what they rest on through Python and through the built read engine, and compare the replies.

Python is the oracle: a review that the engine serves gives Python's reply byte for byte, and one that it does not port
is refused with its named reason.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_plan_progress_parity.py``
"""

from __future__ import annotations

import datetime as dt
import json
import os
import random
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from anyio.from_thread import BlockingPortal, start_blocking_portal
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import NORMALISED, engine_read, save, store_vault, underived
from test_recall_day_parity import _call

from evermatter import init, plan_progress, read_engine_client, read_engine_progress_state
from evermatter import server as server_module

pytestmark = pytest.mark.timeout(400)

#: How many invented vaults of each layout. `EVERMATTER_PROGRESS_SEEDS` asks for more.
SEEDS = int(os.environ.get("EVERMATTER_PROGRESS_SEEDS", "2"))
LAYOUTS = {"nested": "Knowledge Base/", "root": ""}
MODE = plan_progress.MODE
NOW = dt.datetime(2026, 5, 6, 7, 8, 9, 120, tzinfo=dt.UTC)


def key(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012x}"


#: The ids do not sort as the titles and the paths do.
WORKSHOP, GARDEN, TOOLS, SUMMED = key(0xA2), key(0xA1), key(0xB1), key(0xB2)
UNKNOWN = key(0xFF)

HEAD = """---
type: collection
exomem_id: {id}
title: {title}
semantic_profile: {profile}
collection_version: 1
schema_version: 1
lifecycle: active
storage: {{strategy: sqlite, source: Items, format_version: 1}}
item_schema:
  natural_key: [{key}]
  fields:
"""
CORE = ("title", "kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "area", "parent")
EVIDENCE = """    progress_evidence:
      type: array
      items:
        type: object
        properties:
          collection: {type: string, required: true}
          role: {type: string, required: true}
          view: {type: string, required: true}
"""
MOTIVATION = "    motivation: {type: array, items: {type: string}}\n"


def plan(ident: str, title: str, *, more: str = EVIDENCE + MOTIVATION, without: tuple[str, ...] = ()) -> str:
    core = "".join(f"    {name}: {{type: string{', required: true' if name == 'title' else ''}}}\n"
                   for name in CORE if name not in without)
    windows = "    window_start: {type: date}\n    window_end: {type: date}\n    tags: {type: array, items: {type: string}}\n"
    return HEAD.format(id=ident, title=title, profile="planning", key="title") + core + windows + more + "---\n"


def register(ident: str, title: str, fields: str, views: str = "", *, natural: str = "name") -> str:
    return HEAD.format(id=ident, title=title, profile="records", key=natural) + fields + views + "---\n"


TOOL_FIELDS = """    name: {type: string, required: true}
    state: {type: enum, enum: [sharp, blunt]}
    bought: {type: date}
    weight: {type: number}
    count: {type: integer}
"""
OPEN = {"kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week"}


class Side:
    """One vault, the plans and registers in it, and both readers."""

    def __init__(self, root: Path, socket: Path, base: str, portal: BlockingPortal, server: Client) -> None:
        self.root, self.base, self.portal, self.server = root, base, portal, server
        self.engine = read_engine_client.ReadEngineClient(socket, **PATIENT)
        self.engine.reopen_store(1)

    def path(self, text: str) -> str:
        layer = "Planning" if "semantic_profile: planning" in text else "Records"
        title = next(line for line in text.splitlines() if line.startswith("title: ")).removeprefix("title: ")
        return f"{self.base}{layer}/{title}/_collection.md"

    def create(self, text: str, rows: list[dict[str, Any]] | tuple[()] = ()) -> str:
        """Make the collection, and give its path."""
        path = self.path(text)
        command = "plan_memory" if "/Planning/" in f"/{path}" else "record_memory"
        _call(self.root, command, action="create", manifest_path=path, manifest_text=text, why="Start a list")
        for row in rows:
            self.add(path, row)
        return path

    def add(self, path: str, row: dict[str, Any]) -> dict[str, Any]:
        command, verb = ("plan_memory", "add") if "/Planning/" in f"/{path}" else ("record_memory", "append")
        return _call(self.root, command, action=verb, collection=path, item=row, why="Note one more")

    def bulk(self, ident: str, rows: list[dict[str, Any]]) -> None:
        source = f"{self.base}Sources/Inventory.md"
        save(self.root, source, "---\ntype: source\ntitle: Inventory\ncreated: 2026-01-02\n---\n\nEvery drawer, counted.\n")
        for at in range(0, len(rows), 50):
            guards = _call(self.root, "record_memory", action="inspect", collection=ident)["lifecycle_guards"]
            done = _call(self.root, "record_memory", action="bulk_upsert", collection=ident, why="Note them all", source=source,
                  rows=[{"item": row} for row in rows[at:at + 50]],
                  expected_container_hash=guards["expected_container_hash"])
            assert done.get("user_summary", "").startswith("Saved"), done

    def python(self, args: dict[str, Any]) -> dict[str, Any]:
        return _call(self.root, "review_memory", mode=MODE, **args)

    def public(self, args: dict[str, Any]) -> dict[str, Any]:
        """Python's reply through the public door, without what the door adds to every reply."""
        sent = {"queue": "plan_progress", **args}
        reply = self.portal.call(lambda: self.server.call_tool("list_review_items", sent, raise_on_error=False))
        return {name: value for name, value in reply.structured_content.items() if name not in NORMALISED}

    def ask(self, args: dict[str, Any], *, change=lambda state: state, mode: str = MODE, **frame):
        def state(sent: dict[str, Any]) -> dict[str, Any]:
            made = read_engine_progress_state.frame_state(self.root, now=NOW)
            return change({**made, "read": sent["read"]})

        digests = {"governance": read_engine_client.governance_digest(self.root)}
        frame = {"state": state, "digests": lambda sent: {**sent, **digests}, **frame}
        return engine_read(self.engine, self.root, {"mode": mode, **args}, "progress", **frame)

    def same(self, **args: Any) -> dict[str, Any]:
        """Python's reply, which the engine gives too."""
        oracle, served = self.python(args), self.ask(args)
        assert (served.status, served.reason, served.intents) == ("served", None, []), (args, oracle)
        assert json.dumps(served.reply, ensure_ascii=False) == json.dumps(oracle, ensure_ascii=False), args
        return oracle

    def refused(self, reason: str, args: dict[str, Any] | None = None, **frame: Any) -> None:
        served = self.ask(args or {}, **frame)
        assert (served.status, served.reason, served.reply) == ("not_served", reason, None), args


@pytest.fixture(params=["nested"])
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """An empty vault of the layout that the parameter names, with one clock for both readers."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    clock = SimpleNamespace(now=lambda tz: NOW.astimezone(tz))
    monkeypatch.setattr(plan_progress, "dt", SimpleNamespace(datetime=clock, UTC=dt.UTC))
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        server = Client(server_module.build_server(require_auth=False))
        with start_blocking_portal() as portal, portal.wrap_async_context_manager(server):
            yield Side(root, engine[1], LAYOUTS[request.param], portal, server)


both_layouts = pytest.mark.parametrize("side", list(LAYOUTS), indirect=True)


# --- The frame of the reply, the collections and the items that are not taken ------------------------------------------


@both_layouts
def test_the_plans_are_counted_with_and_without_a_selector(side) -> None:
    empty = side.same()
    assert (empty["collections_scanned"], empty["items"]) == (0, [])
    assert empty["generated_at"] == "2026-05-06T07:08:09.000120Z"
    # Python leaves out a fraction of 0.
    whole = read_engine_progress_state.state(side.root, in_store=True, now=NOW.replace(microsecond=0))
    assert whole["generated_at"] == "2026-05-06T07:08:09Z"
    workshop = side.create(plan(WORKSHOP, "Workshop"))
    assert side.same()["collections_scanned"] == 1
    side.create(plan(GARDEN, "Garden"))
    tools = side.create(register(TOOLS, "Tools", TOOL_FIELDS))
    assert side.same()["collections_scanned"] == 2

    for path in (WORKSHOP, workshop, f"evermatter://memory/{WORKSHOP}"):
        reply = side.same(path=path)
        assert (reply["collections_scanned"], reply["collections_unavailable"]) == (1, 0), path
    for path in (TOOLS, tools, UNKNOWN):
        reply = side.same(path=path)
        assert (reply["collections_scanned"], reply["collections_unavailable"]) == (0, 1), path
    side.refused("name_unresolved", {"path": "Workshop"})
    side.refused("name_unresolved", {"path": f"{side.base}Planning/None/_collection.md"})


#: An item that the review does not take, for each reason, and one that has nothing for it to look at.
NOT_TAKEN = (
    {**OPEN, "title": "Oil the vice"},
    {**OPEN, "title": "Sort the drill bits", "progress_evidence": [], "motivation": []},
    {**OPEN, "title": "Hang the saws", "status": "planned"},
    {**OPEN, "title": "Buy a lathe", "status": "candidate", "commitment": "uncommitted", "horizon": "inbox"},
    {**OPEN, "title": "Read about glue", "status": "planned", "commitment": "considering"},
    {**OPEN, "title": "Build the bench", "status": "completed"},
    {**OPEN, "title": "Paint the door", "status": "completed", "lifecycle": "archived"},
    {"title": "Woodwork", "kind": "area"},
)
BOUND = {"progress_evidence": [{"collection": f"evermatter://memory/{TOOLS}", "role": "progress", "view": "sharp"}],
         "motivation": [f"evermatter://memory/{key(0xC1)}"]}


@both_layouts
def test_an_item_that_is_not_open_or_names_nothing_is_not_taken(side) -> None:
    side.create(register(TOOLS, "Tools", TOOL_FIELDS, "views:\n  sharp: {query: {filters: {state: sharp}}}\n"))
    rows = [row if row["status" if "status" in row else "kind"] in ("active", "area") else {**row, **BOUND} for row in NOT_TAKEN]
    side.create(plan(WORKSHOP, "Workshop"), rows)
    reply = side.same()
    assert (reply["collections_scanned"], reply["items_matched"], reply["bindings_executed"]) == (1, 0, 0)


@pytest.mark.parametrize("without", [(EVIDENCE + "    motivation: {type: string}\n", ()), ("", ("health", "priority")), (MOTIVATION, ())])
def test_a_plan_without_some_of_the_fields_is_read(side, without) -> None:
    more, fields = without
    text = {"motivation": "The shelf is crooked"} if "motivation: {type: string}" in more else {}
    side.create(plan(WORKSHOP, "Workshop", more=more, without=fields), [{**OPEN, "title": "Oil the vice", **text}])
    assert side.same()["items_matched"] == 0


def test_a_limit_is_read_as_python_reads_it(side) -> None:
    side.create(plan(WORKSHOP, "Workshop"), [{**OPEN, "title": "Oil the vice"}])
    for limit in (None, 1, 0, -3, 99, 100, 101, 10**9, 2.0, 0.5, "7", True, False, [], {}):
        side.same(limit=limit)
    side.refused("args_unported", {"limit": 1e30})


# --- What the engine leaves to Python ----------------------------------------------------------------------------------


def test_each_argument_and_mode_of_another_queue_is_pythons(side) -> None:
    for name, value in {"state": "open", "categories": ["x"], "ref": "evermatter://review/x", "query": "x", "detail": "all",
                        "family": "x", "continuation": "x", "window_days": 7}.items():
        side.refused("args_unported", {name: value})
        assert side.ask({name: None}).status == "served", name
    for mode in ("attention", "plan_progress", None):
        side.refused("args_unported", mode=mode)
    side.refused("args_unported", {"path": 5})


def test_a_caller_or_a_vault_that_the_port_does_not_know_is_pythons(side) -> None:
    def narrowed(sent: dict[str, Any]) -> dict[str, Any]:
        return {**sent, "unrestricted": False}

    served = side.ask({}, principal=narrowed)
    assert served.status == "not_served" and served.reason
    side.refused("file_mode", change=lambda state: {**state, "progress": {**state["progress"], "in_store": False}})
    side.refused("registry_skew", change=lambda state: {**state, "progress": {**state["progress"], "rules": None}})
    side.refused("deadline", budget_ms=lambda _sent: 101)


def test_a_policy_makes_the_review_pythons(side) -> None:
    side.create(plan(WORKSHOP, "Workshop"))
    side.same()
    folder = side.root / f"{side.base}_Governance/rules"
    folder.mkdir(parents=True)
    (folder / "one.yaml").write_text("id: x\n", encoding="utf-8")
    served = side.ask({})
    assert (served.status, served.reason) == ("not_served", "governance")


# --- The pages that motivate an item -----------------------------------------------------------------------------------


def ref(number: int | str, scheme: str = "evermatter") -> str:
    return f"{scheme}://memory/{key(number) if isinstance(number, int) else number}"


def bound(title: str, view: str | None = None, *, role: str = "progress", collection: str = TOOLS, **more: Any) -> dict[str, Any]:
    """An open item, with one view as its evidence."""
    evidence = {} if view is None else {"progress_evidence": [{"collection": ref(collection), "role": role, "view": view}]}
    return {**OPEN, "title": title, **evidence, **more}


def page(status: str, ident: int, more: str = "") -> str:
    return (f"---\ntype: insight\nexomem_id: {key(ident)}\ntitle: Bench {ident}\nstatus: {status}\ncreated: 2026-01-02\n"
            f"updated: 2026-01-02\n{more}---\n# Bench\n\nThe bench stands by the window.\n")


def pages(side: Side, texts: dict[str, str]) -> None:
    paths = [f"{side.base}Notes/Insights/{name}.md" for name in texts]
    for path, text in zip(paths, texts.values(), strict=True):
        save(side.root, path, text)
    ends = time.monotonic() + 120
    while any(underived(side.root, path) for path in paths):
        assert time.monotonic() < ends, "the pages were not derived"
        time.sleep(0.05)


CURRENT, REPLACED, POINTED, TWICE, NOWHERE = 0xC1, 0xC2, 0xC3, 0xC4, 0xC5


@both_layouts
def test_a_page_that_motivates_an_item_is_current_replaced_or_unavailable(side) -> None:
    pages(side, {
        "current": page("active", CURRENT), "replaced": page("superseded", REPLACED),
        "pointed": page("active", POINTED, 'superseded_by: ["[[current]]"]\n'),
        "one": page("active", TWICE), "other": page("superseded", TWICE)})
    path = side.create(plan(WORKSHOP, "Workshop"), [
        bound("Move the bench", motivation=[ref(REPLACED), ref(CURRENT, "exomem"), ref(NOWHERE), ref(TWICE), ref(POINTED)]),
        bound("Air the shed", motivation=[ref(CURRENT)])])
    reply = side.same()
    assert (reply["items_matched"], reply["motivation_consulted"], reply["unavailable"]["motivation_unavailable"]) == (2, 5, 2)
    moved = next(item for item in reply["items"] if item["intent"]["title"] == "Move the bench")
    assert [entry["superseded"] for entry in moved["motivation"]] == [True, False, None, None, False]
    assert moved["divergence"]["motivation_superseded"] == 1
    # The identities are those of the items that the reply keeps.
    assert side.same(limit=1)["motivation_consulted"] in (1, 5)
    # Python answers the same behind the public door.
    assert json.dumps(side.public({})) == json.dumps(reply)
    # A collection has an id too.
    side.add(path, bound("Name the plan", motivation=[ref(WORKSHOP)]))
    assert side.same()["motivation_consulted"] == 6


def test_more_identities_than_the_budget_are_not_looked_up(side) -> None:
    pages(side, {"current": page("active", CURRENT)})
    many = [ref(0x1000 + number) for number in range(70)]
    # The last item names pages that the budget no longer covers, and one that it does.
    rows = [bound(f"Shelf {9 - number}", motivation=many[number * 14:number * 14 + 14] + [ref(CURRENT)]) for number in range(5)]
    side.create(plan(WORKSHOP, "Workshop"), rows)
    reply = side.same()
    assert (reply["motivation_consulted"], reply["motivation_truncated"]) == (64, True)
    assert reply["unavailable"]["motivation_budget_exhausted"] == 7 and reply["unavailable"]["motivation_unavailable"] == 63
    assert side.same(limit=2)["motivation_truncated"] is False


# --- The saved views that an item names as evidence --------------------------------------------------------------------

VIEWS = """views:
  zinc sharp: {query: {filters: {state: sharp}}}
  all: {query: {columns: [weight, name]}}
  two: {query: {limit: 2}, sort: [weight, desc]}
  heavy: {query: {sort_by: name, descending: true, filters: [{column: weight, op: gte, value: 2.5}, {column: bought, op: exists}]}}
  early: {query: {date_column: bought, date_to: '2025-01-31'}}
  either: {query: {filters: [{column: state, op: in, value: [sharp, blunt]}], limit: 1}}
  none: {query: {filters: {name: "No such tool"}}}
  count: {query: {filters: {state: sharp}, aggregate: count, limit: 1}}
"""
AGGREGATES = ("min:weight", "max:weight", "sum:count", "avg:weight", "distinct:state", "group:state", "group:bought", "sum:state")
#: A register keeps no more than a dozen or so views, so these have one of their own.
SUMS = "views:\n" + "".join(f"  by {name.replace(':', ' ')}: {{query: {{aggregate: '{name}'}}}}\n" for name in AGGREGATES)
VIEWS_LEFT = """views:
  last: {query: {aggregate: 'latest:bought'}}
  profile: {query: {aggregate: profile}}
  pinned: {query: {version: 1, select: [name]}}
"""
SERVED = ("zinc sharp", "all", "two", "heavy", "early", "either", "none", "count")
TOOL_ROWS = [
    {"name": "plane", "state": "sharp", "bought": "2025-01-31", "weight": 2.5, "count": 1},
    {"name": "Chisel", "state": "sharp", "bought": "2024-11-02", "weight": 0.3, "count": 6},
    {"name": "saw", "state": "blunt", "bought": "2025-03-04", "weight": 1.25},
    {"name": "mallet", "weight": 3},
    {"name": "Éclat", "state": "sharp", "bought": "2025-05-06", "weight": 12.75, "count": 2},
]


@pytest.fixture
def workshop(side):
    """Tools with the views over them, and the plan whose items name those."""
    side.create(register(TOOLS, "Tools", TOOL_FIELDS, VIEWS), TOOL_ROWS)
    side.path_of_plan = side.create(plan(WORKSHOP, "Workshop"))
    return side


@both_layouts
def test_each_view_gives_its_counts_and_nothing_else(workshop) -> None:
    workshop.create(register(SUMMED, "Sums", TOOL_FIELDS, SUMS), TOOL_ROWS)
    views = [(TOOLS, view) for view in SERVED] + [(SUMMED, f"by {name.replace(':', ' ')}") for name in AGGREGATES]
    for number in range(0, len(views), 4):
        evidence = [{"collection": ref(collection), "role": plan_progress.ROLES[at % 2], "view": view}
                    for at, (collection, view) in enumerate(views[number:number + 4])]
        workshop.add(workshop.path_of_plan, bound(f"Task {99 - number}", progress_evidence=evidence))
    reply = workshop.same()
    assert (reply["bindings_executed"], sum(reply["unavailable"].values())) == (len(views), 0)
    seen = {entry["view"]: entry["observed"] for item in reply["items"] for entry in item["evidence"]}
    counts = {view: (value["matched"], value["returned"], value["truncated"]) for view, value in seen.items()}
    assert counts["two"] == (5, 2, True) and counts["either"] == (4, 1, True) and counts["none"] == (0, 0, False)
    assert counts["count"] == (3, 0, False) and counts["all"] == (5, 5, False) and counts["zinc sharp"] == (3, 3, False)
    assert {counts[f"by {name.replace(':', ' ')}"] for name in AGGREGATES} == {(5, 0, False)}

    # The next answer counts a new row, under a new snapshot.
    workshop.add(TOOLS, {"name": "gouge", "state": "sharp"})
    after = {entry["view"]: entry["observed"] for item in workshop.same()["items"] for entry in item["evidence"]}
    assert after["zinc sharp"]["matched"] == 4 and after["zinc sharp"]["snapshot"] != seen["zinc sharp"]["snapshot"]


def test_a_view_of_another_shape_is_pythons(side) -> None:
    side.create(register(TOOLS, "Tools", TOOL_FIELDS, VIEWS_LEFT), TOOL_ROWS)
    for number, view in enumerate(("last", "profile", "pinned")):
        plan_id = key(0x200 + number)
        side.create(plan(plan_id, f"Plan {number}"), [bound("Sharpen the plane", view)])
        assert side.python({"path": plan_id})["items_matched"] == 1
        side.refused("args_unported", {"path": plan_id})


@both_layouts
def test_each_reason_for_no_answer_is_counted(workshop) -> None:
    garden = workshop.create(plan(GARDEN, "Garden"), [bound("Prune the pear", "zinc sharp", motivation=[ref(NOWHERE)])])
    named = [(TOOLS, "progress", "zinc sharp"), (TOOLS, "completion", "zinc sharp"), (TOOLS, "progress", "zinc sharp"),
             (UNKNOWN, "progress", "zinc sharp"), (GARDEN, "progress", "all"), (TOOLS, "completion", "Zinc sharp"),
             (TOOLS, "completion", "count")]
    evidence = [{"collection": ref(collection), "role": role, "view": view} for collection, role, view in named]
    evidence.append({"collection": ref(TOOLS, "exomem"), "role": "progress", "view": "zinc sharp"})
    workshop.add(workshop.path_of_plan, bound("Sharpen the plane", progress_evidence=evidence))
    reply = workshop.same()
    # The garden sorts first. A pair that ran once does not run again, but another spelling of its reference does.
    assert [item["collection_id"] for item in reply["items"]] == [GARDEN, WORKSHOP]
    assert reply["unavailable"] == {**dict.fromkeys(plan_progress.UNAVAILABLE_REASONS, 0), "collection_unavailable": 1,
                                    "profile_mismatch": 1, "view_unavailable": 1, "motivation_unavailable": 1}
    counts = reply["items"][1]["divergence"]
    assert (counts["evidence_bindings"], counts["resolved_bindings"], counts["progress_bindings"]) == (8, 5, 5)
    assert workshop.same(path=garden)["items_reviewed"] == 1
    assert workshop.same(path=WORKSHOP)["bindings_executed"] == reply["bindings_executed"]


def test_more_views_than_the_budget_are_not_run(side) -> None:
    side.create(register(TOOLS, "Tools", TOOL_FIELDS, VIEWS), TOOL_ROWS)

    def evidence(number: int) -> list[dict[str, str]]:
        # Views that the register does not have count as runs too.
        views = [f"view {number * 14 + at}" for at in range(14)]
        return [{"collection": ref(TOOLS), "role": "progress", "view": view} for view in ("zinc sharp", *views)]

    side.create(plan(WORKSHOP, "Workshop"), [bound(f"Rack {number}", progress_evidence=evidence(number)) for number in range(5)])
    reply = side.same()
    assert (reply["bindings_executed"], reply["bindings_truncated"]) == (64, True)
    assert (reply["unavailable"]["view_unavailable"], reply["unavailable"]["budget_exhausted"]) == (63, 7)
    # The view that ran is still known when the budget is used up.
    assert all(item["evidence"][0]["resolved"] for item in reply["items"])


def test_the_items_are_ordered_and_cut_by_their_ids(workshop) -> None:
    titles = ("willow", "Ash", "éa", "birch", "Zelkova", "oak", "Elm", "teak", "fir", "yew")
    for title in titles:
        workshop.add(workshop.path_of_plan, bound(title, "zinc sharp", motivation=[ref(CURRENT)], priority="high"))
    reply = workshop.same()
    assert reply["items_matched"] == len(titles)
    ids = [item["plan_id"] for item in reply["items"]]
    assert ids == sorted(ids) and [item["intent"]["title"] for item in reply["items"]] != sorted(titles)
    for limit in (1, 4, 10):
        cut = workshop.same(limit=limit)
        assert (cut["items_reviewed"], cut["truncated"]) == (limit, limit < 10)
        assert [item["plan_id"] for item in cut["items"]] == ids[:limit]


def test_a_row_that_changes_after_its_view_was_made_is_read_as_it_is_now(workshop) -> None:
    workshop.add(workshop.path_of_plan, bound("Sharpen the plane", "zinc sharp"))
    before = workshop.same()["items"][0]["evidence"][0]["observed"]["matched"]
    row = _call(workshop.root, "record_memory", action="query", collection=TOOLS, filters=[
        {"column": "name", "op": "eq", "value": "saw"}])["rows"][0]
    state = _call(workshop.root, "record_memory", action="inspect", collection=TOOLS)
    _call(workshop.root, "record_memory", action="update", collection=TOOLS, item_key=row["record_id"],
          changes={"state": "sharp"}, expected_container_hash=state["lifecycle_guards"]["expected_container_hash"],
          expected_item_version=row["item_version"], why="The saw is sharp again")
    assert workshop.same()["items"][0]["evidence"][0]["observed"]["matched"] == before + 1


LINKED = """    name: {type: string, required: true}
    spot: {type: link}
    note: {type: string}
"""


def test_a_view_over_links_is_served_unless_it_selects_by_one(side) -> None:
    pages(side, {"shed": page("active", CURRENT)})
    side.create(register(TOOLS, "Tools", LINKED, """views:
  noted: {query: {filters: {note: long}, columns: [name]}}
  whole: {query: {filters: {note: long}}}
  there: {query: {filters: {spot: "[[shed]]"}}}
  astray: {query: {filters: {note: odd}}}
  sorted: {query: {sort_by: spot}}
"""), [{"name": "rake", "note": "long", "spot": "[[shed]]"}, {"name": "hoe", "note": "odd", "spot": "[[No such shed]]"}])
    path = side.create(plan(WORKSHOP, "Workshop"), [bound("Rake", "noted")])
    side.same()
    reasons = {}
    for number, view in enumerate(("whole", "there", "astray", "sorted")):
        plan_id = key(0x200 + number)
        side.create(plan(plan_id, f"Plan {number}"), [bound("Look", view)])
        served, oracle = side.ask({"path": plan_id}), side.python({"path": plan_id})
        reasons[view] = served.reason
        assert served.reason or json.dumps(served.reply) == json.dumps(oracle), view
    assert reasons == {"whole": None, "there": "args_unported", "astray": None, "sorted": "args_unported"}
    assert side.same(path=path)["bindings_executed"] == 1


def test_a_view_shows_no_more_rows_than_its_limit_and_what_fits(side) -> None:
    fields = "    name: {type: string, required: true}\n    note: {type: string}\n    late: {type: string}\n"
    side.create(register(TOOLS, "Tools", fields, """views:
  first: {query: {sort_by: name}}
  most: {query: {limit: 150, columns: [name]}}
  large: {query: {limit: 1000, columns: [name, note]}}
  last: {query: {sort_by: name, descending: true, limit: 3}}
"""))
    side.bulk(TOOLS, [{"name": f"screw {number:03d}", "note": "x" * 150} for number in range(180)])
    ids = {}
    for number, view in enumerate(("first", "most", "large", "last")):
        ids[view] = key(0x200 + number)
        side.create(plan(ids[view], f"Plan {number}"), [bound("Count the screws", view)])

    def counts(reply: dict[str, Any]) -> tuple[Any, ...]:
        seen = reply["items"][0]["evidence"][0]["observed"]
        return seen["matched"], seen["returned"], seen["truncated"]

    assert counts(side.same(path=ids["first"])) == (180, 100, True)
    assert counts(side.same(path=ids["most"])) == (180, 150, True)
    # Python cuts this page to what a reply holds.
    side.refused("page_unported", {"path": ids["large"]})
    matched, returned, truncated = counts(side.python({"path": ids["large"]}))
    assert matched == 180 and returned < 180 and truncated

    # A row past the first 500 has a field that none of those has: Python withholds the whole page.
    side.bulk(TOOLS, [{"name": f"nail {number:03d}", "note": "y"} for number in range(830)])
    assert counts(side.same(path=ids["last"])) == (1010, 3, True)
    side.add(TOOLS, {"name": "zip tie 1", "late": "yes"})
    side.refused("page_unported", {"path": ids["last"]})
    assert side.python({"path": ids["last"]})["unavailable"]["result_withheld"] == 1


@pytest.mark.parametrize("names", [10, 60, 200])
def test_a_cut_page_of_a_long_view_is_served_while_its_token_fits(side, names) -> None:
    """A page that is cut has a token that repeats the view, and Python fails on one that is too long."""
    known = ["saw", "plane", *(f"tool number {number}" for number in range(names))]
    filters = json.dumps([{"column": "name", "op": "in", "value": known}])
    side.create(register(TOOLS, "Tools", TOOL_FIELDS, f"views:\n  known: {{query: {{limit: 1, filters: {filters}}}}}\n"), TOOL_ROWS)
    side.create(plan(WORKSHOP, "Workshop"), [bound("Count the tools", "known")])
    served, oracle = side.ask({}), side.python({})
    assert served.reason in (None, "page_unported")
    assert served.reason or json.dumps(served.reply) == json.dumps(oracle)
    assert (served.reason is None) or names > 10, served.reason
    if names == 200:
        assert served.reason == "page_unported" and oracle["unavailable"]["query_unavailable"] == 1


def test_a_plan_whose_own_page_is_too_large_is_pythons(side) -> None:
    """Python's query of a plan holds each row twice within 64 KiB, so it gives up on a plan long before the 100 items
    that it asks for, and counts the plan as unavailable."""
    path = side.create(plan(WORKSHOP, "Workshop", without=("health", "priority", "area", "parent")))
    refused = None
    for number in range(110):
        side.add(path, bound(f"Job {number}", motivation=[ref(CURRENT)]))
        if number % 10 == 9 or number > 100:
            served, oracle = side.ask({}), side.python({})
            if served.reason is None:
                assert json.dumps(served.reply) == json.dumps(oracle) and not refused, number
            else:
                assert served.reason == "page_unported"
                refused = refused or number + 1
    assert refused is not None and refused >= 30, refused
    assert (oracle["collections_scanned"], oracle["collections_unavailable"]) == (0, 1)


def test_a_row_that_python_could_refuse_leaves_the_review_to_python(workshop) -> None:
    workshop.add(workshop.path_of_plan, bound("Sharpen the plane", "zinc sharp"))
    workshop.same()

    def ruled(**changes: Any):
        def change(state: dict[str, Any]) -> dict[str, Any]:
            progress = state["progress"]
            return {**state, "progress": {**progress, "rules": {**progress["rules"], **changes}}}
        return change

    workshop.refused("page_unported", change=ruled(standings={}))
    workshop.refused("page_unported", change=ruled(lifecycles=["archived"]))
    workshop.refused("page_unported", change=ruled(required=["health", "colour"]))


def test_a_collection_that_lies_in_files_is_pythons(side) -> None:
    side.create(plan(WORKSHOP, "Workshop"))
    folder = side.root / f"{side.base}Records/Loose"
    folder.mkdir(parents=True)
    text = register(TOOLS, "Loose", TOOL_FIELDS).replace("strategy: sqlite", "strategy: markdown-items")
    (folder / "_collection.md").write_text(text, encoding="utf-8")
    side.refused("file_mode")


# --- Invented vaults ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(SEEDS))
@both_layouts
def test_an_invented_vault_gives_the_same_reply_or_a_named_refusal(side, seed) -> None:
    pick = random.Random(seed)
    words = ("oak", "Ash", "éa", "", " ", "10", "9", "2.50", "true", "x, y: z", '"q" \\ t', "\u2028 🪚")
    texts = {f"page {number}": page(pick.choice(("active", "superseded", "draft")), 0xC0 + number % 5) for number in range(7)}
    pages(side, texts)

    def value(kind: str) -> Any:
        return {"string": lambda: pick.choice(words), "number": lambda: pick.choice((1, 2.5, -0.1, 0, 1e16, 7)),
                "integer": lambda: pick.choice((0, 1, -4, 12)), "boolean": lambda: pick.random() < 0.5,
                "date": lambda: f"2025-0{pick.randint(1, 9)}-1{pick.randint(0, 9)}",
                "enum": lambda: pick.choice(("sharp", "blunt"))}[kind]()

    registers, views = [key(0x300 + number) for number in range(3)], {}
    for at, ident in enumerate(registers):
        kinds = {f"{pick.choice('zmka')}{number}": pick.choice(("string", "number", "integer", "boolean", "date", "enum")) for number in range(5)}
        if pick.random() < 0.5:
            kinds["date"] = "date"
        fields = "    name: {type: string, required: true}\n" + "".join(
            f"    {name}: {{type: {kind}{', enum: [sharp, blunt]' if kind == 'enum' else ''}}}\n" for name, kind in kinds.items())
        views[ident] = [f"View {number}" for number in range(6)]
        declared = "views:\n"
        for name in views[ident]:
            asked: dict[str, Any] = {}
            chosen = pick.sample(list(kinds), 2)
            if pick.random() < 0.7:
                op = pick.choice(("eq", "ne", "gt", "gte", "lt", "lte", "in", "nin", "exists", "missing", "contains", "icontains", "startswith"))
                given = [value(kinds[chosen[0]]) for _ in range(2)] if op in ("in", "nin") else value(kinds[chosen[0]])
                asked["filters"] = [{"column": chosen[0], "op": op, "value": given}] if pick.random() < 0.7 else {chosen[0]: value(kinds[chosen[0]])}
            if pick.random() < 0.4:
                asked |= {"sort_by": chosen[1], "descending": pick.random() < 0.5}
            if pick.random() < 0.4:
                asked["limit"] = pick.choice((1, 3, 1000))
            if pick.random() < 0.3:
                asked["columns"] = chosen
            if pick.random() < 0.3:
                asked["aggregate"] = pick.choice(("count", *(f"{name}:{chosen[1]}" for name in ("min", "max", "sum", "avg", "distinct", "group"))))
            if pick.random() < 0.3:
                asked[pick.choice(("date_from", "date_to"))] = pick.choice(("2025-04-12", "2025", "soon"))
            declared += f"  {name}: {{query: {json.dumps(asked, ensure_ascii=False)}}}\n"
        side.create(register(ident, f"Shelf {at}", fields, declared), [
            {"name": f"thing {number}", **{name: value(kind) for name, kind in kinds.items() if pick.random() < 0.7}}
            for number in range(pick.randint(0, 9))])
    plans = [key(0x400 + number) for number in range(2)]
    known = [*registers, *plans, UNKNOWN]
    for at, ident in enumerate(plans):
        rows = []
        for number in range(pick.randint(1, 6)):
            row = bound(f"{pick.choice(words)} job {number}") if pick.random() < 0.8 else {"title": f"Later {number}", "status": "candidate"}
            named = [pick.choice(known) for _ in range(pick.randint(0, 5))]
            row["progress_evidence"] = [
                {"collection": ref(name, pick.choice(("evermatter", "exomem"))), "role": pick.choice(plan_progress.ROLES),
                 "view": pick.choice((*views.get(name, ()), "View 9"))} for name in named]
            if pick.random() < 0.7:
                row["motivation"] = [ref(0xC0 + number) for number in pick.sample(range(8), pick.randint(0, 5))]
            if pick.random() < 0.3:
                row |= {"window_start": "2026-01-01", "window_end": "2026-02-01", "tags": ["wood", "éa"]}
            rows.append(row)
        side.create(plan(ident, f"Plan {at}"), rows)

    served = []
    for args in ({}, {"limit": 2}, {"path": plans[0]}, {"path": plans[1], "limit": 1}, {"path": registers[0]}):
        oracle, reply = side.python(args), side.ask(args)
        if reply.status == "served":
            assert json.dumps(reply.reply, ensure_ascii=False) == json.dumps(oracle, ensure_ascii=False), (seed, args)
            served.append(args)
        else:
            # The last is a header that this port's reading of YAML is not sure of.
            assert reply.reason in ("args_unported", "page_unported", "collection_shape"), (seed, args, reply.reason)
    assert served, "the engine served no reply, so nothing was compared"
