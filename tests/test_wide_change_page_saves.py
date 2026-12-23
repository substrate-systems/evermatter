"""A commit that changes many pages does not hold the page saves behind it until a whole rebuild ends.

The commit's hook runs on the store thread, so it leaves a wide change to a thread that holds no save.
"""

from __future__ import annotations

import threading

import pytest
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401  (the fixture that `stored` builds on)
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import call, commit, store_rows, store_thread, worker_writes

from evermatter import semantic_contract
from evermatter.vault_store import write

NOTES = "Knowledge Base/Notes"
HUB = f"{NOTES}/Tide hub.md"
LINKING = semantic_contract._PAGE_DELTA_LIMIT + 6
SAVE = {
    "title": "Harbour log", "status": "draft", "summary": "The harbour log is present.",
    "content": "## Observations\n\n- [finding] The harbour log names [[Tide hub]].\n",
    "idempotency_key": "harbour-log",
}


def note(title, text):
    return f"---\ntitle: {title}\ntype: insight\nstatus: active\n---\n# {title}\n\n{text}\n".encode()


def linking_pages(count=LINKING):
    return (
        write.PagePut(HUB, note("Tide hub", "The page that the others name.")),
        *(write.PagePut(f"{NOTES}/Tide {number}.md", note(f"Tide {number}", "It follows [[Tide hub]]."))
          for number in range(count)),
    )


@pytest.fixture
def held_builder(stored, monkeypatch):  # noqa: F811
    """A served vault whose corpus is resident, and whose next whole build waits until the test ends."""
    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    finish, held, build = threading.Event(), [], semantic_contract.collect_store_corpus

    def hold(root):
        if armed:
            held.append(root)
            finish.wait(60)
        return build(root)

    armed = []
    monkeypatch.setattr(semantic_contract, "collect_store_corpus", hold)
    with store_thread(stored):
        try:
            commit(stored, puts=linking_pages())
            _until(lambda: HUB in resident_pages(stored), seconds=30)
            armed.append(True)
            yield held
        finally:
            finish.set()


def resident_pages(root):
    entry = semantic_contract._CORPUS_CONTEXT_CACHE.get(semantic_contract._corpus_cache_key(root))
    return () if entry is None else entry[1].pages


def test_a_page_save_lands_after_a_rename_that_rewrites_many_linking_pages(stored, held_builder):  # noqa: F811
    """Defect that this guards: a rename rewrote more pages than one commit's hook derives. Every page save
    was then refused as warming until a rebuild of the whole vault ended."""
    renamed = call(
        stored, "manage_memory_file", operation="move", old_path=HUB, new_path=f"{NOTES}/Tide centre.md",
        idempotency_key="rename-the-hub",
    )
    assert renamed
    rewritten = store_rows(stored, "SELECT count(*) FROM store_pages WHERE body LIKE '%[[Tide centre%'")
    print(rewritten, held_builder)
    saved = call(stored, "remember", **{**SAVE, "content": SAVE["content"].replace("hub", "centre")})
    assert saved["path"]
