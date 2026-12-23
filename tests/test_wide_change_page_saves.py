"""A commit that changes many pages does not hold the page saves behind it until a whole rebuild ends.

The commit's hook runs on the store thread, so it leaves a wide change to a thread that holds no save: the
background builder, or the request of the first save that the store thread refuses. The test that an advance by
a wide change equals a build from nothing is in ``test_vault_store_resident_corpus``.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401  (the fixture that `stored` builds on)
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import call, commit, store_rows, store_thread, worker_writes

from evermatter import cli_ops, command_surface, semantic_contract
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime
from evermatter.vault_store import write

NOTES = "Knowledge Base/Notes"
HUB = f"{NOTES}/Tide hub.md"
LINKING = semantic_contract._PAGE_DELTA_LIMIT + 6
REREADING = "Memory is re-reading the notes after a change that affects many of them."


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

    assert path in resident(root).pages and f"{NOTES}/Tide centre.md" in resident(root).pages
    assert not vault_served.builds, "the save waited for a rebuild of the whole vault"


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
    served.finish.set()
    _until(lambda: semantic_contract._store_census_point(semantic_contract.cached_corpus_census(root))
           == store_rows(root, "SELECT max(seq) FROM store_audit")[0][0], seconds=30)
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
