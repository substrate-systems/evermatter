"""An export's collection member is a snapshot of the live store, checked against the vault's copy (D17, task 10.11).

Each case runs the real export and the real restore on the S1 gate's vault, a file vault whose collection
store C serves under a single-host lease. A second host's folder, adopted in a spawned interpreter, stands in
for a vault folder that a sync keeps delivering another host's publications to.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from test_collection_store_s1_gate import (  # noqa: F401  (the vault fixtures)
    LATER,
    _lease_environment,
    _preserved,
    _published,
    _replica_meta,
    ab,
    abc,
    run_host,
)
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import migrate_apply, vault  # noqa: F401

from evermatter import commands, vault_portability
from evermatter.collection_store import (
    admission,
    connection,
    export_member,
    replica,
    runtime,
    schema,
    snapshot,
)
from evermatter.governance.principal import library_scope

MEMBER = replica.replica_path(Path()).as_posix()


def context(operation: str = "export-member", state: str = "quiesced") -> vault_portability.PortabilityContext:
    return vault_portability.PortabilityContext(
        cell_id="cell-member", vault_id="vault-member", operation_id=operation, created_at="2026-12-11T00:00:00+00:00",
        operator_authorized=True, lifecycle_state=state, routing_stopped=True, active_mutations=0,
        background_writers_stopped=True, reads_allowed=True)


def export(root: Path, out: Path) -> vault_portability.ExportResult:
    return vault_portability.export_quiesced_vault(root, out / "exports", context=context())


def member_meta(result: vault_portability.ExportResult, out: Path) -> dict[str, str]:
    """The ``store_meta`` of the archive's collection member."""
    path = out / "member.sqlite"
    with zipfile.ZipFile(result.archive_path) as archive:
        path.write_bytes(archive.read(MEMBER))
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as reader:
        return dict(reader.execute("SELECT key, value FROM store_meta"))


def head(meta: dict[str, str]) -> tuple[str, str | None]:
    return meta[schema.META_COMMIT_SEQ], meta.get(schema.META_STORE_HEAD_HASH)


@pytest.fixture
def c_vault(abc):  # noqa: F811
    """The S1 gate's C vault with the smallest governance schema that an export needs."""
    (abc.root / ".exomem/schema").mkdir(parents=True)
    (abc.root / ".exomem/schema/SKILL.md").write_text("# schema\n")
    return abc


def adopt_and_read(found) -> list[str]:
    """A host that starts on a folder it has no store for: it adopts the folder's copy, then reads C."""
    with pytest.MonkeyPatch.context() as patch:
        _lease_environment(found, patch)
        preview = admission.adopt_local_route(found.root)
        admission.adopt_local_route(found.root, why="a copy arrived", preview_id=preview["preview_id"])
    assert found.open()["status"] == "admitted"
    return found.read_c()


def test_an_export_carries_a_write_that_no_publication_copied_and_an_import_reads_it(c_vault, tmp_path, monkeypatch):
    """Defect: an export ships the vault's copy, which lags a committed write while the publisher waits
    out its window, so a restore of the archive silently loses an acknowledged row."""
    _published(c_vault)
    monkeypatch.setattr(runtime, "PUBLISH_SETTLE_SECONDS", 3600.0)  # nothing publishes for the rest of the test
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 3600.0)
    assert c_vault.write_c(LATER, "Committed, not yet published")["outcome"] == "committed"
    copy_before = replica.replica_path(c_vault.root).read_bytes()
    live = c_vault.meta()
    assert head(_replica_meta(c_vault.root)) != head(live)

    result = export(c_vault.root, tmp_path)

    assert head(member_meta(result, tmp_path)) == head(live)
    assert replica.replica_path(c_vault.root).read_bytes() == copy_before  # an export publishes nothing
    prepared = vault_portability.prepare_restore(
        result.archive_path, tmp_path / "staged", context=context("restore-member", "restore-staging"))
    target = tmp_path / "target"
    assert vault_portability.publish_prepared_restore(prepared, target).state == "published"
    assert run_host(tmp_path, tmp_path / "fresh-state", "fresh", adopt_and_read, root=target,
                    database=tmp_path / "fresh-coordinator.sqlite") == ["Canonical", "Committed, not yet published"]


def test_an_export_accepts_a_copy_that_reaches_the_snapshots_own_head_meanwhile(c_vault, tmp_path, monkeypatch):
    """Defect: the second head read compares the copy with its head before the snapshot, so the publication that
    a store-mode export's own hand-back makes (here a publisher that finally runs) refuses every drained export."""
    _published(c_vault)
    monkeypatch.setattr(runtime, "PUBLISH_SETTLE_SECONDS", 3600.0)
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 3600.0)
    assert c_vault.write_c(LATER, "Committed, not yet published")["outcome"] == "committed"
    stage, published = snapshot.staged_collection_snapshot, []

    @contextmanager
    def published_meanwhile(*arguments, **keywords):
        with stage(*arguments, **keywords) as artifact:
            yield artifact
        if not published:  # the publication stages through this same helper
            published.append(True)
            runtime.flush_for_export(c_vault.root)  # it installs the snapshot's own head

    monkeypatch.setattr(snapshot, "staged_collection_snapshot", published_meanwhile)

    result = export(c_vault.root, tmp_path)

    assert published, "the publication did not run"
    assert head(member_meta(result, tmp_path)) == head(c_vault.meta())
    assert head(_replica_meta(c_vault.root)) == head(c_vault.meta())


def test_an_export_with_no_live_store_carries_the_copy_as_it_lies(c_vault, tmp_path):
    """Defect: an export of a folder that a person moved or restored, which has no live store on this host,
    refuses or replaces the only copy of its collections with nothing."""
    c_vault.release()
    folder = tmp_path / "moved"
    shutil.copytree(c_vault.root, folder)

    result = export(folder, tmp_path)

    with zipfile.ZipFile(result.archive_path) as archive:
        assert archive.read(MEMBER) == replica.replica_path(folder).read_bytes()


@pytest.fixture
def second(c_vault, tmp_path):
    """The first host's folder copied to a second host that adopts it, then the first host publishes one row more.

    Yields the second host's folder, its state root, and the first host's newer copy: the bytes that a sync
    delivers to the second folder. The second host's live store sits one row behind them.
    """
    c_vault.release()
    folder, state = tmp_path / "second", tmp_path / "second-state"
    shutil.copytree(c_vault.root, folder)
    assert run_host(tmp_path, state, "second", adopt_and_read, root=folder,
                    database=tmp_path / "second-coordinator.sqlite") == ["Canonical"]
    assert c_vault.open()["status"] == "admitted"
    assert c_vault.write_c(LATER, "Written on the first host")["outcome"] == "committed"
    c_vault.release()
    return folder, state, replica.replica_path(c_vault.root).read_bytes()


def deliver(folder: Path, content: bytes) -> None:
    """What a sync does: the new bytes replace the folder's copy whole."""
    pending = folder / "arriving.partial"
    pending.write_bytes(content)
    os.replace(pending, replica.replica_path(folder))


@contextmanager
def on_second_host(state: Path):
    with pytest.MonkeyPatch.context() as host:
        host.setenv("EVERMATTER_STATE_ROOT", str(state))
        yield host


def refusal(folder: Path, out: Path) -> vault_portability.PortabilityError:
    with pytest.raises(vault_portability.PortabilityError) as refused:
        export(folder, out)
    assert not list((out / "exports").glob("*.zip"))
    return refused.value


def test_an_export_on_a_host_behind_the_copy_refuses_and_names_the_lease_holder(second, tmp_path):
    """Defect: a host whose live store lacks rows that the vault's copy holds exports its older rows, and a
    restore of that archive drops another host's acknowledged writes."""
    folder, state, newer = second
    deliver(folder, newer)

    with on_second_host(state):
        refused = refusal(folder, tmp_path)

    assert refused.code == export_member.BEHIND_COPY
    assert "holds the writer lease" in refused.reason


def test_an_export_refuses_when_another_host_publishes_the_copy_while_it_snapshots(second, tmp_path, monkeypatch):
    """Defect: the copy moves past the snapshot between the export's two head reads, and the archive carries a
    member that lacks rows that the copy already holds."""
    folder, state, newer = second
    stage = snapshot.staged_collection_snapshot

    @contextmanager
    def publishing_meanwhile(*arguments, **keywords):
        with stage(*arguments, **keywords) as artifact:
            yield artifact
        deliver(folder, newer)

    monkeypatch.setattr(snapshot, "staged_collection_snapshot", publishing_meanwhile)
    with on_second_host(state):
        refused = refusal(folder, tmp_path)

    assert refused.code == export_member.SOURCE_CHANGED


def test_an_export_snapshots_the_live_store_when_the_vault_holds_no_copy(second, tmp_path):
    """Defect: a host with a live store and no copy in the folder (a sync that has not delivered it) refuses or
    exports no collections."""
    folder, state, _newer = second
    replica.replica_path(folder).unlink()

    with on_second_host(state):
        result = export(folder, tmp_path)

        with closing(connection.open_reader(connection.store_path(folder))) as reader:
            live = dict(reader.execute("SELECT key, value FROM store_meta"))
        assert head(member_meta(result, tmp_path)) == head(live)


@pytest.mark.parametrize("when", ["before the snapshot", "during the snapshot"])
def test_an_export_refuses_a_copy_that_cannot_be_read_because_a_sync_may_still_be_delivering_it(
    second, tmp_path, monkeypatch, when,
):
    """Defect: a copy that a sync is still delivering is skipped, and the export carries a member that lacks
    rows which the finished copy holds."""
    folder, state, _newer = second
    half_delivered = b"SQLite format 3\x00 and then the sync stopped"
    if when == "before the snapshot":
        deliver(folder, half_delivered)
    else:
        stage = snapshot.staged_collection_snapshot

        @contextmanager
        def corrupted_meanwhile(*arguments, **keywords):
            with stage(*arguments, **keywords) as artifact:
                yield artifact
            deliver(folder, half_delivered)

        monkeypatch.setattr(snapshot, "staged_collection_snapshot", corrupted_meanwhile)
    with on_second_host(state):
        refused = refusal(folder, tmp_path)

    assert refused.code == export_member.COPY_UNREADABLE
    assert "wait until the sync finishes" in refused.reason


def test_a_store_mode_refusal_inside_the_hold_hands_the_vault_back(vault, tmp_path):  # noqa: F811
    """Defect: a head-check refusal raised inside the drain's hold leaves the lease held, so the next export or
    start of the service finds the vault busy."""
    assert migrate_apply(vault) == 0
    other = export_member.Head("another-store", 1, "0" * 64)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(export_member, "copy_head", lambda root: other)
        with pytest.raises(vault_portability.PortabilityError) as refused:
            export(vault, tmp_path)
    assert refused.value.code == export_member.BEHIND_COPY

    assert export(vault, tmp_path).archive_path.exists()


def test_an_export_of_a_diverged_store_refuses_until_adopt_local_resolves_it(c_vault, tmp_path, monkeypatch):
    """Defect: an export of a store that records a divergence reports a complete archive, which a restore then
    refuses with a code that names nothing to change. Before 10.11 the export's process decided the outcome,
    so the case runs in the service's process and in one that serves no vault, as a Cloud export Job does."""
    monkeypatch.setattr(runtime, "WATCH_SECONDS", 0.05)
    _lease_environment(c_vault, monkeypatch)
    _published(c_vault)
    path = replica.replica_path(c_vault.root)
    path.write_bytes(path.read_bytes() + b"\0")  # a copy that this host did not publish lands over its own
    _preserved(c_vault)

    with pytest.MonkeyPatch.context() as no_service:
        no_service.setattr(runtime, "_SERVING", {})
        assert refusal(c_vault.root, tmp_path).code == export_member.DIVERGED
    refused = refusal(c_vault.root, tmp_path)
    assert refused.code == export_member.DIVERGED
    assert "maintenance.adopt_local" in refused.reason

    with library_scope():
        preview = commands.op_maintain_memory(c_vault.root, mode="collections-store-adopt-local")
        applied = commands.op_maintain_memory(c_vault.root, mode="collections-store-adopt-local", apply=True,
                                              plan_id=preview["plan_id"], why="the other copy is stale")
    assert applied["status"] == "adopted", applied.get("reason")
    result = export(c_vault.root, tmp_path)
    assert vault_portability.prepare_restore(
        result.archive_path, tmp_path / "staged", context=context("restore-member", "restore-staging")).staging_root
