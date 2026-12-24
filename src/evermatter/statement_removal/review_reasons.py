"""Clean the review decisions: the reason, and the paths. Each decision stays in force.

The number of a decision covers its reason, and the page's slot holds the number of the decision's bytes, so both
are written in one batch.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

from .. import memory_refs, privacy_log, relation_review, vault
from . import memory
from .progress import Progress
from .report import Outcome
from .rewriting import CHANGED_MEANWHILE, Paths, commit, records
from .wordings import REMOVED, Wordings

PLACE = "review decisions"
#: Why the words can still stand in a decision after this ran.
KEPT = "the record names a page that keeps its name, so it stays as well"


def clean(root: Path, wordings: Wordings, progress: Progress) -> list[Outcome]:
    """Take the words out of every decision. ``progress`` is that of the removal, whose pages have their new paths."""
    with privacy_log.withholding(wordings.holds):
        paths = Paths(root, wordings, progress)
        waiting = 0
        for identity, names in relation_review.list_lifecycle_identities(root):
            try:
                writes = _of_page(root, identity, names, wordings, paths)
            except relation_review.RelationReviewError:
                continue  # A record that its owner cannot read is named at the end, if it holds the words.
            waiting += not commit(root, writes)
        for identity in _created(root):
            writes = _of_creation(root, identity, wordings, paths)
            waiting += not commit(root, writes)
    if waiting:
        return [Outcome(PLACE, "open", CHANGED_MEANWHILE)]
    return [Outcome(PLACE, "done")]


def _of_page(
    root: Path, identity: str, names: tuple[str, ...], wordings: Wordings, paths: Paths,
) -> list[vault.PlannedWrite]:
    """The changed decisions of one page with its slot."""
    writes = []
    slot, slot_guard = relation_review._load_lifecycle_prepared_bound(root, identity)  # noqa: SLF001 - the owner's
    new_slot = None if slot is None else dataclasses.replace(
        slot, before_path=paths.now(slot.before_path), after_path=paths.now(slot.after_path),
    )
    for name in names:
        if name == "prepared.json":
            continue
        fingerprint = name.removesuffix(".json")
        decision, guard = relation_review._load_lifecycle_decision_bound(root, identity, fingerprint)  # noqa: SLF001
        if decision is None or not wordings.stand_in(decision.reason):
            continue
        new = relation_review.build_lifecycle_decision(
            page_identity=identity, after_fingerprint=fingerprint, reason=REMOVED,
        )
        writes.append(vault.PlannedWrite(
            relation_review.lifecycle_decision_path(root, identity, fingerprint),
            relation_review.serialize_lifecycle_decision(new), guard=guard,
        ))
        number = relation_review._decision_bytes_hash  # noqa: SLF001 - the owner's one number of a decision
        if new_slot is not None and (new_slot.decision_reference, new_slot.decision_bytes_hash) == (
            decision.reference, number(decision),
        ):
            new_slot = dataclasses.replace(new_slot, decision_bytes_hash=number(new))
    if new_slot is not None and new_slot != slot:
        writes.append(vault.PlannedWrite(
            relation_review.lifecycle_prepared_path(root, identity),
            relation_review.serialize_lifecycle_prepared(new_slot), guard=slot_guard,
        ))
    return writes


def _created(root: Path) -> list[str]:
    """The page ids that have a receipt of their creation."""
    folder = relation_review.review_root(root).relative_to(root).as_posix()
    stems = [rel.rpartition("/")[2].removesuffix(".json") for rel in records(root, folder)]
    return [stem for stem in stems if memory_refs.normalize_id(stem) == stem]


def _of_creation(root: Path, identity: str, wordings: Wordings, paths: Paths) -> list[vault.PlannedWrite]:
    try:
        record = relation_review.load_creation_receipt(root, identity)
    except relation_review.RelationReviewError:
        return []
    rel = relation_review.review_artifact_path(root, identity).relative_to(root).as_posix()
    read = memory.read(root, rel)
    if record is None or read is None:
        return []
    earlier = record.predecessor_path
    new = dataclasses.replace(
        record, reason=REMOVED if wordings.stand_in(record.reason) else record.reason,
        page_path_at_review=paths.now(record.page_path_at_review),
        predecessor_path=None if earlier is None else paths.now(earlier),
    )
    if new == record:
        return []
    return [vault.PlannedWrite(
        root / rel, relation_review._serialize_record(new), guard=read[1],  # noqa: SLF001 - the record's own form
        expected_hash=vault.content_hash(read[0]),
    )]
