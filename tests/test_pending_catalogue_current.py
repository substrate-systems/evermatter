"""Search and the pages that still wait for indexing, above the hydration limit.

Above `pending_recall.PENDING_HYDRATION_LIMIT` a request reads no waiting page, so it cannot serve one
from the saved text.

A waiting page is released to the word lanes when the word index holds the text of its newest save
(OpenSpec change `keep-recall-available-during-pending-recovery`). Vectors, images and graph edges
give it no evidence while it waits. The tests also state what a release must not do: search never serves
a waiting page from an older text, a deleted page, a page's old path, a page that the caller may not see,
or a replaced Source.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

import numpy as np
import pytest
import test_pending_recall_delta as delta
from test_adoption_paging import _stage
from test_deleted_pages_leave_recall import OWNER, PAGES, Served, _freeze, _managed, _recall
from test_deleted_pages_leave_recall import _text as _entry
from test_derived_identifier_egress import _govern, _principal
from test_pending_recall_delta import _lane2_state, managed_runtime  # noqa: F401
from test_recall_integration import _PageReadSentinel

from evermatter import (
    adoption_run,
    commands,
    deferred_index,
    derived_receipts,
    embedding_index,
    embeddings,
    epistemic_graph,
    freshness,
    lexstore,
    pending_recall,
    semantic_index,
    source_corrections,
    writer_lease,
)
from evermatter import (
    find as find_module,
)
from evermatter.governance.principal import library_scope, request_scope
from evermatter.published_admission import Admission

pytestmark = [
    pytest.mark.skipif(not lexstore.fts5_available(), reason="SQLite build lacks FTS5"),
    pytest.mark.usefixtures("managed_runtime"),
]

REL = "Knowledge Base/Notes/harbour.md"
GENERATION = "generation-burst"


@pytest.fixture
def low_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same overflow with three waiting pages in place of more than 512."""
    monkeypatch.setattr(pending_recall, "PENDING_HYDRATION_LIMIT", 2)


def _text(body: str, *, title: str = "Harbour", day: int = 1, identity: str | None = None) -> str:
    return delta._page(title=title, body=body, updated=f"2026-03-{day:02d}", exomem_id=identity)


def _publish(vault: Path, batch_id: str, *changes: tuple[str, str | None, str | None]) -> None:
    delta._publish_change(
        vault, batch_id=batch_id, generation=GENERATION,
        changes=tuple((rel, before, after, None) for rel, before, after in changes),
    )


def _overflow(vault: Path) -> None:
    """More saved pages than the limit wait, and the word index holds none of them."""
    _publish(vault, "batch-burst", *(
        (f"Knowledge Base/Notes/waiting-{index:04d}.md", None,
         _text(f"Waiting page {index:04d}.", title=f"Waiting {index:04d}"))
        for index in range(pending_recall.PENDING_HYDRATION_LIMIT + 1)
    ))


def _index(vault: Path, rel: str, text: str) -> None:
    """Publish one page to the word index only, so its custody keeps waiting."""
    assert lexstore.get_store(vault).upsert_paths([vault / rel]) is True
    assert _indexed_hash(vault, rel) == delta._digest(text)


def _indexed_hash(vault: Path, rel: str) -> str | None:
    return lexstore.get_store(vault).page_content_hashes([rel])[rel]


def _waiting(vault: Path, rel: str) -> int:
    """How many saved versions of `rel` still wait."""
    snapshot = derived_receipts.snapshot_pending_visibility(vault, limit=10_000)
    assert snapshot.outcome == "complete"
    return sum(row.rel_path == rel for batch in snapshot.batches for row in batch.rows)


def _search(vault: Path, query: str, mode: str = "keyword") -> list[str]:
    """A search with no cache, which also proves that the pending pages are above the limit."""
    pending_recall.reset()
    find_module.reset_page_and_result_caches()
    assert pending_recall.overlay(vault).outcome == "degraded"
    # The caller reads no graph edge of the pages that the search releases.
    hits = find_module.find(vault, query=query, scope="kb-only", mode=mode, limit=5, released_out=set())
    return [hit.path for hit in hits]


def test_a_waiting_page_with_its_current_text_indexed_is_found(tmp_path: Path) -> None:
    """Uses the shipped limit."""
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    text = _text("The lighthouse keeper wrote zetaharbour in the log.")
    _publish(tmp_path, "batch-current", (REL, None, text))
    _index(tmp_path, REL, text)
    # Below the limit the page is found, so only the number of waiting pages hides it later.
    assert delta._keyword(tmp_path, "zetaharbour") == [REL]

    _overflow(tmp_path)

    assert _waiting(tmp_path, REL) == 1
    assert _indexed_hash(tmp_path, REL) == delta._digest(text)
    assert _search(tmp_path, "ordinary operations"), "pages that do not wait stay searchable"
    found = {mode: _search(tmp_path, "zetaharbour", mode) for mode in ("keyword", "hybrid")}
    assert found == {"keyword": [REL], "hybrid": [REL]}


def test_a_waiting_page_is_found_while_the_index_checkpoint_stands_still(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """During a whole-catalogue pass the checkpoint is old and the row is exact."""
    monkeypatch.setattr(lexstore, "_schedule_runtime_catalog_repair", lambda *_args, **_kwargs: None)
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    text = _text("The lock keeper noted nustandstill at noon.")
    _publish(tmp_path, "batch-standstill", (REL, None, text))
    owed = tmp_path / "Knowledge Base" / "Notes" / "owed.md"
    owed.write_text(_text("This page has no row yet.", title="Owed"), encoding="utf-8")
    freshness.on_files_changed(tmp_path, changed=[tmp_path / REL, owed])
    _index(tmp_path, REL, text)
    store = lexstore.get_store(tmp_path)

    def lags() -> bool:
        return store.catalog_checkpoint("kb") != freshness.recall_checkpoint(tmp_path, "kb")

    assert lags() and delta._keyword(tmp_path, "nustandstill") == [REL]
    _overflow(tmp_path)
    found = _search(tmp_path, "nustandstill")
    assert lags()
    assert found == [REL]


@pytest.mark.parametrize("mode", ["keyword", "hybrid"])
def test_a_waiting_page_is_not_served_from_an_older_indexed_text(
    tmp_path: Path, low_limit: None, mode: str
) -> None:
    """The danger: the index still holds the text from before the save."""
    old = _text("The ferry leaves at etaoldtide from the shared quay.")
    new = _text("The ferry leaves at etanewtide from the shared quay.", day=2)
    delta._seed_corpus(tmp_path)
    delta._write(tmp_path, REL, old)
    delta._prime(tmp_path)
    assert delta._keyword(tmp_path, "etaoldtide") == [REL]

    _publish(tmp_path, "batch-newer", (REL, old, new))
    _overflow(tmp_path)

    assert _indexed_hash(tmp_path, REL) == delta._digest(old)
    assert _search(tmp_path, "etaoldtide", mode) == []
    assert _search(tmp_path, "shared quay", mode) == []


def test_a_deleted_waiting_page_is_not_served(tmp_path: Path, low_limit: None) -> None:
    text = _text("The anchor winch carries thetadeleted grease.")
    delta._seed_corpus(tmp_path)
    delta._write(tmp_path, REL, text)
    delta._prime(tmp_path)

    _publish(tmp_path, "batch-deleted", (REL, text, None))
    _overflow(tmp_path)

    assert _indexed_hash(tmp_path, REL) == delta._digest(text)
    assert _search(tmp_path, "thetadeleted") == []


def _moved(vault: Path) -> str:
    """Move a page; the word index holds its text at both paths."""
    text = _text("The tide table lists iotamoved for spring.")
    target = "Knowledge Base/Notes/Archive box/harbour.md"
    delta._seed_corpus(vault)
    delta._write(vault, REL, text)
    delta._prime(vault)
    _publish(vault, "batch-moved", (REL, text, None), (target, None, text))
    _index(vault, target, text)
    _overflow(vault)
    assert _indexed_hash(vault, REL) == delta._digest(text)
    return target


def test_a_moved_waiting_page_is_not_served_at_its_old_path(tmp_path: Path, low_limit: None) -> None:
    _moved(tmp_path)
    assert REL not in _search(tmp_path, "iotamoved")


def test_a_moved_waiting_page_is_found_at_its_new_path(tmp_path: Path, low_limit: None) -> None:
    target = _moved(tmp_path)
    assert _search(tmp_path, "iotamoved") == [target]


def _two_versions(vault: Path) -> str:
    """Two saves of one page wait; the word index holds the first of them. The batch ids sort the other way."""
    first = _text("The pilot boat uses kappafirst fuel.")
    second = _text("The pilot boat uses kappasecond fuel.", day=2)
    delta._seed_corpus(vault)
    delta._prime(vault)
    _publish(vault, "batch-z-first", (REL, None, first))
    _index(vault, REL, first)
    _publish(vault, "batch-a-second", (REL, first, second))
    _overflow(vault)
    assert _waiting(vault, REL) == 2
    return second


def test_an_older_waiting_version_does_not_vouch_for_the_index(tmp_path: Path, low_limit: None) -> None:
    """The index equals the older waiting save, and a newer save replaced it."""
    _two_versions(tmp_path)
    assert _search(tmp_path, "kappafirst") == []
    assert _search(tmp_path, "pilot boat") == []


def test_a_page_with_two_waiting_saves_is_found_by_its_newest_text(tmp_path: Path, low_limit: None) -> None:
    """The newest save, the index and the file agree, so the older save does not matter."""
    second = _two_versions(tmp_path)
    _index(tmp_path, REL, second)
    assert _waiting(tmp_path, REL) == 2
    assert _search(tmp_path, "kappafirst") == []
    assert _search(tmp_path, "kappasecond") == [REL]


def test_the_newest_save_is_the_one_that_the_store_wrote_last(tmp_path: Path, low_limit: None) -> None:
    """The saves share one creation time and their batch ids sort the other way, so only the store order tells."""
    def newest() -> list[str | None]:
        reads = [
            derived_receipts.snapshot_pending_visibility(tmp_path, **options)
            for options in ({"limit": 10_000}, {"limit": 1}, {"limit": 10_000, "footprint_only": True})
        ]
        assert [read.outcome for read in reads] == ["complete", "overflow", "complete"]
        assert all(read.after_hashes.keys() == read.paths for read in reads)
        return [read.after_hashes[REL] for read in reads]

    second = _two_versions(tmp_path)
    assert newest() == [delta._digest(second)] * 3
    _publish(tmp_path, "batch-0-deletion", (REL, second, None))
    assert newest() == [None] * 3


def _forget_all() -> None:
    pending_recall.reset()
    derived_receipts._CHECKED_PENDING_ROWS.clear()


def _checked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The path of each row that a snapshot checks from now on."""
    paths: list[str] = []
    check = derived_receipts._checked_pending_row

    def counted(row, **kwargs):
        paths.append(row[1])
        return check(row, **kwargs)

    monkeypatch.setattr(derived_receipts, "_checked_pending_row", counted)
    return paths


def test_a_view_kept_between_searches_answers_as_a_fresh_one(tmp_path: Path, low_limit: None) -> None:
    """After each change of the waiting set, the kept view and a view from an empty process agree on every page."""
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    first, second = _text("The barge tows omegafirst."), _text("The barge tows omegasecond.", day=2)
    third = _text("The barge tows omegathird.", day=3)
    indexed = {REL: delta._digest(first)}
    _forget_all()

    def released() -> bool:
        kept = pending_recall.overlay(tmp_path)
        assert kept.outcome == "degraded" and kept == pending_recall.overlay(tmp_path)
        _forget_all()
        fresh = pending_recall.overlay(tmp_path)
        assert kept == fresh
        assert kept.releasing(indexed) == fresh.releasing(indexed)
        return REL in kept.waiting and not kept.releasing(indexed).covers(REL)

    _overflow(tmp_path)
    assert not released(), "the page does not wait yet"
    _publish(tmp_path, "batch-1", (REL, None, first))
    assert released()
    _publish(tmp_path, "batch-2", (REL, first, second))
    assert not released(), "a newer save waits than the one that the index holds"
    _publish(tmp_path, "batch-3", (REL, second, None))
    assert not released(), "the newest save deletes the page"
    _publish(tmp_path, "batch-4", (REL, None, third))
    indexed[REL] = delta._digest(third)
    assert released()


def test_a_new_save_costs_the_check_of_its_own_rows(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _overflow(tmp_path)
    _forget_all()
    checked = _checked(monkeypatch)
    waiting = pending_recall.overlay(tmp_path).waiting
    assert sorted(checked) == sorted(waiting)
    checked.clear()
    _publish(tmp_path, "batch-one-more", (REL, None, _text("One more page.")))
    assert pending_recall.overlay(tmp_path).waiting == waiting | {REL}
    assert checked == [REL]


def test_a_row_that_changed_after_its_check_is_checked_again(tmp_path: Path, low_limit: None) -> None:
    _overflow(tmp_path)
    _forget_all()
    assert pending_recall.overlay(tmp_path).servable
    with sqlite3.connect(deferred_index.store_path(tmp_path)) as connection:
        # The receipt no longer belongs to the row, and the generation moves as with any write of a row.
        connection.execute("UPDATE pending_recall_rows SET canonical_generation = 'another' WHERE rel_path = ?",
                           ("Knowledge Base/Notes/waiting-0001.md",))
    connection.close()
    assert not pending_recall.overlay(tmp_path).servable
    assert not pending_recall.overlay(tmp_path).servable


def test_another_managed_root_checks_every_row_again(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path is only safe below the managed root that it was checked against."""
    _overflow(tmp_path)
    _forget_all()
    assert derived_receipts.snapshot_pending_visibility(tmp_path, limit=1).outcome == "overflow"
    monkeypatch.setenv("EVERMATTER_KB_DIRNAME", "Another Folder")
    assert derived_receipts.snapshot_pending_visibility(tmp_path, limit=1).outcome == "unprovable"


def test_a_save_during_the_read_of_a_long_waiting_list_costs_no_second_read(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list holds no page text, so nothing in it went stale. The next search still learns of the save."""
    _overflow(tmp_path)
    _forget_all()
    reads: list[bool] = []
    original = derived_receipts.snapshot_pending_visibility

    def snapshot(*args, **kwargs):
        read = original(*args, **kwargs)
        reads.append(True)
        if len(reads) == 1:
            _publish(tmp_path, "batch-during-the-read", (REL, None, _text("Saved during the read.")))
        return read

    monkeypatch.setattr(derived_receipts, "snapshot_pending_visibility", snapshot)
    assert not pending_recall.overlay(tmp_path).covers(REL)
    assert len(reads) == 1
    assert pending_recall.overlay(tmp_path).covers(REL)
    assert pending_recall.overlay(tmp_path).covers(REL)
    assert len(reads) == 2, "the third request reuses the second one's list"


def test_a_lost_fence_takes_the_hashes_of_its_own_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save lands while the bodies load. The first snapshot's hash would vouch for the text before it."""
    first, second = _text("The tug tows sigmafirst."), _text("The tug tows sigmasecond.", day=2)
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-z-first", (REL, None, first))
    pending_recall.reset()
    current, saved = derived_receipts.pending_visibility_snapshot_is_current, []

    def save_between(*args, **kwargs) -> bool:
        if not saved:
            saved.append(True)
            _publish(tmp_path, "batch-a-second", (REL, first, second))
        return current(*args, **kwargs)

    monkeypatch.setattr(derived_receipts, "pending_visibility_snapshot_is_current", save_between)
    overlay = pending_recall.overlay(tmp_path)

    assert saved and overlay.outcome == "degraded" and not overlay.rows
    assert overlay.releasing({REL: delta._digest(first)}).covers(REL)
    released = overlay.releasing({REL: delta._digest(second)})
    assert not released.covers(REL) and REL in released.waiting


def test_an_inflected_word_finds_a_waiting_page_in_hybrid_search(tmp_path: Path, low_limit: None) -> None:
    """Only the stemmed word lane matches, so this fails when that lane still hides released pages."""
    text = _text("The barge was moored beside the granary.")
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-stem", (REL, None, text))
    _index(tmp_path, REL, text)
    _overflow(tmp_path)
    assert _search(tmp_path, "mooring", "hybrid") == [REL]


def test_filters_and_browse_read_the_row_of_a_waiting_page(tmp_path: Path, low_limit: None) -> None:
    def browse(**options) -> list[str]:
        pending_recall.reset()
        find_module.reset_page_and_result_caches()
        hits = find_module.find(
            tmp_path, query="", scope="kb-only", mode="keyword", limit=50, released_out=set(), **options,
        )
        return [hit.path for hit in hits]

    old = _text("The slipway is open.").replace("---\n", "---\ntags: [dredged]\n", 1)
    new = _text("The slipway is closed.", day=2).replace("---\n", "---\ntags: [silted]\n", 1)
    delta._seed_corpus(tmp_path)
    delta._write(tmp_path, REL, old)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-tags", (REL, old, new))
    _overflow(tmp_path)
    # The row still holds the old tags.
    assert browse(tags=["dredged"]) == browse(tags=["silted"]) == []
    assert REL not in browse()

    _index(tmp_path, REL, new)
    assert browse(tags=["silted"]) == [REL]
    assert browse(tags=["dredged"]) == []
    assert REL in browse()


def test_a_reply_stays_incomplete_when_every_waiting_page_is_released(tmp_path: Path, low_limit: None) -> None:
    """Search by meaning can still miss the pages, and a kept reply would outlive the release."""
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    _overflow(tmp_path)
    store = lexstore.get_store(tmp_path)
    assert store.upsert_paths([tmp_path / rel for rel in pending_recall.overlay(tmp_path).paths]) is True
    find_module.reset_page_and_result_caches()

    degraded: list[str] = []
    released: set[str] = set()
    found = find_module.find(
        tmp_path, query="waiting page", scope="kb-only", mode="keyword", limit=5,
        degraded_out=degraded, released_out=released,
    )
    assert {hit.path for hit in found} == released == pending_recall.overlay(tmp_path).waiting
    assert find_module._PENDING_VISIBILITY_COMPONENT in degraded
    assert not find_module._FIND_CACHE


PIER = "Knowledge Base/Notes/pier.md"
REL_ID = "11111111-aaaa-4aaa-8aaa-000000000001"
PIER_ID = "11111111-aaaa-4aaa-8aaa-000000000002"


def _vector(first: float, second: float = 0.0, *, size: int = embeddings.VECTOR_DIM) -> np.ndarray:
    row = np.zeros(size, dtype=np.float32)
    row[:2] = first, second
    return row / np.linalg.norm(row)


def _unit_vectors(vault: Path, rel: str, row: np.ndarray) -> None:
    """Give each unit of the page as it is on disk the same vector."""
    state = semantic_index.build_parent_index_state(vault, vault / rel)
    embeddings.get_embedding_index(vault).upsert_semantic_units(
        state, np.stack([row] * len(embedding_index.occurrence_rows(state))), 1.0
    )


def _embed_queries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS")
    monkeypatch.setattr(embeddings, "embed_texts", lambda _texts, *, is_query: np.stack([_vector(1.0)]))


def _released_with_older_evidence(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`REL` waits and only the word index holds its new text. Its vectors, unit vectors and edges hold the old one.

    The old rows match every query best, and there are more of them than the vector lane reads.
    """
    old = _text(
        "Old text zetaold.\n\n- [config] The old crane is zetaold ^crane\n\n"
        f"## Relations\n\n- supersedes [[{PIER.removesuffix('.md')}]]", identity=REL_ID,
    )
    pier = _text("The pier bell zetapier.\n\n- [config] The bell is zetapier ^bell", title="Pier", identity=PIER_ID)
    delta._seed_corpus(vault)
    delta._write(vault, REL, old)
    delta._write(vault, PIER, pier)
    index = embeddings.get_embedding_index(vault)
    index.upsert_file(REL, ["Old text zetaold."] * 200, np.stack([_vector(1.0)] * 200), 1.0)
    index.upsert_file(PIER, ["The pier bell zetapier."], np.stack([_vector(0.8, 0.2)]), 1.0)
    _unit_vectors(vault, REL, _vector(1.0))
    _unit_vectors(vault, PIER, _vector(0.8, 0.2))
    index.all_vectors()
    delta._prime(vault)
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    related = find_module.find(vault, query="", scope="kb-only", mode="keyword", relations=["supersedes"])
    assert {hit.path for hit in related} == {REL, PIER}
    _embed_queries(monkeypatch)

    new = _text("New text zetanew.\n\n- [config] The new crane is zetanew ^crane", day=2, identity=REL_ID)
    _publish(vault, "batch-crane", (REL, old, new))
    _index(vault, REL, new)
    _overflow(vault)
    pending_recall.reset()
    find_module.reset_page_and_result_caches()


def _hits(vault: Path, query: str, **options) -> list[dict]:
    failed: list[str] = []
    hits = find_module.find(
        vault, query=query, scope="kb-only", failed_out=failed, limit=5, released_out=set(), **options,
    )
    assert failed == []
    return [hit.as_dict() for hit in hits]


def test_the_vectors_of_a_released_page_give_no_evidence(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _released_with_older_evidence(tmp_path, monkeypatch)
    # The old rows would fill the lane's window, and the other page would not be found.
    assert [hit["path"] for hit in _hits(tmp_path, "crane", mode="vector", graph=False)] == [PIER]

    [hit] = [hit for hit in _hits(tmp_path, "zetanew", mode="hybrid") if hit["path"] == REL]
    assert "vector_rank" not in hit["signals"] and "vector_score" not in hit["signals"]
    assert "zetanew" in hit["excerpt"] and "zetaold" not in str(hit)


def test_the_unit_vectors_of_a_released_page_do_not_stop_the_unit_lane(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One stale row empties the lane, and with an exact filter one missing row does."""
    _released_with_older_evidence(tmp_path, monkeypatch)
    for options in ({}, {"categories": ["config"]}):
        found = _hits(tmp_path, "crane", mode="vector", result_level="unit", **options)
        assert [(hit["source_anchor"], hit["signals"]["vector_rank"]) for hit in found] == [("bell", 1)], options

        found = _hits(tmp_path, "zetanew", mode="hybrid", result_level="unit", **options)
        [hit] = [hit for hit in found if hit["source_anchor"] == "crane"]
        assert "vector_rank" not in hit["signals"] and "zetaold" not in str(hit), options


def test_below_the_limit_a_waiting_page_is_found_by_the_meaning_of_its_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The overlay holds the page, and its unit vectors already come from the text of its newest save."""
    old = _text("Old text zetaold.", identity=REL_ID)
    new = _text("New text zetanew.\n\n- [config] The new crane is zetanew ^crane", day=2, identity=REL_ID)
    delta._seed_corpus(tmp_path)
    delta._write(tmp_path, REL, new)
    delta._write(tmp_path, PIER, _text("- [config] The bell is zetapier ^bell", title="Pier", identity=PIER_ID))
    _unit_vectors(tmp_path, REL, _vector(1.0))
    _unit_vectors(tmp_path, PIER, _vector(0.8, 0.2))
    delta._write(tmp_path, REL, old)
    delta._prime(tmp_path)
    _embed_queries(monkeypatch)
    _publish(tmp_path, "batch-crane", (REL, old, new))
    _index(tmp_path, REL, new)
    assert pending_recall.overlay(tmp_path).outcome == "ready" and _waiting(tmp_path, REL) == 1

    # No word of the query is in either page, so only the vectors can find them.
    for options in ({}, {"categories": ["config"]}):
        found = _hits(tmp_path, "lifting gear", mode="vector", result_level="unit", **options)
        ranks = [(hit["source_anchor"], hit["signals"]["vector_rank"]) for hit in found]
        assert ranks == [("crane", 1), ("bell", 2)], options


def test_the_image_vectors_of_a_released_page_give_no_evidence(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The picture of a waiting page matches best and has more rows than the lane reads."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    monkeypatch.setattr(embeddings, "embed_clip_text", lambda _query: _vector(1.0, size=embeddings.CLIP_DIM))
    waits, other = "Knowledge Base/Notes/buoy.png", "Knowledge Base/Notes/ship.png"
    old, new = (_text(f"A picture of a buoy {word}.", title="Buoy", day=day) for word, day in (("one", 1), ("two", 2)))
    delta._seed_corpus(tmp_path)
    delta._write(tmp_path, f"{waits}.md", old)
    delta._write(tmp_path, f"{other}.md", _text("A picture of a ship.", title="Ship"))
    index = embeddings.get_clip_index(tmp_path)
    index.upsert_frames(waits, [(float(at), _vector(1.0, size=embeddings.CLIP_DIM)) for at in range(1000)], 1.0)
    index.upsert(other, _vector(0.8, 0.2, size=embeddings.CLIP_DIM), 1.0)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-buoy", (f"{waits}.md", old, new))
    _index(tmp_path, f"{waits}.md", new)
    _overflow(tmp_path)

    found = _hits(tmp_path, "red hull", mode="vector", graph=False)
    assert [(hit["path"], hit["signals"]["clip_rank"]) for hit in found] == [(f"{other}.md", 1)]
    [hit] = [hit for hit in _hits(tmp_path, "buoy", mode="hybrid", graph=False) if hit["path"] == f"{waits}.md"]
    assert not {"clip_rank", "clip_score"} & hit["signals"].keys()


def test_the_edges_of_a_released_page_give_no_evidence(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The graph still holds the relation that the new text dropped."""
    _released_with_older_evidence(tmp_path, monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    for query, only in (("zetanew", REL), ("zetapier", PIER)):
        [hit] = _hits(tmp_path, query, mode="hybrid")
        assert hit["path"] == only and "graph" not in str(hit["signals"])

    assert _hits(tmp_path, "zetanew", mode="keyword", relations=["supersedes"]) == []
    for operator in ("$eq", "$ne"):
        found = _hits(
            tmp_path, "", mode="keyword", result_level="unit",
            filters={"$and": [{"unit.dimension": {operator: "currency"}}, {"unit.category": {"$eq": "config"}}]},
        )
        # Whether the released page has such an edge is unknown, so neither answer names it.
        assert "crane" not in [hit["source_anchor"] for hit in found], operator


FRAME = "Knowledge Base/Notes/harbour-frame.md"


@pytest.mark.parametrize("many_wait", [True, False], ids=["above-the-limit", "below-the-limit"])
def test_a_frame_of_a_waiting_page_brings_back_no_edge_of_its_older_text(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch, many_wait: bool
) -> None:
    """The frame does not wait, and its hit is the page that it belongs to. That page waits, so it starts no graph search."""
    old = _text(f"Old text zetaold.\n\n## Relations\n\n- supersedes [[{PIER.removesuffix('.md')}]]", identity=REL_ID)
    new = _text("New text zetanew.", day=2, identity=REL_ID)
    delta._seed_corpus(tmp_path)
    delta._write(tmp_path, REL, old)
    delta._write(tmp_path, PIER, _text("The pier bell zetapier.", title="Pier", identity=PIER_ID))
    delta._write(tmp_path, FRAME, (
        "---\ntitle: Harbour frame\ntype: insight\nstatus: active\nupdated: 2026-03-01\n"
        f"parent_media: {REL.removesuffix('.md')}\nframe_ts: 1.5\n---\n\n# Harbour frame\n\nA crane.\n"
    ))
    index = embeddings.get_embedding_index(tmp_path)
    index.upsert_file(FRAME, ["A crane."], np.stack([_vector(1.0)]), 1.0)
    index.all_vectors()
    delta._prime(tmp_path)
    epistemic_graph.EpistemicGraphIndex(tmp_path).rebuild_all()
    _embed_queries(monkeypatch)

    def found(mode: str) -> dict[str, dict]:
        # No page holds a word of the query: the vector of the frame finds its page, and the graph what that page names.
        return {hit["path"]: hit["signals"] for hit in _hits(tmp_path, "lifting gear", mode=mode)}

    for mode in ("hybrid", "vector"):
        before = found(mode)
        assert set(before) == {REL, PIER} and "graph" in str(before[PIER]), mode

    _publish(tmp_path, "batch-crane", (REL, old, new))
    _index(tmp_path, REL, new)
    if many_wait:
        _overflow(tmp_path)
    pending_recall.reset()
    find_module.reset_page_and_result_caches()
    assert pending_recall.overlay(tmp_path).outcome == ("degraded" if many_wait else "ready")

    for mode in ("hybrid", "vector"):
        after = found(mode)
        assert set(after) == {REL} and "graph" not in str(after[REL]), mode


def test_a_file_edited_after_its_save_is_not_served_from_the_index(tmp_path: Path, low_limit: None) -> None:
    """The index and the save agree, but the file on disk is newer than both."""
    saved = _text("The buoy is painted lambdasaved red.")
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-saved", (REL, None, saved))
    _index(tmp_path, REL, saved)
    _overflow(tmp_path)
    delta._write(tmp_path, REL, _text("The buoy is painted lambdaedited green.", day=2))

    assert _search(tmp_path, "lambdasaved") == []


def _reply(vault: Path, query: str, mode: str = "keyword") -> str:
    """The whole reply of the search command, which is where a caller's release rule applies."""
    find_module.reset_page_and_result_caches()
    return json.dumps(commands.op_find(vault, query=query, mode=mode, scope="kb-only", graph=False))


def test_a_restricted_caller_does_not_get_a_private_waiting_page(tmp_path: Path, low_limit: None) -> None:
    """The word index holds the private page's exact text, and that must not release it."""
    private = "Knowledge Base/Notes/Withheld/harbour.md"
    text = _text("The muprivate berth has its own key.")
    _govern(tmp_path, "external")
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-private", (private, None, text))
    _index(tmp_path, private, text)
    # Below the limit the owner finds the page, and the rule alone hides it from the other caller.
    with library_scope():
        assert private in _reply(tmp_path, "muprivate")
    with request_scope(_principal("external")):
        assert "Withheld" not in _reply(tmp_path, "muprivate")
    _overflow(tmp_path)

    assert _indexed_hash(tmp_path, private) == delta._digest(text)
    pending_recall.reset()
    with request_scope(_principal("external")):
        reply = _reply(tmp_path, "muprivate")
        assert "Withheld" not in reply and "berth" not in reply
        assert "Knowledge Base/Notes/" in _reply(tmp_path, "ordinary operations")


def test_a_private_waiting_page_changes_no_part_of_a_restricted_callers_reply(
    tmp_path: Path, low_limit: None
) -> None:
    """Hits, scores, counts and diagnostics stay the same, whatever state the private page is in."""
    private = "Knowledge Base/Notes/Withheld/harbour.md"
    shared = _text("The mushared berth has a public ladder.")
    hidden = _text("The muprivate mushared berth has its own mushared key.", title="Berth key")
    newer = _text("The muprivate mushared berth has a new lock.", title="Berth key", day=2)
    _govern(tmp_path, "external")
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-shared", (REL, None, shared))
    _index(tmp_path, REL, shared)
    _overflow(tmp_path)

    def replies() -> dict[tuple[str, str], str]:
        pending_recall.reset()
        with request_scope(_principal("external")):
            return {
                (query, mode): _reply(tmp_path, query, mode)
                for query in ("mushared berth", "muprivate", "ordinary operations", "")
                for mode in ("keyword", "hybrid")
            }

    before = replies()
    assert all(REL in before["mushared berth", mode] for mode in ("keyword", "hybrid"))
    _publish(tmp_path, "batch-private", (private, None, hidden))
    assert _indexed_hash(tmp_path, private) is None and replies() == before
    _index(tmp_path, private, hidden)
    with library_scope():
        assert private in _reply(tmp_path, "muprivate"), "the owner's search has released it"
    assert replies() == before
    _publish(tmp_path, "batch-private-newer", (private, hidden, newer))
    with library_scope():
        assert private not in _reply(tmp_path, "muprivate"), "the index holds an older text"
    assert replies() == before


def test_a_released_page_is_decided_once_for_a_restricted_caller(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its row is exact, so the caller's published verdict for it holds in the next search."""
    text, old = _text("The xireleased buoy is new."), _text("The xiolder pier is closed.", title="Pier")
    _govern(tmp_path, "external")
    delta._seed_corpus(tmp_path)
    delta._write(tmp_path, PIER, old)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-current", (REL, None, text))
    _publish(tmp_path, "batch-newer", (PIER, old, _text("The xinewer pier is open.", title="Pier", day=2)))
    _index(tmp_path, REL, text)
    _overflow(tmp_path)
    decided: list[set[str]] = []
    decide_many = Admission.decide_many

    def recorded(self: Admission, paths: Iterable[str], *args: object) -> dict:
        paths = tuple(paths)
        decided[-1].update(paths)
        return decide_many(self, paths, *args)

    monkeypatch.setattr(Admission, "decide_many", recorded)
    for _search_number in range(2):
        decided.append(set())
        pending_recall.reset()
        with request_scope(_principal("external")):
            assert REL in _reply(tmp_path, "xireleased")
    first, second = decided
    assert REL in first
    assert REL not in second and not {path for path in second if "filler" in path}


def test_the_proof_over_a_large_import_opens_no_file_and_asks_for_each_page_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = _text("The dredger logged xiproof at dawn.")
    waiting = [f"Knowledge Base/Notes/import-{index:05d}.md" for index in range(21_000)]
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-current", (REL, None, text))
    _index(tmp_path, REL, text)
    for start in range(0, len(waiting), 500):
        delta._prepare(
            tmp_path, batch_id=f"batch-import-{start:05d}", generation=GENERATION,
            paths=tuple(delta._batch_path(rel, before=None, after=rel) for rel in waiting[start : start + 500]),
        )
    asked: Counter[str] = Counter()
    lookup = lexstore.LexicalStore.page_content_hashes

    def recorded(self: lexstore.LexicalStore, paths: list[str]) -> dict[str, str | None]:
        asked.update(paths)
        return lookup(self, paths)

    monkeypatch.setattr(lexstore.LexicalStore, "page_content_hashes", recorded)
    reads = _PageReadSentinel(tmp_path)
    reads.install(monkeypatch)
    assert _search(tmp_path, "xiproof") == [REL]
    assert asked.keys() >= {REL, *waiting}
    assert set(asked.values()) == {1}
    assert {Path(path) for path, _stage in reads.read} == {(tmp_path / REL).resolve()}


@pytest.mark.parametrize("pages", [1, 40])
def test_private_pages_that_wait_alone_give_a_restricted_caller_no_notice(tmp_path: Path, pages: int) -> None:
    def replies() -> tuple[str, str]:
        with library_scope():
            owner = _reply(tmp_path, "ordinary operations")
        with request_scope(_principal("external")):
            return owner, _reply(tmp_path, "ordinary operations")

    _govern(tmp_path, "external")
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    owner, restricted = replies()
    _publish(tmp_path, "batch-private", *(
        (f"Knowledge Base/Notes/Withheld/harbour-{index:02d}.md", None, _text(f"The muprivate berth {index}."))
        for index in range(pages)
    ))
    owner_later, restricted_later = replies()
    assert find_module._PENDING_VISIBILITY_COMPONENT in owner_later and owner_later != owner
    assert restricted_later == restricted


def test_a_page_in_an_excluded_folder_gets_no_word_index_row(tmp_path: Path, low_limit: None) -> None:
    """A page that is private from the start can have no proof, because the index never takes it."""
    private = "Knowledge Base/Withheld/harbour.md"
    delta._write(tmp_path, "Knowledge Base/_access.yaml", "excluded:\n  - Withheld\n")
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-private", (private, None, _text("The muprivate berth has its own key.")))
    lexstore.get_store(tmp_path).upsert_paths([tmp_path / private])
    _overflow(tmp_path)

    assert _waiting(tmp_path, private) == 1
    assert _indexed_hash(tmp_path, private) is None
    assert _search(tmp_path, "muprivate") == []


def test_a_replaced_source_that_waits_is_not_served(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A correction replaced the page. Its own text is indexed exactly, and it stays silent."""
    identity = "12345678-1234-4234-8234-123456789012"
    text = _text("The nureplaced chart shows the old channel.", identity=identity)
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-replaced", (REL, None, text))
    _index(tmp_path, REL, text)
    assert delta._keyword(tmp_path, "nureplaced") == [REL]
    monkeypatch.setattr(source_corrections, "replaced_identities", lambda _root: frozenset({identity}))
    find_module.reset_page_and_result_caches()
    # Below the limit the correction hides the page by itself.
    assert delta._keyword(tmp_path, "nureplaced") == []
    _overflow(tmp_path)

    assert _search(tmp_path, "nureplaced") == []


def _file_folder(vault: Path, manager: writer_lease.LeaseManager, files: dict[str, bytes], **rule: str) -> None:
    """Import a folder with the real `file` operation, as one saved call after the other until it is done.

    With a `rule`, the person chose it for the whole folder before the first `file` call.
    """
    studio = next(command for command in commands.PRODUCT_COMMANDS if command.name == "adoption_studio")
    staged, reply = _stage(vault, files), {"filing": "working"}
    if rule:
        run = adoption_run.start(vault, path=staged)
        adoption_run.select(vault, run_id=run["run_id"], include=[{"path": staged, **rule}])
    while reply["filing"] == "working":
        arguments = {"action": "file", "path": staged, "continuation": reply.get("continuation")}
        reply = manager.invoke(
            studio, (vault,), {name: value for name, value in arguments.items() if value},
            idempotency_key=f"{staged}:{reply.get('continuation')}",
        )
    assert reply["filing"] == "done" and reply["progress"]["failed"] == 0, reply


def _ask(vault: Path, query: str, **options) -> list[dict]:
    """The hits of the tool that an agent calls, while more pages wait than the limit."""
    pending_recall.reset()
    find_module.reset_page_and_result_caches()
    assert pending_recall.overlay(vault).outcome == "degraded"
    return commands.op_ask_memory(vault, query=query, mode="keyword", graph=False, **options)["hits"]


def _sources(vault: Path) -> list[str]:
    folder = vault / "Knowledge Base" / "Sources"
    return sorted(page.relative_to(vault).as_posix() for page in folder.rglob("*.md") if page.name != "index.md")


def _miss_the_inline_row_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The row write inside a save gives up at once, as it does while the index is busy."""
    write = lexstore.LexicalStore.upsert_paths
    monkeypatch.setattr(
        lexstore.LexicalStore, "upsert_paths",
        lambda self, paths, **options: "timeout" in options and write(self, paths, **options),
    )


@pytest.fixture
def importing(tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, writer_lease.LeaseManager]:
    """A vault, and the door for its governed calls. No other worker writes a row: filing makes its pages findable."""
    monkeypatch.setattr(lexstore, "_schedule_runtime_catalog_repair", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("EVERMATTER_FAST_DURABLE_ACK", "1")
    vault = tmp_path / "vault"
    delta._seed_corpus(vault)
    delta._prime(vault)
    return vault, writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=tmp_path / "lease-state"))


@pytest.mark.parametrize("held", [0, 300], ids=["few files open", "many files open"])
def test_filing_a_folder_fits_a_low_open_file_limit(importing, monkeypatch, held) -> None:
    """The process holds what the tests before this one left open, so the limit leaves room above that."""
    resource = pytest.importorskip("resource")
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    vault, manager = importing
    keep = [os.open(os.devnull, os.O_RDONLY) for _ in range(held)]
    limit = max(map(int, os.listdir("/dev/fd"))) + 200
    if soft != resource.RLIM_INFINITY and soft < limit:
        for descriptor in keep:
            os.close(descriptor)
        pytest.skip(f"test needs a soft limit of at least {limit}")
    files = {f"log{number}.txt": f"The harbour log names entry {number}.\n".encode() for number in range(100)}
    # Keep the time budget from splitting the batch before the file limit can.
    monkeypatch.setattr(adoption_run._ApplyPacer, "_cost", lambda self, chunk: 0.01)
    resource.setrlimit(resource.RLIMIT_NOFILE, (limit, hard))
    try:
        _file_folder(vault, manager, files)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
        for descriptor in keep:
            os.close(descriptor)
    sources = [(vault / path).read_text() for path in _sources(vault)]
    assert len(sources) == len(files)
    assert all(any(content.decode().strip() in page for page in sources) for content in files.values())


def test_a_batch_holds_one_item_when_no_file_can_be_opened(monkeypatch) -> None:
    import errno

    pytest.importorskip("resource")

    def refuse(path):
        raise OSError(errno.EMFILE, "Too many open files", path)

    monkeypatch.setattr(adoption_run.os, "listdir", refuse)
    assert adoption_run._open_file_items() == 1


@pytest.mark.parametrize("error_number", ["EMFILE", "ENFILE"])
def test_original_read_reports_open_file_exhaustion(vault, monkeypatch, error_number) -> None:
    import errno

    from evermatter import adoption_plan, reserved_paths

    original = vault / "incoming.txt"
    original.write_text("Harbour log.\n")
    inode = original.stat().st_ino
    dup = os.dup

    def exhaust_original(descriptor):
        if os.fstat(descriptor).st_ino == inode:
            raise OSError(getattr(errno, error_number), "Too many open files")
        return dup(descriptor)

    monkeypatch.setattr(os, "dup", exhaust_original)
    with pytest.raises(reserved_paths.ReservedPathLeafError) as failure:
        with reserved_paths.open_generic_binary(vault, original.name, physical=True):
            pytest.fail("the stream opened after its descriptor was refused")
    assert adoption_plan.source_failure(failure.value) == {
        "code": "TOO_MANY_OPEN_FILES",
        "reason": "Too many files are open. Retry with a smaller batch.",
    }


def test_an_imported_folder_is_found_while_many_pages_wait(importing, monkeypatch: pytest.MonkeyPatch) -> None:
    vault, manager = importing
    picture = b"\x89PNG\r\n\x1a\n" + b"invented bytes of a picture" * 40
    _file_folder(vault, manager, {"omicronheld.png": picture})
    [earlier] = _sources(vault)
    _overflow(vault)

    _file_folder(vault, manager, {
        "log0.txt": b"The harbour log names omicronlog0.\n", "log1.txt": b"The harbour log names omicronlog1.\n",
        "omicronheld copy.png": picture,
    })

    assert len(_sources(vault)) == 3
    for number in range(2):
        [hit] = _ask(vault, f"omicronlog{number}")
        assert _waiting(vault, hit["path"]) >= 1 and "ref" not in hit
        assert f"omicronlog{number}" in commands.op_get(vault, path=hit["path"])["body"]
    assert [hit["path"] for hit in _ask(vault, "omicronheld")] == [earlier]

    # A second copy adds its path to the Source of the first one.
    _miss_the_inline_row_writes(monkeypatch)
    _file_folder(vault, manager, {"again/omicronagain.png": picture})
    assert len(_sources(vault)) == 3 and "omicronagain.png" in delta._read(vault, earlier)
    assert _indexed_hash(vault, earlier) == delta._digest(delta._read(vault, earlier))
    assert [hit["path"] for hit in _ask(vault, "omicronheld")] == [earlier]


def test_a_source_and_its_draft_note_are_found_while_many_pages_wait(
    importing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Making the note writes the filed Source again, to name the note in it."""
    vault, manager = importing
    _overflow(vault)
    _miss_the_inline_row_writes(monkeypatch)
    _file_folder(
        vault, manager, {"harbour.md": b"# Harbour\n\nThe harbour log names omicrondraft.\n"},
        adopt_as="note", note_type="insight",
    )
    [source] = _sources(vault)
    [note] = [
        page.relative_to(vault).as_posix() for page in (vault / "Knowledge Base" / "Notes").rglob("*.md")
        if "omicrondraft" in page.read_text(encoding="utf-8")
    ]
    assert Path(note).stem in delta._read(vault, source), "the Source names its note"
    for page in (source, note):
        assert _waiting(vault, page) >= 1 and _indexed_hash(vault, page) == delta._digest(delta._read(vault, page)), page
    assert {hit["path"] for hit in _ask(vault, "omicrondraft")} == {source, note}


def test_a_unit_hit_of_a_released_page_keeps_its_reference(tmp_path: Path, low_limit: None) -> None:
    text = _text("The crane.\n\n- [config] The crane lifts pilifted tons ^crane", identity=REL_ID)
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    _publish(tmp_path, "batch-unit", (REL, None, text))
    _index(tmp_path, REL, text)
    _overflow(tmp_path)
    [hit] = _ask(tmp_path, "pilifted", result_level="unit")
    assert hit["unit_ref"] == f"evermatter://memory/{REL_ID}#crane", hit


INDEXING = "Some saved pages are still being indexed and may be missing from these results."


def test_a_search_says_that_saved_pages_are_still_being_indexed(tmp_path: Path, low_limit: None) -> None:
    """It names no time: during a large import a page can wait for hours."""
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    assert "notice" not in commands.op_ask_memory(tmp_path, query="ordinary operations", mode="keyword", graph=False)
    _overflow(tmp_path)
    pending_recall.reset()
    find_module.reset_page_and_result_caches()
    reply = commands.op_ask_memory(tmp_path, query="ordinary operations", mode="keyword", graph=False)
    assert reply["hits"] and reply["notice"] == INDEXING


def test_a_search_says_the_same_while_the_word_index_lags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No page waits here: a file changed and the index has not taken it yet."""
    monkeypatch.setattr(lexstore, "_schedule_runtime_catalog_repair", lambda *_args, **_kwargs: None)
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    owed = tmp_path / "Knowledge Base" / "Notes" / "owed.md"
    owed.write_text(_text("This page has no row yet.", title="Owed"), encoding="utf-8")
    freshness.on_files_changed(tmp_path, changed=[owed])
    find_module.reset_page_and_result_caches()
    assert pending_recall.overlay(tmp_path).empty
    reply = commands.op_ask_memory(tmp_path, query="ordinary operations", mode="keyword", graph=False)
    assert reply["hits"] and reply["notice"] == INDEXING


@pytest.mark.parametrize("many_wait", [True, False], ids=["above-the-limit", "below-the-limit"])
def test_the_next_recall_and_the_next_search_show_the_same_text_of_a_page_that_waits(
    tmp_path: Path, low_limit: None, monkeypatch: pytest.MonkeyPatch, many_wait: bool
) -> None:
    """Each decides alone which text it may show: a recall compares its pages with the vault, and a search reads the
    pages that wait. No background pass runs after the change, so each must notice it by itself."""
    rewritten, deleted = (f"Knowledge Base/Entities/People/{name}.md" for name in ("ottoline-crabtree", "quillon-harrow"))
    fields, _body = PAGES[rewritten]
    texts = [_entry(({**fields, "summary": said}, f"{said}.")) for said in ("Counts zetaold herring", "Keeps zetanew ledgers")]
    gone = _entry((PAGES[deleted][0], "Repairs the zetagone barometer."))
    delta._seed_corpus(tmp_path)
    delta._write(tmp_path, rewritten, texts[0])
    delta._write(tmp_path, deleted, gone)
    delta._prime(tmp_path)

    def recalled() -> str:
        turns = ("", "What does Ottoline Crabtree do?", "What does Quillon Harrow do?")
        return str([_recall(tmp_path, turn) for turn in turns])

    def found(word: str) -> list[str]:
        find_module.reset_page_and_result_caches()
        with request_scope(OWNER):
            hits = commands.op_ask_memory(tmp_path, query=word, mode="keyword", graph=False)["hits"]
        return [hit["path"] for hit in hits]

    with _managed(tmp_path, monkeypatch):
        Served(tmp_path).warm()
        before = recalled()
        assert "zetaold" in before and "Quillon Harrow" in before, "control"
        assert found("zetaold") == [rewritten] and found("zetagone") == [deleted], "control"
        _freeze(monkeypatch)
        _publish(tmp_path, "batch-people", (rewritten, *texts), (deleted, gone, None))
        # The last step of each save. Without it no reader knows that a file changed.
        freshness.on_files_changed(tmp_path, changed=[tmp_path / rewritten], deleted=[tmp_path / deleted])
        if many_wait:
            _overflow(tmp_path)
        pending_recall.reset()
        for indexed in (False, True):
            if indexed:
                _index(tmp_path, rewritten, texts[1])
            said = recalled()
            assert not [word for word in ("zetaold", "zetagone", "Quillon Harrow") if word in said]
            assert found("zetaold") == found("zetagone") == []
            # Above the limit a search finds the new text from the moment that the word index holds it.
            exact = _indexed_hash(tmp_path, rewritten) == delta._digest(texts[1])
            assert found("zetanew") == ([rewritten] if exact or not many_wait else [])
        assert "zetanew" in said
