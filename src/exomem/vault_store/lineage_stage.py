"""Stage a lineage plan before its canonical commit (propagate-sensitivity-through-derivation, D5).

Staging runs in short transactions of its own on the store writer, never inside the commit transaction.
Inside a request it spends at most `BUDGET_SECONDS`; a longer walk continues between requests and the write
returns the retry outcome. A retry of the same plan on the same base resumes the slot it left.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from . import derivation, lineage_bindings, lineage_pending
from .lineage_plan import LineagePlan

#: The share of a request's mutation hold that staging may spend, well under the 100 ms p99 hold bar.
BUDGET_SECONDS = 0.030
#: A direct citation seals in two slices: one walks its dependents, one seals. The walk always takes them, in
#: the transaction it already holds, so a one-hop write never answers with the retry outcome on a slow host.
MIN_SLICES = 2
#: How long a slot stays this write's after its last touch; a retry comes well within it.
LEASE_SECONDS = 60.0
#: This process's store thread. A slot that another tenure left is abandoned, whatever its lease says.
TENURE = uuid.uuid4().hex


class SlotBusy(RuntimeError):
    """Another write's lineage preparation holds the single slot; retry shortly."""


@dataclass(frozen=True, slots=True)
class Staged:
    preparation: lineage_pending.Preparation
    sealed: bool
    births: dict[str, str]  # path: the identity minted for it


def fingerprint(plan: LineagePlan) -> str:
    """The plan's structure: its binding changes, roots and new pages, never the identities minted for them.

    Prose edits that leave the structure alone keep the fingerprint, so a retry resumes the slot.
    """
    def change(entry: lineage_bindings.Change) -> list:
        return [entry.binding.dependent, entry.binding.claim, entry.binding.target, entry.retire]

    shape = {
        "changes": sorted(change(entry) for entry in plan.changes),
        "rekeys": sorted(change(entry) for entry in plan.rekeys),
        "roots": sorted([root.identity, root.walk] for root in plan.roots),
        "births": sorted([path, sorted([claim, target or ""] for claim, target in bound)]
                         for path, bound in plan.births.items()),
    }
    return hashlib.sha256(json.dumps(shape, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def prepare(
    transaction, plan: LineagePlan, *, base_generation: int, commit_paths: Sequence[str],
    budget_seconds: float = BUDGET_SECONDS, clock=time.monotonic,
) -> Staged:
    """Stage `plan` on `base_generation` and walk its affected set until sealed or out of budget.

    `transaction` opens one store writer transaction per call. `commit_paths` names the pages the commit
    queues for derivation, so activation can prove the commit queued them.
    """
    deadline = clock() + budget_seconds
    prep = lineage_pending.Preparation(base_generation, fingerprint(plan))
    with transaction() as tx:
        _reserve(tx, prep, clock, deadline)
        lineage_pending.touch(tx, prep, TENURE, clock() + LEASE_SECONDS)
        state = tx.execute("SELECT state FROM lineage_intents WHERE generation = ?", (prep.generation,)).fetchone()[0]
        births = dict(lineage_pending.births(tx, prep, list(plan.births)))
        if state == "preparing":
            births = _stage(tx, prep, plan, commit_paths)
    # Several slices share one transaction: most of a slice's cost is opening it. The walk commits its
    # progress when the budget runs out, so a retry resumes there.
    with transaction() as tx:
        slices = 0
        while not (sealed := lineage_pending.advance_preparation(tx, prep)):
            slices += 1
            if slices >= MIN_SLICES and clock() >= deadline:
                break
        # The lease runs from the requester's last touch, never from the start of a walk.
        lineage_pending.touch(tx, prep, TENURE, clock() + LEASE_SECONDS)
    return Staged(prep, sealed, births)


def _reserve(tx, prep: lineage_pending.Preparation, clock, deadline: float) -> None:
    """Take or resume the slot, discarding a slot its holder abandoned; a live slot is busy."""
    try:
        lineage_pending.begin_preparation(tx, prep)
        return
    except lineage_pending.PreparationChanged:
        stale = lineage_pending.abandoned(tx, TENURE, clock())
        if stale is None or stale == prep:
            raise SlotBusy("Another write is preparing its lineage.") from None
    while not lineage_pending.discard_preparation(tx, stale):
        if clock() >= deadline:
            raise SlotBusy("An abandoned lineage preparation is still being cleared.")
    lineage_pending.begin_preparation(tx, prep)


def _stage(
    tx, prep: lineage_pending.Preparation, plan: LineagePlan, commit_paths: Sequence[str],
) -> dict[str, str]:
    births: dict[str, str] = {}
    paths = list(plan.births)
    for start in range(0, len(paths), derivation.BATCH_PAGES):
        births.update(lineage_pending.mint_births(tx, prep, paths[start:start + derivation.BATCH_PAGES]))
    born = [
        lineage_bindings.Change(lineage_bindings.Binding(births[path], claim, target))
        for path, bound in plan.births.items() for claim, target in bound
    ]
    for start in range(0, len(plan.changes) + len(born), derivation.BATCH_PAGES):
        lineage_pending.stage_bindings(tx, prep, [*plan.changes, *born][start:start + derivation.BATCH_PAGES])
    for start in range(0, len(plan.rekeys), derivation.BATCH_PAGES):
        lineage_pending.stage_rekeys(tx, prep, plan.rekeys[start:start + derivation.BATCH_PAGES])
    for walk, stage in ((True, lineage_pending.stage_members), (False, lineage_pending.stage_quiet)):
        roots = [root.identity for root in plan.roots if root.walk is walk]
        for start in range(0, len(roots), derivation.BATCH_PAGES):
            stage(tx, prep, roots[start:start + derivation.BATCH_PAGES])
    for start in range(0, len(commit_paths), derivation.BATCH_PAGES):
        lineage_pending.stage_commit_work(tx, prep, list(commit_paths[start:start + derivation.BATCH_PAGES]))
    return births


_SLOT = (
    "SELECT head.generation, intent.fingerprint, intent.state FROM lineage_head AS head "
    "JOIN lineage_intents AS intent ON intent.generation = head.generation + 1 WHERE head.singleton = 1"
)


def discard(transaction, prep: lineage_pending.Preparation, *, budget_seconds: float = BUDGET_SECONDS,
            clock=time.monotonic) -> None:
    """Free `prep`'s slot after its write was refused; the runner finishes a discard the budget cuts short.

    A slot another write has since taken is left alone, and a failure to discard never hides the refusal.
    """
    deadline = clock() + budget_seconds
    try:
        with transaction() as tx:
            while not lineage_pending.discard_preparation(tx, prep) and clock() < deadline:
                pass
    except lineage_pending.PreparationChanged:
        pass
    except Exception:  # noqa: BLE001 - the write's own refusal is what the caller must see
        import logging

        logging.getLogger(__name__).warning("could not discard a refused write's lineage slot", exc_info=True)


def tend(transaction, *, budget_seconds: float = BUDGET_SECONDS, clock=time.monotonic) -> bool:
    """The store thread's turn between requests: clear an abandoned slot, else walk an unsealed one.

    A walk its requester left unfinished keeps moving, and each slice restarts the lease, so the lease never
    runs out during a walk; once sealed, the requester has the whole lease to return and commit. Returns
    whether the slot still needs a turn.
    """
    deadline = clock() + budget_seconds
    with transaction() as tx:
        row = tx.execute(_SLOT).fetchone()
        if row is None:
            return False
        prep, state = lineage_pending.Preparation(row[0], row[1]), row[2]
        if state == "discarding" or lineage_pending.abandoned(tx, TENURE, clock()) == prep:
            while not (free := lineage_pending.discard_preparation(tx, prep)) and clock() < deadline:
                pass
            return not free
        if state == "sealed":
            return False
        while not (sealed := lineage_pending.advance_preparation(tx, prep)) and clock() < deadline:
            pass
        lineage_pending.touch(tx, prep, TENURE, clock() + LEASE_SECONDS)
        return not sealed
