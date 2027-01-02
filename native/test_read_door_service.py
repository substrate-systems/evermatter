"""The read door in a real managed service: each test runs the shipped manager, ingress, worker, engine and door.

Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_service.py``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from pathlib import Path

import httpx
import pytest
import record_fixtures
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from mcp.types import Implementation
from read_door_service import READY_SECONDS, Service, make_release, result_of
from test_collection_store_migration import OPERATOR, stop_writer
from test_managed_collections_migration import OPERATOR_SECRET, loopback_coordinator
from test_read_engine import built_engine, store_files_open  # noqa: F401
from test_vault_store_default_migration import _lease_environment

from evermatter import (
    access,
    automatic_collection,
    commands,
    connected_sources,
    kbdir,
    read_door_supervisor,
    reply_volatile,
    source_refresh,
    source_schedule,
    write_intake_kept,
    write_intake_notice,
    writer_lease,
)
from evermatter.collection_store import capability, connection, custody
from evermatter.governance.principal import library_scope
from evermatter.init import init_vault
from evermatter.read_door import BODY_BYTES, SOCKET_NAME, STATUS_PATH
from evermatter.recall_canary import CANARY_CLIENT_NAME
from evermatter.vault_store import mode, rederive

# By signal: a test that is out of time still stops its service.
pytestmark = pytest.mark.timeout(1500, method="signal")

ON = {"EVERMATTER_READ_DOOR_READ_MEMORY": "on", "EVERMATTER_READ_DOOR_RECORD_MEMORY": "on"}
#: The same, with the records queries over REST.
OVER_REST = {**ON, "EVERMATTER_READ_DOOR_RECORD_MEMORY_REST": "on"}
SHADOW = dict.fromkeys(ON, "shadow")
#: What a process says that had no time to finish: a save notice without a count, or with a count and then no name, and
#: a search before its index is ready.
UNFINISHED_NOTICE = re.compile("|".join([
    *map(re.escape, (write_intake_notice.UNKNOWN_LINE, commands._SEARCH_NOTICE_WARMING, commands._SEARCH_NOTICE_RECENT)),
    r"see review\.\\*\""]))
#: The title of the collection that `query` makes.
LEDGER = "Publications ledger"
#: The collection of a connected source.
PLAYS = "00000000-0000-4000-8000-0000000000c1"
#: What the lease coordinator of these services wants, and another value. Both are made up.
LEASE_CREDENTIAL, WRONG_CREDENTIAL = "invented-credential-of-the-lease", "another-credential-of-the-lease"
SECRET = "sk-proj-" + "9dQm2XvKpLzR4wTnBcYeF8aHgJ1sVuNiO0rEyMdA"  # a made-up value of a scrubbed form


@contextmanager
def store_mode_service(root, engine, layout: str = "nested") -> Iterator[Service]:
    """A service over a new store-mode vault, not started. A new vault of a user has the root layout, and the suite's
    conftest makes every unnamed one nested."""
    with loopback_coordinator(root, LEASE_CREDENTIAL) as url, pytest.MonkeyPatch.context() as patch:
        settings = {**_lease_environment(root, url), "EVERMATTER_WRITER_LEASE_TOKEN": LEASE_CREDENTIAL,
                    "EVERMATTER_STATE_ROOT": str(root / "state"), OPERATOR: OPERATOR_SECRET}
        patch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
        for name, value in settings.items():
            patch.setenv(name, value)
        patch.setattr(capability, "RELEASED", capability.RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
        # Without the plan list of a new vault, for the reason that `test_read_page_parity.store_vault` gives.
        patch.setattr("evermatter.planning.write_first_collection", lambda _root: None)
        with library_scope():
            made = init_vault(root / "vault", vault_layout=layout)
            assert made["store_mode"] is True and mode.store_mode_active(root / "vault")
        stop_writer()
        writer_lease.reset_managers_for_tests()
        found = Service(root, make_release(root / "release", engine), settings)
        try:
            yield found
        finally:
            found.stop()
            shutil.rmtree(found.runtime_dir, ignore_errors=True)


#: When a records query was answered, which its REST reply states.
CLOCK = re.compile(r'generated_at[\\": ]+[0-9T:.-]+Z')


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine):  # noqa: F811
    with store_mode_service(tmp_path_factory.mktemp("door"), built_engine) as found:
        found.running(**ON)
        found.owner = found.token()
        found.page = created(found, "Retry policy", "Keep retries bounded #reliability")
        yield found


def created(service: Service, title: str, constraint: str) -> dict:
    """A new note as the worker reads it by its title, once it is saved."""
    service.mcp("create_note", {
        "title": title, "type": "insight", "unlinked_reason": "standalone",
        "content": f"# {title}\n\n## Observations\n\n- [operating constraint] {constraint}\n"}, service.owner)
    pages: list[dict] = []

    def settled() -> bool:
        """The save derives in a commit of its own a moment later, and that moves the page's ``mtime``."""
        pages.append(page_of(service, title))
        time.sleep(1)
        return "body" in pages[-1] and len(pages) > 1 and pages[-1] == pages[-2]

    service.until(settled, 120)
    return pages[-1]


def page_of(service: Service, page: str) -> dict:
    """One owner's page read over MCP, without the notice of failed saves, which a busy process can leave open. The
    first test compares that notice."""
    reply = service.mcp("read_page", {"page": page}, service.owner)
    return {name: value for name, value in reply.items() if name != "save_notice"}


def read(service: Service, page: str) -> tuple[dict, str]:
    """``page_of``, and which process answered it."""
    return service.through(lambda: page_of(service, page))


#: How a read ends that a busy machine left too little time. No way at all is among these: the worker asks nothing of a
#: door that was silent until it answers a probe.
BUSY = ("budget", "deadline", "receipt", "late", "slots", "door_silent", "")


def in_time(service: Service, call) -> tuple:
    """``service.through``, asked again for a while when a busy machine left the door or the engine too little time."""
    for _attempt in range(20):
        reply, way = service.through(call)
        if way == "resting":
            wake(service)
        elif way not in BUSY:
            break
        time.sleep(0.2)
    return reply, way


def followed(service: Service, rules: Path) -> None:
    """Wait until the store holds the access or schema file as it is on disk, or holds none, and its rows follow. The watcher takes an
    edit up a moment later, and then the worker derives each page again by itself. The engine answers no search and no
    recall during that pass (``registry_behind``). The caller saves nothing, so a pass that waits for a save fails here."""
    path = rules.relative_to(service.root / "vault").as_posix()

    def follows() -> bool:
        there = hashlib.sha256(rules.read_bytes()).hexdigest() if rules.exists() else None
        with closing(sqlite3.connect(f"file:{service.state() / connection.STORE_FILENAME}?mode=ro", uri=True)) as store:
            # The store keeps the schema folder's files as pages and the access file as a binary.
            held = store.execute("SELECT sha256 FROM store_binaries WHERE path = ?1 UNION ALL "
                                 "SELECT sha256 FROM store_pages WHERE path = ?1", (path,)).fetchone()
            revisions = rederive.recorded_revisions(store)
        reflected, changed = revisions[rederive.REGISTRY_REVISION], revisions[rederive.OVERLAY_REVISION]
        return (held and held[0]) == there and int(reflected) >= int(changed or 0)

    service.until(follows, 120)


def answered(call) -> tuple[int, list[str], str]:
    """What a caller gets of one reply, asked for again while a busy process had no time to count the failed saves, or
    to name them."""
    while UNFINISHED_NOTICE.search((response := call()).text):
        time.sleep(0.2)
    return response.status_code, sorted(response.headers), CLOCK.sub("", response.text)


def same_from_both(service: Service, calls: dict, on: dict = ON, *, ready=lambda: True) -> dict:
    """The replies to ``calls``, once each went the way it names and the worker alone gave the same reply. ``ready``
    says when the worker, which has just started then, has read what the replies need."""
    service.running(**on)
    # The reply of the read whose way is known. On a busy machine the worker can answer the next one of the same call.
    taken = {name: in_time(service, lambda call=call: answered(call)) for name, (_, call) in calls.items()}
    assert {name: way for name, (_, way) in taken.items()} == {name: way for name, (way, _) in calls.items()}
    through_the_door = {name: reply for name, (reply, _) in taken.items()}
    service.running()
    assert service.door() == {"state": "off", "reason": "switch", "summary": service.door()["summary"]}
    service.until(ready, 120)
    for name, (_, call) in calls.items():
        for by_the_worker, before in zip(answered(call), through_the_door[name], strict=True):
            if by_the_worker != before:
                at = max(0, len(os.path.commonprefix([str(by_the_worker), str(before)])) - 200)
                pytest.fail(f"{name}: the worker {str(by_the_worker)[at:at + 500]!r}, "
                            f"the door {str(before)[at:at + 500]!r}")
    return through_the_door


def test_a_page_read_through_the_door_is_the_workers_reply(service):
    """Catches a field, a redaction or a header that only one of the two processes adds, such as the notice of a
    failed save, and a caller who learns from the reply which of them answered."""
    service.running(**ON)
    refused = lambda: service.post_mcp(  # noqa: E731
        "add_plan_item", {"collection": "Planning/Roadmap", "item": "no object", "why": "x"}, service.owner)
    refused()

    def aged() -> bool:
        with closing(sqlite3.connect(service.state() / ".write-intake.sqlite")) as intake, intake:
            if intake.execute("UPDATE intake SET told_at = told_at - ? WHERE told_at IS NOT NULL",
                              (write_intake_kept.GRACE_SECONDS + 1,)).rowcount:
                return True
            kept = intake.execute("SELECT count(*) FROM intake").fetchone()[0]
        if not kept:  # a busy worker had no time to keep it
            refused()
        return False

    service.until(aged, 120)  # a busy worker answers a save before it has failed
    page = service.page
    ask = lambda **arguments: lambda: service.post_mcp("read_page", arguments, service.owner)  # noqa: E731
    replies = same_from_both(service, {
        "path": ("served", ask(page=page["path"])),
        "id": ("served", ask(page=page["id"], part="text")),
        "title": ("served", ask(page="Retry policy")),
        "a name that nothing holds": ("refused", ask(page="None")),
        "an id that nothing holds": ("refused", ask(page="evermatter://memory/12345678-90ab-4def-9234-567890abcdef")),
        "a body over the ingress's limit": ("", ask(page="x" * BODY_BYTES)),
        "REST": ("", lambda: service.post_rest("read_memory", {"path": page["path"]})),
    })
    assert "1 save failed; see review." in replies["path"][2]

    # Once the save is old, both only count it, and say when to tell the person.
    with closing(sqlite3.connect(service.state() / ".write-intake.sqlite")) as intake, intake:
        intake.execute("UPDATE intake SET told_at = told_at - :old, finished_at = finished_at - :old, "
                       "updated_at = updated_at - :old WHERE told_at IS NOT NULL",
                       {"old": write_intake_notice.naming_window_seconds() + 60})
    read = ask(page=page["path"])
    service.until(lambda: write_intake_notice.PAST_IS_NOT_NEWS in answered(read)[2], 60)
    by_the_worker = answered(read)
    service.running(**ON)
    assert in_time(service, read)[1] == "served"
    assert answered(read) == by_the_worker
    assert "record was not kept" not in (service.root / "logs/exomem.log").read_text(encoding="utf-8")


def test_the_history_of_a_page_passes_through_the_real_door(service):
    def ask():
        return service.post_mcp("read_page", {"page": service.page["path"], "part": "history"}, service.owner)

    service.running(**ON)
    through, way = in_time(service, lambda: answered(ask))
    assert way == "served", way
    service.running()
    assert answered(ask) == through


def test_a_whole_file_that_holds_a_secret_is_refused_as_the_worker_refuses_it(service):
    """Catches a door that hands out a masked copy as the whole file, or the secret itself."""
    service.running()
    masked = created(service, "Kiosk token", f"Authorization: Bearer {SECRET}")["path"]
    whole = lambda page: lambda: service.post_mcp(  # noqa: E731
        "read_page", {"page": page, "options": {"include_raw": True}}, service.owner)
    replies = same_from_both(service, {
        "a whole file": ("served", whole(service.page["path"])),
        "a whole file with a secret": ("scrubbed", whole(masked)),
    })
    assert "SECRET_BLOCKED" in replies["a whole file with a secret"][2] and SECRET not in str(replies)


def test_a_caller_who_is_not_the_owner_gets_the_workers_answer(service):
    """Catches a door that treats every signed-in caller as the owner, or does so once the whole file is asked for."""
    service.running(**ON)
    remote = service.token(local=False)
    for more in ({}, {"options": {"include_raw": True}}):
        reply, way = in_time(
            service, lambda more=more: service.mcp("read_page", {"page": service.page["path"], **more}, remote, local=False))
        assert way == "not_owner"
        assert reply["body"] == service.page["body"] and ("content" in reply) == bool(more)


def test_a_change_of_policy_or_session_holds_from_the_next_call(service):
    """Catches a door that decides a release, or accepts a session, from what an earlier request left in it."""
    service.running(**ON)
    page = service.page["path"]
    ask_page = lambda: page_of(service, page)  # noqa: E731
    before, way = in_time(service, ask_page)
    assert way == "served"
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    folder = page.removeprefix("Knowledge Base/").rpartition("/")[0]
    # The worker answers a sample of the served reads once more. One that it answers after the change is a governance
    # difference by design, and it would stay in the counts that the later tests of this service look at.
    compared(service, "read_memory", ask_page, "same")
    rules.write_text(f"excluded: [{folder!r}]\n", encoding="utf-8")
    try:
        withheld, way = in_time(service, ask_page)
        assert way == "governance"
        assert "body" not in withheld and "Keep retries bounded" not in str(withheld)
    finally:
        rules.unlink()
    assert in_time(service, ask_page) == (before, "served")

    bearer = service.token()
    ask = lambda: service.post_mcp("read_page", {"page": page}, bearer).status_code  # noqa: E731
    assert in_time(service, ask) == (200, "served")
    compared(service, "read_memory", ask, "same")  # for the same reason
    assert asyncio.run(service.authority().revoke_bearer(bearer, reason="test"))
    assert service.through(ask) == (401, "not_dispatched")


def test_an_idle_door_holds_no_store_file(service):
    """Catches a door whose own connection makes every restore and takeover refuse while it runs."""
    service.running(**ON)
    assert in_time(service, lambda: page_of(service, service.page["path"]))[1] == "served"
    store = service.state() / connection.STORE_FILENAME
    assert store_files_open(service.pid("engine"), store), "the read engine keeps its connection"
    assert not store_files_open(service.pid("door"), store)


@contextmanager
def suspended(pid: int) -> Iterator[None]:
    os.kill(pid, signal.SIGSTOP)
    try:
        yield
    finally:
        try:
            os.kill(pid, signal.SIGCONT)
        except ProcessLookupError:
            pass


def test_a_door_or_engine_that_dies_or_hangs_mid_request_costs_the_caller_only_time(service):
    """Catches a lost request, a second execution's error, and a door that never comes back or never finds the
    restarted engine while reads keep coming."""
    service.running(**ON)
    page = service.page["path"]
    expected, way = in_time(service, lambda: page_of(service, page))
    assert way == "served"
    with ThreadPoolExecutor(1) as caller:
        for victim, reason in (("door", "door_unreachable"), ("engine", "engine_exit")):
            # A busy machine may leave the door too little time to notice what killed its engine, so ask a few times.
            for _attempt in range(5):
                with suspended(service.pid("engine")):
                    waiting = caller.submit(read, service, page)
                    time.sleep(0.3)
                    os.kill(service.pid(victim), signal.SIGKILL)
                    reply, way = waiting.result()
                assert reply == expected
                service.until(lambda: read(service, page) == (expected, "served"), READY_SECONDS)
                if way == reason:
                    break
            assert way == reason
        with suspended(service.pid("door")):
            assert read(service, page) == (expected, "door_silent")
            assert read(service, page) == (expected, ""), "a silent door is asked nothing until it answers a probe"
        service.until(lambda: read(service, page) == (expected, "served"), READY_SECONDS)


def test_an_engine_that_hangs_makes_three_reads_wait_and_no_more(service):
    """Catches a door that is on and has every read wait for an engine that is out of time."""
    service.running(**ON)
    page = service.page["path"]
    expected, way = in_time(service, lambda: page_of(service, page))
    assert way == "served"
    rest, deadline = None, time.monotonic() + 90

    def looked() -> bool:
        """An engine that hangs for long is replaced, so the new one is suspended too."""
        nonlocal rest
        rest = service.door()["ingress"]["resting"].get("read_memory")
        if rest is None:
            os.kill(service.pid("engine"), signal.SIGSTOP)
        return True

    try:
        service.until(looked, 90)
        while rest is None:
            assert time.monotonic() < deadline, service.tail()
            assert page_of(service, page) == expected
            time.sleep(1)
            service.until(looked, 90)
        assert rest["reason"] == "deadlines", service.door()
        assert [read(service, page) for _ in range(5)] == [(expected, "resting")] * 5
        assert f"the first read after {rest['until']} tries the door again" in service.door()["summary"]
        assert "resting" in {line["reason"] for line in service.door()["handed_back"]}
    finally:
        with suppress(ProcessLookupError, TypeError):  # between two engines there is none
            os.kill(service.pid("engine"), signal.SIGCONT)
        service.stop()  # the rest is longer than the other tests may wait


def test_a_new_worker_gets_a_new_door(service):
    """Catches a door that serves on under the lease of a worker that is gone."""
    service.running(**ON)
    expected, _ = read(service, service.page["path"])
    door, worker = service.pid("door"), service.pid("worker")
    os.kill(worker, signal.SIGKILL)
    service.until(lambda: service.pid("worker") not in (None, worker)
                  and service.get("/health/ready").status_code == 200, READY_SECONDS)
    assert read(service, service.page["path"])[0] == expected
    service.until(lambda: read(service, service.page["path"]) == (expected, "served"), READY_SECONDS)
    assert service.pid("door") != door


def test_a_door_that_is_ready_had_the_vaults_folders_listed(service):
    """Catches a door whose first read by title waits for the walk of the whole vault, and a start that the engine's
    status shows as reads. It needs a temporary folder on a file system whose listing the engine keeps."""
    service.running()
    service.running(**ON)
    assert service.door()["door"]["listing"] == "warmed"
    engine = lambda: service.status()["read_engine"]["engine"] or {}  # noqa: E731
    service.until(lambda: engine().get("listing") == "kept", 60)
    counted = engine()["counters"]
    assert not {"name_unresolved", "deadline"} & {*counted["not_served"], *counted["error"]}, counted


def released(service) -> list[list[dict]]:
    """What each receipt says of what was released. A worker's own warm-up leaves some that name nothing."""
    logs = sorted((service.root / "vault/Knowledge Base/_Governance/events").glob("*/*.jsonl"))
    said = [json.loads(line).get("outcomes") for log in logs for line in log.read_text(encoding="utf-8").splitlines()]
    return [outcomes for outcomes in said if outcomes]


def receipt_count(service) -> int:
    return len(released(service))


@pytest.fixture(scope="module")
def query(service):
    """A query of a collection with six records. The tests before the first that asks for it expect no collection."""
    if service.process is None:
        service.running(**ON)
    ledger = {"collection": "Publications ledger"}
    query = lambda **more: lambda: service.post_mcp("query_records", {**ledger, **more}, service.owner)  # noqa: E731
    service.mcp("manage_memory", {"operation": "records.create", "arguments": {
        "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH, "scaffold": True,
        "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT.replace("strategy: markdown-items", "strategy: sqlite"),
        "why": "Track published entries"}}, service.owner)
    service.until(lambda: "error" not in result_of(query()())["structuredContent"], 60)
    items = [record_fixtures.ledger_item(published_on=f"2026-09-0{day}", slug=f"note-{day}", word_count=day * 10)
             for day in range(1, 6)] + [record_fixtures.ledger_item()]
    added = [service.mcp("add_record", {**ledger, "item": item, "why": "Log an entry"}, service.owner) for item in items]
    unseen = lambda: [item["slug"] for item in items if item["slug"] not in query()().text]  # noqa: E731
    if any("error" in reply for reply in added):
        # A busy service may only queue a save, and says so.
        service.until(lambda: not unseen(), 90)
    assert unseen() == [], f"a query misses a confirmed save of its login's: {added}"
    return query


def test_a_records_query_gets_the_workers_reply(service, query):
    """Catches a records query that the door answers wrongly or loses."""
    service.running(**ON)
    ledger = {"collection": "Publications ledger"}
    first = result_of(query(sort_by="slug", limit=2)())["structuredContent"]
    listed = lambda: service.post_mcp("query_records", {}, service.owner)  # noqa: E731
    titled = lambda title: lambda: service.post_mcp("query_records", {"title": title}, service.owner)  # noqa: E731
    # A worker that has just started builds the index of row names, and says "try again shortly" until it holds each name.
    named = lambda: result_of(titled("quarterly-note")())["structuredContent"]["coverage"] == "complete"  # noqa: E731
    service.until(named, 120)
    receipts = receipt_count(service)
    replies = same_from_both(service, {
        "columns": ("served", query(columns=["slug"])),
        "whole rows": ("served", query()),
        "filter": ("served", query(filters=[{"column": "word_count", "op": "gte", "value": 30}])),
        "no row": ("served", query(filters=[{"column": "slug", "value": "gannet"}])),
        "a later page": ("served", query(sort_by="slug", limit=2, more=first["continuation"])),
        "sum": ("served", query(options={"aggregate": "sum:word_count"})),
        "title": ("served", titled("quarterly-note")),
        "title miss": ("served", titled("gannet")),
        "list": ("full_list", listed),
        "an unknown column": ("refused", query(columns=["gannet"])),
        "REST": ("served", lambda: service.post_rest("record_memory", {"action": "query", **ledger})),
        "REST page": ("served", lambda: service.post_rest(
            "record_memory", {"action": "query", **ledger, "limit": 2, "sort_by": "slug"})),
        "REST sum": ("served", lambda: service.post_rest(
            "record_memory", {"action": "query", **ledger, "aggregate": "sum:word_count"})),
        "REST title": ("served", lambda: service.post_rest(
            "record_memory", {"action": "find_title", "title": "quarterly-note"})),
        "a page beside a collection": ("served", lambda: service.post_mcp(
            "read_page", {"page": service.page["path"]}, service.owner)),
    }, OVER_REST, ready=named)
    assert "quarterly-note" in replies["columns"][2] and "quarterly-note" in replies["REST"][2]
    assert "evermatter://record/" in replies["title"][2] and "evermatter://record/" not in replies["title miss"][2]
    assert "evermatter://record/" in replies["REST title"][2]
    assert "Publications ledger" in replies["list"][2]
    assert receipt_count(service) == receipts, "the worker releases these rows without a receipt, so the door does too"


def wake(service: Service) -> None:
    """Start the service again when its shadow or a command that is on rests. A busy machine is soon late three times in
    a row, and the rest is longer than a test may wait."""
    found, settings = service.door()["ingress"], service.settings
    if found["resting"] or found["shadow"]["resting"] is not None:
        service.stop()
        service.running(**settings)


def compared(service: Service, command: str, call, *verdicts: str) -> dict:
    """The shadow's count for ``command`` once it holds one more read with one of ``verdicts``. A busy machine leaves
    the door too little time for some, so the read is asked for again."""
    def count() -> int:
        found = service.door()["door"]["shadow"].get(command, {})
        return sum(found.get(verdict, {}).get("count", 0) for verdict in verdicts)

    before = count()

    def more() -> bool:
        wake(service)
        call()
        time.sleep(1.2)  # the manager asks the door for its counts once a second
        return count() > before

    service.until(more, 2 * READY_SECONDS)
    return service.shadow(command)


def handed_back(service: Service, reason: str, call, command: str = "read_memory") -> dict:
    """The shadow's count for ``command`` once the door handed one more back for ``reason``."""
    def count() -> int:
        return service.shadow(command)["handed_back"].get(reason, {}).get("count", 0)

    before = count()

    def more() -> bool:
        wake(service)
        if count() == before:
            call()
        time.sleep(1.2)
        return count() > before

    service.until(more, 2 * READY_SECONDS)
    return service.shadow(command)


def canary_reads(service: Service, page: str) -> None:
    """Read ``page`` as the installed canary does: through its own client, under its own name."""
    async def read() -> None:
        transport = StreamableHttpTransport(
            f"http://127.0.0.1:{service.local_port}/mcp", headers={"Authorization": f"Bearer {service.owner}"})
        async with Client(transport, client_info=Implementation(name=CANARY_CLIENT_NAME, version="1")) as client:
            await client.call_tool("read_page", {"page": page})

    asyncio.run(read())


def test_a_door_whose_credential_the_coordinator_refuses_says_so_and_passes_every_read(service, query):
    """Catches a door that starts for ever without a word of why, and a lease credential in a log, in the status or in
    the engine's hands. The door that got the right one served the records queries of the test above."""
    calls = {"on": lambda: service.post_mcp("read_page", {"page": service.page["path"]}, service.owner),
             "shadow": query(columns=["slug"])}
    service.running()
    alone = {mode: answered(call) for mode, call in calls.items()}
    service.door_settings({"EVERMATTER_WRITER_LEASE_TOKEN": WRONG_CREDENTIAL})
    try:
        service.stop()
        service.start(**dict(zip(ON, calls, strict=True)))
        service.until(lambda: "coordinator_refused" in service.door()["summary"], READY_SECONDS)
        assert service.door()["door"]["waiting"] == "coordinator_refused"
        for mode, call in calls.items():
            assert service.through(lambda call=call: answered(call)) == (alone[mode], ""), mode
        found = service.door()
        for routes in (found["ingress"]["advertised"], found["ingress"]["shadow"]["advertised"]):
            assert not any((routes or {}).values()), found
        assert found["door"]["served"] == 0 and found["door"]["shadow"] == {}, found
        said = service.log.read_bytes() + b"".join(log.read_bytes() for log in (service.root / "logs").iterdir())
        said += json.dumps(service.status()).encode() + Path(f"/proc/{service.pid('engine')}/environ").read_bytes()
        assert b"did not warm: coordinator_refused" in said
        assert LEASE_CREDENTIAL.encode() not in said and WRONG_CREDENTIAL.encode() not in said
    finally:
        service.door_settings(None)
        service.stop()


def test_a_shadowed_read_gets_the_workers_reply_and_is_compared(service, query):
    """Catches a caller who gets anything of the door's, a receipt or a row that a shadow leaves, a difference that is
    lost or kept with its text, and a share that hides the reads that the engine hands back."""
    service.running()
    page = service.page["path"]
    linking = created(service, "Backoff policy", "Cap the wait as in [[Retry policy]] #reliability")["path"]
    masked = created(service, "Deploy token", f"Authorization: Bearer {SECRET}")["path"]
    calls = {
        "page": lambda: service.post_mcp("read_page", {"page": page}, service.owner),
        "records": query(columns=["slug"]),
        "an unknown column": query(columns=["gannet"]),
        "REST": lambda: service.post_rest("read_memory", {"path": page}),
        "a stranger": lambda: service.post_mcp("read_page", {"page": page}, service.token(local=False), local=False),
    }
    receipts = receipt_count(service)
    alone = {name: answered(call) for name, call in calls.items()}
    assert receipt_count(service) == receipts + 1, "the worker leaves a receipt for the stranger's read and for no other"
    service.running(**SHADOW)
    # First, while no copy of another read is on its way.
    counted = lambda: service.door()["door"]["shadow"].get("read_memory", {})  # noqa: E731
    owners = counted().get("reads", 0)
    canary_reads(service, page)
    service.until(lambda: counted().get("canary", {}).get("reads") == 1, 60)
    assert counted()["reads"] == owners, "the owner's share leaves the canary out"
    assert {name: answered(call) for name, call in calls.items()} == alone
    compared(service, "read_memory", calls["page"], "same")
    # A worker that has just started may still show the stored text of a link.
    linked = lambda: service.post_mcp("read_page", {"page": linking}, service.owner)  # noqa: E731
    pages = compared(service, "read_memory", linked, "same", "python_cold_titles")
    records = compared(service, "record_memory", calls["records"], "same")
    # Both processes take the credential out of their replies, so nothing differs and nobody kept more back.
    assert "Deploy token" in str(page_of(service, masked)) and SECRET not in str(page_of(service, masked))
    pages = compared(service, "read_memory", lambda: page_of(service, masked), "same")
    assert pages["only_the_door_kept_back"] == 0, pages
    print("== status", json.dumps({"read_memory": pages, "record_memory": records}))
    for found in (pages, records):
        assert found["differs"]["count"] == 0, found
        # So few reads say nothing of the share that a busy machine left without a comparison.
        assert [why for why in found["blocks_a_switch"] if not why.startswith("too_many_not_compared: ")] == [
            f"not known yet: {found['compared']} of the 1000 comparisons that firm evidence has",
            f"not known yet: {found['distinct_inputs']} of the 100 different requests that firm evidence has"], found
        assert "marks_unknown" not in found["not_compared"] and {"engine", "filter", "receipt", "worker", "door"} <= found["ms"].keys()
        assert found["reads"] == found["answered"]["count"] + sum(part["count"] for part in found["handed_back"].values())
    assert pages["handed_back"]["surface"]["count"] >= 1 and pages["not_an_owners_read"]["not_owner"] >= 1
    # A copy that comes while another one still holds the copies' place is counted as ``slots``, so the read is asked again.
    handed_back(service, "refused", calls["an unknown column"], "record_memory")

    service.fault({"body": "Text of the engine's own", "truncated": True})
    try:
        found = compared(service, "read_memory", lambda: answered(calls["page"]) == alone["page"] or pytest.fail(), "differs")
    finally:
        service.fault(None)
    assert found["blocks_a_switch"][0] == "truth" and "$.reply.body:value" in found["blocks_a_switch"], found
    assert "$.reply.body:value" in found["classes"]["differs"], found
    service.fault({"body": f"Authorization: Bearer {SECRET}", "truncated": True})
    try:
        found = handed_back(service, "scrubbed", calls["page"])
    finally:
        service.fault(None)
    assert found["only_the_door_kept_back"] >= 1 and found["blocks_a_switch"][:2] == ["governance", "truth"], found
    store = service.state() / ".read-door-shadow.sqlite"
    assert store.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(store)) as kept:
        rows = kept.execute("SELECT * FROM reads").fetchall()
    assert page in str(rows) and "retries bounded" not in str(rows) and "engine's own" not in str(rows)
    assert SECRET not in str(rows)

    status = service.door()
    assert status["door"]["served"] == 0 and status["ingress"]["served"] == 0 and status["ingress"]["passes"] == {}
    assert receipt_count(service) == receipts + 2, "the worker's own for the stranger's second read, and none of a copy's"


def test_a_sample_of_what_the_door_served_is_compared_with_the_workers_reply(service, query):
    """Catches an engine that turns wrong once a command is on and serves on, a comparison that counts as one more read
    of the owner's or that leaves a receipt, a command that a restart of the door brings back by itself, and one that
    its owner cannot bring back."""
    service.running(**ON)
    page = service.page["path"]
    expected, way = in_time(service, lambda: page_of(service, page))
    assert way == "served"
    counts = lambda: service.door()["door"]["shadow"]["read_memory"]  # noqa: E731
    receipts, reads = receipt_count(service), counts()["reads"]
    pages = compared(service, "read_memory", lambda: page_of(service, page), "same")
    records = compared(service, "record_memory", query(columns=["slug"]), "same")
    assert pages["this_release"]["sampled"] >= 1 and records["this_release"]["sampled"] >= 1, (pages, records)

    differing = pages["this_release"]["differs"]["count"]
    service.fault({"body": "Text of the engine's own", "truncated": True})

    def withdrawn() -> bool:
        """A busy machine leaves the second read too little time for some comparisons, and then the next one decides."""
        wake(service)
        page_of(service, page)
        time.sleep(1.2)  # the manager asks the door for its counts once a second
        return "read_memory" in service.door()["door"]["withdrawn"]

    try:
        service.until(withdrawn, 2 * READY_SECONDS)
        found = service.shadow()["this_release"]
    finally:
        service.fault(None)
    assert found["differs"]["count"] > differing and "$.reply.body:value" in found["blocks_a_switch"], found
    assert counts()["reads"] == reads and receipt_count(service) == receipts
    status = service.door()
    assert "$.reply.body:value" in status["door"]["on_unproven"]["read_memory"], status
    assert "read_memory is on, and its comparisons in this release name against that" in status["summary"]

    assert "$.reply.body:value" in status["door"]["withdrawn"]["read_memory"]["classes"]
    assert "the worker answers read_memory since" in status["summary"]
    assert in_time(service, lambda: page_of(service, page)) == (expected, "withdrawn")
    assert in_time(service, query(columns=["slug"]))[1] == "served", "the other command goes on"

    restarts = status["restarts"]
    os.kill(service.pid("door"), signal.SIGKILL)
    service.until(lambda: service.door()["restarts"] > restarts and service.pid("door"), READY_SECONDS)
    service.until(lambda: service.through(query(columns=["slug"]))[1] == "served", 60)
    assert in_time(service, lambda: page_of(service, page)) == (expected, "withdrawn"), "a new door knows it too"
    with httpx.Client(transport=httpx.HTTPTransport(uds=str(service.runtime_dir / SOCKET_NAME))) as owner:
        assert owner.post(f"http://door{STATUS_PATH}", content="read_memory").json()["withdrawn"] == {}
    service.until(lambda: read(service, page) == (expected, "served"), 60)


def test_a_shadow_that_the_machine_cannot_keep_up_with_rests(service):
    """Catches a shadow that goes on asking an engine that is out of time, and a caller who notices any of it."""
    service.running(**SHADOW)
    expected, page = page_of(service, service.page["path"]), service.page["path"]
    # Just after a start a read can end before any engine is asked, and such an end is no deadline.
    compared(service, "read_memory", lambda: page_of(service, page), "same")
    resting = lambda: service.door()["ingress"]["shadow"]["resting"]  # noqa: E731

    rest, deadline = None, time.monotonic() + 90

    def looked() -> bool:
        """An engine that hangs for long is replaced, so the new one is suspended too."""
        nonlocal rest
        rest = resting()
        if rest is None:
            os.kill(service.pid("engine"), signal.SIGSTOP)
        return True

    try:
        service.until(looked, 90)
        while rest is None:
            assert time.monotonic() < deadline, service.tail()
            # Not inside `until`, which goes on after a connection error: a dropped caller has to fail here.
            assert page_of(service, page) == expected
            time.sleep(1)
            service.until(looked, 90)
        assert rest["reason"] == "deadlines", service.door()
        before = service.door()["ingress"]["shadow"]["not_yet_counted"]
        assert page_of(service, page) == expected
    finally:
        with suppress(ProcessLookupError, TypeError):  # between two engines there is none
            os.kill(service.pid("engine"), signal.SIGCONT)
    after = service.door()["ingress"]["shadow"]["not_yet_counted"]
    assert sum(row["count"] for row in after) == sum(row["count"] for row in before) + 1


def test_a_shadows_door_that_ends_again_and_again_costs_the_caller_nothing(service):
    """Catches a caller who sees a door that its worker cannot renew in time, and a status that shows no sign of it."""
    service.running(**SHADOW)
    expected, page = page_of(service, service.page["path"]), service.page["path"]
    restarts = service.door()["restarts"]
    for end in range(1, 3):
        os.kill(service.pid("door"), signal.SIGKILL)
        assert page_of(service, page) == expected
        service.until(lambda: service.door()["restarts"] == restarts + end and service.pid("door"), READY_SECONDS)  # noqa: B023
        assert page_of(service, page) == expected
    status = service.door()
    assert sum(status["restarts_by_reason"].values()) == status["restarts"]
    assert status["ingress"]["served"] == 0 and status["ingress"]["passes"] == {}


@pytest.fixture(scope="module")
def beside_a_collection(service, query):
    """The page of the collection itself, and a note that links it."""
    linking = created(service, "Where to log", "Log each entry in [[Records/Publications/_collection]] #reliability")
    return {"asked for": record_fixtures.LEDGER_COLLECTION_PATH, "linked": linking["path"]}


def test_a_page_of_a_collection_gets_the_workers_reply(service, beside_a_collection):
    """Catches a door that keeps back each page that the record store owns, although no rule withholds one: it decides the
    page without the store that knows whose it is. And a receipt that says less of the page than the worker's."""
    calls = {read: ("served", lambda page=page: service.post_mcp("read_page", {"page": page}, service.owner))
             for read, page in beside_a_collection.items()}
    # A worker that has just started may still show the stored text of a link.
    replies = same_from_both(service, {"linked": calls["linked"]}, ready=lambda: LEDGER in calls["linked"][1]().text)
    receipts = receipt_count(service)
    replies |= same_from_both(service, {"asked for": calls["asked for"]})
    assert all(LEDGER in text for _, _, text in replies.values())
    said = {json.dumps(outcomes, sort_keys=True) for outcomes in released(service)[receipts:]}
    assert len(said) == 1 and '"ref"' in str(said), f"the receipts of the two processes differ: {said}"


@pytest.mark.parametrize("option", ["frontmatter_only", "links"])
def test_an_option_of_a_collections_page_leaves_the_workers_receipt(service, beside_a_collection, option):
    """Catches a door that serves the header alone of a page of the record store and leaves no receipt, for the header names
    its page by title and id only: the read of the whole page left one, and the worker leaves one for both. And a door that
    leaves one more for each page that links the page."""
    ask = {"page": beside_a_collection["asked for"], "options": {option: True}}
    header = lambda: service.post_mcp("read_page", ask, service.owner)  # noqa: E731

    service.running(**ON)
    receipts = receipt_count(service)
    through_the_door, way = in_time(service, lambda: answered(header))
    by_the_door = released(service)[receipts:]
    service.running()  # the worker alone: there is no door to ask for the way that a read went
    receipts = receipt_count(service)
    alone = answered(header)
    by_the_worker = released(service)[receipts:]
    assert way == "served" and through_the_door == alone
    assert (beside_a_collection["linked"] in alone[2]) == (option == "links"), "control"
    assert by_the_door and by_the_door[-1] == by_the_worker[-1] and '"ref"' in json.dumps(by_the_door)
    service.running(**SHADOW)
    # The counts hold the reads of earlier tests too.
    wrong = lambda: service.door()["door"]["shadow"].get("read_memory", {}).get("differs", {}).get("count", 0)  # noqa: E731
    before = wrong()
    found = compared(service, "read_memory", header, "same", "differs")
    assert wrong() == before, found


def test_a_page_of_a_collection_that_is_withheld_does_not_leave(service, beside_a_collection):
    """Catches a door that lets go what its owner may not see: a collection, the collection's page alone, or a page whose
    deletion has begun. Each is withheld between the engine's answer and the door's decision, and then before the read."""
    service.running(**ON)
    governance, aside = kbdir.managed_root(service.root / "vault") / "_Governance", service.root / "aside"

    def rule(name: str, paths: str, audience: str) -> dict[Path, Path]:
        """A rule that withholds ``paths`` from ``audience``: the place of each of its folders, and where that is until then."""
        scope = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
        for kind, text in (
                ("scopes", f'id: {scope}\nname: Closed\npaths: ["{paths}"]\n'),
                ("rules", f'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["{scope}"]\naudience: {audience}\nceiling: 0\n')):
            (aside / name / kind).mkdir(parents=True)
            (aside / name / kind / "closed.yaml").write_text("governance_version: 1\n" + text, encoding="utf-8")
        return {governance / kind: aside / name / kind for kind in ("scopes", "rules")}

    def deletion() -> dict[Path, Path]:
        """The marker of a deletion of the collection's page that has begun. Only a page that a rule closes to somebody has
        one, so a rule for others stands beside it."""
        moves = {**rule("deletion", "Records/Publications/**", "external"),
                 governance / "deletion-tombstones": aside / "deletion" / "deletion-tombstones"}
        assert service.run(
            "import json, os; from pathlib import Path; from evermatter.governance import lifecycle\n"
            f"*rules, marker = moves = {[(str(place), str(away)) for place, away in moves.items()]!r}\n"
            "for place, away in rules: os.rename(away, place)\n"
            "begun = lifecycle.begin_deletion(Path(os.environ['EVERMATTER_VAULT_PATH']),"
            f" source_rel={record_fixtures.LEDGER_COLLECTION_PATH!r}, trash_rel='Knowledge Base/_trash/_collection.md')\n"
            "for place, away in moves: os.rename(place, away)\n"
            "print(json.dumps(begun.governed))") is True
        return moves

    def meanwhile(call, moves: dict[Path, Path]) -> tuple[dict, str]:
        """``in_time``, where ``moves`` come into place once the engine has answered this very read."""
        for _attempt in range(20):
            with service.meanwhile(moves):
                reply, way = service.through(call)
            if way == "resting":
                wake(service)
            elif way not in (*BUSY, "governance"):
                break
            time.sleep(0.2)
        return reply, way

    withheld = {
        "the collection": rule("collection", "Records/Publications/**", "owner"),
        "its page alone": rule("page", "Records/Publications/_collection.md", "owner"),
        "its deleted page": deletion(),
    }
    others = rule("others", "Records/Publications/**", "external")
    for read, page in beside_a_collection.items():
        call = lambda page=page: page_of(service, page)  # noqa: E731
        assert in_time(service, call)[1] == "served", read
        # The worker's answer to a sample of the served reads must not come after a rule does.
        compared(service, "read_memory", call, "same", "python_cold_titles")
        # What the door keeps back the worker answers, and it shows its owner the title of a linked page whatever the governance says.
        for what, moves in withheld.items():
            reply, way = meanwhile(call, moves)
            assert way == "withheld" and (read == "linked" or LEDGER not in str(reply)), (read, what, way)
            for place, away in moves.items():
                away.rename(place)
            try:
                reply, way = in_time(service, call)
            finally:
                for place, away in moves.items():
                    place.rename(away)
            assert way == "governance" and (read == "linked" or LEDGER not in str(reply)), (read, what, way)
        assert meanwhile(call, others)[1] == "governance_moved", f"control, {read}: a rule for others withholds nothing"
        reply, way = in_time(service, call)
        assert (way, LEDGER in str(reply)) == ("served", True), read

    # The engine names the pages that link the page. The door decides each of them too.
    ask, linking = {"page": beside_a_collection["asked for"], "options": {"links": True}}, beside_a_collection["linked"]
    links = lambda: service.mcp("read_page", ask, service.owner)["links"]["inbound"]  # noqa: E731

    def links_released() -> bool:
        # The rules are back, but the generated history page can stay unpublished until the store's next look at
        # its pending views (`runtime.IMPORT_RETRY_SECONDS`). Until then the door hands the read to the worker.
        found, way = in_time(service, links)
        if way in ("withheld", "derivation_behind"):
            return False
        assert way == "served" and linking in [link["path"] for link in found], (way, found)
        return True

    service.until(links_released, 120)
    compared(service, "read_memory", links, "same", "python_cold_titles")
    assert meanwhile(links, rule("linking", linking.removeprefix("Knowledge Base/"), "owner"))[1] == "withheld"


#: When the plays of the next test were played, and how the source of a connected collection can stand: what its last
#: runs left, and its schedule. ``ago`` seconds before now.
PLAYED = [f"2026-03-0{day}T10:00:00Z" for day in range(1, 6)]


def _sources(ago) -> dict[str, tuple[dict, dict | None]]:
    oldest = int(dt.datetime.fromisoformat(PLAYED[0]).timestamp())
    well = {"last_success": ago(600), "last_attempt": {"attempted_at": ago(600), "outcome": "up_to_date"},
            "provider_count": 5, "provider_count_read_at": ago(600), "provider_oldest": oldest, "skipped_total": 0}
    on = {"state": "on", "every_seconds": 86400, "next_due": time.time() + 86400}
    return {
        "never refreshed": ({}, None),
        "complete": (well, on),
        "history missing": ({**well, "provider_count": 9, "provider_oldest": oldest - 86400, "skipped_total": 1,
                             "counting_since": ago(9000)}, on),
        "behind": ({**well, "last_success": ago(9 * 86400), "last_attempt": {
            "attempted_at": ago(60), "outcome": "failed", "error": "SOURCE_UNREACHABLE"}},
            {"state": "paused", "reason": "owner_changed"}),
        "twice": ({**well, "sweep": {"from": oldest}}, on),
    }


def test_a_connected_collection_gets_the_workers_coverage(service):
    """Catches a coverage that the door computes in another way than the worker, for each state of its source."""
    service.running(**ON)
    source = next(row for row in connected_sources.rows() if row.role == "source")
    fields = {name: {key: value for key, value in spec.items() if key != "required"}
              for name, spec in source.item_schema["fields"].items()}
    front = automatic_collection._minimal_front(
        "Plays", PLAYS, automatic_collection.collections.SQLITE_STORAGE, source.item_schema["natural_key"], fields)
    service.mcp("manage_memory", {"operation": "records.create", "arguments": {
        "manifest_path": automatic_collection.manifest_path("Plays"), "scaffold": True, "why": "Track plays",
        "manifest_text": source_refresh._with_query_shape(automatic_collection.manifest_text(front), source),
    }}, service.owner)

    def query(**more) -> dict:
        ask = lambda: service.post_mcp("query_records", {"collection": PLAYS, **more}, service.owner)  # noqa: E731
        while UNFINISHED_NOTICE.search((response := ask()).text):
            time.sleep(0.2)
        return {name: value for name, value in result_of(response)["structuredContent"].items() if name != "save_notice"}

    service.until(lambda: "error" not in query(), 60)
    for number, played in enumerate(PLAYED):
        service.mcp("add_record", {"collection": PLAYS, "why": "Log a play", "item": {
            "listened_at": played, "recording_msid": f"play-{number}", "artist": "Gannet", "track": f"Track {number}",
        }}, service.owner)
    service.until(lambda: len(query().get("rows", ())) == len(PLAYED), 120)

    states = _sources(lambda seconds: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds)))

    def replies(way: str | None) -> dict[tuple[str, str], dict]:
        found = {}
        for state, (run, schedule) in states.items():
            service.run(
                "import json, pathlib\nfrom evermatter import source_runs\n"
                f"at = pathlib.Path({str(service.root / 'vault')!r}), {source.key!r}\n"
                f"source_runs.write(*at, 'run', {{**json.loads({json.dumps(run)!r}), 'collection_id': {PLAYS!r}}})\n"
                f"schedule = json.loads({json.dumps(schedule)!r})\n"
                f"source_runs.write(*at, {source_schedule.KIND!r}, schedule) if schedule else "
                f"source_runs.remove(*at, {source_schedule.KIND!r})\nprint('null')")
            for name, more in {"rows": {"sort_by": "track", "limit": 2},
                               "no row": {"filters": [{"column": "artist", "value": "Teal"}]},
                               "count": {"options": {"aggregate": "count"}}}.items():
                for page in ("first", "later"):
                    if way is None:
                        reply = query(**more)
                    else:
                        reply, by = in_time(service, lambda more=more: query(**more))
                        assert by == way, (state, name, page)
                    found[state, name, page] = reply
                    if reply.get("continuation") is None:
                        break
                    more = {**more, "more": reply["continuation"]}
        return found

    start = time.time()
    through_the_door = replies("served")
    service.running()
    by_the_worker = replies(None)
    observed = start, time.time()
    assert list(through_the_door) == list(by_the_worker) and ("twice", "rows", "later") in by_the_worker
    for case, reply in by_the_worker.items():
        mine, its = (json.dumps(reply_volatile.normalise({"reply": one}, observed=observed)["reply"], ensure_ascii=False)
                     for one in (through_the_door[case], reply))
        assert mine == its, case
        assert (reply["coverage"] == source_refresh.ON_FIRST_PAGE) is (case[2] == "later")
    first = {state: through_the_door[state, "rows", "first"]["coverage"] for state in states}
    assert first["history missing"]["missing_at_least"] == 3 and first["behind"]["stale"] is True
    assert first["never refreshed"]["last_success_age_seconds"] == source_refresh.UNKNOWN
    assert {block["stored"] for block in first.values()} == {5} and "twice" in first["twice"]["note"]

    # The comparison of the running service calls them the same, although each of them states its own second.
    service.running(**SHADOW)
    compared(service, "record_memory", lambda: query(limit=2), "same")


def test_receipts_from_both_processes_make_one_chain(tmp_path, built_engine):  # noqa: F811
    """Catches two processes that append at once and fork the receipt chain, or a redaction only one of them makes."""
    with store_mode_service(tmp_path, built_engine) as service:
        service.running(**ON)
        service.owner = service.token()
        page = created(service, "Deploy notes", f"Authorization: Bearer {SECRET}")["path"]
        before = service.door()["ingress"]["served"]
        replies: list[dict] = []

        def both_answered() -> bool:
            """Both processes answered some of these reads, and so wrote receipts at the same time. A busy machine can
            make the door late for a whole round."""
            with ThreadPoolExecutor(8) as callers:
                replies.extend(callers.map(lambda _: page_of(service, page), range(24)))
            return 0 < service.door()["ingress"]["served"] - before < len(replies)

        service.until(both_answered, 240)
        assert all(reply == replies[0] for reply in replies) and SECRET not in str(replies[0])
        chain = service.run(
            "import json, os; from pathlib import Path; from evermatter.governance import receipts\n"
            "print(json.dumps(receipts.verify_chain(Path(os.environ['EVERMATTER_VAULT_PATH']))))")
        assert chain["valid"], chain


#: What only a door, its engine or its shadow uses. The test finds each in a service that shadows its reads.
ONLY_A_DOORS = {
    "read-door.sock", "door-control.sock", "read-engine.sock", "exomem-door.log", ".read-door-shadow.sqlite",
    "read-gate.json", "read-gate.lock", "client-saves.json", "foreground.lock", "session-emission.sqlite"}


def test_with_the_defaults_a_service_runs_and_writes_nothing_for_a_door(tmp_path, built_engine):  # noqa: F811
    """Catches a switch that is off and still costs something: a process, a copy of a request, or a file that only a
    door reads. The vault is a new one as shipped too, and the engine reads its pages."""
    def files(service: Service) -> set[str]:
        return {file.name for folder in (service.root, service.runtime_dir) for file in folder.rglob("*")}

    def programs(service: Service) -> str:
        return str([(Path("/proc") / str(pid) / "cmdline").read_bytes().decode() for pid in service.left()])

    with store_mode_service(tmp_path, built_engine, layout="root") as service:
        shipped = {name: value for name, value in service.environment.items() if "_READ_ENGINE" not in name}
        with_an_engine, service.environment = service.environment, shipped
        service.running()
        service.owner = service.token()
        page = created(service, "Retry policy", "Keep retries bounded #reliability")["path"]
        assert service.post_rest("read_memory", {"path": page}).status_code == 200
        assert service.door() == {"state": "off", "reason": "switch", "summary": "door off: switch"}, "no copy: none to send"
        assert service.status()["read_engine"]["state"] == "off"
        assert not files(service) & ONLY_A_DOORS
        assert read_door_supervisor.MODULE not in programs(service) and "evermatter-read" not in programs(service)

        service.environment = with_an_engine
        service.running(**SHADOW)
        created(service, "Backoff policy", "Cap the wait #reliability")
        service.until(lambda: page_of(service, page) and files(service) >= ONLY_A_DOORS, 120)
        # The manager starts an engine again that a busy machine kept from its answers.
        service.until(lambda: all(name in programs(service) for name in (read_door_supervisor.MODULE, "evermatter-read")), 60)
        pages = compared(service, "read_memory", lambda: page_of(service, page), "same")
        assert service.door()["door"]["listing"] == "warmed", "the door hands records with such text back"
        assert pages["answered"]["count"] > 0 and "vault_layout" not in pages["handed_back"], pages


@pytest.mark.parametrize("blocked", ["withheld original", "deleted successor"])
def test_a_correction_checks_the_release_of_both_sources(service, blocked):
    service.running(**ON)
    label = "Fenwickerel marker" if blocked == "withheld original" else "Merethrel marker"
    def save_source(args):
        saved = service.mcp("save_source", args, service.owner)
        assert len(saved.get("cite_as", [])) == 1, saved
        path, = saved["cite_as"]
        reads = []

        def settled():
            page = page_of(service, path)
            if "content_hash" in page and "ref" in page:
                reads.append(page)
                return True
            return False

        service.until(settled, 60)
        return reads[0]

    old = save_source({
        "title": f"{label} initial", "source_kind": "session", "content": "The marker stood on the bank.",
    })
    current = save_source({
        "title": f"{label} corrected", "source_kind": "session", "content": "The marker stood on the quay.",
        "options": {"correction": {
            "supersedes": old["ref"], "expected_hash": old["content_hash"], "reason": "The survey was corrected.",
        }},
    })

    def call():
        return service.mcp("read_page", {"page": old["path"], "options": {"frontmatter_only": True}}, service.owner)
    # A file that a background pass still writes goes back to Python; the engine answers once it stands still.
    answers = []
    service.until(lambda: answers.append(in_time(service, call)) or answers[-1][1] == "served", 60)
    reply, way = answers[-1]
    assert reply["source_resolution"]["selected_path"] == current["path"], (way, reply)

    root = service.root / "vault"
    governance = kbdir.managed_root(root) / "_Governance"
    aside = service.root / label
    path = old["path"] if blocked == "withheld original" else current["path"]
    audience = "owner" if blocked == "withheld original" else "external"
    scope = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
    for folder, text in (
        ("scopes", f'id: {scope}\nname: Closed\npaths: ["{path}"]\n'),
        ("rules", f'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["{scope}"]\naudience: {audience}\nceiling: 0\n'),
    ):
        (aside / folder).mkdir(parents=True)
        (aside / folder / "closed.yaml").write_text("governance_version: 1\n" + text, encoding="utf-8")
    moves = {governance / folder: aside / folder for folder in ("scopes", "rules")}
    if blocked == "deleted successor":
        moves[governance / "deletion-tombstones"] = aside / "deletion-tombstones"
        assert service.run(
            "import json, os; from pathlib import Path; from evermatter.governance import lifecycle\n"
            f"*rules, marker = moves = {[(str(place), str(away)) for place, away in moves.items()]!r}\n"
            "for place, away in rules: os.rename(away, place)\n"
            "begun = lifecycle.begin_deletion(Path(os.environ['EVERMATTER_VAULT_PATH']),"
            f" source_rel={path!r}, trash_rel='Knowledge Base/_trash/marker.md')\n"
            "for place, away in moves: os.rename(place, away)\n"
            "print(json.dumps(begun.governed))") is True
    for _ in range(20):
        with service.meanwhile(moves):
            reply, way = service.through(call)
        if way == "resting":
            wake(service)
        elif way not in (*BUSY, "governance"):
            break
        time.sleep(0.2)
    assert way == "withheld", (way, reply)
    assert "source_resolution" not in reply and current["path"] not in json.dumps(reply)
