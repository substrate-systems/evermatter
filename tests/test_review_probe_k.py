"""Round 2 probe: a worker without titles that chose other leads (K2), and a receipt that it could not write (N1)."""
import sqlite3
from contextlib import closing

import pytest
from test_read_door_recall import *  # noqa: F403
from test_read_door_recall import BARE, QUOTED, REFS, lead, leads, packet
from test_read_door_shadow import mcp

from evermatter import read_door, recall_summary, served_context
from evermatter.read_door_shadow import asks_again, compare as judge, forbidding

FULL = {"limits": [recall_summary._LIMIT_DID_NOT_FIT]}

CASES = {
    "the longer quote took the room of a lead": (leads(lead(0, BARE), lead(1)), leads(lead(0, QUOTED), **FULL), "python_cold_titles"),
    "the longer quote took the room of a link": (leads(lead(0, BARE, BARE)), leads(lead(0, QUOTED, links_omitted=1)), "python_cold_titles"),
    "the worker could not choose its leads": (leads(lead(0), lead(1)), leads(lead(2), lead(0)), "python_cold_leads"),
    "the worker could not follow a replaced page": (leads(lead(0)), leads(lead(0, successor_ref=REFS[3])), "python_cold_leads"),
}


@pytest.mark.parametrize("name", CASES)
def test_k2(name):
    worker, engine, mark = CASES[name]
    found = judge(mcp(worker), mcp(engine), ([read_door.mark({"kind": mark})], []), recall=True, lets_go=lambda _name: True)
    print("K2", name, "->", found.verdict, "forbids", forbidding(found.verdict, found.classes), "asks again", asks_again(found))
    assert not forbidding(found.verdict, found.classes)


@pytest.mark.skipif(not hasattr(read_door, "RECEIPT_UNWRITTEN"), reason="earlier commit")
@pytest.mark.parametrize("step", ["append", "restate"])
def test_n1(tmp_path, monkeypatch, step):
    from types import SimpleNamespace

    from evermatter import vault
    from evermatter.read_door_process import DOOR, Gate
    from evermatter.read_door_shadow import WorkerReply

    root = tmp_path / "vault"
    root.mkdir()
    monkeypatch.setattr(vault, "resolve_vault", lambda: root)
    monkeypatch.setattr(DOOR, "link", None)
    served_context.finalize(root, packet())
    worker, marks = packet(), []
    if step == "restate":
        served_context.finalize(root, worker)
    token = read_door._LEFT.set(marks)
    with closing(sqlite3.connect(served_context.sidecar_path(root), isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        try:
            if step == "append":
                served_context.finalize(root, worker)
            else:
                served_context.restate(root, worker["served_context_id"], {"turn_slice": {"state": "ready", "items": []}})
        finally:
            other.execute("ROLLBACK")
            read_door._LEFT.reset(token)
    for wrong in ({}, {"limits": ["Wrong."]}):
        attempt = read_door.Attempt(shadow=True, served=True, command=read_door.RECALL)
        attempt.context_receipt = {"identifier": "e" * 32, "values": {}}
        engine = packet(served_context_id="e" * 32, served_context_evidence=served_context._composition_evidence(), **wrong)
        reply = [{"type": "http.response.start", "status": 200, "headers": []}, {"type": "http.response.body", "body": mcp(engine)}]
        found = Gate._compare(attempt, reply, WorkerReply(200, True, 10, 1.0, 1.0, [], mcp(worker)), "copy", 1, left=marks, recall=True)[0]
        print("N1", step, "engine wrong" if wrong else "engine right", "->", found.verdict, found.classes, "forbids", forbidding(found.verdict, found.classes))
        assert bool(forbidding(found.verdict, found.classes)) is bool(wrong)


@pytest.mark.parametrize("number", [6, 9, 10, 11, 12])
def test_k2_usual_size(vault, monkeypatch, number):
    """The size that a hook and a connector ask for by default (6000), with leads of another count and length."""
    import json

    from test_context_catalogue import _built, _page
    from test_review_probe_h import asked, leads as shown_leads, rest
    from test_task_context_links import LEAD_BODY, _linked

    from evermatter import lexstore
    from evermatter.read_door_shadow import settled

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    targets = [_linked(vault, f"reference-{index}") for index in range(5)]
    for at in range(number):
        _page(vault, f"alignment-visit-{at}", body=LEAD_BODY * 3 + "\n" + "\n\n".join(
            f"The crew checks optical part {step} against [[{target.removesuffix('.md')}]] before the noon ferry leaves the stone quay."
            for step, target in enumerate(targets)) + "\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    (worker, left), (engine, kept) = (asked(vault, cold, monkeypatch, 6000, "rest") for cold in (True, False))
    kept = [one for one in kept if not one.startswith(("python_", "cut_out"))]
    found = settled(judge(rest(worker), rest(engine), (left, kept), recall=True, rest=True, lets_go=lambda _name: True), moved=False, marked=True, again=False)
    counts = [len(shown_leads(side, "rest")[0]) for side in (worker, engine)]
    print("K2 usual size, pages", number, "| leads served", counts, "| used", [side["budget"]["used_chars"] for side in (worker, engine)], "|", found.verdict, forbidding(found.verdict, found.classes)[:5])
