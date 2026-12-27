"""Draws requests for the list of what the background worker proposes: ``op_review_memory`` in the mode ``upkeep``.

**The same state for both sides.** Python writes nothing here, so both sides can be asked at once and in any order. A
comparison may still let Python answer once before, as it does for the other reviews: that changes nothing.

**What depends on the clock.** ``disposition.state`` of an item, whether the item is listed, and the counts in
``families`` follow the local day on which a snooze ends. The frame carries the worker's day, so both sides have the same
one when the frame is built in Python's own process and no midnight lies between the two calls. Where one does, ask both
again. The order rests on the stored times of the rows and not on the time of the call.

**What depends on having been asked before.** ``disposition.delivered_before`` counts the rows of ``deliveries``. The
worker's other surfaces write them and this list does not, so it stays the same while nothing else serves the vault.
Python keeps the last view of the sidecar in memory, by its generation and its instance. A pass of the worker moves the
generation. A row that a hand changed does not: call ``dreamer_store.clear_reader_memo`` then.

**What depends on the process.** ``setting`` is the setting of the process that builds the frame. ``route`` and ``dispose``
spell their calls for the surface that asks, so build the frame and call Python under the same surface. Nothing in the
reply depends on chance.

**What Python writes during the call**: nothing. It opens the sidecar read-only. SQLite can lay the sidecar's own ``-wal``
and ``-shm`` files beside it for that time.

**Refusals that last**, until the vault, the sidecar or the settings change: ``not_ported`` (a family or a kind that the
frame does not name, or a review state that Python would refuse or migrate), ``page_unported``, ``name_unresolved``,
``registry_skew``, ``vault_layout``, ``governance``, ``file_mode``, ``held_fs``, ``not_owner``, ``connector_boundary``,
``args_unported``, and ``collection_shape`` for a row that cites the page of an open duplicate. ``index_missing`` lasts
where no worker has finished a pass, and ``rows_outdated`` where the sidecar has another schema. An open duplicate is
computed anew from the rows that cite its page, so it can refuse more than the others do: the drawer names few families
as often as many.
**Refusals that pass**: ``index_missing`` while another connection locks the sidecar, ``citations`` while the index of the
links is built or the process has no published corpus, ``derivation_behind``, ``busy``, ``deadline``,
``identity_mismatch`` and ``store_closed`` when the store moved or closed, ``store_error``, ``custody_unknown``.

**Files beside the store that a call reads**: the sidecar (``dreamer_store.sidecar_path``), whose name the frame says at
``state.upkeep.sidecar.file`` and which the frame must grant among the store's files, or the engine says
``index_missing``. Also the review state (``review_state.state_path``), the index of waiting saves (``deferred_index``),
the custody mark in the runtime directory, the receipts of corrected Sources, and the governance folder.

**The public tool** is ``list_review_items`` with the queue ``upkeep``. It takes no state. A door serves it when the
switch of ``review_memory`` is on (``read_door_lookups._REVIEWS`` names the mode). The switch is off by default.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import upkeep

#: In a fixed order: a set would give another order in another process.
STATES = tuple(sorted(upkeep._REVIEW_STATES))  # noqa: SLF001


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Arguments of `op_review_memory`, without end. They depend on the seed alone: neither file is opened."""
    del vault, store
    while True:
        args: dict[str, Any] = {"mode": "upkeep"}
        if chance.random() < 0.8:
            args["categories"] = chance.sample(upkeep.FAMILY_ORDER, chance.randint(1, len(upkeep.FAMILY_ORDER)))
        if chance.random() < 0.8:
            args["state"] = chance.choice(STATES)
        if chance.random() < 0.9:
            args["limit"] = chance.randint(1, upkeep.MAX_REVIEW_LIMIT)
        yield args
