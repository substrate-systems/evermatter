"""Draws requests for the list of what the imports propose: ``op_review_memory`` in the mode ``adoption``.

**The same state for both sides.** A call writes nothing, neither in Python nor in the engine, so no call changes the next
one, and each request can be asked of both sides in either order.

**What depends on the clock.** ``state`` of an item, and with it which items ``open``, ``snoozed`` and ``dismissed`` show and
``filtered.decided``, follow the day on which a snooze ends: the local day of the process. The frame carries the day of the
worker, so build it in Python's own process and time zone, with no midnight between the two calls. No other field of the
reply depends on a clock: ``submitted_at`` is the stored day.

**Refusals that last**, until a file or the settings change: ``page_unported`` (a list of proposals on which Python fails, or
JSON that Python alone reads), ``name_unresolved``, ``vault_layout``, ``governance``, ``file_mode``, ``held_fs``,
``not_owner``, ``connector_boundary``, ``args_unported``. One odd run refuses every request that names no run, and a request
that names another run is still served. **Refusals that pass**: ``page_unported`` when a file changed during the call,
``busy``, ``deadline``, ``identity_mismatch``, ``store_closed``, ``store_error`` and ``custody_unknown``.

**Files beside the store that a call reads**: for each run ``run.json``, ``journal.json`` and ``proposals.json`` below
``_Adoption/runs``, each page that a proposal is bound to, the review state, the custody mark in the runtime directory, the
access rules and the governance folder.
"""

from __future__ import annotations

import json
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import adoption_run, context_refs, review_state
from evermatter.kbdir import managed_root

MODE = "adoption"
#: The states in a fixed order: a set would give another order in another process.
STATES = tuple(sorted(review_state.VALID_VIEWS))
#: How many different requests are drawn. The states and the limits alone give more than that, for a vault without a run.
COUNT = 300
#: The highest limit is this power of two.
DOUBLINGS = 7


def _references(vault: Path) -> list[str]:
    """The references of the runs that the vault holds now, by the order of their folders."""
    runs = managed_root(vault) / adoption_run.RUNS_DIR
    names = sorted(folder.name for folder in runs.iterdir() if folder.is_dir()) if runs.is_dir() else []
    return [context_refs.adoption_run_ref(name) for name in names]


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """`COUNT` different arguments of `op_review_memory`."""
    del store
    references = _references(vault)
    drawn: set[str] = set()
    while len(drawn) < COUNT:
        args: dict[str, Any] = {"mode": MODE}
        if chance.random() < 0.85:
            args["state"] = chance.choice(STATES)
        if chance.random() < 0.9:
            # Low limits cut the list and high ones do not, so each doubling is as frequent as the next. Zero is no limit.
            args["limit"] = chance.randint(0, 2 ** chance.randint(0, DOUBLINGS))
        if references and chance.random() < 0.4:
            args["ref"] = chance.choice(references)
        spelled = json.dumps(args, sort_keys=True)
        if spelled not in drawn:
            drawn.add(spelled)
            yield args
