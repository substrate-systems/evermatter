"""A save that the save core was asked for lands exactly once, wherever a process dies.

The serving process starts a core for one save under a token, and the core's process is really killed at one
point of its transaction. The client then sends the same call again. Each test names the failure it would catch:
a save lost, made twice, or answered as unknown although the store can prove it.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest
from hard_kill import KILLED
from test_store_second_writer import (  # noqa: F401
    Process,
    _note,
    arranged,
    refusal,
    serve,
    template,
)

from evermatter import (
    mutation_lock,
    mutation_terminal,
    save_door,
    save_protocol,
    save_settle,
    write_intake,
    write_intake_kept,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import preview, runtime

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


def proven(service: Process) -> set[str]:
    """The outcome of every save that the store calls saved."""
    return {key for (key,) in service.ask(
        "rows", "SELECT key FROM store_meta WHERE key GLOB 'core.outcome.*' AND value = 'saved'")}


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


def landed_once(
    service: Process, token: str, call: tuple, reply: Any, *, by_core: bool = False, reply_lost: bool = False,
) -> None:
    """The save's answer and its retry's. ``reply_lost`` when the process died before it could keep the reply.

    ``by_core`` when the core committed the save under ``token``. A save that this process made after the core has a
    token of its own, and the core's stays ``cancelled`` for ever: under it nothing was saved.
    """
    for answer in (reply, service.ask("call", *call)):
        assert refusal(answer) == (LOST_REPLY if reply_lost else None), answer
    assert copies(service, call) == 1
    assert outcome(service, token) == ["saved" if by_core else "cancelled"]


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
    landed_once(running, token, call, reply, by_core=True, reply_lost=True)


def test_a_committed_save_is_answered_with_the_reply_that_its_core_stored(service):
    """Catches a retry that is told less than the save's own reply said."""
    running, _restarted = service
    token = save_protocol.new_token()
    assert running.ask("core", "committed", token, {"path": PAGE, "mutated": True}, *NOTE) == {"died": KILLED}
    assert running.ask("settle")
    reply = running.ask("call", *NOTE)
    assert reply["reply"]["title"] == "Kelp survey", reply
    landed_once(running, token, NOTE, reply, by_core=True)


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


def sent_after_a_start(service: Process, call: tuple) -> Any:
    """The answer of a process that has just started. A client sends a save again that it refuses until it is warm."""
    ends = time.monotonic() + 60
    while refusal(answer := service.ask("call", *call)) == "MUTATION_WARMING" and time.monotonic() < ends:
        time.sleep(0.2)
    return answer


@pytest.mark.parametrize("call", [NOTE, RECORD], ids=["page", "row"])
@pytest.mark.parametrize("point", ["before", "whole", "committed"])
def test_a_service_that_dies_serving_a_cancelled_save_leaves_it_to_the_next_one(service, point, call):
    """The next service reads the save as this one left it: the claim names the token of the save that runs here."""
    running, restarted = service
    token, saved = save_protocol.new_token(), proven(running)
    assert running.ask("core", "before", token, None, *call) == {"died": KILLED}
    assert running.ask("end at", point)
    with pytest.raises(AssertionError):
        running.ask("call", *call)
    running = restarted()
    assert outcome(running, token) == ["cancelled"]
    assert len(proven(running) - saved) == (point == "committed")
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
    OpError("MUTATION_BUSY", "invented", None, details={"committed": False, "holder": {"holder_kind": "external"}}),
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


class Core:
    """A core that the door has registered. Its kill frees the boundary, if it was the core that held it."""

    def __init__(self, held: Any = None) -> None:
        self.held, self.killed = held, 0

    def close(self) -> None:
        """It holds no connection."""

    def kill(self) -> None:
        self.killed += 1
        if self.held is not None:
            self.held.close()


@pytest.mark.parametrize("recorded", [True, False], ids=["another writer", "the core"])
def test_only_a_core_that_holds_the_boundary_itself_is_ended(monkeypatch, tmp_path, recorded):
    """A core that does not hold the vault boundary goes on, for it answers reads too, however long another process
    holds the boundary."""
    monkeypatch.setattr(save_settle, "CORE_HOLD_SECONDS", 0.2)
    writer = SimpleNamespace(connection=SimpleNamespace(execute=lambda _sql: pytest.fail("the boundary is not held")))
    monkeypatch.setattr(preview, "bound_writer", lambda _root: writer)
    coordinator = writer_lease.active_manager()._mutation_coordinator_for(tmp_path.resolve())
    with coordinator.hold(operation="first"):
        record = coordinator.metadata_path.read_text(encoding="utf-8")
    # Its own description of the lock file, as another process has one.
    with open(coordinator.lock_path, "ab") as held:
        assert mutation_lock._try_os_lock(held)
        if recorded:
            coordinator.metadata_path.write_text(record, encoding="utf-8")
        core = Core(None if recorded else held)
        monkeypatch.setitem(save_door._CORES, tmp_path.resolve(), core)
        with pytest.raises((OpError, pytest.fail.Exception)) as ended:
            save_settle.settle(tmp_path, T)
    assert core.killed == (0 if recorded else 1)
    if recorded:
        says_not_known_yet(ended.value)
    else:
        assert "the boundary is not held" in str(ended.value), "the settling did not come to the store after the kill"


@pytest.mark.parametrize("stands", ["saved", "cancelled"])
def test_a_settling_that_finds_the_save_moves_the_generation_before_others_write(monkeypatch, tmp_path, stands):
    """The next save starts from the store as the core's commit left it, also when the core ended before it said so."""
    root = tmp_path.resolve()
    store = sqlite3.connect(":memory:")
    store.execute("CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    if stands == "saved":
        store.execute("INSERT INTO store_meta VALUES (?, 'saved')", (save_settle.OUTCOME + T,))

    @contextmanager
    def transaction(**_options: Any) -> Any:
        yield store

    writer = SimpleNamespace(connection=store, handle=SimpleNamespace(transaction=transaction))
    monkeypatch.setattr(preview, "bound_writer", lambda _root: writer)
    manager = writer_lease.active_manager()
    moved: list[bool] = []
    bump = writer_lease._bump_commit_generation

    def bumped(*arguments: Any, **options: Any) -> None:
        moved.append(manager._mutation_coordinator_for(root).snapshot()["state"] == "held")
        bump(*arguments, **options)

    monkeypatch.setattr(writer_lease, "_bump_commit_generation", bumped)
    mark = writer_lease.commit_mark(root)
    assert save_settle.settle(root, T).saved is (stands == "saved")
    assert moved == ([True] if stands == "saved" else []), "the number moves while the boundary is held"
    assert (writer_lease.commit_mark(root) != mark) is (stands == "saved")
    assert writer_lease.only_this_process_committed_since(root, mark) is (stands == "cancelled"), (
        "the core's commit counts as one of this process")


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


@pytest.mark.parametrize("saved", [False, True])
def test_a_claim_of_any_age_is_settled_from_the_store(claims, monkeypatch, saved):
    """The store answers for a save of any age, and a resend of one that it holds as cancelled runs.

    This test replaced one that expected `MUTATION_OUTCOME_UNKNOWN` for each claim older than six days. The core dropped
    an outcome after seven days then, so a missing one proved nothing. Nothing drops one any more, so what the store
    says holds at any age.
    """
    assert save_settle.claim(claims, "key", "digest", T)
    assert claims.settled_below() == T
    later = claims.clock() + 40 * 86_400
    monkeypatch.setattr(claims, "clock", lambda: later)
    store = Store(saved=saved, result={"path": PAGE})
    reply = claims.run("key", "digest", lambda: "saved here", settle=store.settle)
    assert reply == ({"path": PAGE, "replayed": True} if saved else "saved here")
    assert store.asked == [T] and claims.settled_below() > T


@pytest.mark.parametrize("both_ask", [False, True])
def test_two_calls_at_once_make_a_cancelled_save_once(claims, monkeypatch, both_ask):
    """Two processes send the call again. One of them runs it and the other one reads that save, also when both have
    heard from the store that the first attempt saved nothing."""
    another, store, made, replies = writer_lease.IdempotencyStore(claims.path), Store(saved=False), [], {}
    asks, inside, go = threading.Event(), threading.Event(), threading.Event()
    wait = writer_lease.IdempotencyStore._wait_for_terminal

    def waits(held, *arguments, **options):
        if held is another:
            go.set()
        return wait(held, *arguments, **options)

    def first() -> dict[str, Any]:
        inside.set()
        assert go.wait(30), "the other call neither waits nor ends"
        made.append("first")
        return {"path": PAGE}

    def second() -> dict[str, Any]:
        made.append("second")
        return {"path": "a second one"}

    def late(token: str) -> save_settle.Settled:
        asks.set()
        assert inside.wait(30)
        return store.settle(token)

    monkeypatch.setattr(writer_lease.IdempotencyStore, "_wait_for_terminal", waits)
    assert save_settle.claim(claims, "key", "digest", T)
    # A command reads the answer of a save that is stored but not closed yet, and so do these calls.
    resumed = {"resume_canonically_committed": lambda stored: stored}
    calls = [
        threading.Thread(target=lambda: replies.update(
            first=claims.run("key", "digest", first, settle=store.settle, **resumed)), daemon=True),
        threading.Thread(target=lambda: replies.update(
            second=another.run("key", "digest", second, settle=late, **resumed)), daemon=True)]
    if both_ask:
        calls[1].start()
        assert asks.wait(30)
        calls[0].start()
    else:
        calls[0].start()
        assert inside.wait(30)
        calls[1].start()
    for call in calls:
        call.join(60)
    assert made == ["first"]
    assert replies == {"first": {"path": PAGE}, "second": {"path": PAGE, "replayed": True}}
    assert store.asked == [T] * (2 if both_ask else 1)


def by_an_older_release(claims, change: str, *values: Any) -> None:
    """Change the claim "key" as a release does that knows no token."""
    with claims._connect() as conn:
        assert conn.execute(f"UPDATE mutations SET {change} WHERE key = 'key'", values).rowcount == 1


def named_and_stopped(claims) -> None:
    """An attempt that named the token T in its claim and stopped."""
    def stops() -> None:
        assert claims.ask_core("key", T)
        raise SystemExit

    with pytest.raises(SystemExit):
        claims.run("key", "digest", stops)


@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("by_the_door", [False, True])
def test_a_claim_that_an_older_release_called_unknown_is_settled_by_its_token(claims, saved, by_the_door):
    """An older release may have ended the claim as unknown. Its token still stands there, and the store decides."""
    if by_the_door:
        assert save_settle.claim(claims, "key", "digest", T)
    else:
        named_and_stopped(claims)
    by_an_older_release(claims, "state = 'completed', result = ?, owner = NULL", writer_lease._OUTCOME_UNKNOWN_PAYLOAD)
    assert claims.dead_redeem_claim("key", None, read_timeout=1.0) == ("open", None), "it is not final"
    assert claims.settled_below() == T
    store = Store(saved=saved, result={"path": PAGE} if saved else None)
    reply = claims.run("key", "digest", lambda: "saved here", settle=store.settle)
    assert reply == ({"path": PAGE, "replayed": True} if saved else "saved here")
    assert store.asked == [T]


def test_a_token_that_an_earlier_attempt_named_says_nothing_about_a_later_one(claims):
    """An older release takes a claim and leaves the earlier token there. That token speaks for its own attempt only."""
    named_and_stopped(claims)
    by_an_older_release(claims, "attempt_id = 'another', commit_token = 'another'")
    store = Store(saved=False)
    assert claims.open_token("key") is None
    with pytest.raises(OpError) as unknown:
        claims.run("key", "digest", lambda: pytest.fail("saved again"), settle=store.settle)
    assert unknown.value.code == "MUTATION_OUTCOME_UNKNOWN" and store.asked == []


def test_the_store_of_an_older_release_takes_the_rule_for_the_input_of_an_unknown_claim(claims):
    """A claim that ends as unknown keeps its input."""
    with claims._connect() as conn:
        conn.execute("DROP TRIGGER mutations_clear_input")
        conn.execute("CREATE TRIGGER mutations_clear_input AFTER UPDATE OF state ON mutations "
                     "WHEN NEW.state = 'completed' BEGIN UPDATE mutations SET arguments = NULL WHERE key = NEW.key; END")
    upgraded = writer_lease.IdempotencyStore(claims.path)
    for key, result, kept in (("a", writer_lease._OUTCOME_UNKNOWN_PAYLOAD, "input"), ("b", b"another", None)):
        with upgraded._connect() as conn:
            conn.execute("INSERT INTO mutations(key, digest, state, updated_at, arguments) "
                         "VALUES (?, 'digest', 'executing', 1, 'input')", (key,))
            conn.execute("UPDATE mutations SET state = 'completed', result = ? WHERE key = ?", (result, key))
            assert conn.execute("SELECT arguments FROM mutations WHERE key = ?", (key,)).fetchone() == (kept,)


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
    assert store.asked == [T], "the store has the last word on a save that the core was asked for"
