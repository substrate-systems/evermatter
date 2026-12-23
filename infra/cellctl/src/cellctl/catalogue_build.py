"""The bounded catalogue build profile and observations before an upgrade attempt."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .manifests import ResourceSettings

# warm-cell-catalogue D4: how long a new build may wait for a node before its own cell's attempt goes on without it.
# The scheduler places a build that fits within seconds, but the pass that creates it always counts it first.
PLACEMENT_GRACE = timedelta(minutes=5)
# The recorded outcomes of a build that has not been seen to end: closed controller protocol, as in BuildJob.outcome.
UNFINISHED_OUTCOMES = ("requested", "pending", "running")


@dataclass(frozen=True)
class BuildConfig:
    resources: ResourceSettings
    timeout_seconds: int


@dataclass(frozen=True)
class BuildJob:
    name: str
    image: str
    node: str | None
    created_at: datetime | None
    running: bool = False
    succeeded: bool = False
    failed: bool = False
    bound: bool = False

    @property
    def waiting(self) -> bool:
        return not (self.bound or self.running or self.succeeded or self.failed)

    def defers_attempt(self, now: datetime) -> bool:
        """A running build is activity of its cell; an unplaced one is only while it is new."""
        return self.running or (
            self.waiting and self.created_at is not None and now - self.created_at < PLACEMENT_GRACE)

    @property
    def outcome(self) -> str:
        if self.succeeded:
            return "succeeded"
        if self.failed:
            return "failed"
        return "running" if self.running else "pending"
