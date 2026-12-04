"""make-cloud-cells-operator-resistant D2: the date by which the platform copies of a deleted cell's keys expire.
The pure rule is checked on its own; the passes show what cellctl records from the relay's listings and from
the cluster's snapshot records, and when."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta
from pathlib import Path

import asyncpg
import pytest

from cellctl import db, reconcile
from cellctl.key_expiry import (
    CELL_DATA_BUCKET,
    CLUSTER_DATASTORE,
    CONTROL_DATABASE,
    LAST_LIVE_KEY,
    OBJECT_VERSIONS,
    OBSERVED_HIDE,
    backup_expiry,
    key_expiry,
    retained_inventory,
)
from cellctl.storage.fake_b2 import FakeB2
from cellctl.storage.fake_hetzner import FakeHetznerVolumeProvider

from .conftest import CellDatabase
from .test_deletion_relay import (
    CELL,
    HIDDEN,
    IAT,
    PURGE_AFTER,
    ReadCountingB2,
    _grant,
    _purged,
    _store_grant,
)
from .test_reconcile import FakeClusterGateway, _cluster_config, _secrets_config, _seed_cell

LAST_LIVE = IAT
CONTROL, DATASTORE, LOCKED = 17, 19, 23
MAX_AGE = 3600


def _source(kind: str, seconds: int, *, starts: str = "last_live_key", bucket: str | None = None,
            observed_at: datetime = LAST_LIVE) -> dict:
    source = {"kind": kind, "source": f"deployed {kind}", "starts": starts, "retention_seconds": seconds,
              "observed_at": observed_at.isoformat()}
    return {**source, "bucket": bucket} if bucket else source


def _stores(**locked: object) -> list[dict]:
    """The three stores of a deployment whose new cells back up to the locked bucket."""
    return [
        _source("control_database", CONTROL),
        _source("cluster_datastore", DATASTORE),
        {**_source("object_versions", LOCKED, starts="observed_hide", bucket="cell_data"), **locked},
    ]


def _expiry(inventory: list, *, legacy: bool = False, hidden: datetime | None = None,
            absent: datetime | None = None) -> datetime | None:
    return key_expiry(inventory, last_live_key=LAST_LIVE, legacy_store=legacy, hidden_at=hidden, absent_at=absent)


def test_a_locked_bucket_cell_is_unknown_until_a_hide_and_then_counts_from_the_hide() -> None:
    """Defect: the locked bucket's window counts from the last live key, so a cell whose purge never ran, or is
    held, gets a date that passes while its backups still hold the keys."""
    assert _expiry(_stores()) is None

    hidden = LAST_LIVE + timedelta(days=8)
    assert _expiry(_stores(), hidden=hidden) == hidden + timedelta(seconds=LOCKED)


def test_the_date_is_the_latest_end_so_a_provider_window_can_outlast_the_hide() -> None:
    """Defect: the date takes the bucket window alone, and ends before the control database's backups do."""
    inventory = [_source("control_database", 10**6), *_stores()[1:]]

    assert _expiry(inventory, hidden=LAST_LIVE + timedelta(seconds=5)) == LAST_LIVE + timedelta(seconds=10**6)


def test_a_cell_with_no_version_and_no_hide_meets_the_bucket_window_and_rests_on_the_other_stores() -> None:
    """Defect: a cell deleted before its first backup waits for a hide that never comes, and stays unknown."""
    assert _expiry(_stores(), absent=LAST_LIVE + timedelta(days=8)) == LAST_LIVE + timedelta(seconds=DATASTORE)


def test_a_cell_in_the_legacy_bucket_stays_unknown_whatever_the_listings_show() -> None:
    """Defect: the cell-data bucket's window is applied to a cell whose backups sit in the founder bucket, which
    never deletes a hidden version, so its date passes with the keys still stored."""
    later = LAST_LIVE + timedelta(days=8)

    assert _expiry(_stores(), legacy=True, hidden=later, absent=later) is None


def test_the_backup_date_uses_only_the_cells_own_known_window() -> None:
    hidden = LAST_LIVE + timedelta(days=8)
    own = _stores()[2]

    assert _expiry([own], hidden=hidden) is None
    assert backup_expiry([own], last_live_key=LAST_LIVE, legacy_store=False, hidden_at=hidden) == (
        hidden + timedelta(seconds=LOCKED)
    )
    assert backup_expiry([own], last_live_key=LAST_LIVE, legacy_store=True, hidden_at=hidden) is None
    assert backup_expiry([own], last_live_key=LAST_LIVE, legacy_store=False, hidden_at=None) is None
    assert backup_expiry([own, {**own, "stale": True}], last_live_key=LAST_LIVE,
                         legacy_store=False, hidden_at=hidden) is None


def test_a_source_for_the_cells_own_bucket_that_counts_from_the_last_live_key_needs_no_listing() -> None:
    """Defect: a provider-enforced window on the cell's bucket is held back for a hide, so its cells stay unknown."""
    inventory = [*_stores()[:2], _source("object_versions", LOCKED, bucket="cell_data")]

    assert _expiry(inventory) == LAST_LIVE + timedelta(seconds=LOCKED)


def test_a_source_observed_longer_ago_than_the_maximum_age_at_the_last_live_key_stays_unknown_for_good() -> None:
    """Defect: the age is checked again at each forecast, so a source that was stale at the last live key turns
    fresh when the deployment raises the maximum age, and a date appears that no fresh source supports."""
    old = LAST_LIVE - timedelta(seconds=MAX_AGE + 1)
    sources = [_source("control_database", CONTROL, observed_at=old), *_stores()[1:]]

    inventory = retained_inventory(sources, LAST_LIVE, MAX_AGE)

    assert [source.get("stale") for source in inventory] == [True, None, None]
    assert _expiry(inventory, hidden=LAST_LIVE + timedelta(days=8)) is None
    assert retained_inventory(sources, LAST_LIVE, MAX_AGE * 10)[0].get("stale") is None


def test_a_source_exactly_as_old_as_the_maximum_age_is_fresh_and_no_maximum_age_leaves_none_fresh() -> None:
    """Defect: the age bound is off by one, or a missing configuration value makes every source count as fresh."""
    edge = LAST_LIVE - timedelta(seconds=MAX_AGE)
    sources = [_source("control_database", CONTROL, observed_at=edge), *_stores()[1:]]

    assert retained_inventory(sources, LAST_LIVE, MAX_AGE)[0].get("stale") is None
    assert all(source["stale"] for source in retained_inventory(sources, LAST_LIVE, None))


@pytest.mark.parametrize("invalid", [
    {"observed_at": "unobserved"}, {"observed_at": "2026-01-01T00:00:00"},
    {"observed_at": "2026-01-02T00:00:00+00:00"}, {"observed_at": None},
    {"source": " "}, {"source": 7}, {"retention_seconds": True}, {"retention_seconds": -1},
    {"retention_seconds": 10**30}, {"starts": None}, {"starts": "at_deletion"},
    {"kind": "backup_bucket"}, {"stale": True},
], ids=str)
def test_invalid_retention_evidence_never_establishes_a_finite_expiry(invalid: dict) -> None:
    """Defect: a malformed observation, source, window, start or arithmetic reads as a known date and claims an
    expiry that no source supports."""
    sources = _stores()
    sources[0].update(invalid)

    assert _expiry(sources, hidden=LAST_LIVE + timedelta(days=8)) is None


@pytest.mark.parametrize(("position", "change"), [
    (0, {"starts": "observed_hide"}),  # nothing records a hide for the control database
    (2, {"bucket": "an_unknown_bucket"}),
], ids=["a hide start on the control database", "an unknown bucket"])
def test_a_start_or_bucket_that_the_listings_cannot_back_is_unknown(position: int, change: dict) -> None:
    """Defect: a source that counts from a hide that cellctl never observes, or names a bucket no cell lives in,
    is taken as a window and the date rests on nothing."""
    sources = _stores()
    sources[position].update(change)

    assert _expiry(sources, hidden=LAST_LIVE + timedelta(days=8)) is None


@pytest.mark.parametrize("duplicate", [
    _source("object_versions", LOCKED, bucket="cell_data"),
    _source("control_database", CONTROL * 2),
], ids=["a second locked-bucket source that counts from the last live key", "a second control-database source"])
def test_a_second_source_for_the_same_store_and_bucket_leaves_the_date_unknown(duplicate: dict) -> None:
    """Defect: the later source replaces the earlier one, so a second locked-bucket source drops the window that
    counts from the hide, and the date passes while the purge has not yet run."""
    assert _expiry([*_stores(), duplicate], hidden=LAST_LIVE + timedelta(days=8)) is None
    assert _expiry([*_stores(), duplicate]) is None


def test_a_deployment_that_declares_no_source_for_a_store_has_no_date() -> None:
    """Defect: a missing control-database or datastore source is skipped, and the date leaves a store out."""
    assert _expiry([_stores()[1], _stores()[2]], hidden=LAST_LIVE + timedelta(days=8)) is None
    assert _expiry([_stores()[0], _stores()[2]], hidden=LAST_LIVE + timedelta(days=8)) is None
    assert _expiry(_stores()[:2], hidden=LAST_LIVE + timedelta(days=8)) is None


# -- what a pass records ------------------------------------------------------------------------------------------

def _config(**changes: object) -> reconcile.ClusterConfig:
    return dataclasses.replace(
        _cluster_config(), deletion_grant_column=True, key_retention_sources=tuple(_stores()),
        key_retention_max_age=MAX_AGE, **changes)


class Deletion:
    """A deleted cell whose last live key went at LAST_LIVE, and the passes that follow its deletion grant."""

    def __init__(self, cell_db: CellDatabase) -> None:
        self.cell_db = cell_db
        self.cluster, self.memory, self.backups = FakeClusterGateway(), reconcile.LoopMemory(), FakeB2()
        self.config = _config()

    async def __aenter__(self) -> Deletion:
        await _seed_cell(self.cell_db, CELL, "tenant-deleted", desired_state="deleted")
        await _store_grant(self.cell_db, CELL, _grant(CELL))
        self.connection = await asyncpg.connect(self.cell_db.dsn(role="exomem_cellctl"))
        inventory = retained_inventory(list(self.config.key_retention_sources), LAST_LIVE, MAX_AGE)
        await db.write_observed(self.connection, CELL, {
            "last_live_key_destroyed_at": LAST_LIVE, "key_retention_sources": json.dumps(inventory, sort_keys=True),
            "keys_expire_at": _expiry(inventory)})
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.connection.close()

    async def run(self, now: datetime):
        await reconcile.reconcile_once(self.connection, self.cluster, FakeHetznerVolumeProvider(), _secrets_config(),
                                       self.config, now=now, memory=self.memory, backup_listing=self.backups)
        return await db.select_row(self.connection, CELL)


async def test_a_locked_bucket_cell_gets_its_date_from_the_purges_hide_and_its_absence_from_the_providers_delete(
    cell_db: CellDatabase,
) -> None:
    """Defect: the date starts at a hide of one file while others stay current, or the first listing without a
    current file never records the hide, or a version that is only hidden is recorded as absent."""
    async with Deletion(cell_db) as deletion:
        await db.write_observed(deletion.connection, CELL, {"custody_observation": json.dumps({"volume": "per-cell-key"})})
        # The purge is held: one file is hidden and another is current.
        _purged(deletion.backups, "restic/data/1", hidden_at=HIDDEN)
        deletion.backups.seed_object(f"cells/{CELL}/restic/data/2", action="upload", uploaded_at=IAT)
        row = await deletion.run(PURGE_AFTER)
        assert (row.backup_hidden_at, row.backup_absent_at, row.keys_expire_at) == (None, None, None)
        assert json.loads(row.custody_observation) == {"volume": "per-cell-key"}

        # The purge ran: every file is hidden, and the hidden versions are still listed.
        deletion.backups = FakeB2()
        _purged(deletion.backups, "restic/data/1", hidden_at=HIDDEN)
        _purged(deletion.backups, "restic/data/2", hidden_at=HIDDEN + timedelta(seconds=7))
        row = await deletion.run(PURGE_AFTER + timedelta(hours=1))
        assert row.backup_hidden_at == HIDDEN + timedelta(seconds=7)
        assert row.backup_absent_at is None
        assert row.keys_expire_at == HIDDEN + timedelta(seconds=7 + LOCKED)
        assert json.loads(row.custody_observation) == {
            "volume": "per-cell-key",
            "backup_expires_at": (HIDDEN + timedelta(seconds=7 + LOCKED)).isoformat(),
        }

        # The provider deleted the versions, and only the hide markers are left.
        deletion.backups = FakeB2()
        _purged(deletion.backups, "restic/data/1", hidden_at=HIDDEN, versions_left=False)
        _purged(deletion.backups, "restic/data/2", hidden_at=HIDDEN + timedelta(seconds=7), versions_left=False)
        later = PURGE_AFTER + timedelta(hours=2)
        row = await deletion.run(later)
        assert row.backup_absent_at == later
        assert row.backup_hidden_at == HIDDEN + timedelta(seconds=7)
        assert row.keys_expire_at == HIDDEN + timedelta(seconds=7 + LOCKED)
        assert json.loads(row.custody_observation)["backup_expires_at"] == (
            HIDDEN + timedelta(seconds=7 + LOCKED)
        ).isoformat()


async def test_after_the_hide_is_recorded_a_pass_reads_no_further_than_the_first_stored_version(
    cell_db: CellDatabase,
) -> None:
    """Defect: for days after the purge, until the provider deletes the hidden versions, each hourly recheck reads
    the whole listing, though the recorded hide leaves only the absence to learn and one stored version settles it."""
    async with Deletion(cell_db) as deletion:
        await db.write_observed(deletion.connection, CELL, {"backup_hidden_at": HIDDEN})
        deletion.backups = ReadCountingB2()
        for name in ("restic/data/1", "restic/data/2", "restic/data/3"):
            _purged(deletion.backups, name, hidden_at=HIDDEN)

        row = await deletion.run(PURGE_AFTER)

    assert deletion.backups.pulled == 2  # the first hide marker, then the version it hid
    assert (row.backup_hidden_at, row.backup_absent_at) == (HIDDEN, None)


async def test_a_cell_deleted_before_its_first_backup_gets_a_date_from_the_other_stores(cell_db: CellDatabase) -> None:
    """Defect: a cell with no backup file ever waits for a hide that never comes, and its date stays unknown."""
    async with Deletion(cell_db) as deletion:
        row = await deletion.run(PURGE_AFTER)

    assert row.backup_hidden_at is None
    assert row.backup_absent_at == PURGE_AFTER
    assert row.keys_expire_at == LAST_LIVE + timedelta(seconds=DATASTORE)
    assert "backup_expires_at" not in json.loads(row.custody_observation or "{}")


async def test_a_cell_that_keeps_a_stored_b2_key_records_no_listing_evidence_and_no_date(cell_db: CellDatabase) -> None:
    """Defect: cellctl lists the locked bucket for a cell whose backups sit in the founder bucket, sees nothing,
    and records absence and a date for backups that it never read."""
    async with Deletion(cell_db) as deletion:
        # What decide leaves on a deleted old cell: the key ID as its mark, and no wrapped key.
        await db.write_observed(deletion.connection, CELL, {"b2_key_id": "old-key-id", "keys_expire_at": None})
        row = await deletion.run(PURGE_AFTER)

    assert (row.backup_hidden_at, row.backup_absent_at, row.keys_expire_at) == (None, None, None)


async def test_a_pass_never_replaces_a_recorded_date_with_an_unknown_one(cell_db: CellDatabase) -> None:
    """Defect: a cell deleted before this release has a date and an inventory without `starts`; its next listing
    reads that inventory as unknown and clears the date."""
    async with Deletion(cell_db) as deletion:
        old = [{k: v for k, v in source.items() if k not in ("starts", "bucket")} for source in _stores()]
        recorded = LAST_LIVE + timedelta(days=40)
        await db.write_observed(deletion.connection, CELL, {
            "key_retention_sources": json.dumps(old), "keys_expire_at": recorded})
        row = await deletion.run(PURGE_AFTER)

    assert row.backup_absent_at == PURGE_AFTER
    assert row.keys_expire_at == recorded


# -- node-local datastore snapshots -------------------------------------------------------------------------------

async def test_a_node_local_snapshot_taken_before_the_last_live_key_keeps_the_cell_uncleared_until_it_is_gone(
    cell_db: CellDatabase,
) -> None:
    """Defect: a snapshot that only a node holds, with no bucket rule over it, is never counted, so the owner status
    reports the copies expired while the keys sit in it; or a snapshot taken after the last live key blocks it."""
    async with Deletion(cell_db) as deletion:
        before, after = LAST_LIVE - timedelta(hours=3), LAST_LIVE + timedelta(hours=3)
        deletion.cluster.node_snapshots = [before, after]
        assert (await deletion.run(PURGE_AFTER)).node_snapshots_cleared_at is None

        deletion.cluster.node_snapshots = [after]
        later = PURGE_AFTER + timedelta(hours=2)
        assert (await deletion.run(later)).node_snapshots_cleared_at == later


async def test_one_statement_clears_every_waiting_cell_whose_last_live_key_is_at_or_before_the_oldest_snapshot(
    cell_db: CellDatabase,
) -> None:
    """Defect: each waiting cell gets its own update. One old on-demand snapshot makes every later deletion wait,
    and its removal clears them all in one pass, so that pass's statements grow with the deletions."""
    async with Deletion(cell_db) as deletion:
        oldest = LAST_LIVE + timedelta(hours=3)
        for cell_id, last_live in (("bbbbbbbbbbbbbbbb", oldest), ("cccccccccccccccc", oldest + timedelta(hours=1))):
            await _seed_cell(cell_db, cell_id, f"tenant-{cell_id}", desired_state="deleted")
            await db.write_observed(deletion.connection, cell_id, {"last_live_key_destroyed_at": last_live})
        deletion.cluster.node_snapshots = [oldest + timedelta(hours=2), oldest]
        updates: list[str] = []
        deletion.connection.add_query_logger(
            lambda logged: updates.append(logged.query)
            if logged.query.startswith("UPDATE") and "node_snapshots_cleared_at" in logged.query else None)

        await deletion.run(PURGE_AFTER)

        cleared = {row.cell_id: row.node_snapshots_cleared_at for row in await db.select_all_rows(deletion.connection)}
    assert cleared == {CELL: PURGE_AFTER, "bbbbbbbbbbbbbbbb": PURGE_AFTER, "cccccccccccccccc": None}
    assert len(updates) == 1


async def test_a_failed_or_empty_snapshot_listing_or_a_record_with_no_creation_time_clears_nothing(
    cell_db: CellDatabase,
) -> None:
    """Defect: a failed or empty list reads as no snapshots, or a record whose time is unknown reads as a recent
    one, and the cell is cleared while an old snapshot may still hold its keys."""
    async with Deletion(cell_db) as deletion:
        deletion.cluster.node_snapshot_listing_fails = True
        assert (await deletion.run(PURGE_AFTER)).node_snapshots_cleared_at is None

        deletion.cluster.node_snapshot_listing_fails = False
        deletion.cluster.node_snapshots = [None]
        assert (await deletion.run(PURGE_AFTER + timedelta(hours=2))).node_snapshots_cleared_at is None

        deletion.cluster.node_snapshots = []
        assert (await deletion.run(PURGE_AFTER + timedelta(hours=4))).node_snapshots_cleared_at is None


async def test_the_snapshot_records_are_listed_once_an_hour_and_only_while_a_cell_waits(cell_db: CellDatabase) -> None:
    """Defect: every pass lists the cluster's snapshot records, or lists them for a fleet with no deleted cell
    that waits on them."""
    async with Deletion(cell_db) as deletion:
        deletion.cluster.node_snapshots = [LAST_LIVE - timedelta(hours=1)]
        for minutes in (0, 10, 50):
            await deletion.run(PURGE_AFTER + timedelta(minutes=minutes))
        assert deletion.cluster.node_snapshot_listings == 1

        await deletion.run(PURGE_AFTER + timedelta(minutes=61))
        assert deletion.cluster.node_snapshot_listings == 2

        await db.write_observed(deletion.connection, CELL, {"node_snapshots_cleared_at": PURGE_AFTER})
        await deletion.run(PURGE_AFTER + timedelta(hours=3))
        assert deletion.cluster.node_snapshot_listings == 2


def test_the_source_tokens_are_the_chart_schema_tokens_that_cellctl_and_the_owner_status_read() -> None:
    """Defect: a token renamed in the chart or in cellctl passes the chart's check but is not one that cellctl or
    the Substrate owner status reads. A renamed kind leaves the owner with no store, or the wrong one, while
    copies remain: that status names `cluster_datastore` and `object_versions`. A renamed `starts` or `bucket`
    makes every rendered source unreadable, so every deleted cell's date stays unknown."""
    schema = json.loads((Path(__file__).resolve().parents[3] / "infra/helm/platform/values.schema.json")
                        .read_text(encoding="utf-8"))
    tokens = schema["properties"]["cellctl"]["properties"]["keyRetentionSources"]["items"]["properties"]

    assert tokens["kind"]["enum"] == [CONTROL_DATABASE, CLUSTER_DATASTORE, OBJECT_VERSIONS]
    assert tokens["kind"]["enum"] == ["control_database", "cluster_datastore", "object_versions"]
    assert tokens["starts"]["enum"] == [LAST_LIVE_KEY, OBSERVED_HIDE]
    assert tokens["bucket"]["enum"] == [CELL_DATA_BUCKET]
