"""One run of the verifier, and the seed mode that prints entries without writing them."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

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
        # A pending candidate retries on its own. A refusal or a failed write needs someone to look.
        return 1 if self.refused or self.failed else 0

    def line(self) -> str:
        return (
            f"verified={self.verified} pending={self.pending} refused={self.refused} failed={self.failed}"
        )


def _releases(client: httpx.Client, pair: Pair, summary: Summary) -> dict[str, str] | None:
    try:
        return discover_releases(client, pair.builder)
    except DiscoveryError as error:
        # A failed read says nothing about the releases, so the pair is pending, never refused.
        log.info("pending: tags of %s could not be read: %s", pair.builder, error)
        summary.pending += 1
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


def run_once(
    record: Record, registry: Registry, client: httpx.Client, pairs: list[Pair], settings: Settings
) -> Summary:
    """Append each release at or above the floor whose signed proof holds and that the record lacks."""
    summary = Summary()
    floor, images = record.read()
    for pair in pairs:
        releases = _releases(client, pair, summary)
        if releases is None:
            continue
        recorded = {version for key, version in images.items() if key.partition("@")[0] == pair.repository}
        for version in sorted(releases, key=version_key):
            if version_key(version) < version_key(floor) or version in recorded:
                continue
            verified = _judge(check_release(registry, pair, version, releases[version], settings), pair, version, summary)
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
