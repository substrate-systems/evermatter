"""A read that names its page by title never builds the vault's title resolver inside its request.

The vault is the migration suite's generated vault in store mode, read through the command that
`read_page` calls, under the request budget that an MCP call binds. A build of the title resolver
reads every page of the vault under the lock that every other title lookup waits on.
"""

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

from evermatter import commands, find, page_names, request_budget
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
    stored, builds
):
    """Defect this guards: a read that named its page by title built the whole-vault title resolver
    inside the request, so it and the reads queued behind it ran far past their budget. The request
    waits briefly for the one background build instead, which runs although the suite turns the
    optional warm threads off."""
    with under_budget():
        read = commands.op_read_memory(stored, path="Alpha")

    assert read["path"] == ALPHA
    assert builds == [BACKGROUND_BUILD], "the request built the titles on its own thread"


def test_a_title_read_refuses_with_a_retry_when_the_build_outlasts_its_wait(
    stored, builds, held, monkeypatch
):
    """Defect this guards: a request that waited out a long build answered nothing within its budget.
    It refuses with a retry instead, and the retry after the build reads the page."""
    monkeypatch.setattr(page_names, "_TITLES_BUILD_WAIT_SECONDS", 0.2)
    held.clear()

    with under_budget() as budget, pytest.raises(page_names.PageTitlesWarming) as refused:
        commands.op_read_memory(stored, path="Alpha")

    assert refused.value.code == "RETRIEVAL_INDEX_WARMING"
    assert refused.value.details["site"] == "page_names"
    # The agent is told to retry or name the page by path, not to "retry the exact recall".
    assert "path or id" in refused.value.remediation
    assert refused.value.details["retry_after_ms"] > 0
    assert budget.remaining() > 0, "the refusal came after the request's deadline"
    held.set()
    assert find.await_recall_resolver_warm()

    with under_budget():
        retried = commands.op_read_memory(stored, path="Alpha")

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
