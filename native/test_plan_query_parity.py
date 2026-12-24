"""Query a plan and list the plans through Python and through the built read engine, and compare the replies.

Python is the oracle: a call that the engine serves gives Python's reply byte for byte, and one that it does not port is
refused with its named reason. Each test names what the engine must serve and each refusal that it expects.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_plan_query_parity.py``
"""

from __future__ import annotations

import datetime as dt
import json
import os
import random
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
import test_plan_progress_parity as progress
from anyio.from_thread import start_blocking_portal
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_plan_progress_parity import (
    LAYOUTS,
    NOW,
    both_layouts,
    key,
    page,
    pages,
    plan,
    ref,
    register,
)
from test_query_records_parity import PUBLIC, import_files
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import NORMALISED, engine_read, store_vault
from test_recall_day_parity import _call

from evermatter import capabilities, init, planning, read_engine_client, record_formats, records
from evermatter import server as server_module
from evermatter.vault_store import mode

pytestmark = pytest.mark.timeout(400)

WORKSHOP, GARDEN, SHED, ORCHARD, TOOLS = key(0xA2), key(0xA1), key(0xA3), key(0xA4), key(0xB1)
#: The keys of rows that a test names. They do not sort as the titles do.
BENCH, VICE, SAWS, GLUE, LATHE = (key(number) for number in (0xD5, 0xD1, 0xD4, 0xD2, 0xD3))
GONE, WOOD = key(0xEE), key(0xD8)


def item(collection: str, ident: str, scheme: str = "evermatter") -> str:
    """The name of one item of a plan."""
    return f"{scheme}://plan/{collection}/{ident}"


MORE = """    note: {type: string}
    due: {type: date}
    checked: {type: datetime}
    weight: {type: number}
    count: {type: integer}
    ready: {type: boolean}
    size: {type: enum, enum: [small, large]}
    book: {type: link}
    books: {type: array, items: {type: link}}
    maker: {type: object, properties: {name: {type: string}, since: {type: date}}}
"""
TOOL_FIELDS = "    name: {type: string, required: true}\n    weight: {type: number}\n"


class Side(progress.Side):
    """One vault with plans, and both readers of `plan_memory`."""

    def add(self, path: str, row: dict[str, Any], ident: str | None = None, **more: Any) -> dict[str, Any]:
        if ident is None:
            return super().add(path, row)
        return _call(self.root, "plan_memory", action="add", collection=path, item=row, plan_id=ident, why="Note one more", **more)

    def update(self, collection: str, ident: str, action: str = "update", **more: Any) -> None:
        held = _call(self.root, "plan_memory", action="query", collection=collection, plan_id=ident)["rows"][0]
        guards = _call(self.root, "plan_memory", action="inspect", collection=collection)["lifecycle_guards"]
        _call(self.root, "plan_memory", action=action, collection=collection, plan_id=ident, why="Change it",
              expected_container_hash=guards["expected_container_hash"], expected_item_version=held["item_version"], **more)

    def python(self, args: dict[str, Any]) -> dict[str, Any]:
        with capabilities.active_surface(PUBLIC):
            return _call(self.root, "plan_memory", **{"action": "query", **args})

    def public(self, args: dict[str, Any], tool: str = "query_plan_items") -> dict[str, Any]:
        reply = self.portal.call(lambda: self.server.call_tool(tool, args, raise_on_error=False))
        return {name: value for name, value in reply.structured_content.items() if name not in NORMALISED}

    def ask(self, args: dict[str, Any], *, change=lambda state: state, **frame):
        args = {"action": "query", **args}

        def state(sent: dict[str, Any]) -> dict[str, Any]:
            with capabilities.active_surface(PUBLIC):
                made = read_engine_client.records_frame_state(
                    self.root, args, flat=True, pending_saves=0, profile="planning", now=NOW,
                    unreflected=read_engine_client.unreflected_counts(self.root, "planning") if args["action"] == "inspect" else None)
            return change({"read": sent["read"], "records": made})

        digests = {"governance": read_engine_client.governance_digest(self.root)}
        return engine_read(self.engine, self.root, args, "records",
                           **{"state": state, "digests": lambda sent: {**sent, **digests}, **frame})

    def same(self, collection: str | None = WORKSHOP, **args: Any) -> dict[str, Any]:
        """Python's reply, which the engine gives too."""
        args = {**({} if collection is None else {"collection": collection}), **args}
        oracle, served = self.python(args), self.ask(args)
        assert (served.status, served.reason, served.intents) == ("served", None, []), (args, oracle)
        assert json.dumps(served.reply, ensure_ascii=False) == json.dumps(oracle, ensure_ascii=False), args
        self.records = [(record["path"], record["unit"]) for record in served.records]
        assert len(set(self.records)) == len(self.records)
        return oracle

    def refused(self, reason: str, args: dict[str, Any] | None = None, **frame: Any) -> None:
        args = {"collection": WORKSHOP, **(args or {})}
        served = self.ask({name: value for name, value in args.items() if value is not ...}, **frame)
        assert (served.status, served.reason, served.reply) == ("not_served", reason, None), args

    def python_refuses(self, reason: str, args: dict[str, Any]) -> None:
        """The engine hands the call back, and Python has no answer either."""
        self.refused(reason, args)
        with pytest.raises(Exception):  # noqa: B017 - the words of the refusal are Python's own
            self.python({"collection": WORKSHOP, **args})


@pytest.fixture(params=["nested"])
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """An empty vault of the layout that the parameter names, with one clock for both readers."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    # The text of a page takes its own time, a moment after the reply's.
    for module in (planning, record_formats):
        real = module.dt.datetime
        monkeypatch.setattr(module, "dt", SimpleNamespace(UTC=dt.UTC, date=dt.date, time=dt.time, timedelta=dt.timedelta, timezone=dt.timezone, datetime=_Clock(real)))
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        server = Client(server_module.build_server(require_auth=False))
        with start_blocking_portal() as portal, portal.wrap_async_context_manager(server):
            yield Side(root, engine[1], LAYOUTS[request.param], portal, server)


class _Clock:
    """`datetime.datetime` with a clock that stands still."""

    def __init__(self, real: type) -> None:
        self.real = real

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)

    def __call__(self, *args: Any, **more: Any) -> Any:
        return self.real(*args, **more)

    def now(self, tz: dt.tzinfo | None = None) -> dt.datetime:
        return NOW.astimezone(tz)


def titles(reply: dict[str, Any]) -> list[str]:
    return [row["title"] for row in reply["rows"]]


ROWS = (
    (WOOD, {"title": "Woodwork", "kind": "area"}),
    (BENCH, {"title": "Build the bench", "kind": "outcome", "status": "active", "commitment": "committed", "horizon": "quarter",
             "area": item(WORKSHOP, WOOD), "window_start": "2026-04-01", "window_end": "2026-06-30", "weight": 40.5, "count": 1,
             "ready": True, "size": "large", "tags": ["wood", "Ash"]}),
    (VICE, {"title": "Oil the vice", "kind": "outcome", "status": "planned", "commitment": "considering", "horizon": "week", "due": "2026-05-09",
            "weight": 1.0, "count": 10, "ready": False, "size": "small", "checked": "2026-05-01T10:00:00Z"}),
    (SAWS, {"title": "hang the saws", "status": "planned", "commitment": "considering", "horizon": "month", "due": "2026-05-02", "weight": 1, "count": 9,
            "checked": "2026-05-01T09:30:00+02:00", "maker": {"since": "2020-01-02", "name": "the cooper's"}}),
    (GLUE, {"title": "Étude on glue \"hot\" | cold", "status": "candidate", "commitment": "uncommitted", "horizon": "inbox",
            "weight": 9.965896606445312e-05, "count": -3}),
    (LATHE, {"title": "E\u0301tude with a lathe\nand more", "status": "waiting", "commitment": "considering", "horizon": "year", "priority": "high", "health": "at-risk"}),
)


def workshop(side: Side, more: str = MORE, extra: str = "") -> str:
    path = side.create(plan(WORKSHOP, "Workshop", more=more + progress.EVIDENCE + progress.MOTIVATION).replace(
        "\n---\n", f"\n{extra}---\n"))
    for ident, row in ROWS:
        side.add(path, row, ident)
    return path


# --- One plan and its rows ---------------------------------------------------------------------------------------------


@both_layouts
def test_a_plan_is_queried_by_each_of_its_names(side) -> None:
    path = side.create(plan(WORKSHOP, "Workshop"))
    empty = side.same()
    assert (empty["rows"], empty["total_matched"], empty["generated_at"]) == ([], 0, "2026-05-06T07:08:09.000120Z")
    for ident, row in ROWS:
        side.add(path, {name: value for name, value in row.items() if name not in ("due", "weight", "count", "ready", "size", "checked", "maker")}, ident)
    for name in (WORKSHOP, path, ref(WORKSHOP), "Workshop", "workshop"):
        reply = side.same(name)
        assert reply["total_matched"] == len(ROWS), name
        assert set(side.records) == {(path, WORKSHOP), *((path, ident) for ident, _ in ROWS)}
    assert reply["rows"][0]["id"]
    # Python answers the same behind the public door.
    shown = side.public({"collection": path})
    assert json.dumps(shown) == json.dumps(side.ask({"collection": path}).reply)
    side.refused("name_unresolved", {"collection": GONE})
    side.refused("name_unresolved", {"collection": "Nothing"})
    side.refused("name_unresolved", {"collection": ref(WORKSHOP, "exomem")})
    side.create(register(TOOLS, "Tools", TOOL_FIELDS))
    side.python_refuses("collection_shape", {"collection": TOOLS})


@both_layouts
def test_every_status_and_lifecycle_is_selected(side) -> None:
    workshop(side)
    for ident, status in ((VICE, "completed"), (GLUE, "cancelled")):
        side.update(WORKSHOP, ident, changes={"status": status, "commitment": "committed" if ident == VICE else "uncommitted"})
    side.update(WORKSHOP, SAWS, changes={"status": "cancelled", "lifecycle": "archived"})
    assert side.same()["total_matched"] == 5
    assert titles(side.same(lifecycle="archived")) == ["hang the saws"]
    assert side.same(lifecycle="all")["total_matched"] == len(ROWS)
    for status in ("candidate", "planned", "active", "blocked", "waiting", "completed", "cancelled"):
        side.same(lifecycle="all", filters=[{"column": "status", "op": "eq", "value": status}])
    side.python_refuses("args_unported", {"lifecycle": "Active"})
    side.python_refuses("args_unported", {"lifecycle": ""})
    for ident in (BENCH, SAWS, GONE, "x"):
        reply = side.same(plan_id=ident)
        assert (reply["returned"], "body" in reply) == ((1, True) if ident in (BENCH, SAWS) else (0, False))
    path = side.path(plan(WORKSHOP, "Workshop"))
    side.add(path, {"title": "Sweep", "tags": []}, key(0xD6), body="# Sweep\n\nEach Friday, \"well\".\n")
    assert side.same(plan_id=key(0xD6))["body"].startswith("# Sweep")
    side.refused("args_unported", {"plan_id": BENCH, "limit": 5})
    side.refused("args_unported", {"plan_id": BENCH, "lifecycle": "all"})
    side.refused("args_unported", {"plan_id": 5})


OPERATORS = {
    "eq": ("planned", 1, 1.0, True, "1", None, "2026-05-02"), "ne": ("planned", 1, False, None),
    "gt": (1, "2026-05-02", "2026-05-01T08:00:00Z"), "gte": (1.0, "2026-05-02"), "lt": (10, "2026-05-09"), "lte": (9, "2026-05-09T00:00:00Z"),
    "in": (["planned", "active"], [1, "10"], []), "contains": ("the", "É", "e\u0301", "1"),
    "exists": (True, False), "missing": (True, False), "startswith": ("H", "é"), "icontains": ("THE", "é"), "nin": (["planned"], [1.0]),
    "like": ("x",),
}


@both_layouts
def test_each_operator_selects_what_python_selects(side) -> None:
    workshop(side)
    served, refused = set(), set()
    for op, values in OPERATORS.items():
        for column in ("title", "status", "weight", "count", "due", "checked", "ready", "size", "plan_id"):
            for value in values:
                args = {"collection": WORKSHOP, "filters": [{"column": column, "op": op, "value": value}]}
                answer = side.ask(args)
                if answer.status == "not_served":
                    assert answer.reason == "args_unported", args
                    refused.add(op)
                    continue
                assert json.dumps(answer.reply) == json.dumps(side.python(args)), args
                served.add(op)
    assert (served, refused - served) == (set(OPERATORS) - {"like"}, {"like"})
    both = side.same(filters=[{"value": "planned", "column": "status"}, {"op": "gt", "column": "weight", "value": 0.5}])
    assert both["total_matched"] == 2
    assert side.same(filters=[{"column": "plan_id", "value": BENCH}])["total_matched"] == 1
    # The names of letters, composed and not, and of another case.
    for value in ("Étude on glue \"hot\" | cold", "E\u0301tude on glue \"hot\" | cold", "étude on glue \"hot\" | cold", "Hang the saws"):
        side.same(filters=[{"column": "title", "op": "eq", "value": value}])


def test_a_filter_that_the_port_does_not_know_is_pythons(side) -> None:
    workshop(side)
    for one in ({"column": "nothing", "value": 1}, {"column": "status", "op": "matches", "value": "x"}, {"value": "x"},
                {"column": "maker", "op": "exists", "value": True}, {"column": "tags", "op": "contains", "value": "wood"},
                {"column": "maker.name", "op": "eq", "value": "x"}, {"column": "item_version", "op": "eq", "value": "x"},
                {"column": "status", "op": "eq", "value": "planned", "extra": 1}, {"column": "count", "op": "gt", "value": [1]}):
        side.refused("args_unported", {"filters": [one]})
    side.refused("args_unported", {"filters": {"status": "planned"}})
    side.refused("args_unported", {"filters": [{"column": "status", "value": "planned"}] * 129})


@both_layouts
def test_rows_are_sorted_with_empty_values_both_ways(side) -> None:
    workshop(side)
    for column in ("title", "status", "due", "checked", "weight", "count", "ready", "size", "priority", "plan_id", "area"):
        for descending in (False, True):
            assert side.same(sort_by=column, descending=descending)["total_matched"] == len(ROWS)
    for column in ("nothing", "maker.name", "item_version", ""):
        side.refused("args_unported", {"sort_by": column})


@both_layouts
def test_the_columns_are_those_of_the_call(side) -> None:
    workshop(side)
    for columns in (["title"], ["status", "title", "status"], ["plan_id", "item_version", "title"], ["item_version"], [],
                    ["weight", "collection_id", "ambiguous", "maker"], ["tags", "due", "inferred"]):
        for output in ("json", "markdown"):
            side.same(columns=columns, output_format=output)
    for columns in (["nothing"], ["title", "maker.name"], ["record_id"], ["parent_record_id"], "title", [1]):
        side.refused("args_unported", {"columns": columns})
    # The public tool asks for the key and the version beside what a person names.
    assert side.public({"collection": WORKSHOP, "columns": ["title"]})["query"]["columns"] == ["title", "plan_id", "item_version"]


@both_layouts
def test_a_page_as_text_is_pythons(side) -> None:
    workshop(side)
    table = side.same(output_format="markdown", sort_by="title")["rendered"]
    assert table.count("\n| ") >= 6 and "the cooper's" in table
    side.same(output_format="markdown", filters=[{"column": "title", "value": "none"}])
    side.same(output_format="markdown", columns=["title", "tags", "maker", "weight", "ready"])
    side.same(output_format="json")
    side.refused("args_unported", {"output_format": "csv"})
    side.python_refuses("args_unported", {"output_format": "html"})


@both_layouts
def test_the_pages_of_a_long_answer_follow_each_other(side) -> None:
    path = workshop(side)
    for limit in (1, 0, -1, None, 1000, 5000):
        side.same(limit=limit)
    asked = {"filters": [{"column": "status", "op": "ne", "value": "blocked"}], "sort_by": "title", "limit": 2}
    seen, sent, tokens = [], None, []
    for _ in range(3):
        reply = side.same(**asked, **({} if sent is None else {"continuation": sent}))
        seen += titles(reply)
        sent = reply["continuation"]
        tokens.append(sent)
    assert len(set(seen)) == len(ROWS) and tokens[2] is None and all(tokens[:2])
    # A token of another query, another lifecycle or an older state is Python's to refuse, and so is a broken one.
    side.python_refuses("args_unported", {**asked, "sort_by": "status", "continuation": tokens[0]})
    side.python_refuses("args_unported", {**asked, "lifecycle": "all", "continuation": tokens[0]})
    side.python_refuses("args_unported", {**asked, "continuation": tokens[0][:-1] + "x"})
    side.python_refuses("args_unported", {**asked, "continuation": "x"})
    side.add(path, {"title": "Sweep"})
    side.python_refuses("args_unported", {**asked, "continuation": tokens[0]})
    assert side.same(**asked)["total_matched"] == len(ROWS) + 1


@both_layouts
def test_dates_bound_the_rows(side) -> None:
    workshop(side)
    for column in ("due", "checked", "window_start"):
        for bounds in ({"date_from": "2026-05-01"}, {"date_to": "2026-05-02"}, {"date_from": "2026-05-01", "date_to": "2026-05-08"},
                       {"date_from": "2026-05-01T09:00:00Z"}):
            answer = side.ask({"collection": WORKSHOP, "date_column": column, **bounds})
            assert answer.status == "served", (column, bounds, answer.reason)
            side.same(date_column=column, **bounds)
    # A plan without a column for the bounds takes them for nothing.
    assert side.same(date_from="2030-01-01")["total_matched"] == len(ROWS)
    side.same(date_column="due")
    side.same(date_from="soon", date_column="due")
    side.refused("args_unported", {"date_from": "2026-05-01", "date_column": "nothing"})
    side.create(plan(GARDEN, "Garden", more="    date: {type: date}\n"), [
        {"title": "Sow beans", "date": "2026-04-02"}, {"title": "Prune the pear", "date": "2026-02-01"}, {"title": "Rake"}])
    assert side.same(GARDEN, date_from="2026-03-01")["total_matched"] == 1


# --- What a row names --------------------------------------------------------------------------------------------------


@both_layouts
def test_a_reference_is_shown_and_selected_as_the_vault_names_it(side) -> None:
    path = workshop(side)
    side.add(path, {"title": "Plane the top", "kind": "initiative", "parent": item(WORKSHOP, BENCH, "exomem"),
                    "area": item(WORKSHOP, WOOD, "exomem")}, key(0xD7))
    for scheme in ("exomem", "evermatter"):
        for column, value in (("parent", item(WORKSHOP, BENCH, scheme)), ("area", item(WORKSHOP, WOOD, scheme))):
            for op, held in (("eq", value), ("in", [value]), ("contains", value)):
                reply = side.same(filters=[{"column": column, "op": op, "value": held}])
                assert reply["total_matched"] == (1 if column == "parent" else 2), (column, op)
    side.same(sort_by="parent", output_format="markdown")
    side.same(plan_id=key(0xD7))


@both_layouts
def test_each_page_and_row_that_a_link_names_is_recorded(side) -> None:
    path = workshop(side)
    pages(side, {"Joinery": page("active", 0xC1), "Glues": page("active", 0xC2)})
    folder = f"{side.base}Notes/Insights"
    joinery = {"book": ref(0xC1), "books": [f"[[{folder}/Glues]]", item(WORKSHOP, VICE)]}
    side.add(path, {"title": "Read about joints", **joinery}, key(0xD7))
    side.same()
    assert {(f"{folder}/Joinery.md",) * 2, (f"{folder}/Glues.md",) * 2, (path, VICE)} <= set(side.records)
    side.same(plan_id=key(0xD7))
    assert set(side.records) == {(path, WORKSHOP), (path, key(0xD7)), (path, VICE),
                                 (f"{folder}/Joinery.md",) * 2, (f"{folder}/Glues.md",) * 2}
    side.refused("args_unported", {"filters": [{"column": "book", "op": "eq", "value": ref(0xC1)}]})
    side.refused("args_unported", {"sort_by": "book"})


# --- What the engine leaves to Python ----------------------------------------------------------------------------------


def test_each_argument_that_the_port_does_not_know_is_pythons(side) -> None:
    workshop(side)
    for name, value in {"query": {"version": 1}, "include_agent_history": True, "expand_children": True, "expand_child": "x",
                        "view": "x", "aggregate": "profile", "manifest_path": "x", "item": {}, "transition": "x"}.items():
        side.refused("args_unported", {name: value})
        side.refused("args_unported", {name: value, "plan_id": BENCH})
    for name in ("query", "include_agent_history", "view", "aggregate", "filters", "columns", "limit", "output_format"):
        assert side.ask({"collection": WORKSHOP, name: None}).status == "served", name
    side.same(include_agent_history=False)
    side.refused("args_unported", {"collection": ...})
    side.python_refuses("args_unported", {"hierarchy_depth": 9})
    side.python_refuses("args_unported", {"hierarchy_limit": 0})
    side.python_refuses("args_unported", {"hierarchy_mode": "tree"})
    side.refused("args_unported", {"limit": "7"})


def test_a_caller_or_a_vault_that_the_port_does_not_know_is_pythons(side) -> None:
    workshop(side)
    changed = {
        "registry_skew": lambda plans: {**plans, "rules": None},
    }
    for reason, change in changed.items():
        side.refused(reason, change=lambda state, change=change: {
            **state, "records": {**state["records"], "plans": change(state["records"]["plans"])}})
    # Filters that are not those of the call.
    served = side.ask({"collection": WORKSHOP}, change=lambda state: {**state, "records": {
        **state["records"], "plans": {**state["records"]["plans"], "filters": '[{"column":"status"}]'}}})
    assert (served.status, served.reason) == ("error", "bad_frame")
    served = side.ask({"collection": WORKSHOP}, principal=lambda sent: {**sent, "unrestricted": False})
    assert served.status == "not_served"
    side.refused("deadline", budget_ms=lambda _sent: 101)


def test_a_row_that_python_refuses_hands_every_call_back(side) -> None:
    workshop(side)
    side.same()

    def without(state: dict[str, Any]) -> dict[str, Any]:
        """The vault's values as if one status of a stored row were not among them."""
        plans = state["records"]["plans"]
        standings = plans["rules"]["standings"]
        name = "waiting"
        assert name in standings
        rules = {**plans["rules"], "standings": {one: value for one, value in standings.items() if one != name}}
        return {**state, "records": {**state["records"], "plans": {**plans, "rules": rules}}}

    side.refused("page_unported", {"filters": [{"column": "title", "value": "Oil the vice"}]}, change=without)


def test_a_policy_makes_the_query_pythons_also_one_that_comes_during_it(side) -> None:
    path = workshop(side)
    side.same()
    policy = side.root / f"{side.base}_Governance/policy.yaml"
    policy.parent.mkdir(exist_ok=True)

    def arrives(state: dict[str, Any]) -> dict[str, Any]:
        policy.write_text("x: 1\n", encoding="utf-8")
        return state

    side.refused("governance", change=arrives)
    policy.unlink()
    side.same()
    # One that lands while the engine reads. The plan is large enough for a call to last, and the clock starts with the
    # request, after the frame is made. Only a policy that came in the middle counts.
    for at in range(120):
        side.add(path, {"title": f"Drawer {at}"})
    args, send = {"collection": WORKSHOP, "limit": 1}, side.engine.request
    took: list[float] = []

    def timed(*sent: Any, **more: Any):
        started = time.monotonic()
        served = send(*sent, **more)
        took.append(time.monotonic() - started)
        return served

    side.engine.request = timed
    assert {side.ask(args).status for _ in range(5)} == {"served"}
    least, landed = min(took), 0

    def interrupted(*sent: Any, **more: Any):
        timer = threading.Timer(least * 0.6, lambda: policy.write_text("x: 1\n", encoding="utf-8"))
        timer.start()
        served = send(*sent, **more)
        timer.join()
        return served

    side.engine.request = interrupted
    for _ in range(12):
        landed += side.ask(args).reason == "governance"
        policy.unlink()
    assert landed >= 6, (landed, least)


def test_a_reply_near_pythons_bound_is_pythons(side) -> None:
    path = workshop(side)
    for at in range(40):
        side.add(path, {"title": f"Drawer {at}", "note": "x" * 1500}, key(0x100 + at))
    side.same(limit=5)
    side.python_refuses("page_unported", {"limit": 45})


def test_a_save_between_two_calls_is_seen(side) -> None:
    path = workshop(side)
    before = side.same()
    side.add(path, {"title": "Sweep"})
    after = side.same()
    assert after["snapshot"] != before["snapshot"] and after["total_matched"] == before["total_matched"] + 1


# --- The hierarchy around the rows -------------------------------------------------------------------------------------

#: Outcomes with initiatives and work items below them, each key by its place: the outcome, the initiative, the item.
def branch(*place: int) -> str:
    return key(0x1000 + sum(at * 16 ** (2 - level) for level, at in enumerate(place)))


def orchard(side: Side, *, outcomes: int = 2, initiatives: int = 2, items: int = 2, more: str = MORE) -> str:
    path = side.create(plan(ORCHARD, "Orchard", more=more))
    committed = {"status": "active", "commitment": "committed", "horizon": "year"}
    for one in range(1, outcomes + 1):
        side.add(path, {"title": f"Bed {one}", "kind": "outcome", **committed}, branch(one))
        for two in range(1, initiatives + 1):
            side.add(path, {"title": f"Bed {one} row {two}", "kind": "initiative", **committed, "tags": [],
                            "parent": item(ORCHARD, branch(one))}, branch(one, two))
            for three in range(1, items + 1):
                side.add(path, {"title": f"Bed {one} row {two} tree {three}", "kind": "work-item", **committed,
                                "parent": item(ORCHARD, branch(one, two))}, branch(one, two, three))
    return path


@both_layouts
def test_a_hierarchy_is_walked_as_python_walks_it(side) -> None:
    path = orchard(side)
    tree = [{"column": "plan_id", "op": "eq", "value": branch(1, 2, 1)}]
    top = [{"column": "kind", "op": "eq", "value": "outcome"}]
    for depth in (0, 1, 3, 8):
        up = side.same(ORCHARD, filters=tree, hierarchy_mode="ancestors", hierarchy_depth=depth)["hierarchy"]
        assert (len(up["nodes"]), len(up["edges"])) == {0: (1, 0), 1: (2, 1)}.get(depth, (3, 2)), depth
        # A record names each item that the hierarchy shows.
        assert set(side.records) == {(path, ORCHARD), *((path, node["plan_id"]) for node in up["nodes"])}
        down = side.same(ORCHARD, filters=top, hierarchy_mode="descendants", hierarchy_depth=depth, sort_by="title",
                         descending=True)["hierarchy"]
        assert len(down["nodes"]) == {0: 2, 1: 6}.get(depth, 14), depth
    cut = set()
    for walk in ("ancestors", "descendants"):
        for limit in (1, 2, 3, 5, 7, 14, 500):
            for more in ({}, {"filters": top}, {"filters": tree}, {"columns": ["title"], "output_format": "markdown"},
                         {"limit": 3, "sort_by": "title"}):
                reply = side.same(ORCHARD, hierarchy_mode=walk, hierarchy_limit=limit, **more)
                cut.add((walk, reply["hierarchy"]["truncated"]))
                assert reply["query"]["hierarchy_mode"] == walk
    assert len(cut) == 4
    side.same(ORCHARD, hierarchy_mode="none", hierarchy_depth=2, hierarchy_limit=7)
    side.python_refuses("args_unported", {"collection": ORCHARD, "hierarchy_mode": "ancestors", "output_format": "csv"})


@both_layouts
def test_a_parent_that_is_gone_is_left_out_and_a_link_of_a_node_is_shown(side) -> None:
    path = orchard(side, outcomes=1, initiatives=1, items=1)
    pages(side, {"Soil": page("active", 0xC1)})
    folder = f"{side.base}Notes/Insights"
    side.update(ORCHARD, branch(1), changes={"book": f"exomem://memory/{key(0xC1)}"})
    tree = [{"column": "plan_id", "op": "eq", "value": branch(1, 1, 1)}]
    shown = side.same(ORCHARD, filters=tree, hierarchy_mode="ancestors")["hierarchy"]
    assert [node["book"] for node in shown["nodes"] if "book" in node] == [ref(0xC1)]
    assert {(f"{folder}/Soil.md",) * 2, (path, branch(1))} <= set(side.records)
    # A plan loses no item: the product retracts none, and it takes no item below one that is not there. An older release
    # or another writer can have left such an item, so here one is written with that check off.
    with mock.patch.object(planning, "validate_hierarchy", lambda *_args, **_more: None):
        side.add(path, {"title": "Bed 9 row 1", "kind": "initiative", "status": "active", "commitment": "committed",
                        "horizon": "year", "parent": item(ORCHARD, branch(9))}, branch(9, 1))
        side.add(path, {"title": "Bed 9 row 1 tree 1", "status": "active", "commitment": "committed", "horizon": "year",
                        "parent": item(ORCHARD, branch(9, 1))}, branch(9, 1, 1))
    tree = [{"column": "plan_id", "op": "eq", "value": branch(9, 1, 1)}]
    gone = side.same(ORCHARD, filters=tree, hierarchy_mode="ancestors")["hierarchy"]
    assert [node["plan_id"] for node in gone["nodes"]] == [branch(9, 1), branch(9, 1, 1)]
    assert side.same(ORCHARD, plan_id=branch(9))["rows"] == []
    side.same(ORCHARD, hierarchy_mode="descendants")


# --- The list of all plans ---------------------------------------------------------------------------------------------


@both_layouts
def test_the_plans_are_listed(side) -> None:
    empty = side.same(None, action="inspect")
    assert (empty["kind"], empty["collections"], side.records) == ("planning_inventory", [], [])
    assert empty["next_action"]["state"] == "no_planning_collection"
    side.create(register(TOOLS, "Tools", TOOL_FIELDS), [{"name": "plane"}])
    assert side.same(None, action="inspect")["collections"] == []
    first = side.create(plan(WORKSHOP, "Workshop"), [{"title": "Oil the vice"}, {"title": "Hang the saws"}])
    one = side.same(None, action="inspect")
    assert [(row["committed"], row["held"], row["unreflected"]) for row in one["collections"]] == [(2, 0, 0)]
    assert "next_action" not in one
    paths = [first, *(side.create(plan(ident, title)) for ident, title in ((GARDEN, "Garden"), (SHED, "Shed"), (ORCHARD, "Orchard")))]
    side.create(register(key(0xB2), "Planes", TOOL_FIELDS))
    reply = side.same(None, action="inspect")
    assert [row["manifest_path"] for row in reply["collections"]] == sorted(paths)
    assert {path for path, _ in side.records} == set(paths)
    # Python answers the same behind the public door.
    assert json.dumps(side.public({})) == json.dumps(reply)
    side.refused("args_unported", {"action": "inspect"})
    side.refused("args_unported", {"action": "inspect", "collection": ..., "limit": 3})
    side.refused("file_mode", {"action": "inspect", "collection": ...}, change=lambda state: {
        **state, "records": {**state["records"], "list": None}})

    policy = side.root / f"{side.base}_Governance/policy.yaml"
    policy.parent.mkdir(exist_ok=True)

    def arrives(state: dict[str, Any]) -> dict[str, Any]:
        policy.write_text("x: 1\n", encoding="utf-8")
        return state

    side.refused("governance", {"action": "inspect", "collection": ...}, change=arrives)


# --- A plan that keeps a file for each item ----------------------------------------------------------------------------


def waiting(side: Side) -> None:
    """Wait until the store has written its files out, since the import reads the log of changes from its file."""
    ends = time.monotonic() + 120
    while mode.projections_queued(side.root):
        assert time.monotonic() < ends, "the files were not written"
        time.sleep(0.05)


@both_layouts
def test_a_plan_with_a_file_for_each_item_names_each_source(side, monkeypatch) -> None:
    # The store keeps the files of a plan that it took in, but it creates no such plan.
    monkeypatch.setattr(records, "require_store_storage", lambda _manifest: None)
    text = plan(ORCHARD, "Orchard", more=MORE).replace("strategy: sqlite", "strategy: markdown-items")
    path = side.path(text)
    _call(side.root, "plan_memory", action="create", manifest_path=path, manifest_text=text, why="Start a list")
    committed = {"status": "active", "commitment": "committed", "horizon": "year"}
    side.add(path, {"title": "Quince", "kind": "outcome", **committed}, branch(1))
    side.add(path, {"title": "Apple", "kind": "initiative", **committed, "parent": item(ORCHARD, branch(1))}, branch(1, 1))
    for at, title in enumerate(("Medlar", "Bullace", "Damson"), 1):
        side.add(path, {"title": title, **committed, "parent": item(ORCHARD, branch(1, 1))}, branch(1, 1, at))
    # A plan that is still kept in files is Python's, by each of its names and in the list.
    for name in (ORCHARD, path, "Orchard"):
        side.refused("name_unresolved", {"collection": name})
    side.refused("file_mode", {"action": "inspect", "collection": ...})
    waiting(side)
    import_files(side.root)
    reply = side.same(ORCHARD, sort_by="title")
    assert len(reply["source_versions"]) == 6
    side.same(ORCHARD, sort_by="title", descending=True, limit=2)
    side.same(ORCHARD, output_format="markdown", columns=["title"])
    tree = [{"column": "title", "value": "Damson"}]
    reply = side.same(ORCHARD, filters=tree, hierarchy_mode="ancestors", output_format="markdown")
    assert len(reply["source_versions"]) == 4 and len(side.records) == 4
    side.same(ORCHARD, plan_id=branch(1, 1, 2))
    side.same(None, action="inspect")


# --- An aggregate, and a saved view ------------------------------------------------------------------------------------


@both_layouts
def test_an_aggregate_is_pythons(side) -> None:
    workshop(side, more="".join(line for line in MORE.splitlines(True) if "link" not in line))
    side.same(aggregate="count", lifecycle="all")
    for output in ("json", "markdown"):
        for aggregate in ("count", "sum:weight", "avg:count", "min:count", "max:weight", "group:status", "distinct:horizon",
                          "group:ready", " sum : weight ", "sum:title", "distinct:weight"):
            for more in ({}, {"filters": [{"column": "status", "value": "planned"}]}, {"filters": [{"column": "title", "value": "x"}]}):
                reply = side.same(aggregate=aggregate, output_format=output, **more)
                assert reply["aggregate"] and reply["rows"] == []
                assert side.records == [(side.path(plan(WORKSHOP, "Workshop")), WORKSHOP)]
    side.same(aggregate="count", filters=[{"column": "area", "value": item(WORKSHOP, WOOD)}, {"column": "plan_id", "op": "ne", "value": VICE}])
    side.same(aggregate="count", sort_by="title", columns=["title"], limit=1, output_format="markdown")
    side.same(aggregate="count", date_from="2026-05-05", date_column="due")
    for aggregate in ("profile", "latest:due", "group:area", "distinct:plan_id", "sum:maker", "sum:nothing", "median:weight", "count:title", ""):
        side.refused("args_unported", {"aggregate": aggregate})
    side.refused("args_unported", {"aggregate": "sum:weight", "filters": [{"column": "plan_id", "value": VICE}]})
    side.python_refuses("args_unported", {"aggregate": "count", "hierarchy_mode": "ancestors"})


VIEWS = """views:
  planned: {query: {filters: {status: planned}}, sort: [title, desc]}
  short: {query: {columns: [title, due], sort_by: title, limit: 2}}
  woodwork: {query: {filters: [{column: area, op: eq, value: "exomem://plan/PLAN/WOOD"}]}}
  soon: {query: {date_from: "2026-05-01", date_to: "2026-05-31", date_column: due}}
  every: {query: {}}
  counted: {query: {aggregate: count}}
"""


@both_layouts
def test_a_saved_view_is_pythons(side) -> None:
    workshop(side, extra=VIEWS.replace("PLAN", WORKSHOP).replace("WOOD", WOOD))
    side.update(WORKSHOP, SAWS, changes={"status": "cancelled", "lifecycle": "archived"})
    found = {}
    for name in ("planned", "short", "woodwork", "soon", "every"):
        for output in ("json", "markdown"):
            found[name] = side.same(view=name, output_format=output)["total_matched"]
        side.same(view=name, hierarchy_mode="descendants", hierarchy_depth=1)
    # A view selects the items of every lifecycle.
    assert found == {"planned": 1, "short": 6, "woodwork": 1, "soon": 2, "every": 6}
    seen, sent = [], None
    for _ in range(3):
        reply = side.same(view="short", **({} if sent is None else {"continuation": sent}))
        seen, sent = seen + titles(reply), reply["continuation"]
    assert len(set(seen)) == 6 and sent is None
    first = side.same(view="short")["continuation"]
    side.python_refuses("args_unported", {"view": "every", "continuation": first})
    side.python_refuses("args_unported", {"continuation": first})
    side.refused("args_unported", {"view": "counted"})
    side.python_refuses("args_unported", {"view": "Planned"})
    for more in ({"filters": [{"column": "status", "value": "planned"}]}, {"lifecycle": "archived"}, {"lifecycle": "active"},
                 {"columns": ["title"]}, {"sort_by": "title"}, {"limit": 3}, {"aggregate": "count"}, {"descending": True},
                 {"date_from": "2026-05-01"}, {"plan_id": VICE}):
        side.refused("args_unported", {"view": "planned", **more})


# --- Invented plans and calls ------------------------------------------------------------------------------------------

#: How many invented plans. `EVERMATTER_PLAN_SEEDS` asks for more.
SEEDS = int(os.environ.get("EVERMATTER_PLAN_SEEDS", "2"))
TEXTS = ("Bench", "bench", "Étagère", "E\u0301tage\u0300re", "9", "10", "1.0", "true", "2026-05-02", "Rake | hoe", "\"Spade\"", "a\\b", "ß")
STANDINGS = (("candidate", "uncommitted", "inbox"), ("planned", "considering", "week"), ("planned", "considering", "year"),
             ("waiting", "considering", "month"))


def invented(rng: random.Random, at: int) -> dict[str, Any]:
    status, commitment, horizon = rng.choice(STANDINGS)
    may = {
        "note": rng.choice(TEXTS), "due": f"2026-05-{rng.randint(1, 9):02}", "weight": rng.choice((1, 1.0, 10, 9.5, -0.0, 0, 1e16, 2.5e-7)),
        "checked": rng.choice(("2026-05-02T00:00:00Z", "2026-05-02T01:00:00+02:00", "2026-05-01T22:00:00.5Z")),
        "count": rng.choice((0, 1, 9, 10, -3)), "ready": rng.random() < 0.5, "size": rng.choice(("small", "large")),
        "tags": rng.sample(("wood", "Ash", "glue"), rng.randint(0, 3)), "priority": rng.choice(("high", "low")),
        "maker": {"name": rng.choice(TEXTS)},
    }
    row = {"title": f"{rng.choice(TEXTS)} {at}", "status": status, "commitment": commitment, "horizon": horizon}
    return {**row, **{name: value for name, value in may.items() if rng.random() < 0.6}}


def asked_at_random(rng: random.Random) -> dict[str, Any]:
    columns = ("title", "status", "note", "due", "weight", "checked", "count", "ready", "size", "priority", "plan_id", "parent")
    values = (*TEXTS, 1, 1.0, True, False, 0, -3, 9.5, None, "2026-05-02T00:00:00Z", "2026-05-0", "planned", "high", "small")
    args: dict[str, Any] = {}

    def one() -> dict[str, Any]:
        op = rng.choice(("eq", "ne", "gt", "gte", "lt", "lte", "in", "nin", "contains", "exists", "missing"))
        value = rng.sample(values, rng.randint(0, 4)) if op in ("in", "nin") else rng.choice(values)
        return {"column": rng.choice(columns), "op": op, "value": value}

    if rng.random() < 0.6:
        args["filters"] = [one() for _ in range(rng.randint(0, 3))]
    if rng.random() < 0.5:
        args.update(sort_by=rng.choice(columns), descending=rng.random() < 0.5)
    if rng.random() < 0.3:
        args["columns"] = rng.sample((*columns, "tags", "maker", "item_version"), rng.randint(1, 5))
    if rng.random() < 0.3:
        args["lifecycle"] = rng.choice(("all", "active", "archived"))
    if rng.random() < 0.3:
        args.update(date_column=rng.choice(("due", "checked")), date_from=rng.choice(("2026-05-03", "2026-05-02T00:00:00Z")))
    if rng.random() < 0.3:
        args["output_format"] = "markdown"
    if rng.random() < 0.2:
        args["aggregate"] = rng.choice(("count", "sum:weight", "group:size", "distinct:note", "max:count"))
    else:
        args["limit"] = rng.choice((1, 4, 7))
        if rng.random() < 0.4:
            args.update(hierarchy_mode=rng.choice(("ancestors", "descendants")), hierarchy_depth=rng.randint(0, 8),
                        hierarchy_limit=rng.choice((1, 3, 9, 500)))
    return args


@pytest.mark.parametrize("seed", range(SEEDS))
@both_layouts
def test_invented_calls_get_the_same_reply(side, seed) -> None:
    rng = random.Random(f"{seed} {side.base}")
    path = orchard(side, outcomes=2, initiatives=1, items=2, more="".join(line for line in MORE.splitlines(True) if "link" not in line))
    for at in range(18):
        side.add(path, invented(rng, at))
    served = 0
    for _ in range(120):
        args = {"collection": ORCHARD, **asked_at_random(rng)}
        for _page in range(3):
            answer = side.ask(args)
            if answer.status == "not_served":
                assert answer.reason == "args_unported", (args, answer.reason)
                break
            oracle = side.python(args)
            assert (answer.status, json.dumps(answer.reply)) == ("served", json.dumps(oracle)), args
            served += 1
            if oracle["continuation"] is None:
                break
            args["continuation"] = oracle["continuation"]
    # A comparison of texts with numbers can be one that the port does not decide.
    assert served >= 100
