"""Draw requests for the upkeep list with its duplicate facts (``op_review_memory`` in the mode ``upkeep``).

The arguments name no page and no row, so nothing of the vault goes into a request and neither file is opened. What makes
one reply differ from another is the vault itself: the worker's sidecar, the pages, the rows that cite them, and what the
owner decided.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import dreamer_families, upkeep

#: As many requests as one comparison asks for at most.
MOST = 1000


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Up to ``MOST`` different requests in an order that ``chance`` decides, each state and each limit among them.

    The family stands alone or beside others, whose items then take a part of the limit. Then it ends.
    """
    del vault, store
    family = dreamer_families.DUPLICATE_FAMILY
    others = [name for name in upkeep.FAMILY_ORDER if name != family]
    limits = [None, *range(upkeep.MAX_REVIEW_LIMIT + 3)]
    every = [(state, limit) for state in (None, *sorted(upkeep._REVIEW_STATES)) for limit in limits]  # noqa: SLF001
    requests = [((family,), state, limit) for state, limit in every]
    drawn = set(requests)
    while len(requests) < MOST:
        beside = chance.sample(others, chance.randint(1, len(others)))
        categories = [*beside, family]
        chance.shuffle(categories)
        request = (tuple(categories), *chance.choice(every))
        if request not in drawn:
            drawn.add(request)
            requests.append(request)
    chance.shuffle(requests)
    for categories, state, limit in requests:
        asked: dict[str, Any] = {"mode": "upkeep", "categories": list(categories)}
        if state is not None:
            asked["state"] = state
        if limit is not None:
            asked["limit"] = limit
        yield asked
