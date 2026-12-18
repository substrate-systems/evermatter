"""The etcd-snapshots-stale alert: K3s stops snapshotting or uploading, and nothing else says so."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from cellctl import alerts, reconcile
from cellctl.k8s_client import ClusterClient
from cellctl.reconcile import ClusterConfig
from cellctl.state import NewestEtcdSnapshots

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
AFTER = timedelta(hours=2)
FRESH = NOW - timedelta(minutes=20)
OLD = NOW - AFTER - timedelta(minutes=1)


@pytest.mark.parametrize(
    ("newest", "expected"),
    [
        (NewestEtcdSnapshots(node_local=FRESH, bucket=FRESH), False),
        (NewestEtcdSnapshots(node_local=OLD, bucket=FRESH), True),
        (NewestEtcdSnapshots(node_local=FRESH, bucket=OLD), True),
        (NewestEtcdSnapshots(node_local=None, bucket=None), True),
        # An absent kind is as stale as an old one: no bucket copy at all means the upload never worked.
        (NewestEtcdSnapshots(node_local=FRESH, bucket=None), True),
        (None, None),
    ],
    ids=["fresh", "stale-node-copy", "stale-bucket-copy", "none-at-all", "no-bucket-copy", "failed-listing"],
)
def test_the_alert_fires_when_either_kind_is_stale_or_absent_and_is_unknown_when_the_listing_failed(
    newest, expected
) -> None:
    assert alerts.etcd_snapshots_stale(newest, NOW, after=AFTER) is expected


def _record(*, bucket: bool, taken: str | None, ready: bool | None = True) -> dict:
    status = {key: value for key, value in (("creationTime", taken), ("readyToUse", ready)) if value is not None}
    return {"spec": {"s3": {"bucket": "b"}} if bucket else {"snapshotName": "local"}, "status": status}


class _Records:
    """The custom objects API as the gateway calls it: pages of 500 linked by a continue token."""

    def __init__(self, *pages: list[dict] | Exception) -> None:
        self.pages = list(pages)

    def list_cluster_custom_object(self, group, version, plural, *, limit, _continue):
        assert (group, plural) == ("k3s.cattle.io", "etcdsnapshotfiles")
        index = int(_continue or 0)
        page = self.pages[index]
        if isinstance(page, Exception):
            raise page
        more = {"continue": str(index + 1)} if index + 1 < len(self.pages) else {}
        return {"items": page, "metadata": more}


def _gateway(*pages: list[dict] | Exception) -> ClusterClient:
    gateway = ClusterClient.__new__(ClusterClient)
    gateway._custom = _Records(*pages)
    return gateway


def test_the_listing_takes_the_newest_usable_record_of_each_kind_across_pages() -> None:
    gateway = _gateway(
        [_record(bucket=False, taken="2026-01-01T09:00:00Z"), _record(bucket=True, taken="2026-01-01T09:30:00Z")],
        [_record(bucket=False, taken="2026-01-01T11:00:00Z"), _record(bucket=True, taken="2026-01-01T10:00:00Z")],
    )

    assert gateway.newest_etcd_snapshots() == NewestEtcdSnapshots(
        node_local=datetime(2026, 1, 1, 11, tzinfo=UTC), bucket=datetime(2026, 1, 1, 10, tzinfo=UTC))


def test_a_failed_snapshot_or_upload_never_makes_a_stopped_schedule_look_fresh() -> None:
    """K3s records the failed attempt too, with a creation time and no readiness."""
    gateway = _gateway([
        _record(bucket=False, taken="2026-01-01T08:00:00Z"),
        _record(bucket=False, taken="2026-01-01T11:50:00Z", ready=False),
        _record(bucket=True, taken="2026-01-01T11:50:00Z", ready=None),
        _record(bucket=True, taken="not a time"),
        _record(bucket=True, taken=None),
    ])

    assert gateway.newest_etcd_snapshots() == NewestEtcdSnapshots(
        node_local=datetime(2026, 1, 1, 8, tzinfo=UTC), bucket=None)


def test_a_failed_page_raises_instead_of_passing_for_the_whole_list() -> None:
    gateway = _gateway([_record(bucket=False, taken="2026-01-01T11:00:00Z")], OSError("page two failed"))

    with pytest.raises(OSError, match="page two failed"):
        gateway.newest_etcd_snapshots()
    with pytest.raises(OSError, match="page two failed"):
        gateway.list_node_snapshots()


def test_the_cell_deletion_listing_still_returns_every_node_local_record_and_no_bucket_copy() -> None:
    """The deletion clock reads records as they are: failed ones and unreadable times included."""
    gateway = _gateway([
        _record(bucket=False, taken="2026-01-01T08:00:00Z"),
        _record(bucket=False, taken="2026-01-01T09:00:00Z", ready=False),
        _record(bucket=False, taken=None),
        _record(bucket=True, taken="2026-01-01T07:00:00Z"),
    ])

    assert gateway.list_node_snapshots() == [
        datetime(2026, 1, 1, 8, tzinfo=UTC), datetime(2026, 1, 1, 9, tzinfo=UTC), None]


class _Cluster:
    def __init__(self) -> None:
        self.newest: NewestEtcdSnapshots | Exception = NewestEtcdSnapshots(FRESH, FRESH)
        self.reads = 0

    def newest_etcd_snapshots(self) -> NewestEtcdSnapshots:
        self.reads += 1
        if isinstance(self.newest, Exception):
            raise self.newest
        return self.newest

    def read_secret_value(self, namespace: str, name: str, key: str) -> str:
        return "https://receiver.example/alerts/token"


async def test_a_stopped_schedule_raises_the_alert_and_a_failed_listing_neither_raises_nor_resolves_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sent: list[tuple[str, bool]] = []
    monkeypatch.setattr(alerts, "deliver", lambda url, *, alert, active, observed_at: sent.append((alert, active)))
    cluster = _Cluster()
    config = ClusterConfig(
        object_storage_bucket="b",
        alert_delivery_secret=("exomem-platform", "exomem-hosted-alert-delivery", "url"),
        alert_thresholds=alerts.AlertThresholds(
            unavailable_after=timedelta(minutes=15), disk_free_floor_bytes=1, recall_lag_after=timedelta(minutes=10),
            etcd_snapshot_stale_after=AFTER),
    )
    memory = reconcile.LoopMemory()

    async def check_at(minutes: int) -> None:
        await reconcile._etcd_snapshot_alert(cluster, config, NOW + timedelta(minutes=minutes), memory)

    await check_at(0)  # fresh: a first, quiet state
    cluster.newest = NewestEtcdSnapshots(node_local=FRESH, bucket=OLD)
    await check_at(2)  # inside the interval: not read again
    assert cluster.reads == 1
    await check_at(6)
    cluster.newest = OSError("api unavailable")
    with caplog.at_level(logging.ERROR, logger=reconcile.logger.name):
        await check_at(12)  # an unreadable list neither resolves the alert nor shows it fresh
    assert "could not be listed" in caplog.text
    cluster.newest = NewestEtcdSnapshots(node_local=FRESH, bucket=FRESH)
    await check_at(18)

    assert sent == [(alerts.ETCD_SNAPSHOT_ALERT, False), (alerts.ETCD_SNAPSHOT_ALERT, True),
                    (alerts.ETCD_SNAPSHOT_ALERT, False)]


async def test_an_alert_that_is_off_reads_nothing() -> None:
    cluster = _Cluster()
    config = ClusterConfig(object_storage_bucket="b",
                           alert_delivery_secret=("exomem-platform", "exomem-hosted-alert-delivery", "url"),
                           alert_thresholds=alerts.AlertThresholds(
                               unavailable_after=timedelta(minutes=15), disk_free_floor_bytes=1,
                               recall_lag_after=timedelta(minutes=10)))

    await reconcile._etcd_snapshot_alert(cluster, config, NOW, reconcile.LoopMemory())

    assert cluster.reads == 0



async def test_a_failed_delivery_retries_a_minute_later_without_reading_the_records_again(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check runs every five minutes, but a receiver that was down must hear of the alert at the retry."""
    attempts: list[datetime] = []

    def deliver(url, *, alert, active, observed_at):
        attempts.append(observed_at)
        if len(attempts) == 1:
            raise OSError("receiver down")

    monkeypatch.setattr(alerts, "deliver", deliver)
    cluster = _Cluster()
    cluster.newest = NewestEtcdSnapshots(node_local=OLD, bucket=OLD)
    config = ClusterConfig(
        object_storage_bucket="b",
        alert_delivery_secret=("exomem-platform", "exomem-hosted-alert-delivery", "url"),
        alert_thresholds=alerts.AlertThresholds(
            unavailable_after=timedelta(minutes=15), disk_free_floor_bytes=1, recall_lag_after=timedelta(minutes=10),
            etcd_snapshot_stale_after=AFTER),
    )
    memory = reconcile.LoopMemory()

    for seconds in (0, 30, 61, 90):
        await reconcile._etcd_snapshot_alert(cluster, config, NOW + timedelta(seconds=seconds), memory)

    assert attempts == [NOW, NOW + timedelta(seconds=61)]
    assert cluster.reads == 1


def test_the_warning_age_lets_the_snapshot_schedule_miss_two_runs_before_the_alert_fires() -> None:
    """A bound below three intervals would fire on one slow upload; one above it would hide a stopped schedule."""
    root = Path(__file__).resolve().parents[3]
    template = (root / "infra/ansible/roles/k3s/templates/config.yaml.j2").read_text(encoding="utf-8")
    schedule = re.search(r'^etcd-snapshot-schedule-cron:\s*"([^"]*)"', template, re.MULTILINE)
    assert schedule, "the K3s config template no longer sets etcd-snapshot-schedule-cron"
    # Only a steady `*/N` minutes schedule has an interval to compare; any other form needs this test extended.
    steady = re.fullmatch(r"\*/(\d+) \* \* \* \*", schedule.group(1))
    assert steady, f"extend this test to read the snapshot schedule {schedule.group(1)!r}"
    interval = int(steady.group(1)) * 60
    warn_age = json.loads((root / "infra/contracts/observability-v1.json").read_text(encoding="utf-8"))[
        "alerts"]["etcd_snapshot_warn_age_seconds"]

    assert warn_age >= 3 * interval, (
        f"etcd_snapshot_warn_age_seconds is {warn_age}s, under three snapshot intervals of {interval}s")
