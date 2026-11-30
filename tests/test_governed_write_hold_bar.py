"""The governed-write boundary-hold bar: which released holds count and what verdict they give (OpenSpec make-vault-store-canonical 2.9)."""

# Imported fixtures are requested by the tests.
# ruff: noqa: F811

from __future__ import annotations

import time

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401

from exomem import latency_watch
from exomem.mutation_lock import VaultMutationCoordinator
from exomem.vault_store import mode as store_mode

BAR_MS = 100
SLOW_SECONDS = 0.15  # past the bar's 100 ms by more than a scheduler's jitter


@pytest.fixture
def ring(monkeypatch):
    """A fresh hold ring that is past its startup grace."""
    watch = latency_watch.Watch(started_at=time.time() - latency_watch.STARTUP_GRACE_SECONDS - 60)
    monkeypatch.setattr(latency_watch, "_HOLDS", watch)
    return watch


def _hold(coordinator, operation, holder_kind="command", seconds=0.0):
    with coordinator.hold(operation=operation, holder_kind=holder_kind):
        time.sleep(seconds)


def _coordinator(tmp_path, vault_root):
    return VaultMutationCoordinator(tmp_path / "state", vault_root)


@pytest.mark.parametrize(
    ("slow_holds", "verdict"),
    [(1, "observed-within-bar"), (2, "failed")],
    ids=["one slow hold in a hundred is within the 99th percentile", "two slow holds in a hundred breach it"],
)
def test_the_hold_bar_is_the_99th_percentile_at_100_ms(tmp_path, monkeypatch, ring, slow_holds, verdict):
    monkeypatch.setattr(store_mode, "store_mode_for_reads", lambda _root: True)
    coordinator = _coordinator(tmp_path, tmp_path)
    bar = latency_watch.load_contract().bar(latency_watch.HOLD_BAR_ID)
    assert (bar.percentile, bar.threshold_ms, bar.min_samples) == (99, BAR_MS, 100)

    for _ in range(bar.min_samples - slow_holds):
        _hold(coordinator, "create_file")
    for _ in range(slow_holds):
        _hold(coordinator, "capture_source_artifacts_commit", seconds=SLOW_SECONDS)

    [row] = ring.verdicts()
    assert row["bar_id"] == latency_watch.HOLD_BAR_ID
    assert row["samples"] == bar.min_samples
    assert row["verdict"] == verdict
    if verdict == "failed":
        assert row["percentile_ms"] > BAR_MS
        assert row["dominant_spans"][0]["name"] == "capture_source_artifacts_commit"


def test_a_governed_write_hold_in_a_store_vault_counts_and_no_other_hold_does(tmp_path, stored, ring):
    file_vault = tmp_path / "file-vault"
    file_vault.mkdir()
    in_store = _coordinator(tmp_path, stored)
    in_files = _coordinator(tmp_path, file_vault)

    _hold(in_store, "create_file")
    _hold(in_store, "media_offload_scan", holder_kind="background")
    _hold(in_store, "epistemic_graph_publish_rebuild", holder_kind="graph")
    _hold(in_files, "create_file")

    [row] = ring.verdicts()
    assert row["samples"] == 1 and row["observed"] == 1


def test_a_mode_that_cannot_be_read_is_a_failed_observation_and_not_a_hold_within_the_bar(tmp_path, monkeypatch, ring):
    def unreadable(_root):
        raise OSError("the manifest cannot be read")

    monkeypatch.setattr(store_mode, "store_mode_for_reads", unreadable)

    _hold(_coordinator(tmp_path, tmp_path), "create_file")

    assert ring.verdicts() == []
    assert ring.failures == 1
