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
    capabilities,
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
    save_rebuild,
    server_rest,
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
    """Keep the door's evidence for both the hit and pages named beside it."""
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    assert search()[0] == "served"
    assert search(meanwhile=deny)[::2] == ("withheld", [])
    kept_back = ask.attempts[-1].kept_back
    assert list(kept_back.values()) == ["withheld $.records[]"] and kept_back.keys() <= set(workers(vault, **QUERY)[1])
    beside = {"user_summary": "Found 1 match.", "hits": [{"path": OTHER, "title": "Deploy steps"}]}
    assert search(reply=beside, hits=[OTHER], beside=[PAGE])[0] == "withheld"
    assert read_door.mark({"kind": read_door.WITHHELD, "path": PAGE}) in ask.attempts[-1].kept_back


def test_a_page_that_only_took_a_place_in_the_ranking_holds_the_search_back_once_it_is_withheld(search, vault):
    """Catches hits that were ranked beside a page which the caller may no longer see. No record names that page. The page
    that the search shows may still leave, so only the comparison of the governance can hold the search back."""
    shown = {"user_summary": "Found 1 match.", "hits": [{"path": OTHER, "title": "Deploy steps"}]}
    assert search(reply=shown, hits=[OTHER])[0] == "served"
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    assert search(reply=shown, hits=[OTHER], meanwhile=deny)[::2] == ("governance_moved", [])
    assert search(reply=shown, hits=[OTHER])[0] == "served", "control: the page that it shows is not withheld"


def test_judge_binds_search_hits_to_their_own_log_rows(search):
    shown = {"hits": [{"path": OTHER}], "user_summary": "Found 1 match."}
    assert search(reply=shown, hits=[PAGE], beside=[OTHER])[0] == "unrecorded"
    assert search(reply=shown, hits=[OTHER])[0] == "served"


def test_the_numbers_of_the_categories_leave_without_a_hit(search):
    """Catches a door that asks the numbers of the categories for the page that Python counted them by. No reply names it, so
    each such reply would go to the worker."""
    counted = {"user_summary": "Found 1 category in use: fact (2).", "categories_in_use": [{"category": "fact", "count": 2}],
               "categories_beyond_pool": 0, "categories_not_counted": 0}
    assert search(reply=counted, hits=[PAGE], records=[])[:2] == ("served", counted)
    assert search(reply={**counted, "hits": [{"path": OTHER}]}, hits=[PAGE], records=[])[0] == "unrecorded", "control"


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


def test_a_search_while_a_rebuild_is_open_is_pythons_which_says_so(search, monkeypatch):  # noqa: F811
    monkeypatch.setattr(save_rebuild, "notice", lambda _root: save_rebuild.NOTICE)
    assert search()[::2] == ("saves_rebuilding", [])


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
    assert answered(projects=["harbor"], deep=True) == "projects_unported"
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


CUT = read_door.mark({"kind": read_door.CUT_SEARCH})
BERTH = "Knowledge Base/Notes/Insights/berth.md"


def searched(*paths, vector=True, **more):
    """What a search answers, and what it leaves to record: the row of its log, with the ranks of the lanes that ran. The
    first page takes the fields of ``more``."""
    row = logged(paths)
    for at, hit in enumerate(row["top_k"], 1):
        hit["signals"] = {"bm25_rank": at, **({"vector_rank": at, "vector_score": round(0.9 - at / 100, 4)} if vector else {})}
    hits = [{"path": path, "title": path.rsplit("/", 1)[-1], "excerpt": "A line."} for path in paths]
    hits[0].update(more)
    summary = f"Found {len(paths)} {'match' if len(paths) == 1 else 'matches'}."
    return {"user_summary": summary, "hits": hits, **({} if vector else {"notice": commands._SEARCH_NOTICE_WARMING})}, row


WHOLE = searched(PAGE, OTHER, BERTH)


@pytest.mark.parametrize("cut", [searched(PAGE, OTHER, vector=False), searched(OTHER, PAGE, BERTH, vector=False),
                                 searched(PAGE, OTHER, BERTH, vector=False)], ids=["a hit less", "another order", "the same hits"])
@pytest.mark.parametrize(("engine", "again", "counts"), [
    (WHOLE, WHOLE, {"same": 1}),
    (searched(PAGE, OTHER, BERTH, title="Deploy steps, old"), WHOLE, {"differs": 1}),
    (searched(PAGE, BERTH), WHOLE, {"differs": 1}),
    (WHOLE, None, {"worker_cut": 1}),
], ids=["right", "an old title", "a hit too few", "cut again"])
def test_a_whole_search_judges_the_reply_that_a_cut_one_could_not(halves, monkeypatch, cut, engine, again, counts):  # noqa: F811
    """Catches a right engine that counts as wrong because the worker still started: it had no ranks by meaning, so it found
    fewer hits or put them in another order. And a wrong engine that the cut excuses for good."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ASK_MEMORY", "shadow")
    monkeypatch.setattr(DOOR, "shadowed", read_door.Routes({"search_memory": "ask_memory"}))
    halves.upstream.advertise(None, DOOR.shadowed)
    marks = [[CUT, *read_door.log_marks(cut[1])], [*([] if again else [CUT]), *read_door.log_marks((again or cut)[1])]]
    monkeypatch.setattr(DOOR.link, "marks", lambda _copy: marks.pop(0))

    def answer(attempt):
        attempt.command, attempt.release_paths = "ask_memory", frozenset({PAGE, OTHER, BERTH})
        attempt.intents.append(engine[1])
        return mcp(engine[0])

    halves.answer, halves.again = answer, (200, mcp((again or cut)[0]))
    asyncio.run(halves.read(mcp(cut[0]), tool="search_memory", arguments=QUERY))
    found = halves.counted("ask_memory")
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    assert found["not_wholly_compared"]["count"] == ("same" not in counts)
    assert found["undecided"] == ("worker_cut" in counts and len(cut[0]["hits"]) < 3), "a page that only the engine names"
    assert (len(halves.asked), len(halves.repeats)) == (1, 1), "the first reply is judged, after one more search of the worker"


def test_a_cut_search_hides_no_page_that_the_caller_may_not_see():
    """Catches a cut that excuses a page which the door kept back, which the worker withheld or which nobody decided on."""
    ours, theirs = (mcp(reply) for reply, _ in (searched(PAGE, vector=False), searched(PAGE, OTHER)))
    withheld = read_door.mark({"kind": read_door.WITHHELD, "path": OTHER})
    decided = frozenset({PAGE, OTHER})
    assert read_door_shadow.compare(ours, theirs, ([CUT], []), release_paths=decided).verdict == "worker_cut"
    for left, kept_back, paths in (([], {withheld: "withheld $.records[]"}, decided), ([withheld], {}, decided), ([], {}, None)):
        found = read_door_shadow.compare(ours, theirs, ([CUT, *left], []), kept_back, release_paths=paths)
        assert found.verdict == "differs" and reply_judge.GOVERNANCE in found.classes
        assert not read_door_shadow.asks_again(found)


CITED = {"cited_by_count": 1, "cited_by": [{"ref": "evermatter://memory/00000000-0000-4000-8000-0000000000c1", "label": "A row"}]}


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
    found = read_door_shadow.compare(mcp({"hits": [{**page, **worker}]}), mcp({"hits": [*others, {**page, **engine}]}), (cut, []),
                                     release_paths=frozenset({PAGE, OTHER, *(other["path"] for other in others)}))
    assert found.verdict == "worker_cut"


def test_the_worker_says_when_its_search_was_cut(vault, monkeypatch):
    """Catches a worker that tells its caller of a partial search and the shadow of a whole one."""
    (vault / PAGE).parent.mkdir(parents=True, exist_ok=True)
    (vault / PAGE).write_text("---\ntype: insight\ntitle: Deploy steps\n---\n\n# Deploy steps\n", encoding="utf-8")
    cut = read_door.mark({"kind": read_door.CUT_SEARCH})
    assert cut not in workers(vault, **QUERY)[1]
    monkeypatch.setattr(commands, "_search_notice", lambda envelope: commands._SEARCH_NOTICE_WARMING)
    reply, marks = workers(vault, **QUERY)
    assert reply["notice"].startswith(commands._SEARCH_NOTICE_WARMING) and cut in marks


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


def test_a_unit_is_logged_by_the_page_that_it_names():
    """Catches a unit that no page answers for, because its log row names none."""
    def answer(*hits: dict, logged: list) -> read_engine_client.EngineReply:
        return read_engine_client.EngineReply(
            status="served", reason=None, reply={"hits": list(hits)}, records=[],
            intents=[{"kind": "query_log", "n_results": len(logged), "top_k": [{"path": path} for path in logged]}])

    unit = {"result_type": "semantic_unit", "parent_path": PAGE}
    assert read_door_search.logged_paths(answer(unit, unit, logged=[None, None])) == [PAGE] * 2
    assert read_door_search.logged_paths(answer({"title": "Tide"}, logged=[OTHER])) == [OTHER]
    for unnamed in (answer({"title": "Tide"}, logged=[None]), answer(unit, logged=[]),
                    answer({"result_type": "semantic_unit"}, logged=[PAGE])):
        assert read_door_search.logged_paths(unnamed) is None


@pytest.mark.parametrize(("arguments", "refused"), [
    ({"query": "Veldrin"}, False), ({"query": "Veldrin", "mode": "hybrid", "limit": 3, "detail": "compact"}, False),
    ({"query": "Veldrin", "mode": "keyword"}, True), ({"query": "Veldrin", "detail": "full"}, True),
    ({"query": "Veldrin", "limit": 0}, True), ({"query": "Veldrin", "limit": True}, True),
    ({"query": "Veldrin", "graph": False}, True), ({"query": " "}, True), ({"limit": 3}, True),
])
def test_a_rest_search_of_another_form_asks_no_engine(monkeypatch, arguments, refused):
    """The same forms as in ``native/read-engine/src/search/rest.rs``, so none waits for a refusal that is known."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ASK_MEMORY_REST", "on")
    monkeypatch.setattr(find, "auto_rerank_allowed_by_policy", lambda: False)
    command = next(command for command in commands.product_commands_for("mcp") if command.name == read_door.SEARCH)
    attempt = read_door.Attempt()
    with principal.request_scope(principal.owner_principal(surface="rest")), capabilities.active_surface(server_rest.surface()):
        if refused:
            with pytest.raises(read_door_serve.Pass) as passed:
                read_door_serve._owners_read(attempt, command, arguments)
            assert passed.value.reason == "search_rest_args_unported"
        else:
            read_door_serve._owners_read(attempt, command, arguments)
    assert attempt.command == "ask_memory_rest" and attempt.owners


def test_the_rehearsal_of_a_rest_search_has_the_form_of_the_hook():
    """A rehearsal that asks no engine would keep the door from ever being ready."""
    assert not read_door_search.unported_over_rest(read_door_serve._OPERATIONS[read_door.SEARCH][1])


@pytest.mark.parametrize(("mcp", "rest"), [("off", "off"), ("on", "off"), ("off", "on"),
                                           ("on", "shadow"), ("shadow", "on"), ("shadow", "shadow")])
def test_rest_search_switch_routes_and_counts_only_its_own_path(monkeypatch, mcp, rest):
    if mcp != "off":
        monkeypatch.setenv("EVERMATTER_READ_DOOR_ASK_MEMORY", mcp)
    if rest != "off":
        monkeypatch.setenv("EVERMATTER_READ_DOOR_ASK_MEMORY_REST", rest)
    tool = {"search_memory": "ask_memory"}
    path = {"/api/search_memory": "ask_memory_rest"}
    assert read_door_serve.routes() == read_door.Routes(tool if mcp == "on" else {}, path if rest == "on" else {})
    copied = {"/api/ask_memory": "ask_memory"} if mcp == "shadow" else {}
    assert read_door_serve.shadowed() == read_door.Routes(
        tool if mcp == "shadow" else {}, copied | (path if rest == "shadow" else {}))
    if rest == "on":
        assert read_door_serve.shadowed(["ask_memory_rest"]).paths == copied | path
