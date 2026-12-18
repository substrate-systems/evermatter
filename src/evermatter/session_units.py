"""Admitted units of live compiled pages, as session context lines.

The stance block, the domain profiles and the recorded positions all serve a bounded set of lines from a few
index-narrowed pages. They differ in which pages and units they take and in their bounds; they share the rule
that a unit is admitted before anything is counted, cached or served, and that currency and the budget come
after admission.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

from . import (
    context_refs,
    currency_boundary,
    epistemic_graph,
    lifecycle_statuses,
    relation_registry,
    semantic_contract,
    semantic_index,
    semantic_units,
    unit_corrections,
    unit_edges,
    vault,
    working_set,
    working_set_currency,
)
from .governance import egress
from .vault_store import read


@dataclass(slots=True)
class Served:
    """The lines one set of admitted units yields within a bound, and what the bound and currency left out."""

    lines: list[dict[str, Any]] = field(default_factory=list)
    #: The unit shape each line was admitted as; terminal egress decides it again.
    units: list[dict[str, Any]] = field(default_factory=list)
    omitted: int = 0
    expired: int = 0
    #: The days on which a unit's currency changes without a write.
    boundaries: list[date] = field(default_factory=list)


@dataclass(slots=True)
class Current:
    """The admitted units that are current today, each with the review date it is due by, if any."""

    items: list[tuple[working_set.LaneItem, str | None]] = field(default_factory=list)
    expired: int = 0
    #: The days on which a unit's currency changes without a write.
    boundaries: list[date] = field(default_factory=list)


#: The states of `Admitted.replacements`: the walk retired this caller's cross-page replaced units, the caller's
#: access does not allow the walk, or the walk could not prove its coverage.
REPLACEMENTS_CHECKED = "checked"
REPLACEMENTS_UNCHECKED = "unchecked"
REPLACEMENTS_UNPROVEN = "unproven"


@dataclass(frozen=True, slots=True)
class Admitted:
    """`admit`'s answer for a caller that asks how far replacement was checked or for the same-page pairs."""

    items: tuple[working_set.LaneItem, ...]
    basis: lifecycle_statuses.Basis
    replacements: str
    #: Each `(path, successor ref, predecessor)` that a same-page `supersedes` relation names. Either end may be a
    #: unit the caller did not ask for, so it need not be among `items`.
    pairs: tuple[tuple[str, str, working_set.LaneItem], ...] = ()


def _replaced_anchors(document: Any, targets: Iterable[str]) -> set[str]:
    """The stored refs of the page's units that authored targets may name. A target's page part is not read here, so
    this can hold a unit too many; `annotate` decides which pairs are real."""
    anchors = {working_set_currency.target_anchor(str(target))[1] for target in targets}
    found = (document.resolve_fragment(anchor).unit for anchor in anchors if anchor)
    return {context_refs.stored(unit.unit_ref) for unit in found if unit is not None and unit.unit_ref}


def admit(
    root: Path, caller: Any, paths: Iterable[str], accepts: Callable[[Any], bool],
    units: Callable[[Any], bool] | None = None,
    *, release_groups: Mapping[str, str] | None = None, keep_unproven: bool = False, with_pairs: bool = False,
) -> tuple[tuple[working_set.LaneItem, ...], lifecycle_statuses.Basis] | Admitted:
    """The units that pass unit admission, from the pages `accepts` takes and, when given, the units `units` takes.

    A hidden unit changes nothing downstream: it is not counted, hashed or ordered. An index narrows `paths`
    to marked, admitted pages, so activation never walks the corpus. A block can keep its existing prose
    admission groups while sharing one currency lookup for their units.

    By default an unproven cross-page replacement walk raises `CurrencyUnavailable`. `keep_unproven` returns the
    units unretired instead, marked `unproven`; `with_pairs` adds the same-page pairs that `annotate` resolved.
    Either choice returns an `Admitted`. Replacement is a fact between two units of any kind, and `units` decides
    only what is returned in `items`. A unit it leaves out therefore still takes part in currency as a successor,
    which retires the unit it replaced, and, for `with_pairs`, as a predecessor, which its pair carries.
    """
    candidates: dict[str, list[working_set.LaneItem]] = {}
    guards = {}
    check_replacements = egress.unrestricted_source_access(root, purpose=caller.purpose)
    node_keys: dict[tuple[str, str], str] = {}
    source_hashes: dict[str, str] = {}
    admitted_pages = {}
    wanted: set[tuple[str, str]] = set()
    for path in sorted(paths):
        source, guard = vault.read_guarded_text(root, root / path)
        guards[path] = guard
        page = semantic_contract.build_page_state(root, path, source)
        if not page.eligible_compiled or not accepts(page):
            continue
        # Page supersession is an existing authored lifecycle signal, including legacy pages.
        if page.frontmatter.get("superseded_by"):
            continue
        if page.document.units:
            admitted_pages[path] = page
    stored = read.serves_many(root, admitted_pages)
    documents = semantic_index.bind_stored_unit_refs(root, {
        path: (page.source_hash, semantic_index.core_safe_document(page.document, page.candidates)
               if page.definitions_unavailable else page.document)
        for path, page in admitted_pages.items() if stored[path]
    })
    # A store-mode successor may hold its `supersedes` relation only as a stored edge; one keyed query reads them.
    stored_edges = unit_edges.current_supersessions(
        root, admitted_pages, relation_registry.load_registry(root),
    ) if units is not None and admitted_pages else {}
    for path, page in admitted_pages.items():
        document = documents.get(path, page.document)
        relations = page.definitions.snapshots["relations"].typed if page.definitions is not None else None
        readable = [
            (unit, currency_boundary.unit_provenance(unit, registry=relations))
            for unit in document.units if unit.unit_ref and not document.has_errors_in(unit)
        ]
        # The unwanted units that take part in currency. The page's other units cost nothing.
        edge_ends = {context_refs.stored(source) for source, _target in stored_edges.get(path, ())}
        edge_ends.update(context_refs.stored(unit.unit_ref) for unit, found in readable if found["supersedes_targets"])
        if with_pairs and units is not None:
            edge_ends.update(context_refs.stored(target) for _source, target in stored_edges.get(path, ()))
            edge_ends |= _replaced_anchors(
                document, (target for _unit, found in readable for target in found["supersedes_targets"]),
            )
        for unit, provenance in readable:
            if units is None or units(unit):
                wanted.add((path, unit.unit_ref))
            elif context_refs.stored(unit.unit_ref) not in edge_ends:
                continue
            if check_replacements and (path, unit.unit_ref) in wanted:
                occurrence = semantic_units.occurrence_key(unit.form, unit.span, unit.source_hash)
                node_keys[path, unit.unit_ref] = epistemic_graph.unit_node_key(path, occurrence, unit.form)
                source_hashes[path] = page.source_hash
            group = release_groups[path] if release_groups is not None else ""
            candidates.setdefault(group, []).append(working_set.LaneItem(
                role="", level="unit", ref=unit.unit_ref, path=path, title=page.title,
                text=working_set.bounded_text(unit.content), lifecycle=page.status or "",
                # The unit's own authored date, read as the working set's unit lane reads it.
                updated=unit.as_of or working_set_currency.own_time(unit.context), anchor=path,
                provenance=provenance,
            ))
    admitted = []
    for group_items in candidates.values():
        wire = [working_set._served_unit(item) for item in group_items]  # noqa: SLF001 - the existing unit admission shape
        verdicts = egress.classify_units(root, wire, purpose=caller.purpose)
        admitted.extend(item for item, verdict in zip(group_items, verdicts, strict=True) if verdict == egress.UNIT_KEPT)
    vault.recheck_path_guards(root, (guards[path] for path in {item.path for item in admitted}))
    basis = lifecycle_statuses.Basis(root)
    annotated, pairs = working_set_currency.annotate(admitted, status_basis=basis, visible=caller.visible, pairs=True)
    current = tuple(item for item in annotated if (item.path, item.ref) in wanted)
    detailed = keep_unproven or with_pairs

    def answer(items: tuple[working_set.LaneItem, ...], replacements: str) -> Any:
        if not detailed:
            return items, basis
        if not with_pairs:
            return Admitted(items, basis, replacements)
        by_ref = {(item.path, item.ref): item for item in annotated}
        return Admitted(items, basis, replacements, tuple(
            (path, successor, by_ref[path, predecessor]) for path, successor, predecessor in pairs
        ))

    if not check_replacements:
        return answer(current, REPLACEMENTS_UNCHECKED)
    if not node_keys:
        return answer(current, REPLACEMENTS_CHECKED)
    predecessors = {
        node_keys[item.path, item.ref]: (item.path, source_hashes[item.path]) for item in current
        if (ordering := basis.ordering(item.lifecycle, path=item.path)) is not None and ordering.live
    }
    replaced = unit_corrections.replaced_units(root, predecessors)
    if replaced is None:
        if keep_unproven:
            return answer(current, REPLACEMENTS_UNPROVEN)
        raise working_set_currency.CurrencyUnavailable("current replacement coverage is unavailable")
    return answer(tuple(
        replace(item, lifecycle=working_set_currency.SUPERSEDED)
        if node_keys[item.path, item.ref] in replaced else item
        for item in current
    ), REPLACEMENTS_CHECKED)


def identity(admitted: Iterable[working_set.LaneItem]) -> list[tuple]:
    """What a cached serve depends on. The source path and anchor join it: terminal egress re-decides the page
    they name, so a rename must not leave a cached entry pointing at whatever page now holds the old path."""
    return [(item.ref, item.text, item.lifecycle, dict(item.provenance), item.path, item.anchor) for item in admitted]


def current(admitted: Iterable[working_set.LaneItem], basis: lifecycle_statuses.Basis, *, today: date) -> Current:
    """The units whose page lifecycle is not historical and that no expiry or unit supersession has retired, in order."""
    now = Current()
    for item in admitted:
        ordering = basis.ordering(item.lifecycle, path=item.path)
        if ordering is None or ordering.historical:
            continue
        now.boundaries += currency_boundary.boundaries(item.provenance, today=today)
        history, review_due = working_set_currency.state(item, today=today, status_basis=basis)
        if history:
            now.expired += 1
            continue
        now.items.append((item, review_due))
    return now


def serve(
    admitted: Iterable[working_set.LaneItem], basis: lifecycle_statuses.Basis, *,
    cost: Callable[[dict[str, Any]], int], limit: int, today: date,
) -> Served:
    """Whole lines within `limit`, in the order given. `cost` is what one line occupies where it is rendered."""
    now = current(admitted, basis, today=today)
    served = Served(expired=now.expired, boundaries=now.boundaries)
    used = 0
    for item, review_due in now.items:
        line = {"ref": item.ref, "text": item.text}
        if review_due:
            line["review_due"] = review_due
        line_cost = cost(line) + 1
        if not item.text or used + line_cost > limit:
            served.omitted += 1
            continue
        served.lines.append(line)
        served.units.append(working_set._served_unit(item))  # noqa: SLF001 - the shape admission decided
        used += line_cost
    return served
