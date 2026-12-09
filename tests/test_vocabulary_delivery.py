import json
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from evermatter import (
    entity_types,
    epistemic_graph,
    mutation_lock,
    mutation_terminal,
    review_state,
    vocabulary_projection,
    vocabulary_recovery,
    vocabulary_review,
    writer_lease,
)
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.vocabulary_state import VocabularyState

VOCABULARY_REVIEW = f"{review_state.REVIEW_PREFIX}vocabulary/"


def terminal(path):
    return mutation_terminal.committed_terminal(
        {"path": path},
        request_id="vocabulary-write",
        receipt_id="receipt-vocabulary",
        idempotency_key="same-write",
    )


def test_warming_source_discovery_persists_each_bounded_cursor(tmp_path, monkeypatch):
    from evermatter import vocabulary_delivery

    path = "Knowledge Base/Notes/origins.md"
    page = tmp_path / path
    page.parent.mkdir(parents=True)
    page.write_text("---\ntype: insight\n---\nOrigins under review.\n")
    calls = []

    def project(_root, *, path, continuation=None):
        calls.append(continuation)
        if len(calls) < 3:
            return {
                "status": "warming", "items": [], "signals": [],
                "continuation": f"page-{len(calls)}",
            }
        return {"status": "current", "items": [], "continuation": None}

    monkeypatch.setattr(vocabulary_projection, "for_write", project)
    with library_scope():
        first = vocabulary_delivery.after_commit(tmp_path, terminal(path))
        assert first["vocabulary_sync"]["state"] == "warming"
        assert "vocabulary_advisory" not in first
        second = vocabulary_delivery.recover(tmp_path)
        assert second == {"state": "warming", "processed": 1, "coverage": "bounded-pass"}
        third = vocabulary_delivery.recover(tmp_path)
        assert third == {"state": "current", "processed": 1, "coverage": "bounded-pass"}
    assert calls == [None, "page-1", "page-2"]
    assert not vocabulary_recovery.page(tmp_path, limit=4)


def test_completed_empty_projections_leave_no_per_write_recovery_history(tmp_path, monkeypatch):
    from evermatter import vocabulary_delivery

    monkeypatch.setattr(
        vocabulary_delivery,
        "_project",
        lambda *args, **kwargs: {
            "sync": {"state": "current"},
            "items": [],
            "continuation": None,
        },
    )
    with library_scope():
        for index in range(250):
            result = vocabulary_delivery.after_commit(
                tmp_path, terminal(f"Knowledge Base/Notes/written-{index}.md")
            )
            assert result["vocabulary_sync"]["state"] == "current"
    owner = VocabularyState(tmp_path)
    assert not vocabulary_recovery.page(tmp_path, limit=4)
    assert not owner.store.path.exists()


def test_proven_empty_write_skips_durable_vocabulary_work(tmp_path, monkeypatch):
    from test_vocabulary_projection import fixture_no_candidate

    from evermatter import vocabulary_delivery

    path = fixture_no_candidate(tmp_path)

    def unexpected(*_args, **_kwargs):
        pytest.fail("proven empty writes must not enqueue or project vocabulary work")

    monkeypatch.setattr(vocabulary_recovery, "enqueue", unexpected)
    monkeypatch.setattr(vocabulary_projection, "for_write", unexpected)
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))

    assert result["vocabulary_sync"] == {"state": "current"}
    assert not VocabularyState(tmp_path).store.path.exists()


def test_candidate_write_still_projects_vocabulary_work(tmp_path, monkeypatch):
    from test_vocabulary_projection import fixture_graph

    from evermatter import vocabulary_delivery

    path, _ = fixture_graph(tmp_path)
    calls = []
    original = vocabulary_projection.for_write

    def project(*args, **kwargs):
        calls.append(kwargs["path"])
        return original(*args, **kwargs)

    monkeypatch.setattr(vocabulary_projection, "for_write", project)
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))

    assert calls == [path]
    assert result["vocabulary_sync"]["state"] == "current"
    assert result["vocabulary_advisory"]


def test_stale_empty_probe_falls_back_to_recoverable_projection(tmp_path, monkeypatch):
    from test_vocabulary_projection import fixture_no_candidate

    from evermatter import vocabulary_delivery

    path = fixture_no_candidate(tmp_path)
    monkeypatch.setattr(vocabulary_projection, "_live_snapshot", lambda *_args: False)
    enqueued = []
    original_enqueue = vocabulary_recovery.enqueue

    def enqueue(root, key, queued_path):
        enqueued.append(queued_path)
        return original_enqueue(root, key, queued_path)

    monkeypatch.setattr(vocabulary_recovery, "enqueue", enqueue)
    monkeypatch.setattr(
        vocabulary_delivery,
        "_project",
        lambda *_args, **_kwargs: {
            "sync": {"state": "current"},
            "items": [],
            "continuation": None,
        },
    )
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))

    assert enqueued == [path]
    assert result["vocabulary_sync"] == {"state": "current"}


def test_empty_probe_close_failure_falls_back_to_recoverable_projection(tmp_path, monkeypatch):
    from test_vocabulary_projection import fixture_no_candidate

    from evermatter import vocabulary_delivery

    path = fixture_no_candidate(tmp_path)
    original_open = epistemic_graph.EpistemicGraphIndex._open_read_snapshot

    class FailingCloseConnection:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def close(self):
            self.connection.close()
            raise OSError("snapshot close failed")

    def open_snapshot(index):
        connection = original_open(index)
        return FailingCloseConnection(connection) if connection is not None else None

    enqueued = []
    original_enqueue = vocabulary_recovery.enqueue

    def enqueue(root, key, queued_path):
        enqueued.append(queued_path)
        return original_enqueue(root, key, queued_path)

    monkeypatch.setattr(epistemic_graph.EpistemicGraphIndex, "_open_read_snapshot", open_snapshot)
    monkeypatch.setattr(vocabulary_recovery, "enqueue", enqueue)
    monkeypatch.setattr(
        vocabulary_projection,
        "for_write",
        lambda *_args, **_kwargs: {"status": "current", "items": [], "continuation": None},
    )
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))

    assert enqueued == [path]
    assert result["vocabulary_sync"] == {"state": "current"}


def test_registry_change_during_empty_probe_enqueues_the_new_candidate(tmp_path, monkeypatch):
    from test_vocabulary_projection import activate_place_type, fixture_registry_race

    from evermatter import vocabulary_delivery

    path = fixture_registry_race(tmp_path)
    real_load = entity_types.load_entity_types
    changed = False

    def load_then_activate(vault):
        nonlocal changed
        registry = real_load(vault)
        if not changed:
            changed = True
            activate_place_type(vault)
        return registry

    enqueued = []
    original_enqueue = vocabulary_recovery.enqueue

    def enqueue(root, key, queued_path):
        enqueued.append(queued_path)
        return original_enqueue(root, key, queued_path)

    monkeypatch.setattr(entity_types, "load_entity_types", load_then_activate)
    monkeypatch.setattr(vocabulary_recovery, "enqueue", enqueue)
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))

    assert enqueued == [path]
    assert result["vocabulary_advisory"]
    assert len(VocabularyState(tmp_path).page(limit=4)["items"]) == 1


def test_pending_recovery_coalesces_repeated_writes_to_the_same_page(tmp_path, monkeypatch):
    from evermatter import vocabulary_delivery

    monkeypatch.setattr(
        vocabulary_delivery,
        "_project",
        lambda *args, **kwargs: {
            "sync": {"state": "unavailable"},
            "items": [],
        },
    )
    with library_scope():
        for index in range(20):
            vocabulary_delivery.after_commit(
                tmp_path,
                terminal("Knowledge Base/Notes/repeated.md") | {"receipt_id": f"receipt-{index}"},
            )
    assert len(vocabulary_recovery.page(tmp_path, limit=4)) == 1


def test_owner_compaction_retires_completed_recovery_but_preserves_pending_work(tmp_path):
    owner = VocabularyState(tmp_path)
    owner._update(lambda section: section.update(recoveries={
        "done": {"path": "Knowledge Base/Notes/done.md", "state": "current"},
        "pending": {"path": "Knowledge Base/Notes/pending.md", "state": "pending"},
    }))
    report = owner.store.compact()
    assert set(owner.store.load()["vocabulary"]["recoveries"]) == {"pending"}
    assert report["dropped"]["vocabulary_recoveries"] == 1


def test_optional_failure_preserves_commit_and_replay_identity(tmp_path, monkeypatch):
    from evermatter import vocabulary_delivery

    path = "Knowledge Base/Entities/Organizations/first.md"
    original = terminal(path)

    def unavailable(*args, **kwargs):
        raise RuntimeError("optional provider failed")

    monkeypatch.setattr(vocabulary_projection, "for_write", unavailable)
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, original)
    for key in original:
        assert result[key] == original[key]
    assert result["vocabulary_sync"]["state"] == "unavailable"
    assert result["vocabulary_sync"]["recovery"]["tool"] == "review_memory"
    assert "optional provider failed" not in json.dumps(result)


def test_recovery_reconstructs_work_without_repeating_mutation(tmp_path, monkeypatch):
    from test_vocabulary_projection import fixture_graph

    from evermatter import vocabulary_delivery

    path, _ = fixture_graph(tmp_path)
    original_projection = vocabulary_projection.for_write
    monkeypatch.setattr(
        vocabulary_projection,
        "for_write",
        lambda *args, **kwargs: {
            "status": "unavailable",
            "reason": "graph_projection_unavailable",
            "items": [],
        },
    )
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))
    assert result["vocabulary_sync"]["state"] == "unavailable"
    before = (tmp_path / path).read_bytes()
    monkeypatch.setattr(vocabulary_projection, "for_write", original_projection)
    with library_scope():
        recovered = vocabulary_delivery.recover(tmp_path)
    assert recovered["state"] == "current"
    assert recovered["processed"] == 1
    assert (tmp_path / path).read_bytes() == before
    assert len(VocabularyState(tmp_path).page()["items"]) == 1
    with library_scope():
        assert vocabulary_delivery.recover(tmp_path)["processed"] == 0


def test_failure_before_projection_leaves_a_recoverable_committed_path(tmp_path, monkeypatch):
    from test_vocabulary_projection import fixture_graph

    from evermatter import vocabulary_delivery

    path, _ = fixture_graph(tmp_path)
    original = vocabulary_delivery.envelope.resolved

    def unavailable():
        raise RuntimeError("temporary envelope failure")

    monkeypatch.setattr(vocabulary_delivery.envelope, "resolved", unavailable)
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))
    assert result["vocabulary_sync"]["state"] == "unavailable"
    monkeypatch.setattr(vocabulary_delivery.envelope, "resolved", original)
    with library_scope():
        recovered = vocabulary_review.review(tmp_path)
    assert len(recovered["items"]) == 1
    assert recovered["recovery"]["processed"] == 1


def test_one_notice_is_projected_on_compact_and_replay(tmp_path):
    from test_vocabulary_projection import fixture_graph

    from evermatter import vocabulary_delivery

    path, _ = fixture_graph(tmp_path)
    manager = writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=tmp_path / "lease"))
    calls = 0

    def operation():
        nonlocal calls
        calls += 1
        return terminal(path)

    with library_scope():
        result = manager.idempotency.run(
            "vocabulary-replay",
            "a" * 64,
            operation,
            after_operation_guard=lambda raw: vocabulary_delivery.after_commit(tmp_path, raw),
        )
        replay = manager.idempotency.run("vocabulary-replay", "a" * 64, operation)
        compact = mutation_terminal.project_terminal(result)
        assert mutation_terminal.project_terminal(replay) == {**compact, "replayed": True}
    assert calls == 1
    full = mutation_terminal.project_terminal(result, "full")
    assert full["diagnostics"]["operational"]["state"] == "committed"
    assert compact["vocabulary_advisory"]["ref"].startswith(VOCABULARY_REVIEW)
    assert len(json.dumps(compact["vocabulary_advisory"]).encode()) <= 1024
    assert str(tmp_path) not in json.dumps(compact)


@contextmanager
def a_holder_of_the_review_state(manager, root):
    """Hold the review state's reserved boundary, as a scan or a slow save does, until the caller releases it."""
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with manager.reserved_identity_guard(root, domains={"review-state"}, exclusive=True):
            holding.set()
            release.wait(timeout=60)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert holding.wait(timeout=10)
        yield release
    finally:
        release.set()
        holder.join(timeout=30)


def test_a_long_hold_of_the_review_state_costs_the_advice_and_not_the_replys_wait(tmp_path, monkeypatch, caplog):
    """The advice is optional: a scan that keeps the boundary skips it and logs no refusal."""
    from test_vocabulary_projection import fixture_graph

    from evermatter import vocabulary_delivery

    path, _ = fixture_graph(tmp_path)
    manager = writer_lease.active_manager()
    # The wait for a held boundary is 40 times the advice's allowance: waiting it out cannot pass for a skip.
    monkeypatch.setattr(manager, "_mutation_timeout_seconds", 12.0)
    monkeypatch.setattr(mutation_lock, "OPTIONAL_WAIT_SECONDS", 0.3)
    with a_holder_of_the_review_state(manager, tmp_path), library_scope():
        started = time.monotonic()
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))
        waited = time.monotonic() - started
    assert waited < 6.0
    assert result["state"] == "committed" and result["leaf_result"] == {"path": path}
    assert result["vocabulary_sync"]["state"] == "unavailable"
    assert "vocabulary_advisory" not in result
    assert not [record for record in caplog.records if record.getMessage() == "mutation_lock_refused"]


def test_a_worker_carrier_notice_probes_a_held_review_state_once_and_never_waits(tmp_path, monkeypatch):
    """Defect that this guards: a store-mode save's request worker waits out a held review state
    for the carrier's optional notice, so the reply waits for a scan that it does not need."""
    from test_vocabulary_projection import fixture_graph

    from evermatter import topic_carrier_considerations, vocabulary_delivery, vocabulary_projection

    path, _ = fixture_graph(tmp_path)
    manager = writer_lease.active_manager()
    monkeypatch.setattr(manager, "_mutation_timeout_seconds", 12.0)
    # The advice's own allowance is long: a carrier that waited for the hold would use all of it.
    monkeypatch.setattr(mutation_lock, "OPTIONAL_WAIT_SECONDS", 6.0)
    monkeypatch.setattr(vocabulary_projection, "proven_empty_for_write", lambda *a, **k: True)
    monkeypatch.setattr(topic_carrier_considerations, "after_write", lambda *a, **k: object())
    with library_scope():
        delivery = vocabulary_delivery.WorkerDelivery(tmp_path, terminal(path))
        delivery.notice()
        delivery.carrier_work()
        with a_holder_of_the_review_state(manager, tmp_path):
            started = time.monotonic()
            delivery.take_carrier()
            waited = time.monotonic() - started
    assert waited < 3.0
    assert "vocabulary_advisory" not in delivery.result


def test_a_reply_without_its_advice_has_its_recovery_row(tmp_path, monkeypatch):
    """Whatever step after the queueing fails, `review_memory` has the page to recover."""
    from test_vocabulary_projection import fixture_graph

    from evermatter import vocabulary_delivery

    path, _ = fixture_graph(tmp_path)

    def contended(*_args, **_kwargs):
        raise mutation_lock._Contended()

    monkeypatch.setattr(vocabulary_delivery, "_project", contended)
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))
    assert result["vocabulary_sync"]["state"] == "unavailable"
    assert [job.path for job in vocabulary_recovery.page(tmp_path, limit=4)] == [path]


def test_saves_that_overlap_a_short_hold_of_the_review_state_both_keep_their_advice(tmp_path, monkeypatch):
    """Another save's hold of the same boundary lasts a moment: the advice waits it out, it is not dropped."""
    import uuid

    from test_vocabulary_projection import fixture_graph, write

    from evermatter import epistemic_graph, vocabulary_delivery

    first, _ = fixture_graph(tmp_path)
    second = first.replace("first.md", "third.md")
    text = (tmp_path / first).read_text()
    own_id = next(line for line in text.splitlines() if line.startswith("exomem_id:"))
    write(tmp_path, second, text.replace(own_id, f"exomem_id: {uuid.uuid4()}"))
    with library_scope():
        epistemic_graph.EpistemicGraphIndex(tmp_path).rebuild_all()
    manager = writer_lease.active_manager()
    monkeypatch.setattr(manager, "_mutation_timeout_seconds", 30.0)
    # Generous so that a loaded runner cannot turn the wait into a skip: the test is about what a wait keeps.
    monkeypatch.setattr(mutation_lock, "OPTIONAL_WAIT_SECONDS", 30.0)
    replies: dict[str, Any] = {}

    def save(path: str) -> None:
        with request_scope(replace(owner_principal(surface="library"), session_id=path)):
            replies[path] = vocabulary_delivery.after_commit(tmp_path, terminal(path))

    with a_holder_of_the_review_state(manager, tmp_path) as release:
        saves = [threading.Thread(target=save, args=(path,)) for path in (first, second)]
        for thread in saves:
            thread.start()
        time.sleep(0.3)
        release.set()
        for thread in saves:
            thread.join(timeout=60)
    assert sorted(replies) == sorted([first, second])
    for reply in replies.values():
        assert reply["vocabulary_sync"]["state"] == "current"
        assert reply["vocabulary_advisory"]["ref"].startswith(VOCABULARY_REVIEW)
    assert not vocabulary_recovery.page(tmp_path, limit=4)


def test_cached_notice_obeys_current_disclosure(tmp_path, monkeypatch):
    from test_vocabulary_projection import fixture_graph

    from evermatter import vocabulary_delivery

    path, _ = fixture_graph(tmp_path)
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))
        assert mutation_terminal.project_terminal(result)["vocabulary_advisory"]
    monkeypatch.setattr(vocabulary_review.egress, "release_level_for", lambda *args: 0)
    with library_scope():
        assert "vocabulary_advisory" not in mutation_terminal.project_terminal(result)


def test_canonical_command_boundary_delivers_guidance_after_commit(tmp_path):
    from test_vocabulary_projection import fixture_graph

    path, _ = fixture_graph(tmp_path)
    calls = 0

    def leaf(vault):
        nonlocal calls
        calls += 1
        writer_lease.mark_active_mutation_committed()
        return {"path": path}

    command = SimpleNamespace(name="remember", leaf=leaf, read_only=False)
    manager = writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=tmp_path / "lease"))
    with library_scope():
        first = manager.invoke(command, (tmp_path,), {}, idempotency_key="canonical-write")
        replay = manager.invoke(command, (tmp_path,), {}, idempotency_key="canonical-write")
    assert first["vocabulary_advisory"]["ref"].startswith(VOCABULARY_REVIEW)
    assert replay == {**first, "replayed": True}
    assert calls == 1


def test_explicit_review_recovers_a_missed_projection(tmp_path, monkeypatch):
    from test_vocabulary_projection import fixture_graph

    from evermatter import vocabulary_delivery

    path, _ = fixture_graph(tmp_path)
    original = vocabulary_projection.for_write
    monkeypatch.setattr(
        vocabulary_projection,
        "for_write",
        lambda *args, **kwargs: {
            "status": "unavailable",
            "items": [],
        },
    )
    with library_scope():
        vocabulary_delivery.after_commit(tmp_path, terminal(path))
    monkeypatch.setattr(vocabulary_projection, "for_write", original)
    with library_scope():
        reviewed = vocabulary_review.review(tmp_path)
    assert len(reviewed["items"]) == 1
    assert reviewed["recovery"]["processed"] == 1


def test_review_recovery_continues_beyond_the_first_write_page(tmp_path):
    from test_vocabulary_projection import fixture_many_edges

    from evermatter import vocabulary_delivery

    path = fixture_many_edges(tmp_path)
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))
        assert result["vocabulary_advisory"]
        assert len(VocabularyState(tmp_path).page(limit=64)["items"]) == 4
        first = vocabulary_delivery.recover(tmp_path)
        assert first["state"] == "warming"
        second = vocabulary_delivery.recover(tmp_path)
    assert second["state"] == "current"
    assert len(VocabularyState(tmp_path).page(limit=64)["items"]) == 10


def test_unknown_independence_is_not_a_successful_empty_projection(tmp_path):
    from test_vocabulary_projection import fixture_graph

    from evermatter import vocabulary_delivery

    path, _ = fixture_graph(tmp_path, unknown_origin=True)
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))
    assert result["vocabulary_sync"]["state"] == "unavailable"
    assert "vocabulary_advisory" not in result


def test_unready_jobs_do_not_starve_later_recovery_work(tmp_path, monkeypatch):
    from evermatter import vocabulary_delivery

    calls = []

    def unavailable(vault_root, *, path, **kwargs):
        calls.append(path)
        return {"status": "unavailable", "items": []}

    monkeypatch.setattr(vocabulary_projection, "for_write", unavailable)
    with library_scope():
        for index in range(5):
            vocabulary_delivery.after_commit(
                tmp_path, terminal(f"Knowledge Base/Notes/item-{index}.md")
            )
        calls.clear()
        vocabulary_delivery.recover(tmp_path)
        vocabulary_delivery.recover(tmp_path)
    assert len(set(calls)) == 5


@pytest.mark.parametrize("state", ["pending", "refused", "noop"])
def test_non_committed_result_does_not_create_review_state(tmp_path, state):
    from evermatter import vocabulary_delivery

    result = terminal("Knowledge Base/Notes/example.md") | {"state": state}
    assert vocabulary_delivery.after_commit(tmp_path, result) == result
    assert not VocabularyState(tmp_path).store.path.exists()


def test_swallowed_guidance_failure_is_logged_by_type_without_content(
    tmp_path, monkeypatch, caplog
):
    from evermatter import vocabulary_delivery

    path = "Knowledge Base/Notes/logged.md"

    def unavailable(*args, **kwargs):
        raise KeyError("private page sentence")

    monkeypatch.setattr(vocabulary_projection, "for_write", unavailable)
    with caplog.at_level("WARNING", logger="evermatter.vocabulary_delivery"):
        with library_scope():
            result = vocabulary_delivery.after_commit(tmp_path, terminal(path))
    assert result["vocabulary_sync"]["reason"] == "guidance_unavailable"
    records = [r for r in caplog.records if r.name == "evermatter.vocabulary_delivery"]
    assert len(records) == 1
    assert records[0].levelname == "WARNING"
    message = records[0].getMessage()
    assert "KeyError" in message
    assert "private page sentence" not in message
    assert records[0].exc_info is None


def test_recovery_failure_is_logged_by_type_without_content(tmp_path, monkeypatch, caplog):
    from evermatter import vocabulary_delivery

    path = "Knowledge Base/Notes/recover-logged.md"
    page = tmp_path / path
    page.parent.mkdir(parents=True)
    page.write_text("---\ntype: insight\n---\nRecovery under review.\n")

    def unavailable(*args, **kwargs):
        raise TypeError("private page sentence")

    monkeypatch.setattr(vocabulary_projection, "for_write", unavailable)
    with library_scope():
        vocabulary_delivery.after_commit(tmp_path, terminal(path))
    with caplog.at_level("WARNING", logger="evermatter.vocabulary_delivery"):
        caplog.clear()
        with library_scope():
            recovered = vocabulary_delivery.recover(tmp_path)
    assert recovered["state"] == "unavailable"
    messages = [
        r.getMessage() for r in caplog.records if r.name == "evermatter.vocabulary_delivery"
    ]
    assert any("TypeError" in message for message in messages)
    assert all("private page sentence" not in message for message in messages)


@pytest.mark.parametrize(
    "reason",
    ["graph_projection_unavailable", "target_projection_unavailable", "target_projection_changed"],
)
def test_public_sync_names_the_closed_projection_reason(tmp_path, monkeypatch, reason):
    from evermatter import vocabulary_delivery

    path = "Knowledge Base/Notes/reasoned.md"
    monkeypatch.setattr(
        vocabulary_projection,
        "for_write",
        lambda *args, **kwargs: {"status": "unavailable", "reason": reason, "items": []},
    )
    with library_scope():
        result = vocabulary_delivery.after_commit(tmp_path, terminal(path))
    assert result["vocabulary_sync"]["reason"] == reason
    public = vocabulary_delivery.public_projection(result)
    assert public["vocabulary_sync"]["reason"] == reason
    assert public["vocabulary_sync"]["recovery"]["tool"] == "review_memory"


def test_public_sync_never_releases_an_unknown_reason(tmp_path):
    from evermatter import vocabulary_delivery

    public = vocabulary_delivery.public_projection(
        {
            "state": "committed",
            "vocabulary_sync": {"state": "unavailable", "reason": "private page sentence"},
        }
    )
    assert public["vocabulary_sync"]["reason"] == "guidance_unavailable"
