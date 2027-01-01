"""A title read under the connector budget uses the existing resolver or its publisher."""

from __future__ import annotations

import asyncio
import base64
import sqlite3
import threading
import time
from contextlib import closing, contextmanager

import pytest
from _public_call import public_call
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import (
    ALPHA,
    build_indexes,
    migrate_apply,
    vault,  # noqa: F401  (the fixture that `stored` builds on)
)
from test_vault_store_read_write import writer  # noqa: F401
from test_vault_store_served import store_thread

from evermatter import (
    commands,
    find,
    freshness,
    lexstore,
    memory_refs,
    page_ids,
    page_names,
    read_door,
    request_budget,
    semantic_contract,
)
from evermatter import server as server_module
from evermatter import vault as vault_module
from evermatter.vault_store import derivation, write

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


@pytest.fixture
def server_env(monkeypatch):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)


@pytest.fixture
def titles_behind(monkeypatch, server_env):
    """The title index never gets ready: a call that waits for it is refused, and one that borrows it gets none."""
    def behind(_root, *, wait_for_build=True):
        if wait_for_build:
            raise page_names.PageTitlesWarming()

    monkeypatch.setattr(page_names, "_default_resolver", behind)


def ask(tool: str, arguments: dict) -> dict:
    """One reply of the MCP server, which binds the request budget as a connector's call does."""
    async def run():
        async with Client(server_module.build_server(require_auth=False)) as client:
            return await client.call_tool(*public_call(tool, arguments), raise_on_error=False)

    return asyncio.run(run()).structured_content


@pytest.mark.parametrize("mode", ["vault", "stored"])
def test_a_search_hit_opens_by_its_id_while_the_titles_are_behind(mode, request, titles_behind):
    """Defect this guards: the hit of a page that holds no id of its own names it by an id alone, and
    opening that id waited for the title index, so the page could not be opened until titles were ready."""
    root = request.getfixturevalue(mode)
    found = ask("search_memory", {"query": "lighthouse keeper logs the tide"})
    hit = next((hit for hit in found["result"]["hits"] if hit["title"] == "Alpha"), None)
    assert hit is not None, found
    assert "path" not in hit and "ref" not in hit, "the case is a hit that only its id names"
    assert hit["id"].startswith(page_ids.id_head(None, ALPHA))

    read = ask("read_page", {"page": hit["id"]})

    assert "logs the tide" in read.get("body", ""), read
    with under_budget():
        assert commands.op_read_memory(root, path=hit["id"])["path"] == ALPHA


def cold(request, mode: str, **pages: str):
    """The vault of `mode` with more pages, and no title index built yet."""
    root = request.getfixturevalue("vault")
    for rel, text in pages.items():
        (root / rel).write_text(text, encoding="utf-8")
    if pages:
        build_indexes(root)
        lexstore.search_bm25(root, "lighthouse", 3, scope="vault", repair=True)
    if mode == "stored":
        assert migrate_apply(root) == 0
    find.clear_cache()
    return root


def read_when_titles_are_ready(page: str) -> dict:
    """The reply of `read_page` once it no longer says to retry, as a client that follows it gets."""
    deadline = time.monotonic() + 120
    while True:
        read = ask("read_page", {"page": page})
        if read.get("error", {}).get("code") != "RETRIEVAL_INDEX_WARMING":
            return read
        assert time.monotonic() < deadline, "no retry was ever answered"
        time.sleep(0.2)


@pytest.mark.parametrize("mode", ["vault", "stored"])
def test_an_id_that_no_row_names_is_not_found_only_once_the_titles_are_ready(
    mode, request, server_env, builds, held, monkeypatch
):
    """Defect this guards: such an id answered NOT_FOUND before anything had looked outside the managed folder."""
    cold(request, mode)
    monkeypatch.setattr(page_names, "_TITLES_BUILD_WAIT_SECONDS", 0.2)
    unknown = page_ids.page_id(None, "Knowledge Base/Notes/No such page.md", "0" * 64)
    with monkeypatch.context() as patch:
        # No resident corpus stands in for the index whose build is held.
        patch.setattr(semantic_contract, "current_store_writer_resolver", lambda *_args, **_kwargs: None)
        patch.setattr(semantic_contract, "corpus_context_cache_enabled", lambda: False)
        held.clear()
        assert ask("read_page", {"page": unknown})["error"]["code"] == "RETRIEVAL_INDEX_WARMING"
        held.set()

        assert read_when_titles_are_ready(unknown)["error"]["code"] == "NOT_FOUND"


@pytest.mark.parametrize("mode", ["vault", "stored"])
def test_a_hit_outside_the_managed_folder_opens_by_its_id_in_a_cold_process(mode, request, server_env):
    """Defect this guards: such a page has no identity row, and its id answered NOT_FOUND for good, because the
    read neither waited for the title index nor started its build."""
    cold(request, mode, **{"Harbour list.md": "# Harbour list\n\nThe breakwater needs paint.\n"})
    found = ask("search_memory", {"query": "breakwater needs paint", "options": {"scope": "vault"}})
    hit = next((hit for hit in found["result"]["hits"] if hit["title"] == "Harbour list"), None)
    assert hit is not None, found
    assert "path" not in hit and "ref" not in hit, "the case is a hit that only its id names"

    assert "breakwater needs paint" in read_when_titles_are_ready(hit["id"]).get("body", "")


@pytest.mark.parametrize("mode", ["vault", "stored"])
def test_a_title_with_the_shape_of_an_id_opens_its_page_in_a_cold_process(mode, request, server_env):
    """Defect this guards: a page titled so answered NOT_FOUND for good, since no page has that id."""
    assert page_ids.is_page_id("project.plan")
    page = "---\ntitle: project.plan\ntype: note\n---\n# project.plan\n\nFirst the quay, then the crane.\n"
    cold(request, mode, **{"Knowledge Base/Notes/Order of work.md": page})

    assert "First the quay" in read_when_titles_are_ready("project.plan").get("body", "")


def test_a_stored_id_wins_over_a_page_whose_path_has_the_same_head(vault):  # noqa: F811
    """Defect this guards: file mode opened the page whose path hashes to the head, store mode the page with the id."""
    head = page_ids.id_head(None, ALPHA)
    digits = base64.b32decode((head + "a").upper()).hex()
    stored_id = f"{digits[:8]}-{digits[8:]}00-4000-8000-000000000000"
    assert page_ids.id_head(stored_id, "") == head
    twin = "Knowledge Base/Notes/Same head.md"
    text = f"---\ntitle: Same head\ntype: note\nexomem_id: {stored_id}\n---\n# Same head\n"
    (vault / twin).write_text(text, encoding="utf-8")
    memory_refs.ReferenceIndex(vault).rebuild_all()

    assert memory_refs.paths_by_path_head(vault, head) == (ALPHA,)
    assert page_names.resolve_page(vault, f"{head}.aaaa") == twin


def test_a_page_that_waits_for_its_rows_opens_by_the_id_of_its_path(stored, writer, titles_behind, monkeypatch):  # noqa: F811
    """Defect this guards: a page saved a moment ago without an id has no identity row yet, so its id named nothing."""
    fresh = "Knowledge Base/Notes/Fresh page.md"
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
            write.PagePut(fresh, b"---\ntitle: Fresh page\ntype: note\n---\n# Fresh page\n"),
        )))

    head = page_ids.id_head(None, fresh)
    assert memory_refs.paths_by_path_head(stored, head) == (fresh,)
    with under_budget():
        assert page_names.resolve_page(stored, page_ids.page_id(None, fresh, "0" * 64)) == fresh
    # A longer queue than one read may hash: the id takes the way of a miss.
    monkeypatch.setattr(derivation, "UNDERIVED_CAP", 0)
    assert memory_refs.paths_by_path_head(stored, head) == ()


def test_rows_of_an_older_release_keep_their_id_and_a_writer_indexes_them():
    """Defect this guards: rows that a release without the path heads wrote named no page, or every lookup of one
    read all of them for good."""
    head = page_ids.id_head(None, ALPHA)
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE identities(path TEXT PRIMARY KEY, exomem_id TEXT, raw_id TEXT NOT NULL, "
                     "source_hash TEXT NOT NULL, status TEXT NOT NULL)")
        conn.execute("INSERT INTO identities VALUES (?, NULL, '', '', 'missing')", (ALPHA,))
        assert memory_refs._paths_headed(conn, head) == [ALPHA], "before a writer opened the file"
        memory_refs.create_identity_schema(conn)
        assert memory_refs._paths_headed(conn, head) == [ALPHA], "beside rows without a head"
        memory_refs.fill_path_heads(conn)
        assert memory_refs._paths_headed(conn, head) == [ALPHA]
        assert conn.execute("SELECT path FROM identities WHERE path_head IS NULL").fetchall() == []
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        memory_refs._paths_headed(conn, head)
        conn.set_trace_callback(None)
        for statement in statements:
            plan = " ".join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {statement}"))
            assert "SEARCH" in plan and "SCAN" not in plan, (statement, plan)

        # The move of a release without the column.
        conn.execute("UPDATE identities SET path = 'Moved.md'")
        assert memory_refs._paths_headed(conn, head) == [], "the id of the old path opened the moved page"
