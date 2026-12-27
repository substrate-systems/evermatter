"""Round 4 probe: a recall that the worker ran out of time on, or whose text encoder was busy (N). The same packet, whole, is the right core's."""
import json
from collections import Counter

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built, _page
from test_task_context_links import LEAD_BODY, TURN, _linked

from evermatter import find, lexstore, read_door, recall_fit, recall_summary, request_budget, working_set
from evermatter.read_door_shadow import asks_again, compare as judge, forbidding, settled


def mcp(reply):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": reply}}).encode()


def rest(reply):
    return json.dumps({"success": True, "data": reply}).encode()


def asked(vault, monkeypatch, room, form, *, seconds=None, encoder="available", wrong=None):
    marks = []
    with monkeypatch.context() as patch:
        patch.setattr(find, "borrow_query_resolver", lambda root, visible=None, **_k: find._get_query_resolver(root))
        patch.setattr(working_set, "signature_evidence", lambda _index, _turn: ({}, encoder, None))
        tokens = [(var, var.set(value)) for var, value in ((read_door._LEFT, marks), (read_door._AGAIN, b"anew"))]
        budget = None if seconds is None else request_budget.set_current(request_budget.RequestBudget(seconds=seconds))
        try:
            packet = json.loads(json.dumps(_activate(vault, turn=TURN, max_chars=room), default=str))
            if wrong:
                packet = {**packet, **wrong}
            if form == "rest":
                return packet, marks
            if form == "full":
                return recall_summary.project(packet, "full"), marks
            found = recall_fit.fit(packet, {}, room)
            if hasattr(read_door, "note_fit"):
                read_door.note_fit(read_door.fit_basis(packet, {}, room), found.reply, bool(found.cut))
            read_door.left_out(recall_summary.project(packet, "compact"), found.reply)
            return found.reply, marks
        finally:
            if budget is not None:
                request_budget.reset_current(budget)
            for var, token in tokens:
                var.reset(token)


@pytest.fixture
def larger(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    targets = [_linked(vault, f"reference-{index}") for index in range(5)]
    for number in range(8):
        _page(vault, f"alignment-visit-to-the-harbour-workshop-{number}", body=LEAD_BODY + "\n" + "\n\n".join(
            f"The crew checks optical part {at} against [[{target.removesuffix('.md')}]] before the noon ferry leaves the stone quay."
            for at, target in enumerate(targets)) + "\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    return vault


def judged(form, worker, left, engine, kept):
    body, more = rest if form == "rest" else mcp, {"recall": True, "rest": form == "rest", "lets_go": lambda _name: True}
    kept = [one for one in kept if not one.startswith(("python_", "cut_out"))]
    found = settled(judge(body(worker), body(engine), (left, kept), **more), moved=False, marked=True, again=False)
    return found, forbidding(found.verdict, found.classes)


@pytest.mark.parametrize("form", ["compact", "full", "rest"])
def test_n1(larger, monkeypatch, form):
    """The worker's text encoder was busy with something else. The leads are the same ones here: the least that can differ."""
    seen, shown = Counter(), 0
    for room in (3000, 6000, 8000):
        engine, kept = asked(larger, monkeypatch, room, form)
        for state in ("busy", "warming"):
            worker, left = asked(larger, monkeypatch, room, form, encoder=state)
            found, bad = judged(form, worker, left, engine, kept)
            seen[state, found.verdict, bool(bad), asks_again(found)] += 1
            if shown < 2:
                shown += 1
                print(f"N1 {form} {state} room {room}: {found.verdict} forbids {bad[:6]} | marks {[one[:70] for one in left if one.startswith(('python_', 'recall_gaps'))]}")
    print("N1", form, "SUM", dict(seen))


@pytest.mark.parametrize("form", ["compact", "full", "rest"])
def test_n2(larger, monkeypatch, form):
    """The worker's recall ran out of its time."""
    seen, shown = Counter(), 0
    _warm = asked(larger, monkeypatch, 6000, form)
    engine, kept = asked(larger, monkeypatch, 6000, form)
    for seconds in (1.005, 1.01, 1.02, 1.03, 1.04, 1.05, 1.06, 1.08, 1.1, 1.15, 1.2, 1.3, 1.5):
        try:
            worker, left = asked(larger, monkeypatch, 6000, form, seconds=seconds)
        except Exception as error:  # noqa: BLE001
            seen["no reply " + type(error).__name__] += 1
            continue
        cut = read_door.mark({"kind": read_door.CUT_SEARCH}) in left
        found, bad = judged(form, worker, left, engine, kept)
        seen["marked as cut" if cut else "whole", found.verdict, bool(bad), asks_again(found)] += 1
        if bad and shown < 4:
            shown += 1
            print(f"N2 {form} {seconds} s, marked {cut}: {found.verdict} forbids {bad[:7]} | gaps {[one for one in left if one.startswith('recall_gaps')]}")
    print("N2", form, "SUM", dict(seen))
