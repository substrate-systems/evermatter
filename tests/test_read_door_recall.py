"""What the read door adds for a recall (design D10): the state that it needs first, what its caller is told once, what
it leaves the worker to count, and what the shadow makes of a recall.

The engine is the stand-in of ``test_read_door_serve``. ``native/test_read_door_recall.py`` asks the real one.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import socket
import sqlite3
import threading
import time
from contextlib import closing, suppress
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from test_browse_listing_pages import _deny_unrelated_folder_to_owner
from test_hook_fetch_rows import KEY, _rows, built  # noqa: F401 - the fixture is used by name
from test_read_door_serve import (  # noqa: F401 - the fixture is used by name
    OTHER,
    PAGE,
    ask,
    replaces_a_source,
)
from test_read_door_shadow import mcp, shadow  # noqa: F401 - the fixture is used by name
from test_recall_reply_fits import _packet as large_packet
from test_recall_summary import _packet as summary_packet
from test_service_ingress import _scope

from evermatter import (
    __version__,
    activation_conventions,
    call_ledger,
    cli_ops,
    command_surface,
    commands,
    context_roles,
    context_task,
    context_views,
    disk_report,
    due_state,
    episode_nudge,
    hook_cadence_carrier,
    kbdir,
    latency_watch,
    media_brakes,
    query_log,
    read_door,
    read_door_control,
    read_door_ingress,
    read_door_recall,
    read_door_release,
    read_door_serve,
    read_door_state,
    read_engine_client,
    read_engine_recall_day,
    read_engine_recall_state,
    read_engine_search_state,
    recall_summary,
    reply_judge,
    served_context,
    structured_collections,
    upkeep,
    vocabulary_delta,
    working_set_runtime,
    write_intake_notice,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter._hooks import evermatter_retrieve_nudge as retrieve_hook
from evermatter.governance import (
    authorization_request,
    authorization_sessions,
    authorization_transport,
    principal,
)
from evermatter.read_door_process import DOOR, Gate
from evermatter.read_door_shadow import (
    Compared,
    Read,
    Shadow,
    asks_again,
    compare,
    forbidding,
    settled,
)
from evermatter.service_ingress import ServiceIngress

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

TURN = "How do we deploy?"
PLAN = "Knowledge Base/Planning/Berths/_collection.md"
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
        "files": {"activation": ".activation.sqlite"}, "turn": args.get("turn", "")})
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


def test_the_engine_gets_a_conversation_only_as_the_worker_reads_it(ask, recall):  # noqa: F811
    """Catches a door that sends the caller's own text on beside the one within its bounds and without credentials."""
    way, *_ = recall(arguments={"conversation": {"focus": "The heron left at dusk"}})
    frame = ask.frames[-1]
    assert way == "served" and frame["args"]["conversation"] is True and "heron" not in json.dumps(frame["args"])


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


def test_a_recall_from_older_rows_tells_the_worker_which_state_they_are_of(ask, recall, vault, monkeypatch):  # noqa: F811
    """Catches a vault that stays behind its last save, because the one process that can build never hears of it."""
    heard = []
    monkeypatch.setattr(working_set_runtime, "follow_lag", lambda root, state: heard.append((root, state)))

    def told(generation, **how):
        assert recall(packet(generation=generation), **how)[0] == "served"
        return [intent for intent in ask.attempts[-1].intents if intent["kind"] == "lagging"]

    older = {"freshness_key": "the state before the save", "index_stale": True}
    [notice] = told(older)
    read_door_control._record(vault, json.loads(json.dumps(notice)))
    assert heard == [(vault, "the state before the save")]
    assert told({"freshness_key": "the state of now"}) == [], "these rows follow the vault"
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", "shadow")
    assert told(older, shadow=True) == [], "the worker answers this recall itself"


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


@pytest.fixture
def connector(recall, vault, monkeypatch):
    """Ask as ``recall`` does, through the connector's own tool, which fits a short reply to its caller's size."""
    monkeypatch.setattr(disk_report, "warning", lambda _root: None)
    monkeypatch.setattr(read_door, "_dispatcher", read_door_serve.dispatch)
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    tool = command_surface.bind_vault(command.leaf, vault, command=command)
    monkeypatch.setattr(read_door_serve, "dispatch", lambda _command, _vault, **arguments: tool(**arguments))
    def fitted(reply, **how):
        records = [{"path": PAGE, "unit": ref} for _, ref in read_door_release._names(reply)]
        return recall(reply, records=records, **how)

    return fitted


def test_two_equal_recalls_that_were_cut_to_size_count_as_equal(ask, connector):  # noqa: F811
    """Catches a cut recall that can never count, because each reader mints an id for its receipt."""
    def cut():
        way, reply, _ = connector(large_packet(), sampled=True)
        assert way == "served" and "map" in reply["omitted"]
        return reply, ask.attempts[-1].fit_marks

    (ours, left), (theirs, kept) = cut(), cut()
    assert ours["served_context_id"] != theirs["served_context_id"]
    assert compare(mcp(ours), mcp(theirs), (left, kept), recall=True) == Compared("same")
    wrong = compare(mcp(ours), mcp({**theirs, "limits": ["Wrong warning."]}), (left, kept), recall=True)
    assert forbidding(wrong.verdict, wrong.classes)


def test_a_recall_that_is_cut_to_size_is_recorded_as_what_its_caller_holds(ask, connector, vault):  # noqa: F811
    """Catches a map that the reply left out and the worker's record names, so that no later recall sends it, and a
    door that writes the record itself."""
    _, reply, _ = connector(large_packet())
    assert ask.attempts[-1].served and "map" in reply["omitted"]
    left = [intent for intent in ask.attempts[-1].intents if intent["kind"] in ("served_context", "restated")]
    assert [intent["kind"] for intent in left] == ["served_context", "restated"]
    assert not served_context.sidecar_path(vault).exists()
    for intent, generation in zip(left, ("map-g", None), strict=True):
        read_door_control._record(vault, json.loads(json.dumps(intent)))
        with closing(sqlite3.connect(served_context.sidecar_path(vault))) as kept:
            rows = kept.execute("SELECT id, map_generation FROM served_context").fetchall()
        assert rows == [(reply["served_context_id"], generation)]


def test_new_vocabulary_is_claimed_only_by_a_reply_that_carries_it(ask, connector, monkeypatch):  # noqa: F811
    """Catches a notice that the cut took out of the only reply that would ever have held it, and one that stays in a
    reply although another recall of the conversation told it first."""
    block = {"entries": [{"registry": "relations", "key": f"studio.fires-{n}", "label": f"fires {n}"} for n in range(8)]}
    claimed, given_back, won = [], [], True
    monkeypatch.setattr(due_state, "claim", lambda _scope, value, **_: claimed.append(value) or won)
    monkeypatch.setattr(due_state, "release", lambda _scope, value, **_: given_back.append(value))
    small = large_packet(map=None, vocabulary_delta=block)
    small["skills"]["items"] = small["skills"]["items"][:2]
    claim = {**CLAIM, "chars": len(json.dumps(block))}

    _, reply, _ = connector(large_packet(map=None, vocabulary_delta=block), intents=[claim, LOGGED],
                            arguments={"max_chars": 2000})
    assert ask.attempts[-1].served and "vocabulary_delta" not in reply and not claimed
    ask.attempts[-1].take_back()
    assert not given_back, "nothing was claimed"

    _, reply, _ = connector(small, intents=[claim, LOGGED], arguments={"max_chars": 8000})
    assert reply["vocabulary_delta"] == block and claimed == [claim["value"]]
    ask.attempts[-1].take_back()
    assert given_back == claimed

    won = False
    _, reply, _ = connector(small, intents=[claim, LOGGED], arguments={"max_chars": 8000})
    assert ask.attempts[-1].served and "vocabulary_delta" not in reply and len(claimed) == 2


def test_a_recall_that_needs_more_room_is_the_workers(ask, connector, monkeypatch):  # noqa: F811
    """Catches a refusal that the door words, and that no log and no count of the worker ever sees."""
    monkeypatch.setattr(command_surface, "gateway_service_notice",
                        lambda: {"say": "Evermatter Cloud restarts tonight for an upgrade. " * 12})
    connector(large_packet(), arguments={"max_chars": 500})
    attempt = ask.attempts[-1]
    assert not attempt.served and attempt.reason == "refused"


def test_a_copy_of_a_recall_tells_and_counts_nothing(ask, recall, vault, monkeypatch):  # noqa: F811
    """Catches a shadow that takes the vocabulary from the caller, or counts each recall twice."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", "shadow")
    monkeypatch.setattr(due_state, "claim", lambda *_a, **_k: pytest.fail("a copy claimed"))
    way, reply, _ = recall(packet(vocabulary_delta=dict(WORDS)), intents=[CLAIM, LOGGED], shadow=True)
    assert way == "served" and reply["vocabulary_delta"] == WORDS
    intents = ask.attempts[-1].intents
    assert [intent["kind"] for intent in intents] == ["query_log", "claim", "vocabulary_proposal"]
    # The door adds to each intent the request and the client that it belongs to.
    plain = [{name: value for name, value in intent.items() if name not in ("request_id", "client")} for intent in intents]
    assert plain[1:] == [CLAIM, {"kind": "vocabulary_proposal", "block": WORDS}]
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
    # A credential that the filter takes out makes a receipt due.
    way, reply, _ = recall(packet(limits=["Authorization: Bearer " + "abcdef0123456789" * 3]), sampled=True)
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
    monkeypatch.setattr(vocabulary_delta, "pending", lambda *_a, **_k: pytest.fail("it read what is owed now"))
    monkeypatch.setattr(vocabulary_delta, "_claim", lambda *_a: pytest.fail("it told"))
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


def test_a_closed_page_behind_a_line_of_the_map_keeps_the_packet_back(recall, vault):
    """Catches a map that shows the title and the summary of a page that the reader may not see."""
    def whole(*lines):
        overflow = f"Not shown: 3. Domain maps: {context_views.TOPIC_REF_PREFIX}<domain key> for one domain."
        return packet(turn_slice={"state": "ready", "items": [{"ref": OTHER}]},
                      map={"ref": context_views.MAP_REF, "generation": "g1", "items": [*lines], "overflow": overflow})

    line = {"kind": "note", "title": "Deploy", "description": "How a deploy goes.", "ref": PAGE, "path": PAGE}
    both, other = [{"path": OTHER}, {"path": PAGE}], [{"path": OTHER}]
    assert recall(whole(line), both)[0] == "served"
    assert recall(whole(line), other)[0] == "unrecorded", "a line without the record of its page"
    _deny_unrelated_folder_to_owner(vault)
    assert recall(whole(line), both)[0] == "withheld"
    assert recall(whole(), other)[0] == "served", "control: the rule closes the one page"


def test_a_rule_that_changes_while_the_engine_recalls_keeps_the_packet_back(recall, vault):
    """Catches a packet that was put together for a reader of the whole vault, and leaves for one who no longer is."""
    assert recall()[0] == "served"
    way, _, receipts = recall(meanwhile=lambda: _deny_unrelated_folder_to_owner(vault))
    assert way in ("withheld", "governance_moved") and receipts == []
    assert recall(records=[{"path": PAGE}, {"path": OTHER}])[0] == "withheld"
    allowed = packet(turn_slice={"state": "ready", "items": [{"ref": OTHER}]})
    assert recall(allowed, records=[{"path": OTHER}])[0] == "served"


def test_a_source_that_is_replaced_during_a_recall_keeps_the_packet_back(recall, vault):
    """Catches a lead that names or quotes a Source which was replaced after the engine had read which ones are."""
    assert recall()[0] == "served"
    assert recall(meanwhile=lambda: replaces_a_source(vault))[::2] == ("corrections_moved", [])
    assert recall()[0] == "served", "control: the receipt itself does not hold this recall back"


def test_the_shadow_compares_once_only_parts_and_reports_an_unread_part(shadow):  # noqa: F811
    plain, told = packet(), packet(vocabulary_delta=WORDS, episode_due={"rule": "save"})
    assert compare(mcp(told), mcp(plain), recall=True).verdict == "differs"
    equal = compare(mcp(told), mcp(told), ([], []), recall=True)
    unwritten = compare(mcp(told), mcp(told), ([read_door.RECEIPT_UNWRITTEN], []), recall=True)
    wrong = compare(mcp(told), mcp({**told, "limits": ["Recent changes may be missing, or shown as they were before."]}),
                    ([], []), recall=True)
    assert equal == Compared("same") and unwritten == Compared("same", ("not_compared:served_context",))
    assert wrong.verdict == "differs" and "$.reply.limits:extra" in wrong.classes
    full = {"diagnostics": {"budget": {"limit_chars": 6000, "used_chars": 1000}}}
    fuller = {"diagnostics": {"budget": {"limit_chars": 6000, "used_chars": 1090}, "upkeep": {"items": []}}}
    assert compare(mcp(fuller), mcp(full), recall=True).verdict == "differs"
    shadow.keep([Read("activate_context", compared=judged, input=str(at))
                 for at, judged in enumerate((equal, unwritten, wrong))], [])
    status = shadow.summary()["activate_context"]
    assert status["same"]["count"] == 1 and status["parts_not_compared"] == {"served_context": 1}
    assert status["not_wholly_compared"]["count"] == 1
    assert status["compared"] == status["distinct_inputs"] == 2 and reply_judge.TRUTH in status["blocks_a_switch"]


def test_a_once_only_part_does_not_prove_a_cut():
    cut = {name: value for name, value in packet(omitted=["map"]).items() if name != "map"}
    assert compare(mcp({**cut, "vocabulary_delta": WORDS}), mcp(packet()), recall=True).verdict == "differs"
    assert compare(mcp(cut), mcp({**packet(), "omitted": ["vocabulary_delta"]}), recall=True).verdict == "differs"


def test_a_recall_of_a_worker_that_just_started_is_not_compared():
    """Catches a right engine that counts as wrong after each restart, because the worker cannot quote a line of a
    linked page yet, and a right recall that no longer counts then."""
    cold = [read_door.mark({"kind": read_door.COLD_TITLES})]
    quoted, plain = leads(lead(0, QUOTED)), leads(lead(0, BARE))
    assert compare(mcp(plain), mcp(quoted), (cold, []), recall=True).verdict == "worker_warming"
    assert compare(mcp(plain), mcp(plain), (cold, []), recall=True).verdict == "same"
    assert compare(mcp(plain), mcp(quoted), ([], []), recall=True).verdict == "differs"
    # The line comes from another page, and its release has a receipt of its own. Nothing else that a read records may differ.
    assert compare(mcp(plain), mcp(quoted), ([*cold, "receipt:a"], ["receipt:b"]), recall=True).verdict == "differs"
    assert compare(mcp(plain), mcp(quoted), ([*cold, "heat:a"], []), recall=True).verdict == "differs"


NEW, NEAR, HIDDEN = (f"evermatter://memory/00000000-0000-4000-8000-0000000000{end}" for end in ("c1", "c2", "c3"))
FLEET = "00000000-0000-4000-8000-0000000000d1"
#: The engine sent these to the door, whose release check kept none of them back.
LETS_GO = read_door_recall.let_go(read_engine_client.EngineReply("served", None, records=[
    {"path": "Knowledge Base/Notes/new.md", "unit": f"{NEW}#tide"}, {"path": "Knowledge Base/Notes/near.md", "unit": NEAR},
    {"path": "Knowledge Base/Records/fleet.md", "unit": structured_collections.record_ref(FLEET, "sloop")}]))
EARLIER = read_door.mark({"kind": read_door.BEHIND})


def mapped(*refs, **more):
    """A recall of a current map, which holds these too."""
    return packet(map={"ref": context_views.MAP_REF, "generation": "g2", "items": [{"ref": ref} for ref in refs]}, **more)


def profiled(ref):
    """A recall whose map holds a page that was let go, with the profile of ``ref``."""
    return packet(map={"items": [{"ref": NEW, "profile": context_views.anchor_profile_ref(ref)}]})


@pytest.mark.parametrize("asked", [{"shadow": True}, {"sampled": True}, {}], ids=["shadow", "sampled", "neither"])
def test_the_comparison_learns_which_pages_of_a_recall_the_door_let_go(ask, recall, asked):  # noqa: F811
    """Catches a page that the door released and that counts as one the caller may not see, because nobody told the judge."""
    assert recall(**asked)[0] == "served"
    lets_go = ask.attempts[-1].lets_go
    assert (lets_go(PAGE), lets_go(HIDDEN)) == (True, False) if asked else lets_go is None


def test_judge_requires_the_recall_page_record_before_serving(ask, recall):  # noqa: F811
    assert recall(records=[])[0] == "unrecorded"
    assert ask.attempts[-1].release_faults
    assert recall()[0] == "served"


@pytest.mark.parametrize("engine", [
    mapped(NEW, NEAR), mapped(f"{NEW}#tide"), mapped(structured_collections.record_ref(FLEET, "ketch")),
    mapped(context_views.topic_ref("harbour")), packet(map={"items": [{"ref": NEW, "id": "abcdefg.2345"}]}),
    profiled(NEW),
    packet(user_summary="Memory found two leads for this message."), packet(capture_policy="Ask before each save."),
], ids=["pages", "a-unit", "another-row", "a-topic", "a-short-id", "a-profile", "a-text", "a-part-that-needs-no-map"])
def test_a_difference_beside_an_earlier_map_waits_for_the_worker_without_that_map(engine):
    """Catches a right engine that loses the command after a save, and a fault that an earlier map explains away: the
    first read decides nothing, and the second counts like any other."""
    found = compare(mcp(packet()), mcp(engine), ([EARLIER], []), recall=True, lets_go=LETS_GO)
    assert found.verdict == "worker_behind" and asks_again(found) and not forbidding(found.verdict, found.classes)
    # A commit between the two makes both read again. Without one, the read stays not compared until the worker answered.
    assert settled(found, moved=True, marked=True, again=False).verdict == "store_moved"
    assert settled(found, moved=False, marked=True, again=True) == found
    second = compare(mcp(packet()), mcp(engine), ([], []), recall=True, lets_go=LETS_GO)
    assert second.verdict == "differs" and forbidding(second.verdict, second.classes)
    assert compare(mcp(engine), mcp(engine), ([EARLIER], []), recall=True, lets_go=LETS_GO).verdict == "same"


@pytest.mark.parametrize(("engine", "kept_back", "lets_go"), [
    (mapped(NEW, HIDDEN), {}, LETS_GO), (mapped(context_views.topic_profile_ref("harbour")), {}, LETS_GO),
    (mapped("Knowledge Base/Notes/new.md", "Knowledge Base/Notes/other.md"), {}, LETS_GO), (mapped(NEW), {}, None),
    (mapped(NEW), {"withheld:x": "$.reply.map"}, LETS_GO), (profiled(HIDDEN), {}, LETS_GO),
], ids=["not-let-go", "a-name-that-nothing-places", "a-path-not-let-go", "nobody-can-tell", "kept-back-by-the-door-alone",
        "the-profile-of-a-page-not-let-go"])
def test_a_page_that_the_door_did_not_let_go_counts_at_once_beside_an_earlier_map(engine, kept_back, lets_go):
    """Catches a hidden page that goes on being served for as long as the worker's map is an earlier one."""
    found = compare(mcp(packet()), mcp(engine), ([EARLIER], []), kept_back, recall=True, lets_go=lets_go)
    assert found.verdict == "differs" and "governance" in forbidding(found.verdict, found.classes)


CUT = read_door.mark({"kind": read_door.CUT_SEARCH})
NO_TIME = {"limits": [recall_summary._LIMIT_OUT_OF_TIME]}
UNREAD = {"limits": [recall_summary._LIMIT_UNAVAILABLE.replace("<blocks>", "the map of topics")]}
#: A page as a whole recall names it, by its path and by its reference.
BY_PATH, BY_REF = ({"task_context": {"candidates": [{**named, "title": "Moorings", "text": "Two boats fit."}]}}
                   for named in ({"path": "Knowledge Base/Notes/new.md"}, {"ref": NEW}))


def on_a_cut_recall(worker, engine, *left, kept_back=None, lets_go=LETS_GO):
    return compare(mcp(worker), mcp(engine), ([CUT, *left], []), kept_back, recall=True, lets_go=lets_go)


@pytest.mark.parametrize(("warning", "verdict"), [
    (NO_TIME, "worker_cut"), (UNREAD, "differs"), ({}, "differs"),
], ids=["clock-cut", "another-lane", "no-cause"])
def test_a_recall_cut_explains_only_a_gap_in_the_relevant_lane(warning, verdict):
    worker = packet(**warning)
    found = on_a_cut_recall(worker, packet(**BY_REF))
    assert found.verdict == verdict
    assert on_a_cut_recall(worker, packet(**BY_PATH)).verdict == verdict
    assert on_a_cut_recall(worker, worker).verdict == "worker_cut"
    unmarked = compare(mcp(worker), mcp(packet(**BY_REF)), ([], []), recall=True, lets_go=LETS_GO)
    assert unmarked.verdict == "differs" and "governance" in unmarked.classes


SECRET = {"capture_policy": "The spare key hangs behind the third stone."}


@pytest.mark.parametrize(("engine", "how"), [
    (packet(**BY_REF, map={"items": [{"ref": HIDDEN}]}), {}), (packet(**BY_REF), {"lets_go": None}),
    (packet(**BY_REF), {"kept_back": {"withheld:x": "withheld $.map"}}),
    (packet(**BY_PATH), {"left": [read_door.mark({"kind": read_door.WITHHELD, "path": "Knowledge Base/Notes/new.md"})]}),
    (packet(**BY_REF, **SECRET), {"left": list(read_door.filtered(packet(**SECRET), packet()))}),
], ids=["a-page-not-let-go", "nobody-can-tell", "kept-back-by-the-door-alone", "a-page-that-the-worker-withheld",
        "a-line-that-the-worker-took-out"])
def test_a_cut_recall_hides_nothing_that_the_caller_may_not_see(engine, how):
    """Catches an engine that shows what Python's rules withhold, on the one recall that Python cut short."""
    how = dict(how)
    found = on_a_cut_recall(packet(**NO_TIME), engine, *how.pop("left", ()), **how)
    assert found.verdict == "differs" and "governance" in forbidding(found.verdict, found.classes)
    assert "worker_cut" in found.classes, "the row says that the worker's was cut, too"


def test_a_line_that_both_releases_took_out_is_no_leak_of_a_cut_recall():
    marks = read_door.filtered(packet(**SECRET), packet())
    assert on_a_cut_recall(packet(**NO_TIME), packet(**BY_REF), *marks, kept_back=marks).verdict == "worker_cut"


def test_a_gap_that_both_replies_name_explains_no_difference():
    """Catches a part of the vault that neither process can read any more, which takes every recall out of the count."""
    wrong = on_a_cut_recall(packet(**UNREAD), packet(**UNREAD, **BY_REF))
    assert wrong.verdict == "differs" and forbidding(wrong.verdict, wrong.classes)
    both = {"limits": [*NO_TIME["limits"], *UNREAD["limits"]]}
    same_gap = {"missing": [{"role": "task_context", "reason": "task_lookup_budget"}]}
    assert on_a_cut_recall(packet(**both, **same_gap), packet(**UNREAD, **BY_REF, **same_gap)).verdict == "differs"


@pytest.mark.parametrize(("said", "cut"), [
    ({"request_budget": {"applied": True, "skipped": ["working_set.relevant_due"]}}, True),
    ({"request_budget": {"applied": True, "skipped": [vocabulary_delta.STAGE]}}, False),
    ({"missing": [{"reason": "task_lookup_budget"}]}, True), ({"missing": [{"reason": "lane_failed"}]}, True),
    ({"turn_slice": {"state": "ready", "items": [], "missing": [{"reason": "task_lookup_unavailable"}]}}, True),
    ({"missing": [{"reason": "task_candidates_truncated"}]}, False),
    ({"generation": {"semantic_evidence": "warming"}}, True), ({"generation": {"semantic_evidence": "unavailable"}}, False),
    ({}, False),
])
def test_the_worker_marks_a_recall_that_it_cut_short(said, cut):
    """Catches a cut that only the caller is told of, so that the shadow holds the shorter recall against the engine. And
    a recall that merely had no room, or a gap that stays, which would take every recall out of the count."""
    marks = []
    token = read_door._LEFT.set(marks)
    try:
        recall_summary.attach(summary_packet(**said))
    finally:
        read_door._LEFT.reset(token)
    assert (CUT in marks) is cut
    assert any(mark.startswith(read_door.RECALL_GAPS) for mark in marks) is cut


def anchor(ref, **more):
    """An anchor of the map as the engine writes it: with the path of its page, if it has one."""
    return {"kind": context_views.KIND_ANCHOR, "title": "Harbour", "ref": ref, **more}


@pytest.mark.parametrize("block", ["map", "turn_slice"])
def test_a_name_of_no_page_is_let_go_and_any_other_one_needs_the_record_of_its_page(block):
    """Catches a right engine that loses the command after a save, because the reply names the map itself or a project that
    has no page, and a hidden page that leaves because its entry says nothing of a path."""
    no_page = ["project:harbour", context_views.MAP_REF, context_views.UNFILED_REF, context_views.topic_ref("harbour"),
               context_views.anchor_profile_ref("project:harbour"), context_views.anchor_profile_ref(f"{NEW}#tide")]
    hidden = [HIDDEN, structured_collections.record_ref(FLEET, "sloop"), "Knowledge Base/Notes/other.md", "project:quay/north"]
    entries = [*map(anchor, ["project:harbour", *hidden]), anchor("project:quay", path="Knowledge Base/Notes/quay.md"),
               {"ref": "project:pier"}, {**anchor("project:dock"), "kind": "skill"}]
    lets_go = read_door_recall.let_go(read_engine_client.EngineReply(
        "served", None, {block: {"items": entries}}, records=[{"path": "Knowledge Base/Notes/new.md", "unit": NEW}]))
    others = [*hidden, "project:quay", "project:pier", "project:dock", "project:nowhere", "Harbour",
              *map(context_views.anchor_profile_ref, (HIDDEN, "project:quay"))]
    assert [name for name in (*no_page, *others) if lets_go(name)] == no_page


@pytest.mark.parametrize(("block", "rows"), [("records", "rows"), ("subject_records", "newest")])
def test_a_plain_value_of_a_row_leaves_with_its_collection(block, rows):
    """Catches a right engine that loses the command after a save, because the owner of a collection named a field of
    plain texts ``to``, and a page that leaves because a row spells it."""
    ref, spelled = f"evermatter://memory/{FLEET}", [
        "Knowledge Base/Notes/other.md", "Knowledge Base/Notes/other", "Notes/other.md", HIDDEN, "exomem://vault/Notes/other",
        "[[Other]]", "[[Notes/Other]]"]
    plain = ["The far quay", "Quay / north", "n/a", "https://harbour.example/tides"]

    def entry(*texts):
        listed = [{"ref": ref, "values": {"to": text}} for text in texts]
        return {block: {"entries": [{"collection": {"ref": ref}, "units": {"from": "nmi"}, rows: listed}]}}

    named = [*plain, "nmi", *spelled, "The near quay"]
    for path, unit, own in (("Knowledge Base/Records/fleet.md", FLEET, named[:5]), ("Knowledge Base/Notes/new.md", NEW, [])):
        lets_go = read_door_recall.let_go(read_engine_client.EngineReply(
            "served", None, entry(*plain, *spelled), records=[{"path": path, "unit": unit}]))
        assert [name for name in named if lets_go(name)] == own
        # Beside an earlier map, a second answer decides on such a value.
        found = compare(mcp(packet()), mcp(packet(**entry(*plain))), ([EARLIER], []), recall=True, lets_go=lets_go)
        assert (found.verdict, "governance" in found.classes) == (("worker_behind", False) if own else ("differs", True))


def test_a_plain_text_with_a_slash_is_no_page_in_a_vault_without_the_wrapper_folder():
    """Catches a check that asks the bound layout. There every plain text is a path inside the managed root, so a right
    engine would lose the command."""
    kbdir.bind(kbdir.Managed(kbdir.Layout.ROOT))
    ref, texts = f"evermatter://memory/{FLEET}", ["Quay / north", "n/a", "Knowledge Base/Notes/other"]
    lets_go = read_door_recall.let_go(read_engine_client.EngineReply(
        "served", None, {"records": {"entries": [{"collection": {"ref": ref}, "units": dict(enumerate(texts))}]}},
        records=[{"path": "Knowledge Base/Records/fleet.md", "unit": FLEET}]))
    assert [text for text in texts if lets_go(text)] == texts[:2]


def test_the_state_of_the_vault_names_no_page(tmp_path):
    """Catches a right engine that loses the command after a save, because its reply alone holds the key of the newer
    state, or says that the vault now has roles of its own."""
    in_force = {**context_roles.load_roles(tmp_path).generation_block(),
                **activation_conventions.load_conventions(tmp_path).generation_block()}
    assert (in_force["roles_source"], in_force["conventions_source"]) == ("shipped", "shipped")
    generation = {"freshness_key": "pages 7", **in_force, "shared_key": "Knowledge Base/Notes/other.md"}
    assert reply_judge.only_named({"generation": generation}, {}) == ["Knowledge Base/Notes/other.md"]
    entry = {"ref": NEW, "roles_source": "Harbour rules", "frontmatter": {"conventions_source": "Quay rules"}}
    assert reply_judge.only_named({"map": {"items": [entry]}}, {}) == [NEW, "Harbour rules", "Quay rules"]
    # Another registry is still a difference, though not one in what a caller may see.
    mine, its = (packet(generation={**in_force, "roles_source": source}) for source in ("shipped", "vault"))
    found = compare(mcp(mine), mcp(its), ([], []), recall=True, lets_go=LETS_GO)
    assert found.verdict == "differs" and "governance" not in found.classes


def test_the_kind_of_a_collection_names_no_page():
    """Catches a wrong kind that counts as a hidden page, because a map entry names a page under the same key."""
    entries = [{"profile": "planning"}, {"profile": context_views.anchor_profile_ref(NEW)}]
    assert reply_judge.only_named({"items": entries}, {}) == [context_views.anchor_profile_ref(NEW)]


def test_a_project_without_a_page_waits_for_the_worker_without_its_earlier_map():
    """Catches the engine's own reply that nobody asks which of its entries has a page."""
    engine = mapped(NEW)
    engine["map"]["items"].append(anchor("project:harbour"))
    for reply, verdict in ((engine, "worker_behind"), (mapped(NEW), "differs")):
        lets_go = read_door_recall.let_go(read_engine_client.EngineReply(
            "served", None, reply, records=[{"path": "Knowledge Base/Notes/new.md", "unit": NEW}]))
        found = compare(mcp(packet()), mcp(engine), ([EARLIER], []), recall=True, lets_go=lets_go)
        assert (found.verdict, "governance" in found.classes) == (verdict, verdict == "differs")


REFS = [f"evermatter://memory/00000000-0000-4000-8000-0000000000{end}" for end in ("b1", "b2", "b3", "ff")]
BARE, QUOTED = "linked (out)", "linked (out): Moor it at noon."
#: How a class shows a field of a lead.
LEAD, LINK = "$.reply.task_context.candidates[]", f"$.reply.task_context.candidates[].{reply_judge.name('links')}[]"
WHY, SUCCESSOR = f"{LINK}.{reply_judge.name('why')}:value", f"{LEAD}.{reply_judge.name('successor_ref')}:extra"


def lead(number, *whys, **more):
    """A lead of a recall, with a link for each of ``whys``."""
    links = {"links": [{"target_ref": REFS[at], "title": f"Berth {at}", "why": why} for at, why in enumerate(whys)]} if whys else {}
    return {"ref": REFS[number], "title": f"Berth {number}", "text": "Two boats fit.", **links, **more}


def leads(*candidates, **more):
    return packet(task_context={"candidates": list(candidates), "methods": {"items": []}}, **more)


FULL = {"limits": [recall_summary._LIMIT_DID_NOT_FIT]}
#: What a worker without titles quotes in place of the line that holds the link: the first text of the linked page.
FIRST = "linked (out): Two quays, one of them of stone."


@pytest.mark.parametrize(("worker", "engine", "marked", "verdict", "named"), [
    (leads(lead(0, BARE)), leads(lead(0, QUOTED)), "python_cold_titles", "worker_warming", WHY),
    (leads(lead(0, FIRST)), leads(lead(0, QUOTED)), "python_cold_titles", "worker_warming", WHY),
    (leads(lead(0, FIRST)), leads(lead(0, QUOTED)), None, "differs", WHY),
    (leads(lead(0, FIRST)), leads(lead(0, BARE)), "python_cold_titles", "differs", WHY),
    (leads(lead(0, FIRST)), leads(lead(0, "contradicts (out): Moor it at noon.")), "python_cold_titles", "differs", WHY),
    (leads(lead(0, FIRST)), leads(lead(0, QUOTED), lead(1)), "python_cold_titles", "differs", "governance"),
    (leads(lead(0, FIRST), **FULL), leads(lead(0, QUOTED), lead(1)), "python_cold_titles", "differs", "governance"),
    (leads(lead(0, FIRST), **FULL), leads(lead(0, QUOTED, text="Nine boats fit."), lead(1)), "python_cold_titles", "differs",
     "truth"),
    (leads(lead(0, FIRST), **FULL), leads(lead(0, QUOTED), positions={"items": [{"ref": REFS[3]}]}), "python_cold_titles",
     "differs", "governance"),
    (leads(lead(0, BARE)), leads(lead(0, QUOTED, text="Nine boats fit.")), "python_cold_titles", "differs", "truth"),
    (leads(lead(0, BARE)), leads(lead(0, QUOTED), lead(3)), "python_cold_titles", "differs", "governance"),
    (leads(lead(0, BARE)), leads(lead(0, "contradicts (out): Moor it at noon.")), "python_cold_titles", "differs",
     WHY),
    (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED)), "python_cold_titles", "differs", "truth"),
    (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED), **FULL), "python_cold_titles", "worker_warming", "truth"),
    (leads(lead(0, FIRST), **FULL), leads(lead(0, QUOTED), lead(2)), "python_cold_titles", "worker_warming", WHY),
    (leads(lead(0, BARE, BARE)), leads(lead(0, QUOTED, links_omitted=1)), "python_cold_titles", "worker_warming", "truth"),
    (leads(lead(0, BARE, BARE)), leads(lead(0, QUOTED)), "python_cold_titles", "differs", "truth"),
    (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED, text="Nine boats fit."), **FULL), "python_cold_titles", "differs", "truth"),
    (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED), lead(3), **FULL), "python_cold_titles", "differs", "governance"),
    (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED), **FULL, positions={"items": []}), "python_cold_titles", "differs",
     "$.reply.positions:extra"),
    (leads(lead(0), lead(1)), leads(lead(2), lead(0)), "python_cold_leads", "worker_warming", "truth"),
    (leads(lead(0), lead(1)), leads(lead(2), lead(0)), None, "differs", "governance"),
    (leads(lead(0)), leads(lead(0, successor_ref=REFS[2])), "python_cold_leads", "worker_warming", SUCCESSOR),
    (leads(lead(0)), leads(lead(0, successor_ref=REFS[3])), "python_cold_leads", "differs", "governance"),
    (leads(lead(0), lead(1)), leads(lead(2), lead(0, text="Nine boats fit.")), "python_cold_leads", "differs", "truth"),
    (leads(lead(0)), leads(lead(0), positions={"items": [{"ref": REFS[3]}]}), "python_cold_leads", "differs", "governance"),
], ids=["quote", "another-quote", "another-quote-unmarked", "no-quote-of-the-engine", "another-quote-and-relation",
        "another-quote-and-a-page", "no-room-beside-another-quote", "no-room-beside-another-quote-and-another-text",
        "no-room-beside-another-quote-and-a-page", "quote-and-another-text", "quote-and-a-page", "another-relation",
        "a-lead-less", "no-room-for-a-lead", "room-for-a-lead", "no-room-for-a-link", "a-link-less",
        "no-room-and-another-text", "no-room-and-a-page", "no-room-and-another-block", "another-lead", "another-lead-unmarked",
        "successor", "successor-not-let-go", "another-lead-and-another-text", "a-page-beside-the-leads"])
def test_a_worker_without_titles_explains_only_what_it_could_not_say(worker, engine, marked, verdict, named):
    """Catches a save, after which the worker's list of titles is not current, that explains every fault of the engine
    away. And a right engine that counts as wrong because a line that it could quote took the room of a lead, or because
    only it could choose and complete its leads: such a pair waits, and a worker with its titles judges it."""
    how = {"recall": True, "lets_go": {REFS[2]}.__contains__}
    found = compare(mcp(worker), mcp(engine), ([read_door.mark({"kind": marked})] if marked else [], []), **how)
    assert found.verdict == verdict and named in found.classes, found
    assert bool(forbidding(found.verdict, found.classes)) is (verdict == "differs")
    assert asks_again(found) is (verdict == "worker_warming")
    warm = compare(mcp(worker), mcp(engine), ([], []), **how)
    assert warm.verdict == "differs" and forbidding(warm.verdict, warm.classes), "a worker with its titles excuses nothing"


@pytest.mark.parametrize(("worker", "engine", "marked"), [
    ({**{name: value for name, value in packet(omitted=["map"]).items() if name != "map"}, "vocabulary_delta": WORDS}, packet(), []),
    (leads(lead(0), lead(1)), leads(lead(2), lead(0)), [read_door.mark({"kind": read_door.COLD_LEADS})]),
], ids=["a cut beside a part told once", "no titles for the leads"])
def test_a_clock_that_ticks_beside_a_cut_says_nothing_of_the_engine(worker, engine, marked):
    """Catches a right recall that counts as wrong, and takes the command from the engine, because its rows were read a
    second after the worker's."""
    def said(reply, second):
        row = {"read_at": f"2030-01-02T03:04:{second:02d}Z", "summary": "Two boats, read at 03:04 UTC"}
        return mcp({**reply, "records": {"entries": [row]}})

    began = datetime(2030, 1, 2, 3, 4, tzinfo=UTC).timestamp()
    windows = (began + 5, began + 5.9), (began + 6, began + 6.9)
    judged = lambda second: compare(said(worker, 5), said(engine, second), (marked, []), recall=True, observed=windows)  # noqa: E731
    assert judged(6).verdict == "differs"
    assert not any("read_at" in cls for cls in judged(6).classes)
    assert any("read_at" in cls for cls in judged(40).classes)
    assert judged(40).verdict == "differs", "a time of outside its own read is no clock"


@pytest.mark.parametrize("again", [False, True])
@pytest.mark.parametrize(("engine", "named"), [
    (packet(positions={"items": [{"ref": REFS[3]}]}), "governance"),
    (packet(turn_slice={"state": "ready", "items": []}), "truth"),
    (packet(capture_policy="Ask before each save."), "$.reply.capture_policy:extra"),
], ids=["a-page", "a-page-less", "another-block"])
def test_a_cut_explains_only_the_blocks_that_it_names(engine, named, again):
    """Catches a reply that was cut, beside two notices of failed saves that differ, which takes every fault of the engine
    out of the count, on the first read and on the second one."""
    cut = {name: value for name, value in packet(omitted=["map"], save_notice="A save failed.").items() if name != "map"}
    right = settled(compare(mcp(cut), mcp(packet()), ([], []), recall=True), moved=False, marked=True, again=False)
    assert right.verdict == "differs"
    found = settled(compare(mcp(cut), mcp(engine), ([], []), recall=True), moved=False, marked=True, again=again)
    assert found.verdict == "differs" and named in forbidding(found.verdict, found.classes)


def test_a_page_that_the_cut_took_out_of_the_workers_own_reply_is_none_too_many():
    """Catches a right engine that counts as showing too much because only the worker's reply had to be cut, and a mark
    that excuses another page than its own."""
    cut = {name: value for name, value in packet(omitted=["map"], vocabulary_delta=WORDS).items() if name != "map"}
    engine = packet(map={"generation": "g1", "items": [{"ref": REFS[0]}]})
    marked, other = ([read_door.mark({"kind": read_door.CUT_OUT, "name": name})] for name in (REFS[0], REFS[1]))
    assert compare(mcp(cut), mcp(engine), (marked, []), recall=True).verdict == "differs"
    assert "governance" in compare(mcp(cut), mcp(engine), (other, []), recall=True).classes
    assert compare(mcp(cut), mcp(engine), None, recall=True).verdict == "differs"


# -- a recall over REST ------------------------------------------------------------------------------------------


OVER_REST = "EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT_REST"
HOOK = {hook_cadence_carrier.HEADER: "1", hook_cadence_carrier.FETCH_HEADER: f"prompt.{7:016x}"}
#: What the hook of a coding agent fetches for a session, with all that it may say of it.
FETCH = {"turn": "", "max_chars": 3000, "client": "claude-code", "session": "ep-" + "5a" * 16, "workspace": "northern-corridor",
         "repository": "ab" * 12, "repositories": ["cd" * 12], "native_skills": ["lantern-care"], "continuity": "a-token"}


class OverRest:
    """The whole application in the door, asked over REST as the hook asks. ``reply`` and ``intents`` are the engine's."""

    def __init__(self, app):
        self.gate, self.reply, self.intents, self.asked, self.attempt = Gate(app), packet(), [LOGGED], [], None

    def request(self, _operation, args, **frame):
        self.asked.append({"args": args, **frame})
        return read_engine_client.EngineReply(
            "served", None, self.reply, intents=list(self.intents),
            # As the engine does, one record for each page that the reply names.
            records=[{"path": PAGE}, *({"path": PAGE, "unit": ref} for _, ref in read_door_release._names(self.reply))])

    def __call__(self, body=None, path="/api/recall_context", *, how=None, **headers):
        """``served`` with the reply's body, or why the door passed it. ``how`` is what the attempt is."""
        self.attempt = read_door.Attempt(**(how or {}))
        sent = {"authorization": f"Bearer {KEY}", "content-type": "application/json", **headers}
        scope = {
            "type": "http", "http_version": "1.1", "method": "POST", "scheme": "http", "path": path,
            "raw_path": path.encode(), "query_string": b"", "root_path": "", "client": ("127.0.0.1", 1),
            "server": ("localhost", 80), "headers": [(name.encode(), value.encode()) for name, value in sent.items()]}
        reply = asyncio.run(self.gate._attempt(
            self.attempt, scope, json.dumps(FETCH if body is None else body).encode(), asyncio.Event().wait))
        if not self.attempt.served:
            print("== not served", self.attempt.reason, reply[-1:])
            return self.attempt.reason, None
        return "served", json.loads(b"".join(message.get("body", b"") for message in reply))


@pytest.fixture
def over_rest(recall, built, monkeypatch):  # noqa: F811
    """A door in the process of the worker. Each request goes to the one that it is for."""
    monkeypatch.setenv(OVER_REST, "on")
    monkeypatch.delenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT")
    # The first call loads what every later one uses, and these tests are not about time.
    monkeypatch.setattr(read_door, "BUDGETS_MS", {read_door.RECALL_REST: 60_000})

    def dispatched(*call, **arguments):
        run = writer_lease.invoke_command if read_door.ATTEMPT.get() is None else read_door_serve.dispatch
        return run(*call, **arguments)

    found = OverRest(built.http_app())  # first: an application that is built in the door brings its own gate
    monkeypatch.setattr(read_door, "_dispatcher", dispatched)
    monkeypatch.setattr(read_engine_client, "client", lambda: SimpleNamespace(hard_bound_ms=100, request=found.request))
    return found


def test_a_hooks_fetch_is_served_under_a_name_of_its_own(over_rest, recall, monkeypatch):  # noqa: F811
    """Catches a hook whose recalls all go to the worker, one that gets another envelope than the worker's, an engine that
    is asked as an MCP client asks, and a switch of one surface that opens the other."""
    way, reply = over_rest(**HOOK)
    assert way == "served" and set(reply) <= {"success", "data", "reporting_detail"} and reply["success"] is True, over_rest.attempt
    assert reply["data"].items() >= {**over_rest.reply, "budget": reply["data"]["budget"]}.items()
    [frame] = over_rest.asked
    assert frame["state"]["read"]["surface"]["kind"] == "rest"
    assert frame["args"] == FETCH, "the engine refuses a recall without its turn, also an empty one"
    assert over_rest.attempt.command == read_door.RECALL_REST
    assert over_rest(path="/api/activate_context")[0] == "served", "the command's own name is the other path"
    assert over_rest({"turn": TURN, "conversation": {"recent": [{"role": "user", "text": "Hello"}]}})[0] == "served"

    assert recall()[0] == read_door.NOT_A_READ, "the switch of the REST name opens no MCP recall"
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", "on")
    monkeypatch.setattr(read_door, "BUDGETS_MS", {read_door.RECALL: 60_000})
    monkeypatch.delenv(OVER_REST)
    assert recall()[0] == "served" and over_rest(**HOOK)[0] == read_door.NOT_A_READ


@pytest.mark.parametrize(("mcp_mode", "rest_mode", "tools", "paths", "copied_tools", "copied_paths"), [
    ("on", "off", 1, 0, 0, 0), ("off", "on", 0, 2, 0, 0), ("shadow", "off", 0, 0, 1, 0), ("off", "shadow", 0, 0, 0, 2),
    ("on", "shadow", 1, 0, 0, 2), ("shadow", "on", 0, 2, 1, 0),
])
def test_the_two_paths_of_a_recall_belong_to_the_name_for_rest(
    monkeypatch, mcp_mode, rest_mode, tools, paths, copied_tools, copied_paths,
):
    """Catches a REST recall that counts for the MCP command, and with it for that command's switch."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", mcp_mode)
    monkeypatch.setenv(OVER_REST, rest_mode)
    both = {"/api/recall_context": read_door.RECALL_REST, "/api/activate_context": read_door.RECALL_REST}
    one = {"recall_context": read_door.RECALL}
    assert read_door_serve.routes() == read_door.Routes(one if tools else {}, both if paths else {})
    assert read_door_serve.shadowed() == read_door.Routes(one if copied_tools else {}, both if copied_paths else {})


def test_a_recall_that_an_earlier_release_gave_back_runs_in_the_shadow_on_its_own_surface(monkeypatch):
    """Catches a hook whose recall the next release serves although a wrong reply was confirmed, one that nobody compares
    any more, and one that takes the other surface with it."""
    for name in ("ACTIVATE_CONTEXT", "ACTIVATE_CONTEXT_REST", "READ_MEMORY"):
        monkeypatch.setenv(f"EVERMATTER_READ_DOOR_{name}", "on")
    both = {"/api/recall_context": read_door.RECALL_REST, "/api/activate_context": read_door.RECALL_REST}
    recall, page = {"recall_context": read_door.RECALL}, {"read_page": "read_memory"}
    pages = {"/api/read_memory": "read_memory", "/api/read_page": "read_memory"}
    for held_over, served, copied in (
        ([], (recall | page, both), ({}, {})), ([read_door.RECALL_REST], (recall | page, {}), ({}, both)),
        ([read_door.RECALL], (page, both), (recall, {})), (["read_memory"], (recall, both), (page, pages)),
    ):
        assert read_door_serve.routes(held_over) == read_door.Routes(*served), held_over
        assert read_door_serve.shadowed(held_over) == read_door.Routes(*copied), held_over


def test_a_door_that_serves_only_rest_warms_up_as_it_serves_and_follows_the_workers_state(over_rest, vault, monkeypatch):
    """Catches a door that is ready before a recall over REST was tried in it, and one that never hears the state that
    each recall needs, so that it passes them all."""
    monkeypatch.setattr(vault_module, "resolve_vault", lambda: vault)
    for other in ("READ_MEMORY", "RECORD_MEMORY"):
        monkeypatch.delenv(f"EVERMATTER_READ_DOOR_{other}")
    read_door_serve.prime()
    assert [frame["state"]["read"]["surface"]["kind"] for frame in over_rest.asked] == ["rest"]
    asked = []
    monkeypatch.setattr(read_door_control.Link, "_connect", lambda _self, link: asked.append(link) or SimpleNamespace(
        makefile=lambda *_, **__: None))
    read_door_control.Link(vault, oldest_window=lambda: None)
    assert "state" in asked
    monkeypatch.delenv(OVER_REST)
    asked.clear()
    read_door_control.Link(vault, oldest_window=lambda: None)
    assert "state" not in asked


def another_reader(monkeypatch):
    monkeypatch.setattr(principal, "resolve_rest_principal", lambda _scope: principal.RequestPrincipal(
        audience_id="another-reader", surface="rest", resolved=True, issuer_family="rest-cf-access"))


def another_command(monkeypatch):
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "on")


@pytest.fixture
def unrecorded(monkeypatch, tmp_path):
    """Fails a door that counts, logs or observes a request that the worker answers."""
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    from evermatter import log_events, metrics

    noted = []
    for module, name in ((log_events, "log_event"), (metrics, "inc_counter"), (metrics, "observe_duration_ms"),
                         (latency_watch, "observe")):
        monkeypatch.setattr(module, name, lambda *what, name=name, **more: noted.append((name, str((what, more)))))
    yield
    assert [one for one in noted if one[0] in ("log_event", "observe") or "evermatter_tool_" in one[1]] == [] and _rows() == [] and not (tmp_path / "logs/activations.jsonl").exists()


@pytest.mark.parametrize(("reason", "asked", "path", "headers", "given"), [
    ("not_owner", None, "recall_context", HOOK, another_reader),
    ("surface", {"path": PAGE}, "read_memory", {}, another_command),
    ("level_alone", None, "recall_context", {**HOOK, hook_cadence_carrier.ONLY_HEADER: "1"}, None),
    ("args_unported", {"turn": TURN, "anchor": PAGE}, "recall_context", {}, None),
    ("authorization_session", None, "recall_context", "a credential", None),
    ("not_dispatched", {"turn": TURN, "no_such_field": 1}, "recall_context", HOOK, None),
], ids=["a scoped caller", "another command", "the level alone", "an argument", "an authorization session", "a refused argument"])
def test_a_request_over_rest_that_the_door_cannot_answer_is_passed_by_its_reason(
    over_rest, unrecorded, monkeypatch, reason, asked, path, headers, given,
):
    """Catches a door that answers for another reader, one that sends a whole recall for the level alone, and one that
    records a request which the worker then answers and records again."""
    if headers == "a credential":
        headers = {authorization_transport.AUTHORIZATION_SESSION_HEADER_NAME.lower(): authorization_sessions._encode_credential(b"a" * 16, b"b" * 32)}
    if given is not None:
        given(monkeypatch)
    assert over_rest(asked, f"/api/{path}", **headers)[0] == reason
    assert over_rest.asked == [] and over_rest.attempt.intents == []
    if reason in ("level_alone", "authorization_session"):
        rest = read_door_ingress.Rest()
        for end in ("deadline", reason, "deadline", reason, "deadline"):
            rest.ended(end)
        assert rest.reason == "deadlines", "no engine was asked, so it is no sign that the machine keeps up"


def test_nothing_is_read_in_the_door_for_a_caller_who_is_not_the_owner(over_rest, monkeypatch):
    """Catches a slow request of another reader's that takes the door from the owner's hook for a while."""
    read = []
    monkeypatch.setattr(authorization_transport, "connector_release_view", lambda *_, **__: read.append("view") or ((), False))
    monkeypatch.setattr(authorization_request, "verify_authorization_context", lambda *_, **__: read.append("context"))
    another_reader(monkeypatch)
    assert over_rest(**HOOK)[0] == "not_owner" and read == []


def test_a_session_fetch_that_wants_its_context_beside_the_level_is_served(over_rest):
    """Catches a pass of every request of a hook that recovers its level, also of one that needs the rest."""
    only = {hook_cadence_carrier.ONLY_HEADER: "1"}
    assert over_rest({"turn": TURN}, **HOOK, **only)[0] == "served"
    assert over_rest({"turn": ""}, **only)[0] == "served", "without the session header it is an ordinary recall"


@pytest.mark.parametrize("fails", ["the boundary", "the login"])
def test_a_check_that_fails_after_the_door_decided_to_serve_gives_everything_back(over_rest, unrecorded, monkeypatch, fails):
    """Catches a refusal of the last checks that leaves as the door's own reply, and new vocabulary that no reply told and
    that nobody tells again."""
    claimed, given_back = [], []
    monkeypatch.setattr(due_state, "claim", lambda _scope, value, **_: claimed.append(value) or True)
    monkeypatch.setattr(due_state, "release", lambda _scope, value, **_: given_back.append(value))
    over_rest.reply = packet(vocabulary_delta=dict(WORDS), budget={"limit_chars": 6000, "used_chars": 1090})
    over_rest.intents = [CLAIM, LOGGED]
    way, reply = over_rest(**HOOK)
    assert way == "served" and reply["data"]["vocabulary_delta"] == WORDS and claimed and not given_back

    def refused(*_args, **_how):
        if over_rest.attempt.served:
            raise authorization_request.AuthorizationContextUnavailable
        return checked(*_args, **_how)

    if fails == "the boundary":
        checked = authorization_transport.connector_release_view
        monkeypatch.setattr(authorization_transport, "connector_release_view", refused)
    else:
        from evermatter import auth_sessions

        async def checked(_principal):
            return True

        async def login(who):
            return not over_rest.attempt.served and await checked(who)

        monkeypatch.setattr(auth_sessions, "origin_session_active", login)
    assert over_rest(**HOOK)[0] == "reply_failed"
    assert given_back == claimed[1:] and len(claimed) == 2


def test_a_recall_over_rest_that_quotes_an_error_is_served(over_rest):
    """Catches a reply over REST that is read as one over MCP: each packet with a member of that name would count as a
    failure, and the worker would answer it again."""
    quoted = {"ref": "evermatter://memory/00000000-0000-4000-8000-0000000000a1", "values": {"error": "BELT_SLIPPED"}}
    over_rest.reply = packet(turn_slice={"state": "ready", "items": [quoted]})
    way, reply = over_rest(**HOOK)
    assert way == "served" and reply["data"]["turn_slice"]["items"] == [quoted], over_rest.attempt
    assert Gate._refusal(json.dumps({"success": False, "error": {"code": "BELT_SLIPPED"}}).encode(), rest=True)


def test_a_reply_over_rest_carries_the_notice_of_failed_saves(over_rest, monkeypatch):
    """Catches a hook's packet that says nothing of a save that failed, because only the worker counts them."""
    monkeypatch.setattr(write_intake_notice, "save_notice", lambda _root, who: f"One save of {who.surface} failed.")
    way, reply = over_rest(**HOOK)
    assert way == "served" and reply["data"]["save_notice"] == "One save of rest failed."


def test_the_engine_is_told_only_what_a_call_over_rest_said(over_rest):
    """Catches an argument that REST and MCP leave out in two ways: the engine would then take a default for a wish."""
    command = next(command for command in commands.product_commands_for("rest") if command.name == read_door.RECALL)
    leaf = {name: one.default for name, one in inspect.signature(command.leaf).parameters.items()}
    assert set(cli_ops.coerce(command.params, {}, tool=command.name).items()) <= {
        (name, value) for name, value in leaf.items() if name in {param.name for param in command.params}}
    defaults = read_door_serve._defaults(read_door.RECALL)
    assert defaults and {name: leaf[name] for name in defaults} == defaults
    assert over_rest(defaults)[0] == "served" and over_rest.asked[-1]["args"] == {"turn": ""}


@pytest.mark.parametrize(("turn", "recorded"), [
    (TURN, [OTHER, PAGE, PLAN]), ("", [OTHER, PAGE]), ("  ", [OTHER, PAGE]),
])
def test_a_recall_records_its_collections_as_the_worker_decides_them(tmp_path, monkeypatch, turn, recorded):
    """Catches a receipt in the order of the reply, and one that names a collection which the worker decides only for a
    turn: without one it decides what its map names, and nothing that another part of the reply is about."""
    from evermatter import read_door_recall
    from evermatter.collection_store import ownership
    from evermatter.governance import egress

    decided = []
    monkeypatch.setattr(ownership, "owned", lambda _root, path: path)
    monkeypatch.setattr(egress, "release_among", lambda _root, paths, level: set(paths))
    monkeypatch.setattr(egress, "release_level_for", lambda _root, path: decided.append(path))
    answer = SimpleNamespace(records=[{"path": PLAN}, {"path": PAGE}, {"path": OTHER}], reply={"map": {"items": [
        {"kind": "anchor", "ref": f"plan:{PLAN}#Berths"}, {"ref": PAGE, "path": PAGE}, {"ref": OTHER, "path": OTHER}]}})
    assert read_door_recall.withheld(tmp_path, answer, {"turn": turn}) == [] and decided == recorded


def whole_packet(*whys, used=3000, **more):
    """A recall as REST sends it: the whole packet, with its sizes and the digest of its leads."""
    leads_of_it = context_task._with_generation({"state": "ready", "candidates": [lead(0, *whys)], "missing": []})
    result = packet(**{"task_context": leads_of_it, "budget": {
        "limit_chars": 6000, "used_chars": used + context_task.packet_chars(leads_of_it)}, **more})
    result["budget"]["serialized_chars"] = context_views.serialized_chars(result)
    return result


def rest(data) -> bytes:
    return json.dumps({"success": True, "data": data}).encode()


@pytest.mark.parametrize(("worker", "engine", "marked", "verdict", "named"), [
    (whole_packet(BARE), whole_packet(QUOTED), True, "worker_warming", WHY),
    (whole_packet(BARE), whole_packet(QUOTED, used=3020), False, "differs", WHY),
    (whole_packet(BARE), whole_packet(QUOTED, used=3020, capture_policy="Ask."), True, "differs", "$.reply.capture_policy:extra"),
    (whole_packet(BARE, vocabulary_delta=WORDS, used=3100), whole_packet(BARE), False, "differs", "$.reply.vocabulary_delta:missing"),
    (whole_packet(BARE, used=3100), whole_packet(BARE), False, "differs", f"$.reply.{reply_judge.name('budget')}.*:value"),
], ids=["a line that only the engine quotes", "without the worker's word", "another block", "new vocabulary", "another size"])
def test_the_whole_packet_of_a_recall_over_rest_is_excused_as_its_short_form_is(worker, engine, marked, verdict, named):
    """Catches a right engine that counts as wrong over REST alone, because the packet says its sizes and the digest of its
    leads there, and an excuse that hides more than what follows from the one thing that it names."""
    marks = ([read_door.mark({"kind": read_door.COLD_TITLES})] if marked else [], [])
    found = compare(rest(worker), rest(engine), marks, recall=True, rest=True)
    assert found.verdict == verdict and named in found.classes, found


@pytest.mark.parametrize(("more", "digest", "verdict"), [
    (0, None, "worker_warming"), (1, None, "differs"), (0, "0" * 32, "differs"),
], ids=["what follows from the line", "another size", "another digest"])
def test_every_detail_of_a_recall_over_mcp_is_excused_as_its_short_form_is(more, digest, verdict):
    """Catches a right engine that counts as wrong after each start of the worker, because a recall with every detail says
    its sizes and the digest of its leads, and an excuse that hides such a value of the engine's own."""
    worker, engine = whole_packet(BARE), whole_packet(QUOTED, used=3000 + more)
    engine["task_context"]["generation"] = digest or engine["task_context"]["generation"]
    # The server adds the last part after the sizes were counted.
    replies = (mcp({**recall_summary.project(reply, "full"), "store": {"state": "ready"}}) for reply in (worker, engine))
    cold = ([read_door.mark({"kind": read_door.COLD_TITLES})], [])
    assert compare(*replies, cold, recall=True).verdict == verdict


def test_leads_whose_digest_is_wrong_are_a_difference():
    """Catches an excuse for the engine's own digest."""
    engine = whole_packet(QUOTED, used=3020)
    engine["task_context"]["generation"] = "0" * 32
    cold = ([read_door.mark({"kind": read_door.COLD_TITLES})], [])
    assert compare(rest(whole_packet(BARE)), rest(engine), cold, recall=True, rest=True).verdict == "differs"


def test_a_save_between_the_two_reads_of_a_whole_packet_shows_no_page_that_its_caller_may_not_see():
    """Catches a hook that loses the door at a save, because only the whole packet says which state of the vault it read."""
    before, after = (rest(whole_packet(BARE, generation={"freshness_key": f"notes {at}"})) for at in (1, 2))
    found = compare(before, after, ([], []), recall=True, rest=True)
    assert found.verdict == "differs" and "governance" not in found.classes
    assert settled(found, moved=True, marked=True, again=False).verdict == "store_moved"
    assert settled(found, moved=False, marked=True, again=False).verdict == "differs"


@pytest.mark.parametrize(("ref", "verdict"), [(NEW, "worker_behind"), (HIDDEN, "differs")], ids=["let-go", "not-let-go"])
def test_a_whole_packet_beside_an_earlier_map_waits_as_its_short_form_does(ref, verdict):
    """Catches a hook that loses the door after a save, because the whole packet names more than its short form and nothing
    says that the door let that go; and a hidden page that waits there for the worker's next map."""
    worker, engine = (rest(whole_packet(
        BARE, used=3000 + at, generation={"freshness_key": f"notes {at}", "map_generation": f"g{at}"},
        map={"generation": f"g{at}", "items": items})) for at, items in ((1, []), (2, [{"ref": ref, "title": "Tide table"}])))
    found = compare(worker, engine, ([EARLIER], []), recall=True, rest=True, lets_go=LETS_GO)
    assert (found.verdict, "governance" in found.classes) == (verdict, verdict == "differs"), found
    assert compare(worker, engine, ([], []), recall=True, rest=True, lets_go=LETS_GO).verdict == "differs"
    assert compare(engine, engine, ([EARLIER], []), recall=True, rest=True, lets_go=LETS_GO).verdict == "same"


def test_a_whole_packet_that_the_worker_cut_short_is_no_measure_as_its_short_form_is_none():
    """Catches a hook that loses the door because the worker once ran out of time, and an excuse for a gap that both name."""
    short, full = whole_packet(**NO_TIME), rest(whole_packet(**BY_REF))
    found = compare(rest(short), full, ([CUT], []), recall=True, rest=True, lets_go=LETS_GO)
    assert found.verdict == "differs"  # The worker also held other leads, which the engine dropped.
    assert compare(rest(short), full, ([], []), recall=True, rest=True, lets_go=LETS_GO).verdict == "differs"
    both = rest(whole_packet(**NO_TIME, **BY_REF))
    assert compare(rest(short), both, ([CUT], []), recall=True, rest=True, lets_go=LETS_GO).verdict == "differs"


def test_a_lead_that_the_quoted_line_left_no_room_for_waits_for_a_worker_with_titles_over_rest_too():
    """Catches a right engine that counts as wrong because REST does not say in a sentence that a lead did not fit, and one
    that dropped a lead without a word and is excused."""
    cold = ([read_door.mark({"kind": read_door.COLD_TITLES})], [])
    both = {"state": "ready", "candidates": [lead(0, BARE), lead(1)], "missing": []}
    fewer = {"state": "ready", "candidates": [lead(0, QUOTED)], "missing": [
        {"role": "task_context", "reason": "task_candidates_truncated"}]}
    worker, engine = (whole_packet(task_context=context_task._with_generation(block)) for block in (both, fewer))
    assert compare(rest(worker), rest(engine), cold, recall=True, rest=True).verdict == "worker_warming"
    assert compare(rest(worker), rest(engine), ([], []), recall=True, rest=True).verdict == "differs"
    engine["task_context"]["missing"] = []
    assert compare(rest(worker), rest(engine), cold, recall=True, rest=True).verdict == "differs"


class Whole:
    """The real ingress before the real application, which is the door and the worker in one process. An engine that
    ``knows`` the worker's last packet stands behind the door."""

    def __init__(self, vault, over_rest, monkeypatch):
        self.asked, self.over_rest = [], over_rest
        self.door = read_door_ingress.DoorUpstream(vault / "no.sock")
        self.gate, self.worker = over_rest.gate, read_door.DoorNoted(over_rest.gate.app)
        self.ingress = ServiceIngress()
        self.ingress.door = self.door
        monkeypatch.setattr(DOOR, "link", SimpleNamespace(
            lease=DOOR.link.lease, state=DOOR.link.state, marks=read_door.marks_of, dropped=0,
            record=lambda left: [read_door_control._record(vault, json.loads(json.dumps(one, default=str))) for one in left]))

    async def __aenter__(self):
        await self.door._client.aclose()
        self.door._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=lambda *call: self.gate(*call)), base_url="http://localhost", timeout=None)
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.worker), base_url="http://worker", timeout=None)
        self.ingress.resume(self._client)
        return self

    async def __aexit__(self, *_):
        await self.door.aclose()
        await self._client.aclose()

    async def ask(self, body: dict, **headers: str) -> dict:
        """The reply that the caller gets for one request, once all that it set going has ended."""
        self.door.advertise(read_door_serve.routes(), read_door_serve.shadowed(), "1.0.0")
        asked = [{"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}]
        sent = []

        async def receive():
            return asked.pop() if asked else await asyncio.Event().wait()

        async def send(message):
            sent.append(message)

        given = {"authorization": f"Bearer {KEY}", "content-type": "application/json", **headers}
        await self.ingress(_scope(target="/api/recall_context", headers=[
            (name.encode(), value.encode()) for name, value in given.items()]), receive, send)
        await asyncio.gather(*self.door._copies)
        self.door._next_sample.clear()
        assert sent[0]["status"] == 200, sent
        return json.loads(b"".join(message.get("body", b"") for message in sent))


@pytest.fixture
def whole(over_rest, vault, monkeypatch, tmp_path):
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    monkeypatch.setattr(media_brakes, "short_of_memory", lambda: False)
    monkeypatch.setattr(DOOR, "routes", None)
    monkeypatch.setattr(DOOR, "withdrawn", {})
    found = Whole(vault, over_rest, monkeypatch)
    with closing(Shadow(vault)) as store:
        monkeypatch.setattr(DOOR, "shadow", store)
        yield found


@pytest.mark.parametrize(("mode", "more", "way", "implementation"), [
    ("on", {}, "served", "core"),
    ("on", {"anchor": PAGE}, "args_unported", "fallback"),
    ("shadow", {}, None, "python"),
], ids=["served", "passed", "in the shadow"])
def test_one_request_of_the_hook_leaves_one_row_of_each_kind(
        whole, monkeypatch, tmp_path, caplog, mode, more, way, implementation):
    """Catches a request that the ledger, the log, the watch or the count of the owner's key counts twice, because the door notes a pass, a copy or a
    comparison too, one that a served reply loses, and one that counts as an MCP call."""
    from evermatter import command_surface, metrics, runtime_readiness

    monkeypatch.setenv(OVER_REST, mode)
    watched, counted, told = [], [], []
    observe = latency_watch.observe
    monkeypatch.setattr(latency_watch, "observe", lambda **what: watched.append(what) or observe(**what))
    monkeypatch.setattr(metrics, "inc_counter", lambda name, labels=None, *_: counted.append((name, labels)))
    monkeypatch.setattr(command_surface, "_log_tool_success", lambda **_: told.append("mcp"))
    monkeypatch.setattr(runtime_readiness, "get_silent_traffic_monitor", lambda: told.append("mcp"))
    monkeypatch.setattr(DOOR, "routes", read_door_serve.routes())
    monkeypatch.setattr(DOOR, "shadowed", read_door_serve.shadowed())

    async def scenario():
        async with whole:
            return await whole.ask({"turn": TURN, "client": "claude-code", **more}, **HOOK, **{"cf-ray": "a-ray"})

    with caplog.at_level("INFO", logger="evermatter.local_ingress"):
        reply = asyncio.run(scenario())
    assert [line for line in caplog.messages if "owner_credential_transit" in line] == [
        "event=owner_credential_transit credential=rest_api_key transit=cloudflare"]
    status = whole.door.status()
    assert reply["success"] is True and reply["data"]
    assert (status["served"], status["passes"]) == (int(way == "served"), {} if way in (None, "served") else {way: 1})
    if way == "served":
        assert status["samples"] == {"kept": 1}, "control: the worker read it too, for the comparison"
    if way is None:
        assert DOOR.shadow.summary()[read_door.RECALL_REST]["reads"] == 1, "control: the door read it too"

    [row] = _rows()
    assert (row["tool"], row["rendering"], row["transport"], row["outcome"], row["client_name"]) == (
        "activate_context", "recall_context", "rest", "ok", "claude-code")
    assert row["hook_fetch"] == {"for": "prompt", "id": f"{7:016x}"} and row["implementation"] == implementation
    assert row["total_ms"] > 0 and row["principal_kind"] and row["spans"]
    assert f"door.pass.{way}" in str(row["spans"]) or way in (None, "served")
    assert TURN not in json.dumps(row) and call_ledger.verify(call_ledger.ledger_path()) == []
    logged = [json.loads(line) for line in (tmp_path / "logs/activations.jsonl").read_text("utf-8").splitlines()]
    assert len(logged) == 1
    # The first one goes with the row of the query log.
    assert sorted((one["surface"], one["tool"], one["outcome"]) for one in watched) == [
        ("activation", "activate_context", "ok"), ("rest", "activate_context", "ok")]
    assert counted.count(("evermatter_tool_calls_total", {"tool": "activate_context", "outcome": "success"})) == 1
    assert told == []


# -- a slow engine -----------------------------------------------------------------------------------------------


#: What the door has for a recall over REST in the shipped code. The other tests here give it all the time.
SHIPPED = read_door.BUDGETS_MS[read_door.RECALL_REST]
WORKED = b'{"success": true, "data": {"map": {"items": []}}}'
WORKER_MS = 300


class Engine:
    """A read engine behind its real socket that answers each read with ``reply``: at once, ``late_ms`` after the door
    gives it up, or never."""

    def __init__(self, path, reply):
        self.path, self.reply, self.late_ms, self.asked = path, reply, float("-inf"), 0
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(os.fspath(path))
        self._listener.listen(4)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        with suppress(OSError):
            while True:
                sock, _ = self._listener.accept()
                threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock):
        with sock, suppress(OSError, read_engine_client.EngineFailure):
            while True:
                frame = read_engine_client._receive(sock, time.monotonic() + 60)
                told = {"id": frame["id"], "status": "ok", "v": read_engine_client.PROTOCOL_VERSION,
                        "engine": {"version": __version__}}
                if frame["op"] == "recall":
                    self.asked += 1
                    if self.late_ms is None:
                        continue
                    waits_ms = frame["budget_ms"] - read_engine_client.REPLY_GRACE_MS + 50
                    time.sleep(max(0, waits_ms + self.late_ms) / 1000)
                    told = {"id": frame["id"], "status": "served", "reply": self.reply, "records": [{"path": PAGE}],
                            "intents": []}
                read_engine_client._send(sock, told)

    def close(self):
        self._listener.close()


@pytest.fixture
def slow(whole, over_rest, monkeypatch, tmp_path):
    """The whole service with an engine of its own and a worker that takes 300 ms for each reply."""
    engine = Engine(tmp_path / "engine.sock", packet())
    client = read_engine_client.ReadEngineClient(
        engine.path, grants=False, hard_bound_ms=read_door.ENGINE_LATE_MS, release=__version__)
    monkeypatch.setattr(read_engine_client, "client", lambda: client)

    async def worker(scope, receive, send):
        await asyncio.sleep(WORKER_MS / 1000)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": WORKED})

    whole.worker, whole.engine = read_door.DoorNoted(worker), engine
    monkeypatch.setattr(DOOR, "routes", read_door_serve.routes())
    monkeypatch.setattr(whole.door, "_sample", lambda *_: None)  # the two replies differ, and nobody compares them here
    yield whole
    engine.close()


@pytest.mark.parametrize(("late_ms", "hangs", "way"), [
    (None, False, "engine_timeout"), (30, False, "engine_timeout"), (float("-inf"), True, "door_silent"),
], ids=["an engine that never answers", "an engine that is just too late", "a door that hangs"])
def test_a_slow_door_costs_the_hook_no_reply_and_the_next_request_no_wait(slow, monkeypatch, late_ms, hangs, way):
    """Catches a hook that gives up before the worker's reply because the door kept it waiting, and one that waits for
    the door again at its next request."""
    async def timed():
        began = time.monotonic()
        reply = await slow.ask({"turn": TURN}, **HOOK)
        return reply, (time.monotonic() - began) * 1000

    def ways() -> dict[str, int]:
        return dict(slow.door.status()["passes"])

    async def scenario():
        async with slow:
            await timed()
            assert slow.door.status()["served"] == 1 and slow.engine.asked == 1, "control: an engine in time is served"
            read_door.BUDGETS_MS[read_door.RECALL_REST] = SHIPPED
            slow.engine.late_ms = late_ms
            if hangs:
                async def silent(_scope, _receive, _send):
                    await asyncio.Event().wait()

                slow.gate = silent
            # This process is the door, the engine and the worker at once, and a busy machine may stop it. A door that
            # costs too much does so each time.
            waits = []
            for tried in range(1, 4):
                slow.door._rests.clear()
                reply, waited = await timed()
                assert reply == json.loads(WORKED) and ways()[way] == tried
                waits.append(waited)
                reply, waited = await timed()
                assert reply == json.loads(WORKED) and ways()["resting"] == tried, "the next one does not ask the door"
                if waits[-1] < LIMIT_MS and waited < WORKER_MS + 100:
                    return waits
                time.sleep(1.1)  # the client asks no engine for a second after one that was too late
            raise AssertionError(f"the hook gave up: {waits}")

    waits = asyncio.run(scenario())
    print("== waited", waits)
    assert waits[-1] >= WORKER_MS + 100, "control: the door did take some of the time"


LIMIT_MS = retrieve_hook.SESSION_CONTEXT_BUDGET_SECONDS * 1000
