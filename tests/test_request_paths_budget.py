"""An ask_memory call on the personal service ends inside its request budget and names the lane it cut.

Calls ran past their budget while the request thread waited on cold reads on paths that checked no
deadline: a ranking query, the catalogue row fill, the dataset value lane and the semantic-unit lane
that starts after its deadline. Each test runs the service's managed recall, injects one slow
read at that boundary and holds the call, on a short budget, to its budget plus the delivery reserve.
A read that began before the deadline and is not a catalogue query, such as a cold unit matrix load,
runs whole and is not tested here. Invented names only.
"""

from __future__ import annotations

import io
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from test_governance_egress import write_rule, write_scope
from test_recall_cold_corpus_matrix import (
    managed_vault as managed_vault,  # noqa: F401  (the pytest fixture)
)

from evermatter import (
    commands,
    dataset_values,
    embeddings,
    lexstore,
    listing_cache,
    preserve,
    request_budget,
    writer_lease,
)
from evermatter import find as find_module
from evermatter.governance import artifact_census

ASK = next(command for command in commands.PRODUCT_COMMANDS if command.name == "ask_memory")
FIND = next(command for command in commands.COMMANDS if command.name == "find")
QUERY = "metabolism"
#: The budget of each measured call. Each injected wait alone outlasts it and the delivery reserve.
BUDGET_SECONDS = 2.0
SLOW_SECONDS = 12.0


def _ask(
    vault: Path, seconds: float | None, *, command: commands.Command = ASK, **arguments
) -> tuple[object, request_budget.RequestBudget | None, float]:
    """ask_memory, or `command`, through the dispatcher, as the service runs it, on a `seconds` budget or none."""
    budget = None if seconds is None else request_budget.RequestBudget(seconds=seconds)
    token = request_budget.set_current(budget)
    started = time.monotonic()
    try:
        result = writer_lease.invoke_command(command, vault, **{"query": QUERY, **arguments})
    finally:
        request_budget.reset_current(token)
    return result, budget, time.monotonic() - started


def _refused(
    vault: Path, seconds: float, **arguments
) -> tuple[find_module.SearchDeadlineReached, request_budget.RequestBudget, float]:
    """The refusal of an ask_memory call on a `seconds` budget, as `_ask` runs it."""
    budget = request_budget.RequestBudget(seconds=seconds)
    token = request_budget.set_current(budget)
    started = time.monotonic()
    try:
        with pytest.raises(find_module.SearchDeadlineReached) as refused:
            writer_lease.invoke_command(ASK, vault, **{"query": QUERY, **arguments})
    finally:
        request_budget.reset_current(token)
    return refused.value, budget, time.monotonic() - started


def _ends_within(budget: request_budget.RequestBudget, elapsed: float) -> None:
    limit = budget.seconds + request_budget.DELIVERY_RESERVE_SECONDS
    assert elapsed < limit, f"the call ran {elapsed:.1f} s on a {budget.seconds:.0f} s budget"


def _hold(conn: sqlite3.Connection, held: threading.Event | None = None) -> None:
    """Keep `conn` in one statement for `SLOW_SECONDS`, or until `held` clears, as a read of a cold disk does.

    SQLite calls its progress handler between the statement's steps, as it does between the page reads of
    a real query, so only a deadline check on the connection can end it early.
    """
    end = time.monotonic() + SLOW_SECONDS
    conn.create_function("held_read", 0, lambda: time.monotonic() < end and (held is None or held.is_set()))
    conn.execute(
        "WITH RECURSIVE step(n) AS (SELECT 0 UNION ALL SELECT n + 1 FROM step WHERE held_read())"
        " SELECT count(*) FROM step"
    ).fetchone()


def test_a_slow_ranking_query_stops_at_the_deadline_and_the_budget_names_its_lane(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bm25 query ran on a cold page cache long after the budget ran out: the search bounded none of
    its catalogue queries. It now stops at the deadline, and the search ends with a retry."""
    _ask(managed_vault, None)
    rank = lexstore.LexicalStore._bm25_query

    def cold_bm25(self, conn, *args, **kwargs):  # noqa: ANN001, ANN202
        _hold(conn)
        return rank(self, conn, *args, **kwargs)

    monkeypatch.setattr(lexstore.LexicalStore, "_bm25_query", cold_bm25)

    refusal, budget, elapsed = _refused(managed_vault, BUDGET_SECONDS)

    _ends_within(budget, elapsed)
    assert budget.truncated == ["bm25"]
    # The refusal says that time ran out, not that an index is warming, and advises a wait that does
    # not invite an immediate repeat of the same call.
    assert refusal.code == "SEARCH_DEADLINE_REACHED" and "ran out of time" in refusal.message
    assert refusal.retry_after_ms > find_module._RETRIEVAL_WARMING_RETRY_MS
    assert "warming" not in refusal.remediation


def test_a_cold_catalogue_row_fill_stops_at_the_deadline(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recall projection's first read after its rows were handed back reads the whole catalogue. On a
    cold disk it ran past the deadline, because the fill checked none. The search cannot admit a page
    without those rows, so it ends with a retry, and its budget names the cut stage."""
    _ask(managed_vault, None)
    lexstore.release_admitted_recall_rows()
    read_rows = lexstore._read_catalogue_rows

    def cold_rows(conn, *args, **kwargs):  # noqa: ANN001, ANN202
        _hold(conn)
        return read_rows(conn, *args, **kwargs)

    monkeypatch.setattr(lexstore, "_read_catalogue_rows", cold_rows)

    refusal, budget, elapsed = _refused(managed_vault, BUDGET_SECONDS)

    _ends_within(budget, elapsed)
    assert refusal.code == "SEARCH_DEADLINE_REACHED"
    assert "recall_projection" in budget.truncated


def test_a_unit_search_whose_statistics_fill_meets_the_deadline_is_refused(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A unit search's lexical read takes its admitted statistics through the catalogue row fill. A
    deadline there ended the call with an internal catalogue error and no advice; it now ends with the
    deadline refusal, and the budget names the unit lane."""
    _ask(managed_vault, None, result_level="unit")
    statistics = lexstore.LexicalStore._admitted_unit_statistics
    serve = lexstore.LexicalStore._serve_synced_live_catalog
    served = []

    def at_the_deadline(self, *args, **kwargs):  # noqa: ANN001, ANN202
        request_budget.current().deadline = time.monotonic() - 1.0  # the deadline passes as it starts
        self._catalogue_row_states.clear()
        self._admitted_statistics.clear()
        return statistics(self, *args, **kwargs)

    def counted(self, *args, **kwargs):  # noqa: ANN001, ANN202
        served.append(True)
        return serve(self, *args, **kwargs)

    monkeypatch.setattr(lexstore.LexicalStore, "_admitted_unit_statistics", at_the_deadline)
    monkeypatch.setattr(lexstore.LexicalStore, "_serve_synced_live_catalog", counted)

    refusal, budget, _elapsed = _refused(managed_vault, 3600.0, result_level="unit")

    assert served, "the unit search took another path"
    assert refusal.code == "SEARCH_DEADLINE_REACHED"
    assert budget.truncated == ["semantic_units"]


def test_a_slow_unit_lexical_query_on_the_legacy_path_stops_at_the_deadline(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A unit search with no category or kind reads its lexical lane through the legacy synchronous
    query, which checked no deadline: a cold disk held the call for as long as the query took. It now
    stops at the deadline as the maintained path's queries do, and the search ends with a retry."""
    _ask(managed_vault, None, result_level="unit")
    unit_query = lexstore.LexicalStore._semantic_unit_query
    serve = lexstore.LexicalStore._serve_synced_live_catalog
    served: list[bool] = []

    def cold_unit_query(self, conn, *args, **kwargs):  # noqa: ANN001, ANN202
        _hold(conn)
        return unit_query(self, conn, *args, **kwargs)

    def counted(self, *args, **kwargs):  # noqa: ANN001, ANN202
        served.append(True)
        return serve(self, *args, **kwargs)

    monkeypatch.setattr(lexstore.LexicalStore, "_semantic_unit_query", cold_unit_query)
    monkeypatch.setattr(lexstore.LexicalStore, "_serve_synced_live_catalog", counted)

    refusal, budget, elapsed = _refused(managed_vault, BUDGET_SECONDS, result_level="unit")

    assert served, "the unit search took another path"
    _ends_within(budget, elapsed)
    assert refusal.code == "SEARCH_DEADLINE_REACHED"
    assert budget.truncated == ["semantic_units"]


def test_a_request_waiting_for_another_requests_catalogue_fill_stops_at_its_deadline(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Requests at one snapshot wait for the one that fills its rows. A waiter waited as long as that fill
    took on a cold disk, whatever its own budget. It now stops waiting at its deadline, and the fill goes
    on for the request that owns it."""
    _ask(managed_vault, None)
    lexstore.release_admitted_recall_rows()
    read_rows = lexstore._read_catalogue_rows
    filling, holding = threading.Event(), threading.Event()
    holding.set()
    owned: list[object] = []
    owner = threading.Thread(target=lambda: owned.append(_ask(managed_vault, None)[0]))

    def cold_rows(conn, *args, **kwargs):  # noqa: ANN001, ANN202
        if threading.current_thread() is owner:
            filling.set()
            _hold(conn, holding)
        return read_rows(conn, *args, **kwargs)

    monkeypatch.setattr(lexstore, "_read_catalogue_rows", cold_rows)
    owner.start()
    try:
        assert filling.wait(30), "the owner never started its fill"
        _refusal, budget, elapsed = _refused(managed_vault, BUDGET_SECONDS)
    finally:
        holding.clear()
        owner.join(60)

    _ends_within(budget, elapsed)
    assert "recall_projection" in budget.truncated
    # The owner's fill was left to finish: it served its own call, and the next call reads its rows.
    assert owned and isinstance(owned[0], dict) and owned[0]["hits"]
    after, after_budget, _elapsed = _ask(managed_vault, BUDGET_SECONDS * 5)
    assert after["hits"] == owned[0]["hits"] and after_budget.truncated == []


def test_slow_dataset_reads_stop_card_by_card_at_the_deadline(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dataset value lane read and indexed each small dataset on the request thread with no deadline
    check, so a cold disk held the call for seconds per dataset. It now stops before the next read once the
    budget has run out, and leaves the datasets it did not read for the next search."""
    # The lane reads the datasets, not their vectors: they are saved unembedded, with no model to fetch.
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    for number in range(8):
        profile = {"supplier": {"name": f"Quarrow Haulage {number}", "bank": {"account": f"QH-4471-{number:04d}"}}}
        preserve.preserve_stream(
            managed_vault, scope="Test", category="exports", filename=f"supplier-{number}.json",
            stream=io.BytesIO(json.dumps(profile).encode()),
        )
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS")
    # Warm the search itself; a filtered search does not run the dataset lane. Neither call loads a reranker.
    commands.op_find(managed_vault, query="Quarrow Haulage account", types=["insight"], limit=5, rerank=False)
    read_original = dataset_values._read_original
    reads: list[str] = []

    def cold_original(vault_root, card):  # noqa: ANN001, ANN202
        reads.append(card.original)
        time.sleep(SLOW_SECONDS / 8)
        return read_original(vault_root, card)

    monkeypatch.setattr(dataset_values, "_read_original", cold_original)

    result, budget, elapsed = _ask(
        managed_vault, 2 * BUDGET_SECONDS, query="Quarrow Haulage QH-4471-0003", rerank=False
    )

    _ends_within(budget, elapsed)
    assert dataset_values.LANE in budget.truncated
    # The reply says that time ran out. A lane cut for time is not a lane that is still starting up.
    assert "time limit" in result["notice"] and "starting up" not in result["notice"]
    assert 0 < len(reads) < 8


def test_the_deadline_refusal_reaches_the_caller_whole_in_a_governed_vault(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a governed vault the terminal filter checks an error's text against a census of the vault's files,
    and walks the whole vault to build one that is not published. The deadline refusal holds fixed text and
    no vault content, so the filter passes it as it is: the caller keeps its code and its advice, and the
    refusal does not wait on a walk of its own."""
    write_scope(managed_vault)
    write_rule(managed_vault, ceiling=0)
    artifact_census.clear()
    walked: list[object] = []
    listing = listing_cache._list_directory

    def counted_listing(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        walked.append(args)
        return listing(*args, **kwargs)

    monkeypatch.setattr(listing_cache, "_list_directory", counted_listing)
    rank = lexstore.LexicalStore._bm25_query

    def cold_bm25(self, conn, *args, **kwargs):  # noqa: ANN001, ANN202
        _hold(conn)
        return rank(self, conn, *args, **kwargs)

    monkeypatch.setattr(lexstore.LexicalStore, "_bm25_query", cold_bm25)

    refusal, budget, elapsed = _refused(managed_vault, BUDGET_SECONDS)

    _ends_within(budget, elapsed)
    assert refusal.code == "SEARCH_DEADLINE_REACHED" and "ran out of time" in refusal.message
    assert refusal.remediation and "withheld" not in refusal.message + refusal.remediation
    assert walked == []


def test_a_warming_refusal_reaches_the_caller_whole_in_a_governed_vault(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The warming refusal holds fixed text and the closed gate name, like the deadline refusal, yet the
    terminal filter still built a census of a governed vault's files to scan it: a refusal that exists to
    make the caller retry waited on a walk of the whole vault. It now reaches the caller as it is."""
    _ask(managed_vault, None)
    write_scope(managed_vault)
    write_rule(managed_vault, ceiling=0)
    artifact_census.clear()
    walked: list[object] = []
    listing = listing_cache._list_directory

    def counted_listing(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        walked.append(args)
        return listing(*args, **kwargs)

    def lock_held(self, conn, *args, **kwargs):  # noqa: ANN001, ANN202
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(listing_cache, "_list_directory", counted_listing)
    monkeypatch.setattr(lexstore.LexicalStore, "_bm25_query", lock_held)

    with pytest.raises(find_module.RetrievalIndexWarming) as refused:
        writer_lease.invoke_command(ASK, managed_vault, query=QUERY)

    assert type(refused.value) is find_module.RetrievalIndexWarming
    assert refused.value.code == "RETRIEVAL_INDEX_WARMING" and refused.value.details["site"] == "catalog_outcome"
    assert refused.value.message == find_module.RetrievalIndexWarming.MESSAGE
    assert walked == []


def test_an_unmanaged_search_past_its_deadline_reads_no_files_in_place_of_the_catalogue(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An offline reader answers from page files when the catalogue cannot give a page's parent. That
    fallback is right for a catalogue that is still being built, and wrong after the deadline: the search
    went on to read files for as long as they took. It now ends with the deadline refusal."""
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "auto")
    lexstore.ensure_fresh(vault)
    commands.op_find(vault, query=QUERY, limit=5)
    parents = lexstore._eligibility_metadata_query
    held: list[bool] = []

    def cold_parents(vault_root, conn, paths, **kwargs):  # noqa: ANN001, ANN003, ANN202
        if kwargs.get("parents_only"):
            held.append(True)
            _hold(conn)
        return parents(vault_root, conn, paths, **kwargs)

    resolve = find_module._resolve_page
    resolved: list[str] = []

    def counted_resolve(vault_root, rel, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        resolved.append(rel)
        return resolve(vault_root, rel, *args, **kwargs)

    monkeypatch.setattr(lexstore, "_eligibility_metadata_query", cold_parents)
    monkeypatch.setattr(find_module, "_resolve_page", counted_resolve)
    budget = request_budget.RequestBudget(seconds=BUDGET_SECONDS)
    token = request_budget.set_current(budget)
    started = time.monotonic()
    try:
        with pytest.raises(find_module.SearchDeadlineReached):
            commands.op_find(vault, query=QUERY, limit=5)
    finally:
        request_budget.reset_current(token)

    assert held, "the search never read the parents of its candidates"
    _ends_within(budget, time.monotonic() - started)
    assert resolved == []
    # The lane whose gate stopped, not the whole search.
    assert budget.truncated == ["recall_projection"]


def test_an_unmanaged_keyword_search_whose_legacy_query_is_held_stops_at_the_deadline(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An offline reader's keyword search reads its matches through the older synchronous query. Bounded at
    the deadline, that query's stop escaped as an untyped catalogue fault; it now ends the search with the
    deadline refusal and names the keyword lane, as the maintained path does."""
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "auto")
    lexstore.ensure_fresh(vault)
    commands.op_find(vault, query=QUERY, limit=5, mode="keyword")
    substring = lexstore.LexicalStore._substring_query
    held: list[bool] = []

    def cold_substring(self, conn, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        held.append(True)
        _hold(conn)
        return substring(self, conn, *args, **kwargs)

    monkeypatch.setattr(lexstore.LexicalStore, "_substring_query", cold_substring)
    budget = request_budget.RequestBudget(seconds=BUDGET_SECONDS)
    token = request_budget.set_current(budget)
    started = time.monotonic()
    try:
        with pytest.raises(find_module.SearchDeadlineReached):
            commands.op_find(vault, query=QUERY, limit=5, mode="keyword")
    finally:
        request_budget.reset_current(token)

    assert held, "the keyword search took another path"
    _ends_within(budget, time.monotonic() - started)
    assert budget.truncated == ["keyword"]


def test_an_unmanaged_widening_cut_by_the_deadline_names_its_lane_not_a_failure(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An offline reader widens outside the knowledge base through the older ranking query. When the
    deadline stopped that query, the widening reported a failed lexical lane and the budget said nothing.
    The search still answers; the budget now names the widening and no lane is reported as failed."""
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "auto")
    outside = vault / "Reference" / "widen-outside.md"
    outside.parent.mkdir(exist_ok=True)
    outside.write_text("# Widen\n\nmetabolism outside\n", encoding="utf-8")
    lexstore.ensure_fresh(vault)
    commands.op_find(vault, query=QUERY, limit=7, widen_outside_kb=True)
    budget = request_budget.RequestBudget(seconds=3600.0)
    ranking = lexstore.LexicalStore._bm25_query

    def at_the_deadline(self, conn, tokens, k, scope, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if scope == "vault":
            budget.deadline = time.monotonic()
        return ranking(self, conn, tokens, k, scope, *args, **kwargs)

    monkeypatch.setattr(lexstore.LexicalStore, "_bm25_query", at_the_deadline)
    token = request_budget.set_current(budget)
    try:
        cut = commands.op_find(vault, query=QUERY, limit=5, widen_outside_kb=True)
    finally:
        request_budget.reset_current(token)

    assert find_module._OUTSIDE_KB_STAGE in budget.truncated
    assert "outside_kb_lexical" not in (cut.get("degraded") or [])
    assert "Reference/widen-outside.md" not in [hit["path"] for hit in cut["hits"]]


def test_an_unmanaged_widening_whose_maintained_ranking_read_is_cut_names_its_lane_not_a_failure(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An offline or store-mode reader above the inline-repair page cap widens through the maintained
    ranking read. When the deadline stopped that read, the whole search ended with a retry naming the
    search, though the knowledge-base results were in hand. The widening is optional: the search answers
    without it and its budget names the widening."""
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "auto")
    outside = vault / "Reference" / "widen-outside.md"
    outside.parent.mkdir(exist_ok=True)
    outside.write_text("# Widen\n\nmetabolism outside\n", encoding="utf-8")
    lexstore.ensure_fresh(vault)
    commands.op_find(vault, query=QUERY, limit=7, widen_outside_kb=True)
    monkeypatch.setattr(find_module, "_FOREGROUND_LEXICAL_REPAIR_PAGE_CAP", 0)
    budget = request_budget.RequestBudget(seconds=3600.0)
    ranking = lexstore.LexicalStore._bm25_query

    def at_the_deadline(self, conn, tokens, k, scope, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if scope == "vault":
            budget.deadline = time.monotonic()
        return ranking(self, conn, tokens, k, scope, *args, **kwargs)

    monkeypatch.setattr(lexstore.LexicalStore, "_bm25_query", at_the_deadline)
    token = request_budget.set_current(budget)
    try:
        cut = commands.op_find(vault, query=QUERY, limit=5, widen_outside_kb=True)
    finally:
        request_budget.reset_current(token)

    assert budget.truncated == [find_module._OUTSIDE_KB_STAGE]
    assert "outside_kb_lexical" not in (cut.get("degraded") or [])
    assert "Reference/widen-outside.md" not in [hit["path"] for hit in cut["hits"]]


def test_a_cut_search_that_also_degraded_tells_the_agent_that_time_ran_out(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search whose knowledge-base side found nothing carries `degraded: ["keyword"]`. When the deadline
    also cut its widening, ask_memory said that a search method failed, though the time limit was the
    cause and a retry is the remedy. The notice now names the time limit."""
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "auto")
    outside = vault / "Reference" / "widen-outside.md"
    outside.parent.mkdir(exist_ok=True)
    outside.write_text("# Widen\n\nzyxwvutsrq outside\n", encoding="utf-8")
    lexstore.ensure_fresh(vault)
    budget = request_budget.RequestBudget(seconds=3600.0)
    ranking = lexstore.LexicalStore._bm25_query

    def at_the_deadline(self, conn, tokens, k, scope, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if scope == "vault":
            budget.deadline = time.monotonic()
        return ranking(self, conn, tokens, k, scope, *args, **kwargs)

    monkeypatch.setattr(lexstore.LexicalStore, "_bm25_query", at_the_deadline)
    token = request_budget.set_current(budget)
    try:
        cut = commands.op_ask_memory(vault, query="zyxwvutsrq", limit=5, widen_outside_kb=True)
    finally:
        request_budget.reset_current(token)

    assert budget.truncated == [find_module._OUTSIDE_KB_STAGE]
    assert cut["notice"] == commands._SEARCH_NOTICE_BUDGET


def test_a_caller_that_stops_at_the_budget_without_a_search_keeps_the_warming_refusal(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a search's own scope ends in the deadline refusal. The activation carry stops its catalogue
    queries at the budget too and reads the refusal as it did: still warming, with no stage added to the
    budget's truncated list."""
    _ask(managed_vault, None)
    rank = lexstore.LexicalStore._bm25_query

    def cold_bm25(self, conn, *args, **kwargs):  # noqa: ANN001, ANN202
        _hold(conn)
        return rank(self, conn, *args, **kwargs)

    monkeypatch.setattr(lexstore.LexicalStore, "_bm25_query", cold_bm25)
    budget = request_budget.RequestBudget(seconds=BUDGET_SECONDS)
    token = request_budget.set_current(budget)
    try:
        with lexstore.stopping_at_budget(), pytest.raises(find_module.RetrievalIndexWarming) as refused:
            find_module.find(managed_vault, query=QUERY, limit=5)
    finally:
        request_budget.reset_current(token)

    assert type(refused.value) is find_module.RetrievalIndexWarming
    assert refused.value.status == "warming" and budget.truncated == []


def test_a_search_past_its_deadline_leaves_out_the_unit_vector_lane(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The unit vector lane loads its whole matrix on the request thread when the matrix is cold. A search
    already past its deadline started that load. It now leaves the lane out, as it leaves out the page
    vector lane, and its budget names the lane."""
    find_module.find(managed_vault, query=QUERY, result_level="unit", limit=5)
    find_module.clear_cache()
    index = embeddings.get_embedding_index(managed_vault)
    index.unload_cache()
    full_load = index._load_unit_rows

    def cold_load(*args):  # noqa: ANN002, ANN202
        time.sleep(SLOW_SECONDS)
        return full_load(*args)

    monkeypatch.setattr(index, "_load_unit_rows", cold_load)
    budget = request_budget.RequestBudget(seconds=0.0)
    token = request_budget.set_current(budget)
    started = time.monotonic()
    try:
        # Called as an in-process search calls it, so none of its own reads stops at the deadline.
        hits = find_module.find(managed_vault, query=QUERY, result_level="unit", limit=5)
    finally:
        request_budget.reset_current(token)

    _ends_within(budget, time.monotonic() - started)
    assert "vector" in budget.skipped and hits
