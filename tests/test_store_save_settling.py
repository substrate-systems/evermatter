"""A save that the save core was asked for lands exactly once, wherever a process dies.

The serving process starts a core for one save under a token, and the core's process is really killed at one
point of its transaction. The client then sends the same call again. Each test names the failure it would catch:
a save lost, made twice, or answered as unknown although the store can prove it.
"""

from __future__ import annotations

import uuid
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

from evermatter import save_settle, writer_lease
from evermatter.cli_ops import OpError

pytestmark = pytest.mark.timeout(600)

# The client sends its key with the call. A claim, and so a token, exists only for a save that has one.
NOTE = (*_note("Kelp survey", "Kelp was counted along the breakwater.")[1:], "kelp-survey")
PAGE = "Insights/Kelp survey.md"
# By path: the service puts the path in place of a title before it forms the claim, so the door must do so too.
RECORD = ("add_record", {
    "collection": "Records/Harbor deliveries/_collection.md", "item": {"item": "kelp", "date": "2026-02-10", "quantity": 2},
    "why": "Invented delivery.",
}, "kelp-delivery")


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
    for answer in (reply, service.ask("call", *call)):
        assert refusal(answer) == (LOST_REPLY if reply_lost else None), answer
    assert copies(service, call) == 1
    assert outcome(service, token) in ([["saved"], ["cancelled"]] if service.ask("swept") else [["saved"]])


@pytest.mark.parametrize("call", [NOTE, RECORD], ids=["page", "row"])
@pytest.mark.parametrize("point", ["before", "after", "whole"])
def test_a_save_whose_core_died_before_its_commit_lands_once_here(service, point, call):
    """Catches a save that is lost, or answered as unknown, because the door's claim outlived its core."""
    running, _restarted = service
    token = uuid.uuid4().hex
    assert running.ask("core", point, token, None, *call) == {"died": KILLED}
    assert outcome(running, token) == [], "a rolled-back core left its outcome"
    landed_once(running, token, call, running.ask("call", *call))


@pytest.mark.parametrize("call", [NOTE, RECORD], ids=["page", "row"])
def test_a_save_that_its_core_committed_is_not_made_again(service, call):
    """Catches a second page or row for a save whose core died after COMMIT, before it could say so."""
    running, _restarted = service
    token = uuid.uuid4().hex
    assert running.ask("core", "committed", token, None, *call) == {"died": KILLED}
    reply = running.ask("call", *call)
    landed_once(running, token, call, reply, reply_lost=True)


def test_a_committed_save_is_answered_with_the_reply_that_its_core_stored(service):
    """Catches a retry that is told less than the save's own reply said."""
    running, _restarted = service
    token = uuid.uuid4().hex
    assert running.ask("core", "committed", token, {"path": PAGE, "mutated": True}, *NOTE) == {"died": KILLED}
    assert running.ask("settle")
    reply = running.ask("call", *NOTE)
    assert reply["reply"]["title"] == "Kelp survey", reply
    landed_once(running, token, NOTE, reply)


def test_a_core_that_comes_after_its_cancel_cannot_commit(service):
    """Catches a doubled save from a core that stalled before its transaction and went on after the retry."""
    running, _restarted = service
    token = uuid.uuid4().hex
    assert running.ask("core", "late", token, None, *NOTE) == "late"
    reply = running.ask("call", *NOTE)
    assert "UNIQUE constraint failed: store_meta.key" in running.ask("go")["refused"]
    landed_once(running, token, NOTE, reply)


def test_a_core_that_keeps_the_boundary_and_the_turn_is_killed_and_the_save_lands_here(service):
    """Catches a service that waits for ever behind a core that hangs inside its transaction."""
    running, _restarted = service
    token = uuid.uuid4().hex
    assert running.ask("core", "held", token, None, *NOTE) == "held"
    reply = running.ask("call", *NOTE)
    assert running.ask("go") == {"died": KILLED}
    landed_once(running, token, NOTE, reply)


@pytest.mark.parametrize("call", [NOTE, RECORD], ids=["page", "row"])
@pytest.mark.parametrize("point", ["before", "whole", "committed"])
def test_a_service_that_dies_serving_a_cancelled_save_leaves_it_to_the_next_one(service, point, call):
    """Catches a cancelled token read as unsaved after this process saved it, and as saved before it did."""
    running, restarted = service
    token = uuid.uuid4().hex
    assert running.ask("core", "before", token, None, *call) == {"died": KILLED}
    assert running.ask("end at", point)
    with pytest.raises(AssertionError):
        running.ask("call", *call)
    running = restarted()
    assert outcome(running, token) == ["saved" if point == "committed" else "cancelled"]
    landed_once(running, token, call, running.ask("call", *call), reply_lost=point == "committed")


T = "0" * 32
T2 = "1" * 32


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


def test_a_reused_key_with_other_input_does_not_cancel_the_save_that_holds_it(claims):
    """Catches a first save that is lost while its core still works, because its key came again with other input."""
    assert save_settle.claim(claims, "key", "digest", T)
    assert not save_settle.claim(claims, "key", "digest", "1" * 32), "a second token would decide the same save"
    store = Store(saved=False)
    with pytest.raises(OpError) as refused:
        claims.run("key", "other digest", lambda: "saved again", settle=store.settle)
    assert refused.value.code == "IDEMPOTENCY_KEY_REUSED"
    assert store.asked == []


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
    """Catches a retry that saves again because the claim was dropped with the call that had asked the core."""
    store, made = Store(saved=saved, result={"path": PAGE}), []

    def silent():
        assert claims.ask_core("key", T) and not claims.ask_core("key", T2), "a save has one token"
        raise OpError("MUTATION_ACKNOWLEDGEMENT_PENDING", "not known yet", None)

    def here():
        made.append(claims.ask_core("key", T2))
        return {"path": "here"}

    with pytest.raises(OpError):
        claims.run("key", "digest", silent, settle=store.settle)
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
