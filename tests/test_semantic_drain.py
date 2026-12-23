"""Service recovery must leave a small-save caller beside one bulk parent."""
from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import deferred_index, embeddings, index_sync, runtime_resources


def test_final_join_includes_a_bulk_worker_assigned_while_dispatcher_exits(tmp_path):
    """Shutdown must join work the dispatcher assigns after final joining begins."""
    from evermatter import semantic_drain

    owner = semantic_drain.SemanticDrain(tmp_path)
    release_dispatcher = threading.Event()
    bulk_started = threading.Event()
    release_bulk = threading.Event()
    joined = threading.Event()
    joining_dispatcher = threading.Event()

    class Dispatcher(threading.Thread):
        def join(self, *args, **kwargs):
            joining_dispatcher.set()
            return super().join(*args, **kwargs)

    def bulk():
        bulk_started.set()
        assert release_bulk.wait(3)

    def dispatch():
        assert release_dispatcher.wait(3)
        owner._bulk_thread = threading.Thread(target=bulk, daemon=True)
        owner._bulk_thread.start()

    owner._thread = Dispatcher(target=dispatch, daemon=True)
    owner._thread.start()
    joining = threading.Thread(target=lambda: (owner.join(), joined.set()), daemon=True)
    joining.start()
    try:
        assert joining_dispatcher.wait(2)
        release_dispatcher.set()
        assert bulk_started.wait(2)
        assert not joined.wait(0.02)
        release_bulk.set()
        joining.join(2)
        assert joined.is_set()
        assert not owner._alive()
    finally:
        release_dispatcher.set()
        release_bulk.set()
        joining.join(3)
        owner.join()


def test_small_receipt_publishes_while_bulk_parent_is_still_running(vault: Path, monkeypatch) -> None:
    """The former whole-parent replay owner left every new small save behind it."""
    from evermatter import semantic_drain

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    bulk = vault / "Knowledge Base/bulk.md"
    small = vault / "Knowledge Base/small.md"
    bulk.write_text("# Bulk\n\n" + "paragraph\n\n" * 300, encoding="utf-8")
    small.write_text("# Small\n\nA new fact.\n", encoding="utf-8")
    bulk_started = threading.Event()
    finish_bulk = threading.Event()
    small_published = threading.Event()
    gate = runtime_resources.ModelAdmissionGate(2)

    def execute(root, paths, **kwargs):
        with gate.admission():
            with gate.execution():
                if paths == [bulk]:
                    bulk_started.set()
            if paths == [bulk]:
                assert finish_bulk.wait(timeout=5)
            with gate.execution():
                if paths == [small]:
                    assert not finish_bulk.is_set()
                    small_published.set()
        return SimpleNamespace(status="completed", code="embedding_upsert_completed", publication=SimpleNamespace(current=lambda _root: True))

    monkeypatch.setattr(embeddings, "upsert_after_write_status", execute)
    deferred_index.add_receipts(vault, [bulk.relative_to(vault).as_posix()])
    owner = semantic_drain.start(vault)
    try:
        assert owner is not None and bulk_started.wait(timeout=5)
        semantic_drain.request(vault, [small], edited=True)
        assert small_published.wait(timeout=5)
        assert not finish_bulk.is_set()
        assert deferred_index.snapshot(vault, paths={bulk.relative_to(vault).as_posix()})
    finally:
        finish_bulk.set()
        if owner is not None:
            owner.stop(timeout=5)


def test_durable_small_receipt_wakes_without_waiting_for_terminal(vault: Path, monkeypatch) -> None:
    """Slow terminal/advisory work must not leave published debt unhinted."""
    from evermatter import semantic_drain, writer_lease

    target = vault / "Knowledge Base/small.md"
    target.write_text("# Small\n\nA new fact.\n", encoding="utf-8")
    rel = target.relative_to(vault).as_posix()
    notified = []

    def signal(root, paths):
        # Wake-up carries only a hint for rows already durably committed.
        assert [row.rel_path for row in deferred_index.snapshot(root)] == [rel]
        notified.extend(paths)

    monkeypatch.setattr(semantic_drain, "signal", signal)
    monkeypatch.setattr(embeddings, "upsert_after_write_status", lambda *a, **kw: pytest.fail("inline encode"))
    token = writer_lease._ACTIVE_POST_TERMINAL_HOUSEKEEPING.set([])
    try:
        assert semantic_drain.request(vault, [target], edited=True) == 1
        assert notified == [rel]
    finally:
        writer_lease._ACTIVE_POST_TERMINAL_HOUSEKEEPING.reset(token)


def test_stopped_attempt_cannot_retire_or_delay_a_superseding_edit(vault: Path, monkeypatch) -> None:
    """Shutdown during encoding leaves exact newer custody intact for restart."""
    from evermatter import semantic_drain

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    target = vault / "Knowledge Base/bulk.md"
    target.write_text("# Bulk\n\n" + "paragraph\n\n" * 300, encoding="utf-8")
    rel = target.relative_to(vault).as_posix()
    begun = threading.Event()
    release = threading.Event()

    def execute(*args, **kwargs):
        begun.set()
        assert release.wait(timeout=5)
        return SimpleNamespace(status="completed", code="embedding_upsert_completed", publication=SimpleNamespace(current=lambda _root: False))

    monkeypatch.setattr(embeddings, "upsert_after_write_status", execute)
    deferred_index.add_receipts(vault, [rel])
    owner = semantic_drain.start(vault)
    try:
        assert owner is not None and begun.wait(timeout=5)
        target.write_text("# Changed\n", encoding="utf-8")
        [newer] = deferred_index.add_receipts(vault, [rel])
        with pytest.raises(RuntimeError, match="still running"):
            owner.stop(timeout=0.01)
        release.set()
        owner.stop(timeout=5)
        [retained] = deferred_index.snapshot(vault)
        assert retained.revision == newer.revision
        assert retained.attempt_count == 0
    finally:
        release.set()
        if owner is not None:
            owner.stop(timeout=5)


def test_service_replay_leaves_exact_custody_to_the_single_owner(vault: Path, monkeypatch) -> None:
    """Warmup and reconcile must neither encode nor retire debt from mtime."""
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    target = vault / "Knowledge Base/replay.md"
    target.write_text("# Replay\n", encoding="utf-8")
    rel = target.relative_to(vault).as_posix()
    [receipt] = deferred_index.add_receipts(vault, [rel])
    monkeypatch.setattr(embeddings, "upsert_after_write_status", lambda *a, **kw: pytest.fail("competing encoder"))
    monkeypatch.setattr(deferred_index, "inspect_embedding_freshness", lambda *a, **kw: {rel: deferred_index.EmbeddingFreshness.CURRENT})
    assert index_sync.replay_deferred_embedding(vault, [target], [receipt]).status == "deferred"
    assert index_sync.drain_deferred_work(vault, limit=4) == 0
    assert deferred_index.snapshot(vault) == [receipt]


def test_service_derived_custody_waits_for_exact_publication(vault: Path, monkeypatch) -> None:
    """Queue handoff and component memo cannot stand in for indexed after-state."""
    from evermatter import semantic_drain
    from evermatter.derived_receipts import DerivedComponent

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    target = vault / "Knowledge Base/derived.md"
    target.write_text("# Derived\n", encoding="utf-8")
    rel = target.relative_to(vault).as_posix()
    receipt = SimpleNamespace(batch_id="test-batch", canonical_generation="test-generation", paths=[SimpleNamespace(rel_path=rel, before_hash="before", after_hash="after")])
    monkeypatch.setattr(index_sync, "upsert_after_write", lambda *a, **kw: pytest.fail("component replay re-encoded"))
    monkeypatch.setattr(semantic_drain, "publication_ready", lambda *a, **kw: False)
    assert index_sync.converge_derived_component(vault, receipt, DerivedComponent.EMBEDDINGS) == "pending"
    [original] = deferred_index.snapshot(vault)
    assert index_sync.converge_derived_component(vault, receipt, DerivedComponent.EMBEDDINGS) == "pending"
    assert deferred_index.snapshot(vault) == [original]
    monkeypatch.setattr(semantic_drain, "publication_ready", lambda *a, **kw: kw.get("expected_hash") == "after")
    assert index_sync.converge_derived_component(vault, receipt, DerivedComponent.EMBEDDINGS) is True


def test_occupied_bulk_receipts_do_not_consume_small_execution_slots(vault: Path, monkeypatch) -> None:
    """A lost/coalesced hint must not leave small debt behind skipped imports."""
    from evermatter import semantic_drain

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    paths = []
    for number in range(semantic_drain.TURN_LIMIT + 2):
        path = vault / f"Knowledge Base/import-{number:02d}.md"
        path.write_text("# Import\n\n" + "bulk text\n" * 200, encoding="utf-8")
        paths.append(path.relative_to(vault).as_posix())
    small = vault / "Knowledge Base/z-small.md"
    small.write_text("# Small\n\nCurrent fact.\n", encoding="utf-8")
    paths.append(small.relative_to(vault).as_posix())
    deferred_index.add_receipts(vault, paths)
    owner = semantic_drain.SemanticDrain(vault)
    owner._bulk_path = paths[0]
    executed = []
    monkeypatch.setattr(owner, "_execute", lambda receipt, *_args: executed.append(receipt.rel_path))
    owner._turn()
    assert executed == [paths[-1]]


@pytest.mark.parametrize("bulk_name, save_prefix", [("a-import", "z-save"), ("z-import", "a-save")])
def test_continuous_small_hints_cannot_starve_older_durable_bulk(vault: Path, monkeypatch, bulk_name, save_prefix) -> None:
    """Fresh saves must leave an admission opportunity for unhinted import debt."""
    from evermatter import semantic_drain

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    bulk = vault / f"Knowledge Base/{bulk_name}.md"
    bulk.write_text("# Import\n\n" + "bulk text\n" * 200, encoding="utf-8")
    bulk_rel = bulk.relative_to(vault).as_posix()
    deferred_index.add_receipts(vault, [bulk_rel])
    owner = semantic_drain.SemanticDrain(vault)
    completed = set()

    def execute(_root, paths, **_kwargs):
        completed.add(paths[0].relative_to(vault).as_posix())
        return SimpleNamespace(status="completed", code="embedding_upsert_completed", publication=SimpleNamespace(current=lambda _root: True))

    monkeypatch.setattr(embeddings, "upsert_after_write_status", execute)
    try:
        for turn in range(3):
            rels = []
            for number in range(semantic_drain.TURN_LIMIT):
                path = vault / f"Knowledge Base/{save_prefix}-{turn}-{number}.md"
                path.write_text("# Save\n\nA new fact.\n", encoding="utf-8")
                rels.append(path.relative_to(vault).as_posix())
            deferred_index.add_receipts(vault, rels)
            owner.signal(rels)
            owner._turn()
            if owner._bulk_thread is not None:
                owner._bulk_thread.join(timeout=5)
        assert bulk_rel in completed
        assert any(rel != bulk_rel for rel in completed)
        assert not deferred_index.snapshot(vault, paths={bulk_rel})
    finally:
        owner.stop(timeout=5)


def test_scan_revisits_skipped_bulk_despite_refusals_and_continuous_arrivals(vault: Path, monkeypatch) -> None:
    """Hint overflow and a tied clock must not strand bulk behind a moving tail."""
    from evermatter import semantic_drain

    monkeypatch.setattr(deferred_index.time, "time", lambda: 1000.0)
    monkeypatch.setattr(semantic_drain, "preparation_policy", lambda _root: "policy")
    owner = semantic_drain.SemanticDrain(vault)
    owner._bulk_path = "occupied"
    bulk_rel = "Knowledge Base/z-bulk.md"
    bulk_examined = threading.Event()
    completed = []
    arrivals = set()

    def queue(rel):
        path = vault / rel
        path.write_text("# Input\n\nA fact.\n", encoding="utf-8")
        [receipt] = deferred_index.add_receipts(vault, [rel])
        return receipt

    for number in range(semantic_drain.SCAN_LIMIT):
        receipt = queue(f"Knowledge Base/a-refused-{number:03d}.md")
        deferred_index.retry_semantic(
            vault, receipt, failure_code="resource_budget_exceeded",
            input_signature=semantic_drain._input_signature(vault / receipt.rel_path),
            policy="policy",
        )
    initial = [f"Knowledge Base/a-save-0000-{number:03d}.md" for number in range(semantic_drain.SCAN_LIMIT)]
    for rel in initial:
        queue(rel)
    queue(bulk_rel)
    owner.signal(initial)

    def classify(_root, path):
        if path.relative_to(vault).as_posix() == bulk_rel:
            bulk_examined.set()
            return False
        return True

    def execute(receipt, *_args):
        completed.append(receipt.rel_path)
        assert deferred_index.clear_receipts(vault, [receipt]) == 1

    monkeypatch.setattr(semantic_drain, "_small_parent", classify)
    monkeypatch.setattr(owner, "_execute", execute)
    try:
        for turn in range(1, 65):
            fresh = [f"Knowledge Base/a-save-{turn:04d}-{number:03d}.md" for number in range(semantic_drain.TURN_LIMIT)]
            arrivals.update(fresh)
            for rel in fresh:
                queue(rel)
            owner.signal(fresh)
            before = len(completed)
            owner._turn()
            if owner._bulk_thread is not None:
                owner._bulk_thread.join(timeout=5)
            assert len(completed) - before <= semantic_drain.TURN_LIMIT
            assert any(rel != bulk_rel for rel in completed[before:])
            if bulk_examined.is_set():
                owner._bulk_path = None
            if bulk_rel in completed:
                break
        assert bulk_examined.is_set()
        assert bulk_rel in completed
        assert arrivals.intersection(completed)
        assert not deferred_index.snapshot(vault, paths={bulk_rel})
    finally:
        owner.stop(timeout=5)


def _loop_sleeps(owner, turns: int) -> list[float]:
    """How long the real `_run` loop sleeps after each of its first `turns` turns."""
    sleeps: list[float] = []

    class Wake:
        def wait(self, timeout=None):
            sleeps.append(timeout)
            if len(sleeps) > turns:
                owner._stop.set()

        def clear(self):
            pass

        def set(self):
            pass

    owner._wake = Wake()
    owner._run()
    return sleeps[1:]  # the first wait is the startup sleep, before any turn


def _queue_refused(vault: Path, count: int, *, policy: str = "policy") -> None:
    from evermatter import semantic_drain

    for number in range(count):
        rel = f"Knowledge Base/refused-{number:03d}.md"
        (vault / rel).write_text("# Input\n\nA fact.\n", encoding="utf-8")
        [receipt] = deferred_index.add_receipts(vault, [rel])
        deferred_index.retry_semantic(
            vault, receipt, failure_code="resource_budget_exceeded",
            input_signature=semantic_drain._input_signature(vault / rel), policy=policy,
        )


def test_input_gated_refusal_does_not_drive_the_one_second_cadence(vault: Path, monkeypatch) -> None:
    """A parent refused for budget waits for changed input; rescanning it every second is idle CPU."""
    from evermatter import semantic_drain

    monkeypatch.setattr(semantic_drain, "preparation_policy", lambda _root: "policy")
    _queue_refused(vault, 1)
    assert _loop_sleeps(semantic_drain.SemanticDrain(vault), turns=2) == [semantic_drain.IDLE_POLL_SECONDS] * 2


def test_refused_backlog_filling_exactly_one_page_settles_to_the_idle_poll(vault: Path, monkeypatch) -> None:
    """A last page that is exactly full is still the end of the sweep, not a reason to poll at 1 Hz."""
    from evermatter import semantic_drain

    monkeypatch.setattr(semantic_drain, "preparation_policy", lambda _root: "policy")
    _queue_refused(vault, semantic_drain.SCAN_LIMIT)
    assert _loop_sleeps(semantic_drain.SemanticDrain(vault), turns=2) == [semantic_drain.IDLE_POLL_SECONDS] * 2


def test_retry_written_behind_the_sweep_cursor_wakes_the_loop_when_due(vault: Path, monkeypatch) -> None:
    """A retry on an already-swept row is still due on time; a backlog past one page keeps the fast cadence."""
    import time

    from evermatter import semantic_drain

    monkeypatch.setattr(semantic_drain, "preparation_policy", lambda _root: "policy")
    _queue_refused(vault, semantic_drain.SCAN_LIMIT + 1)
    owner = semantic_drain.SemanticDrain(vault)
    assert owner._turn() == (False, semantic_drain.RETRY_POLL_SECONDS)
    [first] = deferred_index.snapshot(vault, paths={"Knowledge Base/refused-000.md"})
    deferred_index.retry_semantic(vault, first, failure_code="preparation_busy", now=time.time())
    progressed, wait = owner._turn()
    assert not progressed
    assert wait < semantic_drain.IDLE_POLL_SECONDS / 2


def test_time_gated_retry_wakes_the_loop_when_it_falls_due(vault: Path, monkeypatch) -> None:
    """Dropping the cadence must not park a due retry behind a full idle poll."""
    import time

    from evermatter import semantic_drain

    monkeypatch.setattr(semantic_drain, "preparation_policy", lambda _root: "policy")
    rel = "Knowledge Base/retry.md"
    (vault / rel).write_text("# Input\n\nA fact.\n", encoding="utf-8")
    [receipt] = deferred_index.add_receipts(vault, [rel])
    deferred_index.retry_semantic(vault, receipt, failure_code="embedding_failed", now=time.time() + 4.0)
    [sleep] = _loop_sleeps(semantic_drain.SemanticDrain(vault), turns=1)
    assert 3.0 < sleep <= 5.0


def test_receipt_held_back_by_the_occupied_bulk_slot_idles_and_the_bulk_finishing_wakes_the_drain(
    vault: Path, monkeypatch
) -> None:
    """Polling cannot free the slot; the bulk thread's own wake is what resumes the sweep."""
    from evermatter import semantic_drain

    monkeypatch.setattr(semantic_drain, "preparation_policy", lambda _root: "policy")
    monkeypatch.setattr(semantic_drain, "_small_parent", lambda *_a: False)
    monkeypatch.setattr(semantic_drain.SemanticDrain, "_execute", lambda *_a: None)
    rel = "Knowledge Base/bulk.md"
    (vault / rel).write_text("# Bulk\n\nA fact.\n", encoding="utf-8")
    [receipt] = deferred_index.add_receipts(vault, [rel])
    owner = semantic_drain.SemanticDrain(vault)
    owner._bulk_path = "Knowledge Base/other.md"
    assert _loop_sleeps(owner, turns=1) == [semantic_drain.IDLE_POLL_SECONDS]

    owner = semantic_drain.SemanticDrain(vault)
    owner._bulk_path = "Knowledge Base/other.md"
    owner._bulk(receipt, "signature", "policy")
    assert owner._bulk_path is None
    assert owner._wake.is_set()


@pytest.mark.parametrize("name", ["log.md", "index.md"])
def test_a_page_that_is_never_embedded_owes_no_semantic_work(vault: Path, monkeypatch, name) -> None:
    """Nothing publishes vectors for such a page, so a queued row would be retried without end."""
    from evermatter import semantic_drain
    from evermatter.derived_receipts import DerivedComponent

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    target = vault / "Knowledge Base" / name
    target.write_text("# Navigation\n", encoding="utf-8")
    rel = target.relative_to(vault).as_posix()
    receipt = SimpleNamespace(batch_id="batch", canonical_generation="generation", paths=[
        SimpleNamespace(rel_path=rel, before_hash="before", after_hash="after")])

    assert semantic_drain.request(vault, [target], edited=True) == 0
    assert index_sync.converge_derived_component(vault, receipt, DerivedComponent.EMBEDDINGS) is True
    assert deferred_index.snapshot(vault) == []


def test_a_stuck_row_for_a_page_that_is_never_embedded_is_retired(vault: Path, monkeypatch) -> None:
    """An earlier release could leave such a row, so the next read of the queue drops it."""
    log = vault / "Knowledge Base/log.md"
    log.write_text("# Log\n", encoding="utf-8")
    rel = log.relative_to(vault).as_posix()
    with monkeypatch.context() as earlier_release:
        earlier_release.setattr(deferred_index, "_semantic_admission", lambda *_: True)
        [stuck] = deferred_index.add_receipts(vault, [rel])
        deferred_index.retry_semantic(vault, stuck, failure_code="embedding_failed")
        assert [row.rel_path for row in deferred_index.snapshot(vault)] == [rel]

    assert deferred_index.snapshot(vault) == []


class _HandoverBatches:
    """Batches of real pages and queue rows, with publication decided by the test.

    ``proofs`` lists the pages that a component call proves itself (they name the
    after hash), ``requests`` the pages of each hand-over.
    """

    def __init__(self, vault: Path, monkeypatch) -> None:
        from evermatter import semantic_drain

        self.vault = vault
        self.published: dict[str, str] = {}
        self.proofs: list[str] = []
        self.requests: list[list[str]] = []
        request = semantic_drain.request

        def publication_ready(_root, rel, *, expected_hash=None, claims_required=False):
            if expected_hash is not None:
                self.proofs.append(rel)
            held = self.published.get(rel)
            return held is not None and (expected_hash is None or held == expected_hash)

        def counted(root, paths, **kwargs):
            self.requests.append([path.relative_to(root).as_posix() for path in paths])
            return request(root, paths, **kwargs)

        monkeypatch.setattr(semantic_drain, "publication_ready", publication_ready)
        monkeypatch.setattr(semantic_drain, "request", counted)

    def batch(self, batch_id: str, rels: list[str]) -> SimpleNamespace:
        for rel in rels:
            (self.vault / rel).write_text(f"# Page\n\nWritten by {batch_id}.\n", encoding="utf-8")
        return SimpleNamespace(
            batch_id=batch_id, canonical_generation=f"generation-{batch_id}",
            paths=[SimpleNamespace(rel_path=rel, before_hash=None, after_hash=f"{batch_id}:{rel}") for rel in rels],
        )

    def finish(self, batch: SimpleNamespace, *rels: str) -> None:
        """What the vector worker does: publish the page, then retire its row."""
        for rel in rels:
            self.published[rel] = f"{batch.batch_id}:{rel}"
            self.lose_row(rel)

    def lose_row(self, rel: str) -> None:
        deferred_index.clear_receipts(self.vault, deferred_index.snapshot(self.vault, paths={rel}))

    def queued(self) -> set[str]:
        return {row.rel_path for row in deferred_index.snapshot(self.vault)}

    def call(self, batch: SimpleNamespace, component: str = "embeddings"):
        """One component call: its answer, the pages it proved and its hand-overs."""
        from evermatter.derived_receipts import DerivedComponent

        self.proofs.clear()
        self.requests.clear()
        answer = index_sync.converge_derived_component(self.vault, batch, DerivedComponent(component))
        return answer, list(self.proofs), list(self.requests)


HANDOVER_PAGES = [f"Knowledge Base/handover-{number}.md" for number in range(4)]


@pytest.fixture
def handover(vault: Path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.delenv("EVERMATTER_CLAIM_LEVEL", raising=False)
    index_sync.reset_derived_fanout_memo()
    yield _HandoverBatches(vault, monkeypatch)
    index_sync.reset_derived_fanout_memo()


def test_a_waiting_batch_is_handed_over_once_and_proves_one_page_per_call(handover, monkeypatch) -> None:
    """Every repeat of the hand-over proves the whole batch again for nothing."""
    first, *_rest = HANDOVER_PAGES
    batch = handover.batch("waiting", HANDOVER_PAGES)
    assert handover.call(batch) == ("pending", [first], [HANDOVER_PAGES])
    assert handover.queued() == set(HANDOVER_PAGES)
    # A queued page is looked up with a read: no call takes the queue's write lock.
    monkeypatch.setattr(deferred_index, "_add_receipts", lambda *a, **kw: pytest.fail("queue write"))
    monkeypatch.setattr(deferred_index, "_clear", lambda *a, **kw: pytest.fail("queue write"))
    for _ in range(9):
        assert handover.call(batch) == ("pending", [first], [])


def test_another_component_reuses_the_hand_over_and_required_claims_have_their_own(handover, monkeypatch) -> None:
    """The queue is asked once per value of claims_required, whichever component comes first."""
    from evermatter import claims

    monkeypatch.setattr(claims, "claim_level_enabled", lambda: True)
    monkeypatch.setattr(index_sync, "upsert_after_write", lambda *a, **kw: SimpleNamespace(
        reconcile_required=False, components=(SimpleNamespace(component="lexstore", outcome="completed"),)))
    batch = handover.batch("components", HANDOVER_PAGES)
    assert handover.call(batch, "lexstore") == (True, [], [HANDOVER_PAGES])
    assert handover.call(batch) == ("pending", HANDOVER_PAGES[:1], [])
    assert handover.call(batch, "claims") == ("pending", HANDOVER_PAGES[:1], [HANDOVER_PAGES])
    assert handover.call(batch, "claims") == ("pending", HANDOVER_PAGES[:1], [])


def test_a_finished_page_moves_the_batch_on_to_the_next_page_only(handover) -> None:
    first, second, third, fourth = HANDOVER_PAGES
    batch = handover.batch("moving", HANDOVER_PAGES)
    handover.call(batch)
    handover.finish(batch, first)
    assert handover.call(batch) == ("pending", [first, second], [])
    assert handover.call(batch) == ("pending", [second], [])
    # The last call proves its own pages once, then those only an earlier call proved.
    handover.finish(batch, second, third, fourth)
    assert handover.call(batch) == (True, [second, third, fourth, first], [])
    assert not index_sync._semantic_handovers


def test_lost_queue_rows_of_unfinished_pages_are_put_back(handover) -> None:
    """Without its row no worker ever publishes the page, and the batch would wait for ever."""
    first, second, third, fourth = HANDOVER_PAGES
    batch = handover.batch("lost", HANDOVER_PAGES)
    handover.call(batch)
    [kept] = deferred_index.snapshot(handover.vault, paths={second})
    handover.lose_row(first)
    handover.lose_row(third)
    assert handover.call(batch) == ("pending", [first], [[first, third]])
    assert handover.queued() == set(HANDOVER_PAGES)
    assert deferred_index.snapshot(handover.vault, paths={second}) == [kept]

    handover.lose_row(fourth)
    assert handover.call(batch) == ("pending", [first], [])
    handover.finish(batch, first, second, third)
    assert handover.call(batch) == ("pending", [first, second, third, fourth], [[fourth]])
    assert handover.queued() == {fourth}


def test_a_page_that_loses_its_proof_again_holds_the_batch_back(handover) -> None:
    """The memory of a proof is never the proof: True covers every page at the time of the answer."""
    first, second = pages = HANDOVER_PAGES[:2]
    batch = handover.batch("regressed", pages)
    handover.call(batch)
    handover.finish(batch, first)
    assert handover.call(batch)[0] == "pending"
    del handover.published[first]
    handover.finish(batch, second)
    assert handover.call(batch) == ("pending", [second, first], [[first]])
    assert handover.queued() == {first}
    assert handover.call(batch) == ("pending", [first], [])
    handover.finish(batch, first)
    assert handover.call(batch)[0] is True


def test_a_failed_hand_over_does_not_count(handover, monkeypatch) -> None:
    pages = HANDOVER_PAGES[:2]
    batch = handover.batch("failed", pages)

    def locked(*_args, **_kwargs):
        raise OSError("queue unavailable")

    with monkeypatch.context() as broken:
        broken.setattr(deferred_index, "ensure_receipts", locked)
        with pytest.raises(OSError):
            handover.call(batch)
    assert handover.call(batch) == ("pending", pages[:1], [pages])
    handover.lose_row(pages[0])
    with monkeypatch.context() as broken:
        broken.setattr(deferred_index, "ensure_receipts", locked)
        with pytest.raises(OSError):
            handover.call(batch)
    assert handover.call(batch) == ("pending", pages[:1], [pages])
    assert handover.queued() == set(pages)


def test_a_newer_batch_takes_its_page_out_of_the_older_one(handover, monkeypatch) -> None:
    """The older batch ends without the page; what it handed over says nothing about the newer batch."""
    from evermatter import derived_receipts

    first, second, third = pages = HANDOVER_PAGES[:3]
    older = handover.batch("older", pages)
    handover.call(older)
    handover.finish(older, first)
    assert handover.call(older)[0] == "pending"
    newer = handover.batch("newer", [first])
    del handover.published[first]
    monkeypatch.setattr(
        derived_receipts, "converge_paths",
        lambda _root, receipt: tuple(p for p in receipt.paths if receipt is newer or p.rel_path != first),
    )
    handover.finish(older, second)
    assert handover.call(older) == ("pending", [second, third], [])
    assert handover.call(newer) == ("pending", [first], [[first]])
    assert handover.queued() == {first, third}
    handover.finish(older, third)
    assert handover.call(older) == (True, [third, second], [])
    handover.finish(newer, first)
    assert handover.call(newer) == (True, [first], [])


def test_another_serving_vector_file_starts_the_batch_again(handover) -> None:
    """Pages proven in the file a rebuild replaced prove nothing about the new one."""
    from evermatter import index_paths

    first, second = pages = HANDOVER_PAGES[:2]
    batch = handover.batch("rebuilt", pages)
    handover.call(batch)
    handover.finish(batch, first)
    assert handover.call(batch) == ("pending", [first, second], [])
    index_paths.publish_active_sidecar(handover.vault, index_paths.space_sidecar_name("another-space"))
    handover.published.clear()
    assert handover.call(batch) == ("pending", [first], [pages])
    assert handover.queued() == set(pages)


def test_the_hand_over_memory_is_bounded_and_drops_the_oldest_use(handover, monkeypatch) -> None:
    """A dropped batch is only handed over once more."""
    monkeypatch.setattr(index_sync, "_SEMANTIC_HANDOVER_LIMIT", 2)
    one, two, three = (handover.batch(name, [rel]) for name, rel in zip("abc", HANDOVER_PAGES, strict=False))
    handover.call(one)
    handover.call(two)
    assert handover.call(one)[2] == []
    handover.call(three)
    assert len(index_sync._semantic_handovers) == 2
    assert handover.call(one)[2] == []
    assert handover.call(two)[2] == [[HANDOVER_PAGES[1]]]
