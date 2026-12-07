"""acquire-sources-from-links D11: the platform alert for a saturated artifact broker."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from cellctl import alerts, reconcile
from cellctl.reconcile import ClusterConfig

from .test_reconcile import FakeClusterGateway

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
SECRET = ("exomem-platform", "exomem-hosted-alert-delivery", "url")


def _page(small: int, large: int, grants: int, quota: int = 0) -> str:
    return "\n".join([
        "# TYPE exomem_artifact_broker_acquire_saturated gauge",
        f'exomem_artifact_broker_acquire_saturated{{pool="small"}} {small}',
        f'exomem_artifact_broker_acquire_saturated{{pool="large"}} {large}',
        f'exomem_artifact_broker_acquire_saturated{{pool="grants"}} {grants}',
        "# TYPE exomem_artifact_broker_captions_quota_spent gauge",
        f'exomem_artifact_broker_captions_quota_spent {quota}',
        "",
    ])


class _BrokerGateway(FakeClusterGateway):
    def __init__(self) -> None:
        super().__init__()
        self.page: str | None = None
        self.scrapes: list[tuple[str, str, int]] = []

    def read_secret_value(self, namespace: str, name: str, key: str) -> str:
        return "https://receiver.example/alerts/token"

    def scrape_pod_metrics(self, namespace: str, selector: str, port: int) -> dict[str, str]:
        self.scrapes.append((namespace, selector, port))
        return {} if self.page is None else {"broker-pod": self.page}


async def test_a_saturated_broker_fires_once_and_resolves_once_and_an_unreadable_one_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The whole path: the broker's page, the alert rule, the memory that folds a repeated state, and the receiver.
    delivered: list[tuple[str, bool]] = []
    monkeypatch.setattr(alerts, "deliver", lambda url, *, alert, active, observed_at: delivered.append((alert, active)))
    cluster = _BrokerGateway()
    config = ClusterConfig(object_storage_bucket="b", alert_delivery_secret=SECRET,
                           artifact_broker_metrics_namespace="exomem-cloud")
    memory = reconcile.LoopMemory()

    async def read_at(seconds: int) -> None:
        await reconcile._broker_alerts(cluster, config, NOW + timedelta(seconds=seconds), memory)

    cluster.page = _page(0, 1, 0)
    await read_at(0)
    await read_at(10)  # inside the interval: not read again
    assert len(cluster.scrapes) == 1
    cluster.page = None
    await read_at(70)  # unreadable: nothing is sent, nothing resolves
    cluster.page = _page(0, 1, 0)
    await read_at(140)  # the same state again: folded
    cluster.page = _page(0, 0, 0)
    await read_at(210)

    # The captions-quota alert reads the same scrape: its clean page delivers its first resolved state once.
    assert delivered == [(alerts.ACQUIRE_SATURATED_ALERT, True), (alerts.CAPTIONS_QUOTA_ALERT, False),
                         (alerts.ACQUIRE_SATURATED_ALERT, False)]
    assert {(namespace, port) for namespace, _selector, port in cluster.scrapes} == {("exomem-cloud", 8767)}


async def test_a_spent_captions_quota_fires_once_and_stays_on(monkeypatch: pytest.MonkeyPatch) -> None:
    # transcribe-youtube-links-on-cloud D6: the same scrape as the saturation alert; the gauge stays 1 until
    # the pod is replaced, so the alert fires once and never resolves.
    delivered: list[tuple[str, bool]] = []
    monkeypatch.setattr(alerts, "deliver", lambda url, *, alert, active, observed_at: delivered.append((alert, active)))
    cluster = _BrokerGateway()
    config = ClusterConfig(object_storage_bucket="b", alert_delivery_secret=SECRET,
                           artifact_broker_metrics_namespace="exomem-cloud")
    memory = reconcile.LoopMemory()

    cluster.page = _page(0, 0, 0, quota=1)
    await reconcile._broker_alerts(cluster, config, NOW, memory)
    cluster.page = _page(0, 0, 0, quota=1)
    await reconcile._broker_alerts(cluster, config, NOW + timedelta(seconds=70), memory)

    # The saturation alert's clean first read resolves at once; the quota alert fires once and stays on.
    assert delivered == [(alerts.ACQUIRE_SATURATED_ALERT, False), (alerts.CAPTIONS_QUOTA_ALERT, True)]


async def test_with_no_broker_namespace_nothing_is_scraped_or_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    # The broker is off by default: a scrape would list pods that do not exist, and an alert would email about them.
    sent: list[str] = []
    monkeypatch.setattr(alerts, "deliver", lambda url, *, alert, active, observed_at: sent.append(alert))
    cluster = _BrokerGateway()
    cluster.page = _page(1, 1, 1)
    config = ClusterConfig(object_storage_bucket="b", alert_delivery_secret=SECRET)

    await reconcile._broker_alerts(cluster, config, NOW, reconcile.LoopMemory())

    assert cluster.scrapes == [] and sent == []
