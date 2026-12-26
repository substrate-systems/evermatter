"""Draw requests for the audit of contradicting pages (``op_audit`` with ``corpus_contradictions`` alone).

The arguments name no page, so nothing of the vault goes into a request and neither file is opened. What makes one reply
differ from another is the vault itself, its vectors, its use logs and the worker's settings.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import audit

CATEGORY = "corpus_contradictions"


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Each request that the arguments allow, once, in an order that ``chance`` decides. Then it ends."""
    del vault, store
    limits = range(audit.MAX_LEGACY_SAMPLE_LIMIT + 1)
    requests: list[dict[str, Any]] = [{"categories": [CATEGORY]}]
    for detail in ("actionable", "full"):
        requests.append({"categories": [CATEGORY], "detail": detail})
        requests.extend({"categories": [CATEGORY], "detail": detail, "legacy_sample_limit": limit} for limit in limits)
    chance.shuffle(requests)
    yield from requests
