"""Draws requests for the queue of relations to accept: ``op_review_memory`` in the mode ``relation-queue``.

**Python's function** is ``relation_queue.build_queue`` over ``EpistemicGraphIndex.relation_review_batch``. The engine
reads the ``relations`` part of ``state.review``, which ``read_engine_relation_queue_state.review_frame_state`` adds.

**What depends on the clock.** A put-off item comes back on the day after its last day, by the local day of the worker. It
changes ``groups``, ``filtered.decided`` and all counts of scanned pages and shown items. The frame carries that day, so
build it in Python's own process and time zone, and ask both sides again where midnight lies between them. No reply holds a
time.

**What depends on having been asked before**: nothing. **What a call writes**: nothing, on either side.

**Refusals that last**, until the vault or the settings change: ``name_unresolved``, ``page_unported``, ``vault_layout``,
``registry_skew``, ``governance``, ``not_ported`` (a model reads relations), ``upkeep_due`` (the vault left a managed
folder), ``file_mode``, ``held_fs``, ``not_owner``, ``connector_boundary``, ``args_unported``. ``name_unresolved`` is the
common one: where a page that is looked at, or one that it leads to, has an identity, Python answers ``warming`` from a
store at each call. In a vault whose pages have identities the engine therefore answers the limit 0 alone.
**Refusals that pass**: ``busy``, ``deadline``, ``identity_mismatch``, ``store_closed``, ``store_error``, ``graph_behind``,
``derivation_behind``, ``registry_behind``, ``rows_outdated``, ``units_behind``, ``custody_unknown``.

**Files beside the store that a call reads**: the review state with the decisions, the receipts of corrected Sources, the
custody mark in the runtime directory, the access rules, the governance folder and the vault's own vocabularies in
``_Schema``. Of each page that it shows, the engine looks at the kind of the file and its number of names, and reads none.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

#: Past the most pages of a reply, which is 50, so that the bound itself is drawn too.
HIGHEST_LIMIT = 60


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Arguments of `op_review_memory`: each limit once, in an order by chance. Nothing of the vault is in them."""
    del vault, store
    limits = list(range(HIGHEST_LIMIT + 1))
    chance.shuffle(limits)
    for limit in limits:
        yield {"mode": "relation-queue", "limit": limit}
