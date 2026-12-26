"""Draw requests for the reads of a curation (``op_maintain_memory`` in the mode ``curation``).

The pages and their references come from the vault's store, which is opened read-only and closed before the first request.
The runs come from the names of their folders. This file holds no name, path or title of its own.
"""

from __future__ import annotations

import contextlib
import random
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import curation, memory_refs

#: How many different work items are drawn, where the pages allow so many.
WORK_ITEMS = 1_000
#: The draws after which a vault with few pages has no more to give.
TRIES = 20 * WORK_ITEMS


def _pages(store: Path) -> tuple[list[str], list[str]]:
    """The pages that a curation may name, and the references of those that have one."""
    with contextlib.closing(sqlite3.connect(f"{store.absolute().as_uri()}?mode=ro", uri=True)) as held:
        stored = [path for (path,) in held.execute("SELECT path FROM store_pages ORDER BY path")]
        ids = dict(held.execute("SELECT path, exomem_id FROM identities WHERE status = 'valid' ORDER BY path"))
    paths = []
    for path in stored:
        with contextlib.suppress(curation.CurationError):
            if path.endswith(".md") and curation.normalize_target_path(path) == path:
                paths.append(path)
    return paths, [memory_refs.memory_ref(ids[path]) for path in paths if path in ids]


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """``status`` and ``preview`` of each run, then work items over sets of pages. Each is drawn once, and then it ends."""
    folder = curation.CurationStore(vault).root
    runs = sorted(entry.name for entry in folder.iterdir()) if folder.is_dir() else []
    asked = [{"mode": "curation", "curation_action": action, "run_id": run} for run in runs for action in ("status", "preview")]
    chance.shuffle(asked)
    yield from asked

    paths, refs = _pages(store)
    drawn: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
    for _ in range(TRIES if paths else 0):
        if len(drawn) == WORK_ITEMS:
            return
        # A page that is named twice, by its path and by its reference, is shown once.
        count = chance.randint(1, curation.MAX_WORK_ITEM_PAGES)
        by_ref = chance.sample(refs, min(len(refs), chance.randint(0, count)))
        by_path = chance.sample(paths, min(len(paths), count - len(by_ref)))
        chosen = tuple(by_ref), tuple(by_path)
        if not (by_ref or by_path) or chosen in drawn:
            continue
        drawn.add(chosen)
        args: dict[str, Any] = {"mode": "curation", "curation_action": "work-item"}
        yield {**args, **({"refs": by_ref} if by_ref else {}), **({"paths": by_path} if by_path else {})}
