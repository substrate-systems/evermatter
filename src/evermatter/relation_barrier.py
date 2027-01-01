"""The barrier that refuses an untyped relation a write would add, and asks for a review of a weak one.

Three kinds of edge say too little to be authored without a second look. A generic relation says
two pages are related and nothing more. A plain link says they are connected and not how, whether
the writer authors it as a `## Relations` bullet or as a `related:` entry. A weak relation (the
registry's `fallback` behaviour, such as `knows` and `mentions`) says how they relate, but the least
that could be true.

A write that adds a generic relation or a plain link between two resolved pages stops before it
commits. The refusal hands the writer a ranked menu of specific relations (`relation_options`) and
the routes that end it: retry with a specific relation, propose a new relation type, or, for any
pair other than two entities, keep the link in the body as a prose link. A write that adds a weak
relation commits only from a reviewed preview: the writer previews the exact write, reads the menu
in the preview, and sends the same write with the preview's proof. No answer keeps the refused edge.

The barrier judges only an edge this call adds (`relation_census.added_edges`), so a page that
already holds such an edge from before can still be edited, and an edge a successor carries from its
predecessor is never asked about again. A page that is not live and a bulk operation pass without a
word. The refusal fires on registry attributes of the relation (`generic`, the `plain_link` and
`fallback` behaviours) and on the note-type role of both pages, so it leaks nothing about a target
the writer cannot see: the writer's view resolves no such target, a withheld target reads as an
absent one, and the menu is built from the writer's own page and the pages the writer may see.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from . import (
    agent_refusal,
    capabilities,
    relation_endpoints,
    relation_options,
    relation_registry,
    semantic_contract,
    vocabulary_topics,
)

CODE = "GENERIC_RELATION_REFUSED"
REMEDIATION = (
    "A generic relation says two pages are related and nothing more, so a write cannot add "
    "one. Retry with one of the listed specific relations; when none fits, propose a new "
    "relation type; when the evidence states none, keep the link in the body as a prose link."
)
PLAIN_LINK_CODE = "PLAIN_LINK_REFUSED"
PLAIN_LINK_REMEDIATION = (
    "A plain link says two pages are connected without saying how, so a write cannot add one as a "
    "`## Relations` bullet or a `related:` entry. Retry with the listed relation that the evidence "
    "states; when it states one the list lacks, propose a new relation type; when it states none, "
    "keep the link in the body as a prose link."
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
#: The generic-relation remediation for an edge between two entities, which takes no prose link.
GENERIC_ENTITY_REMEDIATION = (
    "A generic relation says two pages are related and nothing more, so a write cannot add "
    "one. Retry with the listed relation that the evidence states; when it states one the list "
    "lacks, propose a new relation type; when it does not say how they relate, leave the edge out. "
    f"{_OWNER_PAGE_RULE}"
)
FALLBACK_CODE = "FALLBACK_RELATION_NEEDS_REVIEW"
FALLBACK_REMEDIATION = (
    "A weak relation says the least that could be true, so a write adds one only from a reviewed "
    "preview. Preview this exact write, read the listed relations in the preview, and send the same "
    "write with `review` set to the preview's `review_token` when the weak relation is the truest "
    "one; otherwise name a listed relation instead."
)
#: What the agent does for a weak relation in a write that takes no `review`.
FALLBACK_ADD_LATER_REMEDIATION = (
    "A weak relation says the least that could be true, so a write adds one only from a reviewed "
    "preview, and this write takes no `review`. Make the write without the weak relation, then add "
    "it with edit_note: preview the edit, read the listed relations in the preview, and send the "
    "same edit with `review` set to the preview's `review_token`; or name a listed relation instead."
)
#: What a weak relation's refusal and preview add when an edge is not between two entities: the
#: prose link answers it, as it answers the plain link.
FALLBACK_PROSE_CLAUSE = (
    " When the evidence states no relation at all, drop the edge and keep the link in the body "
    "as a prose link."
)
#: What a preview that lists weak relations tells the agent to do next; `call` and `proof` name the call that commits.
_WEAK_PREVIEW_STEP = (
    "This write adds a weak relation, which says the least that could be true. Read `weak_relations`: "
    "each lists the relations that could replace it. Send {call} with {proof} only when the weak "
    "relation is the truest one; otherwise name a listed relation instead."
)
WEAK_PREVIEW_PROOF = "`review` set to this preview's `review_token`"
WEAK_PREVIEW_NEXT_ACTION = _WEAK_PREVIEW_STEP.format(call="the same call", proof=WEAK_PREVIEW_PROOF)
#: The remediation each refusal code carries when its refusal does not state its own.
REMEDIATIONS = {
    CODE: REMEDIATION,
    PLAIN_LINK_CODE: PLAIN_LINK_REMEDIATION,
    ENTITY_CODE: ENTITY_REMEDIATION,
    FALLBACK_CODE: FALLBACK_REMEDIATION,
}
#: The refusals of a generic relation or a plain link that a write adds. A weak relation's refusal is not
#: among them: a reviewed write passes it, and a preview only lists it.
UNTYPED_CODES = frozenset({CODE, ENTITY_CODE, PLAIN_LINK_CODE})


def generic_lines_refusal(
    registry: relation_registry.RelationRegistry,
    lines: Iterable[tuple[str, str]],
    *,
    writer: str | None = None,
) -> Refusal | None:
    """The refusal of a write for the generic relations among its own relation lines, or None.

    `lines` are the (relation, target) pairs that the write authors. `evaluate` refuses a generic relation
    whatever its target, even a page that does not exist yet, so these lines and the registry decide it. The
    caller vouches for what else `evaluate` reads: the page is live and is not an entity, and every edge is new.
    The reason and remediation are the commit's. The options are the registry's menu with neither page known,
    where the commit ranks the menu for both pages.
    """
    generic: dict[tuple[str, str], None] = {}
    for relation, target in lines:
        canonical = registry.resolve(relation).canonical
        if canonical is not None and registry.is_generic(canonical):
            generic.setdefault((relation, target), None)
    if not generic:
        return None
    relation, target = next(iter(generic))
    return Refusal(
        relation_options.ranked_options(registry, None, None, None),
        relation,
        target,
        len(generic),
        registry.link_key,
        writer,
        named=relation_options.named_relations(registry),
    )


def causes(error: BaseException | None) -> Iterator[BaseException]:
    """`error` and the errors it was raised from, each once.

    A writer wraps a refusal in its own error type (`NoteError`, `EditError`, `ObserveMemoryError`), and the surface
    wraps that again, so a refusal's code is read down the `__cause__` chain.
    """
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__


def is_untyped_refusal(error: BaseException | None) -> bool:
    """Whether `error`, or the error that it was raised from, is the barrier's refusal of a generic relation or a plain link."""
    return any(getattr(cause, "code", None) in UNTYPED_CODES for cause in causes(error))


#: A `## Relations` bullet and a `related:` entry both author a plain link; a body wikilink (a prose
#: link) has the origin `wikilink` and is never judged. `frontmatter` is the origin that the
#: registry's schema fixes for a declared frontmatter field, not a vocabulary.
_PLAIN_LINK_ORIGINS = relation_registry.AUTHORED_ORIGINS | {"frontmatter"}
#: The most weak relations one preview or refusal lists; the count names how many the write adds.
MAX_LISTED_EDGES = 8

#: What `evaluate` does with a weak relation: `refuse` it (a write with no review), `list` it for a
#: preview to show, or `skip` it (a write that carries the proof of its own preview).
Weak = Literal["refuse", "list", "skip"]


def weak_preview_next_action(
    edges: Sequence[WeakEdge], proof: str = WEAK_PREVIEW_PROOF, call: str = "the same call",
) -> str:
    """What a preview that lists these weak relations tells the agent to do next."""
    prose = any(not edge.entities for edge in edges)
    return _WEAK_PREVIEW_STEP.format(call=call, proof=proof) + (FALLBACK_PROSE_CLAUSE if prose else "")


def _edge(writer: str | None, key: str, target: str) -> str:
    """The edge written with `key`, in the shape the called writer takes: the `link` writer takes an item."""
    if writer == "link":
        return f'relations item {{"kind": "{key}", "target": "{_link(target)}"}}'
    return f"`## Relations` bullet `- {key} {_link(target)}`"


def _link(target: str) -> str:
    """The link to `target`. A caller that reads the marker in its place keeps the link that the edge has."""
    from .governance.egress import UNAVAILABLE_REFERENCE

    return "<the same link>" if target == UNAVAILABLE_REFERENCE else f"[[{target}]]"


def _specific_route(writer: str | None, target: str) -> dict[str, str]:
    # Naming a listed relation would hand a lazy writer a claim the evidence may not hold, so the
    # route names no default.
    return {
        "do": (
            f"Repeat this call with the edge written as {_edge(writer, '<key>', target)}, where <key> "
            "is the listed relation that the evidence states, spelled as its `write` value when it "
            "has one."
        )
    }


def _prose_link_route(target: str) -> dict[str, str]:
    return {
        "do": (
            "When the evidence states no relation, drop the edge and keep the link in the body "
            f"instead, for example `see {_link(target)}`. A prose link to a page counts for "
            "connectivity. A link to a Records collection needs a typed relation to count."
        )
    }


def _propose_route() -> dict[str, Any]:
    return {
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
    }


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
    #: Whether both pages are entities, so no prose link answers the edge.
    entities: bool = False
    #: The relations the reason names, from the registry alone (`relation_options.named_relations`), so a refusal at
    #: the call says what the commit says. An edge between two entities names the top of its ranked menu instead.
    named: tuple[str, ...] = ()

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
            "candidates": agent_refusal.ranked_without_link(self.options, self.link),
        }

    @property
    def remediation(self) -> str:
        if self.code == CODE and self.entities:
            return GENERIC_ENTITY_REMEDIATION
        return REMEDIATIONS[self.code]

    @property
    def reason(self) -> str:
        kind = "a plain link" if self.code != CODE else "a generic relation"
        edges = kind if self.count == 1 else f"{self.count} {kind.removeprefix('a ')}s"
        if self.entities:
            listed = relation_options.such_as(agent_refusal.ranked_without_link(self.options, self.link))
            return (
                f"the write adds {edges} between two entities; name a "
                f"specific relation that the evidence states{listed}, propose one, or leave the edge out"
            )
        return (
            f"the write adds {edges}; name a specific relation that the evidence states"
            f"{relation_options.such_as(self.named)}, propose one, or keep the link in the body as a prose link"
        )

    def _routes(self) -> dict[str, Any]:
        routes: dict[str, Any] = {
            "specific": _specific_route(self.writer, self.target),
            "propose": _propose_route(),
        }
        if not self.entities:
            routes["prose_link"] = _prose_link_route(self.target)
        return routes


@dataclass(frozen=True)
class WeakEdge:
    """One weak relation the write adds, with the relations that could replace it."""

    relation: str
    target: str
    options: list[dict[str, Any]]
    #: Whether both pages are entities, so no prose link answers the edge. Not part of the wire shape.
    entities: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"relation": self.relation, "target": self.target, "options": self.options}


@dataclass(frozen=True)
class ReviewRefusal:
    """The weak relations that the write adds without the proof of a reviewed preview."""

    edges: tuple[WeakEdge, ...]
    count: int
    link: str
    writer: str | None = None
    #: Whether the called writer takes `review`; a writer that does not routes to a later `edit_note`.
    reviewable: bool = True
    code: str = FALLBACK_CODE

    @property
    def options(self) -> list[dict[str, Any]]:
        return self.edges[0].options

    @property
    def prose_target(self) -> str | None:
        """The target of the first weak edge that is not between two entities, which a prose link answers."""
        return next((edge.target for edge in self.edges if not edge.entities), None)

    @property
    def reason(self) -> str:
        edges = "a weak relation" if self.count == 1 else f"{self.count} weak relations"
        prose = ", or keep the link in the body as a prose link" if self.prose_target else ""
        if self.reviewable:
            return (
                f"the write adds {edges}; preview this exact write, then send it with the preview's "
                f"`review_token` as `review`, or name a listed relation{prose}"
            )
        return (
            f"the write adds {edges}; make the write without it, then add it with edit_note "
            f"from a reviewed preview{prose}"
        )

    @property
    def remediation(self) -> str:
        base = FALLBACK_REMEDIATION if self.reviewable else FALLBACK_ADD_LATER_REMEDIATION
        return base + FALLBACK_PROSE_CLAUSE if self.prose_target else base

    def details(self) -> dict[str, Any]:
        first = self.edges[0]
        routes: dict[str, Any] = {
            "specific": _specific_route(self.writer, first.target),
            "propose": _propose_route(),
        }
        if self.reviewable:
            routes["preview"] = {
                "do": (
                    "Repeat this call with `preview` set to true, read the listed relations in the "
                    "preview, then send the same call with `review` set to the preview's "
                    "`review_token` when the weak relation is the truest one."
                )
            }
        else:
            routes["add_later"] = {
                "do": (
                    "Make this write without the weak relation, then add it with edit_note: preview "
                    "the edit, read the listed relations in the preview, and send the same edit with "
                    "`review` set to the preview's `review_token`."
                )
            }
        if self.prose_target:
            routes["prose_link"] = _prose_link_route(self.prose_target)
        return {
            "weak_relations": [edge.as_dict() for edge in self.edges],
            "options_route": capabilities.active_call_route(
                "schema_memory", {"operation": "inspect", "subject": "relations"}
            ),
            "refused_edges": self.count,
            "remediation": self.remediation,
            "routes": routes,
            "candidates": agent_refusal.ranked_without_link(first.options, self.link),
        }


@dataclass(frozen=True)
class LeftOutEdge:
    """One edge that a writer without review leaves out of its write, and the relations that could replace it.

    Only the first `MAX_LISTED_EDGES` left-out edges carry `options` and `weak`; every one names its
    relation and target, so the writer leaves out each of them.
    """

    relation: str
    #: The link text the page held, which the agent writes again in the edit that adds the relation.
    target: str
    #: The target page's title, for the person; the link text when the writer cannot read a title.
    title: str
    #: The refusal code the edge would have met in a write that refuses it.
    code: str
    #: Whether both pages are entities, so no prose link answers the edge.
    entities: bool = False
    options: list[dict[str, Any]] = field(default_factory=list)
    #: The weak relations that fit this pair, which an edit adds only from a reviewed preview.
    weak: tuple[str, ...] = ()
    #: Whether the page keeps another edge to this target, so it is not left without a link to it.
    target_kept: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "relation": self.relation,
            "target": self.target,
            "title": self.title,
            "options": [option.get("write") or option["key"] for option in self.options],
            **({"target_kept": True} if self.target_kept else {}),
        }


#: How many left-out targets the outcome sentence names before it counts the rest.
_NAMED_LEFT_OUT = 5


def left_out_outcome(edges: Sequence[Mapping[str, Any]], *, preview: bool) -> str:
    """The sentence the person hears: the page was, or a save would be, without its links.

    `edges` are the rows of `LeftOutEdge.as_dict`. A target that the page keeps another edge to is
    not left without a link, so the sentence names the relations left out to it instead.
    """
    kept: dict[str, list[str]] = {}
    unlinked: list[str] = []
    for edge in edges:
        if edge.get("target_kept"):
            kept.setdefault(edge["title"], []).append(edge["relation"])
        else:
            unlinked.append(edge["title"])
    parts: list[str] = []
    titles = list(dict.fromkeys(unlinked))
    if titles:
        named = ", ".join(titles[:_NAMED_LEFT_OUT])
        if len(titles) > _NAMED_LEFT_OUT:
            named += f" and {len(titles) - _NAMED_LEFT_OUT} more"
        elif len(titles) > 1:
            named = ", ".join(titles[:-1]) + f" and {titles[-1]}"
        parts.append(f"{'link' if len(titles) == 1 else 'links'} to {named}")
    for title, relations in kept.items():
        keys = list(dict.fromkeys(relations))
        listed = ", ".join(keys[:-1]) + f" and {keys[-1]}" if len(keys) > 1 else keys[0]
        parts.append(f"{listed} {'relation' if len(keys) == 1 else 'relations'} to {title}")
    verb = "A save would leave out its" if preview else "It was saved without its"
    joined = parts[0] if len(parts) == 1 else ", its ".join(parts[:-1]) + f" and its {parts[-1]}"
    return f"{verb} {joined}"


def left_out_next_action(page: str, edges: Sequence[LeftOutEdge]) -> str:
    """The agent's next step after a write that left these edges out of `page`: the edit that adds each relation.

    It names the ranked options of each listed edge, the owner-page rule for an edge between two
    entities, the prose link for any other edge, and the reviewed preview that a weak relation needs.
    """
    edit = capabilities.active_tools_text("edit_memory")
    targets = _one_per_target(edges)
    lead = (
        f"To add a left-out relation, call {edit} on {page} and add `- <key> [[<target>]]` under "
        "`## Relations`, where <key> is the listed relation that the evidence states, spelled as "
        "listed."
    )
    labelled = [(f"For [[{edge.target}]]", edge) for edge in targets[:MAX_LISTED_EDGES]]
    return " ".join([lead, *_edge_steps(labelled, targets, "left-out edges")])


def affiliation_text_outcome(*, preview: bool, relations: bool = False) -> str:
    """The clause the person hears when an entity's `affiliation` is saved as text: no page, no link.

    With `relations`, the page also keeps typed relations, and only those link to pages.
    """
    verb = "would be saved" if preview else "is saved"
    if relations:
        return f"Its affiliation {verb} as text; only its relations link to pages"
    return f"Its affiliation {verb} as text and not as a link to a page"


def affiliation_text_next_action(page: str, *, relations: bool = False) -> str:
    """The agent's next step for an `affiliation` saved as text: the edit that adds its relation.

    The text names no page, so the step leaves the relation key and the target page to the agent,
    and sends it to the registry's own list of relations for the key. With `relations`, a relation
    the call saved may already link that page, so the step applies only when none does.
    """
    edit = capabilities.active_tools_text("edit_memory")
    relations = capabilities.active_call_text(
        "schema_memory", {"operation": "inspect", "subject": "relations"}
    )
    condition = (
        f"If no relation under `## Relations` already links the page the text names, call {edit} on {page} "
        if relations
        else f"To link it, call {edit} on {page} "
    )
    return (
        f"The `affiliation` on {page} is text and links to no page. {condition}"
        "and add `- <key> [[<target>]]` under `## Relations`, where <target> is the page of what the "
        "text names (create it first when the vault holds none) and <key> is the registered "
        f"relation that the evidence states; {relations} lists them."
    )


def _one_per_target(edges: Sequence[LeftOutEdge]) -> list[LeftOutEdge]:
    """The edges with one entry per target, each target's replacement relations listed once."""
    merged: dict[str, LeftOutEdge] = {}
    for edge in edges:
        first = merged.setdefault(edge.target, edge)
        if first is edge:
            continue
        seen = {option.get("write") or option["key"] for option in first.options}
        merged[edge.target] = replace(
            first,
            options=[
                *first.options,
                *(
                    option
                    for option in edge.options
                    if (option.get("write") or option["key"]) not in seen
                ),
            ],
            weak=tuple(dict.fromkeys((*first.weak, *edge.weak))),
            entities=first.entities or edge.entities,
        )
    return list(merged.values())


def debt_edges(
    corpus: semantic_contract.SemanticCorpusContext,
    prior_corpus: semantic_contract.SemanticCorpusContext,
    held: Sequence[tuple[semantic_contract.SemanticPageState, semantic_contract.RelationFact, str]],
) -> list[LeftOutEdge]:
    """Each edge a page already holds that a change to its target made debt, with its refusal code.

    The edge stays: it belongs to the page that holds it. Each listed one carries the ranked menu
    that a write adding it would have met, so the agent's edit of that page can replace it.
    """
    ties = vocabulary_topics.PageTieSelection(corpus.vault_root, relation_registry.SPEC.name)
    return [
        _left_out(
            page, corpus, prior_corpus, corpus.registry_for(page.path), fact, code, ties,
            listed=index < MAX_LISTED_EDGES,
        )
        for index, (page, fact, code) in enumerate(held)
    ]


def debt_next_action(pages: Sequence[str], edges: Sequence[LeftOutEdge]) -> str:
    """The agent's next step for edges in debt: on each page that holds one, the edit that replaces it.

    `pages` names the page that holds each edge, in the order of `edges`.
    """
    edit = capabilities.active_tools_text("edit_memory")
    lead = (
        f"To settle a link in `inbound_debt`, call {edit} on the page that holds it and replace "
        "its entry under `## Relations` with `- <key> [[<target>]]`, where <key> is the listed "
        "relation that the evidence states, spelled as listed."
    )
    labelled = [(f"On {page}", edge) for page, edge in list(zip(pages, edges, strict=True))[:MAX_LISTED_EDGES]]
    return " ".join([lead, *_edge_steps(labelled, edges, "links in debt")])


def _edge_steps(
    labelled: Sequence[tuple[str, LeftOutEdge]], edges: Sequence[LeftOutEdge], unlisted: str
) -> list[str]:
    """The steps every edge list shares: each listed edge's options, then the rules that apply."""
    steps: list[str] = []
    for label, edge in labelled:
        keys = ", ".join(option.get("write") or option["key"] for option in edge.options)
        steps.append(f"{label}: {keys or 'no listed relation fits'}.")
    if len(edges) > len(labelled):
        steps.append(f"{len(edges) - len(labelled)} more {unlisted} are not listed here.")
    steps.append(
        "When no listed relation fits, propose a new relation type; when the evidence does not say "
        "how the pages relate, leave the edge out."
    )
    if any(edge.entities for edge in edges):
        steps.append(_OWNER_PAGE_RULE)
    if any(not edge.entities for edge in edges):
        steps.append(FALLBACK_PROSE_CLAUSE.strip())
    weak = sorted({key for _label, edge in labelled for key in edge.weak})
    if weak:
        steps.append(
            f"A weak relation ({', '.join(weak)}) takes a reviewed edit: preview the edit, read the "
            "listed relations in the preview, and send the same edit with `review` set to the "
            "preview's `review_token`."
        )
    return steps


@dataclass(frozen=True)
class Verdict:
    """What the barrier found: the refusal that stops the write, and the weak relations it adds."""

    refusal: Refusal | ReviewRefusal | None = None
    #: The weak relations a `list` judgement found, for a preview to show; empty for any other.
    weak: tuple[WeakEdge, ...] = ()
    #: How many weak relations the write adds, which `weak` may list only in part.
    weak_count: int = 0
    #: Every edge a `leave_out` judgement found that the write must leave out, in refusal order.
    left_out: tuple[LeftOutEdge, ...] = ()


def evaluate(
    page: semantic_contract.SemanticPageState,
    corpus: semantic_contract.SemanticCorpusContext,
    *,
    prior: semantic_contract.SemanticPageState | None,
    prior_corpus: semantic_contract.SemanticCorpusContext,
    operation: str,
    writer: str | None = None,
    weak: Weak = "refuse",
    reviewable: bool = True,
    accepted: tuple[str, str] | None = None,
    leave_out: bool = False,
) -> Verdict:
    """The refusal for the untyped relations this write adds, and the weak relations it adds.

    `prior` is the page this write replaces: the page before an edit, or the predecessor
    of a successor, in `prior_corpus`. An edge it already authored is not added by this call.
    A generic relation is refused first, then a plain link between two entities, then any other
    plain link, then a weak relation that `weak` does not excuse: `refuse` stops a write that
    carries no review, `list` leaves the weak relations for a preview to show, and `skip` is a write
    that carries the proof of its own preview. `reviewable` says whether the called writer takes a
    review at all. `accepted` is the one edge, a relation key and the path of its target, that the
    relation queue's accept step reviewed. `leave_out` is the entity writer's judgement: it refuses
    nothing and returns every edge that the write would be refused for as `left_out`, so the writer
    writes the page without them.
    """
    if operation in semantic_contract.BARRIER_EXEMPT_OPERATIONS or page.status_class != "live":
        return Verdict()
    registry = corpus.registry_for(page.path)
    current = semantic_contract.writer_authored_facts(page, corpus)
    if not any(_judged(registry, fact, weak) for fact in current):
        return Verdict()
    from . import relation_census
    from .governance import egress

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
        origins=_PLAIN_LINK_ORIGINS,
    )
    # The census proves most new edges by stable identity; a relation inside a unit with no
    # anchor it can only judge by what was written, and returns apart as `unproven`.
    new_facts = [edge.fact for edge in added.edges] + list(added.unproven)
    # One answer settles every identical bullet, so the writer hears of each relation and target once.
    generic: dict[tuple[str, str], semantic_contract.RelationFact] = {}
    entity_links: dict[tuple[str, str], semantic_contract.RelationFact] = {}
    plain_links: dict[tuple[str, str], semantic_contract.RelationFact] = {}
    weak_edges: dict[tuple[str, str], semantic_contract.RelationFact] = {}
    for fact in new_facts:
        key = (fact.raw_relation, fact.raw_target)
        if _generic(registry, fact):
            generic.setdefault(key, fact)
        elif (plain := _plain_link_code(page, corpus, registry, fact)) is not None:
            group = entity_links if plain == ENTITY_CODE else plain_links
            group.setdefault(key, fact)
        elif weak != "skip" and _weak(registry, fact) and not _accepted(fact, accepted):
            weak_edges.setdefault(key, fact)
    ties = vocabulary_topics.PageTieSelection(corpus.vault_root, relation_registry.SPEC.name)
    if leave_out:
        found = [
            (fact, code)
            for group, code in (
                (generic, CODE),
                (entity_links, ENTITY_CODE),
                (plain_links, PLAIN_LINK_CODE),
                (weak_edges, FALLBACK_CODE),
            )
            for fact in group.values()
        ]
        # A target that another authored edge still reaches keeps its link: the page is not left
        # without one, so the outcome names the relation left out instead.
        dropped = {(fact.raw_relation, fact.raw_target) for fact, _code in found}
        kept = frozenset(
            fact.resolved_target_path
            for fact in current
            if fact.origin in relation_registry.AUTHORED_ORIGINS
            and fact.resolved_target_path is not None
            and (fact.raw_relation, fact.raw_target) not in dropped
        )
        return Verdict(
            left_out=tuple(
                _left_out(
                    page, corpus, prior_corpus, registry, fact, code, ties,
                    listed=index < MAX_LISTED_EDGES, kept=kept,
                )
                for index, (fact, code) in enumerate(found)
            )
        )
    for refused, code in (
        (generic, CODE),
        (entity_links, ENTITY_CODE),
        (plain_links, PLAIN_LINK_CODE),
    ):
        if refused:
            fact = next(iter(refused.values()))
            [target] = egress.link_targets_by_view(corpus.vault_root, page.path, [fact.raw_target])
            return Verdict(
                Refusal(
                    _menu(page, corpus, prior_corpus, registry, fact, ties),
                    fact.raw_relation,
                    target,
                    len(refused),
                    registry.link_key,
                    writer,
                    code=code,
                    entities=code == ENTITY_CODE or _between_entities(page, corpus, fact),
                    named=relation_options.named_relations(registry),
                )
            )
    if not weak_edges:
        return Verdict()
    listed = list(weak_edges.values())[:MAX_LISTED_EDGES]
    targets = egress.link_targets_by_view(corpus.vault_root, page.path, [fact.raw_target for fact in listed])
    edges = tuple(
        WeakEdge(
            fact.raw_relation,
            target,
            _menu(page, corpus, prior_corpus, registry, fact, ties),
            _between_entities(page, corpus, fact),
        )
        for fact, target in zip(listed, targets, strict=True)
    )
    if weak == "list":
        return Verdict(weak=edges, weak_count=len(weak_edges))
    return Verdict(ReviewRefusal(edges, len(weak_edges), registry.link_key, writer, reviewable))


def _left_out(
    page: semantic_contract.SemanticPageState,
    corpus: semantic_contract.SemanticCorpusContext,
    prior_corpus: semantic_contract.SemanticCorpusContext,
    registry: relation_registry.RelationRegistry,
    fact: semantic_contract.RelationFact,
    code: str,
    ties: vocabulary_topics.PageTieSelection,
    *,
    listed: bool,
    kept: frozenset[str] = frozenset(),
) -> LeftOutEdge:
    """One left-out edge; a listed one carries its ranked menu and the weak relations that fit.

    `kept` holds the targets that the page still reaches by another authored edge.
    """
    _subject_state, target_state = semantic_contract.fact_endpoints(page, corpus, fact)
    # Only a resolved target is the writer's to see, so only its title is named.
    title = target_state.title if fact.target_status == "resolved" and target_state is not None else ""
    options: list[dict[str, Any]] = []
    weak: tuple[str, ...] = ()
    if listed:
        full = _menu(page, corpus, prior_corpus, registry, fact, ties, limit=None)
        options = full[: relation_options.MAX_OPTIONS]
        weak = tuple(option["key"] for option in full if registry.has(option["key"], "fallback"))
        if code == FALLBACK_CODE and fact.raw_relation not in weak:
            weak = (fact.raw_relation, *weak)
    return LeftOutEdge(
        fact.raw_relation,
        fact.raw_target,
        title or fact.raw_target,
        code,
        _between_entities(page, corpus, fact),
        options,
        weak,
        fact.resolved_target_path in kept,
    )


def _judged(
    registry: relation_registry.RelationRegistry, fact: semantic_contract.RelationFact, weak: Weak
) -> bool:
    """Whether the barrier may judge this fact, so a page with none returns before any census."""
    return (
        _generic(registry, fact)
        or _plain_link_origin(registry, fact)
        or (weak != "skip" and _weak(registry, fact))
    )


def _generic(registry: relation_registry.RelationRegistry, fact: semantic_contract.RelationFact) -> bool:
    return registry.is_generic(fact.canonical_relation or "")


def _weak(registry: relation_registry.RelationRegistry, fact: semantic_contract.RelationFact) -> bool:
    """A weak relation a writer authored; one a reader derives from structure is never asked about."""
    return fact.origin in relation_registry.AUTHORED_ORIGINS and registry.has(
        fact.canonical_relation or "", "fallback"
    )


def _plain_link_origin(
    registry: relation_registry.RelationRegistry, fact: semantic_contract.RelationFact
) -> bool:
    return fact.origin in _PLAIN_LINK_ORIGINS and registry.has(fact.canonical_relation or "", "plain_link")


def _plain_relation(
    registry: relation_registry.RelationRegistry, fact: semantic_contract.RelationFact
) -> bool:
    """A plain link the writer authored, to a page the writer resolves; never a body wikilink."""
    return fact.target_status == "resolved" and _plain_link_origin(registry, fact)


def _plain_link_code(
    page: semantic_contract.SemanticPageState,
    corpus: semantic_contract.SemanticCorpusContext,
    registry: relation_registry.RelationRegistry,
    fact: semantic_contract.RelationFact,
) -> str | None:
    """The refusal a new plain link gets between these two pages; None for any other edge."""
    if not _plain_relation(registry, fact) or relation_options.plain_link_allowed(
        *semantic_contract.fact_endpoints(page, corpus, fact)
    ):
        return None
    return ENTITY_CODE if _between_entities(page, corpus, fact) else PLAIN_LINK_CODE


def edge_debt(
    page: semantic_contract.SemanticPageState,
    corpus: semantic_contract.SemanticCorpusContext,
    fact: semantic_contract.RelationFact,
) -> str | None:
    """Why an edge `page` already holds would not pass as a new one between the same pages.

    A plain link answers with the barrier's refusal code, and a relation outside its declared
    endpoints with the contract's finding code. None when the edge would pass. A kind-changing
    move asks it of each link to the moved page, before and after (`kind_move.inbound_debt`).
    """
    plain = _plain_link_code(page, corpus, corpus.registry_for(page.path), fact)
    if plain is not None:
        return plain
    outside = semantic_contract.sides_outside_endpoints(page, corpus, fact)
    return semantic_contract.ENDPOINT_MISMATCH_CODE if outside else None


def _accepted(fact: semantic_contract.RelationFact, accepted: tuple[str, str] | None) -> bool:
    """Whether the queue's accept step reviewed this very edge: its relation and its target page."""
    if accepted is None:
        return False
    target = (fact.resolved_target_path or "").split("#", 1)[0].removesuffix(".md")
    return (fact.canonical_relation, target) == (accepted[0], accepted[1].removesuffix(".md"))


def _kind(state: semantic_contract.SemanticPageState | None) -> relation_endpoints.PageKind | None:
    return relation_endpoints.PageKind(semantic_contract.page_role(state)) if state else None


def _between_entities(
    page: semantic_contract.SemanticPageState,
    corpus: semantic_contract.SemanticCorpusContext,
    fact: semantic_contract.RelationFact,
) -> bool:
    """Whether the edge joins two entity pages; a target the writer cannot resolve never does."""
    if fact.target_status != "resolved":
        return False
    subject_state, target_state = semantic_contract.fact_endpoints(page, corpus, fact)
    return relation_options.between_entities(_kind(subject_state), _kind(target_state))


def _menu(
    page: semantic_contract.SemanticPageState,
    corpus: semantic_contract.SemanticCorpusContext,
    prior_corpus: semantic_contract.SemanticCorpusContext,
    registry: relation_registry.RelationRegistry,
    fact: semantic_contract.RelationFact,
    ties: vocabulary_topics.PageTieSelection,
    *,
    limit: int | None = relation_options.MAX_OPTIONS,
) -> list[dict[str, Any]]:
    """Rank specific relations by endpoints, subject domain ties and authored use; every fitting one when `limit` is None."""
    subject_state, target_state = semantic_contract.fact_endpoints(page, corpus, fact)
    basis = subject_state or page
    with ties.menu_read(basis.path, basis.frontmatter, entity_types_needed=True):
        types = semantic_contract.entity_type_registry(corpus.vault_root)
        tied = ties.keys(subject_state.path, subject_state.frontmatter) if subject_state is not None else frozenset()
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
        tied=tied,
        limit=limit,
    )
