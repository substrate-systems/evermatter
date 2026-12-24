"""The rare reads through the read door, in a real managed service: folders, datasets, connections, Sources by address,
reviews of tags, of a page's history and of the worker's proposals, and notes prepared from their Sources.

Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_lookups.py``.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing

import pytest
import test_read_door_service as pages
from read_door_service import result_of
from test_read_door_service import (
    answered,
    compared,
    handed_back,
    same_from_both,
    store_mode_service,
)
from test_read_page_parity import built_engine  # noqa: F401 - the fixture is used by name

from evermatter import access, dreamer_store, kbdir, read_door, reply_judge
from evermatter.vault_store.read import _REBUILDING_NOTICE

pytestmark = pytest.mark.timeout(1500, method="signal")

SETTINGS = [f"EVERMATTER_READ_DOOR_{command.upper()}" for command in read_door.LOOKUPS]
SHADOW, ON = dict.fromkeys(SETTINGS, "shadow"), dict.fromkeys(SETTINGS, "on")
MAKER = "Elm Street Toolmakers"
URL = "https://tools.example/gauges?page=2"


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine):  # noqa: F811
    """A service that holds two linked notes, one with a tag, an entity, a dataset, one under raw protection, and a Source
    with an address."""
    with store_mode_service(tmp_path_factory.mktemp("door-lookups"), built_engine) as found:
        found.running(**SHADOW)
        found.owner = found.token()
        found.mcp("manage_memory", {"operation": "connections.create_entity", "arguments": {
            "entity_type": "organization", "name": MAKER, "summary": "An invented workshop that makes gauges."}}, found.owner)
        found.page = pages.created(found, "Retry policy", "Keep retries bounded #reliability")
        found.linked = pages.created(found, "Backoff policy", "Cap the wait as in [[Retry policy]] #reliability\n\nAgreed. <!-- team:quay -->")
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
        "a dataset under raw protection": ("query_dataset", "served", lookup(service, "dataset.query", path=service.protected)),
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
            "connect_memory", "args_unported", lookup(service, "connections.graph_context", path=service.page["path"])),
        "an address": ("inspect_source_url", "served", lookup(service, "sources.by_url", url=URL)),
        "no such address": ("inspect_source_url", "served", lookup(service, "sources.by_url", url="https://tools.example/saws")),
        "tags": ("review_memory", "served", lookup(service, "review.provenance", key="team")),
        "the tags of a page": (
            "review_memory", "served", lookup(service, "review.provenance", path=service.linked["path"])),
        "no such tag": ("review_memory", "served", lookup(service, "review.provenance", key="harbor")),
        "a history": ("review_memory", "served", lookup(service, "review.evolution", path=service.page["path"])),
        "a history by its words": ("review_memory", "served", lookup(service, "review.evolution", query="retry policy")),
        "a list for review": ("review_memory", "args_unported", lambda: service.post_mcp(
            "list_review_items", {"queue": "stale"}, service.owner)),
        "an upkeep list without a worker": ("review_memory", "index_missing", lambda: service.post_mcp(
            "list_review_items", {"queue": "upkeep"}, service.owner)),
        "a note to prepare": ("compile_source", "served", lookup(service, "sources.compile", sources=[service.source])),
        "a stranger": ("browse_memory", "not_owner", lookup(service, "files.folders", path=notes, stranger=True)),
    }


def answers(service) -> bool:
    """Whether the worker, which has just started, has read what the connections need."""
    return service.linked["path"] in lookup(service, "connections.inbound_links", target="Retry policy")().text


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
    found = {command: service.shadow(command) for command in read_door.LOOKUPS}
    print("== status", json.dumps(found))
    assert [one["only_the_door_kept_back"] for one in found.values()] == [0] * len(found), found
    assert found["browse_memory"]["not_an_owners_read"]["not_owner"] >= 1, found
    assert service.door()["ingress"]["served"] == 0


def keys(part) -> Iterator[str]:
    """Each field of a reply. A dataset's rows, and the values that are made of them, have the owner's own columns, and the
    tags of a page have the owner's own keys."""
    if isinstance(part, dict):
        for key, value in part.items():
            yield key
            yield from () if key in ("rows", "aggregate", "tags", "summary") else keys(value)
    elif isinstance(part, list):
        for value in part:
            yield from keys(value)


def test_the_status_can_name_every_field_of_a_lookup(service):
    """Catches a judge that shows a difference in a lookup as an unknown field, so that nobody can say which it is."""
    service.running(**SHADOW)
    unnamed = {name: [key for key in keys(said(call())) if reply_judge.name(key) == "*"]
               for name, (way, call) in ways(service).items() if way == "served"}
    assert unnamed == dict.fromkeys(unnamed, []) and unnamed


def test_a_lookup_that_the_engine_gives_wrongly_twice_is_a_difference_with_a_name(service):
    """Catches a wrong count that passes for a file which came between two reads, and a folder that the engine alone names
    and that nobody hears of, since no record can stand for either."""
    service.running(**SHADOW)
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


def test_a_lookup_through_the_door_is_the_workers_reply(service):
    """Catches a name, an order, a count or a word of the outcome that only one of the two processes gives."""
    service.running()
    service.until(lambda: answers(service), 120)
    receipts = pages.receipt_count(service)
    replies(service)
    left = pages.receipt_count(service) - receipts
    told = same_from_both(service, ways(service), ON, ready=lambda: answers(service))
    assert "Heron gauge" in told["a dataset"][2] and "Grebe gauge" not in told["rows of a dataset"][2]
    assert "Plover marker" in told["a dataset under raw protection"][2]
    assert service.linked["path"] in told["what links a page"][2] and MAKER in told["an entity"][2]
    assert service.source in told["an address"][2] and service.source.removesuffix(".md") in told["a note to prepare"][2]
    assert service.linked["path"] in told["tags"][2] and service.linked["path"] not in told["no such tag"][2]
    assert service.linked["path"] in told["links for a draft"][2]
    service.running(**ON)
    receipts = pages.receipt_count(service)
    for name, (way, call) in ways(service).items():
        assert pages.in_time(service, call)[1] == way, name
    assert pages.receipt_count(service) - receipts == left, "the door leaves the receipts that the worker leaves"
    # The test before puts in differences on purpose, and the counts of a release outlive a start.
    wrong = {command: service.shadow(command)["this_release"]["differs"]["count"] for command in read_door.LOOKUPS}
    for name in ("a folder of files", "a dataset", "what links a page", "an address", "links for a draft", "tags",
                 "a note to prepare"):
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
    }
    before = {}
    for name, word in shown.items():
        found, way = pages.in_time(service, ways(service)[name][1])
        assert way == "served" and word in found.text, name
        before[name] = result_of(found)
    closed = sorted({folder_of(path).removeprefix("Knowledge Base/")
                     for path in (service.page["path"], service.linked["path"], service.table, service.source)})
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    rules.write_text(f"excluded: {json.dumps(closed)}\n", encoding="utf-8")
    try:
        for name, word in shown.items():
            found, way = pages.in_time(service, ways(service)[name][1])
            assert way != "served", name
            if name == "what links a page":
                # Python's own rows of links follow a change of access only later, and its reply says so until then.
                assert way == "governance" and (word not in found.text or _REBUILDING_NOTICE in found.text), found.text
            else:
                assert word not in found.text, name
    finally:
        rules.unlink()

    def left(name: str) -> bool:
        found, way = pages.in_time(service, ways(service)[name][1])
        return way != "served" or result_of(found) != before[name]

    # The rows of links follow a change of access a moment later, and Python answers until then.
    service.until(lambda: not left("what links a page"), 120)
    assert not [name for name in shown if left(name)]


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
