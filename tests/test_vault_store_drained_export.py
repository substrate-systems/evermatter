"""An export of a store-mode vault drains the store first and carries a drained-export proof (store batch 4, §2).

Each case runs the real offline drain under the vault fixture's single-host lease, exports the vault and
reads the archive back into a tree.
"""

from __future__ import annotations

import hashlib
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, migrate_apply, queue_writes, vault  # noqa: F401

from evermatter import vault_portability, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, replica
from evermatter.vault_store import drained_export, marker, relationship_files, verify

GAMMA = "Knowledge Base/Notes/Gamma.md"


def context() -> vault_portability.PortabilityContext:
    return vault_portability.PortabilityContext(
        cell_id="cell-drained", vault_id="vault-drained", operation_id="drained-export-001",
        created_at="2026-12-09T00:00:00+00:00", operator_authorized=True, lifecycle_state="quiesced",
        routing_stopped=True, active_mutations=0, background_writers_stopped=True, reads_allowed=True)


def export_tree(root: Path, out: Path) -> Path:
    result = vault_portability.export_quiesced_vault(root, out / "artifacts", context=context())
    tree = out / "tree"
    with zipfile.ZipFile(result.archive_path) as archive:
        archive.extractall(tree)
    return tree


def store_meta(path: Path) -> dict[str, str]:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as reader:
        return dict(reader.execute("SELECT key, value FROM store_meta"))


def test_an_export_drains_the_queue_and_carries_held_edits_and_the_proof_in_its_copy_alone(vault, tmp_path):  # noqa: F811
    """Defect: an export of a store-mode vault reads Markdown that a queued projection is about to replace,
    drops a person's held edit, or leaves its proof in the live store, which every later copy then carries."""
    assert migrate_apply(vault) == 0
    store_alpha, gamma = b"# Alpha\n\nThe store's newer Alpha.\n", b"# Gamma\n\nA new page.\n"
    store_beta, person_beta = b"# Beta\n\nThe store's Beta.\n", b"# Beta\n\nThe person's Beta.\n"
    queue_writes(vault, (ALPHA, store_alpha), (GAMMA, gamma), (BETA, store_beta))
    (vault / BETA).write_bytes(person_beta)

    tree = export_tree(vault, tmp_path)

    with closing(connection.open_reader(connection.store_path(vault))) as reader:
        stored = dict(reader.execute("SELECT path, body FROM store_pages"))
        assert verify.projection_differences(reader, tmp_path / "projected") == []
        claim = marker.standing(marker.read_meta(reader)).order.decision.id
        (revision,) = reader.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
    # The tree holds every page the store owns at its store bytes, the queued ones included.
    for rel, body in stored.items():
        assert relationship_files.strip_block((tree / rel).read_bytes()) == body, rel
    assert relationship_files.strip_block((tree / GAMMA).read_bytes()) == gamma
    # The held edit stays beside the store's version, and the proof names it.
    beside = "Knowledge Base/Notes/Beta (held).md"
    assert (tree / beside).read_bytes() == person_beta
    assert (vault / BETA).read_bytes() == person_beta  # the live vault keeps the person's file

    proof = drained_export.read_proof(store_meta(tree / replica.replica_path(Path()).as_posix()))
    assert proof is not None
    assert (proof["claim"], proof["revision"]) == (claim, revision)
    assert beside in proof["held"]
    assert [path for path, _ in proof["pages"]] == sorted(stored)
    for path, sha256 in proof["pages"]:
        assert hashlib.sha256((tree / path).read_bytes()).hexdigest() == sha256, path

    # Neither the live store nor the live replica carries the proof.
    assert drained_export.PROOF_KEY not in store_meta(connection.store_path(vault))
    assert drained_export.PROOF_KEY not in store_meta(replica.replica_path(vault))


def test_a_file_mode_export_carries_no_proof(vault, tmp_path):  # noqa: F811
    """Defect: a file-mode vault's export runs the store's drain or claims a drained store."""
    tree = export_tree(vault, tmp_path)
    exported = tree / replica.replica_path(Path()).as_posix()
    assert drained_export.PROOF_KEY not in store_meta(exported)


def test_the_cloud_export_pause_stages_the_drained_versions_and_the_proven_replica(vault, tmp_path_factory):  # noqa: F811
    """Defect: the Cloud export's pause copies the Markdown on disk while projections are queued, or stages the
    live replica, so the import that follows cannot release the claim."""
    import uuid

    from evermatter import cloud_export_steps
    from evermatter.governance.principal import OWNER_AUDIENCE, RequestPrincipal, request_scope

    assert migrate_apply(vault) == 0
    gamma = b"# Gamma\n\nA page queued at the pause.\n"
    queue_writes(vault, (GAMMA, gamma))
    staging = tmp_path_factory.mktemp("staging")  # its own claim, outside the cell volume
    with request_scope(RequestPrincipal(audience_id=OWNER_AUDIENCE, surface="cloud-export",
                                        issuer_family="cloud-cell:drained")):
        cloud_export_steps.pause(vault, staging, export_id=str(uuid.uuid4()), cell_id="drained",
                                 media_mode=None, max_bytes=1 << 30)
    members = staging / cloud_export_steps.EXPORT_DIR / cloud_export_steps.MEMBERS_NAME
    assert relationship_files.strip_block((members / GAMMA).read_bytes()) == gamma
    proof = drained_export.read_proof(store_meta(members / replica.replica_path(Path()).as_posix()))
    assert proof is not None and GAMMA in dict(proof["pages"])
    assert drained_export.PROOF_KEY not in store_meta(replica.replica_path(vault))
    # Only the copy and its plan stay in staging: the drain's scratch is gone.
    assert sorted(path.name for path in staging.iterdir()) == [cloud_export_steps.EXPORT_DIR]


def test_an_operator_export_from_a_hot_clone_drains_a_private_copy_and_leaves_the_source_unchanged(
    vault, tmp_path, coordinator_url,  # noqa: F811
):
    """Defect: the operator's preparer cannot export a store-mode backup whose queue is not empty, or it writes
    the restored store, its WAL or its coordinator database while it projects."""
    import os
    import shutil

    from evermatter import cloud_operator_portability, state_paths

    assert migrate_apply(vault) == 0
    gamma = b"# Gamma\n\nA page that the stopped cell had not projected.\n"
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.vault_store import write

    restored = tmp_path / "restored"
    state = restored / "host" / "state"
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(vault, handle), write.StoreChange(
            write.Origin.GOVERNED, "queued at a stop", puts=(write.PagePut(GAMMA, gamma),)))
        # A hot clone while the writer is open: the volume's files as they lie, the queued commit only in the WAL.
        scratch = shutil.copytree(vault, restored / "vault")
        shutil.copytree(state_paths.vault_state_dir(vault), state)
        for suffix in ("", "-wal"):
            source = tmp_path / f"coordinator.sqlite{suffix}"
            if source.exists():
                shutil.copyfile(source, state / f"writer-leases.sqlite{suffix}")
    assert (state / f"{connection.STORE_FILENAME}-wal").stat().st_size > 0
    original = {path.name: path.read_bytes() for path in state.iterdir() if not path.name.endswith("-shm")}
    environment = dict(os.environ)

    prepared = cloud_operator_portability.prepare_export(
        scratch, restored / "host", vault, source_state_directory=state, timeout_seconds=120)

    assert prepared["ok"] and prepared["store"] == "drained"
    assert {name: (state / name).read_bytes() for name in original} == original
    assert dict(os.environ) == environment
    assert relationship_files.strip_block((scratch / GAMMA).read_bytes()) == gamma
    proof = drained_export.read_proof(store_meta(replica.replica_path(scratch)))
    assert proof is not None and GAMMA in dict(proof["pages"])
    assert drained_export.PROOF_KEY not in store_meta(replica.replica_path(vault))


def test_an_export_refuses_with_its_code_when_the_hand_back_answer_is_lost(vault, tmp_path, monkeypatch):  # noqa: F811
    """The export copies the head that its hand-back publishes, so an unconfirmed hand-back refuses the export.

    A command's committed mapping carries a lost coordinator answer as a report; the drain's result has no such
    report, so the export must refuse with the answer's code.
    """
    assert migrate_apply(vault) == 0
    close = writer_lease.LeaseManager.close

    def lost_answer(manager, **kwargs):
        close(manager, **kwargs)
        raise OpError("WRITER_COORDINATOR_UNAVAILABLE", "The hand-back response was lost.",
                      "Wait for the writer lease to expire.")

    with monkeypatch.context() as run:
        run.setattr(writer_lease.LeaseManager, "close", lost_answer)
        with pytest.raises(vault_portability.PortabilityError, match="WRITER_COORDINATOR_UNAVAILABLE"):
            export_tree(vault, tmp_path)
