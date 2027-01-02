"""A save that the save core was asked for lands exactly once, wherever a process dies.

The serving process starts a core for one save under a token, and the core's process is really killed at one
point of its transaction. The client then sends the same call again. Each test names the failure it would catch:
a save lost, made twice, or answered as unknown although the store can prove it.
"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hard_kill import KILLED
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_store_second_writer import (  # noqa: F401
    Process,
    _note,
    arranged,
    refusal,
    serve,
    template,
)
from test_vault_store_migration import build_indexes, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401
from test_write_intake_notice import _notice_for

from evermatter import (
    client_artifacts,
    commands,
    held_fs,
    held_uploads,
    mutation_terminal,
    save_audit,
    save_door,
    save_place,
    save_protocol,
    save_route,
    save_settle,
    upload_stage,
    write_intake,
    write_intake_kept,
    write_intake_sweep,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview, runtime
from evermatter.domain_packs import operations, record
from evermatter.governance.principal import local_owner_principal, request_scope
from evermatter.vault import kb_root
from evermatter.vault_store.importer import Importer

pytestmark = pytest.mark.timeout(600)

# The client sends its key with the call. A claim, and so a token, exists only for a save that has one.
NOTE = (*_note("Kelp survey", "Kelp was counted along the breakwater.")[1:], "kelp-survey")
PAGE = "Insights/Kelp survey.md"
# By path: the service puts the path in place of a title before it forms the claim, so the door must do so too.
RECORD = ("add_record", {
    "collection": "Records/Harbor deliveries/_collection.md", "item": {"item": "kelp", "date": "2026-02-10", "quantity": 2},
    "why": "Invented delivery.",
}, "kelp-delivery")


@pytest.fixture(autouse=True)
def the_test_process_makes_the_saves(monkeypatch):
    """`native/test_save_commit.py` gives the same processes the engine's binary."""
    monkeypatch.delenv("EVERMATTER_SAVE_TEST_BINARY", raising=False)


@pytest.fixture
def service(template):  # noqa: F811
    """A service on a new copy of the vault, and what starts it again after its process died."""
    with arranged(template) as (root, url):
        running = [serve(root, url)]

        def restarted() -> Process:
            running[0].child.wait(60)
            running[0] = serve(root, url)
            return running[0]

        yield running[0], restarted
        running[0].child.kill()
        running[0].child.wait(60)


def outcome(service: Process, token: str) -> list[Any]:
    return [value for (value,) in service.ask("rows", "SELECT value FROM store_meta WHERE key = ?", f"core.outcome.{token}")]


def copies(service: Process, call: tuple) -> int:
    """How often the store holds what ``call`` saves: its page with one audit row, its row, or its unit."""
    if call is RECORD:
        reply = service.ask("call", "query_records", {"collection": "Harbor deliveries"})["reply"]
        return str(reply).count("'kelp'")
    if call[0] == "add_observation":
        path = f"Insights/{call[1]['note']}.md"
        ((held,),) = service.ask("rows", "SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", path)
        return held.count(call[1]["text"])
    pages = service.ask("rows", "SELECT path FROM store_pages WHERE path LIKE '%Kelp survey%'")
    assert len(pages) == len(service.ask("rows", "SELECT path FROM store_audit WHERE path LIKE '%Kelp survey%'"))
    return len(pages)


#: The answer for a save that is stored and whose reply was lost: it says so, and not to send the save again.
LOST_REPLY = "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"


def landed_once(service: Process, token: str, call: tuple, reply: Any, *, reply_lost: bool = False) -> None:
    """The save's answer and its retry's. ``reply_lost`` when the process died before it could keep the reply.

    The start of a process ends the claims that a dead one left (`write_intake_sweep`). A retry that comes after that
    saves without the token, whose outcome then stays ``cancelled``: under the token nothing was saved.
    """
    for answer in (reply, sent_after_a_start(service, call)):
        assert refusal(answer) == (LOST_REPLY if reply_lost else None), answer
    assert copies(service, call) == 1
    assert outcome(service, token) in ([["saved"], ["cancelled"]] if service.ask("swept") else [["saved"]])


@pytest.mark.parametrize("call", [NOTE, RECORD], ids=["page", "row"])
@pytest.mark.parametrize("point", ["before", "after", "whole"])
def test_a_save_whose_core_died_before_its_commit_lands_once_here(service, point, call):
    """Catches a save that is lost, or answered as unknown, because the door's claim outlived its core."""
    running, _restarted = service
    token = save_protocol.new_token()
    assert running.ask("core", point, token, None, *call) == {"died": KILLED}
    assert outcome(running, token) == [], "a rolled-back core left its outcome"
    landed_once(running, token, call, running.ask("call", *call))


@pytest.mark.parametrize("call", [NOTE, RECORD], ids=["page", "row"])
def test_a_save_that_its_core_committed_is_not_made_again(service, call):
    """Catches a second page or row for a save whose core died after COMMIT, before it could say so."""
    running, _restarted = service
    token = save_protocol.new_token()
    assert running.ask("core", "committed", token, None, *call) == {"died": KILLED}
    reply = running.ask("call", *call)
    landed_once(running, token, call, reply, reply_lost=True)


def test_a_committed_save_is_answered_with_the_reply_that_its_core_stored(service):
    """Catches a retry that is told less than the save's own reply said."""
    running, _restarted = service
    token = save_protocol.new_token()
    assert running.ask("core", "committed", token, {"path": PAGE, "mutated": True}, *NOTE) == {"died": KILLED}
    assert running.ask("settle")
    reply = running.ask("call", *NOTE)
    assert reply["reply"]["title"] == "Kelp survey", reply
    landed_once(running, token, NOTE, reply)


def test_a_core_that_comes_after_its_cancel_cannot_commit(service):
    """Catches a doubled save from a core that stalled before its transaction and went on after the retry."""
    running, _restarted = service
    token = save_protocol.new_token()
    assert running.ask("core", "late", token, None, *NOTE) == "late"
    reply = running.ask("call", *NOTE)
    assert "UNIQUE constraint failed: store_meta.key" in running.ask("go")["refused"]
    landed_once(running, token, NOTE, reply)


def test_a_core_that_keeps_the_boundary_and_the_turn_is_killed_and_the_save_lands_here(service):
    """Catches a service that waits for ever behind a core that hangs inside its transaction."""
    running, _restarted = service
    token = save_protocol.new_token()
    assert running.ask("core", "held", token, None, *NOTE) == "held"
    reply = running.ask("call", *NOTE)
    assert running.ask("go") == {"died": KILLED}
    landed_once(running, token, NOTE, reply)


#: What a process that has just started refuses a save with, before anything is saved, until it has read the pages again.
WARMING = ("MUTATION_WARMING", "RETRIEVAL_INDEX_WARMING")


def sent_after_a_start(service: Process, call: tuple, step: str = "call") -> Any:
    """The answer of a process that has just started. A client sends a save again that it refuses until it is warm."""
    ends = time.monotonic() + 60
    while refusal(answer := service.ask(step, *call)) in WARMING and time.monotonic() < ends:
        time.sleep(0.2)
    return answer


@pytest.mark.parametrize("call", [NOTE, RECORD], ids=["page", "row"])
@pytest.mark.parametrize("point", ["before", "whole", "committed"])
def test_a_service_that_dies_serving_a_cancelled_save_leaves_it_to_the_next_one(service, point, call):
    """Catches a cancelled token read as unsaved after this process saved it, and as saved before it did."""
    running, restarted = service
    token = save_protocol.new_token()
    assert running.ask("core", "before", token, None, *call) == {"died": KILLED}
    assert running.ask("end at", point)
    with pytest.raises(AssertionError):
        running.ask("call", *call)
    running = restarted()
    assert outcome(running, token) == ["saved" if point == "committed" else "cancelled"]
    landed_once(running, token, call, sent_after_a_start(running, call), reply_lost=point == "committed")


T, T2 = save_protocol.new_token(), save_protocol.new_token()


@pytest.fixture
def claims(tmp_path):
    return writer_lease.IdempotencyStore(tmp_path / "state" / "idempotency.sqlite")


class Store:
    """What the store answers when it is asked to settle a token, and the tokens that it was asked for."""

    def __init__(self, *, saved: bool, result: Any = None) -> None:
        self.saved, self.result, self.asked = saved, result, []

    def settle(self, token: str) -> save_settle.Settled:
        self.asked.append(token)
        return save_settle.Settled(token, self.saved, self.result)


def says_not_known_yet(error: OpError) -> None:
    assert (error.code, error.details["committed"]) == ("MUTATION_ACKNOWLEDGEMENT_PENDING", None)
    assert write_intake_kept.commit_answer(error) is None, "the intake reads it as a save that wrote nothing"


def locked() -> sqlite3.OperationalError:
    error = sqlite3.OperationalError("database is locked")
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    return error


@pytest.mark.parametrize("kill", ["kills", "finds none", "fails"])
@pytest.mark.parametrize("failure", [
    *(OpError(code, "invented", None, details={"committed": False}) for code in (
        "MUTATION_BUSY", "COLLECTION_STORE_BUSY", "COLLECTION_STORE_UNAVAILABLE", "WRITER_LEASE_REQUIRED", "WRITER_FENCED")),
    locked(), sqlite3.DatabaseError("disk image is malformed"), OSError("no such store"), RuntimeError("closed"),
], ids=lambda failure: getattr(failure, "code", type(failure).__name__))
def test_a_save_that_cannot_be_settled_is_not_known_yet_and_its_claim_stands(claims, monkeypatch, tmp_path, failure, kill):
    """Catches a second copy: the engine committed, the store could not be asked, and the person was told that nothing
    was saved. The retry then found no claim."""
    def fails(*_arguments: Any) -> Any:
        raise failure

    def killed(_root: Any) -> bool:
        if kill == "fails":
            raise PermissionError("the engine belongs to another")
        return kill == "kills"

    assert save_settle.claim(claims, "key", "digest", T)
    made: list[str] = []
    with monkeypatch.context() as unreachable:
        unreachable.setattr(save_settle, "_decide", fails)
        unreachable.setattr(save_door, "kill", killed)
        with pytest.raises(OpError) as refused:
            claims.run("key", "digest", lambda: made.append("again"), settle=partial(save_settle.settle, tmp_path))
    says_not_known_yet(refused.value)
    store = Store(saved=True, result={"path": PAGE})
    assert claims.run("key", "digest", lambda: made.append("again"), settle=store.settle)["path"] == PAGE
    assert (store.asked, made) == ([T], [])


def test_a_save_is_settled_after_it_spent_its_wait_on_the_engine(monkeypatch, tmp_path):
    """Catches a store that is not asked because the save has no wait left: the answer then says that nothing was
    written, and the engine may have committed."""
    asked: list[Any] = []

    def call(_work: Any, *, wake_maintenance: bool, _accept_until: float) -> save_settle.Settled:
        asked.append((write_intake.busy_wait_cap(), wake_maintenance, _accept_until > time.monotonic()))
        return save_settle.Settled(T, saved=True)

    monkeypatch.setattr(preview, "bound_writer", lambda _root: None)
    monkeypatch.setattr(runtime, "_server", lambda _root: SimpleNamespace(call=call))
    spent = write_intake._WAIT_CAP.set((time.monotonic() - 9, time.monotonic() - 1))
    try:
        assert save_settle.settle(tmp_path, T).saved
        assert write_intake.busy_wait_cap() < time.monotonic(), "the save's later steps wait as if it had just begun"
    finally:
        write_intake._WAIT_CAP.reset(spent)
    assert asked == [(None, False, True)]


@pytest.mark.parametrize("saved", [False, True])
def test_a_redeem_that_died_after_it_asked_the_core_ends_at_the_next_sweep(claims, saved):
    """Catches a kept save that stays "in progress" for days, because only a retry asked the store about its claim and a
    redeem has none."""
    assert save_settle.claim(claims, "key", "digest", T)
    assert claims.dead_redeem_claim("key", None) == ("open", None), "a reader asks no store"
    store, followed = Store(saved=saved, result=mutation_terminal.committed_terminal(
        {"path": PAGE}, request_id="request", receipt_id=None, idempotency_key=None) if saved else None), []
    standing, reply = claims.dead_redeem_claim(
        "key", None, settle=store.settle, follow=lambda settled: followed.append(settled.token) or settled.result)
    assert standing == ("applied" if saved else "uncommitted")
    assert reply is None or reply["path"] == PAGE
    assert store.asked == [T] and claims.open_token("key") is None
    assert followed == [T] * saved


@pytest.mark.parametrize("fails", [False, True])
def test_the_retry_that_settles_a_save_does_what_follows_a_commit_and_no_later_one_does(claims, fails):
    """Catches a recap whose reply lacks what this process adds to the core's terminal, for this retry or for the next
    one, and a save that stands and is answered with an error because a step after its commit failed."""
    store, followed = Store(saved=True, result={"path": PAGE}), []

    def follow(settled: save_settle.Settled) -> dict[str, Any]:
        followed.append(settled.token)
        if fails:
            raise OSError("no space is left")
        return {**settled.result, "ledger": "bound"}

    assert save_settle.claim(claims, "key", "digest", T)
    replies = [claims.run("key", "digest", lambda: "saved again", settle=store.settle, follow=follow) for _ in range(2)]
    assert replies == [{"path": PAGE, "replayed": True, **({} if fails else {"ledger": "bound"})}] * 2
    assert (store.asked, followed) == ([T], [T])


@pytest.mark.parametrize("by_core", [True, False], ids=["the core", "this process"])
def test_a_receipt_of_the_steps_after_a_commit_does_not_shorten_the_cores_answer(claims, by_core):
    """Catches a retry that hears less than the core stored, because the process died between the receipt of a step
    after the commit and the reply. A save that this process made has only its receipt, which then answers."""
    store = Store(saved=True, result={"path": PAGE} if by_core else None)

    def dies() -> None:
        # Only an attempt here has the secret of a receipt. The claim that the door makes for the core has none.
        assert claims.ask_core("key", T)
        raise SystemExit

    with pytest.raises(SystemExit):
        claims.run("key", "digest", dies, settle=store.settle)
    reply = claims.run("key", "digest", lambda: "saved again", settle=store.settle, commit_evidence=lambda *_: True,
                       resume_canonically_committed=lambda _stored: {"receipt": "graph"})
    assert reply == {**({"path": PAGE} if by_core else {"receipt": "graph"}), "replayed": True}
    assert store.asked == [T]


def test_a_reused_key_with_other_input_does_not_cancel_the_save_that_holds_it(claims):
    """Catches a first save that is lost while its core still works, because its key came again with other input."""
    assert save_settle.claim(claims, "key", "digest", T)
    assert not save_settle.claim(claims, "key", "digest", T2), "a second token would decide the same save"
    store = Store(saved=False)
    with pytest.raises(OpError) as refused:
        claims.run("key", "other digest", lambda: "saved again", settle=store.settle)
    assert refused.value.code == "IDEMPOTENCY_KEY_REUSED"
    assert store.asked == []


def left_standing(token: str) -> save_settle.Settled:
    """The answer for a save that did not land and whose file the service has taken up since."""
    return save_settle.Settled(token, saved=False, left=("Evidence/winch.csv",))


def test_a_save_whose_file_stands_without_it_is_unknown_and_not_made_again(claims):
    """Catches a file that is in the vault twice, once as the service took it up and once from the retry."""
    assert save_settle.claim(claims, "key", "digest", T)
    for named in (["Evidence/winch.csv"], None):  # the end of the claim is told once, and what it ended with stays
        with pytest.raises(OpError) as refused:
            claims.run("key", "digest", lambda: pytest.fail("saved again"), settle=left_standing)
        assert refused.value.code == "MUTATION_OUTCOME_UNKNOWN"
        assert refused.value.details.get("left_files") == named
    assert claims.open_token("key") is None


def test_a_save_that_the_intake_can_keep_waits_for_the_sweep_while_its_file_stands(claims):
    """Catches a retry that ends the claim as unknown before the intake holds the call: it runs again from such a claim."""
    assert save_settle.claim(claims, "key", "digest", T)

    def send() -> OpError:
        with pytest.raises(OpError) as refused:
            claims.run("key", "digest", lambda: pytest.fail("saved again"), settle=left_standing, unknown_hold=lambda: held)
        return refused.value

    held = None  # no row of the intake holds the call yet
    for _ in range(2):
        says_not_known_yet(send())
        assert claims.open_token("key") == T
    with claims._connect() as conn:
        row = claims._claim_row(conn, "key")
    with claims.dead_claim("key", row) as holder:
        assert claims.settle_dead_claim("key", holder, None, left_standing(T))
    held = OpError("MUTATION_OUTCOME_UNKNOWN", "not sent again", "Look first.")
    assert [send() is held, send() is held] == [True, True]


def test_a_redeem_whose_file_stands_without_it_is_not_told_as_unsaved(claims):
    """Catches a kept save that the person is asked to send again while its file is in the vault."""
    assert save_settle.claim(claims, "key", "digest", T)
    standing, _reply = claims.dead_redeem_claim("key", None, settle=left_standing)
    assert standing not in ("uncommitted", "missing", "open", "applied")
    assert claims.open_token("key") is None


@pytest.mark.parametrize(("key", "is_claimed"), [(None, False), ("key", True), ("key", False)])
def test_a_save_that_the_door_hands_over_is_not_made_while_its_file_stands(claims, key, is_claimed):
    """Catches the same for a request that the door passes on, which may have no key, or one whose claim is gone."""
    if is_claimed:
        assert save_settle.claim(claims, key, "digest", T)
    with save_settle.arriving(T), pytest.raises(OpError) as refused:
        claims.run(key, "digest", lambda: pytest.fail("saved again"), settle=left_standing)
    assert refused.value.code == "MUTATION_OUTCOME_UNKNOWN"


def test_a_claim_older_than_the_stored_outcomes_is_unknown_and_not_unsaved(claims, monkeypatch):
    """Catches a doubled save: the core drops an outcome after seven days, and its absence would then be cancelled."""
    assert save_settle.claim(claims, "key", "digest", T)
    later = claims.clock() + save_settle.CLAIM_SECONDS + 1
    monkeypatch.setattr(claims, "clock", lambda: later)
    store, made = Store(saved=False), []
    with pytest.raises(OpError) as refused:
        claims.run("key", "digest", lambda: made.append("saved again"), settle=store.settle)
    assert refused.value.code == "MUTATION_OUTCOME_UNKNOWN"
    assert (store.asked, made) == ([], [])


@pytest.mark.parametrize("saved", [False, True])
def test_a_save_that_fails_while_its_core_may_still_commit_keeps_its_claim(claims, saved):
    """Catches a retry that saves again because the claim was dropped with the call that had asked the core, and an
    error of that call that says nothing was written. The intake would then offer the save again under another key."""
    store, made = Store(saved=saved, result={"path": PAGE}), []

    def silent():
        assert claims.ask_core("key", T) and not claims.ask_core("key", T2), "a save has one token"
        raise OpError("WRITER_FENCED", "the lease is gone", None, details={"committed": False})

    def here():
        made.append(claims.ask_core("key", T2))
        return {"path": "here"}

    with pytest.raises(OpError) as failed:
        claims.run("key", "digest", silent, settle=store.settle)
    says_not_known_yet(failed.value)
    assert claims.run("key", "digest", here, settle=store.settle)["path"] == (PAGE if saved else "here")
    assert (store.asked, made) == ([T], [] if saved else [False]), "a settled save is not sent to the core again"


def test_a_save_that_the_core_refused_and_python_refuses_leaves_no_claim(claims):
    """Catches a caller who corrects a refused save and is told that its outcome is unknown."""
    store = Store(saved=False)

    def refused():
        assert claims.ask_core("key", T)
        claims.core_refused("key")
        raise OpError("INVALID", "wrong input", None)

    with pytest.raises(OpError, match="wrong input"):
        claims.run("key", "digest", refused, settle=store.settle)
    assert claims.run("key", "digest", lambda: "saved", settle=store.settle) == "saved"
    assert store.asked == []


@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("key", [None, "key"])
def test_a_save_that_the_door_hands_over_is_settled_before_it_runs(claims, key, saved):
    """Catches a save made twice when the door passes a request on after its core went silent. The save itself may
    run other mutations, and none of those may take its token."""
    store, made = Store(saved=saved, result={"path": PAGE}), []

    def operation():
        made.append((save_settle.arrived(), save_settle._SERVING.get().token))
        return {"path": "here"}

    with save_settle.arriving(T):
        reply = claims.run(key, "digest", operation, settle=store.settle)
    assert store.asked == [T]
    assert made == ([] if saved else [(None, T)])
    assert reply["path"] == (PAGE if saved else "here")


class _Death(BaseException):
    """The process of the save ends here."""


def _journalled(root: Path, key: str, command: str, path: str, data: bytes, *, is_placed: bool) -> str:
    """Bind a token to the claim ``key``, and stage a file, name it in the journal and place it, as the engine and this process
    do. The token, for which no commit was made."""
    token = save_protocol.new_token()
    assert writer_lease.get_manager().idempotency.ask_core(key, token)
    stage = upload_stage.stage_root(root)
    stage.mkdir(parents=True, exist_ok=True, mode=0o700)
    part = stage / f"{token}.part"
    part.write_bytes(data)
    part.chmod(0o600)
    sha256 = hashlib.sha256(data).hexdigest()
    journal = connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME) / f"{token}.jsonl"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("".join(json.dumps(line) + "\n" for line in (
        {"token": token, "command": command, "args": {}},
        {"original": path, "sha256": sha256, "inode": part.stat().st_ino})))
    if is_placed:
        assert save_place.place(root, [], [{
            "from": {"staged": part.name}, "to": path, "sha256": sha256,
            "witness": list(held_fs.stat_witness(part.stat())), "over": None}], time.monotonic() + 60) == ("all", None)
    return token


@pytest.mark.parametrize(("dies", "taken_up", "stands"), [
    ("before the file has its name", False, False), ("after it", False, False), ("after it", True, True)])
def test_a_file_that_the_importer_took_up_before_its_save_was_settled_is_named(
    served: Path, monkeypatch: pytest.MonkeyPatch, dies: str, taken_up: bool, stands: bool,  # noqa: F811
) -> None:
    """Catches a file that stays in the vault without its page and that nobody hears of, and a save that is told as made
    in no part while its file stands."""
    path, text, principal = "Evidence/Harbor watch/Lamp logs/winch.csv", b"winch,turns\nnorth,9\n", local_owner_principal(surface="mcp")
    path = (kb_root(served).relative_to(served) / path).as_posix()
    asked: list[str] = []

    def core(_manager: Any, root: Path, _public: str, _wire: Any, _token: str, *, key: str, **_named: Any) -> dict[str, Any]:
        """Stage and place the file as the engine and this process do, and die."""
        asked.append(_journalled(root, key, "save_evidence", path, text, is_placed=dies == "after it"))
        raise _Death

    monkeypatch.setattr(held_uploads, "_bindings", lambda: ("invented owner",))
    monkeypatch.setattr(save_route, "is_on", lambda _command: True)
    monkeypatch.setattr(save_route, "_announce", lambda _root: None)
    monkeypatch.setattr(save_route, "_pass_unproven", lambda *_arguments: None)
    monkeypatch.setattr(save_route, "_save", core)
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "preserve_artifacts")
    with request_scope(principal):
        file = held_uploads.hold(served, io.BytesIO(text), lane="evidence", filename="winch.csv", content_type="text/csv",
                                 max_bytes=1024)["file"]

    def send() -> Any:
        with request_scope(principal):
            return writer_lease.invoke_command(
                command, served, idempotency_key="key", scope="Harbor watch", category="Lamp logs", files=[file])

    with monkeypatch.context() as dying:
        dying.setattr(client_artifacts, "_release_staged", lambda *_arguments, **_named: None)
        with pytest.raises(_Death):
            send()
    if taken_up:
        Importer(served, run=lambda work: work(preview.bound_writer(served))).import_paths([path])
        with pytest.raises(OpError) as refused:
            send()
        assert refused.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
        assert len(asked) == 1, "a second copy"

    assert write_intake_sweep.sweep(served) == 1
    assert (served / path).exists() == stands

    with sqlite3.connect(write_intake.store_path(served)) as conn:
        [(ref, error)] = conn.execute("SELECT id, error FROM intake").fetchall()
    assert (json.loads(error)["code"] == "MUTATION_OUTCOME_UNKNOWN") == stands
    monkeypatch.setattr(write_intake, "drainer_for", lambda _root: "a service that serves replies")
    monkeypatch.setattr(write_intake_kept, "person_parts_on", lambda: True)
    with request_scope(principal):
        notice = _notice_for(served, principal)
        answer = write_intake.read(served, write_intake.ref_for(ref), principal=principal)
    assert (path in notice) == stands
    assert (path in answer["user_summary"]) == stands
    assert answer["queued_write"].get("left_files") == ([path] if stands else None)
    [token] = asked
    assert [save_settle.settle(served, token).left for _ in range(2)] == [(path,) if stands else ()] * 2, "a later settling differs"


@pytest.mark.parametrize("since", ["nothing", "the importer took it up", "it had landed"])
def test_an_export_whose_process_died_is_made_once_or_its_file_is_named(
    served: Path, monkeypatch: pytest.MonkeyPatch, since: str,  # noqa: F811
) -> None:
    """Catches a pack that a dead core left in the way of its own retry, one that stays without a word to the caller who
    sends the export again, and a landed export that the retry makes once more or follows in another way than its own call."""
    path, made_by_the_core = record.export_rel("lamp-care", "1.0.0"), b"an invented zip"
    page = kb_root(served) / "Skills/lamp-care/SKILL.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\nname: lamp-care\ndescription: Use when a lamp is cleaned.\n---\n\n# Lamp care\n\n1. Clean it.\n")
    Importer(served, run=lambda work: work(preview.bound_writer(served))).import_paths([page.relative_to(served).as_posix()])
    call = {"action": "export", "pack": "lamp-care", "selection": {
        "version": "1.0.0", "title": "Lamp care", "description": "Keeps invented lamps clean.",
        "skills": [page.relative_to(served).as_posix()]}}
    leaf = {"operation": "manage_packs", "status": "written", "written": True, "path": path, "outcome": "Exported."}
    asked: list[str] = []

    def core(_manager: Any, root: Path, public: str, _wire: Any, _token: str, *, key: str, **_named: Any) -> dict[str, Any]:
        """Place the zip and die. A core that finds the token cancelled leaves the next export to Python."""
        if asked:
            raise save_route._Passed("args_unported")
        asked.append(_journalled(root, key, public, path, made_by_the_core, is_placed=True))
        if since == "it had landed":
            terminal = {"request_id": key, "state": "committed", "leaf_result": leaf}
            with preview.bound_writer(root).handle.transaction(collection_free=True) as tx:
                tx.executemany("INSERT INTO store_meta(key, value) VALUES (?, ?)", [
                    (save_settle.OUTCOME + asked[0], save_settle.SAVED),
                    (save_settle.RESULT + asked[0], json.dumps({"terminal": terminal, "intents": [{"wrote": []}]}))])
        raise _Death

    monkeypatch.setattr(save_route, "is_on", lambda _command: True)
    monkeypatch.setattr(save_route, "_announce", lambda _root: None)
    monkeypatch.setattr(save_route, "_pass_unproven", lambda *_arguments: None)
    monkeypatch.setattr(save_route, "_save", core)
    followed: list[Any] = []
    follow = save_door.follow_saved
    monkeypatch.setattr(save_door, "follow_saved", lambda root, reply: followed.append(reply.terminal["leaf_result"]) or follow(root, reply))
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "manage_packs")

    def send(**more: Any) -> Any:
        with request_scope(local_owner_principal(surface="mcp")):
            return writer_lease.invoke_command(command, served, idempotency_key="key", **call, **more)

    with request_scope(local_owner_principal(surface="mcp")):
        listed = operations.run(served, "export", pack=call["pack"], selection=call["selection"])["listed"]
    accept = [item["id"] for item in listed]
    with pytest.raises(_Death):
        send(accept=accept)
    assert (served / path).read_bytes() == made_by_the_core

    if since == "the importer took it up":
        Importer(served, run=lambda work: work(preview.bound_writer(served))).import_paths([path])
        with pytest.raises(OpError) as refused:
            send(accept=accept)
        assert (refused.value.code, refused.value.details["left_files"]) == ("MUTATION_OUTCOME_UNKNOWN", [path])
        assert path in refused.value.message
    else:
        answer = send(accept=accept)
        # The terminal of this core lacks what a real one says of its request, so a replay shows it whole.
        assert answer.get("leaf_result", answer)["path"] == path
    assert ((served / path).read_bytes() == made_by_the_core) == (since != "nothing")
    assert [zip_file.name for zip_file in (served / path).parent.iterdir()] == [Path(path).name]
    assert followed == ([leaf] if since == "it had landed" else [])


def test_a_file_is_taken_back_only_once_the_cancelling_of_its_save_is_committed(
    served: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """Catches a save that stands without its file. A core that is killed in its COMMIT can leave a commit that only the next
    opening of the store finds, and the file was gone when this process died before its own commit."""
    path, token = record.export_rel("lamp-care", "1.0.0"), save_protocol.new_token()
    monkeypatch.setattr(save_protocol, "new_token", lambda: token)
    monkeypatch.setattr(writer_lease.get_manager().idempotency, "ask_core", lambda *_arguments: True)
    _journalled(served, "key", "manage_packs", path, b"an invented zip", is_placed=True)
    take_back, seen = save_settle._take_back, []

    def dying(*arguments: Any) -> tuple[str, ...]:
        with sqlite3.connect(connection.store_path(served)) as other:
            seen.extend(other.execute("SELECT value FROM store_meta WHERE key = ?", (save_settle.OUTCOME + token,)))
        raise _Death

    monkeypatch.setattr(save_settle, "_take_back", dying)
    with pytest.raises(_Death):
        save_settle.settle(served, token)
    assert seen == [(save_settle.CANCELLED,)]
    assert (served / path).exists()
    monkeypatch.setattr(save_settle, "_take_back", take_back)
    assert save_settle.settle(served, token).left == ()
    assert not (served / path).exists(), "the next settling takes it back"
