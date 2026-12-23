"""The word index's catch-up while an import keeps filing pages.

A catch-up replays the pages that the stored checkpoint misses. When it cannot record any progress,
the worker rebuilds the whole catalogue, and the stored checkpoint stands still until that pass ends.

The tests state what a person can already find while the checkpoint stands still, and what a later
repair of the catch-up must not break. That repair is task 7.1 of the OpenSpec change
`keep-recall-available-during-pending-recovery`.

Filing writes the row of each page itself. When the index is too busy to take it, the derived worker
writes it soon after, and the last tests hold that worker to its limits.
"""

from __future__ import annotations

import contextlib
import hashlib
import queue
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import test_pending_recall_delta as delta
from test_adoption_paging import _stage
from test_lexical_deferred_upsert import (
    _clean_repair_state,  # noqa: F401
    _wait_for_flight_end,
    live_catalogue,  # noqa: F401
)
from test_pending_recall_delta import _lane2_state, managed_runtime  # noqa: F401

from evermatter import adoption_run, derived_drain, derived_receipts, freshness, lexstore, vault
from evermatter import find as find_module

pytestmark = pytest.mark.skipif(not lexstore.fts5_available(), reason="SQLite build lacks FTS5")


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


def test_rows_that_filing_writes_first_already_keep_the_catch_up_going(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_catalogue  # noqa: F811
) -> None:
    """Each new page has its row before the next round is planned, so the catch-up records progress.

    Three steps are the budget. The import files a batch during each, and rewrites the shared page in the last.
    """
    store, shared, _removed = live_catalogue
    filing = _Import(tmp_path, shared)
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
            filing.file(shared=len(steps) == 3, rows=True)
        return real(paths, **kwargs)

    monkeypatch.setattr(store, "retry_deferred_upsert", step)
    before = store.catalog_checkpoint("kb")
    lexstore.request_lag_repair(tmp_path)
    assert _wait_for_flight_end(tmp_path)
    assert _is_current(tmp_path)
    assert lexstore.search_bm25(tmp_path, "filedtoken4x2", k=3, scope="kb")
    assert passes == []
    assert recorded and recorded[0].generation > before.generation


def test_a_failed_proof_that_no_write_explains_still_rebuilds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_catalogue  # noqa: F811
) -> None:
    """What the full pass protects: the checkpoint did not move, so the catalogue itself is in doubt."""
    store, shared, _removed = live_catalogue
    _Import(tmp_path, shared).file(shared=True)
    passes = _count_full_passes(monkeypatch, store)
    real = lexstore._admit_if_current
    asked = []

    def refuse_once(root: Path) -> bool:
        asked.append(True)
        return len(asked) > 1 and real(root)

    monkeypatch.setattr(lexstore, "_admit_if_current", refuse_once)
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


@contextlib.contextmanager
def _busy_index(root: Path) -> Iterator[None]:
    """Another thread holds the write barrier of the word index, as a publish does."""
    taken, done = threading.Event(), threading.Event()

    def hold() -> None:
        with vault.vault_creation_lock(root, "lexical-catalog-publication", timeout=5):
            taken.set()
            done.wait(60)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert taken.wait(5)
        yield
    finally:
        done.set()
        holder.join()


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Path], queue.Queue]]:
    """Starts the derived worker with a pass that only reports the time it got and the time it began."""
    started: list[derived_drain.DerivedDrain] = []
    passes: queue.Queue[tuple[float, float]] = queue.Queue()

    def one_pass(*_args: object, now: float, **_kwargs: object) -> int:
        passes.put((now, time.time()))
        return 0

    monkeypatch.setattr(derived_drain, "drain_once", one_pass)
    for counter in ("due_component_count", "recoverable_batch_count", "stranded_batch_count"):
        monkeypatch.setattr(derived_receipts, counter, lambda *_args, **_kwargs: 0)

    def start(root: Path) -> queue.Queue:
        started.append(derived_drain.DerivedDrain(root).start())
        return passes

    yield start
    for drain in started:
        drain.stop(timeout=10)


def _filed_while_busy(root: Path, monkeypatch: pytest.MonkeyPatch, token: str = "latetoken") -> str:
    """File a page whose row write misses the barrier, so the row is owed."""
    page = root / "Knowledge Base" / "Sources" / "Articles" / f"{token}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(_source_text(token), encoding="utf-8")
    freshness.on_files_changed(root, changed=[page])
    with monkeypatch.context() as short, _busy_index(root):
        short.setattr(lexstore, "_PUBLICATION_TIMEOUT_BACKGROUND", 0.05)
        assert not lexstore.record_payload_commit(root, [_rel(root, page)])
    assert _row(root, _rel(root, page)) is None
    return _rel(root, page)


def _row(root: Path, rel: str) -> str | None:
    return lexstore.get_store(root).page_content_hashes([rel])[rel]


def _digest(root: Path, rel: str) -> str:
    return hashlib.sha256((root / rel).read_bytes()).hexdigest()


@pytest.fixture
def primed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    delta._seed_corpus(tmp_path)
    delta._prime(tmp_path)
    # The repair worker is busy with a whole build, so it writes none of these rows.
    monkeypatch.setattr(lexstore, "_schedule_runtime_catalog_repair", lambda *_args, **_kwargs: None)
    return tmp_path


@pytest.mark.usefixtures("managed_runtime")
def test_the_derived_worker_writes_a_row_that_filing_missed_while_a_full_pass_runs(
    primed: Path, monkeypatch: pytest.MonkeyPatch, worker
) -> None:
    store = lexstore.get_store(primed)
    real = store._build_and_publish
    during = {}

    def build(*args, **kwargs):
        rel = _filed_while_busy(primed, monkeypatch)
        worker(primed).get(timeout=20)
        find_module.reset_page_and_result_caches()
        during.update(row=_row(primed, rel) == _digest(primed, rel), found=delta._keyword(primed, "latetoken") == [rel])
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "_build_and_publish", build)
    assert store.rebuild_atomic() is True
    assert during == {"row": True, "found": True}


def test_a_busy_index_takes_nothing_from_the_pass_and_the_row_stays_owed(
    primed: Path, monkeypatch: pytest.MonkeyPatch, worker
) -> None:
    rel = _filed_while_busy(primed, monkeypatch)
    monkeypatch.setattr(derived_drain, "OWED_ROWS_WAIT_SECONDS", 1.5)
    store = lexstore.get_store(primed)
    attempts: list[float] = []
    lock = store._publication_lock

    def recorded(timeout: float):
        attempts.append(timeout)
        return lock(timeout=timeout)

    monkeypatch.setattr(store, "_publication_lock", recorded)
    with _busy_index(primed):
        began = time.time()
        passes = worker(primed)
        clock, pass_began = passes.get(timeout=20)
    assert pass_began - began >= 1.4, "the worker waited for the index first"
    assert pass_began - clock < 0.5
    assert len(attempts) >= 2 and max(attempts) <= 1.0
    assert _row(primed, rel) is None

    derived_drain.signal(primed)
    passes.get(timeout=20)
    assert _row(primed, rel) == _digest(primed, rel)


def test_one_file_call_waits_for_a_busy_index_once(primed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each of the three chunks writes rows and looks for duplicates, and each of those steps may wait."""
    monkeypatch.setattr(adoption_run, "APPLY_CHUNK_ITEMS", 1)
    monkeypatch.setattr(lexstore, "_PUBLICATION_TIMEOUT_BACKGROUND", 1.0)
    store = lexstore.get_store(primed)
    waits: list[float] = []
    lock = store._publication_lock

    def recorded(timeout: float):
        waits.append(timeout)
        return lock(timeout=timeout)

    monkeypatch.setattr(store, "_publication_lock", recorded)
    for name in ("first", "second"):
        waits.clear()
        staged = _stage(primed, {f"{name}{number}.txt": f"Invented {name} {number}.".encode() for number in range(3)})
        with _busy_index(primed):
            reply = adoption_run.file(primed, path=staged)
        assert reply["progress"]["filed"] == 3, reply
        long = [wait for wait in waits if wait > lexstore._PUBLICATION_TIMEOUT_FOREGROUND]
        assert long == [1.0] and len(waits) > 3, name


def test_a_stop_ends_the_wait_for_a_busy_index(
    primed: Path, monkeypatch: pytest.MonkeyPatch, worker
) -> None:
    _filed_while_busy(primed, monkeypatch)
    monkeypatch.setattr(derived_drain, "OWED_ROWS_WAIT_SECONDS", 30.0)
    store = lexstore.get_store(primed)
    waiting = threading.Event()
    lock = store._publication_lock

    def recorded(timeout: float):
        waiting.set()
        return lock(timeout=timeout)

    monkeypatch.setattr(store, "_publication_lock", recorded)
    with _busy_index(primed):
        passes = worker(primed)
        assert waiting.wait(20)
        derived_drain._ACTIVE[derived_drain._key(primed)].stop(timeout=2)
    assert passes.empty()


def test_a_turn_with_no_row_owed_opens_no_page(primed: Path, monkeypatch: pytest.MonkeyPatch, worker) -> None:
    rel = _filed_while_busy(primed, monkeypatch)
    read = Path.read_bytes
    opened: list[str] = []

    def recorded(self: Path) -> bytes:
        if self.suffix == ".md":
            opened.append(self.name)
        return read(self)

    monkeypatch.setattr(Path, "read_bytes", recorded)
    passes = worker(primed)
    passes.get(timeout=20)
    assert opened and _row(primed, rel) == _digest(primed, rel)
    opened.clear()
    derived_drain.signal(primed)
    passes.get(timeout=20)
    assert opened == []


def test_a_page_that_a_door_has_yet_to_write_stays_owed(primed: Path, worker) -> None:
    """The worker runs beside the doors, so a missing file is no proof that the page is gone."""
    page = primed / "Knowledge Base" / "Sources" / "Articles" / "soontoken.md"
    rel = _rel(primed, page)
    assert not lexstore.record_payload_commit(primed, [rel])
    passes = worker(primed)
    passes.get(timeout=20)
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(_source_text("soontoken"), encoding="utf-8")
    derived_drain.signal(primed)
    passes.get(timeout=20)
    assert _row(primed, rel) == _digest(primed, rel)


def test_a_page_that_is_missed_again_during_a_retry_stays_owed(
    primed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rel = _filed_while_busy(primed, monkeypatch)
    store = lexstore.get_store(primed)
    apply = store._apply_payload_commits
    turns: list[str] = []

    def missed_again(paths: list[str], **options) -> list[str]:
        turns.append(rel)
        if len(turns) == 1:
            missing = apply(paths, **options)
            assert not store.record_payload_commit([rel])
            return missing
        return [rel] if len(turns) == 2 else apply(paths, **options)

    monkeypatch.setattr(store, "_apply_payload_commits", missed_again)
    assert store.retry_payload_commits()
    assert store.retry_payload_commits() and len(turns) == 3
    assert store.retry_payload_commits() and len(turns) == 3


def test_a_source_that_kept_its_payload_gets_a_row_of_its_new_text(
    primed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Filing adds the path of a second copy to the Source, and its payload stays the same."""
    rel = "Knowledge Base/Sources/Articles/twice.md"
    page = primed / rel
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(_source_text("twicetoken"), encoding="utf-8")
    freshness.on_files_changed(primed, changed=[page])
    _write_rows(primed, [page])
    page.write_text(_source_text("twicetoken").replace("status: active\n", "status: active\ntags: [copied]\n"), encoding="utf-8")
    freshness.on_files_changed(primed, changed=[page])
    assert _row(primed, rel) != _digest(primed, rel)

    assert lexstore.record_payload_commit(primed, [rel])
    assert _row(primed, rel) == _digest(primed, rel)

    def written(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("an exact row was written again")

    monkeypatch.setattr(lexstore.LexicalStore, "upsert_paths", written)
    assert lexstore.record_payload_commit(primed, [rel])
