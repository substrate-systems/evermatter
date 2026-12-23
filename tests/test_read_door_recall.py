"""What the read door adds for a recall (design D10): the state that it needs first, what its caller is told once, what
it leaves the worker to count, and what the shadow makes of a recall.

The engine is the stand-in of ``test_read_door_serve``. ``native/test_read_door_recall.py`` asks the real one.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from test_browse_listing_pages import _deny_unrelated_folder_to_owner
from test_read_door_serve import OTHER, PAGE, ask  # noqa: F401 - the fixture is used by name
from test_read_door_shadow import mcp, shadow  # noqa: F401 - the fixture is used by name

from evermatter import (
    command_surface,
    commands,
    context_task,
    due_state,
    episode_nudge,
    query_log,
    read_door,
    read_door_control,
    read_door_serve,
    read_door_state,
    read_engine_recall_day,
    read_engine_recall_state,
    read_engine_search_state,
    served_context,
    upkeep,
    vocabulary_delta,
)
from evermatter.governance import principal
from evermatter.read_door_process import DOOR
from evermatter.read_door_shadow import Compared, Read, compare, settled

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

TURN = "How do we deploy?"
WORDS = {"new": 1, "entries": [{"registry": "relations", "key": "vault.moors", "label": "Moors"}]}
CLAIM = {"kind": "claim", "scope": vocabulary_delta.SCOPE, "value": "b" * 24, "previous": "a" * 24,
         "block": "vocabulary_delta", "chars": 90}
LOGGED = {"kind": "query_log", "tool": "activate_context", "trigger": "user_turn"}


def packet(**more):
    return {
        "user_summary": "Memory found one lead for this message.", "map": {"generation": "g1", "items": []},
        "turn_slice": {"state": "ready", "items": [{"ref": "evermatter://memory/00000000-0000-4000-8000-0000000000a1"}]},
        "budget": {"limit_chars": 6000, "used_chars": 1000}, **more}


@pytest.fixture
def recall(ask, monkeypatch):  # noqa: F811
    """Ask the door for a recall of one page, which the engine answers with ``reply``."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", "on")
    monkeypatch.setattr(command_surface, "mcp_caller_identity", lambda: {
        "client_name": "chatgpt", "client_version": "1", "transport": "http", "session_id": None})
    monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: "principal:abc")
    monkeypatch.setattr(read_engine_search_state, "search_frame_state", lambda _root: {
        "vectors": None, "images": None, "values": {"file": ".values.sqlite"}})
    monkeypatch.setattr(read_engine_recall_state, "recall_frame_state", lambda _root, args: {
        "files": {"activation": ".activation.sqlite"}, "turn": args["turn"]})
    monkeypatch.setattr(read_engine_recall_day, "answers", lambda _root, purpose: f"answers for {purpose}")
    copy = read_door_state.Copy()
    copy.number, copy.facts = 4, {"dreamer": {"delivering": True, "failure": None}}
    monkeypatch.setattr(read_door_state, "COPY", copy)
    monkeypatch.setattr(read_door_state, "_held", 0.0)
    DOOR.link.state = 4
    episode_nudge.reset_state()
    monkeypatch.setattr(upkeep, "_LAST_SEEN", type(upkeep._LAST_SEEN)())

    def asked(reply=None, records=({"path": PAGE},), intents=(LOGGED,), arguments=None, **steps):
        return ask("activate_context", {"turn": TURN, **(arguments or {})}, packet() if reply is None else reply, records,
                   intents=intents, **steps)

    yield asked
    episode_nudge.reset_state()


def test_a_recall_that_is_answered_leaves_the_worker_what_its_own_would(ask, recall, vault, tmp_path, monkeypatch):  # noqa: F811
    """Catches a recall that no log, no later check of its use and no count of the caller's recalls ever sees, and an
    engine that is not told of the files, the state or the questions that a recall needs."""
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    block = {**context_task.empty("ready"), "candidates": [{"title": "Deploy"}, {"title": "Backoff"}]}
    way, reply, receipts = recall({**packet(), "task_context": block}, arguments={"session": "one"})
    assert way == "served" and len(receipts) == 1
    frame = ask.frames[-1]
    assert frame["state"]["recall"]["turn"] == TURN and "values" in frame["state"]["search"]
    assert frame["answer"] == "answers for None" and "governance" in frame["digests"]
    left = ask.attempts[-1].intents
    assert [intent["kind"] for intent in left] == ["served_context", "recalled", "query_log"]
    assert not (tmp_path / "logs/activations.jsonl").exists() and not served_context.sidecar_path(vault).exists()
    assert json.loads(json.dumps(left)) == left, "all of it goes over the link"
    assert episode_nudge._STATE and upkeep._LAST_SEEN, "the door counts its own recall at once"

    episode_nudge.reset_state()
    upkeep._LAST_SEEN.clear()
    monkeypatch.setattr(read_door_state, "COPY", None)
    for intent in left:
        read_door_control._record(vault, json.loads(json.dumps(intent)))
    assert [count for count, _ in episode_nudge._STATE.values()] == [1] and len(upkeep._LAST_SEEN) == 1
    with closing(sqlite3.connect(served_context.sidecar_path(vault))) as kept:
        [(identifier, generation, refs)] = kept.execute("SELECT id, map_generation, slice_refs FROM served_context")
    assert identifier == reply["served_context_id"] and generation == "g1" and "0000000000a1" in refs
    log = tmp_path / "logs/activations.jsonl"
    [doors] = map(json.loads, log.read_text(encoding="utf-8").splitlines())
    log.unlink()
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        query_log.log_activation_call(vault, packet=reply, session="one", duration_ms=1.0,
                                      conversation=doors["conversation"], trigger="user_turn",
                                      task_context_guard={"kept": 2, "found": 2, "ms": 0, "stop": None})
    [own] = map(json.loads, log.read_text(encoding="utf-8").splitlines())
    own_to_each = {"ts", "ts_utc", "request_id", "duration_ms"}
    assert {name: value for name, value in doors.items() if name not in own_to_each} == {
        name: value for name, value in own.items() if name not in own_to_each}


def test_new_vocabulary_is_told_to_one_of_two_recalls_and_again_after_one_that_did_not_leave(ask, recall, monkeypatch):  # noqa: F811
    """Catches a conversation that hears of a new entry twice, and one that never hears of it, because the recall that
    claimed it went to the worker after all."""
    claimed, given_back = [], []
    monkeypatch.setattr(due_state, "claim", lambda scope, value, **how: claimed.append((scope, value, how["previous"])) or won)
    monkeypatch.setattr(due_state, "release", lambda scope, value, **how: given_back.append((scope, value, how["previous"])))
    told = lambda: packet(vocabulary_delta=dict(WORDS), budget={"limit_chars": 6000, "used_chars": 1090})  # noqa: E731
    won = True
    way, reply, _ = recall(told(), intents=[CLAIM, LOGGED])
    assert way == "served" and reply["vocabulary_delta"] == WORDS and not given_back
    assert not any(intent["kind"] == "claim" for intent in ask.attempts[-1].intents)
    won = False
    way, reply, _ = recall(told(), intents=[CLAIM, LOGGED])
    assert way == "served" and "vocabulary_delta" not in reply and reply["budget"]["used_chars"] == 1000
    won = True
    monkeypatch.setattr(read_door, "REPLY_BYTES", 10)
    assert recall(told(), intents=[CLAIM, LOGGED])[0] == "reply_too_large"
    ask.attempts[-1].take_back()
    assert given_back == [claimed[-1]] == [(vocabulary_delta.SCOPE, "b" * 24, "a" * 24)]


def test_a_copy_of_a_recall_tells_and_counts_nothing(ask, recall, vault, monkeypatch):  # noqa: F811
    """Catches a shadow that takes the vocabulary from the caller, or counts each recall twice."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", "shadow")
    monkeypatch.setattr(due_state, "claim", lambda *_a, **_k: pytest.fail("a copy claimed"))
    way, reply, _ = recall(packet(vocabulary_delta=dict(WORDS)), intents=[CLAIM, LOGGED], shadow=True)
    assert way == "served" and reply["vocabulary_delta"] == WORDS
    assert [intent["kind"] for intent in ask.attempts[-1].intents] == ["query_log"]
    assert not episode_nudge._STATE and not upkeep._LAST_SEEN and not served_context.sidecar_path(vault).exists()
    [ours] = (intent for intent in ask.attempts[-1].intents if intent["kind"] == "query_log")
    assert workers_marks(vault, reply) == [read_door.mark({name: ours[name] for name in LOGGED})]


def workers_marks(vault, reply):
    """What the worker's own recall says that it leaves to record, when the answer is only compared."""
    marks = []
    token = read_door._LEFT.set(marks)
    try:
        query_log.log_activation_call(vault, packet=reply, trigger=LOGGED["trigger"])
    finally:
        read_door._LEFT.reset(token)
    return marks


def test_a_served_recall_is_compared_by_what_the_worker_leaves_and_still_leaves_its_own_row(ask, recall, vault):  # noqa: F811
    """Catches a right recall that counts as wrong, and gives its command back to the worker, because the door logs it in
    a row of its own, and a comparison that costs the recall that row."""
    assert recall()[0] == "served"
    plain, noted = ask.attempts[-1].intents, ask.attempts[-1].noted
    assert noted is None, "no comparison asks for it"
    way, reply, _ = recall(sampled=True)
    attempt = ask.attempts[-1]
    assert way == "served" and [intent["kind"] for intent in attempt.intents if intent["kind"] != "receipt"] == [
        intent["kind"] for intent in plain]
    assert [read_door.mark(intent) for intent in attempt.noted if intent["kind"] != "receipt"] == workers_marks(vault, reply)
    assert [intent for intent in attempt.noted if intent["kind"] == "receipt"], "the receipts are compared as well"


def test_a_recall_repeated_for_the_shadow_is_nobodys_recall(vault, tmp_path, monkeypatch):
    """Catches a comparison that brings the advice to save an episode nearer, and one that fills the log twice."""
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    monkeypatch.setattr(episode_nudge, "on_activation", lambda _root: pytest.fail("it counted"))
    monkeypatch.setattr(upkeep, "for_packet", lambda *_a, **_k: pytest.fail("it delivered"))
    monkeypatch.setattr(vocabulary_delta, "for_packet", lambda *_a, **_k: pytest.fail("it told"))
    token = read_door._AGAIN.set(True)
    try:
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            commands.op_activate_context(vault, turn=TURN)
    finally:
        read_door._AGAIN.reset(token)
    assert not (tmp_path / "logs/activations.jsonl").exists() and not served_context.sidecar_path(vault).exists()


def test_a_recall_that_the_engine_never_answers_does_not_wait(ask, recall, monkeypatch):  # noqa: F811
    """Catches a caller who waits for the frame, a slot and the engine, only to be sent to the worker, and a recall that
    is framed by state that the worker already replaced."""
    assert recall()[0] == "served" and len(ask.frames) == 1
    monkeypatch.setattr(read_door_serve, "_slot", lambda *_: pytest.fail("it took a slot"))
    for more in ({"anchor": PAGE}, {"pending_write_refs": ["x"]}, {"include_timings": True},
                 {"turn": " ", "trigger": "task_refresh"}, {"turn": "", "conversation": {"working_set": ["x"]}}):
        assert recall(arguments=more)[0] == "args_unported", more
    for state in (5, None):
        monkeypatch.setattr(DOOR, "link", SimpleNamespace(lease=DOOR.link.lease, state=state))
        assert recall()[0] == "recall_state_behind"
    DOOR.link.state = 4
    monkeypatch.setattr(read_door_state, "COPY", None)
    assert recall()[0] == "recall_state_behind"
    assert len(ask.frames) == 1


def test_a_rule_that_changes_while_the_engine_recalls_keeps_the_packet_back(recall, vault):
    """Catches a packet that was put together for a reader of the whole vault, and leaves for one who no longer is."""
    assert recall()[0] == "served"
    way, _, receipts = recall(meanwhile=lambda: _deny_unrelated_folder_to_owner(vault))
    assert way in ("withheld", "governance_moved") and receipts == []
    way, _, receipts = recall(records=[{"path": OTHER}], before_append=lambda: None)
    assert way == "served"


def test_the_shadow_names_what_a_caller_is_told_once_and_compares_the_rest(shadow):  # noqa: F811
    """Catches a shadow that calls every first recall different, one that counts such a part as equal, and one that
    leaves a difference beside it out."""
    plain, told = packet(), packet(vocabulary_delta=WORDS, episode_due={"rule": "save"})
    found = compare(mcp(told), mcp(plain), recall=True)
    assert found == Compared("same", ("not_compared:episode_due", "not_compared:vocabulary_delta"))
    assert compare(mcp(told), mcp(plain)).verdict == "differs", "no other read may leave a part out"
    assert compare(mcp(plain), mcp(plain), recall=True) == Compared("same")
    wrong = compare(mcp(told), mcp({**plain, "limits": ["Recent changes may not be searchable yet."]}), recall=True)
    assert wrong.verdict == "differs" and "$.reply.limits:extra" in wrong.classes
    full = {"diagnostics": {"budget": {"limit_chars": 6000, "used_chars": 1000}}}
    fuller = {"diagnostics": {"budget": {"limit_chars": 6000, "used_chars": 1090}, "upkeep": {"items": []}}}
    assert compare(mcp(fuller), mcp(full), recall=True) == Compared("same", ("not_compared:upkeep",))
    assert compare(mcp(full), mcp({"diagnostics": {"budget": {"limit_chars": 6000, "used_chars": 1001}}}),
                   recall=True).verdict == "differs", "the counts are left out only beside such a part"

    settle = lambda one: settled(one, moved=False, marked=True, again=False)  # noqa: E731
    shadow.keep([Read("activate_context", compared=settle(one), input=str(at)) for at, one in enumerate((found, wrong))], [])
    status = shadow.summary()["activate_context"]
    assert status["same"]["count"] == 1 and status["parts_not_compared"] == {"episode_due": 2, "vocabulary_delta": 2}
    assert not [name for seen in status["classes"].values() for name in seen if "not_compared" in name]
    assert not [reason for reason in status["blocks_a_switch"] if "not_compared:" in reason]
