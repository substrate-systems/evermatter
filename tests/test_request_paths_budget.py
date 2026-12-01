"""An ask_memory call on the personal service ends inside its request budget and names the lane it cut.

Calls ran past their budget while the request thread waited on cold reads on paths that checked no
deadline: a ranking query, the catalogue row fill, the dataset value lane, the reference gate's census
walk and the semantic-unit matrix load. Each test runs the service's managed recall, injects one slow
read at that boundary and holds the call, on a short budget, to its budget plus the delivery reserve.
Invented names only.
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

from exomem import (
    commands,
    dataset_values,
    embeddings,
    lexstore,
    preserve,
    readiness,
    request_budget,
    writer_lease,
)
from exomem import find as find_module
from exomem.governance import artifact_census, egress
from exomem.governance.principal import owner_principal, request_scope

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


def _refused(vault: Path, seconds: float) -> tuple[find_module.RetrievalIndexWarming, request_budget.RequestBudget, float]:
    """The refusal of an ask_memory call on a `seconds` budget, as `_ask` runs it."""
    budget = request_budget.RequestBudget(seconds=seconds)
    token = request_budget.set_current(budget)
    started = time.monotonic()
    try:
        with pytest.raises(find_module.RetrievalIndexWarming) as refused:
            writer_lease.invoke_command(ASK, vault, query=QUERY)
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
    assert refusal.code == "RETRIEVAL_INDEX_WARMING" and "retry" in refusal.message
    assert "bm25" in budget.truncated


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
    assert refusal.code == "RETRIEVAL_INDEX_WARMING"
    assert "recall_projection" in budget.truncated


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
    monkeypatch.setenv("EXOMEM_DISABLE_EMBEDDINGS", "1")
    for number in range(8):
        profile = {"supplier": {"name": f"Quarrow Haulage {number}", "bank": {"account": f"QH-4471-{number:04d}"}}}
        preserve.preserve_stream(
            managed_vault, scope="Test", category="exports", filename=f"supplier-{number}.json",
            stream=io.BytesIO(json.dumps(profile).encode()),
        )
    monkeypatch.delenv("EXOMEM_DISABLE_EMBEDDINGS")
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
    assert result["notice"]
    assert 0 < len(reads) < 8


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


def test_a_slow_census_walk_stops_at_the_deadline_and_withholds_what_it_could_not_check(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a governed vault, the reference gate checks a reply's text against a census of the vault's files.
    A service that has just started has no published census, so the gate walked the whole vault on the
    request thread with no deadline, even for a refusal while recall warms. The walk now stops at the
    deadline, and the gate withholds the text it could not check rather than release it unchecked."""
    write_scope(managed_vault)
    write_rule(managed_vault, ceiling=0)
    artifact_census.clear()
    listing = artifact_census._list_directory

    def cold_listing(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        time.sleep(SLOW_SECONDS / 40)
        return listing(*args, **kwargs)

    monkeypatch.setattr(artifact_census, "_list_directory", cold_listing)
    readiness.begin_warm()  # The service has just started: recall refuses while it warms.

    refusal, budget, elapsed = _refused(managed_vault, BUDGET_SECONDS)

    _ends_within(budget, elapsed)
    assert egress.ARTIFACT_GATE_STAGE in budget.truncated
    assert refusal.code == "RETRIEVAL_INDEX_WARMING" and refusal.message == egress.WITHHELD_REFERENCE


@pytest.mark.parametrize("command", [ASK, FIND], ids=lambda command: command.name)  # Each shapes its own reply.
def test_a_reference_check_cut_at_the_deadline_is_named_in_the_reply(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch, command: commands.Command
) -> None:
    """The reference gate runs after the search has built its reply. When the deadline cut the gate's
    census walk, the gate withheld the text it could not check and the reply gave no reason, so the
    owner read the gaps as policy. The reply's budget now names the gate, and ask_memory says in words
    that part of the search was skipped for time."""
    write_scope(managed_vault)
    write_rule(managed_vault, ceiling=0)
    with request_scope(owner_principal()):
        _ask(managed_vault, None, command=command)
        artifact_census.clear()
        listing = artifact_census._list_directory

        def cold_listing(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            time.sleep(SLOW_SECONDS / 40)
            return listing(*args, **kwargs)

        monkeypatch.setattr(artifact_census, "_list_directory", cold_listing)
        # The timings are text the gate must check, and the owner's hits pass without the census.
        reply, budget, elapsed = _ask(managed_vault, BUDGET_SECONDS, command=command, include_timings=True)

    _ends_within(budget, elapsed)
    assert reply["hits"] and egress.WITHHELD_REFERENCE in json.dumps(reply["timings"])
    assert reply["budget"]["truncated"] == [egress.ARTIFACT_GATE_STAGE]
    if command is ASK:
        assert "time limit" in reply["notice"]
