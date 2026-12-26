"""Draws calls of the review that open one item, what it rests on, or the settings of the review.

`draw` gives arguments of `commands.op_review_memory`, in its modes `item` and `dispositions`, and `draw_context` gives
those of `commands.op_review_item_context`. A reference holds the number of an item alone, and no name, path or title.
The numbers stand in the stored due entries of the vault and in the sidecar of the worker. Each file is opened read-only
and closed before the first call is given.
"""

from __future__ import annotations

import json
import random
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

from evermatter import (
    context_refs,
    dreamer_store,
    due_state,
    read_engine_review_item_state,
    review_state,
    upkeep,
)

#: How many different calls each function gives where the vault has an item.
CALLS = 1_200
#: Each limit of a context, with the most that Python takes of it.
LIMITS = {
    "max_history": 100,
    "max_body_chars": 12_000,
    "max_graph_edges": 400,
    "max_related_pages": 50,
    "max_evolution_versions": 100,
    "max_graph_nodes": 200,
}
#: The limits that the context of an item of the worker takes.
SHARED = ("max_body_chars", "max_related_pages")


def _found(vault: Path) -> list[str]:
    """The reference of each stored due entry."""
    refs: set[str] = set()
    for file in (due_state.state_path(vault), due_state.side_path(vault)):
        try:
            held = json.loads(file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        waiting: list[Any] = [held]
        while waiting:
            value = waiting.pop()
            if isinstance(value, list):
                waiting.extend(value)
            elif isinstance(value, dict):
                ref = value.get("ref")
                if isinstance(ref, str) and "fingerprint" in value:
                    refs.add(ref)
                else:
                    waiting.extend(value.values())
    return sorted(refs)


def _proposed(store: Path) -> list[str]:
    """The reference of each open item of the worker."""
    file = store.parent / dreamer_store.SIDECAR_NAME
    if not file.exists():
        return []
    with closing(sqlite3.connect(f"{file.resolve().as_uri()}?mode=ro", uri=True)) as sidecar:
        return [upkeep.upkeep_ref(row[0]) for row in sidecar.execute("SELECT id FROM candidates WHERE state = 'open' ORDER BY id")]


def _spelled(chance: random.Random, ref: str) -> str:
    """The reference as the review gives it, or in another spelling of the same."""
    if chance.random() < 0.5:
        return ref
    ref = chance.choice(context_refs.spellings(ref))
    return "".join(chance.choice((sign, sign.upper())) for sign in ref)


def _different(calls: Iterator[dict[str, Any]], most: int) -> Iterator[dict[str, Any]]:
    """The first calls that differ from each one before, until there are enough or no more come."""
    seen: set[str] = set()
    for _ in range(most * 20):
        call = next(calls)
        text = json.dumps(call, sort_keys=True)
        if text not in seen:
            seen.add(text)
            yield call
            if len(seen) == most:
                return


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Arguments of `op_review_memory`. A vault without an item gives those of the settings alone."""
    refs = _found(vault) + _proposed(store)
    windows = range(review_state.EFFECT_WINDOW_MIN_DAYS, review_state.EFFECT_WINDOW_MAX_DAYS + 1)
    settings = [{"mode": "dispositions"}, *({"mode": "dispositions", "window_days": days} for days in windows)]
    chance.shuffle(settings)
    if not refs:
        yield from settings
        return

    def calls() -> Iterator[dict[str, Any]]:
        while True:
            if settings and chance.random() < 0.2:
                yield settings.pop()
            else:
                yield {"mode": "item", "ref": _spelled(chance, chance.choice(refs))}

    # A vault with many items gives each of them more than once.
    yield from _different(calls(), max(CALLS, 2 * len(refs)))


def draw_context(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Arguments of `op_review_item_context`. A vault without an item gives none."""
    kinds = [(refs, names) for refs, names in ((_found(vault), tuple(LIMITS)), (_proposed(store), SHARED)) if refs]
    if not kinds:
        return

    def limit(name: str) -> int:
        most = LIMITS[name]
        return chance.choice((0, 1, 2, most, chance.randint(0, most), int(most ** chance.random())))

    def calls() -> Iterator[dict[str, Any]]:
        while True:
            refs, names = chance.choice(kinds)
            args: dict[str, Any] = {"ref": _spelled(chance, chance.choice(refs))}
            yield args | {name: limit(name) for name in names if chance.random() < 0.4}

    yield from _different(calls(), max(CALLS, 2 * sum(len(refs) for refs, _names in kinds)))


def item_part(vault: Path) -> dict[str, Any]:
    """The frame's ``state.review_item`` for a reference of either kind."""
    mode = read_engine_review_item_state.ITEM
    return read_engine_review_item_state.frame_state(vault, mode)[0]["review_item"]


def settings_part(vault: Path) -> dict[str, Any]:
    """The frame's ``state.dispositions``."""
    mode = read_engine_review_item_state.DISPOSITIONS
    return read_engine_review_item_state.frame_state(vault, mode)[0][mode]
