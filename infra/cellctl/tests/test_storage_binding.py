"""Exercise the storage binding journal against the migrated Substrate schema and the real executor role."""

from __future__ import annotations

import os
from base64 import b32encode
from typing import NamedTuple
from uuid import UUID, uuid4

import asyncpg
import pytest

from cellctl.storage_binding import StorageBindingJournal

_DATABASE = os.environ.get("CELLCTL_WRITER_TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(
    not _DATABASE, reason="set CELLCTL_WRITER_TEST_POSTGRES_DSN to an isolated migrated executor database"
)


class Volume(NamedTuple):
    provider: str
    csi_volume_handle: str
    physical_uuid: str | None
    lineage: tuple[str, ...]
    namespace_uid: UUID
    claim_uid: UUID
    volume_uid: UUID


def _cell() -> str:
    return b32encode(uuid4().bytes[:10]).decode().lower()


def _topolvm(physical: str | None = None, lineage: tuple[str, ...] = ()) -> Volume:
    handle = f"pvc-{uuid4()}"
    return Volume("topolvm", handle, physical or f"{uuid4().hex[:6]}-{uuid4().hex[:4]}", lineage, uuid4(), uuid4(), uuid4())


async def test_a_binding_keeps_the_identity_it_was_created_with() -> None:
    cell, volume = _cell(), _topolvm(lineage=("origin-1", "origin-2"))
    hetzner = Volume("hetzner", str(uuid4().int % 10**9 + 1), None, (), uuid4(), uuid4(), uuid4())

    async with asyncpg.create_pool(_DATABASE, min_size=1, max_size=2) as pool:
        journal = StorageBindingJournal(pool)
        created = await journal.create(cell, uuid4(), volume)
        other = await journal.create(_cell(), uuid4(), hetzner)

        assert created is not None and other is not None
        assert (created.provider, created.csi_volume_handle, created.physical_uuid, created.lineage) == (
            "topolvm", volume.csi_volume_handle, volume.physical_uuid, ("origin-1", "origin-2"),
        )
        assert (other.provider, other.physical_uuid, other.lineage, other.superseded) == ("hetzner", None, (), False)
        assert await journal.current(cell) == created
        assert await journal.get(created.storage_binding_id) == created
        assert await journal.get(uuid4()) is None


async def test_a_cell_or_a_provider_volume_is_bound_once() -> None:
    cell, volume = _cell(), _topolvm()

    async with asyncpg.create_pool(_DATABASE, min_size=1, max_size=2) as pool:
        journal = StorageBindingJournal(pool)
        first = await journal.create(cell, uuid4(), volume)

        assert first is not None
        assert await journal.create(cell, uuid4(), _topolvm()) is None  # a second volume for the same cell
        assert await journal.create(_cell(), uuid4(), volume) is None  # the same volume for another cell
        assert await journal.current(cell) == first


async def test_a_replacement_supersedes_the_old_binding_and_a_volume_another_cell_holds_changes_nothing() -> None:
    cell, other_cell = _cell(), _cell()
    old_volume, held_volume, new_volume = _topolvm(), _topolvm(), _topolvm(lineage=("origin-1",))

    async with asyncpg.create_pool(_DATABASE, min_size=1, max_size=2) as pool:
        journal = StorageBindingJournal(pool)
        old = await journal.create(cell, uuid4(), old_volume)
        await journal.create(other_cell, uuid4(), held_volume)
        assert old is not None

        assert await journal.replace(old, uuid4(), held_volume) is None
        assert await journal.current(cell) == old  # the failed replacement rolled back whole

        new = await journal.replace(old, uuid4(), new_volume)

        assert new is not None and new.lineage == ("origin-1",)
        assert await journal.current(cell) == new
        retired = await journal.get(old.storage_binding_id)
        assert retired is not None and retired.superseded
        assert await journal.replace(old, uuid4(), _topolvm()) is None  # the old binding no longer advances
