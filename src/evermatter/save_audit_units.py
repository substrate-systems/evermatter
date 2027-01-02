"""The page that Python's own writer makes of an edit that names one observation of a note, for the audit of the save core.

`save_audit_pages` says how such a page is made and what a rule may leave open. The observation is looked up in the page as it
stood before the save, by the names that a reader of that version was given. A unit of a kind that only the vault's registry
knows is not found there, and then no rule judges the save.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import Any

from . import (
    context_refs,
    markdown_regions,
    memory_refs,
    observe_memory,
    page_ids,
    relation_registry,
    semantic_kinds,
    semantic_language_registry,
    semantic_units,
)
from .save_audit_pages import (
    NAME_AGAIN,
    PYTHON_REFUSES,
    UNIT_NAME,
    Clock,
    JudgeLink,
    Page,
    Unsettled,
    Wrong,
    filled,
    linked,
    stated_verdict,
    with_body,
)


class NamedUnits:
    """The units of a page as its reader was given them, and the names that the save which followed gave to others."""

    def __init__(self, before: Page, now: Page, path: str, revision: int, sha256: str) -> None:
        """``revision`` and ``sha256`` are those of the page ``before`` the save of ``now``: the address of a unit without a
        name holds for them alone."""
        if before.header is None:
            raise Unsettled("header_form")
        self.before, self.now, self.path = before, now, path
        document = self._parsed(before)
        self._document = dataclasses.replace(
            document, units=semantic_units.source_bound_units(document.units, sha256, revision))
        self.taken = {unit.anchor for unit in document.units if unit.anchor}
        if "^" in before.body:
            self.taken |= {marker.name for marker in markdown_regions.obsidian_blocks(before.body).names}
        #: The names that the page has only since the save, in their order.
        self.new = [found[1] for line in filled(now.body) if (found := UNIT_NAME.search(line)) and found[1] not in self.taken]
        self.unread: list[str] = []

    def _parsed(self, page: Page) -> semantic_units.SemanticUnitDocument:
        return semantic_units.parse_semantic_units(
            page.body, path=self.path, parent_ref=memory_refs.ref_from_markdown(page.whole),
            language_registry=semantic_language_registry.core_registry(), relation_registry=relation_registry.core_registry(),
            include_legacy_relations=True, retain_unknown_relations=True, page_type=str(page.values.get("type") or "") or None)

    def unit(self, name: str, *, by_name: bool) -> semantic_units.SemanticUnit | None:
        """The unit that ``name`` leads to: a reference, an id of a unit, or, ``by_name``, what stands behind its line."""
        is_reference = context_refs.parse_ref(name) is not None
        if is_reference or by_name:
            found = self._document.resolve_unit(name) if is_reference else self._document.resolve_fragment(name)
            if found.status == "ambiguous":
                raise Wrong(PYTHON_REFUSES)
            if found.unit is not None and found.unit.unit_ref:
                return found.unit
        same = [unit for unit in self._document.units
                if unit.unit_ref and page_ids.part_head(unit.unit_ref) == name.partition(".")[0]]
        if same and (len(same) > 1 or observe_memory.unit_id(same[0]) != name):
            raise Wrong(PYTHON_REFUSES)  # the id is that of another version of the unit
        return same[0] if same else None

    def claim(self, args: Mapping[str, Any]) -> observe_memory._ResolvedClaim:
        """The claim that the request names by its unit or by its text, with the name that it has or gets."""
        name, span = str(args.get("unit") or ""), str(args.get("span") or "")
        if bool(name) == bool(span.strip()):
            raise Wrong(PYTHON_REFUSES)  # it names its claim exactly once
        body, existing = self.before.body, set(self.taken)
        if name:
            if (unit := self.unit(name.strip(), by_name=True)) is not None:
                return observe_memory._resolved_claim(body, unit, existing, historical_names=self)
            span = name.strip()  # a claim can be one word, so its text arrives as a name
            if not any(observe_memory._said_by(each, span) for each in observe_memory._claim_texts(body, self._document, None)):
                raise Unsettled("unit_unknown")
        try:
            found = observe_memory._span_claim_target(body, span, self._document, existing, historical_names=self)
        except observe_memory.ObserveMemoryError as error:
            if error.code == "SUPERSEDE_TARGET_NOT_FOUND":
                raise Unsettled("unit_unknown") from None  # it can stand in a unit of a kind of the vault's own
            raise
        if "[[" in span or "[[" in found.content:
            raise Unsettled("matched_by_title")  # a caller may read the page of a link by its title
        return found

    def is_replaced(self, unit: semantic_units.SemanticUnit) -> bool:
        """Whether the text of the page says that another unit took the place of ``unit``."""
        # Only this function is needed, and its module takes the whole of recall with it.
        from .working_set_currency import same_page_supersessions

        return any(older.unit_ref == unit.unit_ref for _newer, older in same_page_supersessions(
            self._document, self.path, relation_registry.core_registry()))

    def after(self, name: str | None) -> semantic_units.SemanticUnit | None:
        """The unit called ``name`` in the page that the save left, or the last one with a new name."""
        units = self._parsed(self.now).units
        return next((unit for unit in reversed(units) if (unit.anchor == name if name else unit.anchor in self.new)), None)

    def allocate(self, bases: Sequence[str], existing: Collection[str | None]) -> list[str]:
        """The names that Python makes of ``bases`` beside the ``existing`` ones (`unit_anchors.NameReservations`). Whether a
        unit that is gone had one of them only the save knows."""
        return [self._free(base, existing) for base in bases]

    def _free(self, base: str, existing: Collection[str | None]) -> str:
        if (name := semantic_units.available_name(base, existing)) in self.new:
            return name
        again = next((each for each in self.new if re.fullmatch(re.escape(base) + NAME_AGAIN, each)), None)
        if again is None:
            return name
        self.unread.append("unit_name")
        return again


def with_unit_changed(
    units: NamedUnits, args: Mapping[str, Any], text: str, clock: Clock, judge: JudgeLink,
) -> tuple[list[str], list[str]]:
    """The pages that Python can make of an edit of one observation, and what ``judge`` says of the links in its ``text``."""
    if (unit := units.unit(str(args.get("observation")), by_name=False)) is None:
        raise Unsettled("unit_unknown")
    if unit.relations:
        raise Unsettled("unit_links")  # Python takes them out of the text, or keeps the ones that say what it replaces
    try:
        return _changed(units, unit, args, text, clock, judge)
    except observe_memory.ObserveMemoryError:
        raise Wrong(PYTHON_REFUSES) from None


def _changed(
    units: NamedUnits, unit: semantic_units.SemanticUnit, args: Mapping[str, Any], text: str, clock: Clock, judge: JudgeLink,
) -> tuple[list[str], list[str]]:
    body, after = units.before.body, units.after(unit.anchor)
    observe_memory._guard_nested_observation_span(body, unit)
    text, said = linked(text.strip(), after.span.text if after else "", judge)
    compact_kind = semantic_kinds.compact_kind()
    kind = unit.kind if args.get("kind") is None else _kind(args["kind"])
    category = (observe_memory._kept_categories(unit) if observe_memory._omitted(args.get("category"))
                else observe_memory._canonical_category(args["category"]))
    tags, context = args.get("tags"), args.get("context")
    if kind == unit.kind and category != observe_memory._authored_categories(unit):
        if "[[" in text or "[[" in unit.content:
            raise Unsettled("matched_by_title")  # Python also knows the old text by the titles of its links
        if text == unit.content:  # the unit only gets another category, and keeps what the call leaves out
            tags = list(unit.tags) if tags is None else tags
            context = unit.context if context is None else context
    tags, context = observe_memory._canonical_tags(tags or []), observe_memory._canonical_context(context)
    verdict = _verdict(units, unit, args.get("verdict"), after)
    check_by = observe_memory._resolve_check_by(None, unit)
    as_of, until = (observe_memory._resolve_governed_value(
        args.get(key), unit, key=key, normalize=lambda value, key=key: observe_memory._canonical_date(value, key))
        for key in ("as_of", "until"))
    observe_memory._require_date_order(as_of, until)
    is_dated = args.get("kind") is None and kind == compact_kind and bool(as_of or until) and not (verdict or check_by)
    if is_dated:
        kind = next(key for key, known in semantic_kinds.pack().items() if "dated_default" in known.traits)
    preserved = observe_memory._preserved_metadata(unit)
    is_line = kind == compact_kind
    if is_line and (verdict or check_by or as_of or until or preserved):
        raise Wrong(PYTHON_REFUSES)  # a line has no place for them
    name = unit.anchor or observe_memory._generated_anchor(
        kind, category, text, tags, context, (), units.taken, historical_names=units)
    if observe_memory._unchanged_unit(unit, {
            "anchor": name, "kind": kind, "category": category, "content": text, "tags": tags, "context": context, "relations": (),
            "verdict": verdict, "check_by": check_by, "as_of": as_of, "until": until, "preserved": preserved}):
        return [units.before.whole], said  # only the links of the unit change, and Python leaves every byte as it was

    def rendered(level: int) -> str:
        content = text if is_line else observe_memory._preserve_block_names(text, unit)
        return observe_memory._render_unit(
            kind=kind, category=category, content=content, tags=tags, context=context, relations=(), anchor=name,
            verdict=verdict, check_by=check_by, as_of=as_of, until=until, preserved=preserved, heading_level=level)

    def placed() -> Iterator[str]:
        if not is_dated:
            yield observe_memory._put_back(body, unit, rendered, compact=is_line)[0]
            return
        rest = observe_memory._remove_unit(body, unit.span.start_offset, unit.span.end_offset)
        if (nested := observe_memory._place_dated_block(rest, rendered(3))) is not None:
            yield nested
            # A vault can give the heading of the section to a kind of its own. The unit then stands at the end.
        yield observe_memory._append_visible_record(rest, rendered(2))

    return [with_body(units.before, units.now, each, clock) for each in placed()], said


def with_unit_linked(units: NamedUnits, args: Mapping[str, Any], clock: Clock) -> tuple[str, str, bool]:
    """The page once one of its claims got links, the name of the claim, and whether it is a line then. A line gets a name when
    it has none, or becomes a unit with a heading at the end of the page under another kind. A unit that has a heading keeps
    every byte (`observe_memory`, ``assess``)."""
    try:
        claim = units.claim(args)
        kind = None if args.get("kind") is None else _kind(args["kind"])
        if (unit := claim.unit) is not None and unit.form == "rich":
            if unit.anchor is None or unit.relations:
                raise Unsettled("unit_links")  # Python gives the unit a name, or keeps the links in its text
            if kind not in (None, claim.kind):
                raise Wrong(PYTHON_REFUSES)
            return units.before.whole, unit.anchor, False
        if kind in (None, semantic_kinds.compact_kind()):
            if unit is None:
                raise Wrong(PYTHON_REFUSES)  # a text that is no unit can only become one with a heading
            if not claim.edits:
                return units.before.whole, claim.anchor, True
            named = semantic_units.apply_splices(units.before.body, claim.edits)
            return with_body(units.before, units.now, named, clock), claim.anchor, True
        rendered = observe_memory._render_unit(
            kind=kind, category=claim.category, content=observe_memory._preserve_block_names(claim.content, unit),
            tags=() if unit is None else tuple(unit.tags), context=None if unit is None else unit.context, relations=(),
            anchor=claim.anchor)
        body = observe_memory._append_rich(observe_memory._remove_unit(units.before.body, *claim.span), rendered)
    except observe_memory.ObserveMemoryError:
        raise Wrong(PYTHON_REFUSES) from None
    return with_body(units.before, units.now, body, clock), claim.anchor, False


@dataclasses.dataclass(frozen=True)
class Replacement:
    """What Python makes of a request to put a new claim in the place of an older one."""

    page: str
    #: What the audit says of the links in the new text.
    said: list[str]
    #: The names of the two claims.
    older: str
    newer: str


def with_unit_replaced(units: NamedUnits, args: Mapping[str, Any], text: str, clock: Clock, judge: JudgeLink) -> Replacement:
    """The page with a new claim at its end, while the older one stays and has a name (`observe_memory`, ``supersede``)."""
    try:
        older = units.claim(args)
        if older.unit is not None and units.is_replaced(older.unit):
            raise Wrong(PYTHON_REFUSES)
        after = units.after(None)
        text, said = linked(text.strip(), after.span.text if after else "", judge)
        kind = _kind(args["kind"]) if args.get("kind") is not None else older.kind or semantic_kinds.replacement_kind()
        if not text or kind == semantic_kinds.compact_kind():
            raise Wrong(PYTHON_REFUSES)
        category = args.get("category")
        category = older.category if observe_memory._omitted(category) else observe_memory._canonical_category(category)
        tags, context = observe_memory._canonical_tags(args.get("tags") or []), observe_memory._canonical_context(args.get("context"))
        as_of = observe_memory._canonical_date(args["as_of"], "as_of") if args.get("as_of") else None
        # The older claim has its name before the new one gets one.
        name = observe_memory._generated_anchor(
            kind, category, text, tags, context, (), units.taken | {older.anchor}, historical_names=units)
        rendered = observe_memory._render_unit(
            kind=kind, category=category, content=text, tags=tags, context=context, relations=(), anchor=name, as_of=as_of)
        body = observe_memory._append_rich(semantic_units.apply_splices(units.before.body, older.edits), rendered)
    except observe_memory.ObserveMemoryError:
        raise Wrong(PYTHON_REFUSES) from None
    return Replacement(with_body(units.before, units.now, body, clock), said, older.anchor, name)


def _kind(asked: object) -> str:
    """The key of the kind that a request names."""
    if not observe_memory.names_a_rich_kind(asked):
        return semantic_kinds.compact_kind()
    named = semantic_language_registry.normalize_label(str(asked))
    if (kind := semantic_kinds.heading_aliases().get(named, named)) not in semantic_kinds.pack():
        raise Unsettled("unit_kind")  # the vault's registry knows it, and says too whether it is only the label of a line
    return kind


def _verdict(
    units: NamedUnits, unit: semantic_units.SemanticUnit, asked: object, after: semantic_units.SemanticUnit | None,
) -> str | None:
    """The verdict of a changed unit: the one of the request, or its own. An empty one takes it away."""
    if asked is not None:
        return stated_verdict(str(asked), after.metadata.get("verdict") if after else None, units.unread, "unit_verdict")
    if unit.verdict is None and "verdict" in unit.metadata:
        raise Unsettled("unit_verdict")  # a word that only the vault's registry can know
    return unit.verdict
