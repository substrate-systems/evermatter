"""The read door in a real managed service: each test runs the shipped manager, ingress, worker, engine and door.

Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_service.py``.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import sqlite3
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager

import pytest
import record_fixtures
from read_door_service import Service, make_release, result_of
from test_collection_store_migration import OPERATOR, stop_writer
from test_managed_collections_migration import OPERATOR_SECRET, loopback_coordinator
from test_read_engine import built_engine, store_files_open  # noqa: F401
from test_vault_store_default_migration import _lease_environment

from evermatter import access, kbdir, write_intake_kept, write_intake_notice, writer_lease
from evermatter.collection_store import capability, connection, custody
from evermatter.governance.principal import library_scope
from evermatter.init import init_vault
from evermatter.read_door import BODY_BYTES
from evermatter.vault_store import mode

pytestmark = pytest.mark.timeout(600)

ON = {"EVERMATTER_READ_DOOR_READ_MEMORY": "on", "EVERMATTER_READ_DOOR_RECORD_MEMORY": "on"}
SECRET = "sk-proj-" + "9dQm2XvKpLzR4wTnBcYeF8aHgJ1sVuNiO0rEyMdA"  # a made-up value of a scrubbed form


@contextmanager
def store_mode_service(root, engine) -> Iterator[Service]:
    """A service over a new store-mode vault, not started."""
    with loopback_coordinator(root) as url, pytest.MonkeyPatch.context() as patch:
        settings = {**_lease_environment(root, url), "EVERMATTER_STATE_ROOT": str(root / "state"), OPERATOR: OPERATOR_SECRET}
        patch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
        for name, value in settings.items():
            patch.setenv(name, value)
        patch.setattr(capability, "RELEASED", capability.RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
        with library_scope():
            # The engine serves the nested layout only, so far; a new vault's own default is the root layout.
            made = init_vault(root / "vault", vault_layout="nested")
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


def in_time(service: Service, call) -> tuple:
    """``service.through``, asked again for a while when a busy machine left the door or the engine too little time.
    No way at all is among these: the worker asks nothing of a door that was silent until it answers a probe."""
    for _attempt in range(20):
        reply, way = service.through(call)
        if way not in ("budget", "deadline", "door_silent", ""):
            break
        time.sleep(0.2)
    return reply, way


def same_from_both(service: Service, calls: dict) -> dict:
    """The replies to ``calls``, once each went the way it names and the worker alone gave the same reply."""
    def answer(call):
        """The reply, asked for again while a busy process could not count the failed saves in time and says so."""
        while write_intake_notice.UNKNOWN_LINE in (response := call()).text:
            time.sleep(0.2)
        return response

    def replies():
        return {name: (response.status_code, sorted(response.headers), CLOCK.sub("", response.text))
                for name, (_, call) in calls.items() for response in (answer(call),)}

    service.running(**ON)
    ways = {name: in_time(service, call)[1] for name, (_, call) in calls.items()}
    assert ways == {name: way for name, (way, _) in calls.items()}
    through_the_door = replies()
    service.running()
    assert service.door() == {"state": "off", "reason": "switch", "summary": service.door()["summary"]}
    for name, reply in replies().items():
        for by_the_worker, before in zip(reply, through_the_door[name], strict=True):
            assert by_the_worker == before, name
    return through_the_door


def test_a_page_read_through_the_door_is_the_workers_reply(service):
    """Catches a field, a redaction or a header that only one of the two processes adds, such as the notice of a
    failed save, and a caller who learns from the reply which of them answered."""
    service.running(**ON)
    service.post_mcp("add_plan_item", {"collection": "Planning/Roadmap", "item": "no object", "why": "x"}, service.owner)
    with closing(sqlite3.connect(service.state() / ".write-intake.sqlite")) as intake, intake:
        intake.execute("UPDATE intake SET told_at = told_at - ?", (write_intake_kept.GRACE_SECONDS + 1,))
    page = service.page
    ask = lambda **arguments: lambda: service.post_mcp("read_page", arguments, service.owner)  # noqa: E731
    replies = same_from_both(service, {
        "path": ("served", ask(page=page["path"])),
        "id": ("served", ask(page=page["id"], part="text")),
        "title": ("served", ask(page="Retry policy")),
        "a name that nothing holds": ("name_unresolved", ask(page="None")),
        "an id that nothing holds": ("refused", ask(page="evermatter://memory/12345678-90ab-4def-9234-567890abcdef")),
        "a body over the ingress's limit": ("", ask(page="x" * BODY_BYTES)),
        "REST": ("surface", lambda: service.post_rest("read_memory", {"path": page["path"]})),
    })
    assert "1 save failed; see review." in replies["path"][2]


def test_a_caller_who_is_not_the_owner_gets_the_workers_answer(service):
    """Catches a door that treats every signed-in caller as the owner."""
    service.running(**ON)
    remote = service.token(local=False)
    reply, way = service.through(
        lambda: service.mcp("read_page", {"page": service.page["path"]}, remote, local=False))
    assert way == "not_owner"
    assert reply["body"] == service.page["body"]


def test_a_change_of_policy_or_session_holds_from_the_next_call(service):
    """Catches a door that decides a release, or accepts a session, from what an earlier request left in it."""
    service.running(**ON)
    page = service.page["path"]
    ask_page = lambda: page_of(service, page)  # noqa: E731
    before, way = in_time(service, ask_page)
    assert way == "served"
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    folder = page.removeprefix("Knowledge Base/").rpartition("/")[0]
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
    assert asyncio.run(service.authority().revoke_bearer(bearer, reason="test"))
    assert service.through(ask) == (401, "not_dispatched")


def test_an_idle_door_holds_no_store_file(service):
    """Catches a door whose own connection makes every restore and takeover refuse while it runs."""
    service.running(**ON)
    assert read(service, service.page["path"])[1] == "served"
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
    expected, way = read(service, page)
    assert way == "served"
    with ThreadPoolExecutor(1) as caller:
        for victim, reason in (("door", "door_unreachable"), ("engine", "engine_exit")):
            with suspended(service.pid("engine")):
                waiting = caller.submit(read, service, page)
                time.sleep(0.3)
                os.kill(service.pid(victim), signal.SIGKILL)
                assert waiting.result(30) == (expected, reason)
            service.until(lambda: read(service, page) == (expected, "served"), 90)
        with suspended(service.pid("door")):
            assert read(service, page) == (expected, "door_silent")
            assert read(service, page) == (expected, ""), "a silent door is asked nothing until it answers a probe"
        service.until(lambda: read(service, page) == (expected, "served"), 90)


def test_a_new_worker_gets_a_new_door(service):
    """Catches a door that serves on under the lease of a worker that is gone."""
    service.running(**ON)
    expected, _ = read(service, service.page["path"])
    door, worker = service.pid("door"), service.pid("worker")
    os.kill(worker, signal.SIGKILL)
    service.until(lambda: service.pid("worker") not in (None, worker) and service.get("/health/ready").status_code == 200, 120)
    assert read(service, service.page["path"])[0] == expected
    service.until(lambda: read(service, service.page["path"]) == (expected, "served"), 90)
    assert service.pid("door") != door


def test_a_records_query_gets_the_workers_reply(service):
    """Catches a records query that the door answers wrongly or loses. It runs last on this vault: no other
    test here expects a collection."""
    service.running(**ON)
    ledger = {"collection": "Publications ledger"}
    query = lambda **more: lambda: service.post_mcp("query_records", {**ledger, **more}, service.owner)  # noqa: E731
    service.mcp("manage_memory", {"operation": "records.create", "arguments": {
        "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH, "scaffold": True,
        "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT.replace("strategy: markdown-items", "strategy: sqlite"),
        "why": "Track published entries"}}, service.owner)
    service.until(lambda: "error" not in result_of(query()())["structuredContent"], 60)
    service.mcp("add_record", {**ledger, "item": record_fixtures.ledger_item(), "why": "Log an entry"}, service.owner)
    service.until(lambda: "quarterly-note" in query()().text, 60)
    replies = same_from_both(service, {
        # The door sends no state for records yet, so the engine takes no such request.
        "MCP": ("bad_frame", query(columns=["slug"])),
        "REST": ("bad_frame", lambda: service.post_rest("record_memory", {"action": "query", **ledger})),
        "a page beside a collection": ("served", lambda: service.post_mcp(
            "read_page", {"page": service.page["path"]}, service.owner)),
    })
    assert "quarterly-note" in replies["MCP"][2] and "quarterly-note" in replies["REST"][2]


def test_receipts_from_both_processes_make_one_chain(tmp_path, built_engine):  # noqa: F811
    """Catches two processes that append at once and fork the receipt chain, or a redaction only one of them makes."""
    with store_mode_service(tmp_path, built_engine) as service:
        service.running(**ON)
        service.owner = service.token()
        page = created(service, "Deploy notes", f"Authorization: Bearer {SECRET}")["path"]
        before = service.door()["ingress"]["served"]
        with ThreadPoolExecutor(8) as callers:
            replies = list(callers.map(lambda _: page_of(service, page), range(24)))
        by_the_door = service.door()["ingress"]["served"] - before
        assert 0 < by_the_door < len(replies), "both processes answered, and so wrote receipts at the same time"
        assert all(reply == replies[0] for reply in replies) and SECRET not in str(replies[0])
        chain = service.run(
            "import json, os; from pathlib import Path; from evermatter.governance import receipts\n"
            "print(json.dumps(receipts.verify_chain(Path(os.environ['EVERMATTER_VAULT_PATH']))))")
        assert chain["valid"], chain
