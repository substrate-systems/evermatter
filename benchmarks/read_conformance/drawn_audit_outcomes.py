"""Draws calls of the audit of outcomes and observations that no record reflects (`commands.op_audit`).

The calls name no page and no word of a vault, so they depend on the seed alone: neither the vault nor its store is read.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import audit

# In no order of the alphabet or of the audit's own stages, which the reply must not follow.
CATEGORIES = ("unreflected_observations", "unreflected_outcomes", "recurring_outcomes")


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Each different call of `op_audit` once, in an order of the seed's."""
    del vault, store
    lists = [order for size in range(1, len(CATEGORIES) + 1) for order in itertools.permutations(CATEGORIES, size)]
    details: tuple[dict[str, Any], ...] = ({}, {"detail": "actionable"}, {"detail": "full"})
    limits: tuple[dict[str, Any], ...] = ({}, *({"legacy_sample_limit": most} for most in range(audit.MAX_LEGACY_SAMPLE_LIMIT + 1)))
    calls = list(itertools.product(lists, details, limits))
    chance.shuffle(calls)
    for categories, detail, limit in calls:
        yield {"categories": list(categories), **detail, **limit}
