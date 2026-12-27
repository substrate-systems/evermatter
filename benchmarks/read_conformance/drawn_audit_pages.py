"""Draw requests for the audit of a page's size, place, facets and name (``op_audit`` with these categories).

The arguments name no page, so nothing of the vault goes into a request and neither file is opened. What makes one reply
differ from another is the vault itself, the ledger of the asked pages, the remembered refusals and the clock.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import audit, read_engine_audit_pages_state


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Each request that the arguments allow, once, in an order that ``chance`` decides. Then it ends."""
    del vault, store
    names = sorted(read_engine_audit_pages_state.CATEGORIES)
    limits = range(audit.MAX_LEGACY_SAMPLE_LIMIT + 1)
    requests: list[dict[str, Any]] = []
    for size in range(1, len(names) + 1):
        for chosen in itertools.combinations(names, size):
            categories = list(chosen)
            requests.append({"categories": categories})
            for detail in ("actionable", "full"):
                requests.append({"categories": categories, "detail": detail})
                requests.extend(
                    {"categories": categories, "detail": detail, "legacy_sample_limit": limit}
                    for limit in limits
                )
    chance.shuffle(requests)
    yield from requests
