"""The typed-edge recall change: connections rank by registry behaviour, carry a `why`,
and never name a page the caller may not see.

The earlier link list served a relation and a title with no reason and read only
outbound edges; these checks name what only the shared `read_connections` path
proves: an inbound `replaces` edge outranks the seed's own links, an invented
vault relation ranks by its behaviours rather than its key, a line that also
links a withheld page is never quoted, and a served record keeps only
relation, ref and tier.
"""

from pathlib import Path

import pytest
import yaml
from test_activate_context_maps import _activate
from test_approved_procedure_serving import _approve
from test_context_catalogue import INSIGHTS, _built, _page
from test_governance_egress import _external, write_rule, write_scope
from test_task_context_links import _discover, _discover_packet, _lead, _linked

from evermatter import (
    context_roles,
    context_views,
    epistemic_graph,
    find,
    lexstore,
    served_context,
    working_set,
    working_set_runtime,
)
from evermatter import vault as vault_module
from evermatter.governance import egress
from evermatter.governance.principal import owner_principal, request_scope


def _warm_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the why path the borrowed resolver a warm deployment already has."""
    monkeypatch.setattr(
        find, "borrow_query_resolver",
        lambda root, visible=None, **kwargs: find._get_query_resolver(root),
    )

TURN = "Inspect the optical alignment before the workshop"
LEAD_BODY = "Optical alignment workshop: the calibration appointment remains undecided.\n"
UNRELATED = "Notes on a different subject entirely.\n"


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _approved_method(vault: Path, name: str, index: int, body: str) -> str:
    """A page whose method unit the owner approved, because only an approved page serves a method item."""
    ref_id = f"6c1d0e2a-7b3f-4a58-9d46-0f1e2d3c4b{index:02d}"
    rel = _page(vault, name, f"exomem_id: {ref_id}\n", body=body)
    _approve(vault, rel, f"exomem://memory/{ref_id}")
    return rel


def _registry_overlay(vault: Path, extensions: dict) -> None:
    _write(
        vault,
        "Knowledge Base/_Schema/relation-registry.yaml",
        yaml.safe_dump({"schema_version": 1, "extensions": extensions}, sort_keys=False),
    )


def test_an_inbound_replaces_edge_ranks_before_the_pages_own_links(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A page superseded by a newer one names that replacement first; its `why` is the newer page's prose."""
    for index in range(3):
        _linked(vault, f"reference-{index}")
    lead = _page(
        vault, "alignment-visit",
        body=LEAD_BODY + "\n" + "\n".join(
            f"- [[Knowledge Base/Notes/Insights/reference-{index}]]" for index in range(3)
        ) + "\n",
    )
    _page(
        vault, "alignment-visit-revised",
        body=f"The revised visit report.\n\n- supersedes [[{lead.removesuffix('.md')}]] after the review board\n",
    )
    _warm_resolver(monkeypatch)
    task = _discover(vault, monkeypatch)
    first = _lead(task, lead)["links"][0]
    assert first["relation"] == "supersedes"
    assert first["direction"] == "inbound"
    assert first["tier"] == -1
    # The authoring line carries prose beyond the relation and link, so it is quoted with the
    # link shown as the lead's title.
    assert first["why"] == "supersedes (inbound): supersedes alignment-visit after the review board"


def test_invented_vault_relations_rank_by_behaviour_not_key(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A vault extension's behaviours set its tier: `replaces` leads, `associative` trails, whatever the key."""
    _registry_overlay(vault, {
        # Neither key names a behaviour; only the declared parents do.
        "lab.revision": {"parent": "supersedes", "description": "A later revision"},
        "lab.thread": {"parent": "links_to", "description": "A loose thread"},
    })
    replacement = _linked(vault, "replacement-note")
    loose = _linked(vault, "loose-note")
    lead = _page(vault, "alignment-visit", body=(
        f"{LEAD_BODY}\n- lab.thread [[{loose.removesuffix('.md')}]]\n- lab.revision [[{replacement.removesuffix('.md')}]]\n"
    ))
    task = _discover(vault, monkeypatch)
    links = _lead(task, lead)["links"]
    assert [(link["relation"], link["tier"]) for link in links] == [("lab.revision", 0), ("lab.thread", 3)]


def test_an_open_planning_target_ranks_first_inside_its_tier(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Between two plain links the one whose target still plans openly comes first."""
    settled = _page(vault, "settled-note", "status: completed\n", body=UNRELATED)
    _page(vault, "open-plan", body=UNRELATED)
    open_plan = f"{INSIGHTS}/open-plan.md"
    lead = _page(vault, "alignment-visit", body=(
        f"{LEAD_BODY}\n- [[{settled.removesuffix('.md')}]]\n- [[{open_plan.removesuffix('.md')}]]\n"
    ))
    task = _discover(vault, monkeypatch)
    links = _lead(task, lead)["links"]
    assert links[0]["target_ref"] == open_plan and links[0]["tier"] == 3
    assert links[1]["target_ref"] == settled


def test_a_line_that_also_links_a_withheld_page_is_never_quoted(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The connection to a visible page falls back to its lede rather than quote a line naming a withheld one."""
    hidden = _linked(vault, "restricted-reference")
    shown = _linked(vault, "visible-reference")
    lead = _page(vault, "alignment-visit", body=(
        f"{LEAD_BODY}\nBoth [[{hidden.removesuffix('.md')}]] and [[{shown.removesuffix('.md')}]] apply here.\n"
    ))
    real = egress.release_walk_filter

    def refuse_hidden(*args, **kwargs):
        inner = real(*args, **kwargs)
        return lambda path: path != hidden and (inner is None or inner(path))

    monkeypatch.setattr(egress, "release_walk_filter", refuse_hidden)
    task = _discover(vault, monkeypatch)
    links = _lead(task, lead)["links"]
    assert [link["target_ref"] for link in links] == [shown]
    assert links[0]["why"] == f"links_to (outbound): {UNRELATED.strip()}"
    assert "restricted" not in str(task)


def _unit(relation: str, target: str, words: str) -> str:
    """A unit that holds its link in a row and its detail in its own text, as the writing guide asks."""
    return f"## Finding\n- relations: {relation}: [[{target.removesuffix('.md')}]]\n\n{words}\n"


@pytest.mark.parametrize(("relation", "words"), [
    ("relates_to", "Second cousin on the mother's side."),
    ("supports", "Framework contract for timber, renewed each spring."),
])
def test_a_link_that_a_unit_holds_is_explained_by_the_units_own_text(
    vault: Path, monkeypatch: pytest.MonkeyPatch, relation: str, words: str,
) -> None:
    """The row only names the link; the exact detail stands in the unit's text, whatever the relation. What another unit
    says of the same page follows."""
    target = _linked(vault, "site-notes")
    other = _unit(relation, target, "Said of another thing.").replace("## Finding", "## Risk")
    lead = _page(vault, "alignment-visit", body=f"{LEAD_BODY}\n{_unit(relation, target, words)}\n{other}")
    _warm_resolver(monkeypatch)
    links = _lead(_discover(vault, monkeypatch), lead)["links"]
    assert [link["why"] for link in links if link["target_ref"] == target] == [
        f"{relation} (outbound): {words} / Said of another thing."
    ]


#: Two statements of one page that two statements of another page refine.
PRESS = """---
type: insight
status: active
---

# Kestrel printing press

## Claim
- id: m12

The studio's small proofing machine is on the oak bench.

## Claim
- id: m47

Its pressure controls are set for cloth.
"""
BENCH = "The oak bench is at the back, just beside the east window."
INK = "The old advice to use grey assumed smooth stock. The blue pad kept the impression even on linen."


def _press_links(vault: Path, monkeypatch: pytest.MonkeyPatch, *claims: tuple[str, str, str]) -> list[dict]:
    """The links of the press page when a logbook holds these claims: an id, the statement that it refines, and its words."""
    _write(vault, f"{INSIGHTS}/A17.md", PRESS)
    body = "\n".join(
        f"## Claim\n- id: {own}\n- relations: refines: [[Notes/Insights/A17#{of}]]\n\n{words}\n" for own, of, words in claims
    )
    _write(vault, f"{INSIGHTS}/Logbook.md", f"---\ntype: insight\nstatus: active\n---\n\n# Logbook\n\n{body}")
    _write(vault, f"{INSIGHTS}/Lights.md", "---\ntype: insight\nstatus: active\n---\n\n# Studio lights\n\nThe lamps warm up slowly.\n")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _warm_resolver(monkeypatch)
    packet = _activate(vault, turn="Kestrel printing press settings for rough textiles?", max_chars=8000)
    return _lead(packet["task_context"], f"{INSIGHTS}/A17.md")["links"]


@pytest.mark.parametrize("claims", [
    (("p73", "m12", BENCH), ("p06", "m47", INK)), (("p06", "m47", INK), ("p73", "m12", BENCH)),
], ids=["as-written", "reversed"])
def test_two_statements_that_link_one_page_both_keep_their_reason(
    vault: Path, monkeypatch: pytest.MonkeyPatch, claims: tuple[tuple[str, str, str], ...],
) -> None:
    """One link to the logbook says which of its statements refines which, in no more room than one reason may take."""
    [link] = _press_links(vault, monkeypatch, *claims)
    assert link["relation"] == "refines" and link["direction"] == "inbound", link
    assert "[p73\u2192m12] The oak bench" in link["why"] and "[p06\u2192m47] The old advice" in link["why"], link
    assert link["why"].count("refines") == 1 and len(link["why"]) <= working_set.CONNECTION_WHY_MAX_CHARS, link


def test_the_reason_follows_the_statement_that_each_row_names(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    [link] = _press_links(vault, monkeypatch, ("p73", "m47", BENCH), ("p06", "m12", INK))
    assert "[p73\u2192m47] The oak bench" in link["why"] and "[p06\u2192m12] The old advice" in link["why"], link


def test_a_page_that_carries_an_origin_still_quotes_its_unit(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The carrier is no prose, so the rows of the page stand on other lines than the ones the graph counted."""
    carrier = "<!-- exomem-origin withheld-input-reference\nsecond line -->\n\n"
    target = _linked(vault, "site-notes")
    lead = _page(vault, "alignment-visit", body=f"{carrier}{LEAD_BODY}\n{_unit('supports', target, 'Agreed on site.')}")
    _warm_resolver(monkeypatch)
    [link] = _lead(_discover(vault, monkeypatch), lead)["links"]
    assert link["why"] == "supports (outbound): Agreed on site."


def test_one_statement_keeps_the_whole_reason_and_needs_no_mark(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    [link] = _press_links(vault, monkeypatch, ("p73", "m12", BENCH))
    assert link["why"] == f"refines (inbound): {BENCH}"


def test_a_unit_without_text_leaves_the_link_to_the_targets_lede(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A unit without text holds no typed link, so the plain link says what the target's first paragraph says."""
    target = _linked(vault, "site-notes")
    lead = _page(vault, "alignment-visit", body=f"{LEAD_BODY}\n{_unit('relates_to', target, '')}")
    _warm_resolver(monkeypatch)
    links = _lead(_discover(vault, monkeypatch), lead)["links"]
    assert [link["why"] for link in links] == [f"links_to (outbound): {UNRELATED.strip()}"]


def test_a_units_text_that_links_a_withheld_page_is_never_quoted(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hidden, shown = _linked(vault, "restricted-reference"), _linked(vault, "visible-reference")
    words = f"Agreed in [[{hidden.removesuffix('.md')}]]."
    lead = _page(vault, "alignment-visit", body=f"{LEAD_BODY}\n{_unit('relates_to', shown, words)}")
    real = egress.release_walk_filter

    def refuse_hidden(*args, **kwargs):
        inner = real(*args, **kwargs)
        return lambda path: path != hidden and (inner is None or inner(path))

    monkeypatch.setattr(egress, "release_walk_filter", refuse_hidden)
    task = _discover(vault, monkeypatch)
    assert [link["why"] for link in _lead(task, lead)["links"]] == [f"relates_to (outbound): {UNRELATED.strip()}"]
    assert "restricted" not in str(task)


def test_a_lede_reason_shows_link_names_and_never_a_withheld_one(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A bare relation bullet takes the target's lede; its links read as names, and a withheld one drops the lede."""
    _warm_resolver(monkeypatch)
    hidden = _linked(vault, "restricted-reference")
    shown = _linked(vault, "field-log")
    summary = _page(vault, "survey-summary", body=f"Compiled from [[{shown.removesuffix('.md')}]] readings.\n")
    sealed = _page(vault, "sealed-summary", body=f"Compiled from [[{hidden.removesuffix('.md')}]] readings.\n")
    lead = _page(vault, "alignment-visit", body=(
        f"{LEAD_BODY}\n## Relations\n\n- derived_from [[{summary.removesuffix('.md')}]]\n"
        f"- derived_from [[{sealed.removesuffix('.md')}]]\n"
    ))
    real = egress.release_walk_filter

    def refuse_hidden(*args, **kwargs):
        inner = real(*args, **kwargs)
        return lambda path: path != hidden and (inner is None or inner(path))

    monkeypatch.setattr(egress, "release_walk_filter", refuse_hidden)
    whys = {link["target_ref"]: link["why"] for link in _lead(_discover(vault, monkeypatch), lead)["links"]}
    assert whys[summary] == "derived_from (outbound): Compiled from field-log readings."
    assert whys[sealed] == "derived_from (outbound)"


@pytest.mark.parametrize(
    ("authored", "lede", "why"),
    [
        pytest.param(
            "## Relations\n\n- derived_from [[{source}]]", "Run `[[No Such Page]]` before the visit.",
            "derived_from (outbound)", id="a link in a code span of the lede",
        ),
        pytest.param(
            "## Relations\n\n- derived_from [[{source}]]",
            "See [[" + "Restricted reference with a very long working title " * 5 + "]] for the schedule.",
            "derived_from (outbound)", id="a link the lede cut leaves open",
        ),
        pytest.param(
            "Run `[[Hidden Page]]` first, then read [[{source}]].", UNRELATED.strip(),
            f"links_to (outbound): {UNRELATED.strip()}", id="a link in a code span of the quoted line",
        ),
    ],
)
def test_a_reason_never_quotes_a_link_the_display_pass_cannot_read(
    vault: Path, monkeypatch: pytest.MonkeyPatch, authored: str, lede: str, why: str
) -> None:
    """A code-span link, or a long link that the lede's 240-character cut leaves open, keeps its raw name.

    A quoted line that holds one gives its place to the lede; a lede that holds one leaves the bare relation.
    """
    _warm_resolver(monkeypatch)
    source = _page(vault, "survey-summary", body=f"{lede}\n")
    lead = _page(vault, "alignment-visit", body=f"{LEAD_BODY}\n{authored.format(source=source.removesuffix('.md'))}\n")
    links = _lead(_discover(vault, monkeypatch), lead)["links"]
    assert [link["why"] for link in links if link["target_ref"] == source] == [why]


def test_a_lead_admitted_alone_counts_the_connections_it_lost(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When only the lead fits, it serves without connections and counts every one it omitted."""
    targets = [_linked(vault, f"reference-{index}") for index in range(3)]
    lead = _page(vault, "alignment-visit", body=(
        LEAD_BODY + "\n" + "\n".join(f"- [[{t.removesuffix('.md')}]]" for t in targets) + "\n"
    ))
    # A second lead takes just enough room that the first's link cannot join it.
    _page(vault, "alignment-workshop", body="The optical alignment workshop is on Friday, before the visit.\n")
    packet = _discover_packet(vault, monkeypatch, max_chars=700)
    task = packet["task_context"]
    item = _lead(task, lead)
    assert "links" not in item and item["links_omitted"] == 3
    assert packet["budget"]["used_chars"] <= packet["budget"]["limit_chars"]


def test_the_served_record_keeps_relation_ref_and_tier_only(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The record credits a later read to an offered link without retaining its title or why."""
    report = _linked(vault, "calibration-report")
    plain = _linked(vault, "site-notes")
    lead = _page(vault, "alignment-visit", body=(
        f"{LEAD_BODY}\n- links_to [[{plain.removesuffix('.md')}]]\n- evidenced_by [[{report.removesuffix('.md')}]]\n"
    ))
    packet = _discover_packet(vault, monkeypatch)
    record = served_context.metadata(packet)
    item = next(route for route in record["task_context"]["candidates"] if route["source_ref"] == lead)
    assert item["links"] == [
        {"relation": "evidenced_by", "target_ref": report, "tier": 1},
        {"relation": "links_to", "target_ref": plain, "tier": 3},
    ]


def test_every_tier_behaviour_is_one_the_registry_declares() -> None:
    """A misspelt behaviour would silently never match and drop its relations to the last tier."""
    from evermatter import relation_registry

    tiers = (
        working_set._CONNECTION_TIER_ZERO_BEHAVIOURS | working_set._CONNECTION_LAST_TIER_BEHAVIOURS
        | {working_set._CONNECTION_TIER_ONE_BEHAVIOUR, working_set._CONNECTION_INBOUND_REPLACES_BEHAVIOUR}
    )
    assert tiers <= relation_registry.RELATION_BEHAVIOURS


def test_the_connections_role_is_the_graph_lane_default_for_every_anchor_kind() -> None:
    """The shipped registry maps `connections` to the graph lane for every anchor kind it documents."""
    role = context_roles.load_roles().roles["connections"]
    assert role.lane == "graph"
    assert role.anchor_defaults == frozenset(context_roles.ANCHOR_KINDS)


def test_graph_lane_surfaces_ranked_connections_as_pointers(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`_graph_lane` emits one pointer per ranked connection and never lets a withheld target take a slot."""
    anchor = _page(vault, "Harbour Crane", body="The harbour crane handles the heavy lifts.\n")
    note = _page(vault, "crane-note", body=f"{UNRELATED}\n- refines [[{anchor.removesuffix('.md')}]]\n")
    hidden = _page(vault, "crane-secret", body=f"{UNRELATED}\n- links_to [[{anchor.removesuffix('.md')}]]\n")
    _built(vault).close()
    index = epistemic_graph.EpistemicGraphIndex(vault)
    index.rebuild_all()
    role = context_roles.load_roles().roles["connections"]
    resolved = type("Anchor", (), {"status": "resolved", "path": anchor, "ref": anchor})()
    items = working_set._graph_lane(
        vault, role, anchors=[resolved],
        visible=lambda path: path != hidden,
    )
    assert [item.path for item in items] == [note]
    assert items[0].ref == note and items[0].why.startswith("refines (inbound)")
    assert items[0].provenance == {"source": "graph", "origin": "semantic_relation"}


def test_a_served_connection_names_the_origin_of_its_edge(vault: Path) -> None:
    """A mention derived from an Entity's name and a relation a page wrote both reach the Entity.
    Each served connection says which, so an agent never reads the mention as a written relation."""
    entity = "Knowledge Base/Entities/Libraries/Harbour Crane Registry.md"
    _write(vault, entity, (
        "---\ntitle: Harbour Crane Registry\ntype: entity\nentity_type: library\nstatus: active\n---\n\n"
        "The registry of harbour cranes.\n"
    ))
    named = _page(vault, "crane-log", body="The Harbour Crane Registry lists the heavy lifts.\n")
    written = _page(vault, "crane-note", body=f"{UNRELATED}\n- refines [[Harbour Crane Registry]]\n")
    _built(vault).close()
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    role = context_roles.load_roles().roles["connections"]
    resolved = type("Anchor", (), {"status": "resolved", "path": entity, "ref": entity})()
    items = working_set._graph_lane(vault, role, anchors=[resolved])
    assert {item.path: item.provenance.get("origin") for item in items} == {
        named: "name_mention", written: "semantic_relation",
    }


def test_an_entity_named_in_many_pages_reads_a_bounded_share_of_its_mentions(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each page that names an Entity derives a mention, so an Entity's fan-in grows with the vault.
    Its connections read fetched every mention to serve one, and counted the rest as if it had read them all."""
    entity = "Knowledge Base/Entities/Libraries/Harbour Crane Registry.md"
    _write(vault, entity, (
        "---\ntitle: Harbour Crane Registry\ntype: entity\nentity_type: library\nstatus: active\n---\n\n"
        "The registry of harbour cranes.\n"
    ))
    for number in range(30):
        _page(vault, f"crane-log-{number:02}", body="The Harbour Crane Registry lists the heavy lifts.\n")
    catalogue = _built(vault)
    by_path = {entry.path: entry for entry in catalogue.task_entries() if entry.path}
    catalogue.close()
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    read: list[int] = []
    neighbors_for = epistemic_graph.EpistemicGraphIndex.neighbors_for

    def counted(self, *args, **kwargs):
        neighbours = neighbors_for(self, *args, **kwargs)
        read.append(len(neighbours))
        return neighbours

    monkeypatch.setattr(epistemic_graph.EpistemicGraphIndex, "neighbors_for", counted)

    with request_scope(owner_principal(surface="library")):
        served = working_set.read_connections(vault, [entity], by_path=by_path, visible=None, per_seed=1)
        assert read == [epistemic_graph.EDGE_INSPECTION_MULTIPLIER]
        listed, omitted = served[entity]
        assert (len(listed), omitted) == (1, epistemic_graph.EDGE_INSPECTION_MULTIPLIER - 1)
        truncated: set[str] = set()
        working_set.read_connections(vault, [entity], by_path=by_path, visible=None, per_seed=1, truncated=truncated)
    assert truncated == {entity}


def test_recall_profile_neighbourhood_includes_plain_links(vault: Path) -> None:
    """Under `recall` an anchor's `links_to` neighbour joins the graph neighbourhood the unit lanes read."""
    anchor = _page(vault, "Harbour Crane", body=(
        "The harbour crane handles the heavy lifts.\n\n- links_to [[Knowledge Base/Notes/Insights/crane-manual]]\n"
    ))
    _page(vault, "crane-manual", body=UNRELATED)
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    neighbourhood = working_set._graph_neighbours(vault, anchor, depth=2)
    assert f"{INSIGHTS}/crane-manual.md" in neighbourhood


def test_recall_traverse_link_and_source_edges_but_not_implements(vault: Path) -> None:
    """`graph_context` under `recall` follows `derived_from` and `links_to`; the `implements` edge stays out."""
    note = _page(vault, "field-note", body=(
        "A note.\n\n- derived_from [[Knowledge Base/Notes/Insights/field-source]]\n"
        "- links_to [[Knowledge Base/Notes/Insights/field-other]]\n"
    ))
    _page(vault, "field-source", body=UNRELATED)
    _page(vault, "field-other", body=UNRELATED)
    _page(vault, "implemented-thing", body=f"{UNRELATED}\n- implements [[{note.removesuffix('.md')}]]\n")
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    context = epistemic_graph.graph_context(vault, path=note, depth=1, traversal_profile="recall")
    assert context["available"] and context["profile"]["name"] == "recall"
    # Every wikilink is also a plain-link edge, so the implementing page reaches the note through
    # `links_to`; the traversal must not carry the operational `implements` edge itself.
    assert {edge["relation_type"] for edge in context["edges"]} >= {"derived_from", "links_to"}
    assert "implements" not in {edge["relation_type"] for edge in context["edges"]}
    assert "implementation" not in context["included_relation_families"]


def test_a_quoted_line_names_every_link_it_carries(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A line holding two visible links shows both titles in the `why`, not an empty gap."""
    first = _linked(vault, "calibration-report")
    second = _linked(vault, "site-notes")
    lead = _page(vault, "alignment-visit", body=(
        f"{LEAD_BODY}\nBoth [[{first.removesuffix('.md')}]] and [[{second.removesuffix('.md')}]] apply here.\n"
    ))
    _warm_resolver(monkeypatch)
    task = _discover(vault, monkeypatch)
    links = _lead(task, lead)["links"]
    assert {link["target_ref"] for link in links} == {first, second}
    for link in links:
        assert link["why"] == "links_to (outbound): Both calibration-report and site-notes apply here."
        assert "calibration-report" in link["why"] and "site-notes" in link["why"]


def test_a_missing_resolver_never_builds_one_for_a_why(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On a resolver miss the why falls back to the lede or bare relation; no resolver is built."""
    target = _linked(vault, "calibration-report")
    lead = _page(vault, "alignment-visit", body=(
        f"{LEAD_BODY}\nSee [[{target.removesuffix('.md')}]] for details.\n"
    ))
    monkeypatch.setattr(find, "borrow_query_resolver", lambda *args, **kwargs: None)

    def _refuse(self, *args, **kwargs):
        raise AssertionError("activation built a WikilinkResolver")

    monkeypatch.setattr(vault_module.WikilinkResolver, "__init__", _refuse)
    task = _discover(vault, monkeypatch)
    # The quoted line is unreachable without a resolver, so the target's lede stands.
    assert _lead(task, lead)["links"][0]["why"] == f"links_to (outbound): {UNRELATED.strip()}"


def test_a_spent_connection_budget_still_names_the_relation(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the why budget exhausted the connection still serves, its reason reduced to relation and direction."""
    target = _linked(vault, "calibration-report")
    lead = _page(vault, "alignment-visit", body=f"{LEAD_BODY}\n- [[{target.removesuffix('.md')}]]\n")
    real = working_set.budget_exhausted
    monkeypatch.setattr(
        working_set, "budget_exhausted",
        lambda stage, **kwargs: stage == "working_set.connection_why" or real(stage, **kwargs),
    )
    task = _discover(vault, monkeypatch)
    assert _lead(task, lead)["links"][0]["why"] == "links_to (outbound)"


def test_each_served_lead_keeps_its_first_connection_until_room_runs_out(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leads are admitted with their first connection; the lead no room holds is cut, and methods are never displaced."""
    targets = [_linked(vault, f"reference-{index}") for index in range(3)]
    for index, target in enumerate(targets):
        _approved_method(vault, f"alignment-{index}", index, (
            f"{LEAD_BODY}\n- [technique] Inspect the optical alignment. ^step{index}\n"
            f"- [[{target.removesuffix('.md')}]]\n"
        ))
    packet = _discover_packet(vault, monkeypatch, max_chars=1000)
    task = packet["task_context"]
    served = task["candidates"]
    assert 0 < len(served) < 3
    assert all(len(item["links"]) == 1 and "links_omitted" not in item for item in served)
    assert len(task["methods"]["items"]) == len(served)
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    assert packet["budget"]["used_chars"] <= packet["budget"]["limit_chars"]


def test_a_reason_is_built_only_for_a_connection_the_allocation_tries(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reason-building reads pages, so a tight packet builds about one reason per lead, not five."""
    leads = []
    for lead_index in range(3):
        targets = [_linked(vault, f"reference-{lead_index}-{index}") for index in range(5)]
        leads.append(_page(vault, f"alignment-visit-{lead_index}", body=(
            LEAD_BODY + "\n" + "\n".join(f"- [[{t.removesuffix('.md')}]]" for t in targets) + "\n"
        )))
    builds: list[str] = []
    real = working_set._connection_why

    def counted(*args, **kwargs):
        builds.append(kwargs["target_rel"])
        return real(*args, **kwargs)

    monkeypatch.setattr(working_set, "_connection_why", counted)
    task = _discover_packet(vault, monkeypatch, max_chars=1500)["task_context"]
    served = sum(len(lead.get("links", ())) for lead in task["candidates"])
    assert len(task["candidates"]) == len(leads) and 0 < served < 5 * len(leads)
    assert len(builds) <= served + len(leads)


def test_an_unreadable_reader_view_keeps_the_leads_and_reports_the_links_lane(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reason that cannot be read for the caller lists no link; the lead still serves and the gap is named."""
    target = _linked(vault, "calibration-report")
    lead = _page(vault, "alignment-visit", body=f"{LEAD_BODY}\n- [[{target.removesuffix('.md')}]]\n")

    def unreadable(*args, **kwargs):
        raise egress.ReaderViewUnavailable("the release plane could not decide a unit")

    monkeypatch.setattr(working_set, "_connection_why", unreadable)
    task = _discover(vault, monkeypatch)
    assert "links" not in _lead(task, lead)
    assert {"role": "task_context", "reason": "lane_failed"} in task["missing"]


def test_a_leads_own_method_is_never_cut_while_its_link_is_served(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Across tight allowances the lead's method outranks the lead's first link."""
    target = _linked(vault, "reference-card")
    _approved_method(vault, "alignment-visit", 0, (
        f"{LEAD_BODY}\n- [technique] Inspect the optical alignment. ^step\n- [[{target.removesuffix('.md')}]]\n"
    ))
    for max_chars in range(700, 1101, 50):
        task = _discover_packet(vault, monkeypatch, max_chars=max_chars)["task_context"]
        for lead in task["candidates"]:
            assert not (lead.get("links") and not task["methods"]["items"]), max_chars


def test_the_default_recall_budget_is_twenty_thousand_with_a_half_turn_slice(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A default request reports a 20,000-char limit; with map and task context populated the slice holds back half."""
    _page(vault, "alignment-visit", body=LEAD_BODY)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "on")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    packet = _activate(vault, turn=TURN)
    assert packet["budget"]["limit_chars"] == 20_000
    assert packet["map"]["items"] and packet["task_context"]["candidates"]
    assert context_views._slice_reserve(20_000) == int(20_000 * context_views.TURN_SLICE_SHARE) == 10_000


def test_an_inbound_reason_withholds_the_authoring_pages_origin_carrier(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unrestricted reader receives the inbound page's lede under that page's prose rules."""
    seed = _page(vault, "visit-capture", body=LEAD_BODY, folder="Knowledge Base/Sources/Articles")
    _page(vault, "visit-report", body=(
        "<!-- exomem-origin withheld-input-reference -->\n\nThe revised visit report.\n\n"
        f"- supersedes [[{seed.removesuffix('.md')}]]\n"
    ))
    catalogue = _built(vault)
    by_path = {entry.path: entry for entry in catalogue.task_entries() if entry.path}
    catalogue.close()
    _warm_resolver(monkeypatch)

    with request_scope(owner_principal(surface="library")):
        served = working_set.read_connections(vault, [seed], by_path=by_path, visible=None, per_seed=4)

    listed, _omitted = served[seed]
    inbound = next(connection for connection in listed if connection.direction == "inbound")
    assert "The revised visit report" in inbound.why
    assert "exomem-origin" not in inbound.why


def test_a_line_inside_an_origin_carrier_is_never_quoted_as_a_reason(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unrestricted reader's reason never quotes a line inside an origin carrier."""
    seed = _page(vault, "visit-capture", body=LEAD_BODY)
    _page(vault, "visit-report", body=(
        "The revised visit report.\n\n<!-- exomem-origin\n"
        f"confidential interview transcript about [[{seed.removesuffix('.md')}]]\n-->\n\n"
        f"- supersedes [[{seed.removesuffix('.md')}]]\n"
    ))
    catalogue = _built(vault)
    by_path = {entry.path: entry for entry in catalogue.task_entries() if entry.path}
    catalogue.close()
    _warm_resolver(monkeypatch)

    with request_scope(owner_principal(surface="library")):
        served = working_set.read_connections(vault, [seed], by_path=by_path, visible=None, per_seed=4)

    listed, _omitted = served[seed]
    reasons = " ".join(connection.why for connection in listed)
    assert "confidential interview transcript" not in reasons


def test_a_governed_caller_keeps_a_graph_pointer_without_a_quote(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even a full page release can require projection, so the pointer carries the relation alone."""
    seed = _page(vault, "visit-capture", body=LEAD_BODY)
    report = _page(vault, "visit-report", body=(
        f"The revised visit report.\n\n- supersedes [[{seed.removesuffix('.md')}]] after review\n"
    ))
    write_scope(vault, paths=report.removeprefix("Knowledge Base/"))
    write_rule(vault, ceiling=egress.LEVEL_FULL)
    _built(vault).close()
    _warm_resolver(monkeypatch)
    resolved = type("Anchor", (), {"status": "resolved", "path": seed, "ref": seed})()

    with request_scope(_external()):
        assert egress.release_level_for(vault, report) == egress.LEVEL_FULL
        reader = egress.reader_view(vault)
        items, _missing = working_set.run_lanes(
            vault, anchors=[resolved], roles=[{"id": "connections"}],
            registry=context_roles.load_roles(), visible=reader,
        )

    assert [(item.path, item.why) for item in items] == [(report, "supersedes (inbound)")]


def test_a_connection_to_an_ended_relation_is_a_pointer_marked_as_history(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = "Knowledge Base/Entities/People/Calibration Coordinator.md"
    former = _page(vault, "former-relative", body=UNRELATED)
    current = _page(vault, "current-relative", body=UNRELATED)
    _write(
        vault, seed,
        "---\ntype: entity\nentity_type: person\nstatus: active\n---\n\n# Calibration Coordinator\n\n" + LEAD_BODY
        + f"\n## Claim\n\n- id: former\n- relations: kin_of: [[{former.removesuffix('.md')}]]\n- until: 2020-06-30\n\n"
        "The coordinator was a relative of the former contact.\n"
        + f"\n## Claim\n\n- id: current\n- relations: kin_of: [[{current.removesuffix('.md')}]]\n\n"
        "The coordinator is a relative of the current contact.\n",
    )
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _warm_resolver(monkeypatch)

    with request_scope(owner_principal(surface="library")):
        packet = working_set_runtime.serve(
            vault, turn="Tell me about the Calibration Coordinator", anchor=seed, max_chars=6000,
        )

    pointers = {pointer["ref"]: pointer for pointer in packet["pointers"]}
    assert pointers[former]["history"] is True
    assert "history" not in pointers[current]


@pytest.fixture
def graph_reason_pages(vault: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    seed = "Knowledge Base/Entities/People/Calibration Coordinator.md"
    _write(
        vault, seed,
        "---\ntype: entity\nentity_type: person\nstatus: active\n---\n\n# Calibration Coordinator\n\n" + LEAD_BODY,
    )
    report = _page(vault, "visit-report", body=(
        f"The revised visit report.\n\n- supersedes [[{seed.removesuffix('.md')}]] after review\n"
    ))
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _warm_resolver(monkeypatch)
    return seed, report


def test_a_graph_reason_loses_its_quote_when_governance_takes_effect(
    vault: Path, graph_reason_pages: tuple[str, str],
) -> None:
    seed, report = graph_reason_pages
    turn = "Tell me about the Calibration Coordinator"

    def quote(packet):
        return next(pointer["why"] for pointer in packet["pointers"] if pointer["ref"] == report)

    with request_scope(owner_principal(surface="library")):
        cold = working_set_runtime.serve(vault, turn=turn, anchor=seed, max_chars=6000)
        assert quote(cold) == "supersedes (inbound): supersedes Calibration Coordinator after review"
        with egress.policy_module.request_policy_snapshot():
            assert egress.unrestricted_source_access(vault, purpose=None)
            write_scope(vault, paths=report.removeprefix("Knowledge Base/"))
            write_rule(vault, audience="owner", ceiling=egress.LEVEL_FULL)
            guarded = egress.guard_working_set(vault, cold, egress.AnnotatedHits(hits=[]))
        assert guarded is None
        governed = working_set_runtime.serve(vault, turn=turn, anchor=seed, max_chars=6000)
        assert quote(governed) == "supersedes (inbound)"


def test_a_policy_change_during_compile_leaves_the_unrestricted_cache_valid(
    vault: Path, graph_reason_pages: tuple[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed, report = graph_reason_pages
    turn = "Tell me about the Calibration Coordinator"
    compile_packet = working_set.compile_packet

    def enable_governance(*args, **kwargs):
        write_scope(vault, paths=report.removeprefix("Knowledge Base/"))
        write_rule(vault, audience="owner", ceiling=egress.LEVEL_FULL)
        return compile_packet(*args, **kwargs)

    with request_scope(owner_principal(surface="library")):
        with monkeypatch.context() as during_compile:
            during_compile.setattr(working_set, "compile_packet", enable_governance)
            working_set_runtime.serve(vault, turn=turn, anchor=seed, max_chars=6000)
        governance = vault / "Knowledge Base" / "_Governance"
        (governance / "rules" / "patterns-external.yaml").unlink()
        (governance / "scopes" / "patterns.yaml").unlink()
        restored = working_set_runtime.serve(vault, turn=turn, anchor=seed, max_chars=6000)

    quote = next(pointer["why"] for pointer in restored["pointers"] if pointer["ref"] == report)
    assert quote == "supersedes (inbound): supersedes Calibration Coordinator after review"
