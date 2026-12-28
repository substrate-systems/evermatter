"""A graph no reader can open is debt, even when nothing is holding a signal.

The drain recognised two kinds of debt: receipts in the durable queue, and a
persisted read barrier left by a rebuild that stopped. A rebuild that exhausts
its publication attempts leaves neither. The graph is unreadable, the queue is
empty, no barrier stands -- so the drain logged "graph settled" and went idle
against a graph every read answered `graph sidecar unavailable` for.

A product E2E run on `main` caught the whole sequence: generation 1 published,
generation 2 died Class C (`the recall projection identity moved across the
pass`), generation 6 ended `GRAPH_SYNC_STABILIZATION_EXHAUSTED`, and from there
the queue reported settling three times in five seconds while the reader saw
nothing, until the run failed on its 120-second convergence wait. That job also
fails on `main`, so it was gating merges rather than describing a branch.

These pin the third kind of debt and, as importantly, what must *not* poll: a
graph an operator switched off is no debt, and a graph that does not exist yet is
debt only until its one build (`test_first_graph_without_a_save.py`).
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from evermatter import (
    deferred_index,
    epistemic_graph,
    graph_drain,
    graph_sync,
)
from evermatter import vault as vault_module


@pytest.fixture(autouse=True)
def _stop_the_daemon():
    yield
    graph_drain.stop()
    graph_drain._DEBT.clear()


def _vault(tmp_path: Path) -> Path:
    notes = tmp_path / "Knowledge Base" / "Notes" / "Insights"
    notes.mkdir(parents=True)
    (notes / "lantern.md").write_text("# Lantern\n\nA body.\n", encoding="utf-8")
    return tmp_path


def _built(tmp_path: Path) -> Path:
    root = _vault(tmp_path)
    epistemic_graph.EpistemicGraphIndex(root).rebuild_all()
    return root


def _strand_the_projection(root: Path) -> None:
    """Leave the sidecar readable but not current, and leave no barrier.

    This is the shape a publication-exhausted rebuild leaves behind: the stored
    recall projection identity no longer matches the vault, so
    `_open_read_snapshot` refuses and `available()` is False, while
    `reads_suspended()` stays False because nothing wrote a barrier. Reaching it
    by writing the meta row directly is deliberate -- the race that produces it
    on CI is not reproducible on demand, and the state it produces is.
    """
    conn = sqlite3.connect(epistemic_graph.sidecar_path(root))
    try:
        with conn:
            conn.execute(
                "UPDATE graph_meta SET value = ? WHERE key = ?",
                ("stranded-projection", "recall_projection_identity"),
            )
    finally:
        conn.close()


def test_the_stranded_state_is_unreadable_with_no_barrier(tmp_path: Path) -> None:
    """The premise, asserted rather than assumed.

    If a barrier were standing here, recovery would already have handled it and
    none of the rest of this file would be about anything.
    """
    root = _built(tmp_path)
    _strand_the_projection(root)

    index = epistemic_graph.EpistemicGraphIndex(root)
    assert index.available() is False
    assert index.reads_suspended() is False


def test_an_unreadable_graph_is_debt(tmp_path: Path) -> None:
    """The fix, at the one place the daemon decides whether to do anything."""
    root = _built(tmp_path)
    _strand_the_projection(root)

    assert graph_drain._queue_pending(root) is False
    assert graph_drain._barrier_pending(root) is False
    assert graph_drain._availability_pending(root) is True
    assert graph_drain._pending(root) is True


def test_a_vault_with_no_graph_yet_owes_one_build_to_a_running_drain_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing to repair, but a first graph to build; the build ends the debt, so nothing polls."""
    root = _vault(tmp_path)

    assert graph_drain._availability_pending(root) is False
    assert graph_drain._pending(root) is False, "no drain runs here, so nothing would pay the debt"

    monkeypatch.setattr(graph_drain, "_thread", threading.current_thread())
    assert graph_drain._pending(root) is True
    graph_drain._work_once(root)
    graph_drain._work_once(root)

    assert epistemic_graph.EpistemicGraphIndex(root).available() is True
    assert graph_drain._pending(root) is False


def test_a_disabled_graph_is_not_debt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An operator's switch is a decision, and the daemon does not argue."""
    root = _built(tmp_path)
    _strand_the_projection(root)
    monkeypatch.setattr(epistemic_graph, "graph_enabled", lambda: False)

    assert graph_drain._availability_pending(root) is False


def test_the_drain_queues_a_rebuild_and_the_graph_comes_back(tmp_path: Path) -> None:
    """End to end on the real state: from unreadable to readable, unattended.

    Two passes by construction -- the first states the debt durably, the second
    is an ordinary drain of it. That split is the point: the rebuild keeps
    running on the one path that runs rebuilds.
    """
    root = _built(tmp_path)
    _strand_the_projection(root)

    assert graph_drain._work_once(root) == 1
    assert deferred_index.graph_full_rebuild_pending(root) is not None
    assert epistemic_graph.EpistemicGraphIndex(root).available() is False

    graph_drain._work_once(root)

    assert epistemic_graph.EpistemicGraphIndex(root).available() is True
    assert graph_drain._pending(root) is False


def test_a_standing_marker_is_not_queued_a_second_time(tmp_path: Path) -> None:
    """The same debt counted twice would read as progress and skip the backoff."""
    root = _built(tmp_path)
    _strand_the_projection(root)
    assert graph_drain._request_full_rebuild(root) is True

    assert graph_drain._request_full_rebuild(root) is False


def test_a_standing_barrier_is_repaired_rather_than_rebuilt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repair is cheaper and knows how to decline, so it keeps precedence.

    Queueing a whole-vault rebuild alongside it would pay for the most
    expensive operation in the system on exactly the signal that already has a
    handler.
    """
    root = _built(tmp_path)
    _strand_the_projection(root)
    requested: list[Path] = []
    monkeypatch.setattr(graph_drain, "_barrier_pending", lambda _root: True)
    monkeypatch.setattr(graph_drain, "_recover_once", lambda _root: True)
    monkeypatch.setattr(
        graph_drain, "_request_full_rebuild", lambda root: requested.append(root) or True
    )

    assert graph_drain._work_once(root) == 1
    assert requested == []


def _committed_without_a_sidecar(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> graph_sync.GraphSyncCheckpoint:
    """A real committed write whose graph never built.

    That is what a first rebuild cancelled at shutdown leaves: the floor and the
    checkpoint on disk, an acknowledgement nowhere, and no sidecar to hold one.
    """
    created = vault / "Knowledge Base/Notes/Insights/first-note.md"
    page = "---\ntype: insight\nstatus: active\n---\n# First\n\n## Claim\n\nA plain claim.\n"
    with monkeypatch.context() as patch:
        patch.setattr(epistemic_graph, "graph_scheduling_enabled", lambda: False)
        vault_module.batch_atomic_write(
            [vault_module.PlannedWrite(created, page)], vault_root=vault
        )
    checkpoint = graph_sync.read_checkpoint(vault)
    assert checkpoint is not None
    assert not epistemic_graph.sidecar_path(vault).exists()
    assert graph_sync.status(vault)["state"] == "recovery_required"
    return checkpoint


def test_a_checkpoint_with_no_sidecar_reaches_current_without_a_new_write(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service restarts onto a vault whose first rebuild was cancelled.

    Nothing queued, no barrier and no sidecar: every signal the drain acts on
    was absent, so the graph stayed `recovery_required` until some unrelated
    write started a rebuild. The real drain thread must finish it unprompted.
    """
    _committed_without_a_sidecar(vault, monkeypatch)
    deferred_index.clear_graph_receipts(
        vault, deferred_index.snapshot_graph(vault)
    )  # a restart leaves none of the cancelled flight's receipts
    assert graph_drain._queue_pending(vault) is False
    monkeypatch.delenv("EVERMATTER_DISABLE_GRAPH_DRAIN", raising=False)
    monkeypatch.setattr(graph_drain, "RETRY_SECONDS", 0.05)

    graph_drain.start(vault)
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline and graph_sync.status(vault)["state"] != "current":
        time.sleep(0.05)

    assert graph_sync.status(vault)["state"] == "current"
    assert epistemic_graph.EpistemicGraphIndex(vault).available() is True


def test_queued_receipts_do_not_hide_a_missing_sidecar(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Per-path repair reads a missing sidecar as not ready, so the queue never drains."""
    _committed_without_a_sidecar(vault, monkeypatch)
    assert graph_drain._queue_pending(vault) is True

    assert graph_drain._work_once(vault) >= 1
    graph_drain._work_once(vault)

    assert graph_sync.status(vault)["state"] == "current"


@pytest.mark.parametrize(
    ("kind", "lost"),
    [("pre_floor", graph_sync.floor_path), ("recoverable", graph_sync.checkpoint_path)],
)
def test_the_other_recoverable_epochs_with_no_sidecar_are_rebuilt_too(
    vault: Path, monkeypatch: pytest.MonkeyPatch, kind: str, lost: Any
) -> None:
    """A vault from before the floor, or one whose checkpoint was lost, stays stuck the same way.

    Both read `recovery_required` with no sidecar, and nothing else in a running service repairs
    either. The marker's convergence recovers the checkpoint, then builds.
    """
    _committed_without_a_sidecar(vault, monkeypatch)
    deferred_index.clear_graph_receipts(vault, deferred_index.snapshot_graph(vault))
    lost(vault).unlink()
    assert graph_sync.classify_epoch(vault).kind == kind
    assert graph_sync.status(vault)["state"] == "recovery_required"
    assert graph_drain._sidecar_missing_debt(vault) is True

    graph_drain._work_once(vault)
    graph_drain._work_once(vault)

    assert graph_sync.status(vault)["state"] == "current"


def test_a_store_mode_vault_has_no_sidecar_debt(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store derives its graph with each commit, and the dreamer waits on this debt forever."""
    from evermatter.vault_store import mode as store_mode

    _committed_without_a_sidecar(vault, monkeypatch)
    monkeypatch.setattr(store_mode, "store_mode_for_reads", lambda _root: True)

    assert graph_drain._sidecar_missing_debt(vault) is False


def test_no_second_rebuild_is_requested_while_a_first_build_is_running(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A first build has no sidecar until it publishes; asking again would repeat it."""
    _committed_without_a_sidecar(vault, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(graph_sync, "rebuild_in_flight", lambda _root: True)
        graph_drain._work_once(vault)
    assert deferred_index.graph_full_rebuild_pending(vault) is None

    graph_drain._work_once(vault)

    assert deferred_index.graph_full_rebuild_pending(vault) is not None


def test_no_rebuild_is_requested_past_the_switch_that_stops_graph_work(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operator's switch stops new graph work, and the drain does not argue with it."""
    _committed_without_a_sidecar(vault, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setenv("EVERMATTER_DISABLE_GRAPH_SCHEDULING", "1")
        graph_drain._work_once(vault)
    assert deferred_index.graph_full_rebuild_pending(vault) is None

    graph_drain._work_once(vault)

    assert deferred_index.graph_full_rebuild_pending(vault) is not None
