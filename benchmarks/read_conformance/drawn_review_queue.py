"""Draws requests for the reviews that rank findings: ``op_review_memory`` in the modes ``unprocessed-sources``, ``stale``,
``activation``, ``relation-debt`` and ``contradiction``.

**The same state for both sides.** Python writes while it answers: it stamps each item that it shows for the first time,
and offers once to quiet a family. The engine writes nothing and refuses such a read with ``upkeep_due``. So for each
request Python answers once, and that reply is thrown away. Then both sides are asked, and those two replies are compared.
This holds for each request anew, because a higher limit or another state shows items that no request showed before.

**What depends on the clock.** ``age_days``, ``age_bucket``, the severity, the order and the days in ``detail`` count from
the day in UTC, for ``unprocessed-sources`` and ``stale``. So does ``activation`` in the ``meta`` of a stale item, and the
order of the pairs of ``contradiction``. ``state``, ``state_detail``, ``state_summary`` and the totals follow the day on
which a snooze ends: the local day for ``activation``, the day in UTC for each other mode. The frame carries the day of the
worker, so both sides have the same one when the frame is built in Python's own process and time zone, and no midnight lies
between the two calls. Where one does, ask both again.

**What depends on having been asked before.** ``first_surfaced_at`` is the time at which Python first showed the item. The
call that is thrown away writes it, and both sides then read it from the file. ``quiet_offers`` is in the one reply that
makes the offer, which is the reply that is thrown away. ``updated_at`` in ``state_detail`` is the stored time of a
decision. ``as_of``, ``refreshing`` and ``page_changed`` appear only where a background worker of the process holds a pass
over the vault. The frame then says that the engine must not serve, so compare in a process without that worker.
``coverage`` appears only for ``activation``, and for another mode when Python's own time for a request ended, so call
Python without such a bound. Nothing in the reply depends on chance.

**What Python writes during the call.** First the review state (``review_state.state_path``): a row in ``surfaced`` for
each item that is shown for the first time, the ``family`` of such a row when it names another one, and
``quiet_offered_at`` in the family's row in ``dispositions``. An offer can also drop old rows
(``review_state._compact_if_due``). With each write of that file come its lock files in ``mutation-locks`` and the row of
``vocabulary_review_meta`` in the index of waiting saves (``deferred_index``), which names the file's new version. The
first such write also makes the other ``vocabulary_review_*`` tables there. Python also makes an empty
``session-emission.sqlite`` in the runtime directory where there is none, because it looks for the custody mark in it.
When all of that is there, the call changes no row and no text. A busy lock makes Python skip the stamps without a word,
and the engine then still says ``upkeep_due``: let nothing else write to the vault.

**Refusals that last**, until the vault or the settings change: ``page_unported``, ``name_unresolved``, ``vault_layout``,
``registry_skew``, ``replaced``, ``governance``, ``file_mode``, ``held_fs``, ``vector_lane``, ``not_owner``,
``connector_boundary``, ``args_unported``. One odd page refuses every request of its mode, because each request reads all
pages. ``upkeep_due`` lasts too where a worker holds a pass, where the vault left a managed folder, or where a weight of
the use logs gives no number.
**Refusals that pass**: ``upkeep_due`` until Python has answered, ``warming`` while the engine loads the vectors of a
``contradiction``, ``busy``, ``deadline``, ``identity_mismatch`` and ``store_closed`` when the store moved or closed,
``store_error``, and those of rows that are still being derived: ``derivation_behind``, ``registry_behind``,
``rows_outdated``, ``units_behind``, ``custody_unknown``.

**Files beside the store that a call reads**: the review state, the index of waiting saves (``deferred_index``), the
custody mark in the runtime directory, the receipts of corrected Sources, the access rules, the governance folder, the
vault's own vocabularies in ``_Schema``, and the tree of the managed folder, where a file in a hidden folder is a page too.
For ``stale`` Python also reads the use logs ``queries.jsonl``, ``reads.jsonl`` and ``writes.jsonl``. The engine gets what
they say in the frame. Of the derived files that ``state.search`` names, ``contradiction`` reads the one of the
vectors, and no other mode reads any.

**The public tool** is ``list_review_items``, whose queues ``public_tools.REVIEW_QUEUES`` maps to these modes. It takes no
state, and only ``activation`` uses the ``categories`` that each takes. The door knows these modes and
passes them with ``args_unported`` (``read_door_lookups._RANKED``): it cannot see whether the worker holds a pass.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

from evermatter import (
    activation,
    read_engine_audit_state,
    read_engine_queue_state,
    read_engine_review_state,
    review_state,
)

MODES = ("unprocessed-sources", "stale", "activation", *read_engine_queue_state.AUDITED)
#: The states that each mode can show, in a fixed order: a set would give another order in another process.
STATES = tuple(sorted(review_state.VALID_VIEWS))
#: The highest limit is a power of two, and never below this one, so that a small store has enough requests too.
LEAST_DOUBLINGS = 7


def _doublings(store: Path) -> int:
    """How often one is doubled until it is no lower than the number of pages. A page is one item at most, so the highest
    limit shows every item. It says no number of the store, because it is a power of two."""
    with closing(sqlite3.connect(f"{store.absolute().as_uri()}?mode=ro", uri=True, timeout=5)) as link:
        (pages,) = link.execute("SELECT count(*) FROM store_pages").fetchone()
    return max(LEAST_DOUBLINGS, pages.bit_length())


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Arguments of `op_review_memory`, without end. The store tells only how high a limit can be."""
    del vault
    doublings = _doublings(store)
    while True:
        args: dict[str, Any] = {"mode": chance.choice(MODES)}
        if args["mode"] == "activation" and chance.random() < 0.8:
            named = activation.ACTIVATION_CATEGORIES
            args["categories"] = chance.sample(named, chance.randint(1, len(named)))
        if chance.random() < 0.8:
            args["state"] = chance.choice(STATES)
        if chance.random() < 0.9:
            # Low limits cut the list and high ones do not, so each doubling is as frequent as the next.
            args["limit"] = chance.randint(1, 2 ** chance.randint(0, doublings))
        yield args


def review_state_part(vault: Path) -> dict[str, Any]:
    """The frame's ``state.review``, which depends on no vault."""
    del vault
    return read_engine_review_state.review_frame_state()


def queue_state_part(vault: Path) -> dict[str, Any]:
    """The frame's ``state.queue`` for each mode that is drawn. The engine reads the part of the mode that it is asked."""
    return {name: part for mode in MODES for name, part in read_engine_queue_state.queue_frame_state(vault, mode).items()}


def audit_state_part(vault: Path) -> dict[str, Any]:
    """The frame's ``state.audit`` for the modes that review what the audit finds."""
    named = {category for categories in read_engine_queue_state.AUDITED.values() for category in categories}
    return read_engine_audit_state.audit_frame_state(vault, named, read_engine_queue_state.queue_day())
