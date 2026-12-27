"""The backup lock extender (lock-cloud-backups-against-deletion D2) against a fake B2 that answers with the
provider's documented v4 request and response shapes. A compliance-mode extension can never be undone, so
each refusal path asserts that no update call reached the provider."""

from __future__ import annotations

import json
import logging
import threading
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from keycustodian import lock_extender
from keycustodian.lock_extender import (
    Settings,
    extend_locks,
    main,
    plan_window,
    target_timestamp,
    within_guard,
)
from keycustodian.storage.b2_locks import B2LockClient

BUCKET = "bucket-1"
SECOND_MS, HOUR_MS, DAY_MS = 1_000, 3_600_000, 86_400_000
# R = 30 days, M = 23 days, W = 6 hours: a version is due under 24 days and 6 hours, and its new lock ends
# between 25 days and 6 hours and 30 days ahead.
SETTINGS = Settings(retention_days=30, margin_days=23, window_hours=6, run_at=(3, 30), parallelism=4,
                    bucket_id=BUCKET)
THRESHOLD_MS = 24 * DAY_MS + 6 * HOUR_MS
LOWEST_MS = THRESHOLD_MS + DAY_MS
RETENTION_MS = 30 * DAY_MS
# The provider's time, exactly at the scheduled instant.
NOW = datetime(2026, 12, 2, 3, 30, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)


class Ticker:
    """The process's monotonic clock, which a test moves by hand."""

    def __init__(self) -> None:
        self.seconds = 0.0

    def __call__(self) -> float:
        return self.seconds


class FakeB2:
    """One bucket's current versions, answering the calls the extender makes. Every POST is kept in `calls`,
    so a test sees the exact updates, and none after a refusal."""

    def __init__(self, *, now: datetime = NOW, page_cap: int = 3) -> None:
        self.now = now
        self.page_cap = page_cap
        self.ticker = Ticker()
        # What one update call costs in process time, so a test can run the clock out.
        self.seconds_per_update = 0.0
        self.date_header: str | None = format_datetime(now, usegmt=True)
        self.bucket_lock: dict = {
            "isClientAuthorizedToRead": True,
            "value": {"isFileLockEnabled": True,
                      "defaultRetention": {"mode": "compliance", "period": {"duration": 30, "unit": "days"}}},
        }
        self.bucket_listed = True
        self.authorize_status = 200
        # Statuses (or exceptions) to answer for a file ID before a call succeeds, in order.
        self.failures: dict[str, list[int | Exception]] = {}
        self.list_failure_on_page: int | None = None
        self.files: list[dict] = []
        self.calls: list[tuple[str, dict]] = []
        self._lock = threading.Lock()

    def add(self, name: str, mode: str | None = None, until_ms: int | None = None, action: str = "upload") -> str:
        file_id = f"id-{len(self.files)}"
        entry: dict = {"fileId": file_id, "fileName": name, "action": action, "uploadTimestamp": 1}
        if action == "upload":
            entry["fileRetention"] = {
                "isClientAuthorizedToRead": True,
                "value": {"mode": mode, "retainUntilTimestamp": until_ms},
            }
        self.files.append(entry)
        self.files.sort(key=lambda e: e["fileName"])
        return file_id

    def updates(self) -> list[dict]:
        return [body for endpoint, body in self.calls if endpoint == "b2_update_file_retention"]

    def retention_of(self, file_id: str) -> dict:
        return next(e for e in self.files if e["fileId"] == file_id)["fileRetention"]["value"]

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._handle))

    @staticmethod
    def _error(status: int, code: str) -> httpx.Response:
        return httpx.Response(status, json={"status": status, "code": code, "message": "fake"},
                              headers={"Retry-After": "0"})

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/b2api/v4/b2_authorize_account":
            if self.authorize_status != 200:
                return self._error(self.authorize_status, "unauthorized")
            headers = {"Date": self.date_header} if self.date_header is not None else {}
            return httpx.Response(200, headers=headers, json={
                "accountId": "account-1", "authorizationToken": "token-1",
                "apiInfo": {"storageApi": {"apiUrl": "https://api.example"}},
            })
        assert request.headers["Authorization"] == "token-1"
        endpoint = request.url.path.rsplit("/", 1)[-1]
        assert request.url.path == f"/b2api/v4/{endpoint}" and request.url.host == "api.example"
        body = json.loads(request.content)
        with self._lock:
            self.calls.append((endpoint, body))
            return getattr(self, f"_{endpoint}")(body)

    def _b2_list_buckets(self, body: dict) -> httpx.Response:
        assert body == {"accountId": "account-1", "bucketId": BUCKET}
        bucket = {"bucketId": BUCKET, "bucketName": "backups", "fileLockConfiguration": self.bucket_lock}
        return httpx.Response(200, json={"buckets": [bucket] if self.bucket_listed else []})

    def _b2_list_file_names(self, body: dict) -> httpx.Response:
        assert set(body) <= {"bucketId", "maxFileCount", "startFileName", "prefix", "delimiter"}
        assert body["bucketId"] == BUCKET
        page_index = sum(1 for endpoint, _ in self.calls if endpoint == "b2_list_file_names") - 1
        if self.list_failure_on_page == page_index:
            return self._error(500, "internal_error")
        prefix = body.get("prefix", "")
        entries = {}
        for entry in self.files:
            name = entry["fileName"]
            if not name.startswith(prefix):
                continue
            child, slash, _ = name.removeprefix(prefix).partition("/")
            if body.get("delimiter") == "/" and slash:
                folder = f"{prefix}{child}/"
                entries[folder] = {"fileName": folder, "action": "folder"}
            else:
                entries[name] = entry
        names = sorted(name for name in entries if name >= body.get("startFileName", ""))
        size = min(body["maxFileCount"], self.page_cap)
        page = [entries[name] for name in names[:size]]
        following = names[size] if size < len(names) else None
        return httpx.Response(200, json={"files": page, "nextFileName": following})

    def _b2_update_file_retention(self, body: dict) -> httpx.Response:
        queued = self.failures.get(body.get("fileId", ""), [])
        if queued:
            failure = queued.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return self._error(failure, "fake_failure")
        self.ticker.seconds += self.seconds_per_update
        retention = body.get("fileRetention", {})
        if set(body) != {"fileName", "fileId", "fileRetention"} or set(retention) != {"mode", "retainUntilTimestamp"}:
            return self._error(400, "bad_request")
        entry = next((e for e in self.files if e["fileId"] == body["fileId"]), None)
        if entry is None or entry["fileName"] != body["fileName"]:
            return self._error(404, "file_not_present")
        current = entry["fileRetention"]["value"]
        if retention["mode"] != "compliance" or type(retention["retainUntilTimestamp"]) is not int:
            return self._error(400, "bad_request")
        if current["mode"] is not None and retention["retainUntilTimestamp"] < current["retainUntilTimestamp"]:
            return self._error(403, "access_denied")  # neither lock can be shortened by this key
        entry["fileRetention"]["value"] = dict(retention)
        return httpx.Response(200, json={"fileId": body["fileId"], "fileName": body["fileName"],
                                         "fileRetention": entry["fileRetention"]})


def run(fake: FakeB2, settings: Settings = SETTINGS, *, local_offset: float = 0, control=None):
    client = B2LockClient("key-id", "application-key", client=fake.client(), backoff_seconds=0.0)
    return extend_locks(
        settings, client, control=control, monotonic=fake.ticker,
        local_now=lambda: fake.now + timedelta(seconds=local_offset),
    )


def seed_every_state(fake: FakeB2) -> dict[str, str]:
    """One current version in each state the extender judges, spread over several pages."""
    return {
        "none": fake.add("cells/aaaa/none"),
        "governance": fake.add("cells/aaaa/governance", "governance", NOW_MS + 2 * DAY_MS),
        "short": fake.add("cells/bbbb/short", "compliance", NOW_MS + 10 * DAY_MS),
        "just_due": fake.add("cells/bbbb/just-due", "compliance", NOW_MS + THRESHOLD_MS - 1),
        "just_clear": fake.add("cells/cccc/just-clear", "compliance", NOW_MS + THRESHOLD_MS),
        "long": fake.add("cells/cccc/long", "compliance", NOW_MS + RETENTION_MS),
        "unfinished": fake.add("cells/dddd/unfinished", action="start"),
        "other": fake.add("cells/dddd/other", "compliance", NOW_MS + 29 * DAY_MS),
    }


def test_the_extender_extends_each_due_version_once_and_nothing_else() -> None:
    """The proof plan: a bucket with every lock state over several pages. The calls are exact: the due versions
    only, as compliance locks ending inside the allowed range."""
    fake = FakeB2()
    ids = seed_every_state(fake)

    report = run(fake)

    assert (report.complete, report.due, report.extended, report.refused) == (True, 4, 4, 0)
    due = {ids["none"], ids["governance"], ids["short"], ids["just_due"]}
    assert {body["fileId"] for body in fake.updates()} == due and len(fake.updates()) == 4
    for body in fake.updates():
        assert set(body) == {"fileName", "fileId", "fileRetention"}
        assert body["fileRetention"]["mode"] == "compliance"
        assert NOW_MS + LOWEST_MS <= body["fileRetention"]["retainUntilTimestamp"] <= NOW_MS + RETENTION_MS
    assert {n: fake.retention_of(ids[n])["mode"] for n in ids if n != "unfinished"} == dict.fromkeys(
        (n for n in ids if n != "unfinished"), "compliance")
    # The bucket's retention is read before anything is listed or changed, and no other call is made.
    endpoints = [endpoint for endpoint, _ in fake.calls]
    assert endpoints[0] == "b2_list_buckets" and endpoints.count("b2_list_buckets") == 1
    assert set(endpoints[1:]) == {"b2_list_file_names", "b2_update_file_retention"}

    # The next day's run finds every lock beyond the threshold: nothing is due and no call extends.
    fake.calls.clear()
    assert (run(fake).due, fake.updates()) == (0, [])


def test_a_governance_lock_converts_without_shortening_its_date() -> None:
    fake = FakeB2()
    existing_end = NOW_MS + RETENTION_MS + DAY_MS
    version_id = fake.add("cells/aaaa/governance", "governance", existing_end)

    report = run(fake)

    assert (report.complete, report.extended, report.refused) == (True, 1, 0)
    assert fake.retention_of(version_id) == {"mode": "compliance", "retainUntilTimestamp": existing_end}


def test_a_governance_date_beyond_the_guard_is_skipped_without_stopping_the_run() -> None:
    fake = FakeB2()
    existing_end = NOW_MS + RETENTION_MS + DAY_MS + 1
    long_lock = fake.add("cells/aaaa/governance", "governance", existing_end)
    unlocked = fake.add("cells/bbbb/unlocked")

    report = run(fake)

    assert (report.complete, report.due, report.extended, report.refused) == (False, 2, 1, 1)
    assert [body["fileId"] for body in fake.updates()] == [unlocked]
    assert fake.retention_of(long_lock) == {"mode": "governance", "retainUntilTimestamp": existing_end}


def test_a_version_with_a_lock_longer_than_the_bucket_retention_is_left_alone() -> None:
    """A lock beyond R is the key watcher's to report; the extender only ever lengthens what is short."""
    fake = FakeB2()
    fake.add("cells/aaaa/long", "compliance", NOW_MS + 45 * DAY_MS)

    assert run(fake).due == 0 and fake.updates() == []


def test_new_dates_spread_across_the_allowed_range_and_follow_the_run_instant() -> None:
    ids = [f"file-{index}" for index in range(200)]
    now = NOW
    offsets = [target_timestamp(i, now, now, SETTINGS) - NOW_MS for i in ids]

    assert all(LOWEST_MS <= offset < RETENTION_MS for offset in offsets)
    middle = (LOWEST_MS + RETENTION_MS) // 2
    assert 60 < sum(offset < middle for offset in offsets) < 140  # both halves of the range are used
    assert offsets == [target_timestamp(i, now, now, SETTINGS) - NOW_MS for i in ids]  # a version's date repeats
    next_day = [target_timestamp(i, now + timedelta(days=1), now, SETTINGS) - NOW_MS for i in ids]
    assert sum(a != b for a, b in zip(offsets, next_day, strict=True)) > 180  # the next run spreads afresh


def test_with_no_room_to_spread_the_new_date_is_the_retention_ahead() -> None:
    """M plus a day plus W is below R, but one more day is not: the only date inside the range is R."""
    narrow = Settings(30, 28, 6, (3, 30), 1, BUCKET)

    assert target_timestamp("id-1", NOW, NOW, narrow) == NOW_MS + RETENTION_MS


def test_the_guard_allows_a_date_up_to_the_retention_plus_a_day_ahead() -> None:
    limit = NOW_MS + RETENTION_MS + DAY_MS

    assert within_guard(limit, NOW, SETTINGS) is True
    assert within_guard(limit + 1, NOW, SETTINGS) is False


@pytest.mark.parametrize(
    ("retention", "margin", "window", "refused"),
    [
        (61, 23, 6, True), (0, 1, 1, True),  # the retention is 1 to 60 days
        (30, 23, 24, True), (30, 23, 0, True),  # the window is 1 to 23 hours
        (30, 29, 1, True),  # 29 days, a day and an hour is past the retention
        (30, 28, 23, False),  # 29 days and 23 hours is just inside it
        (30, 23, 6, False),
    ],
)
def test_the_extender_refuses_a_threshold_that_reaches_the_retention(retention, margin, window, refused) -> None:
    if refused:
        with pytest.raises(ValueError, match="must be"):
            Settings(retention, margin, window, (3, 30), 4, BUCKET)
    else:
        settings = Settings(retention, margin, window, (3, 30), 4, BUCKET)
        assert settings.threshold_seconds < settings.retention_seconds


@pytest.mark.parametrize(
    ("provider", "instant", "deadline", "due_before"),
    [
        # Early by two minutes: the node clock runs a little fast, and today's instant still counts.
        ((3, 28), (2, 3, 30), (2, 9, 30), (2, 3, 30)),
        ((3, 31), (2, 3, 30), (2, 9, 30), (2, 3, 31)),  # the threshold counts from the later of start and instant
        ((9, 29), (2, 3, 30), (2, 9, 30), (2, 9, 29)),  # the last minute of the window
        ((9, 31), (2, 3, 30), (2, 9, 30), (2, 9, 31)),  # the scheduled window has already closed
        ((3, 20), (1, 3, 30), (1, 9, 30), (2, 3, 20)),  # today's window is still outside the tolerance
    ],
)
def test_the_run_window_follows_the_providers_time(provider, instant, deadline, due_before) -> None:
    def at(day: int, hour: int, minute: int) -> datetime:
        return datetime(2026, 12, day, hour, minute, tzinfo=UTC)

    window = plan_window(at(2, *provider), SETTINGS)

    assert (window.instant, window.deadline) == (at(*instant), at(*deadline))
    assert window.due_before == at(*due_before) + timedelta(seconds=SETTINGS.threshold_seconds)


# --- Refusals: no update call may reach the provider ---------------------------------------------------------


def assert_refused(fake: FakeB2, report, reason: str) -> None:
    assert (report.complete, report.reason, report.extended) == (False, reason, 0)
    assert fake.updates() == []


@pytest.mark.parametrize("offset", [300.001, -300.001, 365 * 86_400])
def test_a_local_clock_that_differs_from_the_providers_refuses_the_run(offset: float) -> None:
    fake = FakeB2()
    seed_every_state(fake)

    assert_refused(fake, run(fake, local_offset=offset), "clock")


@pytest.mark.parametrize("offset", [300, -300])
def test_a_local_clock_within_five_minutes_of_the_providers_runs(offset: float) -> None:
    fake = FakeB2()
    seed_every_state(fake)

    assert run(fake, local_offset=offset).complete is True


@pytest.mark.parametrize("header", [None, "not a date", "Wed, 02 Dec 2026 03:30:00 -0000"])
def test_a_missing_or_unreadable_provider_time_refuses_the_run(header) -> None:
    fake = FakeB2()
    fake.date_header = header
    seed_every_state(fake)

    assert_refused(fake, run(fake), "clock")


def lock(value) -> dict:
    return {"isClientAuthorizedToRead": True, "value": {"isFileLockEnabled": True, "defaultRetention": value}}


@pytest.mark.parametrize(
    "bucket_lock",
    [
        lock({"mode": "compliance", "period": {"duration": 14, "unit": "days"}}),  # shorter than R
        {"isClientAuthorizedToRead": False, "value": None},  # withheld
        lock({"mode": "compliance", "period": {"duration": 30, "unit": "weeks"}}),  # unknown unit
        lock({"mode": "compliance", "period": {"duration": "30", "unit": "days"}}),  # not a number
        lock({"mode": "compliance", "period": {"duration": 0, "unit": "days"}}),
        lock(None),
        {"value": {"defaultRetention": {"mode": None, "period": None}}},  # no `isClientAuthorizedToRead`
    ],
)
def test_a_retention_longer_than_the_buckets_or_one_that_cannot_be_read_refuses_the_run(bucket_lock) -> None:
    fake = FakeB2()
    fake.bucket_lock = bucket_lock
    seed_every_state(fake)

    assert_refused(fake, run(fake), "retention")


@pytest.mark.parametrize(
    "retention",
    [
        {"mode": "compliance", "period": {"duration": 60, "unit": "days"}},
        {"mode": "compliance", "period": {"duration": 1, "unit": "years"}},
        {"mode": None, "period": None},  # B2 reports an unset default retention this way
    ],
)
def test_a_bucket_retention_that_is_longer_or_absent_does_not_stop_the_run(retention) -> None:
    fake = FakeB2()
    fake.bucket_lock = lock(retention)
    seed_every_state(fake)

    report = run(fake)

    assert (report.complete, report.extended) == (True, 4)


def test_a_bucket_missing_from_the_providers_answer_refuses_the_run() -> None:
    fake = FakeB2()
    fake.bucket_listed = False
    seed_every_state(fake)

    assert_refused(fake, run(fake), "retention")


def test_the_listing_extends_current_uploads_inside_and_outside_cell_prefixes() -> None:
    fake = FakeB2(page_cap=1)
    due = {
        fake.add("loose"),
        fake.add("extra/folder/file"),
        fake.add("cells/"),
        fake.add("cells/item"),
        fake.add("cells/aa/"),
        fake.add("cells/aa/first"),
        fake.add("cells/aa/second"),
        fake.add("cells/bb/first"),
    }
    fake.add("cells/bb/unfinished", action="start")

    report = run(fake)

    assert (report.complete, report.due, report.extended) == (True, len(due), len(due))
    assert {body["fileId"] for body in fake.updates()} == due
    requests = [body for endpoint, body in fake.calls if endpoint == "b2_list_file_names"]
    assert {(body.get("prefix"), body.get("delimiter")) for body in requests} == {
        (None, "/"), ("cells/", "/"), ("cells/aa/", None), ("cells/bb/", None), ("extra/", None),
    }


def flood(fake: FakeB2, cell: str, files: int) -> None:
    for index in range(files):
        fake.add(f"cells/{cell}/{index:04d}")


def cells_reached(fake: FakeB2) -> set[str]:
    return {body["fileName"].split("/")[1] for body in fake.updates()}


def test_a_flood_in_the_first_cell_does_not_keep_the_run_from_the_others() -> None:
    """Defect: one cell's key adds files until the run ends inside that cell, and the later cells' locks run out."""
    fake = FakeB2(page_cap=1)
    flood(fake, "aaaa", 200)
    others = {f"cell{index:02d}" for index in range(12)}
    for cell in others:
        fake.add(f"cells/{cell}/pack")
    fake.seconds_per_update = 6 * 3600 / 60  # the window holds 60 updates

    report = run(fake)

    assert (report.complete, report.reason) == (False, "deadline")
    assert others <= cells_reached(fake)


def test_two_short_runs_reach_cells_in_a_different_order() -> None:
    """Defect: floods in as many cells as the listing has places stop every run at the same cells."""
    def reached(day: int) -> set[str]:
        fake = FakeB2(now=NOW + timedelta(days=day), page_cap=1)
        for index in range(4):
            flood(fake, f"flood{index}", 100)
        for index in range(12):
            fake.add(f"cells/quiet{index:02d}/pack")
        fake.seconds_per_update = 6 * 3600 / 40
        assert run(fake).reason == "deadline"
        return {cell for cell in cells_reached(fake) if cell.startswith("quiet")}

    runs = [reached(day) for day in range(6)]

    assert len({frozenset(cells) for cells in runs}) > 1
    assert set().union(*runs) == {f"quiet{index:02d}" for index in range(12)}


def test_a_failed_list_of_cells_still_extends_the_cells_before_the_failure() -> None:
    fake = FakeB2(page_cap=2)
    for cell in ("aa", "bb", "cc", "dd"):
        fake.add(f"cells/{cell}/pack")
    fake.list_failure_on_page = 2  # the root, the first page of cells, then the second page of cells

    report = run(fake)

    assert (report.complete, report.reason) == (False, "listing")
    assert cells_reached(fake) == {"aa", "bb"}


def test_a_date_beyond_the_guard_stops_further_updates_without_undoing_earlier_ones(monkeypatch) -> None:
    fake = FakeB2(page_cap=1)
    first = fake.add("cells/aaaa/first")
    refused = fake.add("cells/aaaa/second")
    fake.add("cells/aaaa/third")

    def beyond(file_id, instant, now, settings) -> int:
        if file_id == refused:
            return int(now.timestamp() * 1000) + 31 * DAY_MS + 1  # a millisecond past the retention plus a day
        return target_timestamp(file_id, instant, now, settings)

    monkeypatch.setattr(lock_extender, "target_timestamp", beyond)

    report = run(fake)

    assert (report.complete, report.reason, report.extended) == (False, "guard", 1)
    assert [body["fileId"] for body in fake.updates()] == [first]


def test_the_run_stops_at_its_deadline_and_is_partial() -> None:
    fake = FakeB2(page_cap=100)
    for index in range(6):
        fake.add(f"cells/aaaa/file-{index}")
    fake.seconds_per_update = 2 * 3600  # each update costs two of the six hours
    one_at_a_time = Settings(30, 23, 6, (3, 30), 1, BUCKET)

    report = run(fake, one_at_a_time)

    assert (report.complete, report.reason, report.due, report.extended) == (False, "deadline", 6, 3)
    assert len(fake.updates()) == 3


def test_a_scheduled_run_outside_its_window_starts_no_updates() -> None:
    fake = FakeB2(now=NOW + timedelta(hours=6, seconds=1))
    fake.add("cells/aaaa/unlocked")

    assert_refused(fake, run(fake), "deadline")


def test_a_retry_wait_never_starts_an_update_after_the_run_deadline() -> None:
    fake = FakeB2(now=NOW + timedelta(hours=6, seconds=-1))
    version_id = fake.add("cells/aaaa/unlocked")
    fake.failures = {version_id: [503]}

    def wait(_: float) -> bool:
        fake.ticker.seconds += 2
        return False

    client = B2LockClient("key-id", "application-key", client=fake.client(), wait=wait)

    report = extend_locks(SETTINGS, client, monotonic=fake.ticker, local_now=lambda: fake.now)

    assert (report.complete, report.reason, report.extended) == (False, "deadline", 0)
    assert [body["fileId"] for body in fake.updates()] == [version_id]


def test_a_termination_signal_ends_the_run_with_no_further_update() -> None:
    control = lock_extender.RunControl()
    fake = FakeB2()
    seed_every_state(fake)
    control.terminate()

    assert_refused(fake, run(fake, control=control), "deadline")


def test_an_unreadable_listing_page_ends_the_run_and_extends_nothing_of_that_page() -> None:
    fake = FakeB2()
    flood(fake, "aaaa", 3)
    fake.files[0]["fileRetention"]["isClientAuthorizedToRead"] = False  # the lock is withheld

    assert_refused(fake, run(fake), "listing")


def test_a_page_without_a_cursor_cannot_prove_listing_coverage() -> None:
    fake = FakeB2()
    fake.add("cells/aaaa/unlocked")
    fake._b2_list_file_names = lambda _: httpx.Response(  # type: ignore[method-assign]
        200, json={"files": fake.files}
    )

    assert_refused(fake, run(fake), "listing")


def test_a_null_retention_value_cannot_authorize_an_irreversible_update() -> None:
    fake = FakeB2()
    fake.add("cells/aaaa/unlocked")
    fake.files[0]["fileRetention"]["value"] = None

    assert_refused(fake, run(fake), "listing")


def test_an_explicit_unlocked_mode_needs_no_retention_deadline() -> None:
    fake = FakeB2()
    file_id = fake.add("cells/aaaa/unlocked")
    del fake.files[0]["fileRetention"]["value"]["retainUntilTimestamp"]

    report = run(fake)

    assert (report.complete, report.extended) == (True, 1)
    assert fake.retention_of(file_id)["mode"] == "compliance"


@pytest.mark.parametrize("result", ["another version", "unchanged lock"])
def test_only_the_requested_version_and_lock_confirm_an_extension(result: str) -> None:
    fake = FakeB2()
    fake.add("cells/aaaa/unlocked")

    def unconfirmed(body: dict) -> httpx.Response:
        return httpx.Response(200, json={
            "fileId": "another-version" if result == "another version" else body["fileId"],
            "fileName": body["fileName"],
            "fileRetention": (body["fileRetention"] if result == "another version"
                              else {"mode": None, "retainUntilTimestamp": None}),
        })

    fake._b2_update_file_retention = unconfirmed  # type: ignore[method-assign]
    report = run(fake)

    assert (report.complete, report.reason, report.due, report.extended) == (False, "provider", 1, 0)
    assert len(fake.updates()) == 1


def test_the_flat_retention_response_used_by_the_provider_sdk_confirms_an_extension() -> None:
    fake = FakeB2()
    fake.add("cells/aaaa/unlocked")
    fake._b2_update_file_retention = lambda body: httpx.Response(  # type: ignore[method-assign]
        200, json=body
    )

    report = run(fake)

    assert (report.complete, report.due, report.extended) == (True, 1, 1)


def test_an_entry_with_an_unknown_action_ends_the_run() -> None:
    fake = FakeB2()
    fake.add("cells/aaaa/odd", action="copy")

    assert_refused(fake, run(fake), "listing")


def test_a_failed_listing_page_ends_the_run_after_the_pages_before_it() -> None:
    fake = FakeB2()
    flood(fake, "aaaa", 5)
    fake.list_failure_on_page = 3  # the root, the cells, the cell's first three names, then its last two

    report = run(fake)

    assert (report.complete, report.reason) == (False, "listing")
    assert {body["fileName"] for body in fake.updates()} == {f"cells/aaaa/{index:04d}" for index in range(3)}


def test_a_failed_authorization_ends_the_run_before_any_call() -> None:
    fake = FakeB2()
    fake.authorize_status = 401
    seed_every_state(fake)

    assert_refused(fake, run(fake), "provider")
    assert fake.calls == []


def test_a_provider_refusal_of_every_caller_ends_the_run_with_no_further_update() -> None:
    fake = FakeB2()
    ids = seed_every_state(fake)
    fake.failures = {ids["governance"]: [403]}  # the first name the extender reaches
    one_at_a_time = Settings(30, 23, 6, (3, 30), 1, BUCKET)

    report = run(fake, one_at_a_time)

    assert (report.complete, report.reason, report.extended) == (False, "provider", 0)
    assert [body["fileId"] for body in fake.updates()] == [ids["governance"]]


def test_a_version_the_provider_refuses_for_good_is_skipped_and_the_run_is_partial() -> None:
    fake = FakeB2()
    ids = seed_every_state(fake)
    fake.failures = {ids["short"]: [404]}

    report = run(fake)

    assert (report.complete, report.reason, report.due, report.extended, report.refused) == (
        False, "provider", 4, 3, 1)
    assert fake.retention_of(ids["short"])["mode"] == "compliance"  # left as it was
    assert fake.retention_of(ids["short"])["retainUntilTimestamp"] == NOW_MS + 10 * DAY_MS


@pytest.mark.parametrize("failure", [429, 503, 408, httpx.ReadTimeout("slow")])
def test_a_transient_failure_is_retried_with_the_same_date(failure) -> None:
    fake = FakeB2()
    only = fake.add("cells/aaaa/only")
    fake.failures = {only: [failure, failure]}

    report = run(fake)

    assert (report.complete, report.extended) == (True, 1)
    assert len(fake.updates()) == 3 and fake.updates()[0] == fake.updates()[1] == fake.updates()[2]
    assert fake.retention_of(only)["mode"] == "compliance"


def test_a_retry_that_the_provider_applied_before_it_answered_repeats_the_same_date() -> None:
    """The provider may apply an update and lose the answer. The retry must send the same deadline."""
    fake = FakeB2()
    only = fake.add("cells/aaaa/only")
    seen: list[int] = []
    original = fake._b2_update_file_retention

    def apply_then_time_out(body: dict) -> httpx.Response:
        response = original(body)
        seen.append(body["fileRetention"]["retainUntilTimestamp"])
        if len(seen) == 1:
            raise httpx.ReadTimeout("the answer was lost")
        return response

    fake._b2_update_file_retention = apply_then_time_out  # type: ignore[method-assign]

    report = run(fake)

    assert (report.complete, report.extended) == (True, 1)
    assert len(seen) == 2 and seen[0] == seen[1] == fake.retention_of(only)["retainUntilTimestamp"]


def test_a_provider_that_keeps_answering_503_ends_the_run_after_bounded_attempts() -> None:
    fake = FakeB2()
    only = fake.add("cells/aaaa/only")
    fake.failures = {only: [503] * 50}

    report = run(fake)

    assert (report.complete, report.reason, report.extended) == (False, "provider", 0)
    assert len(fake.updates()) == 5 and all(body == fake.updates()[0] for body in fake.updates())


# --- The command and its one log line ------------------------------------------------------------------------


ARGS = ["--retention-days", "30", "--margin-days", "23", "--window-hours", "6", "--manual",
        "--parallelism", "4", "--bucket-id", BUCKET]


@pytest.fixture
def credentials(monkeypatch) -> None:
    monkeypatch.setenv("LOCK_EXTENDER_B2_KEY_ID", "key-id")
    monkeypatch.setenv("LOCK_EXTENDER_B2_APPLICATION_KEY", "application-key")


def test_a_complete_run_exits_zero_and_logs_one_line_without_a_name_id_or_date(credentials, caplog) -> None:
    fake = FakeB2(now=datetime.now(UTC).replace(microsecond=0))
    fake.add("cells/secretcell/pack", "governance", int(fake.now.timestamp() * 1000) + 2 * DAY_MS)
    caplog.set_level(logging.INFO)

    code = main(ARGS, client=fake.client())

    lines = [r.getMessage() for r in caplog.records]
    assert code == 0 and len(fake.updates()) == 1
    assert len(lines) == 1 and lines[0].startswith("lock extender: result=complete due=1 extended=1 refused=0 elapsed=")
    assert lines[0].endswith("s") and lines[0].removesuffix("s").rsplit("=", 1)[1].isdigit()


def test_a_partial_run_exits_nonzero_and_names_its_reason(credentials, caplog) -> None:
    fake = FakeB2(now=datetime.now(UTC).replace(microsecond=0))
    fake.add("cells/secretcell/pack")
    fake.bucket_lock = lock({"mode": "compliance", "period": {"duration": 7, "unit": "days"}})
    caplog.set_level(logging.INFO)

    code = main(ARGS, client=fake.client())

    lines = [r.getMessage() for r in caplog.records if r.name == "keycustodian.lock_extender"]
    assert code == 1 and fake.updates() == []
    assert len(lines) == 1 and lines[0].startswith(
        "lock extender: result=partial reason=retention due=0 extended=0 refused=0 elapsed=")


def test_the_command_refuses_a_configuration_before_calling_the_provider(credentials) -> None:
    fake = FakeB2()
    arguments = [("29" if arg == "23" else arg) for arg in ARGS]  # M of 29 days: 29 days, a day and 6 hours > R

    with pytest.raises(SystemExit) as raised:
        main(arguments, client=fake.client())

    assert raised.value.code == 2 and fake.calls == []


def test_the_command_refuses_to_start_without_its_credential(monkeypatch) -> None:
    monkeypatch.delenv("LOCK_EXTENDER_B2_KEY_ID", raising=False)
    monkeypatch.delenv("LOCK_EXTENDER_B2_APPLICATION_KEY", raising=False)
    fake = FakeB2()

    with pytest.raises(SystemExit) as raised:
        main(ARGS, client=fake.client())

    assert raised.value.code == 2 and fake.calls == []
