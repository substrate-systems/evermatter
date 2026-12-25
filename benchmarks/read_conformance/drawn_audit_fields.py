"""Draws calls of the audit whose categories are those of fields, tags and vocabulary (`commands.op_audit`).

The calls name no page and no word of a vault, so they depend on the seed alone: neither the vault nor its store is read.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import audit

# In no order of the alphabet or of the audit's own stages, which the reply must not follow.
CATEGORIES = (
    "path_variants",
    "tag_inconsistency",
    audit.RELATION_GENERIC_SHARE_CATEGORY,
    "project_binding",
    "entity_type_unregistered",
    audit.OUTSIDE_NAME_ADVICE,
    "frontmatter_compliance",
    audit.OWNER_RELATION_MISSING,
    "unregistered_project_key",
    "relation_registry",
    "relation_debt",
    "relationship_role_unmapped",
)


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Arguments of `op_audit`, without end."""
    del vault, store
    while True:
        # One check of a list that Python must do sends the whole call back, so short lists are as frequent as long ones.
        args: dict[str, Any] = {"categories": chance.sample(CATEGORIES, chance.randint(1, len(CATEGORIES)))}
        if chance.random() < 0.8:
            args["detail"] = chance.choice(("actionable", "full"))
        if chance.random() < 0.8:
            args["legacy_sample_limit"] = chance.randint(0, audit.MAX_LEGACY_SAMPLE_LIMIT)
        yield args
