"""The governed-write boundary-hold bar: which released holds count and what verdict they give (OpenSpec make-vault-store-canonical 2.9)."""

# Imported fixtures are requested by the tests.
# ruff: noqa: F811

from __future__ import annotations

import time

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401

from evermatter import latency_watch
from evermatter.mutation_lock import VaultMutationCoordinator
from evermatter.vault_store import mode as store_mode


@pytest.fixture
def ring(monkeypatch):
    """A fresh hold ring that is past its startup grace."""
    watch = latency_watch.Watch(started_at=time.time() - latency_watch.STARTUP_GRACE_SECONDS - 60)
    monkeypatch.setattr(latency_watch, "_HOLDS", watch)
    return watch


def _hold(coordinator, operation, holder_kind="command"):
    with coordinator.hold(operation=operation, holder_kind=holder_kind):
        pass


def _coordinator(tmp_path, vault_root):
    return VaultMutationCoordinator(tmp_path / "state", vault_root)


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
