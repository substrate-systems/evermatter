"""The alert on a served cell whose media count stays unknown (add-cloud-media-store D10).

Each case drives one cell through its backups against a real database. The backup Job's report either gives the
media count or leaves it unknown, and the alert's clock lives in the row, so a restart of cellctl keeps it.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from cellctl import alerts, reconcile
from cellctl.state import MediaStorage

from .test_media_edge import CANARY, _alerting, _fleet, _turn_off
from .test_media_usage import SNAPSHOT
from .test_reconcile import _observed_from_applied

START = datetime(2026, 1, 1, 2, tzinfo=UTC)
HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
DAY = 24 * HOUR
ALERT = alerts.media_count_alert(CANARY)
REPORT_AFTER = 2 * MINUTE  # From a backup's start to the pass that records it.


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """The states delivered of this alert, in order."""
    delivered: list[bool] = []

    def deliver(url: str, *, alert: str, active: bool, observed_at: object) -> None:
        if alert == ALERT:
            delivered.append(active)

    monkeypatch.setattr(alerts, "deliver", deliver)
    return delivered


@pytest.fixture(autouse=True)
def hourly_backups(monkeypatch: pytest.MonkeyPatch) -> None:
    """A backup starts on the first pass that is most of an hour after the last one."""
    monkeypatch.setattr(reconcile, "nightly_backup_due", lambda row, observation, now, config: (
        now >= START and (row.last_backup_at is None or now - row.last_backup_at > 50 * MINUTE)))


async def _served(cell_db, policy: dict[str, object] | None = None):
    fleet = await _fleet(cell_db, CANARY, store_policy={"allowance_bytes": 1000} if policy is None else policy)
    fleet.config = await reconcile._observe_media_usage_columns(fleet.connection, fleet.config)
    _alerting(fleet)
    for _ in range(3):
        await _settle(fleet, START - HOUR)
    return fleet


async def _settle(fleet, now: datetime) -> None:
    await fleet.run(now)
    fleet.cluster.observations[CANARY] = _observed_from_applied(fleet.cluster, CANARY)


def _counted(used: int | None, at: datetime) -> MediaStorage:
    return MediaStorage(vault_bytes=9, media_used_bytes=used, captured_at=at,
                        media_observed_at=None if used is None else at)


async def _back_up(fleet, start: datetime, used: int | None = None, *, record: bool = True) -> datetime:
    """Drive one backup whose report counts `used` media bytes (None: it could not count; `record=False`: the Job
    found no record at all), then one more pass. Returns the time the backup was recorded at."""
    cluster = fleet.cluster
    await fleet.run(start)
    cluster.observations[CANARY] = _observed_from_applied(
        cluster, CANARY, pod_exists=False, pod_uses_volume=False, pod_ready=False)
    await fleet.run(start + MINUTE)
    report = {"backup_job_media_storage": _counted(used, start + MINUTE)} if record else {}
    cluster.observations[CANARY] = _observed_from_applied(
        cluster, CANARY, backup_job_succeeded=True, backup_job_snapshot_id=SNAPSHOT,
        backup_job_used_bytes=700, backup_job_total_bytes=1000, **report)
    recorded = start + REPORT_AFTER
    await fleet.run(recorded)
    assert (await fleet.rows())[CANARY].last_backup_at == recorded
    cluster.observations[CANARY] = _observed_from_applied(cluster, CANARY)
    await _settle(fleet, recorded + MINUTE)
    return recorded


async def _custody(fleet) -> dict:
    return json.loads((await fleet.rows())[CANARY].custody_observation)


async def _since(fleet) -> str | None:
    return (await _custody(fleet)).get(reconcile.MEDIA_COUNT_RECORD)


def _restart(fleet) -> None:
    fleet.memory = reconcile.LoopMemory()


@pytest.mark.parametrize(("since", "last_backup", "overdue"), [
    (None, START, False),
    (START, None, False),
    (START, START, False),  # One report is one reading, however old it is.
    (START, START + HOUR, True),
], ids=["known", "never backed up", "one report", "a later report too"])
def test_the_bound_needs_a_day_and_a_second_unknown_report(since, last_backup, overdue) -> None:
    after = START + alerts.MEDIA_COUNT_ALERT_AFTER
    assert alerts.media_count_overdue(since, last_backup, after) is False
    assert alerts.media_count_overdue(since, last_backup, after + timedelta(seconds=1)) is overdue


def test_the_alert_name_fits_the_receivers_bound() -> None:
    assert len(ALERT) <= 64


@pytest.mark.parametrize("record", [True, False], ids=["the cell could not count", "the Job found no record"])
async def test_hourly_unknown_reports_fire_once_after_a_day_across_restarts(cell_db, sent, caplog, record) -> None:
    """Catches a clock that each report or each restart sets back: the alert would then never fire."""
    fleet = await _served(cell_db)
    try:
        first = await _back_up(fleet, START, record=record)
        for hour in range(1, 24):
            _restart(fleet)
            await _back_up(fleet, START + hour * HOUR, record=record)
        assert (sent, await _since(fleet)) == ([], first.isoformat())

        with caplog.at_level(logging.WARNING, logger="cellctl"):
            for hour in range(24, 27):
                await _back_up(fleet, START + hour * HOUR, record=record)

        assert (sent, await _since(fleet)) == ([True], first.isoformat())
        assert caplog.text.count("could not count their media") == 1
    finally:
        await fleet.close()


async def test_one_failed_nightly_count_is_silent_and_the_second_in_a_row_fires(
        cell_db, sent, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches an alert on one bad night, in the time between the day's end and the next night's report."""
    fleet = await _served(cell_db)
    try:
        await _back_up(fleet, START)
        with monkeypatch.context() as no_backup:
            no_backup.setattr(reconcile, "nightly_backup_due", lambda *args: False)
            await _settle(fleet, START + DAY + HOUR)
        assert sent == []

        await _back_up(fleet, START + DAY + 2 * HOUR)
        assert sent == [True]
    finally:
        await fleet.close()


async def test_a_known_count_resolves_the_alert_and_a_later_unknown_one_starts_a_new_clock(cell_db, sent) -> None:
    fleet = await _served(cell_db)
    try:
        await _back_up(fleet, START)
        await _back_up(fleet, START + DAY)
        await _back_up(fleet, START + DAY + HOUR)
        assert sent == [True]

        await _back_up(fleet, START + DAY + 2 * HOUR, used=5)
        assert (sent, await _since(fleet)) == ([True, False], None)

        again = await _back_up(fleet, START + DAY + 3 * HOUR)
        await _back_up(fleet, START + DAY + 4 * HOUR)
        assert (sent, await _since(fleet)) == ([True, False], again.isoformat())
    finally:
        await fleet.close()


async def test_a_known_count_under_a_day_clears_the_clock_and_sends_nothing(cell_db, sent) -> None:
    fleet = await _served(cell_db)
    try:
        await _back_up(fleet, START)
        assert await _since(fleet) is not None
        await _back_up(fleet, START + HOUR, used=0)  # A count of 0 is known.
        assert (sent, await _since(fleet)) == ([], None)
    finally:
        await fleet.close()


async def test_a_restarted_cellctl_resolves_the_alert_that_the_one_before_it_raised(cell_db, sent, monkeypatch) -> None:
    """Catches an alert left open for ever: the new process never delivered it, so only the row tells of it."""
    fleet = await _served(cell_db)
    try:
        for start in (START, START + DAY, START + DAY + HOUR):
            await _back_up(fleet, start)
        assert sent == [True]

        # The receiver is away while the new process learns the known count, so it delivers no state of its own.
        _restart(fleet)
        working = alerts.deliver

        def away(*args: object, **kwargs: object) -> None:
            raise OSError("the receiver is away")

        monkeypatch.setattr(alerts, "deliver", away)
        await _back_up(fleet, START + DAY + 2 * HOUR, used=5)
        assert (sent, await _since(fleet) is not None) == ([True], True)

        monkeypatch.setattr(alerts, "deliver", working)
        await _settle(fleet, START + DAY + 2 * HOUR + 10 * MINUTE)
        assert (sent, await _since(fleet)) == ([True, False], None)
    finally:
        await fleet.close()


@pytest.mark.parametrize("leave", ["turned off", "no allowance", "stopped", "deleted"])
async def test_a_cell_that_no_longer_has_to_count_resolves_its_alert(cell_db, sent, leave) -> None:
    fleet = await _served(cell_db)
    try:
        for start in (START, START + DAY, START + DAY + HOUR):
            await _back_up(fleet, start)
        assert sent == [True]

        if leave == "turned off":
            _turn_off(fleet)
        elif leave == "no allowance":
            fleet.config.media_edge.store_policy.pop("allowance_bytes")
        else:
            owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
            try:
                await owner.execute("UPDATE exomem_cloud_cells SET desired_state=$2, generation=generation+1 "
                                    "WHERE cell_id=$1", CANARY, leave)
            finally:
                await owner.close()
        for minute in range(10, 13):
            await fleet.run(START + DAY + HOUR + minute * MINUTE)

        assert sent == [True, False]
        if leave != "deleted":  # A deleted row keeps its last custody observation.
            assert await _since(fleet) is None
    finally:
        await fleet.close()


@pytest.mark.parametrize("case", ["not served", "no allowance"])
async def test_a_cell_that_has_no_count_to_know_is_silent(cell_db, sent, case) -> None:
    fleet = await _served(cell_db, {} if case == "no allowance" else None)
    try:
        if case == "not served":
            _turn_off(fleet)
        for start in (START, START + DAY, START + 2 * DAY):
            await _back_up(fleet, start)
            assert await _since(fleet) is None
        assert sent == []
    finally:
        await fleet.close()


async def test_the_record_leaves_the_rest_of_the_custody_observation_as_it_was(cell_db, sent) -> None:
    fleet = await _served(cell_db)
    try:
        before = await _custody(fleet)
        await _back_up(fleet, START)
        after = await _custody(fleet)

        assert after.pop(reconcile.MEDIA_COUNT_RECORD) is not None
        assert after.keys() == before.keys()
    finally:
        await fleet.close()


@pytest.mark.parametrize("value", ["soon", 7, None, "2026-01-01T02:00:00"])
async def test_a_record_that_cannot_be_read_is_replaced_by_the_next_unknown_report(cell_db, sent, value) -> None:
    fleet = await _served(cell_db)
    try:
        await fleet.connection.execute(
            "UPDATE exomem_cloud_cells SET custody_observation = custody_observation || $2::jsonb WHERE cell_id=$1",
            CANARY, json.dumps({reconcile.MEDIA_COUNT_RECORD: value}))
        recorded = await _back_up(fleet, START)
        assert (await _since(fleet), sent) == (recorded.isoformat(), [])
    finally:
        await fleet.close()


async def test_a_refused_write_of_the_record_is_logged_and_the_pass_goes_on(cell_db, sent, caplog) -> None:
    fleet = await _served(cell_db)
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute("ALTER TABLE exomem_cloud_cells ADD CONSTRAINT refuses_the_record "
                            f"CHECK (NOT custody_observation ? '{reconcile.MEDIA_COUNT_RECORD}')")
        with caplog.at_level(logging.WARNING, logger="cellctl"):
            await _back_up(fleet, START)

        assert caplog.text.count("the start of its unknown media count was not written") == 1
        assert "cellctl reconcile failed" not in caplog.text
        assert await _since(fleet) is None  # And the backup is recorded, as _back_up checks.

        await owner.execute("ALTER TABLE exomem_cloud_cells DROP CONSTRAINT refuses_the_record")
        recorded = await _back_up(fleet, START + HOUR)
        assert await _since(fleet) == recorded.isoformat()
    finally:
        await owner.close()
        await fleet.close()


async def test_a_schema_without_the_usage_columns_still_starts_the_clock(cell_db, sent) -> None:
    """The record needs no column of its own, so an older Substrate schema does not silence the alert."""
    fleet = await _served(cell_db)
    try:
        fleet.config = dataclasses.replace(fleet.config, media_usage_columns=False)
        recorded = await _back_up(fleet, START)
        assert await _since(fleet) == recorded.isoformat()
    finally:
        await fleet.close()
