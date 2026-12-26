"""Draw requests for the audit of subjects, roles and names that recur (``op_audit`` with these categories).

The arguments name no page, so nothing of the vault goes into a request and neither file is opened. What makes one reply
differ from another is the vault itself, its registries and its collections.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import audit, read_engine_audit_recurring_state, read_engine_audit_state


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Each request that the arguments allow, once, in an order that ``chance`` decides. Then it ends."""
    del vault, store
    names = sorted(read_engine_audit_recurring_state.CATEGORIES)
    limits = [{}, *({"legacy_sample_limit": limit} for limit in range(audit.MAX_LEGACY_SAMPLE_LIMIT + 1))]
    details = [{}, {"detail": "actionable"}, {"detail": "full"}]
    requests: list[dict[str, Any]] = [
        {"categories": list(chosen), **detail, **limit}
        for size in range(1, len(names) + 1)
        for chosen in itertools.combinations(names, size)
        for detail in details
        for limit in limits
    ]
    chance.shuffle(requests)
    yield from requests


def recurring_frame(root: Path) -> dict[str, Any]:
    """The `state.audit` of a call that names categories of this group alone."""
    return read_engine_audit_state.audit_frame_state(root, read_engine_audit_recurring_state.CATEGORIES)
