"""Round 2 probes: a cold quote beside a cut (K), the second read after an unread vocabulary (V)."""
import asyncio
import copy as copies
import json
from collections import Counter

import pytest
from test_read_door_recall import *  # noqa: F403
from test_read_door_recall import ask, connector, recall  # noqa: F401
from test_read_door_shadow import RECALL, WORDS, halves, mcp, recalled  # noqa: F401
from test_recall_reply_fits import _packet as large_packet
from test_recent_promotions import _as
from test_vocabulary_delta import _clean_state, _promote  # noqa: F401
from test_vocabulary_registries import _served

from evermatter import context_task, read_door, recall_fit, request_budget, vocabulary_delta
from evermatter.read_door_process import DOOR
from evermatter.read_door_shadow import asks_again, compare as judge, forbidding, settled

LINE = "Moor the second boat at the north quay before noon, and never beside the ferry, whose wash lifts it over the wall."


def recall_of(why, many=6):
    base = large_packet()
    leads = copies.deepcopy(base["task_context"])
    for at, item in enumerate(leads["candidates"][:many]):
        item["links"] = [{"target_ref": f"evermatter://memory/00000000-0000-4000-8000-00000000000{at}", "title": f"Berth {at}", "why": why}]
    return large_packet(task_context=context_task._with_generation(leads))


def fit(released, room):
    marks = []
    token = read_door._LEFT.set(marks)
    try:
        found = recall_fit.fit(released, {}, room)
        if found is not None and hasattr(read_door, "note_fit"):
            read_door.note_fit(read_door.fit_basis(released, {}, 6000), found.reply, bool(found.cut))
        if found is not None:
            read_door.left_out(released, found.reply)
    finally:
        read_door._LEFT.reset(token)
    return found, marks


@pytest.mark.parametrize("many", [1, 6])
def test_k1_a_cold_quote_in_a_recall_that_is_cut_to_size(many):
    seen, shown = Counter(), 0
    for room in (2000, 3000, 4000, 5000, 6000, 7000, 8000):
        for length in (20, 60, 114):
            worker, left = fit(recall_of("linked (out)", many), room)
            engine, kept = fit(recall_of("linked (out): " + LINE[:length], many), room)
            if worker is None or engine is None:
                seen["no reply"] += 1
                continue
            left = [*left, read_door.mark({"kind": read_door.COLD_TITLES})]
            try:
                found = settled(judge(mcp(worker.reply), mcp(engine.reply), (left, kept), recall=True), moved=False, marked=True, again=False)
            except TypeError as error:
                raise AssertionError(error) from error
            seen[found.verdict, bool(forbidding(found.verdict, found.classes)), asks_again(found)] += 1
            if forbidding(found.verdict, found.classes) and shown < 2:
                shown += 1
                print("K1 room", room, "line", length, "worker omitted", worker.reply.get("omitted"), "leads",
                      len(worker.reply.get("task_context", {}).get("candidates", ())), "| engine omitted", engine.reply.get("omitted"),
                      "leads", len(engine.reply.get("task_context", {}).get("candidates", ())), "|", found.verdict, found.classes[:7])
    print("K1 links", many, "(verdict, forbids, asks again):", dict(seen))
    assert not any(isinstance(key, tuple) and key[1] for key in seen)


def test_v1_the_second_answer_of_a_worker_that_had_no_time_for_the_words(tmp_path, monkeypatch):
    vault, call = _served(tmp_path, monkeypatch)
    _as(monkeypatch, "session-a")
    _promote(call, "vault.hosts")
    _as(monkeypatch, "session-b")
    real, late = request_budget.skipped_at_deadline, [True]
    monkeypatch.setattr(request_budget, "skipped_at_deadline", lambda stage, **how: (
        True if late[0] and stage == vocabulary_delta.STAGE else real(stage, **how)))

    def asked(again=b"", header=None):
        marks = []
        tokens = [(var, var.set(value)) for var, value in (
            (read_door._LEFT, marks), (read_door._AGAIN, again),
            (read_door.VOCABULARY_REPLAY, read_door.vocabulary_replay(header) if again else None))]
        try:
            return call("recall_context", {"turn": "which relations exist in this vault?"}), marks
        finally:
            for var, token in tokens:
                var.reset(token)

    unread = read_door.mark({"kind": read_door.VOCABULARY_UNREAD})
    first, left = asked()
    basis = read_door.vocabulary_basis(left)
    print("V1 first: block", "vocabulary_delta" in first, "unread mark", unread in left, "| basis that the door could hand on:", basis)
    late[0] = False
    header = None if basis is None else json.dumps(basis).encode()
    second, again = asked(b"anew", header)
    print("V1 second (complete read, in time): block", "vocabulary_delta" in second, "unread mark", unread in again)
    core, kept = asked()  # what a right engine says for the first request: nobody has told the words yet
    kept = [one for one in kept if one.partition(":")[0] in ("claim", "vocabulary_proposal") or not one.startswith("python_")]
    print("V1 marks that only the core leaves:", [one[:40] for one in kept if one not in again])
    print("V1 core: block", "vocabulary_delta" in core)
    for name, reply, marks, last in (("first", first, left, False), ("second", second, again, True)):
        found = settled(judge(mcp(reply), mcp(core), (marks, kept), recall=True), moved=False, marked=True, again=last)
        print("V1", name, "pair:", found.verdict, found.classes[:6], "FORBIDS:", forbidding(found.verdict, found.classes)[:4])
    assert not forbidding(found.verdict, found.classes)


def test_v2_the_same_through_the_ingress_and_the_door(recalled, monkeypatch):  # noqa: F811
    unread = read_door.mark({"kind": read_door.VOCABULARY_UNREAD})
    told = iter([[unread], [], [], []])
    monkeypatch.setattr(DOOR.link, "marks", lambda _copy: next(told))

    def engine(attempt):
        attempt.command = read_door.RECALL
        return mcp({**RECALL, "vocabulary_delta": WORDS})

    recalled.answer = engine
    recalled.again = (200, mcp(RECALL))
    asyncio.run(recalled.read(mcp(RECALL), tool="recall_context", arguments={"turn": "Find agate."}))
    status = recalled.counted("activate_context")
    print("V2 headers of the second read:", recalled.repeats)
    print("V2", status["same"], status["differs"], status["not_compared"], "BLOCKS:", status["blocks_a_switch"][:3])
    assert status["differs"]["count"] == 0
