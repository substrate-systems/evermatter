"""Draws requests for a note to prepare: arguments of ``commands.op_propose_compilation``, which ``op_review_memory`` calls
for its mode ``compilation``.

A request names one to five Sources of the store, each by its path, as a link spells it, by its title or by its identity,
with and without a title for the note. The store's file is opened read-only and closed before the first request is given.

**What depends on the clock or on an earlier call**: no field. Two calls on a vault at rest give the same text.

**What Python writes during the call**: nothing.

**Refusals that last**, until the vault or the settings change: ``name_unresolved`` where a title names two pages or none,
``page_unported``, ``not_ported``, ``args_unported``, ``governance``, ``registry_skew``, ``vault_layout``. **Refusals that
pass**: ``busy``, ``deadline``, ``warming``, ``identity_mismatch``, ``store_closed``, ``store_error``, and those of rows
that are still being derived: ``derivation_behind``, ``registry_behind``, ``rows_outdated``.

**Files beside the store that a call reads**: those that ``state.search`` names (the text index, the vectors and the
pictures), the index of waiting saves, the access rules and the governance folder.

**The public tool** is ``inspect_memory`` with ``sources.compile``, which is the command ``compile_source``. The mode
``compilation`` of ``review_memory`` itself has no public tool. Its switch is ``EVERMATTER_READ_DOOR_REVIEW_MEMORY``.
"""

from __future__ import annotations

import json
import random
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

from evermatter import memory_refs

#: How many different requests come from a store that has enough Sources for them.
CALLS = 1_500
#: The most Sources of one request.
MOST = 5
_SOURCES = """
    SELECT path, frontmatter_json FROM store_pages
    WHERE path LIKE '%.md' AND '/' || path LIKE '%/Sources/%' ORDER BY path"""


def _spellings(path: str, header: str | None) -> list[str]:
    """How a caller can name this Source."""
    front = json.loads(header or "{}")
    front = front if isinstance(front, dict) else {}
    named = [path, path.removesuffix(".md"), f"[[{path.removesuffix('.md')}]]"]
    title = front.get("title")
    named.append(title if isinstance(title, str) and title.strip() else PurePosixPath(path).stem)
    identity = memory_refs.read_identity(front).id
    return named if identity is None else [*named, memory_refs.memory_ref(identity)]


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Requests that all differ. A store without a Source gives none, and one with a few ends when no new one comes."""
    with closing(sqlite3.connect(f"{store.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as held:
        sources = [_spellings(path, header) for path, header in held.execute(_SOURCES)]
    seen: set[str] = set()
    for _ in range(CALLS * 20 if sources else 0):
        chosen = chance.sample(sources, min(len(sources), chance.randint(1, MOST)))
        args: dict[str, Any] = {"sources": [chance.choice(named) for named in chosen]}
        if chance.random() < 0.4:
            words = PurePosixPath(chance.choice(chosen)[1]).name.split()
            args["suggested_title"] = " ".join(words[:chance.randint(1, 4)])
        text = json.dumps(args, sort_keys=True)
        if text not in seen:
            seen.add(text)
            yield args
            if len(seen) == CALLS:
                return
