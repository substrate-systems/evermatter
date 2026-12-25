"""Draws calls of the whole audit, and of checks of different groups in one call (`commands.op_audit`).

The calls name no page and no word of a vault, so they depend on the seed alone: neither the vault nor its store is read.
"""

from __future__ import annotations

import json
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import (
    audit,
    read_engine_audit_contradictions_state,
    read_engine_audit_dates_state,
    read_engine_audit_fields_state,
    read_engine_audit_indexes_state,
    read_engine_audit_links_state,
    read_engine_audit_outcomes_state,
    read_engine_audit_pages_state,
    read_engine_audit_recurring_state,
    read_engine_audit_state,
)

#: The checks of a whole audit by their group. The order of a set is another one in each process.
GROUPS = tuple(sorted(group & set(audit.ALL_CATEGORIES)) for group in (
    read_engine_audit_contradictions_state.CATEGORIES,
    read_engine_audit_dates_state.CATEGORIES,
    read_engine_audit_fields_state.CATEGORIES,
    read_engine_audit_indexes_state.CATEGORIES,
    read_engine_audit_links_state.CATEGORIES,
    read_engine_audit_outcomes_state.CATEGORIES,
    read_engine_audit_pages_state.CATEGORIES,
    read_engine_audit_recurring_state.CATEGORIES,
    read_engine_audit_state.REVIEWED,
))
DETAILS = ("actionable", "full")
#: How many calls name some of the checks. Those for all of them come once in each form.
NAMED = 1200


def _shown(chance: random.Random) -> dict[str, Any]:
    """How the report shows what it found."""
    args: dict[str, Any] = {}
    if chance.random() < 0.8:
        args["detail"] = chance.choice(DETAILS)
    if chance.random() < 0.8:
        args["legacy_sample_limit"] = chance.randint(0, audit.MAX_LEGACY_SAMPLE_LIMIT)
    return args


def _named(chance: random.Random) -> list[str]:
    """Some checks of two groups or more, in no order."""
    names = [name for group in chance.sample(GROUPS, chance.randint(2, len(GROUPS)))
             for name in chance.sample(group, min(chance.randint(1, len(group)) for _ in range(2)))]
    chance.shuffle(names)
    return names


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Arguments of `op_audit`, each different from the others. They end."""
    del vault, store
    limits = (None, *range(audit.MAX_LEGACY_SAMPLE_LIMIT + 1))
    whole: list[dict[str, Any]] = [
        {**asked, **({} if detail is None else {"detail": detail}), **({} if limit is None else {"legacy_sample_limit": limit})}
        for asked in ({}, {"categories": []}, {"categories": chance.sample(audit.ALL_CATEGORIES, len(audit.ALL_CATEGORIES))})
        for detail in (None, *DETAILS) for limit in limits]
    chance.shuffle(whole)
    # A comparison takes the first calls, so both kinds come from the start.
    turns = [True] * len(whole) + [False] * NAMED
    chance.shuffle(turns)
    seen = set()
    for turn in turns:
        args = whole.pop() if turn else None
        while args is None:
            args = {"categories": _named(chance), **_shown(chance)}
            # The order of the names asks for nothing else.
            form = json.dumps({**args, "categories": sorted(args["categories"])}, sort_keys=True)
            if form in seen:
                args = None
            else:
                seen.add(form)
        yield args
