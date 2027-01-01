"""Temporal currency for served units, from AUTHORED signals only.

A unit is served with its OWN time: the date its author wrote in the unit's
context slot (the compact `(context)` or the rich `context:` row), never a date
its prose happens to mention and never one the context marks as a deadline. A
unit is history only when an authored supersession says so: its page is
superseded or archived (the lifecycle already carries that), or a unit on the
SAME page carries a `supersedes` relation naming it. No untyped date, category or shared word determines expiry.

Same page only, deliberately: a relation authored on another page could be on
a page the reader may not see, and marking the released unit "replaced" would
tell that reader the other page exists.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from . import (
    context_refs,
    date_precision,
    lifecycle_statuses,
    relation_registry,
    semantic_units,
    vault,
)
from .kbdir import managed_split

if TYPE_CHECKING:  # pragma: no cover
    from .working_set import LaneItem

#: The lifecycle an authored unit relation gives the unit it supersedes.
SUPERSEDED = "superseded"
#: Lifecycles that are history. Draft, planned and dropped material is not
#: history: it has not been replaced, it has not happened yet.
#: Provenance keys the compiler uses internally and never publishes.
# Debt (K21): these provenance keys carry the same successor-pointer rule the readers repeat.
INTERNAL_PROVENANCE = frozenset({
    "page_updated", "supersedes_targets", "supersession", "unit_as_of", "unit_until", "unit_until_precision",
})

_ISO_DATE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
#: A date the context introduces with one of these is when something is DUE,
#: not when the unit was written.
_DEADLINE_CUE = re.compile(
    r"(?:\bdue|\bby|\bbefore|\buntil|\btill|\bdeadline|\bexpir\w*|\bno later than)"
    r"(?:\s+on)?[\s:,-]*$",
    re.IGNORECASE,
)


class CurrencyUnavailable(RuntimeError):
    """Qualified supersession cannot be resolved from current resident evidence."""


def own_time(context: str | None) -> str:
    """The unit's own authored date, read from its context slot; else empty."""
    text = str(context or "")[:512]
    for match in _ISO_DATE.finditer(text):
        if _DEADLINE_CUE.search(text[max(0, match.start() - 32) : match.start()]):
            continue
        try:
            date.fromisoformat(match.group(1))
        except ValueError:
            continue
        return match.group(1)
    return ""


def relation_targets(relations: Sequence[Mapping[str, Any]] | None, *,
                     registry: relation_registry.RelationRegistry | None = None) -> tuple[str, ...]:
    """The raw targets of a unit's authored `supersedes` relations."""
    out = []
    registry = registry or relation_registry.core_registry()
    for relation in relations or ():
        definition = registry.resolve(str(relation.get("kind") or "")).definition
        if definition is not None and registry.has(definition.key, "replaces"):
            target = str(relation.get("target") or "").strip()
            if target:
                out.append(target)
    return tuple(out)


def same_page_supersessions(
    document: semantic_units.SemanticUnitDocument,
    path: str,
    registry: relation_registry.RelationRegistry,
    stored: Sequence[tuple[str, str]] = (),
) -> tuple[tuple[semantic_units.SemanticUnit, semantic_units.SemanticUnit], ...]:
    """Each (successor, target) pair that the page's own `supersedes` relations name.

    `registry` is the page's selected relation registry. A target resolves as
    recall resolves it (`annotate`): through the document's exact fragment
    resolver, so `#anchor`, `#^anchor` and `#unit-<fingerprint>` all name a
    unit. A unit that names itself is no pair.
    """
    pairs: dict[tuple[str | None, str | None], tuple[semantic_units.SemanticUnit, semantic_units.SemanticUnit]] = {}
    for unit in document.units:
        authored = ({"kind": relation.kind, "target": relation.target} for relation in unit.relations)
        for target in relation_targets(authored, registry=registry):
            fragment = _target_fragment(target, path)
            resolved = document.resolve_fragment(fragment).unit if fragment else None
            if resolved is not None and resolved is not unit:
                pairs[(unit.unit_ref, resolved.unit_ref)] = (unit, resolved)
    if stored:
        current: dict[str, semantic_units.SemanticUnit] = {}
        for source_ref, target_ref in stored:
            for reference in (source_ref, target_ref):
                if reference not in current:
                    resolved = document.resolve_unit(reference)
                    if resolved.status == "found" and resolved.unit is not None:
                        current[reference] = resolved.unit
            source, target = current.get(source_ref), current.get(target_ref)
            # A stored ref may name its unit by an older scheme or name, so the units themselves make the pair.
            if source is not None and target is not None and source is not target:
                pairs.setdefault((source.unit_ref, target.unit_ref), (source, target))
    return tuple(pairs.values())


def _page_names(path: str) -> frozenset[str]:
    """Every spelling that names `path` as a link target, casefolded."""
    folded = path.casefold()
    stem = folded.removesuffix(".md")
    names = {folded, stem, stem.rsplit("/", 1)[-1]}
    below = managed_split(stem, key=str.casefold)
    if below is not None:
        names.add(below)
    return frozenset(names)


def target_anchor(target: str) -> tuple[str, str]:
    """The page and the unit anchor that an authored relation target spells; the anchor is empty when it names no unit."""
    text = target.strip()
    if text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2]
    page, separator, fragment = text.split("|", 1)[0].strip().rpartition("#")
    return (page.strip(), fragment.strip()) if separator else (text, "")


def _target_fragment(
    target: str, path: str, *, resolve_page: Callable[[str], str] | None = None,
) -> str:
    """The unit anchor `target` names ON `path`, or empty when it names another page."""
    page, fragment = target_anchor(target)
    if not fragment:
        return ""
    encoded = context_refs.parse_ref(page, context_refs.VAULT)
    page = unquote(page if encoded is None else encoded)
    if page and resolve_page is not None:
        if resolve_page(page) != path.removesuffix(".md"):
            return ""
    elif page and page.casefold() not in _page_names(path):
        return ""
    return fragment



def annotate(
    items: Sequence[LaneItem], *, status_basis: lifecycle_statuses.Basis | None = None,
    visible: Callable[[str], bool] | None = None, pairs: bool = False, today: date | None = None, marked: bool = True,
) -> tuple[LaneItem, ...] | tuple[tuple[LaneItem, ...], tuple[tuple[str, str, str], ...]]:
    """Mark as superseded each unit that a same-page `supersedes` relation names and that holds today (`_effective`).

    Units only; pages, records and pointers pass through untouched. Local
    anchors use selected units; qualified names require current resident evidence.
    With `pairs`, it returns the annotated items and, beside them, each resolved
    `(path, successor ref, predecessor ref)` among `items`, in the order found.
    A caller that compares texts passes `marked=False` and gets each text as its page has it.
    """
    from . import find, freshness, unit_edges
    from .vault_store import mode, read

    status_basis = status_basis or lifecycle_statuses.Basis(None)
    resolver = None
    checkpoint = None

    def resolve_page(page: str) -> str:
        nonlocal resolver, checkpoint, visible
        root = status_basis.root
        if checkpoint is None:
            # The resident resolver of a store-mode vault is keyed by the store's checkpoint, never by a live one.
            checkpoint = (read.recall_checkpoint(root, "vault") if mode.store_mode_for_reads(root)
                          else freshness.live_recall_checkpoint(root, "vault"))
            if checkpoint is None:
                raise CurrencyUnavailable("current page resolution is unavailable")
            resolver = find.recall_resolver_snapshot_at_checkpoint(root, checkpoint)
            if resolver is None:
                raise CurrencyUnavailable("current page resolution is unavailable")
            if visible is None:
                visible = vault.writer_link_visibility(root)
        # The borrowed maps are immutable to this reader; publication invalidates their proof.
        if not freshness.recall_checkpoint_is_current(root, "vault", checkpoint):
            raise CurrencyUnavailable("current page resolution changed")
        try:
            canonical, _ = vault.normalize_wikilink(page, root, strict=True, resolver=resolver, visible=visible)
        except (ValueError, vault.WikilinkError):
            # A name that resolves to no page, or to no single one, is not this page's. A withheld target answers as a
            # missing one does, so it costs only its own relation and never the whole block.
            return ""
        return canonical

    by_page: dict[str, list[int]] = {}
    for index, item in enumerate(items):
        if item.level == "unit" and item.path:
            by_page.setdefault(item.path, []).append(index)
    root = status_basis.root
    stored = (unit_edges.current_supersessions(root, by_page, relation_registry.load_registry(root))
              if root is not None and by_page and mode.store_mode_for_reads(root) else {})
    #: Each `(successor index, predecessor index)` that a relation or a stored edge states.
    edges: set[tuple[int, int]] = set()
    found: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
    for path, indices in by_page.items():
        # Role copies share an exact identity; they are not ambiguous authored anchors.
        unit_indices: dict[str, list[int]] = {}
        for index in indices:
            if reference := items[index].ref:
                unit_indices.setdefault(reference, []).append(index)
        # A stored edge may spell its refs in either scheme; compare through the stored one.
        by_stored = {context_refs.stored(reference): reference for reference in unit_indices}
        for stored_source, stored_target in stored.get(path, ()):
            source = by_stored.get(context_refs.stored(stored_source))
            target = by_stored.get(context_refs.stored(stored_target))
            if source is not None and target is not None:
                pairs_here = [(new, old) for new in unit_indices[source] for old in unit_indices[target]]
                edges.update(pairs_here)
                if target != source:
                    found.setdefault((path, source, target), []).extend(pairs_here)
        references = tuple(unit_indices)
        if not references:
            continue
        parent_ref = references[0].rpartition("#")[0]
        # Currency shares the exact identity resolver; it never folds unit anchors.
        structure = semantic_units.SelectedStructure(
            tuple(semantic_units.UnitStructure(
                form="rich", kind="", category="", anchor=unquote(reference.rpartition("#")[2]),
                line=0, end_line=0, source_hash="", unit_ref=reference,
            ) for reference in references), (), parent_ref=parent_ref,
        )
        for index in indices:
            for target in items[index].provenance.get("supersedes_targets") or ():
                fragment = _target_fragment(
                    str(target), path,
                    resolve_page=resolve_page if status_basis.root is not None else None,
                )
                if not fragment:
                    continue
                resolved = structure.resolve_fragment(fragment)
                if resolved.index is not None and (target := references[resolved.index]) != items[index].ref:
                    pairs_here = [(index, old) for old in unit_indices[target]]
                    edges.update(pairs_here)
                    found.setdefault((path, items[index].ref, target), []).extend(pairs_here)
    today = today or status_basis.today()
    called_off = _called_off(items, edges, today)
    off = {old for _new, old in called_off}
    effective = _effective(items, edges, called_off, today)
    superseded = {old for _new, old in effective}
    annotated = tuple(
        replace(item, lifecycle=SUPERSEDED)
        if index in superseded
        and (ordering := status_basis.ordering(item.lifecycle, path=item.path or None)) is not None
        and ordering.live
        else item if not marked
        else _marked(item, today, [] if index in superseded or state(item, today=today, status_basis=status_basis)[0] else [
            (items[new], new in off) for new, old in edges if old == index and new != index
        ])
        for index, item in enumerate(items)
    )
    if checkpoint is not None and not freshness.recall_checkpoint_is_current(status_basis.root, "vault", checkpoint):
        raise CurrencyUnavailable("current page resolution changed")
    return (annotated, tuple(pair for pair, stated in found.items() if effective.intersection(stated))) if pairs else annotated


_MARKS = ("[Not in force before ", "[Not confirmed in force: ")


def may_not_hold(text: str) -> bool:
    """Whether a unit's served text says in front that the unit does not hold yet, or may not hold any more."""
    return text.startswith(_MARKS)


def _stated(item: LaneItem, row: str) -> Any:
    """A date row of the unit: as admission carries it, or as a packet lane holds it without publishing it."""
    return item.provenance.get(row) or item.provenance.get(f"unit_{row}")


def owner_day(root: Path | None) -> date:
    """Today where the owner is, or the server's day where no zone is set: the day on which a dated unit starts or ends.

    The blocks of one recall share one reading. Inside a block, `lifecycle_statuses.Basis.today` keeps it for each unit.
    """
    if root is None:
        return date.today()
    from . import recall_request, record_currency

    day = recall_request.memo(("owner_day", str(root)), lambda: record_currency.owner_day(root))
    return day.today if day.known else date.today()


def _start(item: LaneItem) -> date | None:
    try:
        return date.fromisoformat(str(_stated(item, "as_of") or "")[:10])
    except ValueError:
        return None


def starts_later(item: LaneItem, today: date) -> bool:
    """Whether the unit states a start (`as_of`) that is still to come."""
    start = _start(item)
    return start is not None and start > today


def _ended(item: LaneItem, today: date) -> bool:
    return date_precision.is_history(_stated(item, "until"), _stated(item, "until_precision"), today)


def _called_off(items: Sequence[LaneItem], edges: set[tuple[int, int]], today: date) -> set[tuple[int, int]]:
    """The replacements that began before the start of the unit that they replace.

    Such a unit never holds, so the day that it names decides nothing. What it was to replace is neither replaced nor
    confirmed: only the words of the replacement say which. One with the same start takes its place instead. A
    replacement that was itself called off still says that the plan had moved.
    """
    def early(new: int, old: int, off: set[int]) -> bool:
        planned, start = _start(items[old]), _start(items[new])
        if planned is None:
            return False
        if start is None:  # It holds since it was saved, a day that no row gives once the planned day is past.
            return planned > today
        return start <= planned if new in off else start < planned and start <= today

    found: set[tuple[int, int]] = set()
    while True:
        off = {old for _new, old in found}
        more = {(new, old) for new, old in edges - found if early(new, old, off)}
        if not more:
            return found
        found |= more


def _effective(
    items: Sequence[LaneItem], edges: set[tuple[int, int]], called_off: set[tuple[int, int]], today: date,
) -> set[tuple[int, int]]:
    """The replacements that hold on `today`.

    A unit that has not started, or that was called off before its start, replaces nothing that holds: it replaces only
    a planned unit that it starts no later than, which then never holds. One that has ended replaces nothing either,
    unless a later unit replaced it in turn: it held until then, so what it replaced stays replaced.
    """
    off = {old for _new, old in called_off}
    started = called_off | {
        (new, old) for new, old in edges
        if (not starts_later(items[new], today) and new not in off)
        or (starts_later(items[old], today) and _start(items[new]) <= _start(items[old]))
    }
    effective = {(new, old) for new, old in started if not _ended(items[new], today)}
    while True:
        handed_on = {old for _new, old in effective}
        more = {(new, old) for new, old in started - effective if new in handed_on}
        if not more:
            return effective
        effective |= more


def _marked(item: LaneItem, today: date, successors: Sequence[tuple[LaneItem, bool]]) -> LaneItem:
    """Say in front of the text, where no cut reaches it, that a unit does not hold yet, or that a change to it has run
    or was called off. `successors` gives each change to the unit, and whether it was called off.

    A change that has ended may have paused the unit or retired it for good, and its words say which, not a field.
    So the mark gives the change's days and claims nothing about the unit.
    """
    # A second annotation adds no second mark. A text that starts with a bracket of its own still gets one.
    if item.level != "unit" or not item.text or may_not_hold(item.text):
        return item
    if starts_later(item, today):
        mark = f"{_MARKS[0]}{_stated(item, 'as_of')}]"
    elif planned := [str(_stated(new, "as_of")) for new, off in successors if off]:
        mark = (f"{_MARKS[1]}a change to this from {max(planned)} was itself replaced from an earlier day; "
                "first read what replaced it]")
    else:
        lapsed = [
            (str(_stated(new, "until")), str(_stated(new, "as_of") or ""))
            for new, _off in successors if not starts_later(new, today) and _ended(new, today)
        ]
        if not lapsed:
            return item
        until, since = max(lapsed)
        ran = f"ran from {since} to {until}" if since else f"ended {until}"
        mark = f"{_MARKS[1]}a change to this {ran}; read that change first]"
    return replace(item, text=f"{mark} {item.text}")


def state(item: LaneItem, *, today: date | None = None, status_basis: lifecycle_statuses.Basis | None = None) -> tuple[bool, str | None]:
    """History and review date, in the order fixed by the currency contract."""
    basis = status_basis or lifecycle_statuses.Basis(None)
    ordering = basis.ordering(item.lifecycle, path=item.path or None)
    if ordering is not None and ordering.historical:
        return True, None
    today = today or basis.today()
    if _ended(item, today):
        return True, None
    check_by = item.provenance.get("check_by")
    return False, check_by if check_by and date.fromisoformat(check_by) < today else None
