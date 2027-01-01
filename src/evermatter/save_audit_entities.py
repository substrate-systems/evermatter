"""The page that Python's own writer makes of a request for a new Entity (`link.link`), for the audit of the save core.

`save_audit_pages` says how such a page is made and what a rule may leave open. The type of the Entity is the one of the vault's
registry where that did not change since the save, and else the one that ships.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Collection, Mapping
from typing import Any, TypeVar

from . import link, memory_refs
from .entity_types import ENTITY_WRITER_OPTIONAL_FRONTMATTER, EntityTypeDefinition
from .save_audit_pages import (
    _NO_IDENTITY,
    PYTHON_REFUSES,
    Clock,
    JudgeLink,
    Page,
    Unsettled,
    Wrong,
    link_target,
    linked,
)

#: The operation of the write door that makes an Entity.
NEW_ENTITY = "connections.create_entity"
#: Why a page is left open: two names of its request may lead to one page, and it has fewer links than names.
ONE_OR_TWO = "linked_once_or_twice"
_Named = TypeVar("_Named")


def entity_page(
    now: Page, args: Mapping[str, Any], definition: EntityTypeDefinition, clock: Clock, judge: JudgeLink,
    page_of: Callable[[str], str | None],
) -> tuple[str, list[str]]:
    """The page of the Entity that ``args`` ask for, with each link spelled as in ``now``, and what ``judge`` says of the links.

    ``page_of`` gives the one page that a name certainly led to. Python names each page once, by each name that leads there.
    """
    title = str(args.get("name") or "").strip()
    summary = str(args.get("summary") or "")
    try:
        if link._validate(name=title, summary=summary) is not None:
            raise Wrong(PYTHON_REFUSES)
        aliases = link._clean_aliases(title, args.get("aliases"))
    except link.LinkError:
        raise Wrong(PYTHON_REFUSES) from None
    unsure: set[str] = set()

    def page_for(target: str) -> str:
        if (page := page_of(target)) is None:
            unsure.add(target)
        return page or target

    mentions: dict[str, str] = {}
    for each in args.get("connections") or ():
        if target := link_target(str(each or "")):
            mentions.setdefault(page_for(target), target)
    relations: dict[tuple[str, str], tuple[str, str]] = {}
    for each in args.get("relations") or ():
        kind, target = str(each.get("kind")).strip(), link_target(str(each.get("target") or ""))
        relations.setdefault((kind, page_for(target)), (kind, target))
    text = Page.of(link._render_entity(
        entity_type=definition.id, name=title, summary=summary, why_in_kb=args.get("why_in_kb"),
        date_iso=clock.stamp(now, "created"), tags=link._clean_tags(args.get("tags")), connections=[],
        prose_links=_as_many(mentions.values(), _listed(now, "See also"), lambda target: target in unsure),
        relations=_as_many(relations.values(), _listed(now, "Relations"), lambda each: each[1] in unsure),
        exomem_id=memory_refs.read_identity(now.values).id or _NO_IDENTITY, definition=definition, aliases=aliases,
        **{name: args.get(name) for name in ENTITY_WRITER_OPTIONAL_FRONTMATTER}))
    below, said = _linked(text.below, now.below, judge)
    return dataclasses.replace(text, below=below).whole, said


def _linked(asked: str, now: str, judge: JudgeLink) -> tuple[str, list[str]]:
    """`linked`, with the list of the mentions on its own. The writer spells their links before it puts them below the summary, so
    a fence that the summary leaves open hides none of them."""
    heading = "\n## See also\n"
    above, had, mentions = asked.rpartition(heading)
    above_now, has, mentions_now = now.rpartition(heading)
    if not (had and has):
        return linked(asked, now, judge)
    (above, said), (mentions, more) = linked(above, above_now, judge), linked(mentions, mentions_now, judge)
    return f"{above}{heading}{mentions}", [*said, *more]


def _listed(now: Page, heading: str) -> int:
    """How many lines the last section of this name lists."""
    _, _, section = now.below.rpartition(f"\n## {heading}\n")
    return sum(line.startswith("- ") for line in section.partition("\n## ")[0].splitlines())


def _as_many(named: Collection[_Named], listed: int, is_unsure: Callable[[_Named], bool]) -> tuple[_Named, ...]:
    """The links that ``named`` asks for. Where the page lists fewer and two of the names may lead to one page, none is missing
    for certain."""
    if 0 < listed < len(named) and any(map(is_unsure, named)):
        raise Unsettled(ONE_OR_TWO)
    return tuple(named)
