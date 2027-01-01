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
    request_budget,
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
#: What a block of standing lines says as `unchecked` when the lookup could not finish, as right after a save.
UNCHECKED_LINES = (
    "Evermatter could not check yet whether a newer line on another page replaces one of these, "
    "so a later change may not be shown."
)


@dataclass(frozen=True, slots=True)
class Admitted:
    """`admit`'s answer for a caller that asks how far replacement was checked or for the same-page pairs."""

    items: tuple[working_set.LaneItem, ...]
    basis: lifecycle_statuses.Basis
    replacements: str
    #: Each `(path, successor ref, predecessor)` that a same-page `supersedes` relation names. Either end may be a
    #: unit the caller did not ask for, so it need not be among `items`. Predecessors keep their order on the page.
    pairs: tuple[tuple[str, str, working_set.LaneItem], ...] = ()


def _authored_edges(readable: Iterable[tuple[Any, dict[str, Any]]]) -> set[tuple[str, str]]:
    """Each `(successor, predecessor)` that the page's own text may name, as stored refs. A target's page part is not
    read, so this can hold an edge too many; `annotate` decides which pairs are real."""
    return {
        (context_refs.stored(unit.unit_ref), context_refs.stored(semantic_units._anchored_unit_ref(  # noqa: SLF001
            unit.unit_ref.rpartition("#")[0], anchor.removeprefix("^"),
        )))
        for unit, provenance in readable for target in provenance["supersedes_targets"]
        if (anchor := working_set_currency.target_anchor(str(target))[1])
    }


def admit(
    root: Path, caller: Any, paths: Iterable[str], accepts: Callable[[Any], bool],
    units: Callable[[Any], bool] | None = None,
    *, release_groups: Mapping[str, str] | None = None, keep_unproven: bool = False, with_pairs: bool = False,
    text_of: Callable[[semantic_units.SemanticUnit], str] | None = None, replacement_seconds: float | None = None,
    today: date | None = None, marked: bool = True,
) -> tuple[tuple[working_set.LaneItem, ...], lifecycle_statuses.Basis] | Admitted:
    """The units that pass unit admission, from the pages `accepts` takes and, when given, the units `units` takes.

    A hidden unit changes nothing downstream: it is not counted, hashed or ordered. An index narrows `paths`
    to marked, admitted pages, so activation never walks the corpus. A block can keep its existing prose
    admission groups while sharing one currency lookup for their units.

    By default an unproven cross-page replacement walk raises `CurrencyUnavailable`. `keep_unproven` returns the
    units unretired instead, marked `unproven`; `with_pairs` adds the same-page pairs that `annotate` resolved.
    `replacement_seconds` gives the walk longer than a recall's own short time.
    Either of the two choices returns an `Admitted`. Replacement is a fact between two units of any kind, and `units` decides
    only what is returned in `items`. A unit it leaves out therefore still takes part in currency when it replaced a
    unit that `units` takes and, for `with_pairs`, when such a unit replaced it; its pair then carries it.

    An item's text is the unit as its author wrote it (`authored_text`), so that a rule keeps the exception in its
    brackets. A context that is only the unit's date stays out: the item carries that date as `updated`. `text_of`
    replaces that text. Release is decided on the text an item carries, so what a caller adds is decided too. An
    item's `sentence` is the unit's content alone, for a caller that compares the unit's own words. The text of a unit
    that does not hold yet, or whose change has run, says so in front of these words, unless `marked` is false.
    """
    candidates: dict[str, list[working_set.LaneItem]] = {}
    guards = {}
    check_replacements = egress.unrestricted_source_access(root, purpose=caller.purpose)
    node_keys: dict[tuple[str, str], str] = {}
    source_hashes: dict[str, str] = {}
    admitted_pages = {}
    wanted: set[tuple[str, str]] = set()
    for path in sorted(paths):
        request_budget.checkpoint()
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
        request_budget.checkpoint()
        document = documents.get(path, page.document)
        relations = page.definitions.snapshots["relations"].typed if page.definitions is not None else None
        readable = [
            (unit, currency_boundary.unit_provenance(unit, registry=relations))
            for unit in document.units if unit.unit_ref and not document.has_errors_in(unit)
        ]
        asked = {unit.unit_ref for unit, _provenance in readable if units is None or units(unit)}
        wanted.update((path, reference) for reference in asked)
        # Only an edge that touches an asked unit brings in its other end, so a page's other corrections stay out. The
        # changes to such a change come too, because they decide whether it still holds.
        asked_stored = {context_refs.stored(reference) for reference in asked}
        edge_ends: set[str] = set()
        if units is not None:
            edges = _authored_edges(readable) | {
                (context_refs.stored(source), context_refs.stored(target)) for source, target in stored_edges.get(path, ())
            }
            changes = asked_stored
            while changes := {source for source, target in edges if target in changes} - edge_ends:
                edge_ends |= changes
            if with_pairs:
                edge_ends.update(target for source, target in edges if source in asked_stored)
        for unit, provenance in readable:
            if unit.unit_ref not in asked and context_refs.stored(unit.unit_ref) not in edge_ends:
                continue
            if check_replacements and unit.unit_ref in asked:
                occurrence = semantic_units.occurrence_key(unit.form, unit.span, unit.source_hash)
                node_keys[path, unit.unit_ref] = epistemic_graph.unit_node_key(path, occurrence, unit.form)
                source_hashes[path] = page.source_hash
            group = release_groups[path] if release_groups is not None else ""
            # The unit's own authored date, read as the working set's unit lane reads it.
            updated = unit.as_of or working_set_currency.own_time(unit.context)
            text = text_of(unit) if text_of is not None else authored_text(unit, dated=updated)
            candidates.setdefault(group, []).append(working_set.LaneItem(
                role="", level="unit", ref=unit.unit_ref, path=path, title=page.title,
                text=working_set.bounded_text(text), lifecycle=page.status or "",
                updated=updated, anchor=path,
                provenance=provenance,
                categories=served_categories(unit),
                sentence=working_set.bounded_text(unit.content),
            ))
    admitted = []
    for group_items in candidates.values():
        request_budget.checkpoint()
        wire = [working_set._served_unit(item) for item in group_items]  # noqa: SLF001 - the existing unit admission shape
        verdicts = egress.classify_units(root, wire, purpose=caller.purpose, whole_pages=True)
        admitted.extend(item for item, verdict in zip(group_items, verdicts, strict=True) if verdict == egress.UNIT_KEPT)
    vault.recheck_path_guards(root, (guards[path] for path in {item.path for item in admitted}))
    basis = lifecycle_statuses.Basis(root)
    annotated, pairs = working_set_currency.annotate(
        admitted, status_basis=basis, visible=caller.visible, pairs=True, today=today, marked=marked,
    )
    current = tuple(item for item in annotated if (item.path, item.ref) in wanted)
    detailed = keep_unproven or with_pairs

    def answer(items: tuple[working_set.LaneItem, ...], replacements: str) -> Any:
        if not detailed:
            return items, basis
        if not with_pairs:
            return Admitted(items, basis, replacements)
        # A stored edge comes back in no promised order, so the page's own order decides.
        place = {(item.path, item.ref): index for index, item in enumerate(annotated)}
        return Admitted(items, basis, replacements, tuple(
            (path, successor, annotated[place[path, predecessor]])
            for path, successor, predecessor in sorted(pairs, key=lambda pair: place[pair[0], pair[2]])
        ))

    if not check_replacements:
        return answer(current, REPLACEMENTS_UNCHECKED)
    if not node_keys:
        return answer(current, REPLACEMENTS_CHECKED)
    predecessors = {
        node_keys[item.path, item.ref]: (item.path, source_hashes[item.path]) for item in current
        if (ordering := basis.ordering(item.lifecycle, path=item.path)) is not None and ordering.live
    }
    replaced = unit_corrections.replaced_units(root, predecessors, seconds=replacement_seconds)
    if replaced is None:
        if keep_unproven:
            return answer(current, REPLACEMENTS_UNPROVEN)
        raise working_set_currency.CurrencyUnavailable("current replacement coverage is unavailable")
    return answer(tuple(
        replace(item, lifecycle=working_set_currency.SUPERSEDED)
        if node_keys[item.path, item.ref] in replaced else item
        for item in current
    ), REPLACEMENTS_CHECKED)


def authored_text(unit: semantic_units.SemanticUnit, *, dated: str = "") -> str:
    """A unit's sentence with the tags and the `(context)` that the parser takes off its end.

    A rule's exception often stands there: without it, `Never ship on a Friday (except a security fix)` reads as a
    rule without an exception. A rich unit's tags stand in its metadata and not in its sentence. `dated` is the date
    that the caller holds beside the text: a context that says only that date is not said again.
    """
    text = unit.content
    if not text:
        return text  # a unit without a sentence is counted as unreadable, whatever its suffixes say
    tags = unit.tags if unit.form == "compact" else ()
    context = unit.context if unit.context != dated else None
    return " ".join((text, *(f"#{tag}" for tag in tags), *((f"({context})",) if context else ())))


def served_categories(unit: semantic_units.SemanticUnit) -> tuple[str, ...]:
    """A unit's categories as a line names them, primary first: each resolved key, else the key as written."""
    return tuple(
        resolved or key for resolved, key in zip(unit.resolved_categories, unit.category_keys, strict=True)
        if resolved or key
    )


def identity(admitted: Iterable[working_set.LaneItem]) -> list[tuple]:
    """What a cached serve depends on. The source path and anchor join it: terminal egress re-decides the page
    they name, so a rename must not leave a cached entry pointing at whatever page now holds the old path."""
    return [
        (item.ref, item.text, item.lifecycle, dict(item.provenance), item.path, item.anchor, list(item.categories))
        for item in admitted
    ]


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


def line_of(item: working_set.LaneItem, review_due: str | None) -> dict[str, Any]:
    """One admitted unit as a served line."""
    line: dict[str, Any] = {"ref": item.ref, "text": item.text}
    if item.categories:
        line["categories"] = list(item.categories)
    if review_due:
        line["review_due"] = review_due
    return line


def serve(
    admitted: Iterable[working_set.LaneItem], basis: lifecycle_statuses.Basis, *,
    cost: Callable[[dict[str, Any]], int] = len, limit: int | None = None, today: date,
) -> Served:
    """Whole lines within `limit`, in the order given, or all of them. `cost` is what one line occupies where it is rendered."""
    now = current(admitted, basis, today=today)
    served = Served(expired=now.expired, boundaries=now.boundaries)
    used = 0
    for item, review_due in now.items:
        line = line_of(item, review_due)
        line_cost = cost(line) + 1
        if not item.text or (limit is not None and used + line_cost > limit):
            served.omitted += 1
            continue
        served.lines.append(line)
        served.units.append(working_set._served_unit(item))  # noqa: SLF001 - the shape admission decided
        used += line_cost
    return served
