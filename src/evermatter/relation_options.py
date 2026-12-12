"""The ranked menu of specific relations that can replace a generic one between two pages.

One producer for every surface that offers a specific relation in place of the generic
relation: the pre-commit barrier and the relation generators. A relation is admissible
when it is active, is not the generic relation, the caller's scope allows it, and the
pages fit its endpoints where it has any. A relation with no endpoints of its own or
from its parent joins any two pages, so it is admissible for every pair.

Admissible relations use this order:

1. all specific relations come before fallback relations;
2. a relation whose own endpoints name both pages by type comes first, then one whose
   endpoints admit them through `entity:*` or that inherits its parent's, then one with none;
3. a relation tied to the subject page's domains or their ancestors comes first
   (`vocabulary_topics.PageTieSelection.keys`); a tie never removes a relation from the menu;
4. a relation the vault already authors between pages of the same note types comes first,
   most used first (`pair_usage`; a surface without a corpus passes no usage);
5. an extension (the vault's own vocabulary) comes before a core relation;
6. the registry's own order.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from typing import Any

from . import relation_endpoints, relation_registry

#: The most options one refusal or generator carries.
MAX_OPTIONS = 8

#: Ranking tiers: a relation whose own endpoints name both pages by type, then one whose own
#: endpoints admit them through `entity:*`, then one that declares no endpoints of its own.
_NAMES_BOTH_PAGES = 0
_THROUGH_WILDCARD = 1
_OTHERWISE = 2


def ranked_options(
    registry: relation_registry.RelationRegistry,
    subject: relation_endpoints.PageKind | None,
    target: relation_endpoints.PageKind | None,
    types: Any,
    *,
    accepts: Callable[[str], bool] | None = None,
    usage: Mapping[str, int] | None = None,
    tied: Collection[str] = frozenset(),
    limit: int | None = MAX_OPTIONS,
) -> list[dict[str, Any]]:
    """Up to `limit` admissible relations, best first; every one when `limit` is None.

    A page kind of None (the note type cannot say what the page is, or the caller must not
    use it) never fits a declared endpoint, so a relation with endpoints is left out.
    `accepts` lets a caller drop a relation its scope does not allow for the page; `usage`
    counts, by key, how often the vault authors each relation between pages like these.
    `tied` holds the keys tied to the subject page's domains (`vocabulary_topics.PageTieSelection.keys`).
    An option carries `write` when the page must spell the relation another way, because a
    saved alias of the vault takes the bare key.
    """
    usage = usage or {}
    fits = sorted(
        (
            # A fallback relation is the last option whatever its tier or usage, so a lazy writer
            # meets the named relations first and finds it only on the full list.
            registry.has(definition.key, "fallback"),
            tier,
            definition.key not in tied,
            -usage.get(definition.key, 0),
            rank,
            order,
            definition,
        )
        for tier, rank, order, definition in _admissible(registry, subject, target, types, accepts)
    )
    options: list[dict[str, Any]] = []
    for *_, definition in fits[:limit]:
        option = {
            "key": definition.key,
            "label": relation_registry.display_label(registry, definition.key),
            "description": definition.description,
            "parent": definition.parent,
        }
        if definition.core and registry.resolve(definition.key).canonical != definition.key:
            option["write"] = f"{relation_registry.CORE_PREFIX}{definition.key}"
        options.append(option)
    return options


def named_relations(registry: relation_registry.RelationRegistry) -> tuple[str, ...]:
    """The specific relations any page may author to any other page, best first, spelled as a page writes them.

    A refusal names these in its own words, so an agent that reads only the message still learns what to write.
    They come from the registry alone, so the refusal that a save gets at the call, where no corpus is read,
    names the same ones as the commit. Each is admissible with neither page known (`ranked_options`), so it
    declares no endpoints. Each has no scope of projects, page types or unit kinds, and is written as a
    `## Relations` bullet. Neither the `associative` nor the `fallback` behaviour applies to it. So it qualifies as
    a typed relation (`semantic_contract.qualify_relation`) and passes the relation barrier without a review.
    These are examples, not the whole set: the refusal's ranked menu (`ranked_options`) lists every admissible one.
    It names as many as an agent reply lists as candidates (`agent_refusal.MAX_CANDIDATES`).
    """
    # Imported here: `agent_refusal` imports this module at its top.
    from .agent_refusal import MAX_CANDIDATES

    named: list[str] = []
    for option in ranked_options(registry, None, None, None, limit=None):
        definition = registry.definition(option["key"])
        if (
            definition is None
            or definition.projects
            or definition.page_types
            or definition.source_kinds
            or definition.target_kinds
            or definition.origins.isdisjoint(relation_registry.AUTHORED_ORIGINS)
            or registry.has(definition.key, "associative")
            or registry.has(definition.key, "fallback")
            # A relation that replaces its target, or that a page states in a frontmatter field, changes another
            # page too, so a refusal never suggests it in passing; the ranked menu still offers it.
            or registry.has(definition.key, "replaces")
            or definition.frontmatter_fields
        ):
            continue
        named.append(str(option.get("write") or option["key"]))
        if len(named) == MAX_CANDIDATES:
            break
    return tuple(named)


def such_as(keys: Collection[str]) -> str:
    """`, such as a, b or c` for the relations a refusal names; empty when it names none.

    Each caller writes it after "a specific relation that the evidence states": the names are examples, never a
    default, so the evidence still picks the relation.
    """
    listed = list(keys)
    if not listed:
        return ""
    if len(listed) == 1:
        return f", such as {listed[0]}"
    return f", such as {', '.join(listed[:-1])} or {listed[-1]}"


def plain_link_allowed(subject: object | None, target: object | None) -> bool:
    """Whether the plain link is an answer for an edge between these two pages.

    A plain link says two pages are connected and not how, so no pair of pages the caller can
    resolve takes one: the writer names a relation, proposes one, or keeps the link in prose.
    A side that is None (absent, or withheld, which the writer cannot tell apart) keeps it, so a
    forward reference to a page that does not exist yet still commits and a withheld page is
    never told apart from an absent one.
    """
    return subject is None or target is None


def between_entities(
    subject: relation_endpoints.PageKind | None,
    target: relation_endpoints.PageKind | None,
) -> bool:
    """Whether both pages are entities, where the refusal names how they relate and offers no prose link."""
    return (
        subject is not None
        and target is not None
        and subject.role == relation_endpoints.ENTITY_ROLE
        and target.role == relation_endpoints.ENTITY_ROLE
    )


def _admissible(
    registry: relation_registry.RelationRegistry,
    subject: relation_endpoints.PageKind | None,
    target: relation_endpoints.PageKind | None,
    types: Any,
    accepts: Callable[[str], bool] | None,
) -> Iterator[tuple[int, int, int, relation_registry.RelationDefinition]]:
    """Each admissible relation with how firmly it names the pages, its tier and its registry order."""
    order = 0
    for rank, definitions in ((0, registry.extensions), (1, registry.core)):
        for definition in definitions.values():
            order += 1
            if definition.status != "active" or definition.generic:
                continue
            if accepts is not None and not accepts(definition.key):
                continue
            endpoints = registry.endpoints_of(definition.key)
            tier = _OTHERWISE
            if endpoints is not None:
                if subject is None or target is None:
                    continue
                specificity = _specificity(endpoints, definition.direction, subject, target, types)
                if specificity is None:
                    continue
                # Only endpoints the relation declares itself name the pages; a parent's admit
                # them at most as firmly as a wildcard does.
                tier = specificity if definition.endpoints is not None else _THROUGH_WILDCARD
            yield tier, rank, order, definition


def page_class(source_kind: str | None, page_type: str | None) -> tuple[str, str] | None:
    """What one end of an authored fact is, for counting: its unit kind, else its page's note type.

    `file` and `unresolved` are the kinds a fact reports when it has no unit; a page with no
    note type, and an end the fact cannot resolve, have no class.
    """
    if source_kind not in (None, "file", "unresolved"):
        return ("unit", source_kind)  # type: ignore[return-value]
    return ("page", page_type) if page_type else None


def pair_usage(
    facts: Iterable[Any],
    registry: relation_registry.RelationRegistry,
    subject: tuple[str, str] | None,
    target: tuple[str, str] | None,
    visible: Callable[[str], bool],
) -> Counter[str]:
    """How often the vault authors each specific relation from `subject` pages to `target` pages.

    Counts authored relation facts other than the generic relation and the plain link. With no
    `target` class every authored target counts, so a page the writer must not learn about
    never changes the answer: a fact counts only when both of its pages are visible to the
    writer, and the target of the edge being refused is not read at all.
    """
    counts: Counter[str] = Counter()
    if subject is None:
        return counts
    for fact in facts:
        key = fact.canonical_relation
        if (
            not fact.authored
            or fact.origin not in relation_registry.AUTHORED_ORIGINS
            or not key
            or registry.is_generic(key)
            or key == registry.link_key
            or fact.target_status != "resolved"
            or page_class(fact.source_kind, fact.authored_page_type) != subject
        ):
            continue
        if target is not None and page_class(fact.target_kind, fact.target_page_type) != target:
            continue
        if visible(fact.authored_path) and visible(fact.logical_target_path):
            counts[key] += 1
    return counts


def _specificity(
    endpoints: relation_endpoints.Endpoints,
    direction: str,
    subject: relation_endpoints.PageKind,
    target: relation_endpoints.PageKind,
    types: Any,
) -> int | None:
    """How firmly the endpoints name the two pages; None when they do not."""

    def named(tokens: tuple[str, ...], kind: relation_endpoints.PageKind) -> bool:
        # An undecided answer (None) never fits: an option must be sure.
        return relation_endpoints.fits(tokens, kind, types) is True

    # A symmetric relation reads the same either way round.
    orientations = [(subject, target)]
    if direction == "symmetric":
        orientations.append((target, subject))
    specificity: int | None = None
    for first, second in orientations:
        if named(relation_endpoints.without_wildcards(endpoints.subject), first) and named(
            relation_endpoints.without_wildcards(endpoints.object), second
        ):
            return _NAMES_BOTH_PAGES
        if named(endpoints.subject, first) and named(endpoints.object, second):
            specificity = _THROUGH_WILDCARD
    return specificity
