"""A commit that changes many pages does not hold the page saves behind it until a whole rebuild ends.

The commit's hook runs on the store thread, so it leaves a wide change to a thread that holds no save: the
background builder, or the request of the first save that the store thread refuses. The test that an advance by
a wide change equals a build from nothing is in ``test_vault_store_resident_corpus``.
"""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401  (the fixture that `stored` builds on)
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import call, commit, derived, store_rows, store_thread, worker_writes

from evermatter import cli_ops, command_surface, find, mutation_journal, semantic_contract
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime
from evermatter.vault_store import derivation, write

NOTES = "Knowledge Base/Notes"
HUB = f"{NOTES}/Tide hub.md"
LINKING = semantic_contract._PAGE_DELTA_LIMIT + 6
REREADING = "Memory is re-reading the notes after a change."


def note(title, text):
    return f"---\ntitle: {title}\ntype: insight\nstatus: active\n---\n# {title}\n\n{text}\n".encode()


def tides(text):
    return tuple(write.PagePut(f"{NOTES}/Tide {number}.md", note(f"Tide {number}", text)) for number in range(LINKING))


def buoys(text):
    return tuple(write.PagePut(f"{NOTES}/Buoy {number}.md", note(f"Buoy {number}", text)) for number in range(LINKING))


def save(root, name="Harbour log"):
    return call(
        root, "remember", title=name, status="draft", summary=f"{name} is present.",
        content=f"## Observations\n\n- [finding] {name} stands on its own.\n", idempotency_key=name,
    )


def resident(root):
    entry = semantic_contract._CORPUS_CONTEXT_CACHE.get(semantic_contract._corpus_cache_key(root))
    return None if entry is None else entry[1]


def at_log_end(root):
    census = semantic_contract.cached_corpus_census(root)
    return census is not None and semantic_contract._store_census_point(census) == (
        store_rows(root, "SELECT max(seq) FROM store_audit")[0][0])


def hooks_end(root):
    """Wait until the store thread has derived every row and run the last commit's hook. Each batch of rows
    asks for the builder again, so a build that ends earlier is asked again and shows no lost request."""
    server = runtime._server(root.resolve())

    def idle():
        return derivation.owed_in(server.root) is None

    derived(root)
    _until(lambda: idle() and server.call(lambda: None) is None and idle(), seconds=30)


@pytest.fixture
def served(stored, monkeypatch):  # noqa: F811
    """A served vault with a resident corpus: a hub, the pages that name it, and as many that do not. From
    then on ``builds`` holds the whole builds that started, and each waits until ``finish`` is set."""
    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    builds, finish, build = [], threading.Event(), semantic_contract.collect_store_corpus
    with store_thread(stored):
        commit(stored, puts=(write.PagePut(HUB, note("Tide hub", "The page that the others name.")),
                             *tides("It follows [[Tide hub]]."), *buoys("It marks the channel.")))
        _until(lambda: resident(stored) is not None and HUB in resident(stored).pages, seconds=30)
        assert find.await_recall_resolver_warm(), "the builder still runs, so it could take a test's change"

        def held(root):
            builds.append(root)
            finish.wait(60)
            return build(root)

        monkeypatch.setattr(semantic_contract, "collect_store_corpus", held)
        try:
            yield SimpleNamespace(root=stored, builds=builds, finish=finish)
        finally:
            finish.set()


@pytest.fixture
def no_builder(served, monkeypatch):
    """The served vault while the background builder gets no turn, so only a request can advance the corpus."""
    monkeypatch.setattr(runtime, "request_corpus_warm", lambda root: False)
    return served


@pytest.mark.parametrize("builder", ["served", "no_builder"])
def test_a_page_save_lands_after_a_rename_that_rewrites_many_linking_pages(request, builder):
    """Defect that this guards: a rename rewrote more pages than one commit's hook derives. Every page save
    was then refused as warming until a rebuild of the whole vault ended."""
    vault_served = request.getfixturevalue(builder)
    root = vault_served.root
    call(root, "manage_memory_file", operation="move", old_path=HUB, new_path=f"{NOTES}/Tide centre.md",
         idempotency_key="rename-the-hub")
    [(rewritten,)] = store_rows(root, "SELECT count(*) FROM store_pages WHERE body LIKE '%[[Tide centre]]%'")
    assert rewritten > semantic_contract._PAGE_DELTA_LIMIT, "the hook derives this change, so this proved nothing"

    path = save(root)["path"]

    # The store thread takes the save's own change on the turn after the commit, so it can come after the reply.
    _until(lambda: at_log_end(root), seconds=10)
    assert path in resident(root).pages and f"{NOTES}/Tide centre.md" in resident(root).pages
    assert not vault_served.builds, "the save waited for a rebuild of the whole vault"


@pytest.mark.parametrize("step", ["collect_store_corpus", "publish_store_corpus"])
def test_a_wide_change_during_a_background_build_reaches_the_corpus_by_itself(served, monkeypatch, step):
    """Defect that this guards: the commit's request for the builder joined a pass that had read before the
    commit. The pass ended behind, and nothing derived the change until the next save or read. The commit lands
    when the pass has read the pages, or when it is about to end."""
    root, read, commits_done, run = served.root, threading.Event(), threading.Event(), getattr(semantic_contract, step)
    request, asked = runtime.request_corpus_warm, []

    def hold_once_read(root):
        done = run(root)
        read.set()
        assert commits_done.wait(60)
        return done

    def seen(root):
        asked.append(root)
        return request(root)

    served.finish.set()
    semantic_contract.evict_corpus_context(root)
    monkeypatch.setattr(semantic_contract, step, hold_once_read)
    assert request(root) and read.wait(30)
    monkeypatch.setattr(runtime, "request_corpus_warm", seen)
    commit(root, puts=tides("It leads [[Tide hub]]."))
    hooks_end(root)
    assert asked, "the hook derived this change, so this proved nothing"
    commits_done.set()

    _until(lambda: at_log_end(root), seconds=10)
    assert len(served.builds) == 1, "the change took a second whole build"


def test_a_change_to_most_of_the_vault_during_another_warms_build_reaches_the_corpus_by_itself(served, monkeypatch):
    """The builder that the commit asks for finds the build of another warm under way. That build ends behind the
    commit, so the builder must look again after it."""
    root, read, commits_done, joined = served.root, threading.Event(), threading.Event(), threading.Event()
    collect, claim = semantic_contract.collect_store_corpus, semantic_contract._claim_corpus_context_flight

    def hold_once_read(root):
        built = collect(root)
        read.set()
        assert commits_done.wait(60)
        return built

    def seen(*arguments):
        flight, owned = claim(*arguments)
        if not owned:
            joined.set()
        return flight, owned

    served.finish.set()
    semantic_contract.evict_corpus_context(root)
    monkeypatch.setattr(semantic_contract, "collect_store_corpus", hold_once_read)
    monkeypatch.setattr(semantic_contract, "_claim_corpus_context_flight", seen)
    other = threading.Thread(target=semantic_contract.warm_corpus_context, args=(root,))
    other.start()
    try:
        assert read.wait(30)
        commit(root, puts=(*tides("It leads [[Tide hub]]."), *buoys("It marks [[Tide hub]].")))
        assert joined.wait(30)
        hooks_end(root)
    finally:
        commits_done.set()
        other.join(30)

    _until(lambda: at_log_end(root), seconds=10)


def test_a_commit_whose_hook_fails_wakes_the_builder(served, monkeypatch):
    """Defect that this guards: only a hook that declined a change asked for the builder. One that raised left the
    corpus behind until the next hook, save or read. Here every hook raises, so none can take the change later."""
    root, advance, raised = served.root, semantic_contract.advance_corpus_to_audit_point, []

    def broken_hook(root, *, for_reader=False, named=()):
        if runtime.on_store_thread(root):
            raised.append(named)
            raise sqlite3.OperationalError("database is locked")
        return advance(root, for_reader=for_reader, named=named)

    monkeypatch.setattr(semantic_contract, "advance_corpus_to_audit_point", broken_hook)
    page = f"{NOTES}/Harbour bell.md"
    commit(root, puts=(write.PagePut(page, note("Harbour bell", "It rings in fog.")),))

    _until(lambda: at_log_end(root), seconds=10)
    assert raised and page in resident(root).pages and not served.builds


def test_a_builder_whose_advance_fails_builds(served, monkeypatch):
    root, advance = served.root, semantic_contract.advance_corpus_to_audit_point

    def broken(root, *, for_reader=False, named=()):
        if for_reader:
            raise sqlite3.OperationalError("database is locked")
        return advance(root, named=named)

    served.finish.set()
    monkeypatch.setattr(semantic_contract, "advance_corpus_to_audit_point", broken)
    commit(root, puts=tides("It leads [[Tide hub]]."))

    _until(lambda: at_log_end(root), seconds=10)
    assert len(served.builds) == 1


def test_saves_that_wait_together_derive_a_wide_change_once(no_builder, monkeypatch):
    """Defect that this guards: each waiting save derives the same change, so their work multiplies."""
    root, both_refused, wide = no_builder.root, threading.Barrier(2), []
    advance, reconcile = semantic_contract.advance_corpus_to_audit_point, semantic_contract._reconcile_markdown_delta

    def advance_together(root, *, for_reader=False, named=()):
        if for_reader and not runtime.on_store_thread(root):
            both_refused.wait(30)
        return advance(root, for_reader=for_reader, named=named)

    def counted(root, context, changed, **options):
        wide.append(len(changed) > semantic_contract._PAGE_DELTA_LIMIT)
        return reconcile(root, context, changed, **options)

    commit(root, puts=tides("It leads [[Tide hub]]."))
    monkeypatch.setattr(semantic_contract, "advance_corpus_to_audit_point", advance_together)
    monkeypatch.setattr(semantic_contract, "_reconcile_markdown_delta", counted)
    with ThreadPoolExecutor(2) as pool:
        saved = [pool.submit(save, root, name) for name in ("Harbour log", "Pilot log")]
        assert all(result.result(60)["path"] for result in saved)

    assert wide.count(True) == 1


def test_a_save_that_cannot_wait_for_a_wide_change_is_refused_inside_its_wait(no_builder, monkeypatch):
    """The wait for a thread that already derives the change ends at the save's own deadline, and the same
    save lands afterwards."""
    root, deriving, derived = no_builder.root, threading.Event(), threading.Event()

    def derive():
        with semantic_contract._CORPUS_CONTEXT_UPDATE_LOCK:
            deriving.set()
            derived.wait(60)

    commit(root, puts=tides("It leads [[Tide hub]]."))
    other = threading.Thread(target=derive)
    other.start()
    try:
        assert deriving.wait(10)
        monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "1")
        with pytest.raises(OpError) as refused:
            save(root)
        assert (refused.value.code, refused.value.details["committed"]) == ("MUTATION_WARMING", False)
    finally:
        derived.set()
        other.join(10)
    monkeypatch.delenv("EVERMATTER_CAPTURE_WAIT_SECONDS")
    assert save(root)["path"]


def test_a_change_to_most_of_the_vault_is_refused_at_once_with_its_reason(served):
    """A change to most of the vault still takes a rebuild. The save does not wait for it, and its refusal does
    not say that memory is starting up, because nothing started."""
    root = served.root
    commit(root, puts=(*tides("It leads [[Tide hub]]."), *buoys("It marks [[Tide hub]].")))
    _until(lambda: served.builds, seconds=30)

    with pytest.raises(OpError) as refused:
        save(root)

    assert not served.finish.is_set()
    error = refused.value
    assert (error.code, error.details["status"], error.details["committed"]) == ("MUTATION_WARMING", "retryable", False)
    told = command_surface.agent_refusal_result(cli_ops.public_refusal(error), error, "remember", {}, (), write=True)
    assert told["error"]["message"].startswith(f"Not saved: {REREADING} Try again in about ")
    assert told["error"]["retry"]["after_s"] == 1
    assert not mutation_journal.claim_refusal(error), "a seam that passes this refusal on would record it again"
    served.finish.set()
    _until(lambda: at_log_end(root), seconds=30)
    assert save(root)["path"]


def test_a_save_before_the_first_build_is_told_that_memory_is_starting_up(no_builder):
    root = no_builder.root
    semantic_contract.evict_corpus_context(root)

    with pytest.raises(OpError) as refused:
        save(root)

    error = refused.value
    told = command_surface.agent_refusal_result(cli_ops.public_refusal(error), error, "remember", {}, (), write=True)
    assert (error.code, told["error"]["message"].split(" Try ")[0]) == (
        "MUTATION_WARMING", "Not saved: Memory is still starting up.",
    )
