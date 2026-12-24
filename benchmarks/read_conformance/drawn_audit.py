"""What the drawers of the audit's groups share: how a call's arguments are drawn, and each group's frame.

`native/read-engine/src/audit/` answers `op_audit` for seven groups of checks. The state module of each group in
`src/evermatter/` lists the categories that the engine answers, and a parity test holds that list to the engine's stages.
"""

from __future__ import annotations

import random
from collections.abc import Collection, Iterator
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
    read_engine_audit_state,
)

DETAILS = ("actionable", "full")


def requests(chance: random.Random, categories: Collection[str]) -> Iterator[dict[str, Any]]:
    """Arguments of `op_audit` for some of these categories, without end."""
    # The order of a set is another one in each process.
    names = sorted(categories)
    while True:
        # One check that the engine refuses sends the whole call back, so short lists come more often than long ones.
        count = min(chance.randint(1, len(names)) for _ in range(3))
        args: dict[str, Any] = {"categories": chance.sample(names, count)}
        if chance.random() < 0.8:
            args["detail"] = chance.choice(DETAILS)
        if chance.random() < 0.8:
            args["legacy_sample_limit"] = chance.randint(0, audit.MAX_LEGACY_SAMPLE_LIMIT)
        yield args


# The `state.audit` of a call that names categories of one group alone. `audit_frame_state` without categories leaves out
# what the recaps and the units of the dates need, so the table names these functions and not that one.


def links_frame(root: Path) -> dict[str, Any]:
    return read_engine_audit_state.audit_frame_state(root, read_engine_audit_links_state.CATEGORIES)


def dates_frame(root: Path) -> dict[str, Any]:
    return read_engine_audit_state.audit_frame_state(root, read_engine_audit_dates_state.CATEGORIES)


def indexes_frame(root: Path) -> dict[str, Any]:
    return read_engine_audit_state.audit_frame_state(root, read_engine_audit_indexes_state.CATEGORIES)


def fields_frame(root: Path) -> dict[str, Any]:
    return read_engine_audit_state.audit_frame_state(root, read_engine_audit_fields_state.CATEGORIES)


def outcomes_frame(root: Path) -> dict[str, Any]:
    return read_engine_audit_state.audit_frame_state(root, read_engine_audit_outcomes_state.CATEGORIES)


def pages_frame(root: Path) -> dict[str, Any]:
    return read_engine_audit_state.audit_frame_state(root, read_engine_audit_pages_state.CATEGORIES)


def contradictions_frame(root: Path) -> dict[str, Any]:
    return read_engine_audit_state.audit_frame_state(root, read_engine_audit_contradictions_state.CATEGORIES)
