"""Draws calls of the audit whose categories are those of dates, open questions and recaps (`commands.op_audit`).

Clock: Python takes `date.today()` in the call and the engine takes `common.today` of the frame, which is the same
function's day when the frame was built. By it `unfinished_experiments` gives `elapsed_days` and `overdue_days`,
`prediction_window` gives `overdue_days` and `question_aging` gives `age_days`; `detail` repeats them, and the day
decides which findings there are and in what order. Both sides get the same value when no midnight lies between the
frame and Python's call, so compare again where one does. Chance and earlier calls change nothing. Give both sides no
time budget: Python's reply says what a spent one left out.

What a call writes: nothing, on either side.

Refusals that last on a store at rest: `page_unported`, `name_unresolved`, `vault_layout`, `governance` (a rule or a
read-only list), and `registry_skew` while a registry of the vault has a fault. Refusals that pass with the service's
own work: `derivation_behind` and `units_behind`, and at any time `busy`, `warming`, `deadline`, `store_closed`,
`identity_mismatch` (the store moved) and `custody_unknown` (a save is in custody).

Files beside the store: `.deferred-index.sqlite` for every call. In the vault a call lists the folders and the receipts
of corrected Sources.

Who asks: the public tool `inspect_memory` with the operation `maintenance.audit` (`maintain_memory` with mode
`audit`). The door has no `maintain_memory`,
so Python answers these calls. `review_memory` with mode `audit` asks the same, and the door serves it.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter.read_engine_audit_dates_state import CATEGORIES

from .drawn_audit import requests


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Arguments of `op_audit`, without end. They name no page, so neither the vault nor its store is opened."""
    del vault, store
    yield from requests(chance, CATEGORIES)
