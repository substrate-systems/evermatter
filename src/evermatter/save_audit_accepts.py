"""The page that Python's own writer makes of an accepted suggestion (`relation_queue.accept`), for the audit of the save core.

`save_audit_pages` says how such a page is made and what a rule may leave open. A suggestion stands in an index beside the
store, which moves on. So the rule takes the relation line from the page that the save left, makes the page again with that
line alone, and holds the line against the request: the id of a suggestion is worked out from the page, the page that the line
leads to, the relation and the way in which the suggestion was found.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterator, Mapping
from typing import Any

from . import markdown_relations, page_ids, relation_registry
from .save_audit_edits import with_section_changed
from .save_audit_names import OTHER_VERSION, Names, with_reasons
from .save_audit_pages import (
    PYTHON_REFUSES,
    REPLACED_TEXT,
    Clock,
    JudgeLink,
    Page,
    Wrong,
    marked,
    refuse_marks,
    with_text,
)

#: A line with another relation than the request names, and one that belongs to another suggestion.
OTHER_RELATION, OTHER_SUGGESTION = "relation:not_as_asked", "suggestion:not_as_asked"
#: The way in which a line that the page has already is found.
_RETYPED = "retype"
#: The ways in which a suggestion is found, each of which has a part in its id.
METHODS = (  # nosemgrep: ep-word-set -- the closed names of the code's own finders, not vocabulary
    "wikilink", "unit_relation_lift", "shared_open_question", "shared_resolution_target", "frontmatter_sources",
    "shared_sources", _RETYPED, "embedding_proximity")


def with_accepted(
    before: Page, now: Page, clock: Clock, judge: JudgeLink,
) -> tuple[Page, list[str], markdown_relations.MarkdownRelationCandidate]:
    """The page ``before`` with the relation line that ``now`` has and it had not, what ``judge`` says of its link, and the
    line. The line is a new one of the relation section, or stands for one that the page had with another relation."""
    had, has = (Counter(line.strip() for line in page.below.splitlines()) for page in (before, now))
    lines = [line for line in has - had if "[[" in line]
    lost = [line for line in had - has if line]
    if len(lines) != 1 or len(lost) > 1:
        raise Wrong(REPLACED_TEXT)
    line, = lines
    found = markdown_relations.scan_markdown_relations(line, include_legacy=True).candidates
    if len(found) != 1 or found[0].raw_kind is None:
        raise Wrong(REPLACED_TEXT)
    if not lost:
        written = f"- {found[0].raw_kind} [[{found[0].target}]]"
        page, said = with_section_changed(
            before, now, {"create_missing": True}, "Relations", written, clock, judge, is_fixed=True)
        return page, said, found[0]
    refuse_marks(before.below)
    if before.below.count(lost[0]) != 1:
        raise Wrong(PYTHON_REFUSES)
    try:
        written = markdown_relations.retype_relation(lost[0], found[0].raw_kind)
    except ValueError:
        raise Wrong(REPLACED_TEXT) from None
    page, said = with_text(before, now, before.below.replace(lost[0], marked(written)).rstrip() + "\n", clock, judge)
    return page, said, found[0]


def of_suggestion(
    args: Mapping[str, Any], path: str, text: str, line: markdown_relations.MarkdownRelationCandidate, names: Names,
    registry: relation_registry.RelationRegistry, revision: int | None, left: list[str], *, is_sure: bool,
) -> Iterator[str]:
    """What sets the ``line`` that the page at ``path`` gained apart from the suggestion that ``args`` accept. ``text`` is what
    the page had before, and ``registry`` the one of the save if that ``is_sure``."""
    if (page := args.get("path")) is not None:
        yield from with_reasons([names.target(str(page), path, text, revision)], left)
    if not page_ids.guard_matches(str(args.get("expected_hash") or ""), hashlib.sha256(text.encode()).hexdigest()):
        yield OTHER_VERSION
    relation, asked = registry.resolve(str(line.raw_kind)).canonical, args.get("requested_relation")
    if asked is not None and (relation is None or registry.resolve(str(asked)).canonical != relation):
        if is_sure:
            yield OTHER_RELATION
            return
        left.append("relation")
    if (to := names.page(line.target, revision)) is None:
        left.append("suggestion")
        return
    from . import relation_queue  # it reads the graph, which most audits need not load

    # A new line names the whole page. Only one that had another relation before can name a part of it.
    is_a_part = "#" in line.target and not to.removesuffix(".md").endswith(line.target)
    methods = (_RETYPED,) if is_a_part else METHODS
    # The id has the relation that was suggested, and a request can name another one of the offered ones.
    relations = {relation} if asked is None else registry.keys
    if relation_queue.parse_relation_review_ref(str(args.get("ref"))) in {
            relation_queue.candidate_identity({"from": path, "to": to, "relation_type": each, "method": method})
            for each in relations for method in methods}:
        return
    if is_sure:
        yield OTHER_SUGGESTION
    else:
        left.append("suggestion")
