"""Carry a page's review decision in the write that cuts, links or renames the page."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from .. import (
    lifecycle_statuses,
    memory_refs,
    relation_registry,
    relation_review,
    semantic_contract,
    semantic_language_registry,
    semantic_writes,
    vault,
    vocabulary_auxiliaries,
)
from . import memory
from .marks import RemovalRefused

Binding = relation_review.LifecyclePrimaryBinding


@dataclasses.dataclass(frozen=True, slots=True)
class Carried:
    writes: tuple[vault.PlannedWrite, ...] = ()
    guards: tuple[memory.Guard, ...] = ()
    validate: Callable[[], None] | None = None


def binding(rel: str, text: str) -> Binding | None:
    identity = memory_refs.identity_from_markdown(text)
    if identity is None:
        return None
    return Binding(rel, vault.content_hash(text), semantic_contract.review_content_fingerprint(identity, text))


def connected(root: Path, rel: str, text: str) -> bool:
    """Whether the page with this text says how it relates to another page of the vault."""
    registry = relation_registry.load_registry(root)
    language = semantic_language_registry.load_registry(root)
    corpus, states = semantic_writes._corpus_with_pages(  # noqa: SLF001 - the writers' own projection
        root, semantic_contract.build_corpus_context(root), {rel: text},
        registry=registry, language=language, status_basis=lifecycle_statuses.Basis(root),
    )
    disposition = semantic_contract._relation_disposition(  # noqa: SLF001 - the one judgement of it
        states[rel], corpus, review=None, operation="edit", before=None, before_corpus=corpus,
        mode="audit", carry_stale_review=False,
    )
    return disposition.kind == "qualifying_relation"


def carry(
    root: Path, before: Binding, after_text: str, *, live_text: str, guard: vault.PathGuard,
    keep: bool, former: str | None = None,
) -> Carried:
    """The writes that keep the page's decision on its next bytes, planned from its last ones.

    ``before`` is the page as the step found it, at the path that it has now, and ``former`` the
    path that it had when its records were written. ``live_text`` is what the page holds at this
    moment: the next bytes already, when an earlier run stopped between its writes.
    """
    after = binding(before.path, after_text)
    identity = memory_refs.identity_from_markdown(after_text)
    if after is None or identity is None:
        return Carried()
    admission = vocabulary_auxiliaries.lifecycle_admission(
        root, primary_path=before.path, current_source=live_text, proposed_source=after_text, primary_guard=guard,
    )
    slot = relation_review.lifecycle_prepared_path(root, identity).relative_to(root).as_posix()
    checked = {slot}
    try:
        prior, slot_guard = relation_review._load_lifecycle_prepared_bound(  # noqa: SLF001
            root, identity, admission=admission,
        )
        if prior is not None and _on(prior, after):
            return Carried()
        here = before if former is None else dataclasses.replace(before, path=former)
        if prior is not None and "pending" in {
            relation_review.lifecycle_prepared_state(prior, side) for side in (before, here)
        }:
            raise RemovalRefused(
                "REMOVAL_REVIEW_PENDING", "a marked page has an interrupted edit that its own retry finishes",
                "Retry that edit, then run the removal again.",
            )
        bound = prior is not None and prior.after_source_hash == before.source_hash and (
            prior.after_path in {before.path, former}
        )
        if prior is not None and bound and before.source_hash == after.source_hash:
            return _renamed(root, prior, before.path, slot_guard)
        decision, guards = relation_review.bound_decision_for_carry(
            root, identity, before.review_fingerprint, prior.carried_from if prior is not None and bound else None,
            admission=admission,
        )
        if prior is None and decision is None or before.source_hash == after.source_hash:
            return Carried()
        checked.update(found.target for found in guards)
        if prior is not None and prior.decision_reference is not None:
            checked.add(prior.decision_reference)
    except relation_review.RelationReviewError as error:
        raise semantic_writes.SemanticWriteError(error.code, error.reason) from error
    plan = semantic_writes._carry_lifecycle(  # noqa: SLF001 - the one planner of a carried decision
        root, operation="edit", identity=identity, before=before, after=after,
        token=semantic_writes._existing_transition_token(  # noqa: SLF001
            operation="edit", path=before.path, before_hash=before.source_hash, after_hash=after.source_hash,
        ),
        decision=None, carried_from=decision if keep else None,
        auxiliary_hash=relation_review.lifecycle_auxiliary_hash((), root), admission=admission,
    )
    census = next(found for found in plan.required_guards if isinstance(found, vault.DirectoryCensusGuard))

    def validate() -> None:
        semantic_writes._recheck_lifecycle_admission(root, admission, checked, (census,))  # noqa: SLF001

    return Carried(plan.writes, (*guards, *plan.required_guards), validate)


def _on(prior: relation_review.LifecyclePreparedTransition, after: Binding) -> bool:
    return (prior.before_path, prior.after_path, prior.after_source_hash) == (
        after.path, after.path, after.source_hash,
    )


def _renamed(
    root: Path, prior: relation_review.LifecyclePreparedTransition, rel: str, guard: vault.PathGuard | None,
) -> Carried:
    """The same record under the page's new path: its bytes, and so its decision, did not change."""
    text = relation_review.serialize_lifecycle_prepared(
        dataclasses.replace(prior, before_path=rel, after_path=rel)
    )
    path = relation_review.lifecycle_prepared_path(root, prior.page_identity)
    return Carried((vault.PlannedWrite(path, text, guard=guard),))


def receipt(
    root: Path, text: str, *, replaced: Callable[[str], str], lapsed: bool,
) -> tuple[vault.PlannedWrite, ...]:
    """The page's creation receipt with its paths passed through ``replaced``.

    A decision in it was made before the page had a connection. When a removal takes the last one, the decision has
    ``lapsed``: the receipt then reads as that of a page that needed no review, and the next edit asks for one.
    """
    identity = memory_refs.identity_from_markdown(text)
    record = None if identity is None else relation_review.load_creation_receipt(root, identity)
    if identity is None or record is None:
        return ()
    earlier = record.predecessor_path
    changed = dataclasses.replace(
        record, page_path_at_review=replaced(record.page_path_at_review),
        predecessor_path=None if earlier is None else replaced(earlier),
    )
    if lapsed and record.kind == "reviewed_none":
        # Receipts of the first form know no connected page; the first page of a memory needed no review either.
        needed_none: Literal["qualifying", "bootstrap"] = "qualifying" if record.schema_version == 2 else "bootstrap"
        changed = dataclasses.replace(changed, kind=needed_none, reason=None)
    if changed == record:
        return ()
    path = relation_review.review_artifact_path(root, identity)
    current, guard = vault.read_guarded_text(root, path)
    return (vault.PlannedWrite(
        path, relation_review._serialize_record(changed), guard=guard,  # noqa: SLF001 - the record's own form
        expected_hash=vault.content_hash(current),
    ),)
