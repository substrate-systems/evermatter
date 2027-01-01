"""Regression cases for decisions the search and recall judge used to skip."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sqlite3
import threading
import time
from contextlib import closing, contextmanager, nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from test_read_door_shadow import halves, recalled, saves, shadow  # noqa: F401 -- fixtures
from test_recall_reply_fits import _packet as released
from test_vocabulary_registries import _served

from evermatter import (
    command_surface,
    commands,
    context_refs,
    context_views,
    due_state,
    extraction_parts,
    page_ids,
    read_door,
    read_door_control,
    read_door_process,
    read_door_shadow,
    read_engine_client,
    read_engine_recall_day,
    recall_delivery,
    recall_fit,
    recall_summary,
    reply_judge,
    reporting_detail,
    served_context,
    structured_collections,
    vault,
    vocabulary_delta,
    write_intake,
    write_intake_kept,
    write_intake_recall,
)
from evermatter.collection_store import tokens
from evermatter.governance import authorization_transport, egress, principal
from evermatter.read_door_process import Gate
from evermatter.read_door_shadow import asks_again, forbidding, settled
from evermatter.vault_store import read as store_read

A = "Knowledge Base/Notes/agate.md"
B = "Knowledge Base/Notes/basalt.md"
COLLECTION = "Knowledge Base/Records/Ores/_collection.md"
ORIGINAL = "Knowledge Base/Sources/ores.csv"
A_ID = "00000000-0000-4000-8000-0000000000a1"
B_ID = "00000000-0000-4000-8000-0000000000b1"
COLLECTION_ID = "00000000-0000-4000-8000-0000000000c1"
ROW_KEY = "00000000-0000-4000-8000-0000000000d1"
A_REF = f"evermatter://memory/{A_ID}"
B_REF = f"evermatter://memory/{B_ID}"
CUT = read_door.mark({"kind": read_door.CUT_SEARCH})


def body(reply):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": reply}}).encode()


def compare(worker, engine, left=(), right=(), **how):
    return read_door_shadow.compare(body(worker), body(engine), (list(left), list(right)), **how)


@pytest.fixture
def store_view(monkeypatch, tmp_path):
    card = ORIGINAL + ".md"
    (tmp_path / ORIGINAL).parent.mkdir(parents=True)
    (tmp_path / ORIGINAL).write_text("ore\nagate\n", encoding="utf-8")
    with sqlite3.connect(":memory:") as connection:
        connection.executescript("""
            CREATE TABLE store_pages (path TEXT PRIMARY KEY, revision INTEGER, sha256 TEXT);
            CREATE TABLE store_manifest (path TEXT PRIMARY KEY, sha256 TEXT);
            CREATE TABLE identities (path TEXT PRIMARY KEY, status TEXT, exomem_id TEXT);
            CREATE TABLE collections (manifest_path TEXT PRIMARY KEY, collection_id TEXT, generation INTEGER);
            CREATE TABLE items (collection_id TEXT, item_key TEXT, row_version INTEGER, payload_hash TEXT);
            CREATE TABLE store_meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE wikilink_keys (path TEXT PRIMARY KEY, path_key TEXT, stem_key TEXT, title_key TEXT);
            CREATE TABLE prior_paths (prior_path TEXT, path TEXT, prior_stem TEXT);
            CREATE TABLE store_derivation_queue (path TEXT PRIMARY KEY, operation TEXT);
            INSERT INTO store_meta VALUES ('commit_seq', '7');
        """)
        connection.executemany("INSERT INTO store_pages VALUES (?, ?, ?)", [(A, 4, "a" * 64), (B, 6, "b" * 64), (card, 5, "c" * 64)])
        connection.executemany("INSERT INTO store_manifest VALUES (?, ?)", [(A, "a" * 64), (B, "b" * 64)])
        connection.executemany("INSERT INTO identities VALUES (?, 'valid', ?)", [(A, A_ID), (B, B_ID)])
        connection.executemany("INSERT INTO wikilink_keys VALUES (?, ?, ?, ?)", [
            (path, *vault.wikilink_keys(path, title)) for path, title in ((A, "Agate"), (B, "Basalt"))])
        connection.execute("INSERT INTO collections VALUES (?, ?, ?)", (COLLECTION, COLLECTION_ID, 2))
        connection.execute("INSERT INTO items VALUES (?, ?, ?, ?)", (COLLECTION_ID, ROW_KEY, 3, "d" * 64))

        @contextmanager
        def snapshot(_root):
            def page_meta(path):
                return SimpleNamespace(revision=5) if path == card else None

            yield SimpleNamespace(connection=connection, revision=31, page_meta=page_meta)

        monkeypatch.setattr(store_read, "snapshot", snapshot)
        yield tmp_path


def record(path=A, unit=A_REF, revision=4, **more):
    return {"path": path, "unit": unit, "revision": revision, **more}


def release(root, reply, records, logged=None, **how):
    from evermatter import read_door_release

    answer = read_engine_client.EngineReply("served", None, reply, records=records, revision=7)
    return read_door_release.read(root, answer).check(root, reply, logged, **how)


@pytest.mark.parametrize(("reply", "records", "log", "fault"), [
    ({"task_context": {"candidates": [{"ref": A_REF}]}}, [], None, "$.reply.task_context.candidates[].ref:unrecorded"),
    ({"hits": [{"path": B}]}, [record()], [A], "$.reply.hits[]:unrecorded"),
    ({"hits": [{"path": A}]}, [record(revision=3)], [A], "$.records[].revision:value"),
    ({"hits": [{"id": "aaaaaaa.aaaa"}]}, [record()], [A], "$.reply.hits[]:unrecorded"),
    ({"task_context": {"candidates": [{"ref": A_REF + "#unit-abc"}]}}, [record()], None,
     "$.reply.task_context.candidates[].ref:unrecorded"),
    ({"hits": [{"path": A, "graph": {"seed": B}}]}, [record()], [A], "$.reply.hits[].graph.*:unrecorded"),
    ({"cited_by": {"state": "ready", "items": [{"path": B}]}}, [record()], None,
     "$.reply.cited_by.items[].path:unrecorded"),
    ({"hits": [{"path": ORIGINAL}]}, [record(ORIGINAL, ORIGINAL, 5)], [ORIGINAL], "$.reply.hits[]:release_level"),
], ids=["unrecorded-even-if-equal", "hit-log-binding", "revision", "short-id", "unit", "graph-seed",
        "warming-block", "dataset-level"])
def test_release_requires_evidence_for_each_displayed_page(store_view, reply, records, log, fault):
    assert fault in release(store_view, reply, records, log)


def told_of(root, reply, records):
    """The pages without a record that a reply only tells of, when nothing else is wrong with it."""
    from evermatter import read_door_release

    answer = read_engine_client.EngineReply("served", None, reply, records=records, revision=7)
    proof = read_door_release.read(root, answer)
    assert proof.check(root, reply) == ()
    return proof.beside


@pytest.mark.parametrize(("text", "beside"), [
    ("Compare [[Basalt]] as well.", {B}), (f"Compare [[{B_REF}|the dark one]].", {B}), ("See [[Basalt#top]].", {B}),
    (f"Compare [the index]({B}).", {B}), (f"Compare [the index](/{B}#top).", {B}),
    (f"Compare {B_REF}, or {B_REF}#unit-abc.", {B}), (f"Compare {context_refs.vault_ref(B)}.", {B}),
    (f"One row, {structured_collections.record_ref(COLLECTION_ID, A_ID)}: agate.", {COLLECTION}),
    ("Compare [[Granite]], [the list](LIST.md) and evermatter://memory/00000000-0000-4000-8000-0000000000ff.", set()),
    (f"The map says {context_views.TOPIC_REF_PREFIX}quarry.", set()),
], ids=["a link", "a link by id", "a heading", "a Markdown link", "from the root", "a reference", "a path", "a row",
        "no page", "a view"])
def test_a_page_that_a_text_only_tells_of_waits_for_the_doors_decision(store_view, text, beside):
    """Catches a right reply that counts as a leak because its text names a page, and such a page that nobody decides
    on. The engine keeps a record only of what it shows."""
    for place in ({"hits": [{"path": A, "excerpt": text}]}, {"vocabulary_delta": {"entries": [{"description": text}]}},
                  {"records": {"entries": [{"rows": [{"values": {"note": text}}]}]}}):
        assert told_of(store_view, place, [record()]) == beside, place
    recorded = [record(), record(B, B_REF, 6), record(COLLECTION, COLLECTION_ID, 2)]
    assert told_of(store_view, {"stance": {"items": [{"text": text}]}}, recorded) == set()


@pytest.mark.parametrize(("value", "beside"), [
    (B, {B}), (B.removesuffix(".md"), {B}), ("basalt.md", {B}), ("evermatter://vault/" + B, {B}),
    ("Rewrite README.md", set()), ("docs/plan.md", set()), ("[[Other]]", set()), ("Knowledge Base/Notes/other", set()),
])
def test_a_cell_of_a_row_shows_no_page(store_view, value, beside):
    """Catches a right recall that counts as a leak because a cell of a row looks like the path of a page, and a page of
    another person that such a cell names."""
    for reply in ({"records": {"entries": [{"rows": [{"values": {"step": value}}], "units": [value]}]}},
                  {"subject_records": {"entries": [{"newest": [{"values": {"step": value}}]}]}}):
        assert told_of(store_view, reply, [record()]) == beside, reply


def test_a_text_that_names_a_page_still_to_come_gets_no_decision(store_view):
    unknown = "evermatter://memory/00000000-0000-4000-8000-0000000000ff"
    with store_read.snapshot(store_view) as view:
        view.connection.execute("INSERT INTO store_derivation_queue VALUES (?, 'derive')", (B,))
    assert told_of(store_view, {"hits": [{"path": A, "excerpt": f"See {B_REF}."}]}, [record()]) == {B}
    with pytest.raises(egress.WorkingSetResolutionUnavailable):
        told_of(store_view, {"hits": [{"path": A, "excerpt": f"See {unknown}."}]}, [record()])


def test_many_links_cost_no_more_statements_than_one(store_view):
    """Catches a search that takes a statement for each name in its excerpts, and so runs out of time on a page of links."""
    def statements(many):
        text = " ".join(f"[[Stone {n}]] [this](stone-{n}.md) evermatter://memory/00000000-0000-4000-8000-{n:012}" for n in range(many))
        seen = []
        with store_read.snapshot(store_view) as view:
            view.connection.set_trace_callback(seen.append)
            try:
                assert told_of(store_view, {"hits": [{"path": A, "excerpt": f"[[Basalt]] {text}"}]}, [record()]) == {B}
            finally:
                view.connection.set_trace_callback(None)
        return len(seen)

    assert statements(1) == statements(80)


def test_release_accepts_current_records_for_primary_and_collateral_pages(store_view):
    short = page_ids.page_id(A_ID, A, "a" * 64)
    reply = {"hits": [{"id": short, "ref": A_REF, "excerpt": "Compare [[Basalt]] as well.", "graph": {"seed": B}}]}
    assert release(store_view, reply, [record(), record(B, B_REF, 6)], [A]) == ()
    card = ORIGINAL + ".md"
    assert release(store_view, {"hits": [{"path": ORIGINAL}]},
                   [record(ORIGINAL, ORIGINAL, 5, whole=True), record(card, card, 5)], [ORIGINAL]) == ()
    unit = A_REF + "#unit-abc"
    assert release(store_view, {"stance": {"items": [{"ref": unit}]}}, [record(unit=unit)]) == ()


@pytest.mark.parametrize(("target", "beside"), [
    ("GUIDE.md", set()), ("../docs/GUIDE.md#start", set()), ("../../../outside.md", set()),
    ("basalt.md", {B}), ("../Notes/basalt.md#top", {B}), ("agate.md", set())])
def test_a_markdown_link_that_leads_nowhere_shows_no_page(store_view, target, beside):
    from evermatter import read_door_release

    reply = {"hits": [{"path": A, "excerpt": f"Compare [the guide]({target})."}]}
    answer = read_engine_client.EngineReply("served", None, reply, records=[record()], revision=7)
    proof = read_door_release.read(store_view, answer)
    # The door decides on a page that the link can lead to from the folder of a recorded page.
    assert proof.check(store_view, reply, [A], search=True) == () and proof.beside == beside
    # The same text as the name of a page is no link.
    assert release(store_view, {"hits": [{"path": A, "graph": {"seed": "GUIDE.md"}}]}, [record()], [A])


def test_release_binds_a_row_id_to_the_current_row_in_its_collection(store_view):
    row_ref = structured_collections.record_ref(COLLECTION_ID, ROW_KEY)
    collection = record(COLLECTION, COLLECTION_ID, 2)

    def recall(short):
        return {"records": {"entries": [{"rows": [{"ref": row_ref, "id": short, "values": {"ref": "Ore / mass"}}]}]}}

    actual = page_ids.part_id(ROW_KEY, tokens.item_version(COLLECTION_ID, ROW_KEY, 3, "d" * 64))
    stale = page_ids.part_id(ROW_KEY, tokens.item_version(COLLECTION_ID, ROW_KEY, 2, "d" * 64))
    assert release(store_view, recall(actual), [collection]) == ()
    assert "$.reply:identity" in release(store_view, recall(stale), [collection])


def test_a_row_shown_by_its_short_id_alone_needs_its_own_record(store_view):
    """Catches a plan or a row that no reply can show, because it stands there without a reference, and one that leaves
    with the record of its collection alone."""
    short = page_ids.part_id(ROW_KEY, tokens.item_version(COLLECTION_ID, ROW_KEY, 3, "d" * 64))
    collection, row = record(COLLECTION, COLLECTION_ID, 2), record(COLLECTION, ROW_KEY, 3)
    for reply in ({"agenda": {"today": [{"title": "Weigh the ore", "id": short}]}},
                  {"records": {"entries": [{"rows": [{"id": short, "values": {"mass": 3}}]}]}}):
        assert release(store_view, reply, [collection, row]) == ()
        assert any(fault.endswith("[].id:unrecorded") for fault in release(store_view, reply, [collection]))
        assert "$.records[].revision:value" in release(store_view, reply, [collection, {**row, "revision": 2}])


def test_a_reference_in_a_sentence_is_read_without_its_punctuation(store_view):
    collection = record(COLLECTION, COLLECTION_ID, 2)
    known, other = (structured_collections.record_ref(COLLECTION_ID, key) for key in (ROW_KEY, A_ID))
    for of_one in (known, other):
        assert release(store_view, {"records": {"entries": [{"summary": f"One row, {of_one}: agate."}]}}, [collection]) == ()
    assert release(store_view, {"records": {"entries": [{"rows": [{"ref": other}]}]}}, [collection])


def test_only_the_wording_of_the_map_needs_no_record_and_each_line_does(store_view):
    """Catches a map that never leaves because it says how a domain map is written, and a line without its page."""
    prefix = context_views.TOPIC_REF_PREFIX
    overflow = f"Not shown: 2. Domain maps: {prefix}<domain key> for one domain, {context_views.UNFILED_REF} for the rest."
    line = {"kind": "note", "title": "Basalt", "description": "A dark stone.", "ref": B, "path": B}
    assert release(store_view, {"map": {"items": [], "overflow": overflow}}, [record()]) == ()
    whole = {"map": {"items": [line], "overflow": overflow}}
    assert release(store_view, whole, [record(), record(B, B_REF, 6)]) == ()
    assert any(fault.startswith("$.reply.map") for fault in release(store_view, whole, [record()]))
    bare = {"items": [{**line, "ref": prefix, "path": ""}]}
    assert any(fault.startswith("$.reply.map") for fault in release(store_view, {"map": bare}, [record()]))


def test_a_project_is_no_page_only_as_the_anchor_of_a_due_item(store_view):
    due = {"relevant_due_refs": [{"category": "review", "anchor": "project:quarry"}]}
    assert release(store_view, due, [record()]) == ()
    assert release(store_view, {"task_context": {"candidates": [{"anchor": "project:quarry"}]}}, [record()])
    due["relevant_due_refs"][0]["anchor"] = B
    assert release(store_view, due, [record()])
    more = {"relevant_due_more": {"items": [{"category": "review", "anchor": "project:quarry", "count": 2}]}}
    assert release(store_view, more, [record()]) == ()
    more["relevant_due_more"]["items"][0]["anchor"] = B
    assert release(store_view, more, [record()])


def test_a_link_to_a_place_in_a_page_names_the_page(store_view):
    """Catches a hit that is kept back for a heading in its writer's link, and a link whose page nobody decides on."""
    reply = {"hits": [{"path": A, "excerpt": "See [[Basalt#top]], [[Basalt#^b1]] and [[No such stone#top]]."}]}
    assert told_of(store_view, reply, [record(), record(B, B_REF, 6)]) == set()
    assert told_of(store_view, reply, [record()]) == {B}


def test_a_further_part_of_an_extraction_leaves_only_beside_its_page(store_view):
    part = extraction_parts.part_path(store_view / A, 2)
    path = part.relative_to(store_view).as_posix()
    reply = {"hits": [{"path": A, "matched_part": 2, "passage": {"text": "The vein ends.", "part": 2}}]}
    of_part = record(path, path, 0)
    assert "$.records[].path:unrecorded" in release(store_view, reply, [record(), of_part], [A]), "no such file"
    part.parent.mkdir(parents=True)
    part.write_text("The vein ends.\n", encoding="utf-8")
    assert release(store_view, reply, [record(), of_part], [A]) == ()
    assert "$.records[].revision:value" in release(store_view, reply, [record(), {**of_part, "revision": 1}], [A])
    assert "$.records[].path:unrecorded" in release(store_view, {"hits": []}, [of_part], [])
    beside = part.with_name("notes.md")
    beside.write_text("No part.\n", encoding="utf-8")
    path = beside.relative_to(store_view).as_posix()
    assert "$.records[].path:unrecorded" in release(store_view, reply, [record(), record(path, path, 0)], [A])


def test_an_undecided_link_does_not_hide_a_missing_release_record(store_view):
    with store_read.snapshot(store_view) as view:
        view.connection.execute("INSERT INTO store_derivation_queue VALUES (?, 'derive')", (B,))
    reply = {"hits": [{"path": B, "excerpt": "Compare [[another quarry]]."}]}
    assert "$.reply.hits[].path:unrecorded" in release(store_view, reply, [record()], [B])
    reply["hits"][0]["path"] = A
    assert "$.intents.query_log.hits:unrecorded" in release(store_view, reply, [record()], search=True)
    with pytest.raises(egress.WorkingSetResolutionUnavailable):
        release(store_view, reply, [record()], [A], search=True)


def test_a_save_request_is_exempt_only_in_the_notice_and_its_redeem_action(store_view):
    ref = write_intake.ref_for("1")
    save = {"ref": ref, "redeem": write_intake_kept.redeem_call(ref)}
    reply = {"unsettled_writes": {"saves": [save]}}
    assert release(store_view, reply, []) == ()
    assert reply_judge.only_named(reply, {}) == []
    reply["task_context"] = {"candidates": [{"ref": ref}]}
    assert "$.reply.task_context.candidates[].ref:unrecorded" in release(store_view, reply, [])


def test_cut_search_cannot_confuse_a_substring_with_a_released_path():
    shown = {"hits": [], "notice": commands._SEARCH_NOTICE_WARMING, "label": "ab.md"}
    verdict = compare(shown, {"hits": [{"path": "b.md"}], "label": "ab.md"}, [CUT], release_paths=frozenset({"b.md"}))
    assert verdict.verdict == "worker_cut"
    withheld = read_door.mark({"kind": read_door.WITHHELD, "path": "b.md"})
    verdict = compare(shown, {"hits": [{"path": "b.md"}], "label": "ab.md"}, [CUT, withheld])
    assert verdict.verdict == "differs" and "governance" in verdict.classes
    assert reply_judge.only_named({"items": [{"ref": "b.md"}]}, {"path": "ab.md"}) == ["b.md"]


def test_a_failed_worker_does_not_erase_the_doors_independent_release_finding():
    attempt = read_door.Attempt(shadow=True)
    attempt.release_faults = ("$.reply.hits[].path:unrecorded",)
    result, _ = Gate._compare(attempt, [], None, "copy", 10)
    assert result.verdict == "only_the_door_kept_back"
    assert read_door_shadow.settled(result, moved=True, marked=False, again=False, at_once=False).verdict == result.verdict


def test_a_filtered_line_is_checked_at_every_new_location():
    token = read_door._LEFT.set([])
    try:
        read_door.left_filtered({"body": "Private tide data."}, {"body": ""})
        removed = read_door._LEFT.get()
    finally:
        read_door._LEFT.reset(token)
    cut = {"limits": [recall_summary._LIMIT_OUT_OF_TIME], "body": ""}
    found = compare(cut, {"body": "", "text": "Quoted: Private tide data."}, [CUT, *removed], recall=True)
    assert "governance" in found.classes
    assert compare(cut, {"body": "", "text": "Another tide."}, [CUT, *removed], recall=True).verdict == "worker_cut"


def test_a_word_of_any_page_that_a_filter_removed_is_no_leak_elsewhere():
    """Catches a right search that counts as a leak, because the worker's filter took out a hit of a type that the
    engine's further hits have too."""
    def removed(line):
        token = read_door._LEFT.set([])
        try:
            read_door.left_filtered({"hits": [{"path": A, "cited_by": [{"type": line}]}]}, {"hits": [{"path": A, "cited_by": []}]})
            return read_door._LEFT.get()
        finally:
            read_door._LEFT.reset(token)

    old = {"hits": [{"path": A, "type": "insight"}], "notice": commands._SEARCH_NOTICE_WARMING}
    pages = frozenset({A, B})
    for line, verdict in (("note", "worker_cut"), ("2030-01-02", "worker_cut"), ("Basalt", "differs"), (B, "differs")):
        new = {"hits": [{"path": A, "type": "insight"}, {"path": "Knowledge Base/Notes/chalk.md", "type": line}]}
        found = compare(old, new, [CUT, *removed(line)], release_paths=pages)
        assert (found.verdict, reply_judge.GOVERNANCE in forbidding(found.verdict, found.classes)) == (verdict, verdict == "differs"), line


@pytest.mark.parametrize("extra", [{"vocabulary_delta": {"entries": [{"label": "Agate"}]}},
                                   {"episode_due": {"rule": "Keep a recap."}}, {"upkeep": {"items": [{"title": "Sort ore."}]}}])
def test_once_only_content_is_compared_in_full(extra):
    assert compare({}, extra, recall=True).verdict == "differs"
    assert compare(extra, extra, recall=True) == read_door_shadow.Compared("same")


def test_vocabulary_proposal_replays_against_the_state_before_delivery(monkeypatch, tmp_path):
    proposed = {"entries": [{"registry": "test-registry", "key": "agate", "label": "Agate"}]}
    prior, additions = ["old@"], [("new-save", "test-registry", SimpleNamespace())]
    monkeypatch.setattr(due_state, "conversation_session", lambda session: session)
    monkeypatch.setattr(due_state, "acknowledged", lambda *_args, **_kwargs: prior[0])
    monkeypatch.setattr(vocabulary_delta, "_owner_pass_key", lambda _root: ("bound",))
    monkeypatch.setattr(vocabulary_delta, "_owner_pass", lambda *_: SimpleNamespace(digest="new", admitted=[]))
    monkeypatch.setattr(vocabulary_delta, "_plane", lambda _root: (None, frozenset()))
    monkeypatch.setattr(vocabulary_delta, "_additions", lambda *_args, **_kwargs: additions)
    monkeypatch.setattr(vocabulary_delta, "_wire", lambda _name, _entry: proposed["entries"][0])
    claims = []

    def claim(_scope, value, **_kwargs):
        claims.append(value)
        prior[0] = value
        return True

    monkeypatch.setattr(due_state, "claim", claim)
    token = read_door._LEFT.set([])
    try:
        original = vocabulary_delta.pending(tmp_path, session="test-session")
        assert vocabulary_delta.deliver(original, tmp_path, session="test-session") == proposed
        captured = tuple(read_door._LEFT.get())
        assert read_door.vocabulary_basis(captured) == ("old@", True)
    finally:
        read_door._LEFT.reset(token)
    assert vocabulary_delta.pending(tmp_path, session="test-session") is None

    attempt = read_door.Attempt(shadow=True, vocabulary=read_door.vocabulary_basis(captured))
    attempt_token = read_door.ATTEMPT.set(attempt)
    replay_token = read_door.VOCABULARY_REPLAY.set(attempt.vocabulary)
    try:
        replay = vocabulary_delta.pending(tmp_path, session="test-session")
        assert replay == original
        assert vocabulary_delta.deliver(replay, tmp_path, session="test-session") == proposed
        framed = read_engine_recall_day._vocabulary_delta(tmp_path, {"session": "test-session", "turn": "Find agate."})
        assert framed["told"] == "old@" and len(framed["added"]) == 1
    finally:
        read_door.VOCABULARY_REPLAY.reset(replay_token)
        read_door.ATTEMPT.reset(attempt_token)
    assert claims == ["new@new-save"]

    expected = read_door.mark({"kind": "vocabulary_proposal", "block": proposed})
    changed = read_door.mark({"kind": "vocabulary_proposal", "block": {"entries": []}})
    assert compare({}, {}, [expected], [expected], recall=True).verdict == "same"
    assert compare({}, {}, [expected], [changed], recall=True).verdict == "differs"


def found(*hits):
    return {"user_summary": f"Found {len(hits)} matches.", "hits": list(hits)}


@pytest.mark.parametrize("state", ["warming", "unavailable"])
def test_a_whole_search_waits_for_a_count_of_citations_that_only_the_engine_had(state):
    a, b = {"id": "aaaaaaa.aaaa", "ref": A_REF, "title": "Agate"}, {"id": "bbbbbbb.bbbb", "ref": B_REF, "title": "Basalt"}
    worker = found({**a, "cited_by_state": state}, {**b, "cited_by_count": 0})
    counted = {**a, "cited_by_count": 1, "cited_by": [{"label": "Quarry"}]}
    whole = {**b, "cited_by_count": 0}
    verdict = compare(worker, found(counted, whole))
    assert (verdict.verdict, verdict.classes) == ("worker_warming", ("$.reply.hits[].cited_by",))
    # The count excuses itself alone, and only where the worker said that it had none.
    for engine in (found({**counted, "title": "Another stone"}, whole), found(whole, counted), found(counted),
                   found(counted, {**b, "cited_by_count": 4}), found(a, whole),
                   found({**counted, "cited_by_state": state}, whole)):
        assert compare(worker, engine).verdict == "differs"
    assert compare(found(counted, whole), worker).verdict == "differs"


def test_a_whole_search_waits_for_names_that_the_worker_could_not_look_up():
    cold = read_door.mark({"kind": read_door.COLD_REFERENTS})
    a = {"id": "aaaaaaa.aaaa", "ref": A_REF, "title": "Agate"}
    named = {**found(a), "referents": {"resolved": [{"ref": B_REF, "title": "Basalt"}]}}
    verdict = compare(found(a), named, [cold])
    assert (verdict.verdict, verdict.classes) == ("worker_warming", ("$.reply.referents",))
    assert compare(found(a), found(a), [cold]).verdict == "same"
    # A worker that looked and found nobody explains nothing, and the mark speaks of the names alone.
    assert compare(found(a), named).verdict == "differs"
    assert compare(found(a), {**named, "hits": [{**a, "title": "Another stone"}]}, [cold]).verdict == "differs"
    assert compare(named, found(a), [cold]).verdict == "differs"
    # A page that the worker's release kept back stays a difference in what a caller may see.
    withheld = read_door.mark({"kind": read_door.WITHHELD, "path": B})
    leak = compare(found(a), {**named, "referents": {"resolved": [{"path": B}]}}, [cold, withheld], release_paths=frozenset({B}))
    assert leak.verdict == "differs" and "governance" in leak.classes


def test_a_difference_tells_another_version_of_a_page_from_another_page():
    a = {"id": "aaaaaaa.aaaa", "ref": A_REF, "title": "Agate"}
    newer = compare(found(a), found({**a, "id": "aaaaaaa.bbbb"}))
    assert newer.verdict == "differs" and "$.reply.hits[].id:version" in newer.classes
    other = compare(found(a), found({**a, "id": "bbbbbbb.aaaa", "ref": B_REF}))
    assert other.verdict == "differs" and "$.reply.hits[].id:value" in other.classes
    assert read_door_shadow.forbidding(newer.verdict, newer.classes) and reply_judge.blocks("$.reply.hits[].id:version")


@pytest.mark.parametrize(("score", "tied"), [(0.8123, True), (0.8124, True), (0.8101, False)])
def test_a_changed_order_tells_a_tie_from_two_pages_whose_scores_lie_apart(score, tied):
    def log(*rows):
        return read_door.log_marks({"kind": "query_log", "n_results": len(rows), "top_k": [
            {"path": path, "type": "insight", "signals": {"vector_rank": at, "vector_score": value}}
            for at, (path, value) in enumerate(rows, 1)]})

    ours, theirs = log((A, 0.8123), (B, score)), log((B, score), (A, 0.8123))
    verdict = compare(found(), found(), ours, theirs)
    assert verdict.verdict == "differs" and "$.intents.query_log.hits:order" in verdict.classes
    assert ("$.intents.query_log.hits[].signals.vector_score:value" in verdict.classes) is not tied


def test_a_search_for_units_is_compared_though_its_log_names_no_page():
    """Catches a mark that cannot be made of such a row: the search then loses its log, and nothing compares it."""
    def log(score):
        return read_door.log_marks({"kind": "query_log", "n_results": 1, "top_k": [
            {"path": None, "type": None, "signals": {"vector_rank": 1, "vector_score": score}}]})

    assert compare(found(), found(), log(0.8123), log(0.8123)).verdict == "same"
    apart = compare(found(), found(), log(0.8123), log(0.7))
    assert apart.verdict == "differs" and "$.intents.query_log.hits[].signals.vector_score:value" in apart.classes


def test_a_declared_fit_cannot_hide_a_changed_nested_row_or_warning():
    cut = [read_door.mark({"kind": read_door.FIT_CUT})]
    old = {"records": {"entries": [{"id": "agate", "values": {"mass": 4}}]},
           "limits": ["The assay is provisional."], "omitted": ["records"]}
    new = {"records": {"entries": [{"id": "agate", "values": {"mass": 7}}]},
           "limits": [], "omitted": ["records"]}
    assert compare(old, new, cut, cut, recall=True).verdict == "differs"


def test_the_same_released_packet_can_prove_two_different_fits():
    packet = {"user_summary": "One lead.", "task_context": {"candidates": [{"ref": A_REF, "title": "Agate"}]},
              "owner_page": {"ref": B_REF, "description": "Ore notes. " * 80}}
    full = recall_fit.fit(packet, {}, 1500)
    smaller = recall_fit.fit(packet, {}, 650)
    assert full is not None and smaller is not None and full.reply != smaller.reply
    token = read_door._LEFT.set([])
    try:
        basis = read_door.fit_basis(packet, {}, 1500)
        read_door.note_fit(basis, smaller.reply, True)
        left = list(read_door._LEFT.get())
        read_door._LEFT.get().clear()
        read_door.note_fit(basis, full.reply, False)
        right = list(read_door._LEFT.get())
    finally:
        read_door._LEFT.reset(token)
    left += [read_door.mark({"kind": read_door.CUT_OUT, "name": B_REF})]
    assert compare(smaller.reply, full.reply, left, right, recall=True).verdict == "told_apart"
    assert compare(smaller.reply, {**full.reply, "limits": ["Wrong warning."]}, left, right, recall=True).verdict == "differs"


def test_a_reply_that_only_the_short_words_made_fit_is_told_apart_from_the_whole_one(monkeypatch):
    """Catches a right engine that counts as wrong because its save notices left another room: the short words name nothing
    as omitted, so without a mark of their own the two replies looked like two answers."""
    lines = [{"ref": f"{A_REF}#wish-{number}", "text": f"Wish {number}: no exclamation marks in letters."} for number in range(4)]
    packet = {"user_summary": "One lead.", "stance": {"items": lines},
              "task_context": {"candidates": [{"ref": B_REF, "title": "Agate"}]}}
    size = recall_fit.text_chars(recall_summary.project(packet))
    (whole, left), (short, right) = fitted(monkeypatch, packet, size), fitted(monkeypatch, packet, size - 1)

    assert whole != short and "omitted" not in short
    assert compare(short, whole, right, left, recall=True).verdict == "told_apart"
    assert compare(whole, short, left, right, recall=True).verdict == "told_apart"
    assert compare(short, {**whole, "user_summary": "Two leads."}, right, left, recall=True).verdict == "differs"


NOON = 1_900_000_020  # The start of a minute.
REACHED = dict.fromkeys(("agenda", "task_context", "positions"))  # Little else than the rows is left to cut.
NEW_WORDS = {"new": 1, "entries": [{"registry": "relations", "key": "vault.moors", "label": "Moors"}]}


def fitted(monkeypatch, packet, room, second=0):
    """The reply that a worker fits in this second after an invented noon to the ``room`` that its save notices leave,
    and its marks."""
    marks = []
    left, began = read_door._LEFT.set(marks), read_door._BEGAN.set(NOON + second)
    try:
        with monkeypatch.context() as clock:
            clock.setattr(read_door.time, "time", lambda: NOON + second + 0.9)
            found = recall_fit.fit(packet, {}, room)
            read_door.note_fit(read_door.fit_basis(packet, {}, 6000), found.reply, found.shortened)
            read_door.left_out(packet, found.reply)
    finally:
        read_door._BEGAN.reset(began)
        read_door._LEFT.reset(left)
    return found.reply, marks


def rows_read(second, mass=4):
    """The records block of a recall that read an invented collection in this second after noon."""
    stamp = datetime.fromtimestamp(NOON + second, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"entries": [{
        "collection": {"ref": f"evermatter://memory/{COLLECTION_ID}", "title": "Ores"}, "state": "ready", "total": 1,
        "summary": f"One ore, read at {stamp[11:16]} UTC", "read_at": stamp, "truncated": False,
        "rows": [{"key": "agate", "values": {"mass": mass}}]}]}


def test_the_clock_and_the_id_of_each_reader_leave_a_cut_recall_equal(monkeypatch):
    """Catches a right recall that never counts, or counts as wrong, because the two readers read in different seconds
    and each minted an id."""
    def read(second, room=2600, *, stamp=None, mass=4, name="a"):
        packet = released(**REACHED, records=rows_read(second if stamp is None else stamp, mass), served_context_id=name * 32)
        reply, marks = fitted(monkeypatch, packet, room, second)
        assert "records" in reply and read_door.mark({"kind": read_door.FIT_CUT}) in marks, reply.get("omitted")
        return reply, marks

    def judged(one, other):
        windows = (NOON + 59, NOON + 59.9), (NOON + 60, NOON + 60.9)
        return compare(one[0], other[0], one[1], other[1], recall=True, observed=windows)

    ours = read(59)
    assert judged(ours, read(60, name="b")) == read_door_shadow.Compared("same")
    # The room that the save notices of one reader take explains what is left out, and nothing else.
    longer = read(59, 3400)
    told = judged(longer, read(60, name="b"))
    assert [told.verdict, *told.classes] == ["told_apart", "$.reply:fit"]
    # The connector adds its line after the fit. That line has to be equal by itself.
    def sent(one, line=reporting_detail.CHOICES["plain"]):
        return reporting_detail.with_guidance(one[0], line), one[1]

    assert judged(sent(longer), sent(read(60, name="b"))) == told
    for wrong in (sent(read(60, name="b"), reporting_detail.CHOICES["technical"]), read(60, name="b")):
        found = judged(sent(longer), wrong)
        assert read_door_shadow.forbidding(found.verdict, found.classes)
    for wrong in ({"mass": 7}, {"stamp": 20}):
        for room, one in ((2600, ours), (3400, longer)):
            for found in (judged(one, read(60, name="b", **wrong)), judged(sent(one), sent(read(60, name="b", **wrong)))):
                assert read_door_shadow.forbidding(found.verdict, found.classes), (wrong, room)


@pytest.mark.parametrize(("again", "counts"), [
    ({}, {"same": 1}), ({"agenda": {"day": "2030-01-05"}}, {"differs": 1})], ids=["right", "wrong"])
def test_a_second_read_judges_a_recall_that_a_notice_left_another_room(recalled, monkeypatch, again, counts):  # noqa: F811
    """Catches a right engine that counts as wrong at once, because the connector's own line hides the witness of its fit,
    and a wrong one that the room excuses for good."""
    def read(room, **more):
        reply, marks = fitted(monkeypatch, released(**more), room)
        return body(reporting_detail.with_guidance(reply, reporting_detail.CHOICES["plain"])), marks

    (first, left), (engine, kept), (second, left_again) = read(5000), read(3000), read(3000, **again)
    marks, proof = [left, left_again], tuple(getattr(read_door, name) for name in ("FIT_BASIS", "FIT_RESULT", "FIT_CUT"))
    monkeypatch.setattr(read_door_process.DOOR.link, "marks", lambda _copy: marks.pop(0))

    def answer(attempt):
        attempt.command, attempt.lets_go = read_door.RECALL, lambda _name: True
        attempt.fit_marks = [mark for mark in kept if mark.startswith(proof)]
        return engine

    recalled.answer, recalled.again = answer, (200, second)
    asyncio.run(recalled.read(first, tool="recall_context"))
    found = recalled.counted("activate_context")
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    assert len(recalled.repeats) == 1, "the first pair only waited"


def sent(vault, monkeypatch, saved, room, *, engine=False, how=(), **packet):
    """One recall as a signed-in caller gets it, and its marks: the real fit with the notice of failed saves, the caller's
    block of saves from the transport's last login check, and the connector's own line."""
    packet, marks, delivery = released(**packet), [], write_intake.ReceiptDelivery(unsettled=(vault, ()))
    owner = principal.local_owner_principal(surface="mcp")
    with monkeypatch.context() as patch:
        patch.setattr(write_intake_recall.RecallNotices, "send", lambda self, _reply, _form: self)
        notices = dataclasses.replace(saves(*saved[0], **saved[1], **dict(how)), checked=True)
    with monkeypatch.context() as patch:
        patch.setattr(write_intake_recall, "read", lambda _root, reply, notice: (notices, reply))
        patch.setattr(write_intake.ReceiptDelivery, "check_release", lambda *_args, **_how: True)
        left, sending = read_door._LEFT.set(marks), write_intake._RECEIPT_DELIVERY.set(delivery)
        try:
            with principal.request_scope(owner):
                reply = command_surface.fitted_recall(
                    packet, recall_summary.project(packet, "compact"), [], {"max_chars": room}, vault,
                    recall_delivery.Queue())
                assert "unsettled_writes" not in reply, "control: the transport adds the block"
                reply = authorization_transport.release_receipt(
                    delivery, owner, reply, check_boundary=lambda: None, rewrite=lambda change: change(reply))
        finally:
            write_intake._RECEIPT_DELIVERY.reset(sending)
            read_door._LEFT.reset(left)
    reply = reporting_detail.with_guidance(reply, reporting_detail.CHOICES["plain"])
    return reply, [mark for mark in marks if mark.startswith("recall_fit")] if engine else marks


TITLES = "Tide tables for the north quay", "Fog log of the eastern pier"


@pytest.mark.parametrize("saved", [
    (TITLES, {}), (TITLES, {"kind": write_intake_kept.KEPT}), ((), {"queued": 2}),
], ids=["failed", "kept", "queued"])
def test_a_signed_in_callers_open_saves_leave_the_rest_of_a_cut_recall_to_the_judge(vault, monkeypatch, saved):
    """Catches a right engine that loses the command when a signed-in caller has an open save, because the reply no longer
    looks as its fit made it once the service has added the block of saves. And a wrong one beside such a save."""
    alike = set()

    def judged(ours, theirs, again=False):
        found = compare(ours[0], theirs[0], ours[1], theirs[1], recall=True, lets_go=lambda _name: True)
        found = settled(found, moved=False, marked=True, again=again)
        return found, forbidding(found.verdict, found.classes)

    for room in range(2500, 7001, 500):
        counted, same = (sent(vault, monkeypatch, saved, room, engine=engine) for engine in (False, True))
        assert judged(counted, same)[0].verdict == "same", "a second read, in which both could count"
        for missing in ({"uncounted": True}, {"unread": True}):
            blind, late = (sent(vault, monkeypatch, saved, room, how=missing, engine=engine) for engine in (True, False))
            for ours, theirs in ((counted, blind), (late, same)):
                found, wrong = judged(ours, theirs)
                assert not wrong and asks_again(found), (room, missing, found)
                alike.add(ours[0].get("omitted") == theirs[0].get("omitted"))
            other = sent(vault, monkeypatch, saved, room, how=missing, engine=True,
                         agenda={**released()["agenda"], "day": "2030-01-05"})
            for changed in (other, ({**blind[0], "user_summary": blind[0]["user_summary"] + " It saved nothing."}, blind[1]),
                            ({**blind[0], "user_summary": "Of all: " + blind[0]["user_summary"]}, blind[1]),
                            ({**blind[0], "reporting_detail": "Say all."}, blind[1])):
                assert changed[0] == blind[0] or judged(counted, changed)[1], (room, missing)
    assert False in alike, "control: the notices of one reader took the room of a block"


def test_the_witness_of_a_fit_is_of_the_reply_that_the_service_sends(tmp_path, monkeypatch):
    """Catches a step after the fit that changes what it made: no reply of the service matches its witness then, and every
    cut of a right engine counts as wrong."""
    _vault, call = _served(tmp_path, monkeypatch)
    for size in (2000, 6000):
        with recording() as marks:
            reply = call("recall_context", {"turn": "What does the ledger say?", "max_chars": size})
        later = read_door.since_fit(reply, marks)
        assert later is not None and "reporting_detail" in later, "control: the real connector added its line"
        assert "user_summary" not in later and read_door.since_fit({**reply, "user_summary": "Nothing."}, marks) is None


def test_new_vocabulary_that_the_worker_could_not_read_leaves_the_rest_comparable(monkeypatch):
    """Catches a right engine that counts as wrong, because the worker had no time for the new words, and for their
    room in a cut recall."""
    plain = released(**REACHED)
    told = {**plain, "vocabulary_delta": NEW_WORDS, "budget": dict(plain["budget"])}
    context_views.count_attached(told, vocabulary_delta.size(NEW_WORDS))
    unread = read_door.mark({"kind": read_door.VOCABULARY_UNREAD})
    claims = [read_door.mark({"kind": "claim", "value": "new"}),
              read_door.mark({"kind": "vocabulary_proposal", "block": NEW_WORDS})]
    whole = compare(plain, told, [unread], claims, recall=True)
    assert whole == read_door_shadow.Compared("worker_warming", ("$.reply.vocabulary_delta",))
    assert read_door_shadow.asks_again(whole)
    pairs = ([fitted(monkeypatch, packet, room) for packet in (plain, told)] for room in range(2400, 4400, 50))
    (ours, left), (theirs, kept) = next(
        pair for pair in pairs if "vocabulary_delta" in pair[1][0] and "map" in pair[0][0]
        and pair[0][0]["map"] != pair[1][0].get("map"))  # The new words take the room of a topic.
    cut = compare(ours, theirs, [*left, unread], [*kept, *claims], recall=True)
    assert read_door_shadow.asks_again(cut) and not read_door_shadow.forbidding(cut.verdict, cut.classes)
    # A worker that read the vocabulary answers for it, and nothing else of the reply is excused.
    assert compare(plain, told, [], claims, recall=True).verdict == "differs"
    assert compare(plain, {**told, "limits": ["Wrong warning."]}, [unread], claims, recall=True).verdict == "differs"


@pytest.mark.parametrize("way", ["compact", "full", "over REST"])
def test_a_receipt_that_the_worker_could_not_write_is_no_fault_of_the_engine(tmp_path, monkeypatch, way):
    """Catches a right engine that counts as wrong, because another recall held the worker's own file for a moment. A full
    reply tells of its budget among its diagnostics, and the hook gets the packet itself."""
    rest = way == "over REST"

    def sent(packet):
        if rest:
            return json.dumps({"success": True, "data": packet}).encode()
        reply = recall_summary.project(packet, way)
        assert ("serialized_chars" in json.dumps(reply)) is (way == "full"), "a compact reply tells no budget"
        return body(reply)

    root = tmp_path / "vault"
    root.mkdir()
    monkeypatch.setattr(vault, "resolve_vault", lambda: root)
    monkeypatch.setattr(read_door_process.DOOR, "link", None)

    def recall(meanwhile, *, cut=False):
        packet = {**released(), "diagnostics": ["lane_late"]}
        if not cut:
            with recording() as marks, meanwhile:
                served_context.finalize(root, packet)
            recall_delivery._measure(packet)
            return packet, marks
        # The connector names the row at the release, and writes it once the reply is fitted to its caller's size.
        with recording() as marks, recall_delivery.held() as owed:
            served_context.finalize(root, packet)
            owed.release(packet)
            with meanwhile:
                owed.record(packet)
        assert "serialized_chars" in packet["budget"], "the queue counts the reply again without the receipt"
        return packet, marks

    def judged(worker, left, engine):
        attempt = read_door.Attempt(shadow=True, served=True, command=read_door.RECALL)
        attempt.context_receipt = {"identifier": "e" * 32, "values": {}}
        reply = [{"type": "http.response.start", "status": 200, "headers": []},
                 {"type": "http.response.body", "body": sent(engine)}]
        said = read_door_shadow.WorkerReply(200, True, 10, 1.0, 1.0, [], sent(worker))
        return Gate._compare(attempt, reply, said, "copy", 1, left=left, recall=True, rest=rest)[0]

    engine = {**released(), "diagnostics": ["lane_late"], "served_context_id": "e" * 32,
              "served_context_evidence": served_context._composition_evidence()}
    engine["budget"] = {**engine["budget"], "serialized_chars": context_views.serialized_chars(engine)}
    worker, left = recall(nullcontext())
    assert judged(worker, left, engine) == read_door_shadow.Compared("same")
    unwritten = read_door_shadow.Compared("same", ("not_compared:served_context",))
    assert judged(*recall(written_by_another(root)), engine) == unwritten
    assert judged(*recall(written_by_another(root), cut=True), engine) == unwritten
    other = {**engine, "budget": {**engine["budget"], "used_chars": engine["budget"]["used_chars"] + 1}}
    if way != "compact":
        assert judged(*recall(written_by_another(root), cut=True), other).verdict == "differs", "a receipt changes no other count"
    # The engine's own receipt keeps its proof, and so does the rest of the reply.
    worker, left = recall(written_by_another(root))
    bare = {name: value for name, value in engine.items() if name != "served_context_id"}
    assert "$.reply.served_context_id:engine_unverified" in judged(
        worker, left, {**engine, "served_context_id": "f" * 32}).classes
    assert judged(worker, left, {**engine, "limits": ["Wrong warning."]}).verdict == "differs"
    # A worker that names a receipt holds the engine to one, whatever became of the worker's row.
    named = {**engine, "served_context_id": "a" * 32}
    assert "$.reply.served_context_id:missing" in judged(named, [read_door.RECEIPT_UNWRITTEN], bare).classes


@contextmanager
def recording():
    marks = []
    token = read_door._LEFT.set(marks)
    try:
        yield marks
    finally:
        read_door._LEFT.reset(token)


@contextmanager
def written_by_another(root):
    """Another recall of the worker holds the file for longer than this one waits."""
    with closing(served_context._connect(root)) as other:
        other.isolation_level = None
        other.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            other.execute("ROLLBACK")


def test_a_skill_without_a_file_list_cannot_use_the_workers_warming_warning():
    old, empty, found = ({"skill": part} for part in (
        {"files_unchecked": "Try again."}, {}, {"files": []}))
    assert compare(old, empty).verdict == "differs"
    assert compare(old, found).verdict == "worker_warming"


def test_a_recall_receipt_cannot_disappear():
    assert compare({"served_context_id": "a" * 32}, {}, recall=True).verdict == "differs"


def test_a_valid_recall_id_is_bound_to_its_own_receipt(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    details = {"identifier": "a" * 32, "at": 1, "audience": "owner", "view": "view",
               "session": None, "purpose": None, "values": served_context.metadata({"map": {"generation": "new"}}),
               "offered": None}
    assert served_context.record(root, **details) == details["identifier"]
    attempt = read_door.Attempt(sampled=True, context_receipt=details)
    assert served_context.comparison_receipt(root, details["identifier"], [], attempt=attempt)
    assert not served_context.comparison_receipt(root, "b" * 32, [], attempt=attempt)
    attempt.context_receipt = {**details, "values": served_context.metadata({"map": {"generation": "old"}})}
    assert not served_context.comparison_receipt(root, details["identifier"], [], attempt=attempt)


def test_a_receipt_that_cannot_be_read_for_a_moment_is_still_there(tmp_path):
    """Catches a recall that counts as different, which forbids the switch, because another one was just closing the file."""
    root = tmp_path / "vault"
    root.mkdir()
    values = served_context.metadata({"map": {"generation": "new"}})
    while served_context.record(root, identifier="a" * 32, at=1, audience="owner", view="view", session=None, purpose=None,
                                values=values, offered=None, timeout=1.0) is None:
        time.sleep(0.1)
    held, asked = threading.Event(), threading.Event()

    def alone():
        with closing(served_context._connect(root, 1.0)) as other:
            other.execute("PRAGMA locking_mode=EXCLUSIVE")
            other.execute("DELETE FROM catalogue_offers")
            held.set()
            asked.wait(10)
            time.sleep(0.3)

    writer = threading.Thread(target=alone)
    writer.start()
    assert held.wait(10) and served_context._row(root, "a" * 32) is None
    asked.set()
    kept = served_context._receipt_mark("a" * 32, values, persisted=True)
    assert served_context.comparison_receipt(root, "a" * 32, [kept])
    writer.join()


UNVERIFIED = "$.reply.served_context_id:engine_unverified"


@pytest.mark.parametrize(("written", "classes"), [
    ("before the comparison", ()), ("while the comparison runs", ()), ("never", (UNVERIFIED,)),
    ("with other values", (UNVERIFIED,)),
])
def test_the_row_of_a_served_recall_is_waited_for_and_never_taken_for_granted(tmp_path, monkeypatch, written, classes):
    """Catches a right recall that counts as wrong because the worker writes its row after the reply left, and a receipt
    that passes although its row never came or says something else. A wrong row is no late one: that is said at once."""
    root = tmp_path / "vault"
    root.mkdir()
    monkeypatch.setattr(vault, "resolve_vault", lambda: root)
    monkeypatch.setattr(read_door_process.DOOR, "link", None)
    monkeypatch.setattr(served_context, "DOOR_ROW_SECONDS", 0.2 if written == "never" else 3600, raising=False)
    values, other = (served_context.metadata({"map": {"generation": name}}) for name in ("new", "old"))
    row = {"identifier": "e" * 32, "at": 1, "audience": "owner", "view": "view", "session": None, "purpose": None,
           "values": values, "offered": None}
    late = threading.Timer(0.3, served_context.record, (root,), row)
    if written == "while the comparison runs":
        late.start()
    elif written != "never":
        served_context.record(root, **{**row, "values": values if written.startswith("before") else other})
    engine, worker = ({**released(), "served_context_id": name * 32,
                       "served_context_evidence": served_context._composition_evidence()} for name in "ea")
    attempt = read_door.Attempt(sampled=True, served=True, command=read_door.RECALL, context_receipt=row)
    reply = [{"type": "http.response.start", "status": 200, "headers": []},
             {"type": "http.response.body", "body": body(engine)}]
    said = read_door_shadow.WorkerReply(200, True, 10, 1.0, 1.0, [], body(worker))
    unkept = [served_context._receipt_mark("a" * 32, values, persisted=False)]  # The worker's own read leaves no row.
    found = Gate._compare(attempt, reply, said, "copy", 1, left=unkept, recall=True)[0]
    if late.ident is not None:
        late.join()
    assert found.verdict == ("differs" if classes else "same") and set(classes) <= set(found.classes), found


def beside_a_commit(root, engine, *, row, behind=False, at_once=True):
    """What a served recall counts as when a commit came between its reply and the worker's. ``row`` says whether the
    worker wrote the receipt of the engine's reply."""
    values = served_context.metadata({"map": {"generation": "new"}})
    receipt = {"identifier": "e" * 32, "at": 1, "audience": "owner", "view": "view", "session": None, "purpose": None,
               "values": values, "offered": None}
    if row:
        served_context.record(root, **receipt)
    worker = {**released(), "served_context_id": "a" * 32,
              "served_context_evidence": served_context._composition_evidence()}
    attempt = read_door.Attempt(sampled=True, served=True, command=read_door.RECALL, context_receipt=receipt)
    reply = [{"type": "http.response.start", "status": 200, "headers": []},
             {"type": "http.response.body", "body": body(engine)}]
    said = read_door_shadow.WorkerReply(200, True, 10, 1.0, 1.0, [], body(worker))
    left = [served_context._receipt_mark("a" * 32, values, persisted=False),
            *([read_door.mark({"kind": read_door.BEHIND})] if behind else [])]
    found = Gate._compare(attempt, reply, said, "copy", 1, left=left, recall=True)[0]
    return read_door_shadow.settled(found, moved=True, marked=True, again=False, at_once=at_once)


@pytest.mark.parametrize(("case", "verdict"), [
    ("only the row is missing", "differs"),
    ("only the content differs", "store_moved"),
    ("the content differs and the row is missing", "differs"),
    ("the row is missing beside an earlier map", "differs"),
    ("the row is missing beside a page too many", "differs"),
    ("the reply names no row", "differs"),
    ("the reply names no row beside an earlier map", "differs"),
    ("the engine abstained, so it names no row", "store_moved"),
])
def test_a_commit_explains_a_difference_but_no_bad_receipt(tmp_path, monkeypatch, case, verdict):
    """Catches a served recall whose receipt is missing, and that counts as not compared because a commit came between the
    two reads: it would forbid nothing."""
    root = tmp_path / "vault"
    root.mkdir()
    monkeypatch.setattr(vault, "resolve_vault", lambda: root)
    monkeypatch.setattr(read_door_process.DOOR, "link", None)
    monkeypatch.setattr(served_context, "DOOR_ROW_SECONDS", 0.05)
    engine = {**released(), "served_context_id": "e" * 32,
              "served_context_evidence": served_context._composition_evidence()}
    if "content differs" in case:
        engine["limits"] = ["Wrong warning."]
    if "page too many" in case:
        engine["positions"] = {**engine["positions"], "items": [
            *engine["positions"]["items"], {"title": "Kiln rule", "ref": "evermatter://memory/position-9#unit"}]}
    if "names no row" in case:
        del engine["served_context_id"], engine["served_context_evidence"]
    if "abstained" in case:
        engine["abstained"] = True
    found = beside_a_commit(root, engine, row=case.startswith("only the content"), behind="earlier map" in case,
                            at_once="page too many" not in case)
    assert found.verdict == verdict, found
    assert ("page too many" in case) is (reply_judge.GOVERNANCE in found.classes), found


@pytest.mark.parametrize(("difference", "moved", "waits"), [
    ("in the content", False, False),
    ("in the content", True, True),
    ("in the last place of a score", False, True),
])
def test_the_row_is_waited_for_only_where_it_can_change_the_verdict(tmp_path, monkeypatch, difference, moved, waits):
    """Catches a comparison that waits for a late row although its replies already differ, and one that does not wait
    where the row still decides: a commit may explain the difference, or the difference forbids nothing."""
    root = tmp_path / "vault"
    root.mkdir()
    monkeypatch.setattr(vault, "resolve_vault", lambda: root)
    monkeypatch.setattr(read_door_process.DOOR, "link", None)
    monkeypatch.setattr(served_context, "DOOR_ROW_SECONDS", 0.05)
    looked, row_of = [], served_context._row
    monkeypatch.setattr(served_context, "_row", lambda *named: looked.append(named) or row_of(*named))
    values = served_context.metadata({"map": {"generation": "new"}})
    receipt = {"identifier": "e" * 32, "at": 1, "audience": "owner", "view": "view", "session": None, "purpose": None,
               "values": values, "offered": None}
    worker, engine = ({**released(), "served_context_id": name * 32,
                       "served_context_evidence": served_context._composition_evidence()} for name in "ae")
    if difference == "in the content":
        engine["limits"] = ["Wrong warning."]
    else:
        worker["hits"], engine["hits"] = ([{"path": "a.md", "signals": {"vector_score": score}}]
                                          for score in (0.1234, 0.1235))
    attempt = read_door.Attempt(sampled=True, served=True, command=read_door.RECALL, context_receipt=receipt)
    reply = [{"type": "http.response.start", "status": 200, "headers": []},
             {"type": "http.response.body", "body": body(engine)}]
    said = read_door_shadow.WorkerReply(200, True, 10, 1.0, 1.0, [], body(worker))
    left = [served_context._receipt_mark("a" * 32, values, persisted=False)]
    found = Gate._compare(attempt, reply, said, "copy", 1, left=left, recall=True, moved=moved)[0]
    assert found.verdict == "differs" and bool(looked) is waits and (UNVERIFIED in found.classes) is waits, found


def test_the_row_of_a_served_recall_outlasts_another_writer_of_the_file(tmp_path):
    """Catches a served recall without a row, because another recall wrote its own at that moment. No caller waits for the
    row of a reply that has left."""
    # The row's writer imports the server's modules on first use. In a fresh process that outlasts the hold below, so the
    # file would be free again before the writer ever came to it.
    from evermatter import (  # noqa: F401
        call_ledger,
        command_surface,
        latency_watch,
        local_ingress,
        query_log,
        runtime_readiness,
        server_rest,
        working_set_heat,
        working_set_runtime,
    )

    root = tmp_path / "vault"
    root.mkdir()
    holds = threading.Event()

    def other():
        with written_by_another(root):
            holds.set()
            time.sleep(0.2)

    writer = threading.Thread(target=other)
    writer.start()
    assert holds.wait(10)
    values = served_context.metadata({"map": {"generation": "new"}})
    read_door_control._record(root, {
        "kind": "served_context", "identifier": "e" * 32, "at": 1, "audience": "owner", "view": "view", "session": None,
        "purpose": None, "values": values, "offered": None})
    writer.join()
    kept = served_context._receipt_mark("e" * 32, values, persisted=True)
    assert served_context.comparison_receipt(root, "e" * 32, [kept])


def test_reordering_hits_with_a_neighbouring_score_is_still_wrong():
    def hit(path, score):
        return {"path": path, "signals": {"vector_score": score}}

    old, adjacent, reordered, wrong = ({"hits": hits} for hits in (
        [hit(A, 0.5), hit(B, 0.4)], [hit(A, 0.5001), hit(B, 0.4)],
        [hit(B, 0.4), hit(A, 0.5001)], [hit(A, 0.50014), hit(B, 0.4)]))
    verdicts = [compare(old, candidate) for candidate in (adjacent, reordered, wrong)]
    assert not read_door_shadow.forbidding(verdicts[0].verdict, verdicts[0].classes)
    assert "truth" in verdicts[1].classes
    assert "$.reply.hits[].signals.vector_score:value" in verdicts[2].classes


def test_search_log_scores_use_the_same_rounding_rule_for_compact_hits():
    def logs(score):
        intent = {"kind": "query_log", "top_k": [{"path": A, "signals": {"clip_score": score}}], "n_results": 1}
        mark_log = getattr(read_door, "log_marks", None)
        return mark_log(intent) if mark_log is not None else [read_door.mark(intent)]

    compact = {"hits": [{"path": A}]}
    assert compare(compact, compact, logs(0.5), logs(0.5001)).verdict == "same"
    assert compare(compact, compact, logs(0.5), logs(0.9)).verdict == "differs"
