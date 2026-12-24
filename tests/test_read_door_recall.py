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
from test_read_door_serve import (  # noqa: F401 - the fixture is used by name
    OTHER,
    PAGE,
    ask,
    replaces_a_source,
)
from test_read_door_shadow import mcp, shadow  # noqa: F401 - the fixture is used by name
from test_recall_reply_fits import _packet as large_packet
from test_recall_summary import _packet as whole_packet

from evermatter import (
    activation_conventions,
    command_surface,
    commands,
    context_roles,
    context_task,
    context_views,
    disk_report,
    due_state,
    episode_nudge,
    kbdir,
    query_log,
    read_door,
    read_door_control,
    read_door_recall,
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
)
from evermatter.governance import principal
from evermatter.read_door_process import DOOR
from evermatter.read_door_shadow import (
    Compared,
    Read,
    asks_again,
    compare,
    forbidding,
    settled,
)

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
    return recall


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


def test_a_source_that_is_replaced_during_a_recall_keeps_the_packet_back(recall, vault):
    """Catches a lead that names or quotes a Source which was replaced after the engine had read which ones are."""
    assert recall()[0] == "served"
    assert recall(meanwhile=lambda: replaces_a_source(vault))[::2] == ("corrections_moved", [])
    assert recall()[0] == "served", "control: the receipt itself does not hold this recall back"


def test_the_shadow_names_what_a_caller_is_told_once_and_compares_the_rest(shadow):  # noqa: F811
    """Catches a shadow that calls every first recall different, one that counts such a part as equal, and one that
    leaves a difference beside it out."""
    plain, told = packet(), packet(vocabulary_delta=WORDS, episode_due={"rule": "save"})
    found = compare(mcp(told), mcp(plain), recall=True)
    assert found == Compared("same", ("not_compared:episode_due", "not_compared:vocabulary_delta"))
    assert compare(mcp(told), mcp(plain)).verdict == "differs", "no other read may leave a part out"
    assert compare(mcp(plain), mcp(plain), recall=True) == Compared("same")
    wrong = compare(mcp(told), mcp({**plain, "limits": ["Recent changes may be missing, or shown as they were before."]}), recall=True)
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


def test_a_cut_beside_a_part_that_is_told_once_says_nothing_of_the_engine():
    """Catches a right engine that counts as wrong because only the worker's reply had to hold the new vocabulary and
    lost its map to it, and a cut that hides a difference of its own."""
    cut = {name: value for name, value in packet(omitted=["map"]).items() if name != "map"}
    found = compare(mcp({**cut, "vocabulary_delta": WORDS}), mcp(packet()), recall=True)
    assert found.verdict == "told_apart" and "$.reply.map:extra" in found.classes and asks_again(found)
    assert compare(mcp(cut), mcp({**packet(), "omitted": ["vocabulary_delta"]}), recall=True).verdict == "told_apart"
    # The copy that asks again is told nothing, so then a difference counts.
    assert compare(mcp(cut), mcp(packet()), recall=True).verdict == "differs"
    assert compare(mcp(packet(vocabulary_delta=WORDS, limits=["One."])), mcp(packet()), recall=True).verdict == "differs"
    assert compare(mcp({**cut, "vocabulary_delta": WORDS}), mcp(None, error="NOT_FOUND: no page"), recall=True).verdict == "differs"
    kept_back = {f"{read_door.WITHHELD}:0": f"{read_door.WITHHELD} $.map"}
    alone = compare(mcp({**cut, "vocabulary_delta": WORDS}), mcp(packet()), ([], []), kept_back, recall=True)
    assert alone.verdict == "differs" and "governance" in alone.classes, "what only the door kept back counts all the same"


def test_a_recall_of_a_worker_that_just_started_is_not_compared():
    """Catches a right engine that counts as wrong after each restart, because the worker cannot quote a line of a
    linked page yet, and a right recall that no longer counts then."""
    cold = [read_door.mark({"kind": read_door.COLD_TITLES})]
    quoted, plain = packet(positions=[{"why": "linked: \"Moor it at noon.\""}]), packet(positions=[{"why": "linked"}])
    assert compare(mcp(plain), mcp(quoted), (cold, []), recall=True).verdict == "worker_warming"
    assert compare(mcp(plain), mcp(plain), (cold, []), recall=True).verdict == "same"
    assert compare(mcp(plain), mcp(quoted), ([], []), recall=True).verdict == "differs"
    # The line comes from another page, and its release has a receipt of its own. Nothing else that a read records may differ.
    assert compare(mcp(plain), mcp(quoted), ([*cold, "receipt:a"], ["receipt:b"]), recall=True).verdict == "worker_warming"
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


@pytest.mark.parametrize("worker", [packet(**NO_TIME), packet(**UNREAD), packet()], ids=["no-time", "a-lane", "says-nothing"])
def test_a_recall_that_the_worker_cut_short_is_no_measure_of_a_whole_one(worker):
    """Catches a right engine that loses a release's switch, because the worker once had no time for a lead that the
    engine names. And a recall that both answered alike and that does not count as equal."""
    found = on_a_cut_recall(worker, packet(**BY_REF))
    assert found.verdict == "worker_cut" and not asks_again(found) and not forbidding(found.verdict, found.classes)
    assert settled(found, moved=True, marked=True, again=False) == found
    assert on_a_cut_recall(worker, packet(**BY_PATH)).verdict == "worker_cut", "a page that was let go, by its path"
    assert on_a_cut_recall(worker, worker).verdict == "same"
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
    assert on_a_cut_recall(packet(**both), packet(**UNREAD, **BY_REF)).verdict == "worker_cut"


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
        recall_summary.attach(whole_packet(**said))
    finally:
        read_door._LEFT.reset(token)
    assert marks == ([CUT] if cut else [])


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
    (leads(lead(0, FIRST), **FULL), leads(lead(0, QUOTED), lead(1)), "python_cold_titles", "told_apart", WHY),
    (leads(lead(0, FIRST), **FULL), leads(lead(0, QUOTED, text="Nine boats fit."), lead(1)), "python_cold_titles", "differs",
     "truth"),
    (leads(lead(0, FIRST), **FULL), leads(lead(0, QUOTED), positions={"items": [{"ref": REFS[3]}]}), "python_cold_titles",
     "differs", "governance"),
    (leads(lead(0, BARE)), leads(lead(0, QUOTED, text="Nine boats fit.")), "python_cold_titles", "differs", "truth"),
    (leads(lead(0, BARE)), leads(lead(0, QUOTED), lead(3)), "python_cold_titles", "differs", "governance"),
    (leads(lead(0, BARE)), leads(lead(0, "contradicts (out): Moor it at noon.")), "python_cold_titles", "differs",
     WHY),
    (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED)), "python_cold_titles", "differs", "truth"),
    (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED), **FULL), "python_cold_titles", "told_apart", "truth"),
    (leads(lead(0, BARE, BARE)), leads(lead(0, QUOTED, links_omitted=1)), "python_cold_titles", "told_apart", "truth"),
    (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED, text="Nine boats fit."), **FULL), "python_cold_titles", "differs", "truth"),
    (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED), lead(3), **FULL), "python_cold_titles", "differs", "governance"),
    (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED), **FULL, positions={"items": []}), "python_cold_titles", "differs",
     "$.reply.positions:extra"),
    (leads(lead(0), lead(1)), leads(lead(2), lead(0)), "python_cold_leads", "told_apart", "truth"),
    (leads(lead(0), lead(1)), leads(lead(2), lead(0)), None, "differs", "governance"),
    (leads(lead(0)), leads(lead(0, successor_ref=REFS[3])), "python_cold_leads", "told_apart", SUCCESSOR),
    (leads(lead(0), lead(1)), leads(lead(2), lead(0, text="Nine boats fit.")), "python_cold_leads", "differs", "truth"),
    (leads(lead(0)), leads(lead(0), positions={"items": [{"ref": REFS[3]}]}), "python_cold_leads", "differs", "governance"),
], ids=["quote", "another-quote", "another-quote-unmarked", "no-quote-of-the-engine", "another-quote-and-relation",
        "another-quote-and-a-page", "no-room-beside-another-quote", "no-room-beside-another-quote-and-another-text",
        "no-room-beside-another-quote-and-a-page", "quote-and-another-text", "quote-and-a-page", "another-relation", "a-lead-less", "no-room-for-a-lead", "no-room-for-a-link",
        "no-room-and-another-text", "no-room-and-a-page", "no-room-and-another-block", "another-lead", "another-lead-unmarked",
        "successor", "another-lead-and-another-text", "a-page-beside-the-leads"])
def test_a_worker_without_titles_explains_only_what_it_could_not_say(worker, engine, marked, verdict, named):
    """Catches a save, after which the worker's list of titles is not current, that explains every fault of the engine
    away. And a right engine that counts as wrong because a line that it could quote took the room of a lead, or because
    only it could choose and complete its leads."""
    found = compare(mcp(worker), mcp(engine), ([read_door.mark({"kind": marked})] if marked else [], []), recall=True)
    assert found.verdict == verdict and named in found.classes
    assert bool(forbidding(found.verdict, found.classes)) is (verdict == "differs")
    assert asks_again(found) is (verdict == "told_apart")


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
    assert asks_again(right)
    found = settled(compare(mcp(cut), mcp(engine), ([], []), recall=True), moved=False, marked=True, again=again)
    assert found.verdict == "differs" and named in forbidding(found.verdict, found.classes)


def test_a_page_that_the_cut_took_out_of_the_workers_own_reply_is_none_too_many():
    """Catches a right engine that counts as showing too much because only the worker's reply had to be cut, and a mark
    that excuses another page than its own."""
    cut = {name: value for name, value in packet(omitted=["map"], vocabulary_delta=WORDS).items() if name != "map"}
    engine = packet(map={"generation": "g1", "items": [{"ref": REFS[0]}]})
    marked, other = ([read_door.mark({"kind": read_door.CUT_OUT, "name": name})] for name in (REFS[0], REFS[1]))
    assert compare(mcp(cut), mcp(engine), (marked, []), recall=True).verdict == "told_apart"
    assert "governance" in compare(mcp(cut), mcp(engine), (other, []), recall=True).classes
    assert compare(mcp(cut), mcp(engine), None, recall=True).verdict == "told_apart", "a worker without marks names the block"
