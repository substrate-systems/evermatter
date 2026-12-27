"""The backup lock extender (lock-cloud-backups-against-deletion D2, task 2.3).

A daily job that keeps the lock of every current version in the locked backup bucket in the future, so a
version that is hidden at any time stays for at least the margin. It runs as `python3 -m
keycustodian.lock_extender` from the key custodian's image, in its own namespace, with a key that can list
the bucket, read retentions and extend a lock, and nothing else. This module imports nothing from cellctl.

A compliance-mode extension can never be undone. Before any update, the provider's clock and the local
clock must agree and the chart's retention must fit the bucket's retention. No date may lie more than
the retention plus a day ahead. The key watcher alerts on the locks that fall short.

It logs one line at the end of a run, with counts and a reason from a closed set, and never a file name,
file ID, cell ID or date. It exits 0 only when the run is complete.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import signal
import sys
import threading
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .storage.b2_locks import (
    B2LockClient,
    CurrentVersion,
    Malformed,
    ProviderError,
    Refused,
    Stopped,
)
from .storage.b2_prefix_listing import MAX_PREFIX_PAGES

logger = logging.getLogger(__name__)

DAY_SECONDS = 86_400
HOUR_SECONDS = 3_600
# D2: the local clock may differ from the provider's by this much. It is also how far a node clock that runs
# a little fast may look ahead for today's instant.
CLOCK_TOLERANCE_SECONDS = 300
# B2 lists at most 10,000 names a page; a smaller page keeps the due versions held at once few.
PAGE_SIZE = 1_000

# The reasons a run ends partial: a closed set that this job and its runbook share (D2 "Report"). `internal` is
# a defect in the job itself, which the other six do not name.
CLOCK, RETENTION, GUARD, DEADLINE, LISTING, PROVIDER, INTERNAL = (
    "clock", "retention", "guard", "deadline", "listing", "provider", "internal",
)
KEY_ID_ENV = "LOCK_EXTENDER_B2_KEY_ID"
APPLICATION_KEY_ENV = "LOCK_EXTENDER_B2_APPLICATION_KEY"


@dataclass(frozen=True)
class Settings:
    """R, M and W of design D2, in whole days and hours, and the daily time of the run."""

    retention_days: int
    margin_days: int
    window_hours: int
    run_at: tuple[int, int] | None
    parallelism: int
    bucket_id: str

    def __post_init__(self) -> None:
        if not 1 <= self.retention_days <= 60:
            raise ValueError("the retention must be 1 to 60 days")
        if self.margin_days < 1:
            raise ValueError("the margin must be one day or more")
        if not 1 <= self.window_hours < 24:
            raise ValueError("the run window must be 1 to 23 hours")
        if self.run_at is not None and not (0 <= self.run_at[0] < 24 and 0 <= self.run_at[1] < 60):
            raise ValueError("the run time must be a time of day")
        if not 1 <= self.parallelism <= 64:
            raise ValueError("the parallelism must be 1 to 64")
        if not self.bucket_id:
            raise ValueError("the bucket ID is missing")
        # The threshold must stay below the retention, or every version would be due after every run.
        if self.threshold_seconds >= self.retention_seconds:
            raise ValueError("the margin, a day and the run window must be less than the retention")

    @property
    def window_seconds(self) -> int:
        return self.window_hours * HOUR_SECONDS

    @property
    def retention_seconds(self) -> int:
        return self.retention_days * DAY_SECONDS

    @property
    def threshold_seconds(self) -> int:
        """M plus a day plus W: a lock ending sooner is due."""
        return self.margin_days * DAY_SECONDS + DAY_SECONDS + self.window_seconds


@dataclass(frozen=True)
class Window:
    """When the run counts from and when it must stop."""

    instant: datetime
    deadline: datetime
    due_before: datetime


def scheduled_instant(provider_now: datetime, run_at: tuple[int, int]) -> datetime:
    """The latest `run_at` at or before the provider's time plus the clock tolerance, so a node clock that
    runs a little fast still finds today's instant."""
    horizon = provider_now + timedelta(seconds=CLOCK_TOLERANCE_SECONDS)
    today = horizon.astimezone(UTC).replace(hour=run_at[0], minute=run_at[1], second=0, microsecond=0)
    return today if today <= horizon else today - timedelta(days=1)


def plan_window(provider_now: datetime, settings: Settings) -> Window:
    instant = provider_now if settings.run_at is None else scheduled_instant(provider_now, settings.run_at)
    window = timedelta(seconds=settings.window_seconds)
    # The threshold counts from the later of the start and the instant, so a run that starts a few minutes
    # early never judges a version against an earlier time than its window assumes.
    return Window(
        instant=instant,
        deadline=instant + window,
        due_before=max(provider_now, instant) + timedelta(seconds=settings.threshold_seconds),
    )


def is_due(version: CurrentVersion, due_before_ms: int) -> bool:
    """No lock, a governance lock (a key with bypassGovernance could lift it), or a compliance lock that ends
    before the threshold."""
    if version.mode == "compliance":
        return version.until_ms is None or version.until_ms < due_before_ms
    return True


def target_timestamp(file_id: str, instant: datetime, now: datetime, settings: Settings) -> int:
    """The end of the new lock, in milliseconds: a date between now plus the threshold plus a day and now plus
    the retention, chosen by a hash of the file ID and the run's instant. The spread keeps the first run's
    cohort from falling due together again. The hash is fixed (not Python's per-process one), and it takes the
    run's instant, so each run spreads its versions afresh."""
    lowest = settings.threshold_seconds + DAY_SECONDS
    spread = settings.retention_seconds - lowest
    if spread > 0:
        digest = hashlib.sha256(f"{file_id}\n{int(instant.timestamp())}".encode()).digest()
        ahead = lowest + int.from_bytes(digest[:8], "big") % spread
    else:
        # The threshold plus a day reaches the retention: there is no room to spread, so the latest allowed date.
        ahead = settings.retention_seconds
    return (int(now.timestamp()) + ahead) * 1000


def listing_order(prefix: str, instant: datetime) -> bytes:
    """A new order of the cells for each run. A flood in several cells can take every listing slot and cut the
    run short. With a fixed order the same cells would then wait in every run."""
    return hashlib.sha256(f"{int(instant.timestamp())}\n{prefix}".encode()).digest()


def within_guard(target_ms: int, now: datetime, settings: Settings) -> bool:
    """D2: no date more than the retention plus a day ahead of the provider's time, whatever the arithmetic
    above produced."""
    return target_ms <= int(now.timestamp() * 1000) + (settings.retention_seconds + DAY_SECONDS) * 1000


@dataclass(frozen=True)
class Report:
    reason: str | None
    due: int
    extended: int
    refused: int
    elapsed_seconds: int
    # For the reason `internal` only: the error's class and innermost frame, never its message.
    detail: str | None = None

    @property
    def complete(self) -> bool:
        return self.reason is None

    def line(self) -> str:
        result = "complete" if self.complete else f"partial reason={self.reason}"
        detail = f" detail={self.detail}" if self.detail else ""
        return (f"lock extender: result={result} due={self.due} extended={self.extended} "
                f"refused={self.refused} elapsed={self.elapsed_seconds}s{detail}")


class RunControl:
    """Why the run stops, and the signal that stops it. The first reason wins."""

    def __init__(self) -> None:
        self.stop = threading.Event()
        self.terminated = threading.Event()
        self.detail: str | None = None
        self._reason: str | None = None
        self._lock = threading.Lock()

    def fail(self, reason: str, error: Exception | None = None) -> None:
        with self._lock:
            if self._reason is None:
                self._reason = reason
                if error is not None:
                    frames = traceback.extract_tb(error.__traceback__)
                    where = f" at {Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else ""
                    self.detail = f"{type(error).__name__}{where}"
        self.stop.set()

    @property
    def reason(self) -> str | None:
        # A SIGTERM is the Job's own deadline (activeDeadlineSeconds) or a node drain: either way the run's time is up.
        return self._reason or (DEADLINE if self.terminated.is_set() else None)

    def terminate(self) -> None:
        self.terminated.set()
        self.stop.set()


class _Run:
    """One run's state: the settings, the client, the clock and the counts."""

    def __init__(
        self, settings: Settings, client: B2LockClient, control: RunControl, local_now: Callable[[], datetime],
        monotonic: Callable[[], float],
    ) -> None:
        self.settings, self.client, self.control = settings, client, control
        self.local_now, self.monotonic = local_now, monotonic
        self.started = monotonic()
        self.due = self.extended = self.refused = 0
        self._anchor: datetime | None = None
        self._anchored_at = 0.0

    def provider_now(self) -> datetime:
        """The provider's time: its clock at authorization, advanced by this process's monotonic clock, so a
        step of the local wall clock never moves a lock date."""
        assert self._anchor is not None
        return self._anchor + timedelta(seconds=self.monotonic() - self._anchored_at)

    def report(self) -> Report:
        elapsed = int(self.monotonic() - self.started)
        return Report(self.control.reason, self.due, self.extended, self.refused, elapsed, self.control.detail)

    def _check_provider(self) -> bool:
        """The clock and retention checks before any update. Returns whether the run may go on."""
        try:
            anchor = self.client.authorize()
            if anchor is None or abs((self.local_now() - anchor).total_seconds()) > CLOCK_TOLERANCE_SECONDS:
                self.control.fail(CLOCK)
                return False
            self._anchor, self._anchored_at = anchor, self.monotonic()
            bucket_days = self.client.default_retention_days(self.settings.bucket_id)
        except Malformed:
            self.control.fail(RETENTION)
            return False
        except ProviderError:
            self.control.fail(PROVIDER)
            return False
        except Stopped:
            return False
        # A bucket with a longer retention, or none, proceeds: the key watcher alerts on that drift, and refusing
        # would let whoever changed the bucket stop every extension.
        if bucket_days is not None and self.settings.retention_days > bucket_days:
            self.control.fail(RETENTION)
            return False
        return True

    def _extend(self, version: CurrentVersion, window: Window, stopped: Callable[[], bool]) -> str | None:
        """One version's step, in a worker thread. Returns "extended", "refused" or None when no call was made
        or its outcome ended the run."""
        try:
            if stopped():
                return None
            now = self.provider_now()
            target = target_timestamp(version.file_id, window.instant, now, self.settings)
            if not within_guard(target, now, self.settings):
                self.control.fail(GUARD)
                return None
            if version.mode == "governance" and version.until_ms is not None:
                # The extender cannot shorten a governance lock. Leave an out-of-range date in governance mode.
                target = max(target, version.until_ms)
                if not within_guard(target, now, self.settings):
                    return "refused"
            self.client.extend(version.name, version.file_id, target, stopped=stopped)
        except Refused:
            return "refused"
        except Stopped:
            return None
        except ProviderError:
            self.control.fail(PROVIDER)
            return None
        except Exception as error:  # noqa: BLE001 - a defect stops the run before its other tasks make a call
            self.control.fail(INTERNAL, error)
            return None
        return "extended"

    def _extend_pages(self) -> None:
        window = plan_window(self.provider_now(), self.settings)
        due_before_ms = int(window.due_before.timestamp() * 1000)

        def stopped() -> bool:
            if self.control.stop.is_set():
                return True
            if self.provider_now() >= window.deadline:
                self.control.fail(DEADLINE)
                return True
            return False

        with ThreadPoolExecutor(max_workers=self.settings.parallelism) as pool:
            pages = self.client.current_pages(
                self.settings.bucket_id, PAGE_SIZE, stopped=stopped,
                pool=pool, slots=min(MAX_PREFIX_PAGES, self.settings.parallelism),
                order=lambda prefix: listing_order(prefix, window.instant),
            )
            try:
                while not stopped():
                    try:
                        page = next(pages, None)
                    except (ProviderError, Malformed):
                        self.control.fail(LISTING)
                        return
                    except Stopped:
                        return
                    if page is None:
                        return
                    if stopped():
                        return
                    due = [version for version in page if is_due(version, due_before_ms)]
                    self.due += len(due)
                    outcomes = list(pool.map(lambda version: self._extend(version, window, stopped), due))
                    self.extended += outcomes.count("extended")
                    self.refused += outcomes.count("refused")
            except Exception as error:  # noqa: BLE001 - stop the pool's pending tasks before it waits for them
                self.control.fail(INTERNAL, error)
            finally:
                pages.close()

    def execute(self) -> Report:
        try:
            if self._check_provider():
                self._extend_pages()
        except Exception as error:  # noqa: BLE001 - the run must end with its one value-free line
            self.control.fail(INTERNAL, error)
        # A skipped or refused version leaves the run partial.
        if self.refused:
            self.control.fail(PROVIDER)
        return self.report()


def extend_locks(
    settings: Settings,
    client: B2LockClient,
    *,
    control: RunControl | None = None,
    local_now: Callable[[], datetime] = lambda: datetime.now(UTC),
    monotonic: Callable[[], float] = time.monotonic,
) -> Report:
    """One run. It never raises: a failure is the report's reason."""
    return _Run(settings, client, control or RunControl(), local_now, monotonic).execute()


def _time_of_day(text: str) -> tuple[int, int]:
    try:
        moment = datetime.strptime(text, "%H:%M")
    except ValueError:
        raise argparse.ArgumentTypeError("expected HH:MM") from None
    if len(text) != 5:
        raise argparse.ArgumentTypeError("expected HH:MM")
    return moment.hour, moment.minute


def main(argv: list[str] | None = None, *, client: httpx.Client | None = None) -> int:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="python3 -m keycustodian.lock_extender", description=__doc__.split("\n\n")[0])
    parser.add_argument("--retention-days", type=int, required=True, help="R: the bucket's default retention")
    parser.add_argument("--margin-days", type=int, required=True, help="M: the margin every lock keeps")
    parser.add_argument("--window-hours", type=int, required=True, help="W: the run window after the scheduled time")
    parser.add_argument("--run-at", type=_time_of_day, help="the scheduled time of day, UTC, HH:MM")
    parser.add_argument("--manual", action="store_true", help="use the provider's current time instead of --run-at")
    parser.add_argument("--parallelism", type=int, required=True, help="updates in flight at once")
    parser.add_argument("--bucket-id", required=True, help="the locked backup bucket")
    args = parser.parse_args(argv)
    if args.run_at is None and not args.manual:
        parser.error("set --run-at for a scheduled run or --manual for an extra run")
    try:
        settings = Settings(args.retention_days, args.margin_days, args.window_hours, None if args.manual else args.run_at,
                            args.parallelism, args.bucket_id)
    except ValueError as error:
        parser.error(str(error))
    key_id, application_key = os.environ.get(KEY_ID_ENV), os.environ.get(APPLICATION_KEY_ENV)
    if not key_id or not application_key:
        parser.error("the credential is missing")
    control = RunControl()
    termination_requested = False

    def request_termination(*_: object) -> None:
        # A handler can interrupt code while it holds a lock. Let the main loop set the stop event.
        nonlocal termination_requested
        termination_requested = True

    previous = signal.signal(signal.SIGTERM, request_termination)
    try:
        with ThreadPoolExecutor(max_workers=1) as runner:
            run = runner.submit(
                extend_locks, settings, B2LockClient(key_id, application_key, client=client, wait=control.stop.wait),
                control=control,
            )
            while True:
                if termination_requested:
                    control.terminate()
                    report = run.result()
                    break
                try:
                    report = run.result(timeout=0.25)
                    break
                except TimeoutError:
                    continue
    finally:
        signal.signal(signal.SIGTERM, previous)
    logger.info(report.line())
    return 0 if report.complete else 1


if __name__ == "__main__":
    sys.exit(main())
