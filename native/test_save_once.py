"""Who may save, and exactly once.

Each test names the fault that it catches, or says what a person would see.

The generator puts one call through random orders of events with the worker's own code: the claim (`IdempotencyStore`),
the route (`save_route.run`), the settling (`save_settle`), the start-up's sweep and a real store. Only the core is a
script: a process of its own on a real socket that writes the outcome, the reply and one row in one transaction, or
goes silent, answers rubbish or dies at any point of it. The worker "dies" by an exception that nothing may catch.

``EVERMATTER_SAVE_ONCE_SECONDS`` and ``EVERMATTER_SAVE_ONCE_SEED`` make a longer run or repeat one. Run it with
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_save_once.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import random
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_record_saves as record_saves
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_save_audit import (
    ALPHA,
    GAMMA,
    KEY,
    MOORINGS,
    MOORINGS_ID,
    _kept,
    audited,
    body,
    core_save,
    manifest_text,
    row_save,
    spoil,
)
from test_save_audit import CID as SHIPPED_ID
from test_save_protocol import boot_ns, client, grant  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import (
    __version__,
    metrics,
    private_state,
    public_surface,
    read_engine_client,
    read_gate,
    save_audit,
    save_door,
    save_protocol,
    save_route,
    save_settle,
    save_token,
    write_intake_kept,
    write_intake_sweep,
    writer_lease,
)
from evermatter import server as server_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import capability, connection, preview, runtime
from evermatter.governance.principal import (
    RequestPrincipal,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import derivation, foreign_commits

pytestmark = pytest.mark.timeout(600)

#: The fixtures of a vault with records and of its store, for the core that is really asked.
vault_root, store = record_saves.vault_root, record_saves.store
T = save_protocol.new_token()
PENDING = "MUTATION_ACKNOWLEDGEMENT_PENDING"


# --- one call that is saved twice ---------------------------------------------------------------


def test_a_commit_speaks_for_the_token_that_its_claim_names(monkeypatch, tmp_path):
    """Catches a route that puts a token of its own over the one that the retry's claim names: nothing can then prove the
    save. `native/test_save_chain.py` has what the person sees of it."""
    claims = writer_lease.IdempotencyStore(tmp_path / "state" / "idempotency.sqlite")
    monkeypatch.setattr(save_route, "is_on", lambda _command: True)
    monkeypatch.setattr(public_surface, "spelled", lambda _command, arguments: ("add_observation", dict(arguments)))
    monkeypatch.setattr(save_route, "_save", _passes("engine_off"))
    named: list[str | None] = []

    def leaf(_root: Path) -> str:
        save_token.reserve()
        named.extend((save_token._SERVING.get().attempt.core_token, claims.open_token("key")))
        return "saved"

    command = SimpleNamespace(name="observe_memory", leaf=leaf)
    assert save_settle.claim(claims, "key", "digest", T)
    claims.run(
        "key", "digest",
        lambda: save_route.run(SimpleNamespace(idempotency=claims), command, (tmp_path,), {}, key="key", public_key="key")[0],
        settle=lambda token: save_settle.Settled(token, saved=False))
    assert named[0] == named[1] != T, "the store holds T as cancelled, so the save needs a token of its own"


def _passes(reason: str) -> Any:
    def passed(*_arguments: Any, **_keywords: Any) -> None:
        raise save_route._Passed(reason)

    return passed


# --- a person who is told an internal error -----------------------------------------------------


class Registered:
    """A healthy core that the door has registered."""

    killed = 0

    def close(self) -> None:
        """It holds no connection."""

    def kill(self) -> None:
        self.killed += 1


def test_a_save_whose_store_is_not_served_is_told_to_send_it_again(tmp_path, monkeypatch):
    """Catches a settling that kills the healthy core, which also answers reads, because this process does not serve the
    store, and one that then ends in an internal error instead of "Send the same call again shortly."."""
    core = Registered()
    monkeypatch.setitem(save_door._CORES, tmp_path.resolve(), core)
    with pytest.raises(OpError) as refused:
        save_settle.settle(tmp_path, T)
    assert (refused.value.code, core.killed) == (PENDING, 0)


@pytest.mark.parametrize("wrong", [{"timings": 5}, {"intents": 7}, {"timings": ["turn_ms"]}], ids=["timings", "intents", "pairs"])
def test_an_answer_with_a_part_of_the_wrong_kind_is_settled_like_any_rubbish(scripted, wrong):
    """Catches a reader that trusts the kind of a part: the person sees an internal error for a note that is saved."""
    scripted.act("save", wrong=wrong)
    assert scripted.client.save("add_observation", {"call": "kelp"}, **scripted.asked(T)).status == save_protocol.UNSETTLED


# --- what the nightly audit does not find -------------------------------------------------------


def _one_page_of_the_core(stored, writer) -> None:  # noqa: F811
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table by [[Alpha]]."))
    core_save(stored, writer, "edit_note", ALPHA, body("Alpha", "The keeper logs rain in [[Beta]]."))
    derivation.drain(stored, writer)


def test_the_audit_finds_a_saved_page_that_is_gone(stored, writer):  # noqa: F811
    """Catches an audit that counts a page as changed since the save, though the store's own trail names no change."""
    _one_page_of_the_core(stored, writer)
    assert audited(stored)["state"] == save_audit.EQUAL
    spoil(writer, ("DELETE FROM store_pages WHERE path = ?", (GAMMA,)))
    assert audited(stored)["state"] == save_audit.DIFFERENT


def test_the_audit_finds_a_saved_page_that_shows_its_old_text_again(stored, writer):  # noqa: F811
    """Catches an audit that finds no difference in a page whose correction is lost, because its revision is another."""
    ((*old,),) = rows(stored, "SELECT CAST(body AS TEXT), sha256, revision FROM store_pages WHERE path = ?", ALPHA)
    _one_page_of_the_core(stored, writer)
    spoil(writer, ("UPDATE store_pages SET body = CAST(? AS BLOB), sha256 = ?, revision = ? WHERE path = ?", (*old, ALPHA)))
    assert audited(stored)["state"] == save_audit.DIFFERENT


def test_the_audit_finds_a_saved_row_that_reads_as_removed(stored, writer):  # noqa: F811
    """Catches an audit that takes a row for one that was taken back, though its history holds no such change."""
    writer.create_collection(MOORINGS, manifest_text().replace(SHIPPED_ID, MOORINGS_ID), why="an invented collection", scaffold=False)
    while writer.migrate_typed_encoding(MOORINGS_ID) == "building":
        pass
    row_save(stored, writer, "add_record", KEY, "The pilot boat")
    assert audited(stored)["state"] == save_audit.EQUAL
    spoil(writer, ("UPDATE item_rows SET retracted_txn = updated_txn WHERE item_key = ? AND collection_id = ?", (KEY, MOORINGS_ID)))
    assert audited(stored)["state"] == save_audit.DIFFERENT


def test_a_store_that_was_put_back_stays_in_the_status_after_the_next_audit(tmp_path, monkeypatch):
    """Catches a status that forgets it: the next audit starts from the replaced store and proves that one, so the owner who
    looks a day later reads "found no difference" while the newest records are gone."""
    store = private_state.store(tmp_path, save_audit.STORE_DIRNAME)
    found = {**_kept(tmp_path, 1000.0), "state": save_audit.DIFFERENT, "chain": {"chain": "rewritten", "seq": 1, "head": "h"}}
    private_state.write_record(
        store, save_audit.RECORD_STEM, {"schema": save_audit.SCHEMA, "audits": [found, _kept(tmp_path, 2000.0)]}, temp_suffix=".tmp")
    said = save_audit.status(tmp_path)
    assert "receipts" in said["summary"] and "1970-01-01" in said["summary"], said["summary"]


# --- the scripted core --------------------------------------------------------------------------

CORE = r'''
import json, os, socket, sqlite3, struct, sys, threading, time
path, store, script, release = sys.argv[1:]
granted = {}
listener = socket.socket(socket.AF_UNIX); listener.bind(path); listener.listen(64)
print("ready", flush=True)

def exactly(sock, size):
    found = b""
    while len(found) < size:
        part = sock.recv(size - len(found))
        if not part:
            raise EOFError
        found += part
    return found

def receive(sock):
    return json.loads(exactly(sock, struct.unpack(">I", exactly(sock, 4))[0]))

def send(sock, frame, share=1.0):
    body = frame if isinstance(frame, bytes) else json.dumps(frame).encode()
    sock.sendall(struct.pack(">I", len(body)) + body[:int(len(body) * share)])

def commit(token, call, hold=False):
    """One transaction with the outcome first, as the core's own has it. False when the token is taken."""
    db = sqlite3.connect(store, isolation_level=None, timeout=5)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO store_meta(key, value) VALUES (?, 'saved')", ("core.outcome." + token,))
        db.execute("INSERT INTO store_meta(key, value) VALUES (?, 'core')", (f"drill.{call}.{token}",))
        terminal = {"status": "committed", "leaf_result": {"by": "core", "call": call}, "path": "p"}
        db.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", ("core.result." + token, json.dumps(
            {"terminal": terminal, "intents": [{"wrote": []}], "revision": 1})))
        while hold:
            time.sleep(1)
        db.execute("COMMIT")
        return terminal
    except sqlite3.IntegrityError:
        db.execute("ROLLBACK")
        return False
    finally:
        db.close()

def save(sock, frame):
    act = json.loads(open(script).read())
    does, token, call = act["does"], frame["token"], frame["args"]["call"]
    own = {"id": frame["id"], "op": "save", "token": token}
    refused = {**own, "status": "refused", "reason": "invented_reason"}
    when, _, how = does.partition(" ")
    if when == "refuse":
        return send(sock, refused)
    if when == "before" or when == "late":
        made = None
    else:
        if frame["digests"]["governance"]:
            targets = [{"kind": "page", "path": "p.md"}]
            send(sock, {**own, "op": "may_write", "targets": targets, "governance": frame["digests"]["governance"]})
            if receive(sock)["allowed"] != targets:
                return send(sock, refused)
            send(sock, {**own, "op": "confirm", "fencing_token": granted.get("fence", 1),
                        "governance": frame["digests"]["governance"], "moves": []})
            said = receive(sock)
            if not said["holds"] or said["governance"] != frame["digests"]["governance"]:
                return send(sock, {**own, "status": "refused", "reason": "lease_lost"})
        made = commit(token, call, hold=when == "hold")
        if not made:
            return send(sock, refused)
    good = {**own, "status": "saved", "terminal": made or {}, "intents": [{"wrote": []}], "revision": 1, **act["wrong"]}
    if when == "save":
        return send(sock, good)
    if when == "late":
        time.sleep(act["late"])
        commit(token, call)
        return
    if how == "silent":
        return
    if how == "dies":
        os._exit(3)
    if how == "rubbish":
        return send(sock, b"\xff not json")
    if how == "half":
        send(sock, good, share=0.5)
        return sock.close()
    if how == "other":
        return send(sock, {**good, "token": "f" * 32})
    if how == "unsettled":
        return send(sock, {**own, "status": "unsettled", "reason": "commit_unknown"})
    if how == "nameless":
        return send(sock, {**own, "status": "saved"})
    raise SystemExit("unknown act " + does)

def serve(sock):
    try:
        while True:
            frame = receive(sock)
            if frame["op"] == "hello":
                send(sock, {"op": "hello", "id": "hello", "v": frame["v"], "status": "ok", "engine": {"version": release, "pid": os.getpid()}})
            elif frame["op"] == "save":
                save(sock, frame)
            else:
                if frame["op"] == "grant":
                    granted["fence"] = frame["fencing_token"]
                send(sock, {"id": frame["id"], "status": "ok"})
    except (EOFError, OSError):
        pass

while True:
    threading.Thread(target=serve, args=(listener.accept()[0],), daemon=True).start()
'''


class Scripted:
    """The scripted core's process, and what it does with the next save."""

    def __init__(self, folder: Path, store: Path) -> None:
        self.folder, self.store = folder, store
        self.script, self.program = folder / "script.json", folder / "core.py"
        self.program.write_text(CORE, encoding="utf-8")
        self.socket = Path("/tmp") / f"save-once-{uuid.uuid4().hex[:12]}.sock"
        self.process: subprocess.Popen[str] | None = None
        self.act("save")
        self.start()

    def start(self) -> None:
        if self.process is not None and self.process.poll() is None:
            return
        self.socket.unlink(missing_ok=True)
        self.process = subprocess.Popen(  # noqa: S603 - this file's own program
            [sys.executable, str(self.program), str(self.socket), str(self.store), str(self.script), __version__], stdout=subprocess.PIPE, text=True)
        assert self.process.stdout.readline() == "ready\n"

    def stop(self) -> None:
        if self.process is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.process.pid, signal.SIGKILL)
            self.process.wait()
        self.socket.unlink(missing_ok=True)

    def act(self, does: str, *, wrong: dict[str, Any] | None = None, late: float = 0.0) -> None:
        self.script.write_text(json.dumps({"does": does, "wrong": wrong or {}, "late": late}), encoding="utf-8")

    @property
    def client(self) -> save_protocol.SaveClient:
        return save_protocol.SaveClient(self.socket)

    def asked(self, token: str) -> dict[str, Any]:
        with request_scope(owner_principal(surface="mcp")):
            given = save_protocol.Given.here(request_id="r", receipt_id=None)
        return {"token": token, "principal": {}, "given": given, "budget_ms": 2000, "store": {}, "confirm": lambda _fence: None}


@pytest.fixture
def scripted(tmp_path):
    """The scripted core over an empty store file."""
    store = tmp_path / "store.sqlite"
    with contextlib.closing(sqlite3.connect(store)) as made:
        made.execute("CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT)")
    core = Scripted(tmp_path, store)
    yield core
    core.stop()


# --- what the route, the claim and the grant each promise ---------------------------------------


@pytest.mark.parametrize("does", ["after rubbish", "after half", "after other", "after nameless", "after dies", "after unsettled"])
def test_an_answer_that_does_not_say_what_became_of_the_save_is_unsettled(scripted, does):
    """Catches `_read` without its check of the token: the answer for another save would then stand for this one."""
    scripted.act(does)
    assert scripted.client.save("add_observation", {"call": "kelp"}, **scripted.asked(T)).status == save_protocol.UNSETTLED


class Asked:
    """What `save_route._request` needs of a manager, and what it asked for."""

    def __init__(self, *, holds: bool = False) -> None:
        self.tokens: list[str] = []
        self.idempotency = SimpleNamespace(ask_core=lambda _key, token: self.tokens.append(token) or True)
        self._mutation_coordinator_for = lambda _root: SimpleNamespace(current_thread_holds_boundary=lambda: holds)


def _request(monkeypatch, manager: Asked, who: RequestPrincipal, policy: list[str]) -> Any:
    """The request of one save, with a policy that changes while the state is read."""
    monkeypatch.setattr(writer_lease, "active_mutation_trace", lambda: ("request", "observe_memory", "none"))
    monkeypatch.setattr(save_route, "_route", lambda _root: SimpleNamespace(grant=lambda _manager: {}))
    monkeypatch.setattr(save_route.save_rebuild, "activation", lambda _root, _command: "opening")
    monkeypatch.setattr(save_route.save_rebuild, "admit", lambda *_args: True)
    monkeypatch.setattr(save_route, "_state", lambda *_a, **_k: policy.append("the policy that came later") or {})
    monkeypatch.setattr(read_engine_client, "governance_digest", lambda _root: policy[-1])
    monkeypatch.setattr(read_engine_client, "principal_frame", lambda *_a: {})
    with request_scope(who):
        return save_route._request(manager, Path("/invented vault"), "add_observation", T, {}, key="key", public_key="key")


def test_the_core_hears_the_policy_from_before_its_state_was_read(monkeypatch):
    """Catches the policy read after the state. A policy that changes between the two would then be confirmed at the
    commit of a save that was planned under the one before it."""
    _route, frame, _stands = _request(monkeypatch, Asked(), owner_principal(surface="mcp"), ["the first policy"])
    assert frame["digests"] == {"governance": "the first policy"}


@pytest.mark.parametrize(("who", "holds", "reason"), [
    (RequestPrincipal(audience_id="external", surface="mcp", resolved=True), False, "not_owner"),
    (RequestPrincipal(audience_id="owner", surface="mcp", resolved=False), False, "not_owner"),
    (owner_principal(surface="mcp"), True, "wide_boundary"),
], ids=["guest", "unresolved", "inside a wide boundary"])
def test_a_save_that_the_core_may_not_judge_never_reaches_it(monkeypatch, who, holds, reason):
    """Catches the left-out check of the caller, whose rights the core does not know, and the one of a call that holds
    the vault boundary itself, for which the core would wait in vain."""
    manager, policy = Asked(holds=holds), ["the first policy"]
    with pytest.raises(save_route._Passed, match=f"^{reason}$"):
        _request(monkeypatch, manager, who, policy)
    assert (manager.tokens, policy) == ([], ["the first policy"]), "the core or its state was asked"


def test_a_save_that_both_writers_refuse_leaves_its_key_to_the_corrected_one(monkeypatch, tmp_path):
    """Catches a route that does not tell the claim of the core's refusal. The person who corrects the refused text and
    sends it under the same key is then told that the key was used for another call."""
    claims = writer_lease.IdempotencyStore(tmp_path / "state" / "idempotency.sqlite")
    route = SimpleNamespace(heard=lambda _reason: None)
    refused = save_protocol.SaveReply(save_protocol.REFUSED, "invented_reason")
    monkeypatch.setattr(save_route, "is_on", lambda _command: True)
    monkeypatch.setattr(public_surface, "spelled", lambda _command, arguments: ("add_observation", dict(arguments)))
    monkeypatch.setattr(save_route, "_request", lambda *_a, **_k: claims.ask_core("key", T) and (route, {}, lambda: True))
    monkeypatch.setattr(save_route, "_ask", lambda *_a: refused)

    def leaf(_root: Path, text: str) -> str:
        if text == "wrong":
            raise OpError("INVALID_INPUT", "an invented refusal", None)
        return "saved"

    def send(text: str) -> str:
        command, manager = SimpleNamespace(name="observe_memory", leaf=leaf), SimpleNamespace(idempotency=claims)
        return claims.run("key", text, lambda: save_route.run(
            manager, command, (tmp_path,), {"text": text}, key="key", public_key="key")[0],
            settle=lambda token: save_settle.Settled(token, saved=False))

    with pytest.raises(OpError, match="an invented refusal"):
        send("wrong")
    assert send("right") == "saved"


def test_a_core_that_grants_and_then_hangs_in_each_save_is_left_alone(monkeypatch, tmp_path):
    """Catches a route that does not count the time-outs of the saves themselves. The grant counts its own, so a core
    that stops whole is noticed anyway, but one that answers the grant and hangs in the save costs every save its wait.
    One thread then waits for it, also where two saves timed out together and both counts were taken before either
    was read: with none, the core gets no save again until the service starts anew."""
    route = object.__new__(save_route.Route)
    route._silent, route._resting, route._hearing = 0, False, threading.Lock()
    waiting: list[object] = []
    monkeypatch.setattr(save_route.Route, "_await_core", lambda each: waiting.append(each))

    def rested() -> list[object]:
        for thread in threading.enumerate():
            if thread.name == "save-core-rest":
                thread.join(9)
        return waiting

    replies = [save_protocol.SaveReply(save_protocol.UNSETTLED, "engine_timeout")] * save_route._SILENCES
    monkeypatch.setattr(save_route, "_request", lambda *_a, **_k: (route, {}, lambda: True))
    monkeypatch.setattr(save_route, "_ask", lambda *_a: replies.pop())
    monkeypatch.setattr(save_settle, "settle", lambda _root, token, _made: save_settle.Settled(token, saved=False))
    manager = SimpleNamespace(idempotency=SimpleNamespace(core_refused=lambda _key: None))
    while replies:
        with pytest.raises(save_route._Passed, match="engine_timeout"):
            save_route._save(manager, tmp_path, "add_observation", {}, T, key="key", public_key="key")
    assert (route._silent, rested()) == (save_route._SILENCES, [route])
    route._silent, route._resting = save_route._SILENCES, False
    for _ in range(3):
        route.heard("engine_timeout")
    assert rested() == [route, route]


@contextlib.contextmanager
def attempted(*, cancelled: bool = False, stands: str | None = None) -> Any:
    """An open transaction of a save that the core was asked for under T, and what the store holds about T."""
    attempt = SimpleNamespace(core_token=T, core_ended=cancelled, core_asked=True)
    with contextlib.closing(sqlite3.connect(":memory:", isolation_level=None)) as store:
        store.execute("CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT)")
        if stands is not None:
            store.execute("INSERT INTO store_meta VALUES (?, ?)", (save_settle.OUTCOME + T, stands))
        store.execute("BEGIN")
        with save_token.serving(None, "key", attempt):
            yield store


def test_a_commit_of_a_save_that_someone_else_made_is_undone():
    """Catches `prove` without its last check: a second commit of one call would stand beside the first."""
    with attempted(stands=save_settle.SAVED) as store, pytest.raises(Exception) as refused:
        save_token.prove(store)
    assert refused.value.committed is True


@pytest.mark.parametrize("known", [True, False], ids=["known", "found in the store"])
def test_a_cancelled_token_never_reads_as_saved(known):
    """Catches a token that says `saved` after someone was told that nothing had been saved under it."""
    with attempted(cancelled=known, stands=save_settle.CANCELLED) as store:
        with pytest.raises(OpError) as refused:
            save_token.prove(store)
        assert store.execute("SELECT value FROM store_meta").fetchall() == [(save_settle.CANCELLED,)]
    assert refused.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"


@pytest.mark.parametrize("requested", [False, True])
def test_only_the_commit_that_was_asked_for_makes_a_save_saved(requested):
    """Catches an earlier step of a command that speaks for the whole of it. If the command then fails, the retry is
    told that the save landed, and the text of the person is nowhere."""
    bound = writer_lease._ACTIVE_MUTATION_TRACE.set(("request", "observe_memory", "none"))
    try:
        with attempted() as store:
            with writer_lease.mutation_step("fields"):
                save_token.prove(store, requested=requested)
            # The commit also says who made it, or the audit misses the result of a save whose journal the core left.
            assert store.execute("SELECT value FROM store_meta ORDER BY key").fetchall() == (
                [(save_settle.SAVED,), (save_settle.BY_PYTHON,)] if requested else [])
    finally:
        writer_lease._ACTIVE_MUTATION_TRACE.reset(bound)


def test_the_core_holds_its_grant_no_longer_than_the_worker_holds_the_lease():
    """Catches a grant that outlives the worker's lease: the core could then commit after another machine took over."""
    began = read_gate.boot_clock()
    manager = SimpleNamespace(
        _collection_store=SimpleNamespace(door_state=lambda: ("store", "instance", 7)), _lock=threading.Lock(),
        config=SimpleNamespace(enabled=True, ttl_seconds=30.0), _granted_at=began, _grant_fresh=lambda: True,
        _renew_interval_seconds=lambda: 10.0)
    served, expires = writer_lease.LeaseManager.store_grant(manager)
    assert served == ("store", "instance", 7) and began < expires <= began + 20.0


@pytest.mark.parametrize("event", ["ran out", "went to another token", "was taken back"])
def test_a_grant_that_ends_while_the_core_saves_stops_the_commit(
    vault_root, store, client, grant, monkeypatch, tmp_path, event,  # noqa: F811
):
    """Catches a core that looks at its grant only when a save begins. Another machine may write by then, and one of
    the two saves is lost or stands beside the other."""
    (tmp_path / "journal").mkdir()
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {
        capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})

    async def made() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await record_saves.collection(server, record_saves.WORKS, record_saves.VESSELS, [{"vessel": "Heron", "crew": 1}])

    def ends(_fencing_token: int) -> str:
        """The worker says yes, and its lease ends before the COMMIT."""
        if event == "ran out":
            assert grant(expires_ns=boot_ns() + 20_000_000) is None
            time.sleep(0.05)
        elif event == "went to another token":
            assert grant(fencing_token=2) is None
        else:
            assert grant(follows=False) == "not_followed"
        return "g"

    def kept() -> list[Any]:
        with contextlib.closing(sqlite3.connect(store[0])) as conn:
            return conn.execute("SELECT max(txn_id), (SELECT count(*) FROM store_meta) FROM txns").fetchall()

    asyncio.run(made())
    before, row = kept(), {"collection": "Harbor works", "why": record_saves.HARBOR_WHY, "item": {"vessel": "Brent"}}
    assert grant() is None
    reply = record_saves.asked(vault_root, client, store, "add_record", row, confirm=ends)
    assert (reply.status, reply.reason, kept()) == (save_protocol.REFUSED, "no_lease", before)
    assert grant() is None
    assert record_saves.asked(vault_root, client, store, "add_record", row).status == save_protocol.SAVED


def test_a_cancelled_claim_that_the_start_ended_does_not_vanish(tmp_path):
    """Catches a claim that the sweep drops. Its kept row then holds the save, and a late retry of the old request would
    save it beside a redeemed one."""
    claims = writer_lease.IdempotencyStore(tmp_path / "state" / "idempotency.sqlite")

    def dies() -> None:
        assert claims.ask_core("key", T)
        raise Died

    with pytest.raises(Died):
        claims.run("key", "digest", dies, settle=lambda token: save_settle.Settled(token, saved=False))
    with claims._connect() as conn:
        dead = claims._claim_row(conn, "key")
    with claims.dead_claim("key", dead) as holder:
        assert claims.settle_dead_claim("key", holder, None, save_settle.Settled(T, saved=False))
    made: list[str] = []
    with pytest.raises(OpError) as refused:
        claims.run("key", "digest", lambda: made.append("again"), settle=lambda token: save_settle.Settled(token, saved=False))
    assert (refused.value.code, made) == ("MUTATION_OUTCOME_UNKNOWN", [])


# --- the generator ------------------------------------------------------------------------------


class Died(BaseException):
    """The worker's process ended here."""


#: What the core does with a save. Those with ``after`` committed it.
ACTS = ("save", "refuse", "before silent", "before rubbish", "before half", "before other", "before unsettled", "before nameless",
        "before dies", "after silent", "after rubbish", "after half", "after other", "after unsettled", "after nameless",
        "after dies", "late", "hold")
CRASHES = (None, None, None, "asked", "settled", "leaf before", "leaf after", "core saved")


class Worker:
    """The worker's side of one vault: one store thread, and the state that a restart loses."""

    def __init__(self, root: Path, state: Path, core: Scripted, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.state, self.core = root.resolve(), state, core
        self.path = connection.store_path(root)
        self.seen: Counter[str] = Counter()
        self.switched = self.spelled = True
        self.crash: str | None = None
        self.refuses = self.kept_out = False
        #: Whether the script's core commits without its question, as the late one does.
        self.asks_nobody = False
        self.policy, self.policy_moves, self.lease, self.lease_moves = 1, False, 1, False
        self.reached: set[str] = set()
        self.swept: list[tuple[str, bool, bool]] = []
        self.thread = ThreadPoolExecutor(1)
        self.handle = self.thread.submit(self._open).result()
        self.command = SimpleNamespace(name="observe_memory", leaf=self.leaf)
        self.manager = SimpleNamespace(
            store_grant=lambda: self.lease and ((("s", "i", self.lease)), read_gate.boot_clock() + 60),
            config=SimpleNamespace(enabled=True, state_dir=state, mutation_timeout_seconds=1.0),
            _mutation_coordinator_for=lambda _root: SimpleNamespace(
                lock_path=state / "lock", metadata_path=state / "holder", current_thread_holds_boundary=lambda: False),
            _collection_store=SimpleNamespace(door_state=lambda: self.lease or None, _admit=self._validate),
            exact_commit_evidence=lambda *_a: None)
        put = monkeypatch.setattr
        put(runtime, "_server", lambda _root: self)
        put(save_route, "is_on", lambda _command: self.switched)
        put(save_route.save_rebuild, "admit", lambda *_args: True)
        put(save_route, "_is_open", lambda *_args: True)
        put(save_route, "BUDGET_MS", 90)
        put(save_route, "_REST_SECONDS", 0.05)
        put(save_route, "_state", lambda *_a, **_k: {})
        put(save_route.Route, "_keep_fresh", lambda _route: None)
        put(save_protocol, "SaveClient", partial(save_protocol.SaveClient, hard_bound_ms=60, retry_after=0.0))
        put(save_settle, "CORE_HOLD_SECONDS", 0.15)
        put(public_surface, "spelled", lambda _c, arguments: ("add_observation" if self.spelled else None, dict(arguments)))
        put(read_engine_client, "client", lambda: SimpleNamespace(socket_path=core.socket))
        put(read_engine_client, "governance_digest", self._policy)
        put(read_gate, "frame_paths", lambda *_a: {})
        put(foreign_commits, "active", lambda _root: True)
        put(connection, "wal_reset_fixed", lambda *_a: True)
        put(write_intake_kept, "claims_named", lambda *_a: set())
        put(write_intake_sweep, "_keep_claim", self._keep_claim)
        put("evermatter.write_intake.mark_replay_reached_commit", self._mark)
        settle, ask = save_settle.settle, writer_lease.IdempotencyStore.ask_core

        def settled(vault_root: Path, token: str) -> save_settle.Settled:
            with self.held_by_another():
                found = settle(vault_root, token)
            self.seen["settled saved" if found.saved else "settled cancelled"] += 1
            self.dies("settled")
            return found

        def followed(vault_root: Path, reply: save_protocol.SaveReply) -> dict[str, Any]:
            self.dies("core saved")
            self.seen["core saved"] += 1
            assert self.asks_nobody or not self.lease_moves, "the core committed and nobody asked whether the lease still stands"
            writer_lease.mark_active_mutation_committed()
            return dict(reply.terminal)

        def asked(store: writer_lease.IdempotencyStore, key: str, token: str) -> bool:
            if said := ask(store, key, token):
                self.dies("asked")
            return said

        count = metrics.inc_counter

        def counted(name: str, labels: dict[str, str]) -> None:
            if name == save_route.SAVES_METRIC:
                self.seen[f"passed: {labels['reason']}" if "reason" in labels else "by the core"] += 1
            count(name, labels)

        put(metrics, "inc_counter", counted)
        put(save_settle, "settle", settled)
        put(save_door, "follow_saved", followed)
        put(writer_lease.IdempotencyStore, "ask_core", asked)
        self.restart(sweep=False)

    def _open(self) -> Any:
        opened = connection.open_writer(self.path, lease_check=lambda: True)
        self._opened = opened
        return opened.__enter__()

    def close(self) -> None:
        self.thread.submit(self._opened.__exit__, None, None, None).result()
        self.thread.shutdown()

    def call(self, work: Any, **_options: Any) -> Any:
        """Run ``work`` on the store thread with the caller's context, as `StoreServer.call` does."""
        def bound() -> Any:
            with preview.preview_store(self.root, self.handle, production=True):
                return work()

        return self.thread.submit(copy_context().run, bound).result()

    @contextlib.contextmanager
    def held_by_another(self) -> Any:
        """Once, keep the store's write lock from the settling, as a process does that is no core."""
        if not self.kept_out:
            yield
            return
        self.kept_out = False
        self.core.stop()  # else the core that holds the lock itself would keep this one out
        with contextlib.closing(sqlite3.connect(self.path, isolation_level=None, timeout=5)) as other:
            other.execute("BEGIN IMMEDIATE")
            self.seen["kept out"] += 1
            yield

    def restart(self, *, sweep: bool) -> None:
        """A new process: nothing in memory is left, and its start-up may end the claims of the dead one."""
        save_route._ROUTES.clear()
        save_door._CORES.pop(self.root, None)
        self.crash = None
        self.manager.idempotency = self.claims = writer_lease.IdempotencyStore(self.state / "idempotency.sqlite")
        if sweep:
            self.seen["swept"] += write_intake_sweep._sweep_claims(self.root, self.manager, 50)

    def dies(self, point: str) -> None:
        if self.crash == point:
            self.crash = None
            self.seen[f"died: {point}"] += 1
            raise Died(point)

    def _validate(self, token: int) -> None:
        if self.lease_moves:
            self.lease, self.lease_moves = self.lease + 1, False
        if token != self.lease:
            raise OpError("WRITER_LEASE_LOST", "another machine took over", None)

    def _policy(self, _root: Path) -> int:
        stood, self.policy = self.policy, self.policy + self.policy_moves
        self.policy_moves = False
        return stood

    def _mark(self) -> None:
        if (key := self.replayed.get("key")) is not None:
            self.reached.add(key)

    replayed: dict[str, str] = {}

    def _keep_claim(self, _root: Path, key: str, _stored: str, committed: bool, *, within_window: Any, cancelled: bool = False,
                    result: Any = None) -> bool:
        self.swept.append((key, committed, cancelled))
        return True

    def leaf(self, _root: Path, call: str) -> dict[str, Any]:
        """Python's own save: one transaction with its outcome first, as `write.commit` has it."""
        if self.refuses:
            raise OpError("INVALID_INPUT", "an invented refusal", None)
        self._mark()

        def commit() -> None:
            save_token.reserve()
            with self.handle.transaction(collection_free=True) as tx:
                save_token.prove(tx)
                tx.execute("INSERT INTO store_meta(key, value) VALUES (?, 'python')", (f"drill.{call}.{uuid.uuid4().hex}",))
                self.dies("leaf before")

        self.call(commit)
        writer_lease.mark_active_mutation_committed()
        self.seen["python saved"] += 1
        assert save_token._SERVING.get().attempt.core_token == self.claims.open_token(call), (
            "a commit for a token that its claim does not name")
        self.dies("leaf after")
        return {"by": "python", "call": call}

    def send(self, call: str, *, replay: bool = False) -> tuple[str, Any]:
        """Send the call, and return what the person is told."""
        self.replayed = {"key": call} if replay else {}

        def once() -> Any:
            writer_lease._ACTIVE_MUTATION_TRACE.set(("request", "observe_memory", "none"))
            writer_lease._ACTIVE_MUTATION_COMMITTED.set(False)
            with request_scope(owner_principal(surface="mcp")):
                return self.claims.run(
                    call, "digest",
                    partial(self._route, call),
                    commit_observed=writer_lease._ACTIVE_MUTATION_COMMITTED.get, claim_input=("input", str(self.root)),
                    resume_canonically_committed=lambda kept: kept, settle=partial(save_settle.settle, self.root),
                    existing_only=(lambda: call in self.reached) if replay else None)

        try:
            return "saved", copy_context().run(once)
        except Died:
            return "died", None
        except OpError as error:
            return error.code, error
        except Exception as error:  # noqa: BLE001 - the class is what the round judges
            return type(error).__name__, error

    def _route(self, call: str) -> dict[str, Any]:
        return save_route.run(self.manager, self.command, (self.root,), {"call": call}, key=call, public_key=call)[0]

    def copies(self, call: str) -> int:
        return len(rows(self.root, "SELECT key FROM store_meta WHERE key LIKE ?", f"drill.{call}.%"))


#: What a person may be told, with how many copies the store may then hold.
TRUE = {
    "saved": {1}, "INVALID_INPUT": {0}, PENDING: {0, 1}, "MUTATION_OUTCOME_UNKNOWN": {0, 1}, "died": {0, 1},
    "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN": {1}, "MUTATION_BUSY": {0},
}


def _round(worker: Worker, chance: random.Random, call: str) -> list[Any]:
    """One call through a random order of events. Each answer is judged when it comes, and the last one ends it."""
    said: list[Any] = []

    def judge(told: str, *event: Any) -> None:
        held = worker.copies(call)
        said.append((*event, told, held))
        assert held in TRUE.get(told, set()), (call, said)

    for _step in range(chance.randint(1, 5)):
        does = chance.choice(ACTS)
        worker.core.act(does, late=chance.choice((0.12, 0.2, 0.3)))
        worker.seen[does] += 1
        worker.switched, worker.spelled = chance.random() < 0.85, chance.random() < 0.9
        worker.crash, worker.refuses = chance.choice(CRASHES), chance.random() < 0.15
        worker.kept_out, worker.asks_nobody = chance.random() < 0.15, does == "late"
        worker.lease_moves, worker.policy_moves = chance.random() < 0.1, chance.random() < 0.1
        if chance.random() < 0.8:
            worker.core.start()
        way = chance.choice(("direct", "direct", "replay", "twice"))
        event = (does, way, worker.crash, worker.switched, worker.spelled, worker.refuses)
        if way == "twice":
            with ThreadPoolExecutor(2) as both:
                answers = [each.result()[0] for each in [both.submit(worker.send, call) for _ in range(2)]]
            worker.seen["twice"] += 1
        else:
            answers = [worker.send(call, replay=way == "replay")[0]]
        for told in answers:
            worker.seen[f"told: {told}"] += 1
        # Two answers of one moment are both judged by what the store holds after them. One of them may be refused for
        # its content before the other is saved, and one may save after the other's process died.
        judged = {"died"} if "died" in answers else {*answers} - ({"INVALID_INPUT"} if len({*answers}) > 1 else set())
        for told in judged:
            judge(told, *event)
        if "died" in answers or chance.random() < 0.1:
            before = len(worker.swept)
            worker.restart(sweep=chance.random() < 0.5)
            for key, committed, cancelled in worker.swept[before:]:
                if key == call and (committed or cancelled):
                    judge("saved" if committed else "INVALID_INPUT", "swept")
    worker.crash, worker.refuses, worker.switched, worker.spelled = None, False, True, True
    worker.lease_moves = worker.policy_moves = worker.kept_out = worker.asks_nobody = False
    worker.core.start()
    worker.core.act("save")
    for _again in range(4):
        told, _ = worker.send(call)
        judge(told, "last")
        if told != PENDING:
            break
    # A queued save that was refused for its content keeps that refusal for its key.
    ended = {"saved", "MUTATION_OUTCOME_UNKNOWN", "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN", "INVALID_INPUT"}
    assert told in ended, (call, said)
    worker.seen[f"end: {told}"] += 1
    return said


def test_a_call_is_saved_once_and_told_the_truth_in_every_order_of_events(stored, tmp_path, monkeypatch):  # noqa: F811
    """Catches a call that is saved twice or lost, and an answer that the store contradicts, in any order of time-outs,
    crashes, restarts, switches, lease and policy changes, resends and replays."""
    seconds, seed = float(os.environ.get("EVERMATTER_SAVE_ONCE_SECONDS", "25")), int(os.environ.get("EVERMATTER_SAVE_ONCE_SEED", "20260"))
    core = Scripted(tmp_path, connection.store_path(stored))
    worker = Worker(stored, tmp_path / "claims", core, monkeypatch)
    rounds, ends = 0, time.monotonic() + seconds
    try:
        while time.monotonic() < ends:
            _round(worker, random.Random(f"{seed}-{rounds}"), f"call-{rounds}")
            rounds += 1
    finally:
        print(f"{rounds} rounds", json.dumps(worker.seen, sort_keys=True))
        worker.close()
        core.stop()
    # A run that never reached one of these compared nothing.
    for reached in ("core saved", "python saved", "settled saved", "settled cancelled", "twice", "swept", "kept out", f"told: {PENDING}", "died: leaf after", "end: saved"):
        assert worker.seen[reached], (reached, rounds, worker.seen)


def test_an_exclusion_that_arrives_after_the_filter_invalidates_the_save(monkeypatch):
    """The core reads all pages. An exclusion added after the filter cannot be the policy it commits under."""
    from evermatter import access

    policy = ["open"]

    def exclude(_root):
        policy.append("closed")
        return "open", None

    monkeypatch.setattr(access, "indexable_filter", exclude)
    _route, frame, _stands = _request(monkeypatch, Asked(), owner_principal(surface="mcp"), policy)
    assert frame["digests"]["governance"] == "open"
