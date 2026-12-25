"""The census `links` section counts a generated vault's links exactly.

The vault is invented. Every page, link and expected count below is listed in the fixture's comments.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from evermatter import doctor, epistemic_graph, link_health, prior_claims, relation_census
from evermatter.__main__ import main
from evermatter.governance.principal import library_scope

NOTES = "Knowledge Base/Notes"
PEOPLE = "Knowledge Base/Entities/People"
SOURCE = "Knowledge Base/Sources/Articles/source-one"


@pytest.fixture(autouse=True)
def _owner_view() -> Iterator[None]:
    """The census serves the whole vault to the owner-local caller, as the CLI and doctor bind it."""
    with library_scope():
        yield


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _note(title: str, body: str, frontmatter: str = "") -> str:
    return f"---\ntype: insight\n{frontmatter}---\n# {title}\n\n{body}\n"


@pytest.fixture
def linked_vault(tmp_path: Path) -> Path:
    """Nine pages. Resolved pairs: alpha to beta, gamma and the source; the source to beta; bob to ada; delta
    to gamma, by a short frontmatter link.

    alpha's other links: `[[Beta]]` and a frontmatter `[[beta]]` name the beta that an edge already joins, so
    they add nothing; `[[Dup]]` is ambiguous (two pages share the title); `[[Missing]]` and `[[Ghost]]` and
    the frontmatter `[[Nowhere]]` name no page; `[[gamma-alias]]` names an alias that does not resolve yet;
    a Records path has no graph node. delta also names beta by a plain value, which is no link, so the graph
    keeps a placeholder though one page carries that name. beta repeats `[[Missing]]` and `[[Ghost]]`.
    """
    vault = tmp_path / "vault"
    _write(
        vault,
        f"{NOTES}/alpha.md",
        _note(
            "Alpha",
            "See [[beta]] and [[Beta]] and [[beta#Nope]], also [[Dup]], [[Missing]], [[Missing#Head]], "
            "[[gamma-alias]] and [[Knowledge Base/Records/Orders/row-1]]. Self [[alpha]].\n\n"
            "## Relations\n\n- supports [[gamma]]\n- relates_to [[Ghost]]",
            f'related: ["[[beta]]", "[[Nowhere]]"]\nsources: ["[[{SOURCE}]]"]\n',
        ),
    )
    _write(vault, f"{NOTES}/beta.md", _note("Beta", "Plain. [[Missing]] and [[Ghost]]"))
    _write(vault, f"{NOTES}/gamma.md", _note("Gamma", "Plain.", "aliases: [gamma-alias]\n"))
    _write(vault, f"{NOTES}/a/dup.md", _note("Dup", "Plain."))
    _write(vault, f"{NOTES}/b/dup.md", _note("Dup", "Plain."))
    _write(vault, f"{NOTES}/delta.md", _note("Delta", "No body links.", 'related: ["[[gamma]]", "beta"]\n'))
    _write(
        vault,
        f"{SOURCE}.md",
        "---\ntype: source\ncaptured: 2026-01-01\n---\n# Source one\n\nSource text, see [[beta]].\n",
    )
    _write(
        vault,
        f"{PEOPLE}/ada-example.md",
        "---\ntype: entity\nentity_type: person\n---\n# Ada Example\n\nPlain.\n",
    )
    _write(
        vault,
        f"{PEOPLE}/bob-example.md",
        "---\ntype: entity\nentity_type: person\n---\n# Bob Example\n\nWorks with [[ada-example]].\n",
    )
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    return vault


def test_link_states_count_each_link_once(linked_vault: Path) -> None:
    result = relation_census.census(linked_vault)
    links = result["links"]

    assert links["link_pairs"] == {
        "total": 15,
        "resolved": 6,
        "resolved_by_alias": {
            "state": "unknown",
            "reason": "the stored edge does not record which resolution stage chose its target",
        },
        "ambiguous": 1,
        "forward_reference": 6,
        "unresolved": 2,
        "unresolved_reasons": {"page_not_reached": 1, "structured_layer": 1},
    }
    # The payload says what it counts: the unit and each state are defined beside the numbers.
    assert links["unit"].startswith("link pair:")
    assert set(links["states"]) == {"resolved", "ambiguous", "forward_reference", "unresolved"}
    assert isinstance(result["graph_generation"], int)
    assert links["forward_references"]["link_pairs"] == 6
    assert links["forward_references"]["distinct_spellings"] == 4


def test_writing_the_missing_page_moves_a_forward_reference_to_resolved(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _write(vault, f"{NOTES}/first.md", _note("First", "Waiting on [[Later]]."))
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()

    before = relation_census.census(vault)["links"]["link_pairs"]
    assert (before["total"], before["forward_reference"], before["resolved"]) == (1, 1, 0)

    _write(vault, f"{NOTES}/later.md", _note("Later", "Now written."))
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()

    after = relation_census.census(vault)["links"]["link_pairs"]
    assert (after["total"], after["forward_reference"], after["resolved"]) == (1, 0, 1)


def test_forward_references_group_by_spelling_in_keys_detail_only(linked_vault: Path) -> None:
    keys = relation_census.census(linked_vault, detail="keys")["links"]["forward_references"]
    counts = relation_census.census(linked_vault)["links"]

    assert keys["top"] == [
        {"spelling": "Ghost", "referrer_pages": 2},
        {"spelling": "Missing", "referrer_pages": 2},
        {"spelling": "Nowhere", "referrer_pages": 1},
        {"spelling": "gamma-alias", "referrer_pages": 1},
    ]
    # Counts detail names no vault content: no spelling reaches the section.
    assert counts["forward_references"]["top"] is None
    assert "Ghost" not in json.dumps(counts)


def test_page_classes_report_links_orphans_and_isolated_pages(linked_vault: Path) -> None:
    classes = relation_census.census(linked_vault)["links"]["page_classes"]

    compiled = classes["note_type_role"]["compiled"]
    assert compiled["pages"] == 6
    assert compiled["resolved_link_pairs"]["mean"] == 0.6667
    assert compiled["resolved_link_pairs"]["median"] == 0
    assert compiled["resolved_link_pairs"]["share_none"] == {"count": 4, "of": 6, "share": 0.6667}
    assert compiled["derived_link_pairs"]["share_none"]["count"] == 6
    # alpha, both dup pages and delta have no inbound edge; the dup pages have no edge at all.
    assert compiled["orphans"] == {"count": 4, "of": 6, "share": 0.6667}
    assert compiled["isolated"] == {"count": 2, "of": 6, "share": 0.3333}
    assert classes["note_type_role"]["entity"]["pages"] == 2
    assert classes["note_type_role"]["source"]["orphans"]["count"] == 0
    assert classes["anchor_kind"]["entity"]["pages"] == 2
    assert classes["tree"]["append_only"]["pages"] == 1
    assert classes["tree"]["other"]["pages"] == 8


def test_entity_pages_and_manifests_report_inbound_coverage(linked_vault: Path) -> None:
    links = relation_census.census(linked_vault)["links"]

    assert links["entity_pages"] == {
        "scope": "pages whose activation anchor kind is entity, the pages a turn resolves as entities",
        "pages": 2,
        "with_inbound": {"count": 1, "of": 2, "share": 0.5},
    }
    assert links["collection_manifests"]["manifests"] == 0
    assert links["collection_manifests"]["with_inbound"]["share"] is None


def test_entity_pages_are_the_pages_recall_can_start_from_not_every_entity_typed_page(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    _write(
        vault,
        f"{PEOPLE}/ada-example.md",
        "---\ntype: entity\nentity_type: person\n---\n# Ada Example\n",
    )
    # Typed as an entity but filed outside the Entities folder, where activation does not anchor it.
    _write(vault, f"{NOTES}/stray.md", "---\ntype: entity\nentity_type: person\n---\n# Stray\n")
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()

    links = relation_census.census(vault)["links"]

    assert links["page_classes"]["note_type_role"]["entity"]["pages"] == 2
    assert links["page_classes"]["anchor_kind"]["entity"]["pages"] == 1
    assert links["entity_pages"]["pages"] == 1


def test_an_edge_origin_no_writer_types_counts_as_derived() -> None:
    tally = link_health._Tally()
    no_claims = prior_claims.PriorClaims(Path("."), False, [])
    edges = [
        ("p.md", "file:q.md", "wikilink", "q"),
        ("p.md", "file:q.md", "mention", None),
        ("p.md", "file:r.md", "mention", None),
    ]

    tally.add_source(
        Path("."), "p.md", edges, [], {"p.md", "q.md", "r.md"}, link_health._Matches({}, {}, {}, no_claims)
    )

    # Two target pages; q is joined by a written and a derived edge, r by a derived edge only.
    assert tally.outbound["p.md"] == [2, 1, 2]
    assert tally.inbound == {"q.md", "r.md"}


def test_a_name_mention_is_no_link_spelling_and_names_no_withheld_page(tmp_path: Path) -> None:
    """A derived name mention joins its pages but is no link the page wrote: an alias-spelled mention is no
    forward reference, and a mention of a withheld Entity puts no path of that Entity in the section."""
    vault = tmp_path / "vault"
    orgs = "Knowledge Base/Entities/Organizations"
    entity = "---\ntype: entity\nentity_type: organization\nstatus: active\n{extra}---\n# {title}\n\nPlain.\n"
    _write(
        vault,
        f"{orgs}/Flint Registry.md",
        entity.format(title="Flint Registry", extra="aliases: [Flint Catalogue]\n"),
    )
    _write(vault, f"{orgs}/Hidden Works.md", entity.format(title="Hidden Works", extra=""))
    _write(
        vault,
        f"{NOTES}/tide.md",
        _note("Tide", "The Flint Catalogue logged the tide. Hidden Works shipped."),
    )
    _write(vault, f"{NOTES}/wait.md", _note("Wait", "Waiting on [[Missing Page]]."))
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    withheld = f"{orgs}/Hidden Works.md"

    whole = relation_census.census(vault, keep=None, detail="keys")["links"]
    partial = relation_census.census(vault, keep=lambda path: path != withheld, detail="keys")[
        "links"
    ]

    assert [row["spelling"] for row in whole["forward_references"]["top"]] == ["Missing Page"]
    assert whole["link_pairs"]["forward_reference"] == 1
    # The mentions still join the note to both Entities, as derived pairs.
    assert whole["link_pairs"]["resolved"] == 2
    assert [row["spelling"] for row in partial["forward_references"]["top"]] == ["Missing Page"]
    assert "entities/organizations/hidden works" not in json.dumps(partial).lower()


def test_cli_prints_the_links_section(
    linked_vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("EVERMATTER_REST_API_KEY", raising=False)

    assert main(["relations", "census", "--vault", str(linked_vault)]) == 0
    text = capsys.readouterr().out
    assert "Link health (graph generation" in text
    assert (
        "15 link pairs, 6 resolved, 1 ambiguous, 6 forward references (4 distinct spellings), 2 unresolved."
        in text
    )
    assert "role compiled: 6 pages" in text
    assert "entity pages with an inbound link: 1 of 2" in text

    assert main(["relations", "census", "--json", "--vault", str(linked_vault)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["links"]["link_pairs"]["resolved"] == 6


def test_doctor_reports_the_link_counts(linked_vault: Path) -> None:
    check = doctor._check_relation_census(linked_vault)

    assert check.details["link_pairs"] == {
        "total": 15,
        "resolved": 6,
        "ambiguous": 1,
        "forward_reference": 6,
        "unresolved": 2,
    }
