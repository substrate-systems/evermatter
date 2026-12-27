"""The rare reads through the read door, in a real managed service: folders, datasets, connections, Sources by address,
reviews of tags, of a page's history and of the worker's proposals, notes prepared from their Sources, the trash, vocabulary
registries, what an item of a review rests on, the reads of the maintenance, and the map.

Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_lookups.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_read_door_service as pages
from read_door_service import result_of
from test_audit_indexes_parity import side  # noqa: F401 - the fixture is used by name
from test_read_door_service import (
    answered,
    compared,
    handed_back,
    same_from_both,
    store_mode_service,
)
from test_read_page_parity import (  # noqa: F401 - the fixtures are used by name
    built_engine,
    coordinator_url,
    engine,
    release,
    runtime_dir,
)
from test_review_parity import page
from test_search_parity import serving

from evermatter import (
    access,
    audit,
    command_surface,
    commands,
    curation,
    dreamer_store,
    due_state,
    kbdir,
    original_fixity,
    read_door,
    read_door_lookups,
    read_door_serve,
    read_engine_client,
    read_engine_curation_state,
    read_engine_review_item_state,
    read_gate,
    reply_judge,
    runtime_state,
    writer_lease,
)
from evermatter.governance import policy, principal
from evermatter.read_door_process import DOOR
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(1500, method="signal")

SETTINGS = [f"EVERMATTER_READ_DOOR_{command.upper()}" for command in read_door.LOOKUPS]
SHADOW, ON = dict.fromkeys(SETTINGS, "shadow"), dict.fromkeys(SETTINGS, "on")
MAKER = "Elm Street Toolmakers"
URL = "https://tools.example/gauges?page=2"


#: What ``maintain_memory`` does for the file of the due entries, which a service has from its first repair on, and how many
#: dated claims the file then has.
RECONCILE = """
import json, os
from pathlib import Path
from evermatter import due_state
from evermatter.governance.principal import library_scope
with library_scope():
    held = due_state.reconcile(Path(os.environ["EVERMATTER_VAULT_PATH"]))
print(json.dumps(len(held["categories"]["prediction_window"])))
"""


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine):  # noqa: F811
    """A service that holds two linked notes, one with a tag, an entity, a dataset, one under raw protection, a Source
    with an address, and a note in the trash."""
    with store_mode_service(tmp_path_factory.mktemp("door-lookups"), built_engine) as found:
        found.running(**SHADOW)
        found.owner = found.token()
        found.mcp("manage_memory", {"operation": "connections.create_entity", "arguments": {
            "entity_type": "organization", "name": MAKER, "summary": "An invented workshop that makes gauges."}}, found.owner)
        found.page = pages.created(found, "Retry policy", "Keep retries bounded #reliability")
        found.linked = pages.created(found, "Backoff policy", "Cap the wait as in [[Retry policy]] #reliability\n\nAgreed. <!-- team:quay -->")
        worn = pages.created(found, "Worn policy", "Retry at once #reliability")
        # A date that came, so that the review has an item which one page settles.
        dated = pages.created(found, "Weir policy", "Read it at noon\n\n## Prediction\n\n- id: rim\n- check_by: 2026-01-09\n\nThe weir holds.")
        found.mcp("manage_memory", {
            "operation": "files.delete", "arguments": {"path": worn["path"], "confirm": True}}, found.owner)
        found.table = uploaded(found, "levels.csv", "station,level,read_on\nHeron gauge,4.2,2026-01-04\nGrebe gauge,3.1,2026-02-11\n")
        found.protected = found.mcp("save_evidence", {
            "scope": "harbor", "category": "protected", "name": "depths.json", "description": "Invented depths of a harbor.",
            "text": '[{"station": "Plover marker", "depth": 5.1}]', "options": {"raw_protection": True}, "detail": "full"},
            found.owner)["path"]
        found.mcp("save_source", {
            "title": "How to read a gauge", "source_kind": "article", "url": URL,
            "content": "Read the gauge at the lower edge of the water.\n"}, found.owner)
        address = lookup(found, "sources.by_url", url=URL)
        found.until(lambda: said(address())["state"] == "found", 120)
        found.source = said(address())["sources"][0]["path"]
        due = lambda: said(found.post_mcp("list_review_items", {"categories": ["prediction_window"]}, found.owner))["items"]  # noqa: E731
        found.until(lambda: [one["path"] for one in due()] == [dated["path"]], 120)
        found.item, found.dated = due()[0]["ref"], dated["path"]
        # A plan that makes one note and gives another one a new name. Nobody carries it out.
        found.to_come = f"{folder_of(found.linked['path'])}/Waiting policy.md"
        found.run_id = found.mcp("manage_memory", {"operation": "curation.propose", "arguments": {"plan": {
            "version": 1, "title": "The policies", "steps": [
                {"step_id": "note", "kind": "create-note", "args": {
                    "title": "Queue policy", "content": "## Observations\n\n- [finding] A queue is kept short. ^queue\n",
                    "relation_disposition": "reviewed_none", "relation_review_reason": "None fits."}},
                {"step_id": "name", "kind": "move", "args": {"old_path": found.linked["path"], "new_path": found.to_come}}]}}},
            found.owner)["run_id"]
        assert found.run(RECONCILE) >= 1
        yield found


def uploaded(service, name: str, text: str) -> str:
    """The path of a file that the owner uploads."""
    kept = service.ask(
        "POST", f"http://127.0.0.1:{service.local_port}/upload", headers={"authorization": f"Bearer {service.owner}"},
        data={"scope": "harbor", "category": "exports"}, files={"file": (name, text)})
    assert kept.status_code == 201, kept.text
    return kept.json().get("artifact_path") or kept.json()["path"]


def lookup(service, operation: str, *, stranger: bool = False, **arguments):
    """A call of the public read tool as the owner, or as nobody that the vault knows."""
    token = service.token(local=False) if stranger else service.owner
    return lambda: service.post_mcp(
        "inspect_memory", {"operation": operation, "arguments": arguments}, token, local=not stranger)


def said(response) -> dict:
    return result_of(response)["structuredContent"]


def folder_of(path: str) -> str:
    return path.rpartition("/")[0]


def lookups(service) -> dict:
    """The command of each lookup, the way it goes, and its call."""
    notes = folder_of(service.page["path"])
    return {
        "a folder": ("browse_memory", "served", lookup(service, "files.folders", path=notes)),
        "the first page of a folder": ("browse_memory", "served", lookup(service, "files.folders", path=notes, limit=1)),
        "a folder of files": (
            "browse_memory", "served", lookup(service, "files.folders", path=folder_of(service.table), recursive=True)),
        "an overview": ("browse_memory", "served", lookup(service, "files.overview", path=notes)),
        "an overview of files": ("browse_memory", "served", lookup(service, "files.overview", path=folder_of(service.table))),
        "no such folder": ("browse_memory", "name_unresolved", lookup(service, "files.folders", path=f"{notes}/None")),
        "a dataset": ("query_dataset", "served", lookup(service, "dataset.query", path=service.table)),
        "rows of a dataset": ("query_dataset", "served", lookup(
            service, "dataset.query", path=service.table, columns=["station"],
            filters=[{"column": "level", "op": "gt", "value": 4}])),
        "one value of a dataset": (
            "query_dataset", "served", lookup(service, "dataset.query", path=service.table, aggregate="sum:level")),
        "the columns of a dataset": (
            "query_dataset", "served", lookup(service, "dataset.query", path=service.table, aggregate="profile")),
        # A protected file's name begins as Evermatter's own names do, and only Python decides on those.
        "a dataset under raw protection": (
            "query_dataset", "name_unresolved", lookup(service, "dataset.query", path=service.protected)),
        "no such dataset": ("query_dataset", "args_unported", lookup(service, "dataset.query", path=f"{notes}/none.csv")),
        "what links a page": ("connect_memory", "served", lookup(service, "connections.inbound_links", target="Retry policy")),
        "what links a page by its path": (
            "connect_memory", "served", lookup(service, "connections.inbound_links", target=service.page["path"])),
        "an entity": ("connect_memory", "served", lookup(service, "connections.resolve_entity", name=MAKER)),
        "no such entity": ("connect_memory", "served", lookup(service, "connections.resolve_entity", name="Birch Lane Sawyers")),
        "a relation": (
            "connect_memory", "served", lookup(service, "connections.resolve_relation", requested_relation="part_of")),
        "links to suggest": (
            "connect_memory", "served", lookup(service, "connections.suggest_links", path=service.page["path"])),
        "links for a draft": ("connect_memory", "served", lookup(
            service, "connections.suggest_links", draft_title="Waiting", draft_body="Cap the wait before each retry.")),
        "the graph of a page": (
            "connect_memory", "served", lookup(service, "connections.graph_context", path=service.page["path"])),
        "the context of a page": (
            "connect_memory", "served", lookup(service, "connections.context", path=service.page["path"])),
        # The relation queue can hold reviews of a compiled note, and Python adds those to the reply.
        "relations to suggest": (
            "connect_memory", "not_ported", lookup(service, "connections.suggest_relations", path=service.linked["path"])),
        "relations for a draft": ("connect_memory", "served", lookup(
            service, "connections.suggest_relations", draft_title="Waiting", draft_body="Wait as in [[Retry policy]].")),
        "files": ("manage_memory_file", "served", lookup(service, "files.list", path=notes)),
        "files of a tree": (
            "manage_memory_file", "served", lookup(service, "files.list", path=folder_of(service.table), recursive=True)),
        "the trash": ("manage_memory_file", "served", lookup(service, "files.trash")),
        "held files": ("review_memory", "served", lookup(service, "review.held")),
        "a registry": ("schema_memory", "served", lookup(service, "schema.inspect", subject="relations")),
        "the versions of a registry": ("schema_memory", "served", lookup(service, "schema.history", subject="relations")),
        "what queries can ask": ("schema_memory", "args_unported", lookup(service, "schema.inspect", subject="query-engine")),
        "the map": ("viewer_map", "served", lookup(service, "graph.map")),
        "an address": ("inspect_source_url", "served", lookup(service, "sources.by_url", url=URL)),
        "no such address": ("inspect_source_url", "served", lookup(service, "sources.by_url", url="https://tools.example/saws")),
        "tags": ("review_memory", "served", lookup(service, "review.provenance", key="team")),
        "the tags of a page": (
            "review_memory", "served", lookup(service, "review.provenance", path=service.linked["path"])),
        "no such tag": ("review_memory", "served", lookup(service, "review.provenance", key="harbor")),
        "a history": ("review_memory", "served", lookup(service, "review.evolution", path=service.page["path"])),
        "a history by its words": ("review_memory", "served", lookup(service, "review.evolution", query="retry policy")),
        # Ranked lists can be compared in shadow. The worker keeps answering the caller.
        **{f"the queue {queue}{' and its arguments' * bool(more)}": (
            "review_memory", "review_pass",
            lambda queue=queue, more=more: service.post_mcp("list_review_items", {"queue": queue, **more}, service.owner))
           for queue in ("stale", "unprocessed_sources", "activation", "unlinked", "contradiction") for more in ({}, {"limit": 1})},
        "the settings of a review without a worker": ("review_memory", "index_missing", lookup(service, "review.dispositions")),
        "the settings of a review for a window that there is not": (
            "review_memory", "args_unported", lookup(service, "review.dispositions", window_days=0)),
        "an item of a review": ("review_memory", "served", lookup(service, "review.item", ref=service.item)),
        "no such item": (
            "review_memory", "due_state_behind", lookup(service, "review.item", ref="evermatter://review/deadbeefdeadbeefdeadbeef")),
        "a reference that is none": ("review_memory", "not_ported", lookup(service, "review.item", ref="Weir policy")),
        "what an item rests on": ("review_item_context", "served", lookup(service, "review.item_context", ref=service.item)),
        **{f"what an item rests on with {limit} at 1": (
            "review_item_context", "served", lookup(service, "review.item_context", ref=service.item, **{limit: 1}))
           for limit in read_door_lookups._LIMITS},
        "an item that changed since": ("review_item_context", "due_state_behind", lookup(
            service, "review.item_context", ref=service.item, expected_fingerprint="0" * 24)),
        "what no item rests on": ("review_item_context", "due_state_behind", lookup(
            service, "review.item_context", ref="evermatter://review/deadbeefdeadbeefdeadbeef")),
        "what a word of the vocabulary rests on": ("review_item_context", "args_unported", lookup(
            service, "review.item_context", ref="evermatter://review/vocabulary/deadbeefdeadbeefdeadbeef")),
        # The engine leaves an audit to Python where a page is that of a protected file, whichever check is asked for.
        "an audit beside a protected file": ("maintain_memory", "name_unresolved", lookup(
            service, "maintenance.audit", categories=["prediction_window"])),
        "an audit of everything": ("maintain_memory", "args_unported", lookup(service, "maintenance.audit")),
        "the jobs of the maintenance": ("maintain_memory", "args_unported", lookup(service, "maintenance.job")),
        "a page for a plan": ("maintain_memory", "served", lookup(service, "curation.work_item", paths=[service.page["path"]])),
        "two pages for a plan": ("maintain_memory", "served", lookup(
            service, "curation.work_item", paths=[service.page["path"], service.linked["path"]])),
        "no page for a plan": ("maintain_memory", "args_unported", lookup(service, "curation.work_item")),
        "a run": ("maintain_memory", "served", lookup(service, "curation.status", run_id=service.run_id)),
        "a plan": ("maintain_memory", "served", lookup(service, "curation.preview", run_id=service.run_id)),
        "no such run": ("maintain_memory", "name_unresolved", lookup(service, "curation.status", run_id="cur-20260101-000000000000")),
        "no such plan": ("maintain_memory", "name_unresolved", lookup(service, "curation.preview", run_id="cur-20260101-000000000000")),
        "an upkeep list without a worker": ("review_memory", "index_missing", lambda: service.post_mcp(
            "list_review_items", {"queue": "upkeep"}, service.owner)),
        "a note to prepare": ("compile_source", "served", lookup(service, "sources.compile", sources=[service.source])),
        "a stranger": ("browse_memory", "not_owner", lookup(service, "files.folders", path=notes, stranger=True)),
    }


def answers(service) -> bool:
    """Whether the worker, which has just started, has read what the connections need."""
    return service.linked["path"] in lookup(service, "connections.inbound_links", target="Retry policy")().text


def but_the_revision(reply: tuple) -> list[str]:
    """What ``answered`` gives, without the store's revision that a map was drawn at, which each change of access moves."""
    return [re.sub(r'\\*"snapshot\\*":\s*\{[^{}]*\}', "", str(part)) for part in reply]


def ways(service) -> dict:
    return {name: (way, call) for name, (_, way, call) in lookups(service).items()}


def replies(service) -> dict:
    return {name: answered(call) for name, (_, call) in ways(service).items()}


def test_a_shadowed_lookup_gets_the_workers_reply_and_is_compared(service):
    """Catches a lookup that changes for its caller because it is compared, a folder name or a count for which the shadow
    calls two equal replies different, and a status that says a lookup was compared when the engine never saw it."""
    service.running()
    service.until(lambda: answers(service), 120)
    receipts = pages.receipt_count(service)
    alone = replies(service)
    left = pages.receipt_count(service) - receipts
    service.running(**SHADOW)
    service.until(lambda: answers(service), 120)
    receipts = pages.receipt_count(service)
    assert replies(service) == alone
    assert pages.receipt_count(service) - receipts == left, "a copy leaves no receipt"
    for name, (command, way, call) in lookups(service).items():
        if way == "served":
            found = compared(service, command, call, "same", "differs")
            assert found["differs"]["count"] == 0, (name, found)
        elif way != "not_owner":
            handed_back(service, way, call, command)
    # The whole vault, which a start of the service changes.
    found = compared(service, "browse_memory", lookup(service, "files.overview", path=""), "same", "differs")
    assert found["differs"]["count"] == 0, found

    def stranger_counted() -> bool:
        """A busy door can miss a copy, so the stranger asks again."""
        ways(service)["a stranger"][1]()
        time.sleep(1.2)  # the manager asks the door for its counts once a second
        return service.shadow("browse_memory")["not_an_owners_read"].get("not_owner", 0) >= 1

    service.until(stranger_counted, 120)
    found = {command: service.shadow(command) for command in read_door.LOOKUPS}
    print("== status", json.dumps(found))
    assert [one["only_the_door_kept_back"] for one in found.values()] == [0] * len(found), found
    assert service.door()["ingress"]["served"] == 0


def keys(part) -> Iterator[str]:
    """Each field of a reply. A dataset's rows, and the values that are made of them, have the owner's own columns, the
    tags of a page have the owner's own keys, and what is told of each page can stand under the page's path."""
    if isinstance(part, dict):
        for key, value in part.items():
            yield from () if "/" in key else (key,)
            yield from () if key in ("rows", "aggregate", "tags", "summary") else keys(value)
    elif isinstance(part, list):
        for value in part:
            yield from keys(value)


def test_the_status_can_name_every_field_of_a_lookup(service):
    """Catches a judge that shows a difference in a lookup as an unknown field, so that nobody can say which it is."""
    service.running(**SHADOW)
    replies = {name: said(call()) for name, (way, call) in ways(service).items() if way == "served"}
    unnamed = {name: sorted({key for key in keys(reply) if reply_judge.name(key) == "*"}) for name, reply in replies.items()}
    assert replies and not (found := {name: some for name, some in unnamed.items() if some}), json.dumps(found)


def compared_all(service) -> None:
    """Wait until the copies of the calls before are compared: a fault that is planted now would count as theirs."""
    counts: list = []

    def rests() -> bool:
        # A command that nobody called yet stands not there.
        found = service.door()["door"]["shadow"].values()
        counts.append([(one["answered"], one["compared"], one["this_release"]) for one in found])
        time.sleep(2)  # the manager asks the door for its counts once a second
        return len(counts) > 2 and counts[-1] == counts[-2] == counts[-3]

    service.until(rests, 120)


def test_a_lookup_that_the_engine_gives_wrongly_twice_is_a_difference_with_a_name(service):
    """Catches a wrong count that passes for a file which came between two reads, and a folder that the engine alone names
    and that nobody hears of, since no record can stand for either."""
    service.running(**SHADOW)
    compared_all(service)
    notes = folder_of(service.page["path"])
    for fault, operation, classes in (
        ({"totals": {"files": 41}}, "files.overview", {"$.reply.totals.files:value"}),
        ({"entries": [{"name": "Hidden", "type": "directory", "path": f"{notes}/Hidden"}]}, "files.folders", {"governance"}),
    ):
        service.fault(fault)
        try:
            found = compared(service, "browse_memory", lookup(service, operation, path=notes), "differs")
        finally:
            service.fault(None)
        assert classes <= found["classes"]["differs"].keys(), found
        assert not [name for name in found["classes"]["differs"] if "*" in name], found
        assert found["blocks_a_switch"], found


def receipts_of(service, call, expected: str) -> int:
    """How many receipts one call leaves that goes the ``expected`` way. A call that a busy machine sent another way, as
    ``in_time`` allows, leaves the worker's own, so it does not count.

    The worker answers a sample of the served reads once more after the reply has left, twice when the replies differ,
    and each answer leaves its own receipt, during this lookup or a later one. The pause between two samples of a command
    is much longer than three calls, so those of three calls are fewer than three."""
    left = []
    for _attempt in range(60):
        before = pages.receipt_count(service)
        way = service.through(call)[1]
        if way == expected:
            left.append(pages.receipt_count(service) - before)
            if len(left) == 3:
                return sum(left) // 3
            continue
        pages.wake(service)
        time.sleep(0.2)
    raise AssertionError(f"it went {way!r} and not {expected!r}")


def test_a_lookup_through_the_door_is_the_workers_reply(service):
    """Catches a name, an order, a count or a word of the outcome that only one of the two processes gives."""
    service.running()
    service.until(lambda: answers(service), 120)
    left = {}
    for name, (_, call) in ways(service).items():
        receipts = pages.receipt_count(service)
        call()
        left[name] = pages.receipt_count(service) - receipts
    told = same_from_both(service, ways(service), ON, ready=lambda: answers(service))
    assert service.dated in told["an item of a review"][2]
    assert "Heron gauge" in told["a dataset"][2] and "Grebe gauge" not in told["rows of a dataset"][2]
    assert "Plover marker" in told["a dataset under raw protection"][2]
    assert service.linked["path"] in told["what links a page"][2] and MAKER in told["an entity"][2]
    assert service.source in told["an address"][2] and service.source.removesuffix(".md") in told["a note to prepare"][2]
    assert service.linked["path"] in told["tags"][2] and service.linked["path"] not in told["no such tag"][2]
    assert service.linked["path"] in told["links for a draft"][2]
    assert service.dated in told["what an item rests on"][2] and "Weir policy" in told["an audit beside a protected file"][2]
    assert service.linked["path"] in told["two pages for a plan"][2] and service.linked["path"] not in told["a page for a plan"][2]
    assert service.run_id in told["a run"][2] and service.to_come in told["a plan"][2]
    for name in ("the graph of a page", "the context of a page", "the map"):
        assert service.linked["path"] in told[name][2], name
    assert service.page["path"] in told["relations for a draft"][2] and "Worn" in told["the trash"][2]
    assert service.page["path"] in told["files"][2] and "part_of" in told["a registry"][2]
    service.running(**ON)
    kept = {name: receipts_of(service, call, way) for name, (way, call) in ways(service).items()}
    assert kept == left, "the door leaves the receipts that the worker leaves"
    # The test before puts in differences on purpose, and the counts of a release outlive a start.
    wrong = {command: service.shadow(command)["this_release"]["differs"]["count"] for command in read_door.LOOKUPS}
    for name in ("a folder of files", "a dataset", "what links a page", "an address", "links for a draft", "tags",
                 "a note to prepare", "the context of a page", "files", "a registry", "the map", "an item of a review",
                 "what an item rests on", "two pages for a plan", "a run", "a plan"):
        command, _, call = lookups(service)[name]
        found = compared(service, command, call, "same", "differs")["this_release"]
        assert found["sampled"] >= 1 and found["differs"]["count"] == wrong[command], (
            "a served lookup and the worker's own", name, found)


def test_what_the_owner_closes_leaves_every_lookup_at_once(service):
    """Catches a file name, a row, a link or a Source that the door sends on from an index that knows no access rule."""
    service.running(**ON)
    shown = {
        "a folder": service.page["path"].rpartition("/")[2],
        "an overview": service.page["path"].rpartition("/")[2],
        "a dataset": "Heron gauge",
        "what links a page": service.linked["path"],
        "an address": service.source,
        "links for a draft": service.linked["path"],
        "tags": service.linked["path"],
        "a note to prepare": "Read the gauge at the lower edge",
        "the context of a page": service.linked["path"],
        "files": service.page["path"],
        "the map": service.linked["path"],
        "an item of a review": service.dated,
        "what an item rests on": service.dated,
        "two pages for a plan": service.linked["path"],
        "a plan": service.linked["path"],
    }
    # What the rows of links decide. Of the links to a page and of an address, the last two tests ask what the worker says.
    # The worker finds an item in its file of due entries, and its own reply still names the page once it is closed.
    # So does its reply about a plan, and the one about the pages for a plan, which the caller names.
    linked = ("what links a page", "the context of a page", "the map")
    own = ("what links a page", "an address", "an item of a review", "two pages for a plan", "a plan")
    before = {}
    for name, word in shown.items():
        found, way = pages.in_time(service, ways(service)[name][1])
        assert way == "served" and word in found.text, name
        before[name] = but_the_revision(answered(ways(service)[name][1]))
    closed = sorted({folder_of(path).removeprefix("Knowledge Base/")
                     for path in (service.page["path"], service.linked["path"], service.table, service.source)})
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    rules.write_text(f"excluded: {json.dumps(closed)}\n", encoding="utf-8")
    try:
        named = []
        for name, word in shown.items():
            found, way = pages.in_time(service, ways(service)[name][1])
            assert way != "served", name
            if name in (*linked, *own):
                assert way == "governance", name
            elif word in found.text:
                named.append(name)
        # Python's own rows of links follow a change of access only later.
        service.until(lambda: not any(
            shown[name] in ways(service)[name][1]().text for name in linked if name not in own), 120)
    finally:
        rules.unlink()

    def changed(name: str) -> str:
        """The way of a lookup that the door does not serve, or where its reply leaves the one from before."""
        call = ways(service)[name][1]
        if (way := pages.in_time(service, call)[1]) != "served":
            return f"went {way}"
        for now, then in zip(but_the_revision(answered(call)), before[name], strict=True):
            if now != then:
                at = max(0, len(os.path.commonprefix([now, then])) - 100)
                return f"now {now[at:at + 400]!r}, before {then[at:at + 400]!r}"
        return ""

    # The rows of the index follow a change of access a moment later.
    late, deadline = dict.fromkeys(shown, ""), time.monotonic() + 120
    while (late := {name: how for name in late if (how := changed(name))}) and time.monotonic() < deadline:
        time.sleep(1)
    if late:
        pytest.fail(json.dumps(late, indent=1))
    assert not named, named  # last, so that one of them hides nothing else of this test


def test_an_audit_through_the_door_is_the_workers_reply_until_the_owner_closes_its_page(tmp_path, built_engine):  # noqa: F811
    """Catches an audit of the public tool that never gets a reply of the engine, and one that names a closed page. Its
    service has no protected file, beside which the engine makes no audit."""
    with store_mode_service(tmp_path, built_engine) as service:
        service.running()
        service.owner = service.token()
        dated = pages.created(service, "Weir policy", "Read it at noon\n\n## Prediction\n\n- id: rim\n- check_by: 2026-01-09\n\nThe weir holds.")
        calls = {name: ("served", lookup(service, "maintenance.audit", categories=["prediction_window"], **more))
                 for name, more in {"an audit": {}, "a full audit": {"detail": "full"}}.items()}
        told = same_from_both(service, calls, ON)
        assert all(dated["path"] in reply[2] for reply in told.values())
        service.running(**SHADOW)
        found = compared(service, "maintain_memory", calls["an audit"][1], "same", "differs")
        assert found["differs"]["count"] == 0, found
        service.running(**ON)
        audited = calls["an audit"][1]
        assert pages.in_time(service, audited)[1] == "served"
        with closed(service, dated["path"]):
            reply, way = pages.in_time(service, audited)
            assert way != "served" and dated["path"] not in reply.text, way
            limited = lookup(service, "maintenance.audit", stranger=True, categories=["prediction_window"])
            reply, way = pages.in_time(service, limited)
            assert way != "served" and dated["path"] not in reply.text, way


@contextmanager
def closed(service, *paths: str) -> Iterator[None]:
    """The folders of these pages are excluded while this lasts."""
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    folders = sorted({folder_of(path).removeprefix("Knowledge Base/") for path in paths})
    rules.write_text(f"excluded: {json.dumps(folders)}\n", encoding="utf-8")
    try:
        yield
    finally:
        rules.unlink()


def test_a_page_in_a_closed_folder_is_no_link_to_another(service):
    """Catches a reply about the links to a page that names, for the owner too, a page of an excluded folder."""
    service.running(**ON)
    call = lookup(service, "connections.inbound_links", target="Retry policy")
    service.until(lambda: answers(service) and pages.in_time(service, call)[1] == "served", 120)
    with closed(service, service.linked["path"]):
        found, way = pages.in_time(service, call)
        assert way == "governance"
        assert service.linked["path"] not in found.text


def test_a_source_in_a_closed_folder_is_told_of_as_if_it_was_never_saved(service):
    """Catches a reply about a web address that differs, for the owner too, from the one for an address nobody saved."""
    service.running(**ON)

    def told(url: str, expected: str) -> dict:
        found, way = pages.in_time(service, lookup(service, "sources.by_url", url=url))
        assert way == expected, (url, way)
        reply = said(found)
        assert reply["url"] == url, reply
        return {name: reply[name] for name in ("state", "count", "sources")} | {
            "user_summary": reply["user_summary"].replace(url, "the address")}

    # The tests before have opened the folder again, and the rows of the index follow a moment later.
    address = lookup(service, "sources.by_url", url=URL)
    service.until(lambda: [one["path"] for one in said(address())["sources"]] == [service.source], 120)
    never = "https://tools.example/saws"
    assert told(URL, "served")["sources"][0]["path"] == service.source
    absent = told(never, "served")
    with closed(service, service.source):
        assert told(never, "governance") == absent
        assert told(URL, "governance") == absent


@pytest.mark.parametrize("stranger", [False, True], ids=["owner", "limited-reader"])
def test_due_review_and_plan_follow_python_when_a_folder_closes(service, stranger):
    """A stored review item and a saved plan cannot reveal a page after its folder closes."""
    calls = {
        "review item": ("review.item", {"ref": service.item}),
        "review context": ("review.item_context", {"ref": service.item}),
        "plan preview": ("curation.preview", {"run_id": service.run_id}),
        "plan input": ("curation.work_item", {"paths": [service.linked["path"]]}),
    }
    service.running(**ON)
    for (operation, arguments), path in zip(calls.values(), (
            service.dated, service.dated, service.linked["path"], service.linked["path"]), strict=True):
        response, way = pages.in_time(service, lookup(service, operation, **arguments))
        assert way == "served" and path in response.text, operation

    calls = {name: lookup(service, operation, stranger=stranger, **arguments)
             for name, (operation, arguments) in calls.items()}
    with closed(service, service.dated, service.linked["path"]):
        replies = {}
        for name, call in calls.items():
            response, way = service.through(call) if stranger else pages.in_time(service, call)
            assert way in {"not_owner", "governance"}, (name, way)
            assert all(path not in response.text for path in (service.dated, service.linked["path"], service.to_come)), name
            replies[name] = result_of(response)
        service.running()
        assert {name: result_of(call()) for name, call in calls.items()} == replies


#: One round of the proposer over the vault, and the number of its open proposals. The service's own proposer needs the file
#: watcher's map of a vault of files, which a vault with a store has none of, so the test gives a proposer that map.
PROPOSE = """
import json, os
from contextlib import closing
from pathlib import Path
from evermatter import dreamer, dreamer_store, freshness
from evermatter.governance.principal import library_scope
vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
with library_scope():
    freshness.seed(vault, "vault", [(str(path), freshness.stat_signature(path)) for path in sorted(vault.rglob("*.md"))
                                    if not any(part.startswith(".") for part in path.relative_to(vault).parts)])
    for _ in range(60):  # a round can queue pages for the next one
        if not dreamer.run_once(vault).processed:
            break
with closing(dreamer_store.DreamerStore(vault).connect()) as conn:
    print(json.dumps(conn.execute("SELECT count(*) FROM candidates WHERE state = 'open'").fetchone()[0]))
"""


def proposer(service) -> dict:
    """What the proposer says of itself, and how many rows it has of each kind."""
    file = service.state() / dreamer_store.SIDECAR_NAME
    if not file.exists():
        return {}
    with closing(sqlite3.connect(f"file:{file}?mode=ro", uri=True, timeout=5)) as conn:
        rows = {table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("seen", "pending", "candidates")}
        return rows | dict(conn.execute("SELECT key, value FROM meta").fetchall())


def test_what_the_worker_proposes_through_the_door_is_the_workers_reply(service):
    """Catches an upkeep list that the real door never gets served: a file that it does not grant, a page without a record,
    or a call that it spells for another set of tools than the caller has."""
    service.running(**SHADOW)
    for title, words in (("Water gauge", "Read it at the lower edge."), ("Morning round", "Clean the [[Water gauges]] first."),
                         ("Evening round", "Cover the [[Water gauges]] last.")):
        pages.created(service, title, words)
    try:
        service.until(lambda: service.run(PROPOSE), 300)
    except AssertionError as error:
        raise AssertionError(f"no proposal came: {proposer(service)}") from error

    def call():
        return service.post_mcp("list_review_items", {"queue": "upkeep"}, service.owner)

    listed = said(call())
    assert listed["status"] == "available" and "upkeep_alias" in {item["family"] for item in listed["items"]}, listed
    assert [key for key in keys({**listed, "families": 0, "evidence_complete": 0, "integrity": 0}) if reply_judge.name(key) == "*"] == []
    found = compared(service, "review_memory", call, "same", "differs")
    assert found["differs"]["count"] == 0, found
    service.running(**ON)
    reply, way = pages.in_time(service, call)
    assert way == "served" and said(reply)["items"] == listed["items"]
    # The settings count the worker's own file too, and an item of that file is an item of the review.
    settings = {f"the settings{' of a week' * bool(more)}": ("served", lookup(service, "review.dispositions", **more))
                for more in ({}, {"window_days": 7})}
    item = {"an item of the worker": ("served", lookup(service, "review.item", ref=listed["items"][0]["ref"]))}
    told = same_from_both(service, {**settings, **item}, ON)
    assert "registered_families" in told["the settings"][2] and listed["items"][0]["ref"] in told["an item of the worker"][2]
    service.running(**SHADOW)
    for name, (_, asked) in {**settings, **item}.items():
        found = compared(service, "review_memory", asked, "same", "differs")
        assert found["differs"]["count"] == 0, (name, found)
        assert [key for key in keys(said(asked())) if reply_judge.name(key) == "*"] == [], name


def test_the_public_tools_ask_for_no_audit_and_no_note_as_a_review(service):
    """Catches the day on which a public tool brings these two modes, which the tests of the flow alone cover until then."""
    service.running(**ON)
    for operation in ("review.audit", "review.compilation"):
        found, way = pages.in_time(service, lookup(service, operation))
        assert way != "served" and "INVALID_OPERATION" in found.text, (operation, way)


# --- An audit, a note to prepare as a review, and an item, which no public tool of the service asks by these names ------


class Flow:
    """The door's own flow over one vault with the real engine, and the worker's reply to the same call."""

    def __init__(self, vault, monkeypatch, command: str) -> None:
        self.root = vault.root
        monkeypatch.setenv(f"EVERMATTER_READ_DOOR_{command.upper()}", "on")
        monkeypatch.setattr(read_door_serve, "RECEIPT_SECONDS", 60)
        self.command = next(one for one in commands.product_commands_for("mcp") if one.name == command)
        self.asked: list[dict] = []
        self.meanwhile = lambda: None

        def request(operation, args, **frame):
            self.asked.append({"operation": operation, "args": args, **frame})
            reply = vault.engine.request(operation, args, **frame)
            self.meanwhile()
            return reply

        monkeypatch.setattr(read_engine_client, "client", lambda: SimpleNamespace(
            hard_bound_ms=vault.engine.hard_bound_ms, request=request))
        self.link = lambda lease: monkeypatch.setattr(DOOR, "link", SimpleNamespace(lease=lease))

    @contextmanager
    def caller(self, arguments: dict, budget: bool) -> Iterator[None]:
        """The owner's call of the surface: with a budget, as each call of the public tools has, or without one."""
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            if budget:
                with command_surface.mcp_request_context("a1", tool=self.command.name, arguments=arguments):
                    yield
            else:
                yield

    def door(self, arguments: dict, *, budget: bool = True) -> tuple[str, str]:
        state = read_gate.read_state(Path(read_gate.frame_paths(self.root, runtime_state.worker_directory())["state"]))
        self.link(read_gate.Lease(2, read_gate.boot_clock() + 60, state.fencing_token))
        attempt = read_door.Attempt(started=time.monotonic() + 60, shadow=False, sampled=False, repeat=False)
        token = read_door.ATTEMPT.set(attempt)
        try:
            with self.caller(arguments, budget):
                return "served", json.dumps(read_door_serve.dispatch(self.command, self.root, **self.every(arguments)), ensure_ascii=False)
        except read_door_serve.Pass as passed:
            return passed.reason, ""
        finally:
            read_door.ATTEMPT.reset(token)

    def worker(self, arguments: dict, *, budget: bool = True) -> str:
        with self.caller(arguments, budget):
            return json.dumps(writer_lease.invoke_command(self.command, self.root, **self.every(arguments)), ensure_ascii=False)

    def every(self, arguments: dict) -> dict:
        return {**read_door_serve._defaults(self.command.name), **arguments}

    def both(self, arguments: dict, expected: str = "served", *, budget: bool = True) -> dict | None:
        """The reply that the door serves and the worker gives too, or None where the call goes the ``expected`` way."""
        for attempt in range(5):
            way, reply = self.door(arguments, budget=budget)
            # Work of the service between two calls can change the vault, or close the gate for a moment.
            if way == expected and (way != "served" or reply == self.worker(arguments, budget=budget)):
                return json.loads(reply) if reply else None
            time.sleep(0.3 * (attempt + 1))
        assert way == expected, (arguments, way)
        assert json.dumps(json.loads(reply), indent=1) == json.dumps(json.loads(self.worker(arguments, budget=budget)), indent=1)
        raise AssertionError(arguments)


GAUGES = {
    "Sources/Notes/Gauge manual.md": page("Gauge manual", "Read the gauge at the lower edge.\n", type="source", source_type="article",
                                          captured="2026-01-02"),
    "Notes/Gauge trial.md": page("Gauge trial", "One gauge at the weir.\n", type="experiment", started="2026-01-02", duration="9 days"),
    "Notes/Weir.md": page("Weir", "The [[Notes/No such page]] is far.\n\n## Prediction\n\n- id: rim\n- check_by: 2026-01-09\n\n"
                          "The weir holds until then.\n", status="active", created="2026-01-01"),
}


def audit_of(*categories, **more) -> dict:
    return {"mode": "audit", "categories": list(categories), **more}


def flowing(side, monkeypatch, scenario, command: str = "review_memory") -> None:  # noqa: F811
    """Run ``scenario`` with the flow of this command over a vault that holds ``GAUGES``."""
    async def run() -> None:
        async with serving() as client:
            await side.opened(client)
            await side.write(GAUGES)
            await asyncio.to_thread(due_state.reconcile, side.root)
            for _ in range(200):
                if read_engine_review_item_state._stored(side.root)["written"]:
                    break
                await asyncio.sleep(0.1)
            await asyncio.to_thread(scenario, Flow(side, monkeypatch, command))

    asyncio.run(run())


def test_an_audit_through_the_doors_flow_is_the_workers_reply(side, monkeypatch):  # noqa: F811
    """Catches a report that lacks the coverage which the worker adds under a budget, a check without its files, one of
    them in a folder beside the store, a page that no form knows, and a call that waits for the engine although it cannot
    answer it."""
    kept, lost = (side.path(f"Sources/Notes/Gauge {name}") for name in ("manual.md", "drawing.pdf"))

    def scenario(flow: Flow) -> None:
        # Only now, so that the service made no table of the originals when it started.
        monkeypatch.delenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", raising=False)
        flow.both(audit_of("original_fixity"), "index_missing")
        with closing(original_fixity._connect(side.root)) as originals, originals:
            original_fixity._set_meta(originals, pass_at=time.time(), walk_at=time.time())
            originals.execute("INSERT INTO originals(path, sha256, kind, binding, state) VALUES (?, ?, 'file', ?, 'missing')",
                              (lost, "a" * 64, kept))
        assert [one["path"] for one in flow.both(audit_of("original_fixity"))["findings"]] == [kept]
        dated = flow.both(audit_of("unfinished_experiments"))
        assert [Path(one["path"]).name for one in dated["findings"]] == ["Gauge trial.md"]
        assert dated["metadata"]["coverage"]["requested_categories"] == ["unfinished_experiments"], "the budget of the call"
        assert flow.asked[-1]["state"]["audit"]["common"]["budgeted"] is True
        assert "metadata" not in flow.both(audit_of("unfinished_experiments"), budget=False), "control"
        two = flow.both(audit_of("prediction_window", "forward_reference"))
        assert {one["category"] for one in two["findings"]} == {"prediction_window", "forward_reference"}
        assert flow.both(audit_of("prediction_window", "forward_reference", detail="full"))["detail"] == "full"
        assert flow.both(audit_of("prediction_window", "prediction_window", legacy_sample_limit=1))["findings"]
        assert flow.both(audit_of("index_drift", "relation_registry"))["findings"] is not None
        assert "search" in flow.asked[-1]["state"]
        one, other = audit.DUPLICATE_CATEGORIES
        flow.both(audit_of(one))
        asked = len(flow.asked)
        for call in (audit_of(one, other), audit_of("a check to come"), audit_of(), {"mode": "audit"},
                     audit_of("prediction_window", detail="some"), audit_of("prediction_window", state="all")):
            flow.both(call, "args_unported")
        assert len(flow.asked) == asked, "each of them is known before the engine works"

    flowing(side, monkeypatch, scenario)


def test_a_note_to_prepare_and_an_item_through_the_doors_flow_are_the_workers_reply(side, monkeypatch):  # noqa: F811
    """Catches a note that differs from the one of ``compile_source``, and an item whose page no record names."""
    def scenario(flow: Flow) -> None:
        source = side.path("Sources/Notes/Gauge manual.md")
        note = flow.both({"mode": "compilation", "sources": [source]})
        assert note["suggested_sources"] == [source.removesuffix(".md")]
        assert flow.both({"mode": "compilation", "sources": [source], "suggested_title": "Weirs"})["suggested_title"] == "Weirs"
        asked = len(flow.asked)
        flow.both({"mode": "compilation"}, "args_unported")
        assert len(flow.asked) == asked
        entries = due_state.load(side.root)["categories"]["prediction_window"]
        refs = [entry["ref"] for bucket in entries.values() for entry in due_state._unbucket(bucket)]
        assert refs and flow.both({"mode": "item", "ref": refs[0]})["path"] == side.path("Notes/Weir.md")

    flowing(side, monkeypatch, scenario)


def item_of(side) -> dict:  # noqa: F811
    """The one dated claim of ``GAUGES`` that waits for a review."""
    entries = due_state.load(side.root)["categories"]["prediction_window"]
    (ref,) = [entry["ref"] for bucket in entries.values() for entry in due_state._unbucket(bucket)]
    return {"ref": ref}


def plan_of(side) -> dict:  # noqa: F811
    """A plan that gives a page a new name, which its service has sealed and nobody has carried out."""
    steps = [{"step_id": "name", "kind": "move", "args": {
        "old_path": side.path("Notes/Weir.md"), "new_path": side.path("Notes/Old weir.md")}}]
    return store_media.on_store_thread(
        side.root, lambda: curation.propose(side.root, {"version": 1, "title": "The weir", "steps": steps}))


def read_of(action: str, **more) -> dict:
    return {"mode": "curation", "curation_action": action, **more}


def test_an_audit_of_the_maintenance_through_the_doors_flow_is_the_workers_reply(side, monkeypatch):  # noqa: F811
    """Catches an audit that is another one without its mode, and a call that writes and gets as far as the engine."""
    def scenario(flow: Flow) -> None:
        call = {"categories": ["unfinished_experiments", "prediction_window"]}
        bare = flow.both(call)
        assert {one["category"] for one in bare["findings"]} == set(call["categories"])
        assert "metadata" in bare and flow.both({"mode": "audit", **call}) == bare
        assert flow.asked[-1]["operation"] == "audit" and flow.asked[-1]["args"] == call
        assert flow.both({**call, "detail": "full", "legacy_sample_limit": 1})["detail"] == "full"
        assert "metadata" not in flow.both(call, budget=False), "control"
        asked = len(flow.asked)
        run = plan_of(side)
        for write in ({"mode": "reconcile"}, {"mode": "fix", "dry_run": False}, {"mode": "held-resolve"}, read_of("propose", plan={}),
                      read_of("apply", run_id=run["run_id"], plan_id=run["plan_id"], why="It is time."), read_of("resume", run_id="a1")):
            assert flow.door(write) == ("not_a_read", ""), write
        for plan in ({"mode": "fix"}, {"mode": "tag-variants"}, {"mode": "reconcile", "dry_run": True}, {}):
            assert flow.door(plan) == ("args_unported", ""), plan
        assert len(flow.asked) == asked, "each of them is known before the engine works"

    flowing(side, monkeypatch, scenario, "maintain_memory")


def test_a_curation_through_the_doors_flow_is_the_workers_reply(side, monkeypatch):  # noqa: F811
    """Catches a preview without the question that the command adds to it, and a run that the door still tells of as it was
    before it went on."""
    def scenario(flow: Flow) -> None:
        weir, old = side.path("Notes/Weir.md"), side.path("Notes/Old weir.md")
        assert flow.both(read_of("work-item", paths=[weir]))["pages"][0]["path"] == weir
        run = plan_of(side)
        named = {"run_id": run["run_id"]}
        fresh = flow.both(read_of("preview", **named))
        assert (fresh["binding_health"], fresh["plan_fingerprint"]) == ("current", run["plan_fingerprint"])
        assert fresh["binding_manifest"][0]["prepared"]["destination"] == old
        assert flow.both(read_of("status", **named))["phase"] == "proposed"
        kept = read_engine_curation_state.curation_frame_state

        def goes_on(root) -> dict:
            """The run goes on after the door made what it tells the engine, and before the engine reads."""
            state = kept(root)
            if curation.status(side.root, **named)["phase"] == "proposed":
                store_media.on_store_thread(side.root, lambda: curation.apply(
                    side.root, run_id=run["run_id"], plan_id=run["plan_id"], expected_plan_fingerprint=run["plan_fingerprint"],
                    why="It is time."))
            return state

        monkeypatch.setattr(read_engine_curation_state, "curation_frame_state", goes_on)
        way, reply = flow.door(read_of("status", **named))
        assert curation.status(side.root, **named)["phase"] == "completed", "control"
        assert way == "served" and json.loads(reply)["phase"] == "completed", (way, reply)
        done = flow.both(read_of("status", **named))
        assert done["phase"] == "completed" and done["receipts"][0]["effect"]["path"] == old
        assert flow.both(read_of("preview", **named))["binding_health"] == "stale"

    flowing(side, monkeypatch, scenario, "maintain_memory")


def test_the_context_of_an_item_through_the_doors_flow_is_the_workers_reply(side, monkeypatch):  # noqa: F811
    """Catches a context whose Source, whose links or whose page no record names, and one for another version of its item."""
    def scenario(flow: Flow) -> None:
        call = item_of(side)
        whole = flow.both(call)
        assert whole["target"]["path"] == side.path("Notes/Weir.md") and whole["graph"]["available"]
        assert flow.both({**call, "expected_fingerprint": whole["item"]["fingerprint"]}) == whole
        assert len(flow.both({**call, "max_body_chars": 1})["target"]["body"]) == 1
        asked = len(flow.asked)
        for passed in ({"ref": "Weir"}, {**call, "continuation": "a"}, {**call, "max_history": -1}):
            flow.both(passed, "args_unported")
        assert len(flow.asked) == asked

    flowing(side, monkeypatch, scenario, "review_item_context")


@pytest.mark.parametrize("rule", ["access", "governance"])
@pytest.mark.parametrize(("command", "call"), [
    ("review_memory", lambda _side: audit_of("unfinished_experiments")),
    ("review_memory", lambda _side: {"mode": "compilation", "sources": ["Gauge manual"]}),
    ("review_item_context", item_of),
    ("maintain_memory", lambda _side: {"categories": ["unfinished_experiments"]}),
    ("maintain_memory", lambda vault: read_of("work-item", paths=[vault.path("Notes/Weir.md")])),
    ("maintain_memory", lambda vault: read_of("status", run_id=plan_of(vault)["run_id"])),
    ("maintain_memory", lambda vault: read_of("preview", run_id=plan_of(vault)["run_id"])),
], ids=["an audit", "a note to prepare", "what an item rests on", "an audit of the maintenance", "a page for a plan", "a run", "a plan"])
def test_a_page_withheld_while_the_real_engine_reads_never_leaves(side, monkeypatch, command, call, rule):  # noqa: F811
    """Catches a reply that was read before the owner closed a folder or wrote a policy, and that leaves after it."""
    def scenario(flow: Flow) -> None:
        rules = kbdir.managed_root(side.root) / access.ACCESS_FILENAME if rule == "access" else (
            policy.governance_root(side.root) / "rules" / "notes.yaml")
        asked = call(side)
        flow.both(asked)

        def closes() -> None:
            rules.parent.mkdir(parents=True, exist_ok=True)
            rules.write_text('excluded: ["Notes", "Sources"]\n', encoding="utf-8")

        flow.meanwhile = closes
        way, reply = flow.door(asked)
        assert (way, reply) == ("governance_moved", "") or way == "withheld", way
        flow.meanwhile = lambda: None
        assert flow.door(asked)[0] != "served", "nor by the next call"
        rules.unlink()

    flowing(side, monkeypatch, scenario, command)
