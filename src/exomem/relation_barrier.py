"""The barrier that refuses an untyped relation a write would add.

Two kinds of edge say too little to be authored. A generic relation says two pages are
related and nothing more, between two notes as much as to an entity. A plain link between
two entities says they are connected without saying how. Any write that adds either stops
before it commits. The refusal hands the writer a ranked menu of specific relations
(`relation_options`) and the routes that end it: retry with a specific relation, propose a new
relation type, leave the edge out, or, for any pair other than two entities, write a plain link.
No answer keeps the refused edge.

The barrier judges only an edge this call adds (`relation_census.added_edges`), so a
page that already holds such an edge from before can still be edited, and an edge a
successor carries from its predecessor is never asked about again. A page that is not
live and a bulk operation pass without a word. The refusal fires on registry attributes of
the relation (`generic`, the `plain_link` behaviour) and on the note-type role of both
pages, so it leaks nothing about a target the writer cannot see: the writer's view resolves
no such target, a withheld target reads as an absent one, and the menu is built from the
writer's own page and the pages the writer may see.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import (
    agent_refusal,
    capabilities,
    relation_endpoints,
    relation_options,
    relation_registry,
    semantic_contract,
)

CODE = "GENERIC_RELATION_REFUSED"
REMEDIATION = (
    "A generic relation says two pages are related and nothing more, so a write cannot add "
    "one. Retry with one of the listed specific relations; when none fits, propose a new "
    "relation type; as a last resort, write a plain link."
)
ENTITY_CODE = "UNTYPED_ENTITY_RELATION_REFUSED"
#: What the writer does when the other page is the user's own. The barrier never reads the owner's page (it
#: leaks nothing about a page the writer cannot see), so the text points at the `owner_page` the agent already holds.
_OWNER_PAGE_RULE = (
    "When the other page is the user's own (`owner_page`), write the relation that the user's words name "
    "on this page, pointing at the owner's page. Propose a new relation type when none fits, and keep the "
    "user's words in this page's `relationship` field."
)
ENTITY_REMEDIATION = (
    "A plain link between two entities says they are connected without "
    "saying how, so a write cannot add one. Retry with the listed relation that the evidence "
    "states; when it states one the list lacks, propose a new relation type; when it does not "
    f"say how they relate, leave the edge out. {_OWNER_PAGE_RULE}"
)
#: The generic-relation remediation for an edge that the plain link does not answer.
GENERIC_ENTITY_REMEDIATION = (
    "A generic relation says two pages are related and nothing more, so a write cannot add "
    "one. Retry with the listed relation that the evidence states; when it states one the list "
    "lacks, propose a new relation type; when it does not say how they relate, leave the edge out. "
    f"{_OWNER_PAGE_RULE}"
)
#: The remediation each refusal code carries when its refusal does not state its own.
REMEDIATIONS = {CODE: REMEDIATION, ENTITY_CODE: ENTITY_REMEDIATION}


@dataclass(frozen=True)
class Refusal:
    """The first refused edge the write adds, how many it adds, and the ways to answer."""

    options: list[dict[str, Any]]
    relation: str
    target: str
    count: int
    #: The plain link's relation key, from the registry.
    link: str
    #: The writer that was called; the `link` writer takes an item, every other writer a bullet.
    writer: str | None = None
    code: str = CODE
    #: Whether the plain link answers this edge (`relation_options.plain_link_allowed`).
    plain_link: bool = True

    def details(self) -> dict[str, Any]:
        return {
            "options": self.options,
            "options_route": capabilities.active_call_route(
                "schema_memory", {"operation": "inspect", "subject": "relations"}
            ),
            "edge": {"relation": self.relation, "target": self.target},
            "refused_edges": self.count,
            "remediation": self.remediation,
            "routes": self._routes(),
            "candidates": (
                agent_refusal.ranked_with_link(self.options, self.link)
                if self.plain_link
                else agent_refusal.ranked_without_link(self.options, self.link)
            ),
        }

    @property
    def remediation(self) -> str:
        if self.code == CODE and not self.plain_link:
            return GENERIC_ENTITY_REMEDIATION
        return REMEDIATIONS[self.code]

    @property
    def reason(self) -> str:
        if self.code == ENTITY_CODE:
            edges = "a plain link" if self.count == 1 else f"{self.count} plain links"
            return (
                f"the write adds {edges} between two entities; name a "
                "specific relation, propose one, or leave the edge out"
            )
        edges = "a generic relation" if self.count == 1 else f"{self.count} generic relations"
        if not self.plain_link:
            return (
                f"the write adds {edges} between two entities; name a "
                "specific relation, propose one, or leave the edge out"
            )
        return f"the write adds {edges}; name a specific relation, propose one, or write a plain link"

    def _edge(self, key: str) -> str:
        """The edge written with `key`, in the shape the called writer takes."""
        if self.writer == "link":
            return f'relations item {{"kind": "{key}", "target": "[[{self.target}]]"}}'
        return f"`## Relations` bullet `- {key} [[{self.target}]]`"

    def _routes(self) -> dict[str, Any]:
        top = self.options[0] if self.options else None
        # Between two entities the route names no default: the evidence must state the relation.
        if top is not None and self.plain_link:
            specific = (
                f"Repeat this call with the edge written as {self._edge(top.get('write') or top['key'])} "
                "when that relation is true; otherwise use the key of the listed relation that is "
                "true, spelled as its `write` value when it has one."
            )
        else:
            # Naming a listed relation would hand a lazy writer a claim the evidence may not hold.
            specific = (
                f"Repeat this call with the edge written as {self._edge('<key>')}, where <key> is "
                "the listed relation that the evidence states, spelled as its `write` value when it "
                "has one."
            )
        routes: dict[str, Any] = {
            "specific": {"do": specific},
            "propose": {
                "do": "When no listed relation fits, propose the relation, save it with the reviewed "
                "proposal and its hash, then repeat this call with the new key.",
                "propose": capabilities.active_call_route(
                    "schema_memory",
                    {
                        "operation": "propose-relation",
                        "subject": "relations",
                        "proposal": {
                            "requested_label": "<label>",
                            "parent": "<core relation key>",
                            "description": "<what the relation means>",
                            "direction": "directed",
                        },
                    },
                ),
                "save": capabilities.active_call_route(
                    "schema_memory",
                    {
                        "operation": "save-relations",
                        "subject": "relations",
                        "proposal": "<the reviewed delta the propose call returned>",
                        "expected_hash": "<the content_hash the propose call returned>",
                        "why": "<why the vault needs this relation>",
                    },
                ),
            },
        }
        if self.plain_link:
            routes["plain_link"] = {
                "do": f"As a last resort, repeat this call with the edge written as {self._edge(self.link)}.",
            }
        return routes


def evaluate(
    page: semantic_contract.SemanticPageState,
    corpus: semantic_contract.SemanticCorpusContext,
    *,
    prior: semantic_contract.SemanticPageState | None,
    prior_corpus: semantic_contract.SemanticCorpusContext,
    operation: str,
    writer: str | None = None,
) -> Refusal | None:
    """The refusal for the untyped relations this write adds; None when it adds none.

    `prior` is the page this write replaces: the page before an edit, or the predecessor
    of a successor, in `prior_corpus`. An edge it already authored is not added by this call.
    A generic relation is refused first; a plain link between two entities after it.
    """
    if operation in semantic_contract.BARRIER_EXEMPT_OPERATIONS or page.status_class != "live":
        return None
    registry = corpus.registry_for(page.path)
    current = semantic_contract.writer_authored_facts(page, corpus)
    has_generic = any(_generic(registry, fact) for fact in current)
    if not has_generic and not any(_plain_relation(registry, fact) for fact in current):
        return None
    # A plain link this page authors as a relation starts at the page itself, so only an
    # entity page can add one between two entities; any other page stops here, before the
    # entity types are read.
    if not has_generic and semantic_contract.page_role(page) != relation_endpoints.ENTITY_ROLE:
        return None
    types = semantic_contract.entity_type_registry(corpus.vault_root)
    from . import relation_census

    prior_facts = (
        semantic_contract.writer_authored_facts(prior, prior_corpus) if prior is not None else ()
    )
    added = relation_census.added_edges(
        prior_corpus,
        corpus,
        prior_path=prior.path if prior is not None else None,
        current_path=page.path,
        prior_facts=prior_facts,
        current_facts=current,
    )
    # The census proves most new edges by stable identity; a relation inside a unit with no
    # anchor it can only judge by what was written, and returns apart as `unproven`.
    new_facts = [edge.fact for edge in added.edges] + list(added.unproven)
    # One answer settles every identical bullet, so the writer hears of each relation and target once.
    generic: dict[tuple[str, str], semantic_contract.RelationFact] = {}
    untyped: dict[tuple[str, str], semantic_contract.RelationFact] = {}
    for fact in new_facts:
        if _generic(registry, fact):
            generic.setdefault((fact.raw_relation, fact.raw_target), fact)
        elif _plain_relation(registry, fact) and not _plain_link_allowed(page, corpus, fact):
            untyped.setdefault((fact.raw_relation, fact.raw_target), fact)
    refused, code = (generic, CODE) if generic else (untyped, ENTITY_CODE)
    if not refused:
        return None
    fact = next(iter(refused.values()))
    return Refusal(
        _menu(page, corpus, prior_corpus, registry, fact, types),
        fact.raw_relation,
        fact.raw_target,
        len(refused),
        registry.link_key,
        writer,
        code=code,
        plain_link=_plain_link_allowed(page, corpus, fact),
    )


def _generic(registry: relation_registry.RelationRegistry, fact: semantic_contract.RelationFact) -> bool:
    return registry.is_generic(fact.canonical_relation or "")


def _plain_relation(
    registry: relation_registry.RelationRegistry, fact: semantic_contract.RelationFact
) -> bool:
    """A plain link the writer authored as a relation, never one a body wikilink or a link field mints."""
    return (
        fact.origin in relation_registry.AUTHORED_ORIGINS
        and fact.target_status == "resolved"
        and registry.has(fact.canonical_relation or "", "plain_link")
    )


def _kind(state: semantic_contract.SemanticPageState | None) -> relation_endpoints.PageKind | None:
    return relation_endpoints.PageKind(semantic_contract.page_role(state)) if state else None


def _plain_link_allowed(
    page: semantic_contract.SemanticPageState,
    corpus: semantic_contract.SemanticCorpusContext,
    fact: semantic_contract.RelationFact,
) -> bool:
    """Whether the plain link answers the edge; a target the writer cannot resolve keeps it."""
    if fact.target_status != "resolved":
        return True
    subject_state, target_state = semantic_contract.fact_endpoints(page, corpus, fact)
    return relation_options.plain_link_allowed(
        _kind(subject_state),
        _kind(target_state),
    )


def _menu(
    page: semantic_contract.SemanticPageState,
    corpus: semantic_contract.SemanticCorpusContext,
    prior_corpus: semantic_contract.SemanticCorpusContext,
    registry: relation_registry.RelationRegistry,
    fact: semantic_contract.RelationFact,
    types: Any,
) -> list[dict[str, Any]]:
    """The ranked specific relations for the edge, from its pages and what the vault already authors."""
    subject_state, target_state = semantic_contract.fact_endpoints(page, corpus, fact)
    subject_kind = semantic_contract.endpoint_page_kind(subject_state, types)
    target_kind = semantic_contract.endpoint_page_kind(target_state, types)
    # Only a resolved target is the writer's to see, so an unresolved one stays out of the ranking.
    resolved = fact.target_status == "resolved"
    usage = relation_options.pair_usage(
        prior_corpus.relation_facts,
        registry,
        relation_options.page_class(fact.source_kind, page.page_type),
        relation_options.page_class(fact.target_kind, fact.target_page_type) if resolved else None,
        semantic_contract.writer_visible(prior_corpus),
    )
    return relation_options.ranked_options(
        registry,
        subject_kind,
        target_kind if resolved else None,
        types,
        accepts=lambda key: semantic_contract.fits_scope(registry, key, page, fact),
        usage=usage,
    )
