"""A title read under the connector budget uses the existing resolver or its publisher."""

from __future__ import annotations

import threading
from contextlib import contextmanager

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import (
    ALPHA,
    migrate_apply,
    vault,  # noqa: F401  (the fixture that `stored` builds on)
)
from test_vault_store_served import store_thread

from evermatter import (
    commands,
    find,
    freshness,
    page_ids,
    page_names,
    read_door,
    request_budget,
    semantic_contract,
)
from evermatter import vault as vault_module

#: The thread that `find` runs its one background build of the shared title resolver on.
BACKGROUND_BUILD = "exomem-query-resolver-warm"


@pytest.fixture
def stored(vault):  # noqa: F811
    """The migration suite's vault, in store mode, with no title resolver built yet."""
    assert migrate_apply(vault) == 0
    find.clear_cache()
    return vault


@pytest.fixture
def held():
    """A gate that each background build of the title resolver waits on; set, it lets them run."""
    gate = threading.Event()
    gate.set()
    yield gate
    gate.set()


@pytest.fixture
def builds(monkeypatch, held):
    """The name of the thread of every title resolver built from the vault's pages, in order."""
    threads: list[str] = []
    build = vault_module.WikilinkResolver._build

    def counting(self):
        threads.append(threading.current_thread().name)
        if threading.current_thread().name == BACKGROUND_BUILD:
            assert held.wait(30), "the test never let the background build run"
        build(self)

    monkeypatch.setattr(vault_module.WikilinkResolver, "_build", counting)
    return threads


@contextmanager
def under_budget(seconds: float = request_budget.MCP_REQUEST_BUDGET_SECONDS):
    """Run as an MCP call runs: with a request budget bound and no read checkpoint."""
    budget = request_budget.RequestBudget(seconds=seconds)
    token = request_budget.set_current(budget)
    try:
        yield budget
    finally:
        request_budget.reset_current(token)


def test_a_cold_title_read_under_a_budget_waits_for_the_background_build_and_builds_none(
    vault, builds  # noqa: F811
):
    """Defect this guards: a read that named its page by title built the whole-vault title resolver
    inside the request, so it and the reads queued behind it ran far past their budget. The request
    waits briefly for the one background build instead, which runs although the suite turns the
    optional warm threads off."""
    with under_budget():
        read = commands.op_read_memory(vault, path="Alpha")

    assert read["path"] == ALPHA
    assert builds == [BACKGROUND_BUILD], "the request built the titles on its own thread"


def test_a_title_read_refuses_with_a_retry_when_the_build_outlasts_its_wait(
    vault, builds, held, monkeypatch  # noqa: F811
):
    """Defect this guards: a request that waited out a long build answered nothing within its budget.
    It refuses with a retry instead, and the retry after the build reads the page."""
    monkeypatch.setattr(page_names, "_TITLES_BUILD_WAIT_SECONDS", 0.2)
    held.clear()

    with under_budget() as budget, pytest.raises(page_names.PageTitlesWarming) as refused:
        commands.op_read_memory(vault, path="Alpha")

    assert refused.value.code == "RETRIEVAL_INDEX_WARMING"
    assert refused.value.details["site"] == "page_names"
    # The agent is told to retry or name the page by path, not to "retry the exact recall".
    assert "path or id" in refused.value.remediation
    assert refused.value.details["retry_after_ms"] > 0
    assert budget.remaining() > 0, "the refusal came after the request's deadline"
    held.set()
    assert find.await_recall_resolver_warm()

    with under_budget():
        retried = commands.op_read_memory(vault, path="Alpha")

    assert retried["path"] == ALPHA
    assert builds == [BACKGROUND_BUILD], "the request built the titles, or the retry built them again"


def test_a_title_read_whose_deadline_passes_in_the_lookup_refuses_and_names_the_stage(
    stored, builds
):
    """Defect this guards: the deadline stop of a lookup is a BaseException, which the MCP middleware
    re-raises for a call that bound no checkpoint, so the read failed with no answer to retry."""
    with (
        under_budget(request_budget.DELIVERY_RESERVE_SECONDS) as budget,
        pytest.raises(page_names.PageLookupDeadline) as refused,
    ):
        commands.op_read_memory(stored, path="Alpha")

    assert refused.value.details["status"] == "temporarily_unavailable"
    assert refused.value.details["retry_after_ms"] > 0
    assert "read_memory.page_lookup" in budget.truncated
    assert builds == []


def test_a_late_recall_returns_its_packet_when_a_conversation_hint_cannot_be_resolved(
    vault, builds  # noqa: F811
):
    """Defect this guards: a hint the lookup had no time left to resolve refused the whole recall with
    RETRIEVAL_INDEX_WARMING. A hint that does not resolve is still a hint: recall answers without it."""
    with under_budget(request_budget.DELIVERY_RESERVE_SECONDS - 1):
        packet = commands.op_activate_context(
            vault, turn="What do I know about the lighthouse?", conversation={"refs": ["Alpha"]}
        )

    assert "error" not in packet
    assert builds == []


def test_a_recall_with_twelve_unresolved_hints_waits_once_for_the_title_build(
    vault, builds, held, monkeypatch  # noqa: F811
):
    """Defect this guards: each unresolved conversation hint waited again on the same title
    build, so twelve hints held a recall for twelve waits. The first answer of warming ends the
    waiting for the rest of the request, which still returns its packet."""
    monkeypatch.setattr(page_names, "_TITLES_BUILD_WAIT_SECONDS", 0.2)
    held.clear()
    waits: list[float] = []
    wait_for_build = find.await_query_resolver_build

    def counting(root, seconds):
        waits.append(seconds)
        return wait_for_build(root, seconds)

    monkeypatch.setattr(find, "await_query_resolver_build", counting)

    with under_budget():
        packet = commands.op_activate_context(
            vault,
            turn="What do I know about the lighthouse?",
            conversation={"refs": [f"Unnamed title {number}" for number in range(12)]},
        )

    assert "error" not in packet
    assert len(waits) == 1, "a hint waited on the title build after the first answered warming"


@pytest.mark.parametrize("cold", [True, False])
def test_a_hint_that_only_the_missing_list_of_titles_would_find_leaves_a_mark(
    vault, builds, held, monkeypatch, cold  # noqa: F811
):
    """Without the mark the read door's shadow blames the engine for a page that only it could look up."""
    monkeypatch.setattr(page_names, "_TITLES_BUILD_WAIT_SECONDS", 0.2 if cold else 30)
    if cold:
        held.clear()
    marks: list[str] = []
    token = read_door._LEFT.set(marks)
    try:
        with under_budget():
            found = page_names.resolve_hints(vault, ["Alpha"])
    finally:
        read_door._LEFT.reset(token)
    assert (found, marks) == ((("Alpha",), [read_door.mark({"kind": read_door.COLD_LEADS})]) if cold else ((ALPHA,), []))


def test_a_later_legacy_page_id_uses_the_resolver_published_after_the_first_hint(
    vault, builds, held, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(page_names, "_TITLES_BUILD_WAIT_SECONDS", 0.2)
    freshness.seed(vault, "vault", [
        (str(path), freshness.stat_signature(path)) for path in vault_module.walk_vault_md(vault)
    ])
    legacy_id = page_ids.page_id(None, ALPHA, "0" * 64)
    held.clear()

    def hints():
        yield "Alpha"
        held.set()
        assert find.await_recall_resolver_warm()
        yield legacy_id

    with under_budget():
        assert page_names.resolve_hints(vault, hints()) == ("Alpha", ALPHA)
    assert builds == [BACKGROUND_BUILD]


def test_a_cold_store_title_read_joins_the_existing_corpus_warm(stored, builds, held, monkeypatch):
    monkeypatch.setattr(semantic_contract, "corpus_context_cache_enabled", lambda: True)
    entered = threading.Event()
    collect = semantic_contract.collect_store_corpus

    def blocked_collect(root):
        entered.set()
        assert held.wait(30)
        return collect(root)

    monkeypatch.setattr(semantic_contract, "collect_store_corpus", blocked_collect)
    monkeypatch.setattr(page_names, "_TITLES_BUILD_WAIT_SECONDS", 0.2)
    held.clear()
    with store_thread(stored):
        try:
            assert entered.wait(10)
            with under_budget(), pytest.raises(page_names.PageTitlesWarming):
                commands.op_read_memory(stored, path="Alpha")
            assert builds == []
        finally:
            held.set()
        assert find.await_recall_resolver_warm()
        with under_budget():
            assert commands.op_read_memory(stored, path="Alpha")["path"] == ALPHA


def test_a_store_without_corpus_caching_can_still_warm_its_titles(stored, builds, monkeypatch):
    monkeypatch.setattr(semantic_contract, "corpus_context_cache_enabled", lambda: False)
    with under_budget():
        assert commands.op_read_memory(stored, path="Alpha")["path"] == ALPHA
    assert builds == [BACKGROUND_BUILD]


def test_repeated_title_build_errors_name_the_worker_in_the_log(vault, monkeypatch, caplog):  # noqa: F811
    def broken(*args, **kwargs):
        raise OSError("private file details")

    monkeypatch.setattr(find, "_get_query_resolver", broken)
    for _ in range(2):
        with under_budget(), pytest.raises(page_names.PageTitlesWarming):
            commands.op_read_memory(vault, path="Alpha")

    named = [m for m in caplog.messages if BACKGROUND_BUILD in m and "OSError" in m]
    assert len(named) == 2
    assert "private file details" not in caplog.text
