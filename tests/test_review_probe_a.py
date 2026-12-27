"""Review probes. They print; each asserts what a RIGHT engine should get."""
import copy
import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime

import pytest
from test_read_door_recall import *  # noqa: F403
from test_read_door_recall import CLAIM, LOGGED, PAGE, WORDS, packet, recall, connector, ask  # noqa: F401
from test_recall_reply_fits import _packet as large_packet

from evermatter import (
    read_door, read_door_shadow, read_engine_client, recall_fit, reply_judge, served_context, structured_collections,
)
from evermatter.read_door_shadow import compare as judge, forbidding, settled

try:
    from evermatter import read_door_release
except ImportError:
    read_door_release = None


def wire(reply):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": reply}}).encode()


def entry(second):
    stamp = f"2030-01-02T03:04:{second:02d}Z"
    return {"entries": [{"collection": {"ref": "evermatter://memory/00000000-0000-4000-8000-0000000000d1", "title": "Fleet"},
                         "state": "ready", "summary": "Two boats, read at 03:04 UTC", "read_at": stamp, "total": 1,
                         "truncated": False, "rows": [{"key": "sloop", "values": {"to": "far quay"}}]}]}


def through_fit(released, limit):
    """What fitted_recall leaves as proof, for one side."""
    marks = []
    token = read_door._LEFT.set(marks)
    try:
        fitted = recall_fit.fit(released, {}, limit)
        if hasattr(read_door, "fit_basis"):
            read_door.note_fit(read_door.fit_basis(released, {}, limit), fitted.reply, bool(fitted.cut))
    finally:
        read_door._LEFT.reset(token)
    return fitted, marks


def test_p1_two_equal_cut_recalls_read_in_different_seconds():
    began = datetime(2030, 1, 2, 3, 4, tzinfo=UTC).timestamp()
    windows = (began + 5, began + 5.9), (began + 6, began + 6.9)
    (one, left), (two, kept) = (through_fit(large_packet(records=entry(second)), 6000) for second in (5, 6))
    print("cut:", one.cut, two.cut, "records kept:", "records" in one.reply, "records" in two.reply)
    a, b = copy.deepcopy(one.reply), copy.deepcopy(two.reply)
    for reply in (a, b):
        for item in (reply.get("records") or {}).get("entries", ()):
            item.pop("read_at", None)
    print("equal but for read_at:", a == b)
    found = judge(wire(one.reply), wire(two.reply), (left, kept), recall=True, observed=windows)
    found = settled(found, moved=False, marked=True, again=False)
    print("P1 verdict:", found.verdict, found.classes, "FORBIDS:", forbidding(found.verdict, found.classes))
    assert not forbidding(found.verdict, found.classes)


def test_p2_worker_had_no_time_for_the_vocabulary():
    left = [read_door.mark({"kind": getattr(read_door, "VOCABULARY_UNREAD", "vocabulary_unread")})]
    kept = [read_door.mark({**CLAIM}), read_door.mark({"kind": "vocabulary_proposal", "block": WORDS})]
    if read_door_release is None:
        left, kept = [], []
    found = judge(wire(packet()), wire(packet(vocabulary_delta=WORDS)), (left, kept), recall=True)
    print("P2 verdict:", found.verdict, found.classes, "FORBIDS:", forbidding(found.verdict, found.classes))
    assert not forbidding(found.verdict, found.classes)


@pytest.mark.parametrize("text", ["Far quay", "Rewrite README.md", "docs/plan.md", "[[Other]]", "Knowledge Base/Notes/other"])
def test_p3_a_plain_text_of_a_row_in_a_recall(recall, text):
    fleet, key = "00000000-0000-4000-8000-0000000000d1", "00000000-0000-4000-8000-0000000000e1"
    ref = f"evermatter://memory/{fleet}"
    row = structured_collections.record_ref(fleet, key)
    reply = packet(records={"entries": [{"collection": {"ref": ref, "title": "Fleet"}, "state": "ready",
                                         "rows": [{"key": "sloop", "ref": row, "values": {"note": text}}]}]})
    path = "Knowledge Base/Records/fleet.md"
    how, said, _ = recall(reply, records=[{"path": PAGE, "unit": "evermatter://memory/00000000-0000-4000-8000-0000000000a1"},
                                          {"path": path, "unit": ref}, {"path": path, "unit": row}])
    faults = getattr(ask, "attempts", None)
    print("P3", repr(text), "->", how, said and said.get("records", {}).get("entries", [{}])[0].get("rows"))
    assert how == "served"


@pytest.mark.skipif(read_door_release is None, reason="base")
def test_p4_a_private_row_that_could_not_be_amended(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    values = served_context.metadata({"map": {"generation": "map-g"}})
    ident = "a" * 32
    assert served_context.record(root, identifier=ident, at=1, audience="owner", view="v", session=None, purpose=None,
                                 values=values, offered=None) == ident
    marks = []
    token = read_door._LEFT.set(marks)
    with closing(sqlite3.connect(served_context.sidecar_path(root), isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")  # another recall of the worker writes for longer than 25 ms
        try:
            served_context.restate(root, ident, {"turn_slice": {"state": "ready", "items": []}})
        finally:
            other.execute("ROLLBACK")
            read_door._LEFT.reset(token)
    ok = served_context.comparison_receipt(root, ident, marks)
    print("P4 worker's own row verified:", ok)
    issues = () if ok else ("$.reply.served_context_id:worker_unverified",)
    reply = packet(served_context_id=ident)
    found = judge(wire(reply), wire({**reply, "served_context_id": "b" * 32}), ([], []), recall=True, receipt_issues=issues)
    print("P4 verdict:", found.verdict, found.classes, forbidding(found.verdict, found.classes))
    assert not forbidding(found.verdict, found.classes)


@pytest.mark.skipif(read_door_release is None, reason="base")
def test_p5_a_short_filtered_word_and_a_cut_search():
    marks = []
    token = read_door._LEFT.set(marks)
    try:
        read_door.left_filtered({"hits": [{"path": "a.md", "cited_by": [{"ref": "x", "type": "note"}]}]},
                                {"hits": [{"path": "a.md", "cited_by": []}]})
    finally:
        read_door._LEFT.reset(token)
    from evermatter import commands
    cut = read_door.mark({"kind": read_door.CUT_SEARCH})
    worker = {"hits": [{"path": "a.md", "type": "insight"}], "notice": commands._SEARCH_NOTICE_WARMING}
    engine = {"hits": [{"path": "a.md", "type": "insight"}, {"path": "b.md", "type": "note"}]}
    found = judge(wire(worker), wire(engine), ([cut, *marks], []), release_paths=frozenset({"a.md", "b.md"}))
    print("P5 verdict:", found.verdict, found.classes, forbidding(found.verdict, found.classes))
    without = judge(wire(worker), wire(engine), ([cut], []), release_paths=frozenset({"a.md", "b.md"}))
    print("P5 without the filter:", without.verdict)
    assert not forbidding(found.verdict, found.classes)
