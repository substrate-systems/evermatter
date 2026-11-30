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

ASK = next(command for command in commands.PRODUCT_COMMANDS if command.name == "ask_memory")
QUERY = "metabolism"
#: The budget of each measured call. Each injected wait alone outlasts it and the delivery reserve.
BUDGET_SECONDS = 2.0
SLOW_SECONDS = 12.0


def _ask(vault: Path, seconds: float | None, **arguments) -> tuple[object, request_budget.RequestBudget | None, float]:
    """ask_memory through the dispatcher, as the service runs it, on a `seconds` budget or none."""
    budget = None if seconds is None else request_budget.RequestBudget(seconds=seconds)
    token = request_budget.set_current(budget)
    started = time.monotonic()
    try:
        result = writer_lease.invoke_command(ASK, vault, **{"query": QUERY, **arguments})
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


def test_a_cold_unit_matrix_loads_in_the_background_and_the_reply_says_it_is_warming(
    managed_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A managed service's request loaded the whole semantic-unit matrix on its own thread, which a cold
    disk stretched past the deadline. The corpus matrix already loaded in the background; the unit matrix
    now does too, and the reply says recall is warming until the load lands."""
    _ask(managed_vault, None, result_level="mixed")
    index = embeddings.get_embedding_index(managed_vault)
    index.unload_cache()
    index.all_vectors()  # Only the unit matrix is cold, as after an idle reap of it.
    full_load = index._load_unit_rows
    holding = threading.Event()
    holding.set()

    def cold_load(*args):  # noqa: ANN002, ANN202
        deadline = time.monotonic() + SLOW_SECONDS
        while holding.is_set() and time.monotonic() < deadline:
            time.sleep(0.05)
        return full_load(*args)

    monkeypatch.setattr(index, "_load_unit_rows", cold_load)
    try:
        result, budget, elapsed = _ask(managed_vault, BUDGET_SECONDS, result_level="mixed")
        _ends_within(budget, elapsed)
        assert result["notice"]
    finally:
        holding.clear()
    loader = index._unit_load
    assert loader is not None, "no background load started"
    loader.join(30)

    after, _budget, _elapsed = _ask(managed_vault, BUDGET_SECONDS * 5, result_level="mixed")
    assert index._unit_cache is not None and not after.get("notice")
