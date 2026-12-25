"""The rare reads through the read door, in a real managed service: folders, datasets, connections, Sources by address,
reviews of tags, of a page's history and of the worker's proposals, notes prepared from their Sources, the trash, vocabulary
registries, and the map.

Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_lookups.py``.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager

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

pytestmark = pytest.mark.timeout(1500, method="signal")

SETTINGS = [f"EVERMATTER_READ_DOOR_{command.upper()}" for command in read_door.LOOKUPS]
SHADOW, ON = dict.fromkeys(SETTINGS, "shadow"), dict.fromkeys(SETTINGS, "on")
MAKER = "Elm Street Toolmakers"
URL = "https://tools.example/gauges?page=2"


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
    assert "Heron gauge" in told["a dataset"][2] and "Grebe gauge" not in told["rows of a dataset"][2]
    assert "Plover marker" in told["a dataset under raw protection"][2]
    assert service.linked["path"] in told["what links a page"][2] and MAKER in told["an entity"][2]
    assert service.source in told["an address"][2] and service.source.removesuffix(".md") in told["a note to prepare"][2]
    assert service.linked["path"] in told["tags"][2] and service.linked["path"] not in told["no such tag"][2]
    assert service.linked["path"] in told["links for a draft"][2]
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
                 "a note to prepare", "the context of a page", "files", "a registry", "the map"):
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
    }
    # What the rows of links decide. Of the links to a page and of an address, the last two tests ask what the worker says.
    linked = ("what links a page", "the context of a page", "the map")
    own = ("what links a page", "an address")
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


class WorkersOwnReply(AssertionError):
    """The worker's reply is wrong. The door handed the call back, as it must."""


@contextmanager
def closed(service, path: str) -> Iterator[None]:
    """The folder of ``path`` is excluded while this lasts."""
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    rules.write_text(f"excluded: {json.dumps([folder_of(path).removeprefix('Knowledge Base/')])}\n", encoding="utf-8")
    try:
        yield
    finally:
        rules.unlink()


@pytest.mark.xfail(raises=WorkersOwnReply, strict=True, reason="Python's own reply still names the page")
def test_a_page_in_a_closed_folder_is_no_link_to_another(service):
    """Catches a reply about the links to a page that names, for the owner too, a page of an excluded folder."""
    service.running(**ON)
    call = lookup(service, "connections.inbound_links", target="Retry policy")
    service.until(lambda: answers(service) and pages.in_time(service, call)[1] == "served", 120)
    with closed(service, service.linked["path"]):
        found, way = pages.in_time(service, call)
        assert way == "governance"
        if service.linked["path"] in found.text:
            raise WorkersOwnReply(found.text)


@pytest.mark.xfail(raises=WorkersOwnReply, strict=True, reason="Python's own reply still names the Source")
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
        if (now := told(URL, "governance")) != absent:
            raise WorkersOwnReply(now)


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
