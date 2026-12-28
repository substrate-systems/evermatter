"""What the read door adds for a search (design D10): the release of every page that a reply names, the log row, the
searches that never wait for the engine, and what the shadow makes of a search.

The engine is the stand-in of ``test_read_door_serve``. ``native/test_read_door_search.py`` asks the real one.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os

import pytest
from test_browse_listing_pages import _deny_unrelated_folder_to_owner
from test_read_door_serve import (  # noqa: F401 - the fixture is used by name
    OTHER,
    PAGE,
    ask,
    replaces_a_source,
)
from test_read_door_shadow import halves, mcp, shadow  # noqa: F401 - the fixtures are used by name

from evermatter import (
    commands,
    find,
    read_door,
    read_door_control,
    read_door_search,
    read_door_serve,
    read_door_shadow,
    read_engine_client,
    read_engine_search_state,
    reply_judge,
    source_corrections,
    writer_lease,
)
from evermatter.collection_store import connection
from evermatter.governance import egress, principal, receipts
from evermatter.read_door_process import DOOR
from evermatter.read_door_shadow import Read

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

QUERY = {"query": "Deploy"}


def workers(vault, **arguments):
    """The worker's own search: its reply, and what it leaves to record."""
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "ask_memory")
    marks = []
    token = read_door._LEFT.set(marks)
    try:
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            return writer_lease.invoke_command(command, vault, **arguments), marks
    finally:
        read_door._LEFT.reset(token)


def logged(paths):
    """The row of the search log as the engine names it."""
    return {
        "kind": "query_log", "query": "Deploy", "mode": "hybrid", "scope": "kb",
        "filters": {"types": None, "projects": None, "tags": None}, "limit": 10, "rerank": None,
        "prefer_compiled": True, "prefer_used": False, "graph": True, "n_results": len(paths),
        "top_k": [{"path": path, "type": "insight", "signals": {"bm25_rank": at}} for at, path in enumerate(paths, 1)]}


@pytest.fixture
def search(ask, vault, monkeypatch):  # noqa: F811
    """Ask the door for a search, which the engine answers as the worker did before. ``beside`` are pages that the reply
    names beside its hits, and ``raw`` files whose values it shows."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ASK_MEMORY", "on")
    # The vocabulary comes from the store, which this vault has none of.
    monkeypatch.setattr(read_engine_search_state, "search_frame_state", lambda _root: {
        "vectors": None, "images": None, "values": {"file": ".values.sqlite"}})
    reply, _ = workers(vault, **QUERY)
    found = [hit["path"] for hit in reply["hits"]]
    assert {PAGE, OTHER} <= set(found)

    def asked(reply=reply, hits=found, beside=(), raw=(), records=None, **steps):
        named = [{"path": path, "whole": path in raw} for path in (*hits, *beside)] if records is None else records
        return ask("ask_memory", QUERY, reply, named, intents=[logged(hits)], **steps)

    return asked


def test_a_search_writes_the_receipts_of_the_workers_own_also_when_it_finds_nothing(search, vault, monkeypatch):  # noqa: F811
    """Catches a door that hands every miss back, although "nothing matches" is an answer, one whose receipts are not the
    worker's, and one that sends a hit whose release nobody decided."""
    written, unfiltered = [], []
    append, postfilter = receipts.append_event, egress.postfilter
    monkeypatch.setattr(receipts, "append_event", lambda *args, **how: written.append(how["event_type"]) or append(*args, **how))
    with monkeypatch.context() as patch:
        # The engine sends what it read, so the credential of a page is still in it.
        patch.setattr(egress, "postfilter", lambda name, result, *args, **how: (
            unfiltered.append(copy.deepcopy(result)) or postfilter(name, result, *args, **how)))
        own, _ = workers(vault, **QUERY)
    workers_own = written.copy()
    written.clear()
    assert "abcdef0123456789" in str(unfiltered[0]) and "abcdef0123456789" not in str(own)
    way, reply, _ = search(reply=unfiltered[0])
    assert way == "served" and "abcdef0123456789" not in str(reply)
    assert written == workers_own != []
    assert [hit["path"] for hit in reply["hits"]] == [hit["path"] for hit in own["hits"]]
    written.clear()
    missed = {"user_summary": "Found no matches.", "hits": []}
    assert search(reply=missed, hits=[])[:2] == ("served", missed)
    assert workers(vault, query="gannet")[0]["hits"] == [] == written, "neither writes one when nothing was decided"
    assert search(records=[{"path": PAGE}])[::2] == ("unrecorded", [])
    assert search(reply=missed, hits=[], records=[])[0] == "served"


def test_the_engine_gets_the_files_that_its_state_names(ask, search, vault, monkeypatch):  # noqa: F811
    """Catches a search that ranks without its vectors, because nobody let the engine open their file."""
    state = {"vectors": {"sidecar": {"file": ".vectors.sqlite"}}, "images": {"file": ".pictures.sqlite"}, "values": {"file": ".values.sqlite"}}
    monkeypatch.setattr(read_engine_search_state, "search_frame_state", lambda _root: state)
    folder = connection.store_path(vault).parent
    folder.mkdir(parents=True, exist_ok=True)
    for name in (".vectors.sqlite", ".pictures.sqlite", ".beside.sqlite"):
        (folder / name).write_bytes(b"x")
    assert search()[0] == "served"
    frame = ask.frames[-1]
    assert frame["state"]["search"] == state
    assert {".vectors.sqlite", ".pictures.sqlite"} <= set(frame["store"]["files"]), "a file that is not there yet is not named"
    assert not {".values.sqlite", ".beside.sqlite"} & set(frame["store"]["files"])


def test_a_page_withheld_while_the_engine_searched_does_not_leave(ask, search, vault):  # noqa: F811
    """Catches a hit, or a page named beside one, that the caller may not see. Only the hit counts against the engine: the
    worker drops what stands beside a hit without a word."""
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    assert search()[0] == "served"
    assert search(meanwhile=deny)[::2] == ("withheld", [])
    kept_back = ask.attempts[-1].kept_back
    assert list(kept_back.values()) == ["withheld $.records[]"] and kept_back.keys() <= set(workers(vault, **QUERY)[1])
    beside = {"user_summary": "Found 1 match.", "hits": [{"path": OTHER, "title": "Deploy steps"}]}
    assert search(reply=beside, hits=[OTHER], beside=[PAGE])[0] == "withheld"
    assert ask.attempts[-1].kept_back == {}


def test_a_page_that_only_took_a_place_in_the_ranking_holds_the_search_back_once_it_is_withheld(search, vault):
    """Catches hits that were ranked beside a page which the caller may no longer see. No record names that page. The page
    that the search shows may still leave, so only the comparison of the governance can hold the search back."""
    shown = {"user_summary": "Found 1 match.", "hits": [{"path": OTHER, "title": "Deploy steps"}]}
    assert search(reply=shown, hits=[OTHER])[0] == "served"
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    assert search(reply=shown, hits=[OTHER], meanwhile=deny)[::2] == ("governance_moved", [])
    assert search(reply=shown, hits=[OTHER])[0] == "served", "control: the page that it shows is not withheld"


def test_a_replaced_source_that_a_hit_names_keeps_no_search_back(search, vault):
    """Catches a search that always goes to the worker because a page beside a hit was replaced. The engine leaves such a
    Source out by itself, and shows a link to it as it is stored."""
    source = "00000000-0000-4000-8000-0000000000d1"
    (vault / OTHER).write_text(f"---\ntype: insight\nexomem_id: {source}\n---\n\n# Old steps\n", encoding="utf-8")
    receipts = source_corrections.receipt_root(vault)
    receipts.mkdir(parents=True)
    (receipts / f"{source}.json").write_text("", encoding="utf-8")
    found = {"user_summary": "Found 1 match.", "hits": [{"path": PAGE, "title": "Deploy steps"}]}
    assert search(reply=found, hits=[PAGE], beside=[OTHER])[0] == "served"


def test_a_source_that_is_replaced_during_a_search_keeps_the_search_back(search, vault):
    """Catches a hit, or a line quoted in one, of a Source that was replaced after the engine had read which ones are."""
    assert search()[0] == "served"
    assert search(meanwhile=lambda: replaces_a_source(vault))[::2] == ("corrections_moved", [])
    assert search()[0] == "served", "control: the receipt itself does not hold this search back"


def test_values_of_a_dataset_leave_only_where_the_whole_file_may(search, vault, monkeypatch):
    """Catches rows of a file that its reader may only be shown an excerpt of."""
    _deny_unrelated_folder_to_owner(vault)
    rule = vault / "Knowledge Base/_Governance/rules/unrelated-owner.yaml"
    rule.write_text(rule.read_text(encoding="utf-8").replace("ceiling: 0", f"ceiling: {egress.RELEASE_FLOOR}"), encoding="utf-8")
    assert egress.RELEASE_FLOOR < egress.LEVEL_FULL
    assert search()[0] == "served"
    assert search(raw=[PAGE])[0] == "withheld"


def test_a_served_search_leaves_the_row_of_the_workers_own(ask, search, vault, tmp_path, monkeypatch):  # noqa: F811
    """Catches a search that the log keeps as a page read or not at all, so that no later ranking learns from it."""
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    _, marks = workers(vault, **QUERY)
    log = tmp_path / "logs/queries.jsonl"
    (own,) = (json.loads(line) for line in log.read_text(encoding="utf-8").splitlines())
    own_to_each = ("ts", "ts_utc", "request_id")
    intent = {"kind": "query_log"} | {name: value for name, value in own.items() if name not in (*own_to_each, "outcome")}
    assert read_door.mark(intent) in marks, "the two compare the same row"
    log.unlink()
    read_door_control._record(vault, {**intent, "request_id": "asked", "client": None})
    (doors,) = (json.loads(line) for line in log.read_text(encoding="utf-8").splitlines())
    assert doors.pop("request_id") == "asked"
    assert {name: value for name, value in doors.items() if name not in own_to_each} == {
        name: value for name, value in own.items() if name not in own_to_each}
    assert list(doors) == [name for name in own if name != "request_id"]


def test_a_search_that_the_engine_never_answers_does_not_wait(ask, search, monkeypatch):  # noqa: F811
    """Catches a caller who waits for the frame, a slot and the engine, only to be sent to the worker."""
    served = search()
    assert served[0] == "served" and len(ask.frames) == 1
    monkeypatch.setattr(read_door_serve, "_slot", lambda *_: pytest.fail("it took a slot"))
    answered = lambda **more: ask("ask_memory", {**QUERY, **more}, served[1])[0]  # noqa: E731
    assert answered(deep=True, graph_enrich=True) == "graph_enrich_unported" and answered(rerank=True) == "reranker"
    assert answered(projects=["harbor"]) == "projects_unported"
    monkeypatch.setattr(find, "auto_rerank_allowed_by_policy", lambda: True)
    monkeypatch.delenv("EVERMATTER_DISABLE_RANKING", raising=False)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    assert answered(query="which day do we deploy") == "reranker"
    assert not read_engine_search_state.reranks("deploy day", None) and not read_engine_search_state.reranks("a b c d e", False)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS")
    assert answered() == "reranker", "vectors make the reranker's own rule look at every search"
    assert len(ask.frames) == 1


def test_a_deep_search_gets_the_workers_pack_of_the_engines_hits(ask, search, vault, monkeypatch):  # noqa: F811
    """Catches a pack that is lost on the way, one of a hit that may not leave, and one read from pages that changed after
    the engine found the hits."""
    deep = {**QUERY, "deep": True}
    own, _ = workers(vault, **deep)
    assert own["pack"], "control: the worker packs these hits"
    plain, _ = workers(vault, **QUERY)
    paths = [hit["path"] for hit in plain["hits"]]

    def asked(**steps):
        return ask("ask_memory", deep, plain, [{"path": path, "whole": False} for path in paths], intents=[logged(paths)], **steps)

    way, reply, receipts = asked()
    assert (way, reply, len(receipts)) == ("served", own, 1)
    assert "deep" not in ask.frames[-1]["args"], "the engine is asked for the hits alone"
    # The third look is the one after the pack was made.
    for looks in (((2, 1),), ((1, 2),), ((1, 1), (2, 1)), ((1, 1), (1, 2))):
        with monkeypatch.context() as patch:
            seen = iter(((1, 1), *looks))
            patch.setattr(read_door_search, "commits", lambda _root, seen=seen: next(seen))
            assert asked()[::2] == ("store_moved", [])
    assert asked(meanwhile=lambda: _deny_unrelated_folder_to_owner(vault))[::2] == ("withheld", [])


@pytest.mark.parametrize("fields", [{"more_may_match": True, "continuation": "rp1.a"}, {"more_may_match": False}, {"total": 2}])
def test_a_deep_search_never_gets_the_pages_of_a_plain_one(ask, vault, search, fields):  # noqa: F811
    """Catches a deep search that loses the word that more may match: the worker packs the first hits and pages none, so
    the engine's page of a plain search is no answer to it."""
    deep = {**QUERY, "deep": True}
    plain, _ = workers(vault, **QUERY)
    paths = [hit["path"] for hit in plain["hits"]]

    def asked(reply):
        return ask("ask_memory", deep, reply, [{"path": path, "whole": False} for path in paths], intents=[logged(paths)])

    assert asked({**plain, **fields})[::2] == ("deep_paging", [])
    assert asked(plain)[0] == "served", "control: a page that is not full"
    assert search(reply={**plain, **fields})[0] == "served", "control: the plain search pages"


def test_a_search_leaves_a_slot_to_the_page_reads(ask, search, vault):  # noqa: F811
    """Catches two slow searches that send every page read to the worker."""
    seen = []

    def meanwhile():
        if not seen:
            seen.append(None)
            seen.append(search()[0])
            seen.append(ask("read_memory", {"path": PAGE}, lambda command: command.leaf(vault, path=PAGE), [{"path": PAGE}])[0])

    assert search(meanwhile=meanwhile)[0] == "served"
    assert seen[1:] == ["slots", "served"]
    assert search()[0] == "served", "both slots are free again"


@pytest.mark.parametrize(("command", "caller", "copy"), [
    ("ask_memory", 2000, 5000), (read_door.RECALL, 2000, 5000), ("read_memory", 1000, 5000), ("record_memory", 1000, 5000),
    (read_door.RECALL_REST, 300, 5000)])
def test_each_command_has_its_own_limit_and_the_status_names_it(shadow, command, caller, copy):  # noqa: F811
    """Catches a limit that moves for every command when it was decided for one, and a status that leaves its reader to
    guess which of the four limits is in force."""
    assert (read_door.budget_ms(command), read_door.budget_ms(command, copy=True)) == (caller, copy)
    shadow.keep([Read(command, compared=read_door_shadow.Compared("same"), input="a", worker_ms=900, door_ms=100)], [])
    waited = shadow.summary()[command]["if_on_ms"]
    assert f"in this release is {caller} ms" in waited["means"] and f"budget_{caller}" in waited


def test_a_copy_may_take_longer_than_a_caller_waits(monkeypatch):
    """Catches a shadow that learns only that a search was late, and never which budget would do."""
    monkeypatch.setattr(read_door, "BUDGETS_MS", {"ask_memory": 700})
    left = lambda **how: round(read_door.Attempt(**how).remaining_ms(), -2)  # noqa: E731
    monkeypatch.setattr(read_door, "COPY_MS", 9000)
    assert left(command="ask_memory") == 700 and left(command="ask_memory", shadow=True) == 9000
    assert left(command="read_memory", shadow=True) == 9000 and left(command="read_memory") == read_door.BUDGET_MS


def test_the_status_says_what_a_caller_would_wait_with_the_door_on(shadow):  # noqa: F811
    """Catches a budget that is chosen by the engine's times alone: a late engine costs its wait and the worker's time."""
    shadow.keep([
        Read("ask_memory", compared=read_door_shadow.Compared("same"), input="a", worker_ms=1000, door_ms=1500,
             timings={"frame": 50, "engine": 1400}),
        Read("ask_memory", reason="reranker", input="b", worker_ms=1000, door_ms=10)], [])
    found = shadow.summary()["ask_memory"]["if_on_ms"]
    assert found["worker"] == {"p50": 1000, "p95": 1000}
    late = 500 + read_door.SILENCE_MS + read_door.SEND_MS + 1000
    assert found["budget_500"] == {"p50": late, "p95": late}, "it is worse than without a door"
    assert found["budget_2000"] == {"p50": 1500, "p95": 1500}


def test_a_copy_without_a_place_says_nothing_of_a_caller_who_has_one(shadow):  # noqa: F811
    """Catches a page read that looks slow with the door on because its copy came while a search's copy ran. The caller of
    a search shares that place, so there it counts."""
    for name in ("read_memory", "ask_memory"):
        shadow.keep([Read(name, compared=read_door_shadow.Compared("same"), input="a", worker_ms=1000, door_ms=100),
                     Read(name, reason="slots", input="b", worker_ms=1000, door_ms=10)], [])
    found = shadow.summary()
    assert found["read_memory"]["if_on_ms"]["budget_1000"]["p95"] == 100
    assert found["ask_memory"]["if_on_ms"]["budget_2000"]["p95"] == 1010


def test_a_copy_counts_as_served_only_within_the_time_that_a_live_engine_gets(shadow):  # noqa: F811
    """Catches a budget that looks long enough because a copy's engine may answer in the time that a live read keeps for
    the release and the receipt, and a budget in the list that leaves a live engine nothing."""
    kept = read_door_serve.RELEASE_MS + read_door.ENGINE_LATE_MS
    waited = {}
    for late, name in enumerate(("read_memory", "ask_memory")):
        shadow.keep([Read(name, compared=read_door_shadow.Compared("same"), input="a", worker_ms=3000, door_ms=700,
                          timings={"frame": 20, "engine": 1000 - kept - 20 + late})], [])
        waited[name] = shadow.summary()[name]["if_on_ms"]
    assert waited["read_memory"]["budget_1000"]["p50"] == 700
    assert waited["ask_memory"]["budget_1000"]["p50"] == 700 + 3000, "the engine was one millisecond late"
    assert waited["ask_memory"]["budget_2000"]["p50"] == 700
    budgets = [int(name.removeprefix("budget_")) for name in waited["ask_memory"] if name.startswith("budget_")]
    assert min(budgets) > kept and f"{kept} ms less" in waited["ask_memory"]["means"]
    assert "a copy writes none" in waited["ask_memory"]["means"], "a live read waits for its receipt too"


def test_the_status_says_what_the_hook_would_wait_at_its_own_budget(shadow):  # noqa: F811
    """Catches a count that shows the wait of the hook with the longer silence of the other commands, or that leaves its
    own budget out, and a share of late reads that is not by that budget."""
    shadow.keep([Read(read_door.RECALL_REST, compared=read_door_shadow.Compared("same"), input="a", worker_ms=300,
                      door_ms=ms) for ms in (200, 5000)], [])
    found = shadow.summary()[read_door.RECALL_REST]["if_on_ms"]
    assert found["budget_300"] == {"p50": 300 + 100 + 300, "p95": 300 + 100 + 300} and found["budget_500"]["p95"] == 900
    assert shadow.summary()[read_door.RECALL_REST]["late_if_on"] == {"count": 1, "share": 0.5}
    shadow.keep([Read("ask_memory", reason="reranker", input="b", worker_ms=1000, door_ms=400)], [])
    found = shadow.summary()["ask_memory"]
    assert "budget_300" not in found["if_on_ms"] and found["late_if_on"] == {"count": 0, "share": 0.0}


def test_a_read_of_the_hook_is_late_when_a_live_engine_would_have_run_out_of_time(shadow):  # noqa: F811
    """Catches a share of late reads that counts a copy as in time because its engine had the long budget, one by what the
    other commands keep from their engine, and one that counts the replies that the door served."""
    kept = sum(read_door_serve._PARTS_MS[read_door.RECALL_REST])
    for late, name in enumerate("ab"):
        shadow.keep([Read(read_door.RECALL_REST, compared=read_door_shadow.Compared("same"), input=name, worker_ms=300,
                          door_ms=200, timings={"frame": 20, "engine": 300 - kept - 20 + late})], [])
    shadow.keep([Read(read_door.RECALL_REST, reason=read_door_shadow.SAMPLED, input="c", worker_ms=300, door_ms=5000,
                      compared=read_door_shadow.Compared("same"))], [])
    found = shadow.summary()[read_door.RECALL_REST]
    assert found["late_if_on"] == {"count": 1, "share": 0.5}
    assert found["if_on_ms"]["budget_300"] == {"p50": 500, "p95": 500} and f"{kept} ms less" in found["if_on_ms"]["means"]


def test_searches_that_are_late_do_not_end_the_shadow_of_the_page_reads(halves, monkeypatch):  # noqa: F811
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ASK_MEMORY", "shadow")
    monkeypatch.setattr(DOOR, "shadowed", read_door.Routes({"read_page": "read_memory", "search_memory": "ask_memory"}))
    halves.upstream.advertise(None, DOOR.shadowed)

    def late(attempt):
        attempt.started -= 60
        return mcp({"hits": []})

    async def scenario():
        halves.answer = late
        for _ in range(3):
            assert await halves.read(tool="search_memory") is None
        assert await halves.read(tool="search_memory") == "resting"
        assert halves.upstream.status()["shadow"]["resting"]["commands"] == ["ask_memory"]
        halves.answer = lambda attempt: mcp({"path": PAGE})
        assert await halves.read() is None

    asyncio.run(scenario())


def test_a_search_that_the_worker_cut_short_is_no_measure_of_the_engines():
    """Catches an engine that is blamed for the hits which a starting worker did not find, and a cut that excuses a page
    which only the door kept back."""
    ours, theirs = mcp({"hits": [], "notice": "Still starting."}), mcp({"hits": [{"path": PAGE}]})
    cut = [read_door.mark({"kind": read_door.CUT_SEARCH})]
    assert read_door_shadow.compare(ours, theirs, ([], [])).verdict == "differs"
    assert read_door_shadow.compare(ours, theirs, (cut, [])) == read_door_shadow.Compared(read_door_shadow.WORKER_CUT)
    assert read_door_shadow.WORKER_CUT not in read_door_shadow.JUDGED
    kept_back = {read_door.mark({"kind": read_door.WITHHELD, "path": PAGE}): "withheld $.records[]"}
    assert reply_judge.GOVERNANCE in read_door_shadow.compare(ours, theirs, (cut, []), kept_back).classes


@pytest.mark.parametrize(("engine", "verdict", "named"), [
    ({"excerpt": "Another line.", "matched_units": [{"unit_ref": f"{OTHER}#a"}], "signals": {"vector_rank": 1}}, "worker_cut", None),
    ({"status": "draft"}, "differs", "truth"),
    ({"superseded_by": [OTHER]}, "differs", "truth"),
    ({"ref": "evermatter://memory/00000000-0000-4000-8000-0000000000ff"}, "differs", "governance"),
], ids=["how-it-was-found", "status", "successor", "ref"])
def test_a_cut_search_explains_the_hits_and_not_what_a_hit_says(engine, verdict, named):
    """Catches a wrong status, or a page too many, on a hit that both searches found while the worker still started."""
    hit = {"path": PAGE, "ref": "evermatter://memory/00000000-0000-4000-8000-0000000000a1", "excerpt": "A line.", "status": "active",
           "superseded_by": [], "matched_units": [], "signals": {"bm25_rank": 1}}
    ours = mcp({"hits": [hit], "notice": "Still starting."})
    theirs = mcp({"hits": [{"path": OTHER}, {**hit, **engine}], "referents": {"items": [{"path": OTHER}]}})
    cut = [read_door.mark({"kind": read_door.CUT_SEARCH})]
    found = read_door_shadow.compare(ours, theirs, (cut, []))
    assert found.verdict == verdict and (named is None or named in read_door_shadow.forbidding(verdict, found.classes))


REPLACED = {"status": "superseded", "superseded_by": ["Deploy steps 2"]}
CITED = {"cited_by_count": 1, "cited_by": [{"ref": "evermatter://memory/00000000-0000-4000-8000-0000000000c1", "label": "A row"}]}


@pytest.mark.parametrize(("worker", "engine", "named"), [
    ({}, {"title": "Deploy steps, old"}, "$.reply.hits[].title:value"),
    ({}, {"updated": "2026-01-01"}, "$.reply.hits[].updated:value"),
    (REPLACED, {}, "truth"),
    ({}, REPLACED, "truth"),
    ({}, {"id": "deploy-steps.2"}, "governance"),
    ({"ref": None}, {"ref": None, "title": "Deploy steps, old"}, "$.reply.hits[].title:value"),
    ({}, {"ref": None}, "truth"),
    (CITED, {}, "truth"),
    (CITED, {**CITED, "cited_by_count": 2}, "$.reply.hits[].cited_by_count:value"),
], ids=["title", "updated", "no-successor", "a-successor-too-many", "another-version", "a-hit-without-a-ref", "no-ref", "no-citations",
        "another-count"])
def test_a_fact_of_a_page_that_only_one_reply_states_counts_when_the_search_was_cut(worker, engine, named):
    """Catches an engine that gives an old title, or leaves out that a page has a successor, and counts as not compared
    each time the worker's own search was cut."""
    page = {"id": "deploy-steps.1", "ref": "evermatter://memory/00000000-0000-4000-8000-0000000000a1", "type": "insight",
            "title": "Deploy steps", "updated": "2026-02-03", "excerpt": "A line."}
    mine, its = ({name: value for name, value in {**page, **more}.items() if value is not None} for more in (worker, engine))
    cut = [read_door.mark({"kind": read_door.CUT_SEARCH})]
    found = read_door_shadow.compare(mcp({"hits": [mine]}), mcp({"hits": [{"id": "berths.1", "title": "Berths"}, its]}), (cut, []))
    assert found.verdict == "differs" and named in read_door_shadow.forbidding(found.verdict, found.classes)
    assert read_door_shadow.worth_repeating(found)
    same = read_door_shadow.compare(mcp({"hits": [mine]}), mcp({"hits": [{"id": "berths.1", "title": "Berths"}, mine]}), (cut, []))
    assert same == read_door_shadow.Compared(read_door_shadow.WORKER_CUT)


@pytest.mark.parametrize("wrong", [{"label": "The south quay"}, {"label": None}, {"media_file": "b.jpg"}],
                         ids=["another-label", "no-label", "another-file"])
def test_a_picture_that_both_searches_name_counts_whole_when_the_search_was_cut(wrong):
    """Catches an engine that gives a picture the label or the file of another one, and counts as not compared."""
    picture = {"path": OTHER, "media_type": "image", "media_file": "a.jpg", "label": "The north quay"}
    more = {"path": "Knowledge Base/Sources/Images/berth.md", "media_type": "image", "media_file": "c.jpg"}
    its = {name: value for name, value in {**picture, **wrong}.items() if value is not None}
    ours, theirs = (mcp({"hits": [{"path": PAGE, "pictures": pictures}]}) for pictures in ([picture], [more, its]))
    cut = [read_door.mark({"kind": read_door.CUT_SEARCH})]
    found = read_door_shadow.compare(ours, theirs, (cut, []))
    assert found.verdict == "differs"
    assert any(name.startswith("$.reply.hits[].pictures[]") for name in read_door_shadow.forbidding(found.verdict, found.classes))
    right = mcp({"hits": [{"path": PAGE, "pictures": [more, picture]}]})
    assert read_door_shadow.compare(ours, right, (cut, [])) == read_door_shadow.Compared(read_door_shadow.WORKER_CUT)


@pytest.mark.parametrize(("worker", "before", "engine"), [
    ({"cited_by_state": "warming"}, 0, CITED),
    ({}, 0, {"match": {"kind": "partial"}, "pictures": [{"path": OTHER, "media_file": "a.jpg"}], "pictures_truncated": True}),
    ({"cited_by_count": 9, "cited_by_count_complete": False}, 0, {"cited_by_count": 12}),
    (CITED, 10, {}),
], ids=["not-counted-yet", "matches-and-pictures", "a-bound-of-the-count", "past-the-first-ten"])
def test_the_place_of_a_hit_is_no_fact_of_its_page(worker, before, engine):
    """Catches a right engine that counts as wrong because a cut search put a hit at another place, or could not count yet."""
    page = {"path": PAGE, "title": "Deploy steps"}
    others = [{"path": f"Knowledge Base/Notes/Insights/berth-{at}.md", "title": f"Berth {at}"} for at in range(before)]
    cut = [read_door.mark({"kind": read_door.CUT_SEARCH})]
    found = read_door_shadow.compare(mcp({"hits": [{**page, **worker}]}), mcp({"hits": [*others, {**page, **engine}]}), (cut, []))
    assert found == read_door_shadow.Compared(read_door_shadow.WORKER_CUT)


def test_the_worker_says_when_its_search_was_cut(vault, monkeypatch):
    """Catches a worker that tells its caller of a partial search and the shadow of a whole one."""
    (vault / PAGE).parent.mkdir(parents=True, exist_ok=True)
    (vault / PAGE).write_text("---\ntype: insight\ntitle: Deploy steps\n---\n\n# Deploy steps\n", encoding="utf-8")
    cut = read_door.mark({"kind": read_door.CUT_SEARCH})
    assert cut not in workers(vault, **QUERY)[1]
    monkeypatch.setattr(commands, "_search_notice", lambda envelope: "Only a part was searched.")
    reply, marks = workers(vault, **QUERY)
    assert reply["notice"].startswith("Only a part was searched.") and cut in marks


@pytest.mark.parametrize(("engine", "blocks"), [(0.7124, False), (0.7126, True), (None, True)])
def test_only_the_last_place_of_a_computed_score_is_explained(engine, blocks):
    """Catches a judge that takes a wrong score for a rounding, and one that stops a switch for a rounding."""
    def reply(score):
        return {"hits": [{"path": PAGE, "signals": {"vector_rank": 1} | ({} if score is None else {"vector_score": score})}]}

    found = reply_judge.classify({"reply": reply(0.7123), "intents": {}}, {"reply": reply(engine), "intents": {}}, reply_judge.name)
    assert found and any(reply_judge.blocks(diff.cls) for diff in found) is blocks
    other = reply_judge.classify({"reply": {"hits": [{"bm25_rank": 0.0001}]}, "intents": {}},
                                 {"reply": {"hits": [{"bm25_rank": 0.0002}]}, "intents": {}}, reply_judge.name)
    assert all(reply_judge.blocks(diff.cls) for diff in other)


def test_the_two_logs_of_a_search_agree_but_for_the_scores_each_side_computes():
    """Catches a comparison that calls two searches with other hits, or another order, the same."""
    row = logged([PAGE, OTHER])
    scored = json.loads(json.dumps(row))
    scored["top_k"][0]["signals"]["vector_score"] = 0.5
    assert read_door.mark(scored) == read_door.mark(row) and "vector_score" in scored["top_k"][0]["signals"]
    swapped = {**row, "top_k": row["top_k"][::-1]}
    assert read_door.mark(swapped) != read_door.mark(row)


def test_a_unit_is_released_by_the_page_that_it_names():
    """Catches a unit that leaves although no record names its page, whose log row names none."""
    def answer(*hits: dict, logged: list, recorded: list) -> read_engine_client.EngineReply:
        return read_engine_client.EngineReply(
            status="served", reason=None, reply={"hits": list(hits)}, records=[{"path": path} for path in recorded],
            intents=[{"kind": "query_log", "top_k": [{"path": path} for path in logged]}])

    unit = {"result_type": "semantic_unit", "parent_path": "Notes/Tide.md"}
    assert read_door_search.hits(answer(unit, unit, logged=[None, None], recorded=["Notes/Tide.md"])) == ["Notes/Tide.md"] * 2
    assert read_door_search.hits(answer({"title": "Tide"}, logged=["Notes/Tide.md"], recorded=["Notes/Tide.md"])) == ["Notes/Tide.md"]
    for unrecorded in (
        answer(unit, logged=[None], recorded=["Notes/Moon.md"]), answer(unit, logged=[None], recorded=[]),
        answer({"title": "Tide"}, logged=[None], recorded=["Notes/Tide.md"]), answer(unit, logged=[], recorded=["Notes/Tide.md"]),
    ):
        with pytest.raises(read_door_search.Pass) as passed:
            read_door_search.hits(unrecorded)
        assert passed.value.reason == "unrecorded"
