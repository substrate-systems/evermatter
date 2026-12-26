"""Draws calls of the audit whose categories are those of links, citations and lineage (`commands.op_audit`).

Clock, chance and earlier calls: no field of the reply depends on them. The repairs in `proposed_fix` are worded for
the surface that asks, and the frame carries that wording, so build the frame and call Python under one active surface.
Give both sides no time budget: Python's reply says what a spent one left out.

What a call writes: nothing, on either side.

Refusals that last on a store at rest: `page_unported`, `name_unresolved`, `vault_layout`, `governance` (a rule or a
read-only list), `replaced`, `registry_skew`, `version_mismatch`, and `not_ported` (originals kept beside the vault, no
one field that marks the owner's page, more sources than the engine follows). `index_missing` lasts until the service
has built the context catalogue. Refusals that pass with the service's own work: `derivation_behind`,
`registry_behind`, `graph_behind`, `entries_behind` and `rows_outdated`, and at any time `busy`, `warming`, `deadline`,
`store_closed`, `identity_mismatch` (the store moved) and `custody_unknown` (a save is in custody).

Files beside the store: `.deferred-index.sqlite` for every call, and `.context-catalogue.sqlite` for `owner_identity`.
In the vault a call lists the folders and the receipts of corrected Sources, and looks for the files that cards name.

Who asks: the public tool `inspect_memory` with the operation `maintenance.audit` (`maintain_memory` with mode
`audit`). The door has no `maintain_memory`,
so Python answers these calls. `review_memory` with mode `audit` asks the same, and the door serves it.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter.read_engine_audit_links_state import CATEGORIES

from .drawn_audit import requests


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Arguments of `op_audit`, without end. They name no page, so neither the vault nor its store is opened."""
    del vault, store
    yield from requests(chance, CATEGORIES)
