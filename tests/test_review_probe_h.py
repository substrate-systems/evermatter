"""Round 3 probe: the real compiler without and with its list of titles. The warm packet stands for a right engine (Z)."""
import json
from collections import Counter

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built, _page
from test_task_context_links import LEAD_BODY, TURN, _linked

from evermatter import find, lexstore, read_door, recall_fit, recall_summary
from evermatter.read_door_shadow import asks_again, compare as judge, forbidding, settled


def mcp(reply):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": reply}}).encode()


def rest(reply):
    return json.dumps({"success": True, "data": reply}).encode()


def asked(vault, cold, monkeypatch, room, form):
    marks = []
    with monkeypatch.context() as patch:
        patch.setattr(find, "borrow_query_resolver", (lambda *_a, **_k: None) if cold else (
            lambda root, visible=None, **_k: find._get_query_resolver(root)))
        tokens = [(var, var.set(value)) for var, value in ((read_door._LEFT, marks), (read_door._AGAIN, b"anew"))]
        try:
            packet = json.loads(json.dumps(_activate(vault, turn=TURN, max_chars=room), default=str))
            if form == "rest":
                return packet, marks
            if form == "full":
                return recall_summary.project(packet, "full"), marks
            found = recall_fit.fit(packet, {}, room)
            if found is None:
                return None, marks
            read_door.note_fit(read_door.fit_basis(packet, {}, room), found.reply, bool(found.cut))
            read_door.left_out(recall_summary.project(packet, "compact"), found.reply)
            return found.reply, marks
        finally:
            for var, token in tokens:
                var.reset(token)


def leads(reply, form):
    whole = reply if form == "rest" else recall_summary.expand(reply)
    block = whole.get("task_context") or {}
    return ([(one.get("title"), [len(link.get("why") or "") for link in one.get("links") or []], one.get("links_omitted")) for one in block.get("candidates") or []],
            block.get("missing"), len((block.get("methods") or {}).get("items") or []), whole.get("limits"))


@pytest.fixture
def corpus(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    targets = [_linked(vault, f"reference-{index}") for index in range(4)]
    for name in ("alignment-visit", "alignment-workshop", "alignment-plan"):
        _page(vault, name, body=LEAD_BODY + "\n" + "\n\n".join(
            f"The crew checks optical part {at} against [[{target.removesuffix('.md')}]] before the noon ferry leaves the stone quay."
            for at, target in enumerate(targets)) + "\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    return vault


@pytest.fixture
def larger(vault, monkeypatch):
    """Eight leads of five links each, as in a vault with some years of notes: the usual size of a recall holds not all of it."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    targets = [_linked(vault, f"reference-{index}") for index in range(5)]
    for number in range(8):
        _page(vault, f"alignment-visit-to-the-harbour-workshop-{number}", body=LEAD_BODY + "\n" + "\n\n".join(
            f"The crew checks optical part {at} against [[{target.removesuffix('.md')}]] before the noon ferry leaves the stone quay."
            for at, target in enumerate(targets)) + "\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    return vault


@pytest.mark.parametrize("form", ["full", "rest"])
def test_z2(larger, monkeypatch, form):
    seen, bad_at = Counter(), []
    for room in range(3000, 8001, 250):
        (worker, left), (engine, kept) = (asked(larger, cold, monkeypatch, room, form) for cold in (True, False))
        body, more = rest if form == "rest" else mcp, {"recall": True, "rest": form == "rest", "lets_go": lambda _name: True}
        kept = [one for one in kept if not one.startswith(("python_", "cut_out"))]
        found = settled(judge(body(worker), body(engine), (left, kept), **more), moved=False, marked=True, again=False)
        bad = forbidding(found.verdict, found.classes)
        seen[found.verdict, bool(bad), asks_again(found)] += 1
        if bad:
            bad_at.append(room)
        if room == 6000:
            print(f"Z2 {form} room 6000 | {found.verdict} {bad[:5]} | worker {leads(worker, form)[:2]} | engine {leads(engine, form)[:2]}")
    print("Z2", form, "SUM", dict(seen), "forbids at", bad_at)


@pytest.mark.parametrize("form", ["compact", "full", "rest"])
def test_z1(corpus, monkeypatch, form):
    seen, shown = Counter(), 0
    for room in range(1200, 8001, 200):
        (worker, left), (engine, kept) = (asked(corpus, cold, monkeypatch, room, form) for cold in (True, False))
        if worker is None or engine is None:
            seen["no reply"] += 1
            continue
        body, more = rest if form == "rest" else mcp, {"recall": True, "rest": form == "rest", "lets_go": lambda _name: True}
        kept = [one for one in kept if not one.startswith(("python_", "cut_out"))]
        found = settled(judge(body(worker), body(engine), (left, kept), **more), moved=False, marked=True, again=False)
        warm = settled(judge(body(engine), body(engine), (kept, kept), **more), moved=False, marked=True, again=True)
        bad = forbidding(found.verdict, found.classes)
        seen[found.verdict, bool(bad), asks_again(found)] += 1
        seen["warm pair", warm.verdict] += 1
        if bad and shown < 5 or room == 8000 or room == 3000:
            shown += 1
            print(f"Z1 {form} room {room} | {found.verdict} {bad[:7]} | worker {leads(worker, form)} | engine {leads(engine, form)}")
            print("Z1    cold marks", [one[:60] for one in left if one.startswith(("python_", "recall_gaps"))], "| only one side:", sorted({one.partition(":")[0] for one in set(left) ^ set(kept)}))
    print("Z1", form, "SUM", dict(seen))


@pytest.mark.parametrize("form", ["compact", "full", "rest"])
def test_z2_cites(larger, monkeypatch, form):
    """The rows that cite a page of the turn slice take the room that the leads leave. The lookup is a stand-in, the fitting is real."""
    from evermatter import page_citations
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "on")
    rows = [{"ref": f"evermatter://record/00000000-0000-4000-8000-0000000000c1/00000000-0000-4000-8000-0000000000d{at}",
             "collection": "Harbour visits", "field": "place", "title": f"Visit {at} of the crew"} for at in range(3)]
    monkeypatch.setattr(page_citations, "for_hits", lambda refs, _caller, unlisted=None: {ref: {"cited_by_count": 3, "cited_by": rows} for ref in refs if ref})
    seen, bad_at, shown = Counter(), [], 0
    for room in range(3000, 8001, 250):
        (worker, left), (engine, kept) = (asked(larger, cold, monkeypatch, room, form) for cold in (True, False))
        if worker is None or engine is None:
            seen["no reply"] += 1
            continue
        body, more = rest if form == "rest" else mcp, {"recall": True, "rest": form == "rest", "lets_go": lambda _name: True}
        kept = [one for one in kept if not one.startswith(("python_", "cut_out"))]
        found = settled(judge(body(worker), body(engine), (left, kept), **more), moved=False, marked=True, again=False)
        bad = forbidding(found.verdict, found.classes)
        seen[found.verdict, bool(bad), asks_again(found)] += 1
        sides = [[("cited_by" in one, one.get("cited_by_count")) for one in ((side if form == "rest" else recall_summary.expand(side)).get("turn_slice") or {}).get("items") or []] for side in (worker, engine)]
        if bad:
            bad_at.append(room)
        if (bad and shown < 3) or room == 6000:
            shown += 1
            print(f"Z2-cites {form} room {room} | {found.verdict} {bad[:6]} | slice cites, worker {sides[0]} engine {sides[1]}")
    print("Z2-cites", form, "SUM", dict(seen), "forbids at", bad_at)


