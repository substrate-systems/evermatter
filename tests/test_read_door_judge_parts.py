"""Regression cases for decisions the search and recall judge used to skip."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from evermatter import (
    commands,
    context_views,
    due_state,
    extraction_parts,
    page_ids,
    read_door,
    read_door_shadow,
    read_engine_client,
    read_engine_recall_day,
    recall_fit,
    recall_summary,
    reply_judge,
    served_context,
    structured_collections,
    vault,
    vocabulary_delta,
    write_intake,
    write_intake_kept,
)
from evermatter.collection_store import tokens
from evermatter.governance import egress
from evermatter.read_door_process import Gate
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
    ({"hits": [{"path": A, "excerpt": "Compare [[Basalt]] as well."}]}, [record()], [A],
     "$.reply.hits[].excerpt:unrecorded"),
    ({"hits": [{"path": A, "excerpt": f"Compare [the index]({B})."}]}, [record()], [A],
     "$.reply.hits[].excerpt:unrecorded"),
    ({"cited_by": {"state": "ready", "items": [{"path": B}]}}, [record()], None,
     "$.reply.cited_by.items[].path:unrecorded"),
    ({"vocabulary_delta": {"entries": [{"description": "Use [[Basalt]]."}]}}, [record()], None,
     "$.reply.vocabulary_delta.*[].description:unrecorded"),
    ({"hits": [{"path": ORIGINAL}]}, [record(ORIGINAL, ORIGINAL, 5)], [ORIGINAL], "$.reply.hits[]:release_level"),
], ids=["unrecorded-even-if-equal", "hit-log-binding", "revision", "short-id", "unit", "graph-seed",
        "wikilink-in-prose", "markdown-link", "warming-block", "once-block", "dataset-level"])
def test_release_requires_evidence_for_each_displayed_page(store_view, reply, records, log, fault):
    assert fault in release(store_view, reply, records, log)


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
    assert release(store_view, {"records": {"entries": [{"summary": f"One row, {known}: agate."}]}}, [collection]) == ()
    assert release(store_view, {"records": {"entries": [{"summary": f"One row, {other}: agate."}]}}, [collection])


def test_only_the_wording_of_the_map_needs_no_record_and_each_line_does(store_view):
    """Catches a map that never leaves because it says how a domain map is written, and a line without its page."""
    prefix = context_views.TOPIC_REF_PREFIX
    overflow = f"Not shown: 2. Domain maps: {prefix}<domain key> for one domain, {context_views.UNFILED_REF} for the rest."
    line = {"kind": "note", "title": "Basalt", "description": "A dark stone.", "ref": B, "path": B}
    assert release(store_view, {"map": {"items": [], "overflow": overflow}}, [record()]) == ()
    whole = {"map": {"items": [line], "overflow": overflow}}
    assert release(store_view, whole, [record(), record(B, B_REF, 6)]) == ()
    assert any(fault.startswith("$.reply.map") for fault in release(store_view, whole, [record()]))
    for bare in ({"items": [{**line, "ref": prefix, "path": ""}]}, {"items": [], "overflow": f"See {B_REF}."}):
        assert any(fault.startswith("$.reply.map") for fault in release(store_view, {"map": bare}, [record()]))


def test_a_project_is_no_page_only_as_the_anchor_of_a_due_item(store_view):
    due = {"relevant_due_refs": [{"category": "review", "anchor": "project:quarry"}]}
    assert release(store_view, due, [record()]) == ()
    assert release(store_view, {"task_context": {"candidates": [{"anchor": "project:quarry"}]}}, [record()])
    due["relevant_due_refs"][0]["anchor"] = B
    assert release(store_view, due, [record()])


def test_a_link_to_a_place_in_a_page_needs_the_record_of_the_page(store_view):
    """Catches a hit that is kept back for a heading in its writer's link, and a link whose page nothing records."""
    reply = {"hits": [{"path": A, "excerpt": "See [[Basalt#top]], [[Basalt#^b1]] and [[No such stone#top]]."}]}
    assert release(store_view, reply, [record(), record(B, B_REF, 6)], [A]) == ()
    assert "$.reply.hits[].excerpt:unrecorded" in release(store_view, reply, [record()], [A])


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
    verdict = compare(shown, {"hits": [{"path": "b.md"}], "label": "ab.md"}, [CUT])
    assert verdict.verdict == "worker_cut"  # Membership alone awaits a complete search.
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
    assert compare(cut, {"body": "", "text": "Another tide."}, [CUT, *removed], recall=True).verdict == "differs"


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


@pytest.mark.parametrize("change", ["drop", "order", "duplicate", "excerpt", "warning", "citation"])
def test_partial_search_compares_every_retained_hit_and_other_warning(change):
    a = {"path": A, "title": "Agate", "excerpt": "Current line.", "cited_by_count": 1}
    b = {"path": B, "title": "Basalt"}
    old = {"hits": [a, b], "notice": commands._SEARCH_NOTICE_WARMING + " A separate coverage warning."}
    new = {"hits": [a, b], "notice": "A separate coverage warning."}
    if change == "drop":
        new["hits"] = [a]
    elif change == "order":
        new["hits"] = [b, a]
    elif change == "duplicate":
        new["hits"] = [{**a, "title": "Old title"}, a, b]
    elif change == "excerpt":
        new["hits"] = [{**a, "excerpt": "Old line."}, b]
    elif change == "warning":
        del new["notice"]
    else:
        new["hits"] = [{**a, "cited_by_count": 50, "cited_by_count_complete": False}, b]
    assert compare(old, new, [CUT]).verdict == "differs"
    matched = {"hits": [{"path": "Knowledge Base/Notes/chalk.md"}, a, b], "notice": "A separate coverage warning."}
    assert compare(old, matched, [CUT]).verdict == "worker_cut"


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


def test_recall_cut_compares_shared_leads_and_keeps_equal_partial_replies_out_of_same():
    lead = {"ref": A_REF, "text": "Current line.", "facts": {"size": 6}}
    old = {"limits": [recall_summary._LIMIT_OUT_OF_TIME], "task_context": {"candidates": [lead]}}
    new = {"task_context": {"candidates": [lead, {"ref": B_REF}]}}
    assert compare(old, new, [CUT], recall=True, lets_go={B_REF}.__contains__).verdict == "worker_cut"
    assert compare(old, old, [CUT], recall=True).verdict == "worker_cut"
    new["task_context"]["candidates"][0] = {**lead, "facts": {"size": 4}}
    assert compare(old, new, [CUT], recall=True).verdict == "differs"


def test_a_declared_fit_cannot_hide_a_changed_nested_row_or_warning():
    cold = read_door.mark({"kind": read_door.COLD_LEADS})
    old = {"records": {"entries": [{"id": "agate", "values": {"mass": 4}}]},
           "limits": ["The assay is provisional."], "omitted": ["records"]}
    new = {"records": {"entries": [{"id": "agate", "values": {"mass": 7}}]},
           "limits": [], "omitted": ["records"]}
    assert compare(old, new, [cold], recall=True).verdict == "differs"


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
