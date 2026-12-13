"""One run of the verifier, and the seed mode that prints entries without writing them."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

from .attestation import GH_TIMEOUT_SECONDS
from .discovery import DiscoveryError, discover_releases
from .record import Record, RecordError
from .registry import Registry
from .verify import Outcome, Pair, Pending, Settings, Verified, check_release
from .versions import version_key

log = logging.getLogger("releaseverifier")


@dataclass
class Summary:
    verified: int = 0
    pending: int = 0
    refused: int = 0
    failed: int = 0

    @property
    def exit_code(self) -> int:
        # A pending candidate retries on its own. A refusal or a failed read or write needs someone to look.
        return 1 if self.refused or self.failed else 0

    def line(self) -> str:
        return (
            f"verified={self.verified} pending={self.pending} refused={self.refused} failed={self.failed}"
        )


def _releases(client: httpx.Client, pair: Pair, summary: Summary) -> dict[str, str] | None:
    try:
        return discover_releases(client, pair.builder)
    except DiscoveryError as error:
        # A tag list that cannot be read at all is a named failure, not a pending candidate.
        log.error("failed: tags of %s could not be read: %s", pair.builder, error)
        summary.failed += 1
        return None


def _judge(outcome: Outcome, pair: Pair, version: str, summary: Summary) -> Verified | None:
    """Return the verified outcome, or count and log the pending or refused one."""
    if isinstance(outcome, Verified):
        return outcome
    if isinstance(outcome, Pending):
        log.info("pending %s %s: %s", pair.repository, version, outcome.reason)
        summary.pending += 1
    else:
        log.error("refused %s", outcome.reason)
        summary.refused += 1
    return None


def _candidate_deadline(deadline: float | None, candidates_left: int) -> float | None:
    """The candidate's own slice of the run as a `time.monotonic` timestamp: at most an even share of
    the remaining run, at least the gh call's own timeout."""
    if deadline is None:
        return None
    share = (deadline - time.monotonic()) / candidates_left
    return time.monotonic() + max(share, GH_TIMEOUT_SECONDS)


def run_once(
    record: Record, registry: Registry, client: httpx.Client, pairs: list[Pair], settings: Settings,
    deadline: float | None = None,
) -> Summary:
    """Append each release at or above the floor whose signed proof holds and that the record lacks.

    `deadline` is a `time.monotonic` timestamp of the run's end (the Job's own deadline): candidates
    run newest-first after the floor and each gets its own slice, so one candidate that keeps timing
    out cannot hold back the newer releases behind it.
    """
    summary = Summary()
    try:
        floor, images = record.read()
    except RecordError as error:
        log.error("failed: %s", error)
        summary.failed += 1
        return summary
    for pair in pairs:
        releases = _releases(client, pair, summary)
        if releases is None:
            continue
        recorded = {version for key, version in images.items() if key.partition("@")[0] == pair.repository}
        candidates = sorted(
            (version for version in releases
             if version_key(version) >= version_key(floor) and version not in recorded),
            key=version_key, reverse=True)
        for index, version in enumerate(candidates):
            if deadline is not None and time.monotonic() >= deadline:
                unchecked = len(candidates) - index
                log.info("pending: %s keeps %d unchecked release%s; the run's deadline is spent",
                         pair.repository, unchecked, "s" * (unchecked != 1))
                summary.pending += unchecked
                break
            verified = _judge(
                check_release(registry, pair, version, releases[version], settings,
                              deadline=_candidate_deadline(deadline, len(candidates) - index)),
                pair, version, summary)
            if verified is None:
                continue
            try:
                record.append(verified.key, verified.version)
            except RecordError as error:
                log.error("failed: %s", error)
                summary.failed += 1
            else:
                log.info("recorded %s as %s", verified.key, verified.version)
                summary.verified += 1
    log.info("run finished: %s", summary.line())
    return summary


def seed_entries(
    registry: Registry, client: httpx.Client, pairs: list[Pair], settings: Settings, version: str
) -> tuple[dict[str, str], Summary]:
    """Verify one release in every configured repository and return the record entries it earns."""
    summary = Summary()
    entries: dict[str, str] = {}
    for pair in pairs:
        releases = _releases(client, pair, summary)
        if releases is None:
            continue
        if version not in releases:
            log.info("pending: %s has no tag v%s", pair.builder, version)
            summary.pending += 1
            continue
        verified = _judge(check_release(registry, pair, version, releases[version], settings), pair, version, summary)
        if verified is not None:
            entries[verified.key] = verified.version
            summary.verified += 1
    return entries, summary
