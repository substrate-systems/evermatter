"""Exercise the journal against the migrated Substrate schema and real executor role."""

from __future__ import annotations

from base64 import b32encode
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import asyncpg
from evermatter.cloud_binding_store import StorageBindingJournal
from evermatter.cloud_writer_fence import WriterFenceJournal


async def _bind(pool: asyncpg.Pool, cell: str) -> UUID:
    """A fence names a binding the journal holds for its own cell, so each test records one first."""
    binding = uuid4()
    volume = SimpleNamespace(
        provider="topolvm", csi_volume_handle=f"pvc-{uuid4()}", physical_uuid=f"{uuid4().hex[:6]}-{uuid4().hex[:4]}",
        lineage=(), namespace_uid=uuid4(), claim_uid=uuid4(), volume_uid=uuid4(),
    )
    assert await StorageBindingJournal(pool).create(cell, binding, volume) is not None
    return binding


async def test_committed_permit_recovers_only_for_the_recorded_worker(cell_db) -> None:
    cell, attempt, writer = b32encode(uuid4().bytes[:10]).decode().lower(), uuid4(), uuid4()
    pod, account, grant, process = uuid4(), uuid4(), uuid4(), uuid4()

    async with asyncpg.create_pool(cell_db.dsn(role="exomem_executor"), min_size=1, max_size=2) as pool:
        journal = WriterFenceJournal(pool)
        active = await journal.open(
            writer_id=writer, attempt_id=attempt, cell_id=cell, operation="restore",
            storage_binding_id=await _bind(pool, cell), permit_until=datetime.now(UTC) + timedelta(minutes=1),
        )
        assert active is not None
        bound = await journal.bind_worker(active, pod_uid=pod, account_uid=account)
        assert bound is not None
        await journal.consume_grant(
            bound, pod_uid=pod, account_uid=account, process_nonce=process, grant_id=grant, receipt="receipt",
        )

    async with asyncpg.create_pool(cell_db.dsn(role="exomem_executor"), min_size=1, max_size=2) as pool:
        journal = WriterFenceJournal(pool)
        recovered = await journal.active(cell)
        assert recovered == bound
        assert await journal.read_consumed_grant(
            recovered, pod_uid=pod, account_uid=account, process_nonce=process,
        ) == "receipt"
        assert await journal.read_consumed_grant(
            recovered, pod_uid=uuid4(), account_uid=account, process_nonce=process,
        ) is None
        assert await journal.read_consumed_grant(
            recovered, pod_uid=pod, account_uid=uuid4(), process_nonce=process,
        ) is None
        assert await journal.read_consumed_grant(
            recovered, pod_uid=pod, account_uid=account, process_nonce=uuid4(),
        ) is None
        assert await journal.consume_grant(
            recovered, pod_uid=pod, account_uid=account, process_nonce=uuid4(), grant_id=grant, receipt="receipt",
        ) is None
        assert await journal.record_unmount(recovered, evidence_id=uuid4())


async def test_failed_rotation_keeps_the_fence_and_undo_gets_a_new_writer(cell_db) -> None:
    async with asyncpg.create_pool(cell_db.dsn(role="exomem_executor"), min_size=1, max_size=2) as pool:
        journal = WriterFenceJournal(pool)
        cell, attempt = b32encode(uuid4().bytes[:10]).decode().lower(), uuid4()
        binding = await _bind(pool, cell)
        deadline = datetime.now(UTC) + timedelta(minutes=1)
        active = await journal.open(
            writer_id=uuid4(), attempt_id=attempt, cell_id=cell, operation="restore",
            storage_binding_id=binding, permit_until=deadline,
        )
        assert active is not None
        pod, account, process = uuid4(), uuid4(), uuid4()
        bound = await journal.bind_worker(active, pod_uid=pod, account_uid=account)
        assert bound is not None
        await journal.consume_grant(
            bound, pod_uid=pod, account_uid=account, process_nonce=process, grant_id=uuid4(), receipt="restore",
        )

        writer, unmount, undo_evidence = uuid4(), uuid4(), uuid4()
        refused = await journal.replace_writer(
            bound, writer_id=writer, evidence_id=unmount, storage_binding_id=binding,
            permit_until=datetime.now(UTC) - timedelta(seconds=1), undo_evidence_id=undo_evidence,
        )
        assert refused is None
        assert await journal.active(cell) == bound

        undo = await journal.replace_writer(
            bound, writer_id=writer, evidence_id=unmount, storage_binding_id=binding,
            permit_until=deadline, undo_evidence_id=undo_evidence,
        )
        assert undo is not None
        assert (undo.writer_id, undo.attempt_id, undo.worker_pod_uid) == (writer, attempt, None)
        assert undo.fence_generation > bound.fence_generation
        assert await journal.read_consumed_grant(
            bound, pod_uid=pod, account_uid=account, process_nonce=process,
        ) is None

        undo_pod = uuid4()
        undo = await journal.bind_worker(undo, pod_uid=undo_pod, account_uid=account)
        assert undo is not None
        assert await journal.consume_grant(
            undo, pod_uid=undo_pod, account_uid=account, process_nonce=uuid4(), grant_id=uuid4(), receipt="undo"
        ) == "undo"
        assert await journal.record_unmount(undo, evidence_id=uuid4())
