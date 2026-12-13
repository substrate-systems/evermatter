"""A plain link between two entity pages is refused (`type-relations-between-entities`).

A write that adds `links_to` as a relation between two entities stops before it commits and gets
a ranked menu and no plain link. Entity creation, which takes no review, saves the entity without
the edge and hands the agent the same menu as its next action. A plain link stays writable from a
note, in prose, and on a page that already held one. Cases go through the public tools over an
initialized vault; the restricted-writer and registry cases call the same code in process.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from test_relation_endpoints import _entity, _page_path, _save_extension, _served
from test_relation_generator_options import _accept_requesting, _rebuild

from evermatter import (
    curation,
    entity_types,
    epistemic_graph,
    link,
    relation_barrier,
    relation_endpoints,
    relation_options,
    relation_registry,
    semantic_contract,
    semantic_language_registry,
)

CODE = "UNTYPED_ENTITY_RELATION_REFUSED"
# The menu for two people: the first eight named person relations, in the order the core pack lists
# them. The rest (`manages`, `reports_to`, `supplies`, and the fallback `knows`) are on the full list.
PERSON_RELATIONS = [
    "kin_of",
    "spouse_of",
    "partner_of",
    "friend_of",
    "colleague_of",
    "parent_of",
    "child_of",
    "sibling_of",
]


def _target(entity: dict) -> str:
    return _page_path(entity).removesuffix(".md")


def _page(vault: Path, path: str) -> str:
    return (vault / path).read_text(encoding="utf-8")


def _edit(call, path: str, old: str, new: str, **extra) -> dict:
    return call(
        "edit_note",
        {
            "path": path,
            "why": "record how the two relate",
            "operation": {"kind": "replace_string", "old_string": old, "new_string": new},
            **extra,
        },
    )


def test_a_connection_between_two_people_is_left_out_when_obsidian_opens_the_knowledge_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches judging entity pages on rendered targets, which this layout makes KB-relative: the
    connection would be written as a prose link to the other person."""
    vault, call = _served(tmp_path, monkeypatch)
    (vault / "Knowledge Base" / ".obsidian").mkdir(exist_ok=True)
    ben = _target(_entity(call, "person", "Ben Quay"))

    saved = _entity(call, "person", "Cy Dock", connections=[f"[[{ben}]]"])

    assert "error" not in saved, saved
    assert "Ben Quay" not in _page(vault, _page_path(saved))
    assert [edge["relation"] for edge in saved["diagnostics"]["relations_left_out"]] == ["links_to"]


def test_a_bare_connection_between_two_people_is_left_out_with_the_person_relations_as_next_action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    ben = _target(_entity(call, "person", "Ben Quay"))

    saved = _entity(call, "person", "Cy Dock", connections=[f"[[{ben}]]"])

    assert "error" not in saved, saved
    page = _page(vault, _page_path(saved))
    assert "Ben Quay" not in page
    assert "saved without its link to Ben Quay" in saved["user_summary"]
    [edge] = saved["diagnostics"]["relations_left_out"]
    assert edge["options"] == PERSON_RELATIONS
    next_action = saved["next_action"]
    assert "edit_note on Cy Dock" in next_action
    assert f"For [[{ben}]]: {', '.join(PERSON_RELATIONS)}." in next_action
    assert "`owner_page`" in next_action
    # The full list holds the weak `knows`, which an edit adds only from a reviewed preview.
    assert "knows" in next_action and "`review_token`" in next_action
    assert "links_to" not in next_action
    assert "prose link" not in next_action

    committed = _entity(call, "person", "Dee Rook", relations=[{"kind": "friend_of", "target": ben}])

    assert "error" not in committed, committed
    page = _page(vault, _page_path(committed))
    assert f"- friend_of [[{ben}]]" in page
    assert "links_to" not in page


def test_an_edit_that_adds_a_plain_link_between_two_people_is_refused_and_leaves_the_page_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    ben = _target(_entity(call, "person", "Ben Quay"))
    dee = _target(_entity(call, "person", "Dee Rook"))
    cy = _page_path(
        _entity(call, "person", "Cy Dock", relations=[{"kind": "friend_of", "target": ben}])
    )
    before = _page(vault, cy)

    refused = _edit(
        call, cy, f"- friend_of [[{ben}]]", f"- friend_of [[{ben}]]\n- links_to [[{dee}]]"
    )

    assert refused["error"]["code"] == CODE, refused
    assert _page(vault, cy) == before
    # Between two people only the pair's menu qualifies, so the message names its top relations.
    assert all(key in refused["error"]["message"] for key in PERSON_RELATIONS[:5])


def test_a_preview_of_the_creation_writes_nothing_and_names_the_edge_a_save_leaves_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    ben = _target(_entity(call, "person", "Ben Quay"))

    preview = link.link(
        vault,
        entity_type="person",
        name="Cy Dock",
        summary="Cy Dock is an invented entity for the preview check.",
        connections=[f"[[{ben}]]"],
        validate_only=True,
    ).as_dict()

    assert not (vault / "Knowledge Base/Entities/People/Cy Dock.md").exists()
    assert preview["outcome"] == "A save would leave out its link to Ben Quay"
    assert [(edge["relation"], edge["title"]) for edge in preview["relations_left_out"]] == [
        ("links_to", "Ben Quay")
    ]


def test_a_curation_step_shows_the_left_out_edge_and_applies_the_entity_without_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    ben = _target(_entity(call, "person", "Ben Quay"))
    plan = {
        "version": 1,
        "title": "Entity with a refused edge",
        "steps": [
            {
                "step_id": "entity",
                "kind": "create-entity",
                "args": {
                    "entity_type": "person",
                    "name": "Cy Dock",
                    "summary": "Cy Dock is an invented entity for the plan check.",
                    "relations": [{"kind": "relates_to", "target": ben}],
                },
            }
        ],
    }

    proposed = curation.propose(vault, plan)
    preview = curation.preview(vault, run_id=proposed["run_id"])

    warning = "Step entity: A save would leave out its link to Ben Quay."
    assert proposed["warnings"] == preview["warnings"] == [warning]
    [binding] = preview["binding_manifest"]
    [edge] = binding["prepared"]["relations_left_out"]
    assert edge["relation"] == "relates_to"
    assert edge["options"] == PERSON_RELATIONS
    assert not (vault / "Knowledge Base/Entities/People/Cy Dock.md").exists()

    applied = curation.apply(
        vault,
        run_id=proposed["run_id"],
        plan_id=proposed["plan_id"],
        expected_plan_fingerprint=proposed["plan_fingerprint"],
        why="Approved exact plan.",
    )

    assert "Ben Quay" not in _page(vault, applied["step"]["path"])


def test_a_bare_connection_between_two_entities_of_any_type_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    # Few relations are made for two concepts, and the plain link is still left out there: the
    # writer names a relation, proposes one, or leaves the edge out.
    ledger = _target(_entity(call, "concept", "Tidal Ledger"))
    works = _target(_entity(call, "organization", "Quay Works"))

    concepts = _entity(call, "concept", "Ebb Register", connections=[f"[[{ledger}]]"])
    employment = _entity(call, "person", "Cy Dock", connections=[f"[[{works}]]"])

    assert "Tidal Ledger" not in _page(vault, _page_path(concepts))
    assert "Quay Works" not in _page(vault, _page_path(employment))
    [edge] = employment["diagnostics"]["relations_left_out"]
    assert "works_at" in edge["options"]
    assert "links_to" not in edge["options"]

    # A page that keeps a typed edge to the target is not left without a link to it: the
    # outcome names the relations left out, and the next action names the target once.
    typed = _entity(
        call,
        "person",
        "Dee Dock",
        relations=[{"kind": "works_at", "target": works}, {"kind": "relates_to", "target": works}],
        connections=[f"[[{works}]]"],
    )

    assert f"- works_at [[{works}]]" in _page(vault, _page_path(typed))
    assert "relates_to and links_to relations to Quay Works" in typed["user_summary"]
    assert "link to Quay Works" not in typed["user_summary"]
    assert typed["next_action"].count(f"For [[{works}]]") == 1


def test_entity_creation_leaves_a_plain_link_item_between_two_people_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    ben = _target(_entity(call, "person", "Ben Quay"))

    saved = _entity(call, "person", "Cy Dock", relations=[{"kind": "links_to", "target": ben}])

    assert "error" not in saved, saved
    assert "Ben Quay" not in _page(vault, _page_path(saved))
    assert "saved without its link to Ben Quay" in saved["user_summary"]


def test_a_prose_link_from_a_note_to_a_person_and_between_people_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    ben = _target(_entity(call, "person", "Ben Quay"))
    captured = call(
        "capture_source",
        {
            "title": "Dock source",
            "source_kind": "session",
            "content": "Ben spoke.",
            "response_detail": "full",
        },
    )
    note = call(
        "create_note",
        {
            "title": "Dock talk",
            "note_type": "insight",
            "content": f"## Observations\n\n- [fact] Ben spoke.\n\nSee [[{ben}]] for who he is.\n",
            "sources": [f"{_page_path(captured)}#Capture"],
            "response_detail": "full",
        },
    )
    assert "error" not in note, note

    cy = _page_path(_entity(call, "person", "Cy Dock"))
    summary = "Cy Dock is an invented entity for the endpoint check."
    edited = _edit(call, cy, summary, f"{summary} Cy met [[{ben}]] at the quay.")

    assert "error" not in edited, edited
    assert f"Cy met [[{ben}]]" in _page(vault, cy)


def test_an_edit_that_leaves_a_legacy_plain_link_between_people_alone_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    ben = _target(_entity(call, "person", "Ben Quay"))
    cy = _page_path(
        _entity(call, "person", "Cy Dock", relations=[{"kind": "friend_of", "target": ben}])
    )
    # A plain link written before the barrier existed.
    legacy = _page(vault, cy).replace(f"- friend_of [[{ben}]]", f"- links_to [[{ben}]]")
    (vault / cy).write_text(legacy, encoding="utf-8")

    summary = "Cy Dock is an invented entity for the endpoint check."
    edited = _edit(call, cy, summary, f"{summary} Cy works the night shift.")

    assert "error" not in edited, edited
    assert f"- links_to [[{ben}]]" in _page(vault, cy)


def test_a_generic_relation_between_two_people_is_left_out_with_no_plain_link_offered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    ben = _target(_entity(call, "person", "Ben Quay"))

    saved = _entity(call, "person", "Cy Dock", relations=[{"kind": "relates_to", "target": ben}])

    assert "Ben Quay" not in _page(vault, _page_path(saved))
    [edge] = saved["diagnostics"]["relations_left_out"]
    assert "links_to" not in edge["options"]
    assert "prose link" not in saved["next_action"]


@pytest.mark.parametrize(
    ("relation", "code"),
    [
        ("links_to", CODE),
        ("relates_to", "GENERIC_RELATION_REFUSED"),
    ],
)
def test_a_refusal_on_a_person_page_sends_the_owner_relation_to_the_owner_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relation: str, code: str
) -> None:
    """Catches the old remediation, which told a writer to keep how a person relates to the user only
    in `relationship`: no typed edge reached the graph, so "my friends" found nobody."""
    vault, call = _served(tmp_path, monkeypatch)
    ben = _target(_entity(call, "person", "Ben Quay"))
    cy = _page_path(_entity(call, "person", "Cy Dock"))
    summary = "Cy Dock is an invented entity for the endpoint check."

    refused = _edit(
        call,
        cy,
        summary,
        f"{summary}\n\n## Relations\n\n- {relation} [[{ben}]]",
        response_detail="full",
    )

    assert refused["error"]["code"] == code, refused
    remediation = refused["diagnostics"]["error"]["remediation"]
    assert "`owner_page`" in remediation
    assert "pointing at the owner's page" in remediation
    assert "`relationship` field" in remediation
    assert "instead" not in remediation


def test_a_withheld_person_target_gives_the_result_of_an_absent_one(tmp_path: Path) -> None:
    """Whether a target exists never leaks: a page the writer cannot see reads as an absent one."""

    def person(path: str, title: str, body: str = "") -> semantic_contract.SemanticPageState:
        source = (
            f"---\ntitle: {title}\ntype: entity\nentity_type: person\nstatus: active\n---\n\n"
            f"## Observations\n\n- [fact] {title} exists.\n{body}"
        )
        return semantic_contract.build_page_state(
            tmp_path,
            path,
            source,
            relation_registry=relation_registry.core_registry(),
            language_registry=semantic_language_registry.core_registry(),
            review_fingerprint="review-v1",
        )

    def corpus(*states):
        return semantic_contract.SemanticCorpusContext.from_states(
            tmp_path,
            states,
            registry=relation_registry.core_registry(),
            identity_census=semantic_contract.StableIdentityCensus(
                tuple(semantic_contract.StableIdentityEntry(state.path, None) for state in states)
            ),
        )

    ben = person("Knowledge Base/Entities/People/ben-quay.md", "Ben Quay")
    cy = person(
        "Knowledge Base/Entities/People/cy-dock.md",
        "Cy Dock",
        "\n## Relations\n\n- links_to [[Knowledge Base/Entities/People/ben-quay]]\n",
    )

    def result(*, others, may_see_target: bool):
        after = replace(
            corpus(cy, *others), writer_visibility=lambda path: may_see_target or path != ben.path
        )
        verdict = relation_barrier.evaluate(
            cy, after, prior=None, prior_corpus=corpus(*others), operation="create"
        )
        return None if verdict.refusal is None else verdict.refusal.code

    assert result(others=(ben,), may_see_target=True) == CODE
    assert result(others=(ben,), may_see_target=False) == result(others=(), may_see_target=False)


def test_the_plain_link_predicate_refuses_every_pair_of_resolved_pages() -> None:
    entity = relation_endpoints.PageKind(relation_endpoints.ENTITY_ROLE, "concept")
    note = relation_endpoints.PageKind("compiled")

    assert relation_options.plain_link_allowed(note, note) is False
    assert relation_options.plain_link_allowed(note, entity) is False
    assert relation_options.plain_link_allowed(entity, note) is False
    assert relation_options.plain_link_allowed(entity, entity) is False
    # A target the writer cannot resolve, absent or withheld, keeps the plain link.
    assert relation_options.plain_link_allowed(entity, None) is True
    assert relation_options.plain_link_allowed(None, None) is True


def test_a_saved_alias_that_shadows_a_person_relation_keeps_its_binding_and_the_menu_spells_the_core_one(
    tmp_path: Path,
) -> None:
    schema = tmp_path / "Knowledge Base" / "_Schema"
    schema.mkdir(parents=True)
    (schema / "relation-registry.yaml").write_text(
        "schema_version: 1\nextensions:\n  vault.partner_of:\n    parent: relates_to\n"
        "    description: A romantic partnership recorded before the core relation existed.\n"
        "    aliases: [partner_of]\n    direction: symmetric\n",
        encoding="utf-8",
    )
    registry = relation_registry.load_registry(tmp_path)
    types = entity_types.core_registry()
    person = relation_endpoints.page_kind(relation_endpoints.ENTITY_ROLE, "person", types)

    assert registry.resolve("partner_of").canonical == "vault.partner_of"
    assert any(finding["code"] == "core_shadowed" for finding in registry.findings)
    options = {
        option["key"]: option
        for option in relation_options.ranked_options(registry, person, person, types)
    }
    assert options["partner_of"]["write"] == "core.partner_of"
    assert registry.resolve(options["partner_of"]["write"]).canonical == "partner_of"
    assert "write" not in options["friend_of"]


def test_a_prose_link_between_two_people_is_accepted_only_as_a_named_relation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    # Build the graph first, as the queue tests do, so later writes sync it and never rebuild it.
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    ben = _target(_entity(call, "person", "Ben Quay"))
    cy = _page_path(_entity(call, "person", "Cy Dock"))
    summary = "Cy Dock is an invented entity for the endpoint check."
    # The prose link is written on disk, as an editor would, and the graph then reads it.
    (vault / cy).write_text(
        _page(vault, cy).replace(summary, f"{summary} Cy met [[{ben}]] at the quay."),
        encoding="utf-8",
    )
    _rebuild(vault, monkeypatch)
    queue = call("review_memory", {"mode": "relation-queue"})
    [(group, item)] = [
        (group, item)
        for group in queue["groups"]
        for item in group["items"]
        if (item["from"], item["method"]) == (cy, "wikilink")
    ]
    before = _page(vault, cy)

    refused = _accept_requesting(call, group, item, None)

    assert refused["error"]["code"] == "RELATION_CHOICE_REQUIRED", refused
    assert refused["error"]["candidates"] == PERSON_RELATIONS[:5]
    assert _page(vault, cy) == before

    accepted = _accept_requesting(call, group, item, "friend_of")

    assert "error" not in accepted, accepted
    assert f"- friend_of [[{ben}]]" in _page(vault, cy)


def test_weak_relations_are_the_last_options_however_often_the_vault_writes_them() -> None:
    registry = relation_registry.core_registry()
    types = entity_types.core_registry()
    person = relation_endpoints.page_kind(relation_endpoints.ENTITY_ROLE, "person", types)
    note = relation_endpoints.PageKind("compiled")
    usage = {"knows": 9, "mentions": 9}

    menu = relation_options.ranked_options(registry, person, person, types, usage=usage)
    for subject, target in ((person, person), (note, note), (note, person)):
        full = [
            option["key"]
            for option in relation_options.ranked_options(
                registry, subject, target, types, usage=usage, limit=100
            )
        ]
        # `mentions` admits every pair, so it ranks last on every menu; `knows` precedes it for two people.
        assert full[-1] == "mentions", (subject, target, full[-3:])
    assert not {"knows", "mentions"} & {option["key"] for option in menu}
    two_people = [
        option["key"]
        for option in relation_options.ranked_options(registry, person, person, types, limit=100)
    ]
    assert two_people[-2:] == ["knows", "mentions"]


def test_a_vault_extension_of_a_weak_relation_ranks_with_the_specific_relations(tmp_path: Path) -> None:
    """Catches an extension of `knows` that inherits its parent's last place on every menu."""
    path = relation_registry.extension_registry_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(
        "schema_version: 1\nextensions:\n"
        "  vault.acquainted_with: {parent: knows, description: Has worked beside}\n",
        encoding="utf-8",
    )
    registry = relation_registry.load_registry(tmp_path)
    types = entity_types.core_registry()
    person = relation_endpoints.page_kind(relation_endpoints.ENTITY_ROLE, "person", types)

    keys = [
        option["key"]
        for option in relation_options.ranked_options(registry, person, person, types, limit=100)
    ]

    assert keys[-2:] == ["knows", "mentions"]
    assert keys.index("vault.acquainted_with") < keys.index("knows")


def test_two_things_get_a_relation_for_things_first_and_no_default_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a menu for two things that leads with claim relations, or a retry route that hands
    a lazy writer `supports` as the default edge."""
    vault, call = _served(tmp_path, monkeypatch)
    gear = {
        "label": "Gear",
        "guidance": "A piece of kit the user owns.",
        "attributes": {"folder": "Gear"},
    }
    saved = _save_extension(call, "gear", gear, subject="entity-types")
    assert saved["diagnostics"]["operational"]["state"] == "committed", saved
    lens = _target(_entity(call, "gear", "Wide Lens"))

    saved = _entity(call, "gear", "Field Recorder", connections=[f"[[{lens}]]"])

    [edge] = saved["diagnostics"]["relations_left_out"]
    assert edge["options"][0] == "compatible_with"
    assert "`- <key> [[<target>]]`" in saved["next_action"]


def test_an_affiliation_saved_as_text_tells_the_agent_it_links_to_no_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a receipt that says only "Saved" for a person created with `affiliation`: the text
    names no page and adds no edge, yet the agent told the user it had linked the two."""
    vault, call = _served(tmp_path, monkeypatch)

    saved = _entity(call, "person", "Ada Quay", affiliation="Quay Lantern Works")

    assert "error" not in saved, saved
    assert "affiliation: Quay Lantern Works" in _page(vault, _page_path(saved))
    assert "Its affiliation is saved as text and not as a link to a page" in saved["user_summary"]
    next_action = saved["next_action"]
    assert "edit_note on Ada Quay and add `- <key> [[<target>]]` under `## Relations`" in next_action
    assert "relations" in next_action and "inspect" in next_action


def test_an_affiliation_saved_beside_a_relation_does_not_say_the_page_is_unlinked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a receipt that tells the agent a person is linked to nothing while the same call saved
    the typed relation to the organization the affiliation names."""
    vault, call = _served(tmp_path, monkeypatch)
    works = _entity(call, "organization", "Quay Lantern Works")
    assert "error" not in works, works

    saved = _entity(
        call, "person", "Ben Quay", affiliation="Quay Lantern Works",
        relations=[{"kind": "affiliated_with", "target": _page_path(works)}],
    )

    assert "error" not in saved, saved
    assert "affiliated_with [[" in _page(vault, _page_path(saved))
    assert "not as a link to a page" not in saved["user_summary"]
    assert "Its affiliation is saved as text; only its relations link to pages" in saved["user_summary"]
    assert "If no relation under `## Relations` already links the page the text names" in saved["next_action"]

