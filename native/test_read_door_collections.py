"""The reads of collections and of what they kept through the read door, in a real managed service: what is told of one
collection, a row's history, the review of the plans, an episode, and the names of the pages.

Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_collections.py``.
"""

from __future__ import annotations

import json

import pytest
import record_fixtures
import test_collection_inspect_parity as gardens
import test_read_door_service as pages
from read_door_service import result_of
from test_read_door_lookups import keys, lookup, said
from test_read_door_service import (
    answered,
    compared,
    handed_back,
    same_from_both,
    store_mode_service,
)
from test_read_page_parity import built_engine  # noqa: F401 - the fixture is used by name

from evermatter import access, kbdir, read_door, reply_judge

pytestmark = pytest.mark.timeout(1500, method="signal")

SETTINGS = [f"EVERMATTER_READ_DOOR_{command.upper()}" for command in (*read_door.COLLECTIONS, *read_door.LOOKUPS)]
SHADOW, ON = dict.fromkeys(SETTINGS, "shadow"), dict.fromkeys(SETTINGS, "on")
LEDGER, ENTRY = "Publications ledger", "quarterly-note"
#: The parts of a reply in which the owner's own names stand as keys.
OWNED = ("fields", "field_definitions", "item_schema", "values", "contract", "definition", "rows", "nodes")


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine):  # noqa: F811
    """A service that holds a note, a collection with a row, a plan with an item, and an episode."""
    with store_mode_service(tmp_path_factory.mktemp("door-collections"), built_engine) as found:
        found.running(**SHADOW)
        found.owner = found.token()
        found.page = pages.created(found, "Retry policy", "Keep retries bounded")
        manage = lambda operation, **arguments: found.mcp(  # noqa: E731
            "manage_memory", {"operation": operation, "arguments": arguments}, found.owner)
        manage("records.create", manifest_path=record_fixtures.LEDGER_COLLECTION_PATH, why="Track published entries",
               manifest_text=record_fixtures.LEDGER_MANIFEST_TEXT.replace("strategy: markdown-items", "strategy: sqlite"),
               scaffold=True)
        found.row = row_of(found, "query_records", LEDGER, "add_record", record_fixtures.ledger_item())["record_id"]
        manage("plans.create", manifest_path=gardens.PLAN_PATH, manifest_text=gardens.PLAN, why="Plan the sowing")
        found.item = row_of(
            found, "query_plan_items", gardens.PLAN_PATH, "add_plan_item", {"title": "Sow the beans"})["plan_id"]
        kept = found.mcp("save_episode", {
            "subject": "Harbour ferry", "summary": "The noon ferry was chosen.", "decided": ["Take the noon ferry."]},
            found.owner)
        found.episode = named(kept, "episode")
        assert found.episode, kept
        yield found


def named(part, name: str):
    """The first value under ``name`` in a reply, or None."""
    if isinstance(part, dict):
        return part[name] if isinstance(part.get(name), str) else next(filter(None, (named(v, name) for v in part.values())), None)
    return next(filter(None, (named(value, name) for value in part)), None) if isinstance(part, list) else None


def row_of(service, reads: str, collection: str, adds: str, item: dict) -> dict:
    """The row that this save made, as the worker reads it once a busy service has saved it."""
    rows = lambda: result_of(service.post_mcp(reads, {"collection": collection}, service.owner))[  # noqa: E731
        "structuredContent"].get("rows")
    service.until(lambda: rows() is not None, 60)
    service.mcp(adds, {"collection": collection, "item": item, "why": "Note it"}, service.owner)
    service.until(rows, 90)
    return rows()[0]


def plan(service, **options):
    """The call that asks for the items of the plan."""
    return lambda: service.post_mcp("query_plan_items", {
        "collection": gardens.PLAN_PATH, **({"options": options} if options else {})}, service.owner)


def reads(service) -> dict:
    """The command of each read, the way it goes, and its call."""
    manifest = record_fixtures.LEDGER_COLLECTION_PATH
    return {
        "a collection": ("record_memory", "served", lookup(service, "records.inspect", collection=LEDGER)),
        "a collection by its path": ("record_memory", "served", lookup(service, "records.inspect", collection=manifest)),
        "no such collection": ("record_memory", "name_unresolved", lookup(service, "records.inspect", collection="Gannets")),
        "how a collection is made": ("record_memory", "served", lookup(service, "records.describe")),
        "a row's past": ("record_memory", "served", lookup(
            service, "records.history", collection=LEDGER, item_key=service.row)),
        "a plan": ("plan_memory", "served", lookup(service, "plans.inspect", collection=gardens.PLAN_PATH)),
        "every plan": ("plan_memory", "served", lookup(service, "plans.inspect")),
        "a query of a plan": ("plan_memory", "served", plan(service)),
        "a plan as a table": ("plan_memory", "served", plan(
            service, output_format="markdown", hierarchy_mode="descendants")),
        "a plan as a sheet": ("plan_memory", "args_unported", plan(service, output_format="csv")),
        "the plans": ("review_memory", "served", lambda: service.post_mcp(
            "list_review_items", {"queue": "plan_progress"}, service.owner)),
        "an episode": ("episode_memory", "served", lookup(service, "episodes.inspect", episode=service.episode)),
        "the names of the pages": ("inspect_name_drift", "served", lookup(service, "maintenance.name_drift")),
        "a stranger": ("record_memory", "not_owner", lookup(
            service, "records.inspect", collection=LEDGER, stranger=True)),
    }


def test_a_shadowed_read_of_a_collection_is_compared(service):
    """Catches a read that changes for its caller because it is compared, and a field that only one of the two gives."""
    service.running()
    alone = {name: answered(call) for name, (_, _, call) in reads(service).items()}
    service.running(**SHADOW)
    assert {name: answered(call) for name, (_, _, call) in reads(service).items()} == alone
    wrong = {}
    for name, (command, way, call) in reads(service).items():
        if way == "served":
            found = compared(service, command, call, "same", "differs")
            if found["differs"]["count"]:
                wrong[name] = found["classes"]["differs"]
        elif way != "not_owner":
            handed_back(service, way, call, command)
    assert not wrong, wrong


def test_the_status_can_name_every_field_of_such_a_read(service):
    """Catches a judge that shows a difference in a read as an unknown field, so that nobody can say which it is."""
    service.running(**SHADOW)
    unnamed = {}
    for name, (_, way, call) in reads(service).items():
        if way == "served":
            own = {key for part in OWNED for key in under(said(call()), part)}
            unnamed[name] = sorted({key for key in keys(said(call())) if reply_judge.name(key) == "*"} - own)
    assert unnamed and not (found := {name: some for name, some in unnamed.items() if some}), json.dumps(found)


def under(part, name: str) -> set[str]:
    """Every key below the parts of a reply that are called ``name``."""
    if isinstance(part, dict):
        return {key for at, value in part.items() for key in (keys(value) if at == name else under(value, name))}
    return {key for value in part for key in under(value, name)} if isinstance(part, list) else set()


def test_a_read_of_a_collection_through_the_door_is_the_workers_reply(service):
    """Catches a guard, a count or a public name that only one of the two processes gives."""
    told = same_from_both(service, {name: (way, call) for name, (_, way, call) in reads(service).items()}, ON)
    assert "expected_container_hash" in told["a collection"][2] and ENTRY in told["a row's past"][2]
    assert "Take the noon ferry" in told["an episode"][2] or service.episode in told["an episode"][2]
    assert "outcome" in told["the names of the pages"][2]
    assert all("Sow the beans" in told[name][2] for name in ("a query of a plan", "a plan as a table"))


def test_what_the_owner_closes_leaves_these_reads_at_once(service):
    """Catches a row, a guard or a page name that the door sends on after the owner closed its folder."""
    service.running(**ON)
    closed = sorted({path.rpartition("/")[0].removeprefix("Knowledge Base/")
                     for path in (record_fixtures.LEDGER_COLLECTION_PATH, service.page["path"])})
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    shown = ("a collection", "a row's past", "the names of the pages")
    assert [pages.in_time(service, reads(service)[name][2])[1] for name in shown] == ["served"] * len(shown)
    rules.write_text(f"excluded: {json.dumps(closed)}\n", encoding="utf-8")
    try:
        for name in shown:
            assert pages.in_time(service, reads(service)[name][2])[1] != "served", name
    finally:
        rules.unlink()
