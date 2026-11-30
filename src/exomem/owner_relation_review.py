"""The upkeep question for a person page that names its relationship to the owner but holds no relation to the owner's page.

A person page keeps the owner's own words in its `relationship` field ("mother", "former colleague"). The typed relation
that says the same thing lives on the same page and points at the owner's page (`owner_identity`). A vault written before
the owner's page existed holds the words without the relation, so the audit lists one item per such page, and a decision
on the item holds until the words change.

The family reads no words. It asks whether the field is set and whether the graph holds any specific relation, in either
direction, current or ended, between the page and the owner's page. With no identified owner page it lists nothing.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .audit import AuditFinding
    from .find_types import ParsedPage

CATEGORY = "owner_relation_missing"

#: The page field that keeps the owner's words. It belongs to the closed writer schema
#: (`entity_types.SUPPORTED_OPTIONAL_FRONTMATTER`), and an entity type opts in by declaring it, so a page is
#: selected by what its type's registry entry declares, never by a type name.
FIELD = "relationship"

_SHOWN_CHARS = 80


def signal_version(value: str) -> str:
    """The identity a decision binds to: the owner's words, so editing them reopens the item."""
    words = " ".join(value.split()).casefold()
    return hashlib.sha256(words.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def finding(page: ParsedPage, *, value: str, owner_path: str, owner_title: str) -> AuditFinding:
    """The page's `owner_relation_missing` finding. The caller has proved the page eligible and unlinked."""
    from .audit import AuditFinding

    shown = value if len(value) <= _SHOWN_CHARS else value[: _SHOWN_CHARS - 1] + "…"
    return AuditFinding(
        category=CATEGORY,
        severity="info",
        path=page.rel_path,
        detail=(
            f'This page records `{FIELD}: {shown}` and holds no relation to the owner\'s page "{owner_title}". '
            "Write the relation that the owner's words name on this page, pointing at "
            f"[[{owner_path.removesuffix('.md')}]], and propose a new relation type when none fits. "
            "Dismiss the item to keep the page unlinked."
        ),
        meta={
            # The owner's words: a dismissal holds while they stay and the item reopens when they change.
            "signal_version": signal_version(value),
            # One item per page with its own id, so a decision on another page-level family never settles
            # this question, and the reverse.
            "review_partition": CATEGORY,
            # No authored date says when the question became worth asking, so it is due from the beginning,
            # as the vault-wide name-drift item is.
            "due_since": dt.date.min.isoformat(),
        },
    )


def check(vault_root: Path, pages: Sequence[ParsedPage]) -> tuple[list[AuditFinding], str]:
    """The findings and the coverage of the read: `complete`, or `unknown` when it cannot say.

    One graph read gives every page that holds a specific relation with the owner's page, so the cost is the
    pages' frontmatter plus one indexed lookup, never a lookup per page. A caller that something could be withheld
    from gets no answer (the owner's page may be one of the withheld ones), as `owner_identity.block_for_caller`.
    """
    from . import epistemic_graph, note_cohesion, note_types, owner_identity, request_budget
    from .governance import egress
    from .semantic_contract import entity_type_registry

    if egress.caller_restricted(vault_root):
        return [], "unknown"
    owner = owner_identity.resolve(vault_root)
    if owner.state == owner_identity.UNKNOWN:
        return [], "unknown"
    if owner.state != owner_identity.IDENTIFIED:
        return [], "complete"
    (owner_page,) = owner.pages

    type_basis = note_types.Basis(vault_root)
    entity_types = entity_type_registry(vault_root)
    asked: list[tuple[ParsedPage, str]] = []
    for page in pages:
        request_budget.checkpoint()
        if page.rel_path == owner_page.path or not type_basis.selects(page.page_type, note_types.entity_role):
            continue
        definition = entity_types.resolve(str(page.frontmatter.get("entity_type") or ""))
        if definition is None or FIELD not in definition.optional_frontmatter:
            continue
        value = str(page.frontmatter.get(FIELD) or "").strip()
        if value and note_cohesion.is_askable(vault_root, page.rel_path, frontmatter=page.frontmatter):
            asked.append((page, value))
    if not asked:
        return [], "complete"

    index = epistemic_graph.EpistemicGraphIndex(vault_root)
    registry = index.relation_query_registry(anchor=owner_page.path)
    if registry is None:
        return [], "unknown"
    # The registry's own marking names the generic relation and the plain link, as the relation barrier reads it;
    # every other relation states how two pages relate.
    specific = [
        key
        for key in (*registry.core, *registry.extensions)
        if registry.is_specific(key) and key != registry.link_key
    ]
    linked = index.relation_participants(specific, anchor=owner_page.path, direction="any")
    if linked.status != "available":
        # A graph that is still building or cannot be read says nothing about a page, so no item is listed.
        return [], "unknown"
    return [
        finding(page, value=value, owner_path=owner_page.path, owner_title=owner_page.title)
        for page, value in asked
        if page.rel_path not in linked.paths
    ], "complete"

