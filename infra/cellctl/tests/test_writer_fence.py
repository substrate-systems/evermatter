"""Exercise the journal against the migrated Substrate schema and real executor role."""

from __future__ import annotations

import os
from base64 import b32encode
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import pytest

from cellctl.writer_fence import WriterFenceJournal

_DATABASE = os.environ.get("CELLCTL_WRITER_TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(
    not _DATABASE, reason="set CELLCTL_WRITER_TEST_POSTGRES_DSN to an isolated migrated executor database"
)


async def test_committed_permit_recovers_only_for_the_recorded_worker() -> None:
    cell, attempt, writer = b32encode(uuid4().bytes[:10]).decode().lower(), uuid4(), uuid4()
    pod, account, grant, process = uuid4(), uuid4(), uuid4(), uuid4()

    async with asyncpg.create_pool(_DATABASE, min_size=1, max_size=2) as pool:
        journal = WriterFenceJournal(pool)
        active = await journal.open(
            writer_id=writer, attempt_id=attempt, cell_id=cell, operation="restore",
            storage_binding_id=uuid4(), permit_until=datetime.now(UTC) + timedelta(minutes=1),
        )
        assert active is not None
        bound = await journal.bind_worker(active, pod_uid=pod, account_uid=account)
        assert bound is not None
        await journal.consume_grant(
            bound, pod_uid=pod, account_uid=account, process_nonce=process, grant_id=grant, receipt="receipt",
        )

    async with asyncpg.create_pool(_DATABASE, min_size=1, max_size=2) as pool:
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


async def test_failed_rotation_keeps_the_fence_and_undo_gets_a_new_writer() -> None:
    async with asyncpg.create_pool(_DATABASE, min_size=1, max_size=2) as pool:
        journal = WriterFenceJournal(pool)
        cell, attempt, binding = b32encode(uuid4().bytes[:10]).decode().lower(), uuid4(), uuid4()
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
