"""The word index's catch-up while an import keeps filing pages.

A catch-up replays the pages that the stored checkpoint misses. When it cannot record any progress,
the worker rebuilds the whole catalogue, and the stored checkpoint stands still until that pass ends.

TWO TESTS IN THIS FILE FAIL UNTIL THE FIX, and neither is skipped or marked `xfail`. Each failure
message starts with `FAILS UNTIL THE FIX`:

- `test_a_shared_page_rewritten_after_a_quiet_round_costs_no_full_pass`
- `test_a_save_covered_before_the_lag_is_read_again_costs_no_full_pass`

The fix is group 8 of the OpenSpec change `keep-recall-available-during-pending-recovery`. The other
tests pass today. They state what a person can already find while the checkpoint stands still, and
what the fix must not break.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import test_pending_recall_delta as delta
from test_lexical_deferred_upsert import (
    _clean_repair_state,  # noqa: F401
    _wait_for_flight_end,
    live_catalogue,  # noqa: F401
)
from test_pending_recall_delta import _lane2_state, managed_runtime  # noqa: F401

from evermatter import find as find_module
from evermatter import freshness, lexstore

pytestmark = pytest.mark.skipif(not lexstore.fts5_available(), reason="SQLite build lacks FTS5")

FAILS_UNTIL_FIX = (
    "FAILS UNTIL THE FIX (keep-recall-available-during-pending-recovery, group 8): "
    "a catch-up that could have continued rebuilt the whole catalogue"
)


def _source_text(token: str) -> str:
    """The page of an imported text file. Filing itself writes the row of such a page."""
    text = f"{token} in the harbour log.\n"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return (
        f"---\ntitle: Filed {token}\ntype: source\nstatus: active\nupdated: 2026-03-01\n"
        f"original_sha256: {digest}\n---\n\n# Filed {token}\n\n## Capture\n\n```\n{text}```\n"
    )


class _Import:
    """Files Sources the way an import does: new pages in every batch, a shared page in some of them."""

    def __init__(self, root: Path, shared: Path) -> None:
        self.root = root
        self.shared = shared
        self.batches = 0

    def file(self, *, shared: bool, rows: bool = False, new: int = 3) -> None:
        """Register one batch; `rows` also writes the rows of its new pages, as filing does right after."""
        self.batches += 1
        pages = []
        for index in range(new):
            token = f"filedtoken{self.batches}x{index}"
            page = self.shared.parent / "Sources" / "Articles" / f"{token}.md"
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text(_source_text(token), encoding="utf-8")
            pages.append(page)
        changed = list(pages)
        if shared:
            # A longer file each time, so no two rewrites share a signature.
            self.shared.write_text("# Shared\n\n" + "sharedline " * self.batches, encoding="utf-8")
            changed.append(self.shared)
        freshness.on_files_changed(self.root, changed=changed)
        if rows:
            _write_rows(self.root, pages)


def _rel(root: Path, page: Path) -> str:
    return page.relative_to(root).as_posix()


def _write_rows(root: Path, pages: list[Path]) -> None:
    """The call that filing makes after its batch is on disk."""
    rels = [_rel(root, page) for page in pages]
    assert lexstore.record_payload_commit(root, rels)
    assert all(lexstore.get_store(root).page_content_hashes(rels).values())


def _count_full_passes(monkeypatch: pytest.MonkeyPatch, store) -> list[bool]:
    passes: list[bool] = []
    real = store.rebuild_atomic

    def rebuild() -> bool:
        passes.append(True)
        return real()

    monkeypatch.setattr(store, "rebuild_atomic", rebuild)
    return passes


def _is_current(root: Path) -> bool:
    return lexstore.runtime_retrieval_catalog_proof(
        root, require_live_projection=True, schedule_repair=False
    ) is not None


def _catch_up_while_filing(root: Path, monkeypatch: pytest.MonkeyPatch, store, shared: Path, *, rows: bool):
    """Three steps are the budget. The import files a batch during each, and rewrites the shared page in the last."""
    filing = _Import(root, shared)
    filing.file(shared=True)
    passes = _count_full_passes(monkeypatch, store)
    recorded = []
    steps = []
    real = store.retry_deferred_upsert

    def step(paths, **kwargs):
        steps.append(list(paths))
        if len(steps) == 4:
            recorded.append(store.catalog_checkpoint("kb"))
        if len(steps) <= 3:
            filing.file(shared=len(steps) == 3, rows=rows)
        return real(paths, **kwargs)

    monkeypatch.setattr(store, "retry_deferred_upsert", step)
    before = store.catalog_checkpoint("kb")
    lexstore.request_lag_repair(root)
    assert _wait_for_flight_end(root)
    assert _is_current(root)
    assert lexstore.search_bm25(root, "filedtoken4x2", k=3, scope="kb")
    return passes, before, recorded


def test_a_shared_page_rewritten_after_a_quiet_round_costs_no_full_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_catalogue  # noqa: F811
) -> None:
    """Fails until the fix.

    The first step replays the shared page and the next two rounds leave it alone, because nothing
    touched it. Every round is complete. The import rewrites the shared page during the last step. The
    stamp asks whether the shared page is untouched now, not whether it was at the round's target, so
    it refuses every round and the worker rebuilds the whole catalogue.
    """
    store, shared, _removed = live_catalogue
    passes, before, recorded = _catch_up_while_filing(
        tmp_path, monkeypatch, store, shared, rows=False
    )
    assert passes == [], FAILS_UNTIL_FIX
    assert recorded and recorded[0].generation > before.generation, "the catch-up recorded no progress"


def test_rows_that_filing_writes_first_already_keep_the_catch_up_going(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_catalogue  # noqa: F811
) -> None:
    """The same import, but each new page has its row before the next round is planned."""
    store, shared, _removed = live_catalogue
    passes, before, recorded = _catch_up_while_filing(
        tmp_path, monkeypatch, store, shared, rows=True
    )
    assert passes == []
    assert recorded and recorded[0].generation > before.generation


def _refuse_admission_once(monkeypatch: pytest.MonkeyPatch, before_answer) -> None:
    real = lexstore._admit_if_current
    asked = []

    def admit(root: Path) -> bool:
        asked.append(True)
        if len(asked) > 1:
            return real(root)
        return before_answer(real)

    monkeypatch.setattr(lexstore, "_admit_if_current", admit)


def test_a_save_covered_before_the_lag_is_read_again_costs_no_full_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_catalogue  # noqa: F811
) -> None:
    """Fails until the fix.

    A page is saved after the catch-up and before the proof, so the proof fails. A watcher batch then
    covers the page before the worker reads the lag again. Nothing lags, and the worker takes the
    failed proof for a wrong catalogue. The checkpoint moved in between, which explains the failure.
    """
    store, shared, _removed = live_catalogue
    filing = _Import(tmp_path, shared)
    filing.file(shared=True)
    passes = _count_full_passes(monkeypatch, store)
    late = shared.parent / "late.md"

    def save_then_cover(real) -> bool:
        late.write_text("# Late\n\nlatetoken\n", encoding="utf-8")
        freshness.on_files_changed(tmp_path, changed=[late])
        answer = real(tmp_path)
        assert answer is False
        assert store.apply_watcher_batch([late], [])
        assert store._lagging_catch_up_paths() == set()
        return answer

    _refuse_admission_once(monkeypatch, save_then_cover)
    lexstore.request_lag_repair(tmp_path)
    assert _wait_for_flight_end(tmp_path)

    assert _is_current(tmp_path)
    assert lexstore.search_bm25(tmp_path, "latetoken", k=3, scope="kb")
    assert passes == [], FAILS_UNTIL_FIX


def test_a_failed_proof_that_no_write_explains_still_rebuilds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_catalogue  # noqa: F811
) -> None:
    """What the full pass protects: the checkpoint did not move, so the catalogue itself is in doubt."""
    store, shared, _removed = live_catalogue
    _Import(tmp_path, shared).file(shared=True)
    passes = _count_full_passes(monkeypatch, store)
    _refuse_admission_once(monkeypatch, lambda _real: False)
    lexstore.request_lag_repair(tmp_path)
    assert _wait_for_flight_end(tmp_path)
    assert passes == [True]


def test_an_older_row_is_never_behind_a_checkpoint_that_covers_its_newer_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_catalogue  # noqa: F811
) -> None:
    """What the stamp protects: a page that changed between its step and the target is not proven.

    The import rewrites the shared page during the second step and again while the third step reads it,
    so the third step rolls back and the row keeps the first text. The round may record a checkpoint from
    before the second text. It may not record a later one: readers would take the old row as current.
    """
    store, shared, _removed = live_catalogue
    filing = _Import(tmp_path, shared)
    filing.file(shared=True)
    real_step, real_insert = store.retry_deferred_upsert, store._insert_page
    real_stamp, real_bless = store._stamp_outpaced_round, store._bless
    steps = []
    stamping = []
    named_after = []

    def step(paths, **kwargs):
        steps.append(list(paths))
        if len(steps) <= 2:
            rewrite = len(steps) == 2
            filing.file(shared=rewrite, rows=not rewrite, new=0 if rewrite else 3)
        return real_step(paths, **kwargs)

    def insert(conn, path, *args, **kwargs):
        real_insert(conn, path, *args, **kwargs)
        if len(steps) == 3 and Path(path) == shared and filing.batches == 3:
            filing.file(shared=True, new=0)

    def stamp(*args):
        stamping.append(True)
        try:
            return real_stamp(*args)
        finally:
            stamping.pop()

    def bless(conn, scope, target, **kwargs):
        if stamping:
            rel = _rel(tmp_path, shared)
            row = store.page_content_hashes([rel])[rel]
            assert row != hashlib.sha256(shared.read_bytes()).hexdigest(), "the test needs an older row"
            named = freshness.recall_delta_since(tmp_path, scope, target).changed
            named_after.append(len([path for path in named if Path(path) == shared]))
        return real_bless(conn, scope, target, **kwargs)

    monkeypatch.setattr(store, "retry_deferred_upsert", step)
    monkeypatch.setattr(store, "_insert_page", insert)
    monkeypatch.setattr(store, "_stamp_outpaced_round", stamp)
    monkeypatch.setattr(store, "_bless", bless)
    lexstore.request_lag_repair(tmp_path)
    assert _wait_for_flight_end(tmp_path)

    assert named_after, "the round recorded no checkpoint, so the test proves nothing"
    assert all(named_after), "a recorded checkpoint hides that the shared page has a newer text"
    assert _is_current(tmp_path)


@pytest.mark.usefixtures("managed_runtime")
@pytest.mark.parametrize("publishes", [True, False], ids=["published", "declined"])
def test_a_page_filed_during_a_full_pass_is_found_before_the_pass_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, publishes: bool
) -> None:
    """The old catalogue keeps serving, and it takes the rows that filing writes during the pass."""
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    store = lexstore.get_store(tmp_path)
    filed = tmp_path / "Knowledge Base" / "Sources" / "Articles" / "during.md"
    owed = tmp_path / "Knowledge Base" / "Notes" / "owed.md"
    real = store._build_and_publish
    during = {}

    def search() -> list[str]:
        find_module.reset_page_and_result_caches()
        return delta._keyword(tmp_path, "duringtoken")

    def build(*args, **kwargs):
        for page, token in ((filed, "duringtoken"), (owed, "owedtoken")):
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text(_source_text(token), encoding="utf-8")
        freshness.on_files_changed(tmp_path, changed=[filed, owed])
        stored = store.catalog_checkpoint("kb")
        _write_rows(tmp_path, [filed])
        during["found"] = search()
        during["checkpoint_stood_still"] = store.catalog_checkpoint("kb") == stored
        return real(*args, **kwargs) if publishes else False

    monkeypatch.setattr(store, "_build_and_publish", build)
    # In the service the one repair worker runs this pass, so a search cannot start a catch-up beside it.
    monkeypatch.setattr(lexstore, "_schedule_runtime_catalog_repair", lambda *_args, **_kwargs: None)
    assert store.rebuild_atomic() is publishes

    assert during == {"found": [_rel(tmp_path, filed)], "checkpoint_stood_still": True}
    assert search() == [_rel(tmp_path, filed)]
