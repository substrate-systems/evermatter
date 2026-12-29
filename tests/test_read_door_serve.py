"""The read door's own checks on the engine's reply (design D10), each against a change that lands mid-request.

The service tests in ``native/test_read_door_service.py`` cannot reach them: the engine leaves a vault with a policy to
the worker. Here the engine is a stand-in that answers with a page the worker read earlier, or with a records reply of
the test's own, then lets the change land.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from test_browse_listing_pages import _deny_unrelated_folder_to_owner
from test_read_door_on import on  # noqa: F401
from test_vault_store_availability import LEASE_ENV, _enter_store_mode
from test_vault_store_rederive import settle_to_the_end

from evermatter import (
    access,
    agenda,
    call_ledger,
    cli_ops,
    client_saves,
    commands,
    connected_sources,
    context_refs,
    find,
    foreground_priority,
    foreground_signal,
    freshness,
    listing_cache,
    memory_refs,
    page_names,
    read_door,
    read_door_control,
    read_door_release,
    read_door_serve,
    read_engine_client,
    read_gate,
    readiness,
    recall_canary,
    request_budget,
    reserved_paths,
    runtime_state,
    server,
    source_corrections,
    source_refresh,
    source_runs,
    source_schedule,
    working_set_heat,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.collection_store import connection
from evermatter.collection_store import runtime as collection_runtime
from evermatter.governance import (
    artifact_census,
    egress,
    lifecycle,
    principal,
    raw_protection,
    receipts,
)
from evermatter.governance import store as governance_store
from evermatter.read_door_process import DOOR
from evermatter.read_door_shadow import Read, Shadow

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

PAGE = "Knowledge Base/Notes/Unrelated/deploy.md"
OTHER = "Knowledge Base/Notes/Insights/deploy.md"
#: The redaction of this credential is what makes a receipt due.
TEXT = "---\ntype: insight\ntitle: Deploy\n---\n\n# Deploy\n\nAuthorization: Bearer " + "abcdef0123456789" * 3 + "\n"
SERVED = ("store", "instance", 7)
PAGE_REF = "evermatter://memory/00000000-0000-4000-8000-0000000000a1"


@pytest.fixture
def ask(vault, tmp_path, monkeypatch):
    """Ask the door one command, with an engine that answers ``reply`` and ``records``; ``meanwhile`` runs once the
    engine has read, ``before_append`` once the door has decided to release it. Gives the way, the reply and what each
    receipt step did. ``ask.frames`` holds what the engine was sent, and ``ask.attempts`` the attempts."""
    for page in (PAGE, OTHER):
        (vault / page).parent.mkdir(parents=True, exist_ok=True)
        (vault / page).write_text(TEXT, encoding="utf-8")
    (vault / "Knowledge Base/_Governance/scopes").mkdir(parents=True, exist_ok=True)
    (vault / "Knowledge Base/_Governance/rules").mkdir(exist_ok=True)
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: runtime)
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "on")
    monkeypatch.setenv("EVERMATTER_READ_DOOR_RECORD_MEMORY", "on")
    # A vault's first receipt creates the chain, which may take longer than the door waits for one.
    monkeypatch.setattr(read_door_serve, "RECEIPT_SECONDS", 60)
    read_gate.publish(vault, SERVED)
    client_saves.publish(vault, [])
    monkeypatch.setattr(DOOR, "link", SimpleNamespace(lease=read_gate.Lease(2, time.monotonic() + 60, SERVED[2])))
    ready = {command.name: command for command in commands.product_commands_for("mcp")}
    receipts, frames, attempts = [], [], []
    emit = egress.emit_boundary_receipt

    def fake_store_evidence(root, answer, **_):
        # These wire stand-ins have no Rust store. The real verifier's version and identity checks have their own tests.
        proof = read_door_release.Records()
        for record in answer.records:
            path = record["path"]
            proof.paths.add(path)
            if record.get("whole"):
                proof.whole.add(path)
            if identity := page_names.read_identity(root, path):
                proof.by_name[identity.id].add(path)
            if path == PAGE:
                proof.by_name[context_refs.stored(PAGE_REF)].add(path)
            if unit := record.get("unit"):
                proof.by_name[context_refs.stored(unit)].add(path)
        return proof

    monkeypatch.setattr(read_door_release, "read", fake_store_evidence)

    def asked(name, arguments, reply, records=(), meanwhile=lambda: None, before_append=lambda: None, spare=60,
              shadow=False, sampled=False, confirms=False, intents=(), refusal=None):
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            answer = reply(ready[name]) if callable(reply) else reply

            def request(_operation, args, **frame):
                frames.append({"args": args, **frame})
                meanwhile()
                if refusal is not None:
                    return read_engine_client.EngineReply("not_served", refusal, None)
                return read_engine_client.EngineReply(
                    "served", None, answer, records=list(records), intents=list(intents))

            def emitted(collector, **how):
                before_append()
                receipts.append(emit(collector, **how))

            monkeypatch.setattr(egress, "emit_boundary_receipt", emitted)
            monkeypatch.setattr(
                read_engine_client, "client", lambda: SimpleNamespace(hard_bound_ms=100, request=request))
            attempt = read_door.Attempt(
                started=time.monotonic() + spare, shadow=shadow, sampled=sampled, confirms=confirms)
            attempts.append(attempt)
            token = read_door.ATTEMPT.set(attempt)
            receipts.clear()
            try:
                return "served", read_door_serve.dispatch(ready[name], vault, **arguments), receipts
            except read_door_serve.Pass as passed:
                return passed.reason, None, receipts
            finally:
                read_door.ATTEMPT.reset(token)

    asked.frames, asked.attempts = frames, attempts
    return asked


def _workers_marks(vault, page, again=False, **options):
    """The marks of the worker's own read of a page, which a shadow asked for, once or ``again``."""
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    marks = []
    token, repeated = read_door._LEFT.set(marks), read_door._AGAIN.set(again)
    try:
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            writer_lease.invoke_command(command, vault, path=page, **options)
    except ValueError as refused:
        assert ("SECRET_BLOCKED" if options else "NOT_FOUND") in str(refused)
    finally:
        read_door._AGAIN.reset(repeated)
        read_door._LEFT.reset(token)
    return set(marks)


@pytest.fixture
def door(ask, vault):
    """Ask the door for a page, which the engine answers as the worker read it before."""
    return lambda page=PAGE, records=(), **steps: ask(
        "read_memory", {"path": page}, lambda command: command.leaf(vault, path=page), records or [{"path": page}], **steps)


def test_a_reply_of_the_engine_leaves_scrubbed_and_receipted(door):
    way, reply, receipts = door()
    assert way == "served" and "# Deploy" in str(reply) and "abcdef0123456789" not in str(reply)
    assert len(receipts) == 1


def test_an_engine_refusal_for_linked_pages_goes_back_to_the_worker(on, door, vault, monkeypatch):  # noqa: F811
    """Catches a page with stored links whose reply the caller gets without them, once the engine has refused it."""
    from test_read_door_on import mcp

    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.vault_store import relationships, write

    for name in LEASE_ENV:
        monkeypatch.delenv(name, raising=False)
    _enter_store_mode(vault)
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Link the two pages.",
            puts=(write.PagePut(PAGE, b"---\ntype: insight\ntitle: Ship\n---\n\n# Ship\n\n- [rule] Ship on Friday. ^ship\n"),),
            relationship_change=relationships.Change(
                actor="owner", identities=(relationships.UnitIdentity("ship", PAGE, "ship"),),
                added=(relationships.Relationship("ship-link", "ship", "supports", target_page_path=OTHER),),
            ),
        ))
        # The links are read only once the store has recorded the running parser.
        settle_to_the_end(vault, writer)
    way, reply, receipts = door(OTHER, refusal="link_page")
    assert (way, reply, receipts) == ("link_page", None, [])

    command = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    from_the_worker = []

    def engine(attempt):
        attempt.reason, refused, _ = door(OTHER, refusal="link_page")
        return refused

    def worker():
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            from_the_worker.append(writer_lease.invoke_command(command, vault, path=OTHER))
        return mcp(from_the_worker[-1])

    async def scenario():
        async with on:
            on.engine, on.worker = engine, worker
            worker()
            # `read` asserts that the caller gets this reply, whole.
            assert await on.read(gets=from_the_worker[0]) == "link_page"
            assert on.in_door == on.in_worker == ["read_page"]

    asyncio.run(scenario())
    incoming = from_the_worker[-1]["stored_links"]["incoming"]
    assert (incoming["total"], incoming["items"][0]["source_path"]) == (1, PAGE)


@pytest.mark.parametrize(("stop", "reason"), [
    (request_budget.ReadBudgetExhausted, "deadline"), (governance_store.GovernanceStoreBusy, "deadline"),
    (foreground_priority.BulkCancelled, "error"),
], ids=["time", "lock", "other"])
def test_a_read_that_is_stopped_in_the_door_is_listed_as_handed_back(ask, door, vault, monkeypatch, stop, reason):
    """Catches a read that ran out of its time after the engine answered, and that the status then leaves out like a request
    that never was a read of the door's: the door looks better than it is. None of these errors is an ``Exception``."""
    def stops(*_what, **_how):
        raise stop

    def late():
        monkeypatch.setattr(egress, "postfilter", stops)

    if reason == "error":
        with pytest.raises(stop):
            door(OTHER, meanwhile=late)
    else:
        assert door(OTHER, meanwhile=late)[0] == reason
    attempt = ask.attempts[-1]
    assert (attempt.served, attempt.reason) == (False, reason)
    never = read_door.Attempt()
    assert never.reason == "not_dispatched", "control: a request that no tool dispatched keeps its own reason"
    with closing(Shadow(vault)) as status:
        for read in (attempt, never):
            status.keep([Read("read_memory", reason=read.reason)], [])
        assert [line["reason"] for line in status.handed_back()] == [reason]
        assert status.summary()["read_memory"]["this_release"]["handed_back"] == {reason: {"count": 1, "share": 1.0}}


def test_a_served_read_leaves_the_rows_of_the_workers_own(ask, door, vault, tmp_path, monkeypatch):
    """Catches a log row that the worker drops, because the door's record of a read is not what the log takes."""
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    noted = []
    monkeypatch.setattr(working_set_heat, "note_selection", lambda _root, paths, reason, **_: noted.append((paths, reason)))
    # As the engine names them in its reply.
    assert door(intents=[
        {"kind": "query_log", "tool": "get", "read_path": PAGE, "frontmatter_only": False, "include_history": False},
        {"kind": "heat", "paths": [PAGE], "reason": "read"}])[0] == "served"
    # The stand-in for the engine took its reply from a read of the worker's.
    log = tmp_path / "logs/reads.jsonl"
    log.unlink()
    noted.clear()
    for intent in ask.attempts[-1].intents:
        read_door_control._record(vault, dict(intent))
    _workers_marks(vault, PAGE)
    doors, workers = (json.loads(line) for line in log.read_text(encoding="utf-8").splitlines())
    own_to_each = {"ts", "ts_utc", "request_id"}
    assert {k: v for k, v in doors.items() if k not in own_to_each} == {
        k: v for k, v in workers.items() if k not in own_to_each}
    assert noted == [([PAGE], "read")] * 2


@pytest.mark.parametrize("stored", (False, True), ids=("files", "store"))
def test_only_a_read_that_repeats_a_comparison_waits_for_the_titles(vault, monkeypatch, stored):
    """Catches a page whose links nobody can ever check, because each save makes the worker's table of titles old and the
    repeat comes before the next one. And a caller who waits for a table, and a repeat that waits for each of its parts."""
    page, linked = vault / PAGE, vault / OTHER
    shown = "\nSee [[Knowledge Base/Notes/Insights/deploy]] and ![[Knowledge Base/Evidence/Photos/bay.png]].\n"
    for path, text in ((page, TEXT + shown), (linked, TEXT)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if stored:
        monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
        _enter_store_mode(vault)
    name = "await_store_title_resolver" if stored else "await_query_resolver_build"
    waits, wait = [], getattr(find, name)
    monkeypatch.setattr(find, name, lambda root, seconds: waits.append(seconds) or wait(root, seconds))
    monkeypatch.setattr(find, "_schedule_query_resolver_rebuild", lambda root, optional=True, schedule=find._schedule_query_resolver_rebuild:
                        None if optional else schedule(root, optional=False))
    cold = read_door.mark({"kind": read_door.COLD_TITLES})
    find._RESOLVER_CACHE.clear()
    assert cold in _workers_marks(vault, PAGE) and waits == [], "control: there is no table, and the caller does not wait"
    monkeypatch.setattr(find, name, lambda root, seconds: waits.append(seconds))
    assert cold in _workers_marks(vault, PAGE, again=True) and waits == [find.COMPARED_TITLES_SECONDS], "one wait for both parts"
    monkeypatch.setattr(find, name, wait)
    assert cold not in _workers_marks(vault, PAGE, again=True)


@pytest.mark.parametrize("stored", (False, True), ids=("files", "store"))
def test_only_a_recall_that_repeats_a_comparison_waits_for_the_titles_and_then_has_its_own_time(vault, monkeypatch, stored):
    """Catches a wrong recall that nobody ever judges, because each save makes the worker's table of titles old and the second
    read comes before the next one. And a caller who waits for a table, and a wait that takes the recall's own time."""
    page = vault / PAGE
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(TEXT, encoding="utf-8")
    if stored:
        monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
        _enter_store_mode(vault)
    else:
        freshness.rebaseline(vault)  # a table is current only where the watcher keeps the list of files
    waits, wait = [], find.await_query_resolver_build
    monkeypatch.setattr(find, "await_query_resolver_build", lambda root, seconds: waits.append(
        (seconds, request_budget.current())) or wait(root, seconds))
    monkeypatch.setattr(find, "_schedule_query_resolver_rebuild", lambda root, optional=True, schedule=find._schedule_query_resolver_rebuild:
                        None if optional else schedule(root, optional=False))
    find._RESOLVER_CACHE.clear()

    def recall(again):
        """Whether the table is there afterwards, and whether the recall says how long it waited for it."""
        marks = []
        token, left = read_door._AGAIN.set(again), read_door._LEFT.set(marks)
        try:
            with principal.request_scope(principal.owner_principal(surface="mcp")):
                commands.op_activate_context(vault, turn="How do we deploy?")
        finally:
            read_door._LEFT.reset(left)
            read_door._AGAIN.reset(token)
        return (find.borrow_query_resolver(vault, schedule_rebuild=False) is not None,
                any(mark.startswith(read_door.WAITED) for mark in marks))

    assert (recall(b""), waits) == ((False, False), []), "a caller's own recall"
    assert (recall(b"anew"), waits) == ((True, True), [(find.COMPARED_TITLES_SECONDS, None)]), "the second read of a pair"
    assert recall(b"again") == (True, False) and len(waits) == 1, "the table is there"


def test_any_reader_that_borrows_no_current_table_of_titles_tells_the_shadow_once(vault, monkeypatch):
    """Catches a right recall of the engine that counts as wrong, because a part of the worker's recall went without the
    titles and nobody had told that part to say so."""
    freshness.rebaseline(vault)
    monkeypatch.setattr(find, "_schedule_query_resolver_rebuild", lambda root, optional=True, schedule=find._schedule_query_resolver_rebuild:
                        None if optional else schedule(root, optional=False))
    find._RESOLVER_CACHE.clear()

    def marks():
        found = []
        token = read_door._LEFT.set(found)
        try:
            for schedule in (True, False):
                find.borrow_query_resolver(vault, schedule_rebuild=schedule)
        finally:
            read_door._LEFT.reset(token)
        return found

    assert marks() == [read_door.mark({"kind": read_door.COLD_LEADS})]
    assert find.await_query_resolver_build(vault, 60) is not None and marks() == []


@pytest.mark.parametrize("again", [b"", b"anew"], ids=["a-callers-own", "the-second-read"])
def test_a_recall_that_nobody_waits_for_has_the_time_of_a_whole_request(vault, monkeypatch, again):
    """Catches a recall that nobody ever judges, because the worker cuts it short each time and its second read has no more
    time than its first. And a caller who waits longer than the time that is set for a recall."""
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    monkeypatch.setenv(request_budget.ACTIVATION_BUDGET_ENV_VAR, "2")
    had, prepare = [], agenda.prepare
    monkeypatch.setattr(agenda, "prepare", lambda *args: had.append(request_budget.current().seconds) or prepare(*args))
    whole = request_budget.budget_seconds()
    for bound in (None, request_budget.RequestBudget(seconds=whole)):  # as over REST, and as over MCP
        token, budget = read_door._AGAIN.set(again), request_budget.set_current(bound)
        try:
            with principal.request_scope(principal.owner_principal(surface="mcp")):
                commands.op_activate_context(vault, turn="How do we deploy?")
        finally:
            request_budget.reset_current(budget)
            read_door._AGAIN.reset(token)
    assert had == pytest.approx([whole, whole] if again else [request_budget.ACTIVATION_DOOR_BUDGET_SECONDS, 2.0])


def test_a_read_that_only_the_shadow_repeats_leaves_no_sign_of_use(vault, tmp_path, monkeypatch):
    """Catches a comparison that makes a page look read more often than its owner read it."""
    page = vault / PAGE
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(TEXT, encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    for switch in ("QUERY_LOG", "CALL_LEDGER"):
        monkeypatch.delenv(f"EVERMATTER_DISABLE_{switch}", raising=False)
    monkeypatch.setattr(working_set_heat, "disabled", lambda: False)
    used = []
    monkeypatch.setattr(working_set_heat, "append", lambda _root, events: used.append([event.path for event in events]))
    monkeypatch.setattr(working_set_heat, "_released", lambda _root, _rel: True)
    log = tmp_path / "logs/reads.jsonl"

    first = _workers_marks(vault, PAGE)
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1 and used == [[PAGE]]
    assert _workers_marks(vault, PAGE, again=True) == first, "the door compares the same marks"
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1 and used == [[PAGE]]

    call_ledger.reset_chain_cache()
    call = {"tool": "read_page", "outcome": "ok", "duration_ms": 1.0, "total_ms": 1.0, "error_code": None, "arguments": {}}
    server._record_ledger_row(request_id="asked", **call)
    token = read_door._AGAIN.set(True)
    try:
        server._record_ledger_row(request_id="repeated", **call)
    finally:
        read_door._AGAIN.reset(token)
        call_ledger.reset_chain_cache()
    rows = [json.loads(line) for line in (tmp_path / "ledger/ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {row["request_id"]: row["client_name"] for row in rows} == {
        "asked": None, "repeated": recall_canary.CANARY_CLIENT_NAME}


def test_a_shadowed_read_runs_the_whole_flow_and_leaves_no_receipt(ask, door, vault, monkeypatch):
    """Catches a receipt for a reply that never left, one that the shadow does not compare, and a command in shadow
    that the door answers."""
    def written():
        logs = (vault / "Knowledge Base/_Governance").glob("events/*/*.jsonl")
        return [json.loads(line) for log in logs for line in log.read_text(encoding="utf-8").splitlines()]

    door()
    (kept,) = written()
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "shadow")
    way, reply, _ = door(shadow=True)
    assert way == "served" and "abcdef0123456789" not in str(reply)
    assert written() == [kept]
    attempt = ask.attempts[-1]
    (noted,) = (intent for intent in attempt.intents if intent["kind"] == "receipt")
    assert noted["event"] == kept["event_type"] and noted["payload"].items() <= kept.items()
    assert list(attempt.timings) == ["call", "place", "frame", "engine", "filter", "receipt"]
    assert door()[0] == "not_a_read"


def test_a_served_read_that_is_compared_afterwards_leaves_its_receipt_and_notes_what_a_shadow_notes(ask, door, vault):
    """Catches a sampled reply that leaves without a receipt, and one whose comparison never sees the receipt or what
    the filter took out."""
    way, reply, _ = door(sampled=True)
    assert way == "served" and "abcdef0123456789" not in str(reply)
    logs = (vault / "Knowledge Base/_Governance").glob("events/*/*.jsonl")
    (kept,) = [json.loads(line) for log in logs for line in log.read_text(encoding="utf-8").splitlines()]
    (noted,) = (intent for intent in ask.attempts[-1].intents if intent["kind"] == "receipt")
    assert noted["event"] == kept["event_type"] and noted["payload"].items() <= kept.items()
    assert list(ask.attempts[-1].kept_back.values()) == ["filtered $.body"]
    assert door()[0] == "served"
    assert not [intent for intent in ask.attempts[-1].intents if intent["kind"] == "receipt"], "nobody compares that one"


def test_the_door_and_the_worker_mark_alike_what_each_kept_back(ask, door, vault, monkeypatch):
    """Catches a hand-back that hides a page or a credential which only one of them keeps back, and one that both keep
    back and that blocks a switch all the same."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "shadow")
    assert door(shadow=True)[0] == "served"
    scrubbed, shown = ask.attempts[-1].kept_back, _workers_marks(vault, PAGE)
    assert list(scrubbed.values()) == ["filtered $.body"] and scrubbed.keys() < shown
    # A whole file that shows its secret only as it is stored: the worker refuses the read before it filters anything.
    way, _, receipts = ask("read_memory", {"path": PAGE, "include_raw": True},
                           lambda command: {**command.leaf(vault, path=PAGE), "content": "# Deploy\n"},
                           [{"path": PAGE, "fragment": TEXT}], shadow=True)
    blocked = ask.attempts[-1].kept_back
    assert (way, receipts, list(blocked.values())) == ("scrubbed", [], ["withheld $.content"])
    assert blocked.keys() <= _workers_marks(vault, PAGE, include_raw=True) and not blocked.keys() & shown
    assert door(shadow=True, meanwhile=lambda: _deny_unrelated_folder_to_owner(vault))[0] == "withheld"
    withheld = ask.attempts[-1].kept_back
    assert list(withheld.values()) == ["withheld $.records[]"] and not withheld.keys() & shown
    assert withheld.keys() <= _workers_marks(vault, PAGE)


def test_a_page_withheld_while_the_engine_read_it_does_not_leave(door, vault):
    """Catches a door that trusts the governance the engine was told, or a policy it loaded for an earlier request."""
    assert door()[0] == "served"
    way, _, receipts = door(meanwhile=lambda: _deny_unrelated_folder_to_owner(vault))
    assert way == "withheld" and receipts == []


def test_a_reply_longer_than_a_shadow_compares_leaves_no_receipt(door, monkeypatch):
    """Catches a door that serves what nobody could judge, and a receipt for a reply that the worker sends instead."""
    assert door()[0] == "served"
    monkeypatch.setattr(read_door, "REPLY_BYTES", 300)
    assert door() == ("reply_too_large", None, [])


def test_a_link_to_a_replaced_source_leaves_the_page_to_the_worker(ask, vault):
    """Catches the title of a replaced Source in a link, where Python leaves the link as it is stored."""
    source = "00000000-0000-4000-8000-0000000000d1"
    (vault / OTHER).write_text(TEXT.replace("type: insight\n", f"type: insight\nexomem_id: {source}\n"), encoding="utf-8")
    read = ("read_memory", {"path": PAGE}, lambda command: command.leaf(vault, path=PAGE), [{"path": PAGE}, {"path": OTHER}])
    assert ask(*read)[0] == "served"
    receipts = source_corrections.receipt_root(vault)
    receipts.mkdir(parents=True)
    # The name of a receipt says which Source is replaced, also when its content cannot be read.
    (receipts / f"{source}.json").write_text("", encoding="utf-8")

    way, _reply, disclosed = ask(*read, shadow=True)
    assert way == "links_to_replaced" and disclosed == []
    kept_back = ask.attempts[-1].kept_back
    assert list(kept_back.values()) == ["withheld $.records[]"], "the engine sent what Python would not have shown"
    assert not kept_back.keys() & _workers_marks(vault, PAGE)


def replaces_a_source(vault, number=1):
    """What a correction leaves behind: a receipt that names the Source which another one replaced."""
    receipts = source_corrections.receipt_root(vault)
    receipts.mkdir(parents=True, exist_ok=True)
    (receipts / f"00000000-0000-4000-8000-0000000000e{number}.json").write_text("", encoding="utf-8")


def test_a_source_that_is_replaced_while_the_door_answers_holds_the_reply_back(ask, door, vault):
    """Catches a reply that names or quotes a Source which was replaced after the engine had read which ones are, also
    when the correction lands while the receipt waits, and one that a correction of long ago holds back for good."""
    rows = {"collection_id": CID, "rows": [], "truncated": False}
    for number, asked in enumerate((door, lambda **steps: ask("record_memory", QUERY, rows, **steps)), 1):
        assert asked()[0] == "served"
        assert asked(meanwhile=lambda number=number: replaces_a_source(vault, number))[::2] == ("corrections_moved", [])
        assert asked()[0] == "served", "control: the receipt itself does not hold this reply back"
    assert door(before_append=lambda: replaces_a_source(vault, 3))[::2] == ("corrections_moved", [])


def test_the_ids_alone_tell_of_a_receipt_that_landed_within_one_tick_of_the_clock(vault):
    """Catches a correction that the times of the folder do not show, because the file system's clock had not moved."""
    assert source_corrections.receipts_stamp(vault) == (None, frozenset())
    replaces_a_source(vault, 1)
    before = source_corrections.receipts_stamp(vault)
    assert source_corrections.receipts_stamp(vault) == before
    replaces_a_source(vault, 2)
    assert len(source_corrections.receipts_stamp(vault)[1] - before[1]) == 1


def test_a_page_with_links_is_decided_over_one_opened_store(ask, vault, monkeypatch):
    """Catches a filter that opens the store once for each page that a page links, which a page with twenty links does
    not finish in time, and a linked page that is withheld and whose title leaves in a link."""
    for name in LEASE_ENV:
        monkeypatch.delenv(name, raising=False)
    _enter_store_mode(vault)
    opened, counting = [], []
    reader = connection.store_reader
    monkeypatch.setattr(connection, "store_reader", lambda *args, **how: (opened.extend(counting), reader(*args, **how))[1])

    def way(linked, change=lambda: None):
        opened.clear()
        found = ask("read_memory", {"path": OTHER}, lambda command: command.leaf(vault, path=OTHER),
                    [{"path": path} for path in (OTHER, *linked)],
                    meanwhile=lambda: (change(), counting.append(1)), before_append=counting.clear)[0]
        counting.clear()
        return found, len(opened)

    pages = [path.relative_to(vault).as_posix() for path in (vault / "Knowledge Base/Notes").rglob("*.md")]
    assert len(pages) > 3 and way([]) == way(pages) == ("served", 1)
    assert way([PAGE], lambda: _deny_unrelated_folder_to_owner(vault))[0] == "withheld"


def test_a_copy_takes_no_place_of_a_caller(door):
    """Catches a slow copy, for which nobody waits, that sends a caller to the worker."""
    seen = []

    def callers(left):
        if left:
            seen.append(door(meanwhile=lambda: callers(left - 1))[0])

    def meanwhile():
        seen.append(door(shadow=True)[0])
        callers(read_door.SLOTS)

    assert door(shadow=True, meanwhile=meanwhile)[0] == "served"
    assert seen == ["slots", *["served"] * read_door.SLOTS]


def test_a_read_that_finds_every_place_taken_gets_the_next_one(door, monkeypatch):
    """Catches a read that goes to the worker, which needs seconds, because it came some milliseconds too early."""
    monkeypatch.setattr(read_door_serve, "_places", places := read_door_serve._Places(1))
    monkeypatch.setattr(read_door_serve, "PLACE_MS", 30_000)
    ways = []
    waits = threading.Thread(target=lambda: ways.append(door()[0]))

    def meanwhile():
        if waits.ident is None:
            waits.start()
            until = time.monotonic() + 10
            while not places._waiting and not ways and time.monotonic() < until:
                time.sleep(0.01)

    assert door(meanwhile=meanwhile)[0] == "served"
    waits.join(30)
    assert ways == ["served"]
    monkeypatch.setattr(read_door_serve, "PLACE_MS", 20)
    assert door(meanwhile=lambda: ways.append(door()[0]))[0] == "served"
    assert ways[1:] == ["slots"], "and it waits no longer than that for a read that hangs"


def test_a_wait_for_a_place_leaves_the_engine_its_time():
    """Catches a read that waits for a place until nothing is left to ask the engine with, so that its caller waits for
    both, and a hook that waits although it has less than half a second in all."""
    def waits(command, copy=False, **how):
        attempt = read_door.Attempt(command=command, **how)
        return round(read_door_serve._place_ms(attempt, copy=copy), -2)

    now = time.monotonic()
    assert waits("read_memory") == read_door.BUDGET_MS - read_door_serve.kept_ms("read_memory") - read_door_serve.ENGINE_MS
    assert waits("ask_memory") == read_door_serve.PLACE_MS
    assert waits("read_memory", started=now - 0.5) < 0 and waits(read_door.RECALL_REST) < 0
    assert waits("read_memory", copy=True, shadow=True) == 0
    assert waits("read_memory", copy=True, shadow=True, confirms=True) == read_door.COPY_MS


def test_the_place_goes_to_the_one_that_waited_longest_and_can_take_it():
    """Catches a search that holds up the page reads behind it, a read that a later one overtakes, and a free place that
    nobody is told of."""
    places = read_door_serve._Places(2)
    order, all_wait = [], threading.Event()

    def wait(name, long):
        order.append((name, places.take(long=long, copy=False, wait_s=30)))

    assert places.take(long=True, copy=False) and places.take(long=False, copy=False)
    assert not places.take(long=False, copy=False)
    threads = []
    for number, (name, long) in enumerate((("search", True), ("page", False), ("later page", False)), start=1):
        threads.append(threading.Thread(target=wait, args=(name, long)))
        threads[-1].start()
        until = time.monotonic() + 10
        while len(places._waiting) < number and time.monotonic() < until:
            all_wait.wait(0.005)
    for gave_back, got in ((False, "page"), (False, "later page"), (True, "search")):
        places.give_back(long=gave_back, copy=False)
        until = time.monotonic() + 10
        while (not order or order[-1][0] != got) and time.monotonic() < until:
            all_wait.wait(0.005)
        assert order[-1] == (got, True)
    for thread in threads:
        thread.join(30)
    # Both at once: the first one that wakes tells the second one of the other place.
    order.clear()
    threads = [threading.Thread(target=wait, args=(name, False)) for name in ("one", "other")]
    for number, thread in enumerate(threads, start=1):
        thread.start()
        until = time.monotonic() + 10
        while len(places._waiting) < number and time.monotonic() < until:
            all_wait.wait(0.005)
    with places._changed:
        places.give_back(long=True, copy=False)
        places.give_back(long=False, copy=False)
    for thread in threads:
        thread.join(30)
    assert sorted(order) == [("one", True), ("other", True)]


def test_the_second_look_at_a_wrong_reply_waits_for_a_place_that_no_copy_takes(door):
    """Catches a busy door that gives the second look no place, so that a command that gave a wrong reply stays on."""
    seen, ways = [], []
    # The time that it waited is no time of its read.
    looking = threading.Thread(target=lambda: ways.append(door(shadow=True, confirms=True, spare=-60)[0]))

    def meanwhile():
        if not seen:
            seen.append(None)
            looking.start()
            until = time.monotonic() + 10
            while not read_door_serve._places._waiting and time.monotonic() < until:
                time.sleep(0.01)
            seen.extend((door(shadow=True)[0], door()[0], list(ways)))

    assert door(shadow=True, meanwhile=meanwhile)[0] == "served"
    looking.join(30)
    assert (seen[1:], ways) == (["slots", "served", []], ["served"])
    assert door(shadow=True, meanwhile=lambda: seen.append(door()[0]))[0] == seen[-1] == "served", "both are free again"


def test_the_steps_of_one_read_share_a_reader_that_closes_with_the_read(ask, door, vault, monkeypatch):
    """Catches a door that opens the store again for each step of a read, which costs more than the read itself, and a
    reader that outlives the read and keeps the store's writer from closing its log."""
    for name in LEASE_ENV:
        monkeypatch.delenv(name, raising=False)
    _enter_store_mode(vault)
    path, lent = connection.store_path(vault), []

    def step():
        with connection.store_reader(path, collection_runtime.reader_pool(vault, path)) as reader:
            lent.append(reader)
            return reader.execute("SELECT count(*) FROM store_meta").fetchone()[0]

    with connection.open_writer(path, lease_check=lambda: True) as handle:
        def commit():
            before = step()
            with handle.transaction() as tx:
                tx.execute("INSERT INTO store_meta(key, value) VALUES ('a_later_commit', '1')")
            assert step() == before + 1, "a later step sees the store as an earlier one did"

        assert door(OTHER, meanwhile=commit)[0] == "served"
    assert len(lent) == 2 and lent[0] is lent[1]
    with pytest.raises(sqlite3.ProgrammingError):
        lent[0].execute("SELECT 1")
    assert collection_runtime.reader_pool(vault, path) is None


@pytest.mark.parametrize(("listing", "sees"), [
    ("warmed", False), ("walks", True), ("unfinished", True), ("none", True), ("busy", True), (None, True)],
    ids=["control: kept", "walks", "unfinished", "none", "busy", "unknown"])
def test_a_door_trusts_the_times_of_folders_only_where_the_engine_does(door, vault, monkeypatch, listing, sees):
    """Catches a door that misses a new file on a file system that does not move the times of its folder."""
    monkeypatch.setattr(DOOR, "listing", listing)
    monkeypatch.setattr(listing_cache, "_CENSUS_RACY_NS", -10**18)
    monkeypatch.setattr(listing_cache, "_directory_stamp", lambda _folder: (1, 1, 1, 1))
    known = []

    def look():
        known.append(bool(artifact_census.vault_listing(vault).files_named("late-arrival.md")))

    assert door(meanwhile=look)[0] == "served"
    (vault / PAGE).with_name("late-arrival.md").write_text(TEXT, encoding="utf-8")
    assert door(meanwhile=look)[0] == "served"
    assert known == [False, sees]


@pytest.mark.parametrize("listing", ["warmed", "walks"])
def test_a_door_keeps_no_decision_for_the_next_read(door, monkeypatch, listing):
    """Catches a page that leaves by what the door decided for an earlier read. A save clears those in the worker alone."""
    monkeypatch.setattr(DOOR, "listing", listing)
    monkeypatch.setitem(egress._DECISION_MEMO, "of an earlier read", None)
    kept = []
    assert door(meanwhile=lambda: kept.append("of an earlier read" in egress._DECISION_MEMO))[0] == "served"
    assert kept == [False]


def test_a_file_that_comes_moves_or_goes_between_two_reads_is_known_to_the_later_one(door, vault, monkeypatch):
    """Catches a door that decides a read by the vault's file names as an earlier read listed them."""
    monkeypatch.setattr(DOOR, "listing", "warmed")
    late, moved = ((vault / PAGE).with_name(name) for name in ("late-arrival.md", "moved-arrival.md"))
    known = []

    def look():
        census = {path for paths in artifact_census.request_census(vault).base.by_name.values() for path in paths}
        listing = artifact_census.vault_listing(vault)
        known.append([(file.relative_to(vault).as_posix() in census, bool(listing.files_named(file.name)))
                      for file in (late, moved)])

    for change in (lambda: None, lambda: late.write_text(TEXT, encoding="utf-8"), lambda: late.rename(moved), moved.unlink):
        change()
        assert door(meanwhile=look)[0] == "served"
    gone, there = (False, False), (True, True)
    assert known == [[gone, gone], [there, gone], [gone, there], [gone, gone]]


def test_a_door_that_warms_up_knows_the_private_files(ask, door, vault, monkeypatch):
    """Catches a first read that walks the whole vault for them, which takes longer than its caller waits."""
    assert door()[0] == "served"
    reserved_paths.invalidate_identity_catalogue(vault)
    monkeypatch.setenv("EVERMATTER_READ_DOOR_RECORD_MEMORY", "off")
    monkeypatch.setattr(vault_module, "resolve_vault", lambda: vault)
    monkeypatch.setattr(read_engine_client, "client", lambda: SimpleNamespace(
        hard_bound_ms=100, listing=lambda: "kept",
        request=lambda *_asked, **_frame: read_engine_client.EngineReply("not_served", "refused")))
    read_door_serve.prime()
    assert reserved_paths.identity_catalogue_ready(vault), "no rehearsal reaches the release, which would list them too"


def test_a_rehearsal_is_no_person_at_work(door, vault, monkeypatch):
    """Catches a door that nobody asks and that tells the service of a request each minute, so that the work that waits for
    a quiet minute never starts."""
    runtime, working = runtime_state.worker_directory(), []

    def look(*_asked, **_frame):
        working.append(foreground_signal.active(vault, runtime))
        return read_engine_client.EngineReply("not_served", "refused")

    assert door(meanwhile=look)[0] == "served" and working == [True]
    ended = foreground_signal._path(vault, runtime, create=False).stat().st_mtime_ns
    monkeypatch.setattr(vault_module, "resolve_vault", lambda: vault)
    monkeypatch.setattr(read_engine_client, "client", lambda: SimpleNamespace(hard_bound_ms=100, request=look))
    read_door_serve.rehearse_again()
    assert working == [True, False, False], "one rehearsal for each command"
    assert foreground_signal._path(vault, runtime, create=False).stat().st_mtime_ns == ended


@pytest.mark.parametrize(("before", "says", "reads", "after"), [
    ("unfinished", "kept", 1, "warmed"), ("none", "unfinished", 1, "unfinished"), (None, "kept", 1, "warmed"),
    ("warmed", "none", 0, "warmed"), ("walks", "walks", 0, "walks"), ("walks", "none", 1, "none")])
def test_a_rehearsal_goes_on_with_a_listing_that_was_not_finished_at_the_start(
    door, vault, monkeypatch, before, says, reads, after,
):
    """Catches a door that lists the whole vault for each read until it ends, because its engine was late at the start or
    the system refused it once. Also catches one that keeps callers waiting for read after read of its own."""
    assert door()[0] == "served"
    monkeypatch.setattr(DOOR, "listing", before)
    monkeypatch.setattr(vault_module, "resolve_vault", lambda: vault)
    monkeypatch.setattr(read_engine_client, "client", lambda: SimpleNamespace(listing=lambda: says))
    asked = []
    monkeypatch.setattr(read_door_serve, "_rehearse", lambda _name, arguments: (
        asked.append(arguments), read_door_serve.Pass("deadline")))
    read_door_serve.rehearse_again()
    assert DOOR.listing == after
    assert sum(arguments is read_door_serve._NO_PAGE for arguments in asked) == reads


def test_a_door_that_warms_up_records_no_release(ask, door, vault, monkeypatch):
    """Catches a receipt, for a page that nobody asked for, at every start of the door."""
    way, _, receipts = door()
    assert way == "served"
    monkeypatch.setenv("EVERMATTER_READ_DOOR_RECORD_MEMORY", "off")
    receipts.clear()
    ask.frames.clear()
    monkeypatch.setattr(vault_module, "resolve_vault", lambda: vault)
    monkeypatch.setattr(read_door, "BUDGET_MS", 60_000)  # a rehearsal that runs out of time asks the engine nothing
    read_door_serve.prime()
    assert receipts == []
    assert [sorted(frame["state"]) for frame in ask.frames] == [["read"]]
    read_door_serve.rehearse_again()
    assert receipts == [] and len(ask.frames) == 2


@pytest.mark.parametrize(("reasons", "engine_says", "told"), [
    (["deadline", "deadline", "name_unresolved"], ["none", "unfinished", "unfinished", "kept"], "warmed"),
    (["deadline"] * 5, ["none", *["unfinished"] * 5], "unfinished"),
    (["name_unresolved"], ["none", "unfinished"], "unfinished"),
    (["deadline"], ["none", "walks", "walks"], "walks"),
    ([], ["walks", "walks"], "walks"),
    (["governance"], ["none", "none"], "none"),
], ids=["ends", "never ends", "ended by a folder", "refused by the system", "refused before", "no read may be answered"])
def test_a_door_that_warms_up_has_the_folders_listed(ask, vault, monkeypatch, reasons, engine_says, told):
    """Catches a start of the door without the listing, one that asks for it without end, and one that has an engine
    without a listing walk the vault for each try."""
    says, left, reads = iter(engine_says), iter(reasons), []

    def request(_operation, args, *, rehearsal, **_frame):
        assert rehearsal, "the engine's status counts what nobody asked for"
        if args["page"].startswith("evermatter://"):
            return read_engine_client.EngineReply("not_served", "refused")
        reads.append(args["page"])
        return read_engine_client.EngineReply("not_served", next(left))

    monkeypatch.setattr(read_engine_client, "client", lambda: SimpleNamespace(
        hard_bound_ms=100, request=request, listing=lambda: next(says)))
    monkeypatch.setattr(egress, "emit_boundary_receipt", lambda *_, **__: pytest.fail("a receipt for nobody"))
    monkeypatch.setenv("EVERMATTER_READ_DOOR_RECORD_MEMORY", "off")
    monkeypatch.setattr(vault_module, "resolve_vault", lambda: vault)
    monkeypatch.setattr(read_door, "BUDGET_MS", 60_000)
    assert read_door_serve.prime() == told
    assert len(reads) == len(reasons) and list(says) == []


def test_a_page_that_is_only_counted_holds_the_read_back_once_it_is_withheld(ask, vault):
    """Catches a read that says how many pages cite this one, and counts one that the caller may no longer see. No record
    names that page. The page that was read may still leave, so only the comparison of the governance can hold it back."""
    asked = ("read_memory", {"path": OTHER},
             {"path": OTHER, "body": "# Deploy", "cited_by": {"state": "ready", "items": [], "count": 7}}, [{"path": OTHER}])
    assert ask(*asked)[0] == "served"
    assert ask(*asked, meanwhile=lambda: _deny_unrelated_folder_to_owner(vault))[::2] == ("governance_moved", [])
    assert ask(*asked)[0] == "served", "control: the page that it shows is not withheld"


def test_an_owner_whose_session_ends_while_the_door_answers_gets_no_reply(door, vault, monkeypatch):
    """Catches a reply that was read for an owner from whom nothing is withheld, and leaves for one who has rules now."""
    _deny_unrelated_folder_to_owner(vault)  # A policy is what makes the released page's own receipt due.
    assert door(OTHER)[0] == "served"
    ends = lambda: monkeypatch.setattr(raw_protection, "has_unrestricted_access", lambda *_who, **_how: False)  # noqa: E731
    assert door(OTHER, before_append=ends)[::2] == ("governance_moved", [])


def test_a_receipt_of_the_door_says_what_the_workers_says(door, vault):
    """Catches a receipt that says less of the page than the worker's. A comparison of the two reads then finds that they
    differ, and the door gives the command back to the worker."""
    _deny_unrelated_folder_to_owner(vault)  # A policy is what makes the released page's own receipt due.
    source = "00000000-0000-4000-8000-0000000000f1"
    (vault / OTHER).write_text(TEXT.replace("type: insight\n", f"type: insight\nexomem_id: {source}\n"), encoding="utf-8")
    assert door(OTHER, records=[{"path": OTHER, "unit": memory_refs.memory_ref(source)}])[0] == "served"
    _workers_marks(vault, OTHER)
    logs = (vault / "Knowledge Base/_Governance").glob("events/*/*.jsonl")
    events = [json.loads(line) for log in logs for line in log.read_text(encoding="utf-8").splitlines()]
    by_the_door, by_the_worker = (event["outcomes"] for event in events if event["event_type"] == "disclosure")
    assert by_the_door == by_the_worker and by_the_worker[0]["ref"].endswith(source)


def _exclude_unrelated_folder(vault):
    access.access_config_path(vault).write_text("excluded: [Notes/Unrelated]\n", encoding="utf-8")


def _shorten_unrelated_folder_for_owner(vault):
    _deny_unrelated_folder_to_owner(vault)
    rule = vault / "Knowledge Base/_Governance/rules/unrelated-owner.yaml"
    rule.write_text(rule.read_text(encoding="utf-8").replace("ceiling: 0", f"ceiling: {egress.RELEASE_FLOOR}"), encoding="utf-8")


@pytest.mark.parametrize("stored", [False, True], ids=["files", "store"])
@pytest.mark.parametrize(("rule", "closes"), [
    (None, False), (_exclude_unrelated_folder, True), (_deny_unrelated_folder_to_owner, True),
    (_shorten_unrelated_folder_for_owner, False),
], ids=["no rule", "access file", "policy", "lower policy"])
@pytest.mark.usefixtures("ask")
def test_pages_that_are_decided_together_leave_as_each_does_alone(vault, monkeypatch, rule, closes, stored):
    """Catches a page that leaves because many are decided at once, and one that is held back for the same reason."""
    folder = "Knowledge Base/Notes/Insights"
    (vault / folder / "deleted.md").write_text(TEXT, encoding="utf-8")
    pages = [path.relative_to(vault).as_posix() for path in (vault / "Knowledge Base/Notes").rglob("*.md")]
    if stored:
        for name in LEASE_ENV:
            monkeypatch.delenv(name, raising=False)
        _enter_store_mode(vault)
    if rule:
        rule(vault)
    monkeypatch.setattr(lifecycle, "tombstone_snapshot", lambda _root: lifecycle.TombstoneSnapshot(
        frozenset({f"{folder}/deleted.md"}), "one page"))
    read_door_serve._forget(vault)
    paths = [*pages, f"{folder}/missing.md"]
    with principal.request_scope(principal.owner_principal(surface="mcp")), read_door_serve._page_view(vault):
        who = principal.effective_principal()
        levels = [egress.release_level_for(vault, path, principal=who, record=False) for path in paths]
        alone = [path for path, level in zip(paths, levels, strict=True) if level is None or level < egress.RELEASE_FLOOR]
        attempt = read_door.Attempt(started=time.monotonic() + 60)
        together = read_door_serve._withheld(attempt, vault, paths, whole=False)
    assert together == alone
    assert f"{folder}/deleted.md" in alone and OTHER not in alone and (PAGE in alone) is closes


@pytest.mark.parametrize("ends", ["never", "release", "replaced"])
def test_a_page_that_many_pages_link_is_decided_in_parts_while_there_is_time(ask, vault, monkeypatch, ends):
    """Catches a door that decides the linking pages one by one, and one that still decides them for a caller whom the
    worker answers by then."""
    linking = [f"Knowledge Base/Notes/Insights/linking-{number}.md" for number in range(120)]
    for path in linking:
        (vault / path).write_text(TEXT, encoding="utf-8")
    replaces_a_source(vault)
    asked, spent = {"release": [], "replaced": []}, []

    def noted(step, work, what):
        def step_of_the_door(*args, **how):
            asked[step].append(what(args))
            spent.extend([step] * (step == ends))
            return work(*args, **how)
        return step_of_the_door

    monkeypatch.setattr(egress, "release_among", noted("release", egress.release_among, lambda args: len(args[1])))
    monkeypatch.setattr(source_corrections.Silence, "covers",
                        noted("replaced", source_corrections.Silence.covers, lambda args: args[1]))
    monkeypatch.setattr(read_door.Attempt, "remaining_ms", lambda _attempt: 0 if spent else 60_000)
    way = ask("read_memory", {"path": OTHER}, lambda command: command.leaf(vault, path=OTHER),
              [{"path": path} for path in (OTHER, *linking)],
              meanwhile=lambda: [steps.clear() for steps in (*asked.values(), spent)])[0]
    found = way, asked["release"][:3], asked["replaced"][:len(linking)]
    assert found == {"never": ("served", [50, 50, 21], linking), "release": ("budget", [50], []),
                     "replaced": ("budget", [50, 50, 21], linking[:1])}[ends]


def _receipts_written(vault):
    logs = sorted((vault / "Knowledge Base/_Governance").glob("events/*/*.jsonl"))
    return [json.loads(line)["event_type"] for log in logs for line in log.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("rule", [_exclude_unrelated_folder, _deny_unrelated_folder_to_owner], ids=["access file", "policy"])
def test_a_rule_that_lands_while_the_receipt_waits_for_its_lock_holds_the_page_back(door, vault, rule):
    """Catches a page that leaves under a rule which withholds it. Without a policy its only receipt says that a credential
    was masked. Another writer holds the receipt lock after the door's first check, and the rule lands in that wait."""
    assert door()[0] == "served"
    assert _receipts_written(vault) == ["credential_block"]
    holds = threading.Event()

    def other_writer():
        with receipts._receipt_lock(vault):
            holds.set()
            rule(vault)

    writer = threading.Thread(target=other_writer)

    def meets_the_other_writer():
        writer.start()
        assert holds.wait(60)

    assert door(before_append=meets_the_other_writer)[::2] == ("governance_moved", [])
    writer.join(60)
    assert _receipts_written(vault) == ["credential_block"], "the worker answers, and writes its own"


def test_a_rule_that_lands_between_two_receipts_leaves_no_word_that_a_page_left(door, vault, monkeypatch):
    """Catches a receipt for a page that the door kept back, where a reply needs two: one says that a credential was
    masked, which the door did, and the other that the page left."""
    _deny_unrelated_folder_to_owner(vault)
    assert door(OTHER)[0] == "served"
    assert _receipts_written(vault) == ["credential_block", "disclosure"]
    append = receipts.append_event

    def then_a_rule(*args, **how):
        append(*args, **how)
        _exclude_unrelated_folder(vault)

    monkeypatch.setattr(receipts, "append_event", then_a_rule)
    assert door(OTHER)[::2] == ("governance_moved", [])
    assert _receipts_written(vault) == ["credential_block", "disclosure", "credential_block"]


@pytest.mark.parametrize("gone", ["_access.yaml", "_Governance/rules/unrelated-owner.yaml", "_Governance/rules"])
def test_a_rule_that_was_away_while_the_engine_read_holds_the_reply_back(ask, vault, gone):
    """Catches a reply that was read while a rule was away. An editor saves by a delete and a write, and the rule is back
    with the same bytes before the reply leaves. No record names the page that it withholds, which is only counted."""
    _exclude_unrelated_folder(vault)
    _deny_unrelated_folder_to_owner(vault)
    asked = ("read_memory", {"path": OTHER},
             {"path": OTHER, "body": "# Deploy", "cited_by": {"state": "ready", "items": [], "count": 7}}, [{"path": OTHER}])
    assert ask(*asked)[0] == "served"
    place = vault / "Knowledge Base" / gone

    def away_and_back():
        if place.is_dir():
            place.rename(place.with_name("away")).rename(place)
        else:
            rule = place.read_bytes()
            place.unlink()
            place.write_bytes(rule)

    assert ask(*asked, meanwhile=away_and_back)[::2] == ("governance_moved", [])
    assert ask(*asked)[0] == "served", "control: the rule itself does not hold this reply back"


@pytest.mark.parametrize("change", [("store", "other", 7), ("store", "instance", 8), None])
def test_a_store_that_moved_before_the_receipt_gets_no_receipt(door, vault, change):
    """Catches a receipt, and a reply, for a store that a restore, another writer or a takeover replaced."""
    move = lambda: read_gate.publish(vault, change)  # noqa: E731
    assert door(meanwhile=move)[::2] == ("gate_moved", [])
    read_gate.publish(vault, SERVED)
    _deny_unrelated_folder_to_owner(vault)  # A policy is what makes the released page's own receipt due.
    assert door(OTHER, before_append=move)[::2] == ("gate_moved", [])


#: A collection id, and a query that names it.
CID = "12345678-90ab-4def-9234-567890abcdef"
QUERY = {"action": "query", "collection": CID}


@pytest.mark.parametrize(("arguments", "reply"), [
    ({"action": "find_title", "title": "Gannet"}, {"title": "Gannet", "matches": []}),
    (QUERY, {"collection_id": CID, "rows": [], "truncated": False}),
])
def test_a_records_reply_that_names_no_record_is_an_answer_while_the_governance_stands(ask, vault, arguments, reply):
    """Catches a door that sends "you have none of these" back to the worker, or that says it under a policy which
    changed after the frame was built."""
    way, served, _ = ask("record_memory", arguments, reply)
    assert way == "served" and list(served.items()) == list(reply.items())
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    assert ask("record_memory", arguments, reply, meanwhile=deny)[::2] == ("governance_moved", [])


def test_a_cut_page_that_the_scrub_changed_is_cut_by_the_worker(ask):
    """Catches a continuation that was counted from text which the caller never got."""
    rows = {"collection_id": CID, "rows": [{"berth": TEXT}]}
    way, served, _ = ask("record_memory", QUERY, {**rows, "truncated": False})
    assert way == "served" and "abcdef0123456789" not in str(served)
    assert ask("record_memory", QUERY, {**rows, "truncated": True, "continuation": "next"}, shadow=True)[0] == "scrubbed"
    assert list(ask.attempts[-1].kept_back.values()) == ["filtered $.rows[].*"]
    titled = {"title": "Gannet", "matches": [{"title": "Gannet", "details": {"note": TEXT}}]}
    assert ask("record_memory", {"action": "find_title", "title": "Gannet"}, titled)[0] == "scrubbed"


@pytest.mark.parametrize(("listing", "way"), [("warmed", "served"), ("none", "names_unlisted"), (None, "names_unlisted")],
                         ids=["control: kept", "none", "unknown"])
def test_rows_whose_text_may_name_files_are_the_workers_where_the_door_lists_the_vault_for_each_read(
    ask, vault, monkeypatch, listing, way,
):
    """Catches a door that makes a table of all files of the vault to release one row. The worker keeps that table, so
    in a large vault it answers sooner."""
    monkeypatch.setattr(DOOR, "listing", listing)
    _deny_unrelated_folder_to_owner(vault)  # Without a rule the release step looks nothing up.
    walk, tables = artifact_census._walk_census, []
    monkeypatch.setattr(artifact_census, "_walk_census", lambda *args, **how: (tables.append(args), walk(*args, **how))[1])
    rows = lambda row: {"collection_id": CID, "rows": [row], "truncated": False}  # noqa: E731
    assert ask("record_memory", QUERY, rows({"berth": "Terns nest here.", "prompt_text": ""}))[0] == "served"
    assert tables == [], "control: no text of this row is looked up"
    assert ask("record_memory", QUERY, rows({"prompt_text": "Terns nest here."}))[0] == way
    assert len(tables) == (listing == "warmed")


def test_a_connected_collection_says_on_which_page_its_coverage_is(ask, vault, monkeypatch):
    """Catches rows of a connected source that leave without word of what is missing."""
    provider = next(row for row in connected_sources.rows() if row.role == "source")
    source_runs.write(vault, provider.key, "run", {"provider": provider.key, "collection_id": CID})
    reply = {"collection_id": CID, "rows": [], "truncated": False}
    monkeypatch.setattr(source_refresh, "coverage", lambda *_args, **_how: {"stored": 3})
    for more, block in ({}, {"stored": 3}), ({"continuation": "next"}, source_refresh.ON_FIRST_PAGE):
        way, served, _ = ask("record_memory", {**QUERY, **more}, reply)
        assert way == "served"
        assert list(served.items()) == [("coverage", block), *reply.items()]


@pytest.mark.parametrize(("schedule", "way"), [
    (None, "served"),
    ({"state": "on", "next_due": 60}, "served"),
    ({"state": "on", "next_due": -1}, "coverage_moves"),
    ({"state": "on", "next_due": 60, "running": 60}, "coverage_moves"),
    ({"state": "paused", "next_due": -1}, "served"),
    # The operator turned scheduled refreshes off, so nothing runs that is due.
    ({"state": "on", "next_due": -1, "disabled": True}, "served"),
])
def test_the_worker_answers_while_a_scheduled_refresh_is_due_or_runs(ask, vault, monkeypatch, schedule, way):
    """Catches a coverage that gives the time of the door's own look as the next run, and rows in between two states."""
    provider = next(row for row in connected_sources.rows() if row.role == "source")
    source_runs.write(vault, provider.key, "run", {"provider": provider.key, "collection_id": CID})
    if schedule is not None:
        if schedule.get("disabled"):
            monkeypatch.setenv(source_schedule.DISABLE_ENV, "1")
        source_runs.write(vault, provider.key, source_schedule.KIND, {
            **schedule, "every_seconds": 3600, "next_due": time.time() + schedule["next_due"]})
    monkeypatch.setattr(source_refresh, "coverage", lambda *_args, **_how: {"stored": 3})
    assert ask("record_memory", QUERY, {"collection_id": CID, "rows": [], "truncated": False})[0] == way


@pytest.mark.parametrize("failing", ["_rows_and_limit", "_whole_release", "_edge"])
def test_the_worker_answers_when_the_door_cannot_read_a_part_of_the_coverage(ask, vault, monkeypatch, failing):
    """Catches a coverage that calls something unknown which the worker knows."""
    provider = next(row for row in connected_sources.rows() if row.role == "source")
    source_runs.write(vault, provider.key, "run", {"provider": provider.key, "collection_id": CID})
    reads = {"_rows_and_limit": (12, None), "_whole_release": True, "_edge": 1_772_619_705}
    for name, found in reads.items():
        monkeypatch.setattr(source_refresh, name, lambda *_args, found=found: found)
    reply = {"collection_id": CID, "rows": [], "truncated": False}
    way, served, _ = ask("record_memory", QUERY, reply)
    assert way == "served" and served["coverage"]["stored"] == 12

    def fails(*_args):
        raise connection.CollectionStoreError("COLLECTION_STORE_BUSY", "an invented refusal")

    monkeypatch.setattr(source_refresh, failing, fails)
    assert ask("record_memory", QUERY, reply)[::2] == ("coverage_unread", [])


def test_a_query_waits_for_the_saves_of_its_login_and_python_answers_when_they_take_too_long(ask, vault):
    """Catches rows without a save that the same login just sent."""
    owner = principal.owner_principal(surface="mcp")
    client = (owner.issuer_family, owner.audience_id, owner.client_binding)
    mine, others = client_saves.save(None, client, CID), client_saves.save(None, ("another", "client", None), CID)
    reply = {"collection_id": CID, "rows": [], "truncated": False}

    client_saves.publish(vault, [mine, others])
    done = threading.Timer(0.3, client_saves.publish, (vault, [others]))
    done.start()
    assert ask("record_memory", QUERY, reply)[0] == "served"
    assert done.finished.is_set(), "the query waited for its own login's save"

    client_saves.publish(vault, [mine, others])
    ask.frames.clear()
    assert ask("record_memory", QUERY, reply, spare=0)[0] == "saves_pending" and ask.frames == []
    runtime_state.vault_file(runtime_state.SAVES_FILE, vault).unlink()
    assert ask("record_memory", QUERY, reply)[0] == "saves_unknown"


@pytest.mark.parametrize(("arguments", "way"), [
    ({"action": "inspect"}, "full_list"), ({"action": "inspect", "collection": CID}, "args_unported"),
    ({"action": "query", "query": {"version": 1, "sql": "SELECT 1"}}, "args_unported_query"),
    ({"action": "query", "query": {"version": 1, "describe": {}}}, "args_unported_query"),
    ({"action": "find_title", "title": "Gannet", "continuation": "c1.junk"}, "title_names"),
    ({**QUERY, "limit": 0, "expand_children": False}, "it took a place"),
])
def test_a_query_that_the_engine_never_answers_does_not_wait(ask, monkeypatch, arguments, way):
    """Catches a caller who waits for a save, a place and the engine, only to be sent to the worker."""
    def slot(*_args, **_how):
        raise read_door_serve.Pass("it took a place")

    monkeypatch.setattr(read_door_serve, "_slot", slot)
    # The server hands over each published default too.
    assert ask("record_memory", {**read_door_serve._defaults("record_memory"), **arguments}, {})[0] == way


def test_a_read_during_which_the_lease_coordinator_fails_is_counted_under_its_name(ask):
    """Catches a coordinator that goes away after the door's start and shows only as an error without a name."""
    away = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig(
        url="http://127.0.0.1:9", vault_id="main", replica_id="service", token="invented"))
    with pytest.raises(cli_ops.OpError):
        ask("read_memory", {"path": PAGE}, {}, meanwhile=away.status)
    assert ask.attempts[-1].reason == "coordinator_unavailable"
