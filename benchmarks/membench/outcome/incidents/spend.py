"""The run's spend cap: no session starts once the run's notional spend has reached it (``--budget-usd``).

Each session's notional cost comes from its actor: the Claude Code CLI prices its own turns, and the OpenAI actor's
tokens are priced at ``--openai-usd-per-mtok``. A session whose cost is unknown makes the total partial, which the run
record says, and counts as ``UNKNOWN_SESSION_USD`` against the cap. A run that left no record counts as its whole budget.
A session already running is never cut short, so the run's spend can pass the cap by at most one session.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager


#: What a session of unknown cost counts as against the cap: more than a journey session costs, so the cap holds.
UNKNOWN_SESSION_USD = 0.25


def total(costs: Sequence[float | None]) -> float | None:
    """Whole cost only. A missing turn or session makes the total unknown."""
    return None if None in costs else round(sum(costs), 6)


class SpendCap:
    """The spend of one run against its cap; ``cap_usd`` None is no cap."""

    def __init__(self, cap_usd: float | None):
        self.cap_usd = cap_usd
        self.spent_usd = 0.0
        self.unknown_sessions = 0
        self.lost_usd = 0.0

    @contextmanager
    def session(self) -> Iterator[list[float | None]]:
        """Charge the observed cost and count one unknown session if any cost was missing."""
        costs: list[float | None] = []
        completed = False
        try:
            yield costs
            completed = bool(costs)
        finally:
            self.spent_usd += round(sum(cost for cost in costs if cost is not None), 6)
            self.unknown_sessions += int(not completed or None in costs)

    def stops(self, unit: dict) -> bool:
        """Record why the next session was skipped, if the cap requires it."""
        if reason := self.refusal():
            unit["cap_stop"] = reason
            return True
        return False

    def merge(self, run: Mapping | None, budget: float) -> None:
        """Add a finished run's ``record()``; a run that left none may have spent the whole ``budget`` it was given."""
        if run is None:
            self.lost_usd += budget
            return
        self.spent_usd += run["spent_usd"]
        self.unknown_sessions += run["unknown_sessions"]

    def counted_usd(self) -> float:
        """What counts against the cap: the known spend, and the most the unknown part may have been."""
        # Compare at the recorded cost's precision so float addition cannot let an exact cap start another session.
        return round(self.spent_usd + self.unknown_sessions * UNKNOWN_SESSION_USD + self.lost_usd, 6)

    def remaining(self) -> float | None:
        """What the cap leaves for the next run; None when there is no cap."""
        return None if self.cap_usd is None else max(self.cap_usd - self.counted_usd(), 0.0)

    def refusal(self) -> str | None:
        """Why the next session must not start, or None while the counted spend is under the cap."""
        if self.cap_usd is None or self.counted_usd() < self.cap_usd:
            return None
        return f"the run's notional spend ${self.counted_usd():.2f} reached its ${self.cap_usd:g} cap"

    def record(self) -> dict:
        return {
            "cap_usd": self.cap_usd,
            "spent_usd": round(self.spent_usd, 6),
            "unknown_sessions": self.unknown_sessions,
            "partial": self.unknown_sessions > 0 or self.lost_usd > 0,
        }


def parse_usd_per_mtok(text: str) -> dict[str, float]:
    """``INPUT,CACHED,OUTPUT`` dollars per million tokens, as a model's price list states them."""
    parts = text.split(",")
    try:
        values = [float(part) for part in parts]
    except ValueError:
        values = []
    if len(values) != 3 or not all(math.isfinite(v) and v >= 0 for v in values):
        raise ValueError(
            f"{text!r}: give INPUT,CACHED,OUTPUT dollars per million tokens, e.g. 1.25,0.125,10"
        )
    return dict(zip(("input", "cached", "output"), values, strict=True))


def priced(usage: Mapping[str, int], usd_per_mtok: Mapping[str, float]) -> float:
    """The notional cost of an OpenAI run's tokens: ``input`` includes its ``cached`` part, priced lower."""
    uncached = max(usage["input"] - usage["cached"], 0)
    return round(
        (
            uncached * usd_per_mtok["input"]
            + usage["cached"] * usd_per_mtok["cached"]
            + usage["output"] * usd_per_mtok["output"]
        )
        / 1_000_000,
        6,
    )
