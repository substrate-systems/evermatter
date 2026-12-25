"""Draws calls of the audit whose categories are those of indexes, stored originals and receipts (`commands.op_audit`).

Clock: `original_fixity` compares the time of the last pass and of the last walk with now, and each side reads its own
clock. When a pass is older than three intervals or a walk older than two, Python's `meta.coverage` says `unknown` and
the engine refuses with `index_behind`, so no served reply holds a value of the clock. On a copy at rest that is so a
few hours after the copy was made, for every call that names this check.
Chance: a call with both duplicate checks names them in `meta.coverage` in the order in which this process walks a set.
The frame carries that order (`duplicates.order`), so build the frame in the process that calls Python.
Earlier calls: `relevance_pairs_pending` counts what the usage logs hold, and a search or a save through the service
adds to them. An audit does not, so ask nothing else between the two sides. Give both sides no time budget: Python's
reply says what a spent one left out.

What a call writes: the engine nothing. Python's duplicate checks first bring the pages in `.lexical.sqlite` up to date
and make that file where it is missing; a second call changes nothing more. The reply is the same before and after.

Refusals that last on a store at rest: `page_unported`, `name_unresolved`, `vault_layout`, `governance`, `replaced`,
`not_ported` (a group of copies that a fold could join, an index over the whole vault), `store_error` (a damaged file),
and `index_behind` as above. `index_missing` lasts until the service has made the file that a check reads, and where
the check of originals is switched off. Refusals that pass with the service's own work: `derivation_behind`,
`rows_outdated`, `entries_behind`, `skills_behind` and `entry_missing`, and at any time `busy`, `warming`, `deadline`,
`store_closed`, `identity_mismatch` (the store moved) and `custody_unknown` (a save is in custody).

Files beside the store: `.deferred-index.sqlite` for every call, `original-fixity/fixity.sqlite` for `original_fixity`,
`.governance.sqlite` for `governance_receipts`, `.embeddings.sqlite` for `embedding_drift`, `.context-catalogue.sqlite`
for `skill_findings`, and the four of `semantic_recall_isolation`: `.embeddings.sqlite`, `.claims.sqlite`,
`.deferred-index.sqlite` and `.clip.sqlite`. Python also reads `.lexical.sqlite` for the duplicate checks. The usage
logs `queries.jsonl` and `writes.jsonl` stand in the log folder, and in the vault a call reads the index page, the
receipts, the records of installed packs and the originals of pages that share their bytes.

Who asks: the public tool `inspect_memory` with the operation `maintenance.audit` (`maintain_memory` with mode
`audit`). The door has no `maintain_memory`,
so Python answers these calls. `review_memory` with mode `audit` asks the same, and the door serves it.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter.read_engine_audit_indexes_state import CATEGORIES

from .drawn_audit import requests


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Arguments of `op_audit`, without end. They name no page, so neither the vault nor its store is opened."""
    del vault, store
    yield from requests(chance, CATEGORIES)
