"""A weak relation commits only from a reviewed preview (`name-every-relation`).

`knows` and `mentions` carry the registry's `fallback` behaviour: they say the least that could be
true. A write that adds one is refused until the agent has previewed that exact write and sends
the preview's `review_token` as `review`. Every case goes through the public tools over an
initialized vault, as a connected agent calls them.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_generic_relation_barrier import _anchored, _page, _source, _target
from test_relation_endpoints import _entity, _extension, _page_path, _save_extension, _served
from test_relation_generator_options import (
    _accept_as,
    _decided_choice,
    _person_and_organization,
    _shared_source_item,
)

from evermatter import (
    commands,
    edit,
    entity_types,
    relation_endpoints,
    relation_options,
    relation_registry,
)

CODE = "FALLBACK_RELATION_NEEDS_REVIEW"


SUMMARY = "Cy Dock is an invented entity for the endpoint check."


def _two_people(call) -> tuple[str, str]:
    """The page of a new person and the link target of another."""
    ben = _target(_entity(call, "person", "Ben Quay"))
    cy = _page_path(_entity(call, "person", "Cy Dock"))
    return cy, ben


def _edit(call, page: str, new_text: str, **extra) -> dict:
    """An `edit_note` call as an agent sends it, replacing the summary line of the page."""
    return call(
        "edit_note",
        {
            "note": page,
            "why": "record how the two relate",
            "action": "replace_text",
            "old_text": SUMMARY,
            "new_text": new_text,
            "detail": "full",
            **extra,
        },
    )


def _add_knows(call, page: str, ben: str, relation: str = "knows", **extra) -> dict:
    return _edit(call, page, f"{SUMMARY}\n\n## Relations\n\n- {relation} [[{ben}]]", **extra)


def _note(call, source: str, *rows: str, **extra) -> dict:
    """A `create_note` call as an agent sends it."""
    relations = "".join(f"- {row}\n" for row in rows)
    return call(
        "create_note",
        {
            "title": "Crane",
            "type": "insight",
            "content": f"## Observations\n\n- [fact] Crane was settled.\n\n## Relations\n\n{relations}",
            "sources": [source],
            "detail": "full",
            **extra,
        },
    )


def test_a_weak_relation_added_by_an_edit_is_refused_with_the_menu_and_the_preview_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    cy, ben = _two_people(call)
    before = _page(vault, cy)

    refused = _add_knows(call, cy, ben)

    assert refused["error"]["code"] == CODE, refused
    error = refused["diagnostics"]["error"]
    [weak] = error["weak_relations"]
    assert (weak["relation"], weak["target"]) == ("knows", ben)
    # The menu names the relations that could replace the weak one, and not the weak one itself.
    assert "friend_of" in [option["key"] for option in weak["options"]]
    assert "knows" not in [option["key"] for option in weak["options"]]
    assert set(error["routes"]) == {"specific", "propose", "preview"}
    assert _page(vault, cy) == before


def test_a_weak_relation_added_by_an_edit_commits_from_its_own_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    cy, ben = _two_people(call)

    preview = _add_knows(call, cy, ben, preview=True)
    assert "error" not in preview, preview
    assert preview["semantic"]["weak_relations"][0]["relation"] == "knows"
    committed = _add_knows(call, cy, ben, review=preview["semantic"]["review_token"])

    assert "error" not in committed, committed
    assert f"- knows [[{ben}]]" in _page(vault, cy)


def test_the_preview_of_another_edit_does_not_review_a_weak_relation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a check that only asks whether a token is present: the token binds the exact change."""
    vault, call = _served(tmp_path, monkeypatch)
    cy, ben = _two_people(call)
    elsewhere = _edit(call, cy, f"{SUMMARY} Cy works the night shift.", preview=True)
    before = _page(vault, cy)

    refused = _add_knows(call, cy, ben, review=elsewhere["semantic"]["transition_token"])

    assert refused["error"]["code"] == "LIFECYCLE_TRANSITION_MISMATCH", refused
    assert _page(vault, cy) == before


def test_a_weak_relation_in_a_new_note_is_refused_then_commits_from_its_own_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call, anchor = _anchored(tmp_path, monkeypatch)
    source = _source(call, "Crane")
    row = f"mentions [[{anchor}]]"

    refused = _note(call, source, row)
    assert refused["error"]["code"] == CODE, refused
    assert not (vault / "Knowledge Base/Notes/Insights/Crane.md").exists()

    preview = _note(call, source, row, preview=True)
    assert "error" not in preview, preview
    assert preview["weak_relations"][0]["relation"] == "mentions"
    committed = _note(call, source, row, review=preview["review_token"])

    assert "error" not in committed, committed
    assert f"- mentions [[{anchor}]]" in _page(vault, _page_path(committed))


def test_a_weak_relation_between_two_notes_also_offers_the_prose_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a refusal that leaves a lazy writer only the preview: with no stated relation, prose is the way out."""
    vault, call, anchor = _anchored(tmp_path, monkeypatch)
    source = _source(call, "Crane")

    refused = _note(call, source, f"mentions [[{anchor}]]")

    assert refused["error"]["code"] == CODE, refused
    error = refused["diagnostics"]["error"]
    assert set(error["routes"]) == {"specific", "propose", "preview", "prose_link"}
    assert "prose link" in error["remediation"]
    preview = _note(call, source, f"mentions [[{anchor}]]", preview=True)
    assert "prose link" in preview["next_action"]


def test_a_weak_relation_between_two_entities_offers_no_prose_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    cy, ben = _two_people(call)

    refused = _add_knows(call, cy, ben)

    error = refused["diagnostics"]["error"]
    assert "prose_link" not in error["routes"]
    assert "prose link" not in error["remediation"]


def test_the_preview_of_another_draft_does_not_review_a_weak_relation_in_a_new_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a check that only asks whether a token is present: the token binds the exact draft."""
    vault, call, anchor = _anchored(tmp_path, monkeypatch)
    source = _source(call, "Crane")
    other = _note(call, source, f"mentions [[{anchor}]]", preview=True)

    refused = _note(
        call, source, f"mentions [[{anchor}]]", f"extends [[{anchor}]]", review=other["review_token"]
    )

    assert refused["error"]["code"] == CODE, refused
    assert not (vault / "Knowledge Base/Notes/Insights/Crane.md").exists()


def test_a_vault_extension_of_a_weak_relation_commits_without_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An extension names a more specific meaning than `knows`, so it takes neither weak-relation step."""
    vault, call = _served(tmp_path, monkeypatch)
    proposal = call("schema_memory", {
        "subject": "relations", "operation": "propose",
        "proposal": {"upsert": {"vault.acquainted_with": _extension("knows")}},
    })
    [entry] = proposal["entries"]
    assert "behaviours" not in entry["inherited"]

    saved = _save_extension(call, "vault.acquainted_with", _extension("knows"))
    assert saved["diagnostics"]["operational"]["state"] == "committed", saved
    cy, ben = _two_people(call)

    assert _add_knows(call, cy, ben)["error"]["code"] == CODE

    committed = _add_knows(call, cy, ben, "vault.acquainted_with")

    assert "error" not in committed, committed
    assert f"- vault.acquainted_with [[{ben}]]" in _page(vault, cy)


def test_a_vault_relation_that_declares_fallback_ranks_last_and_needs_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    proposal = call("schema_memory", {
        "subject": "relations",
        "operation": "propose-relation",
        "proposal": {
            "requested_label": "heard_of", "parent": "knows", "direction": "directed",
            "description": "Has heard of another person.", "behaviours": ["fallback"],
        },
    })
    assert proposal["valid"] is True, proposal
    saved = call("schema_memory", {
        "subject": "relations", "operation": "save-relations", "proposal": proposal["delta"],
        "expected_hash": proposal["expected_hash"], "why": "record an indirect acquaintance",
    })
    assert "error" not in saved, saved

    key = "vault.heard_of"
    registry = relation_registry.load_registry(vault)
    types = entity_types.core_registry()
    person = relation_endpoints.page_kind(relation_endpoints.ENTITY_ROLE, "person", types)
    menu = relation_options.ranked_options(registry, person, person, types, usage={key: 100}, limit=100)
    assert {item["key"] for item in menu[-3:]} == {key, "knows", "mentions"}

    cy, ben = _two_people(call)
    refused = _add_knows(call, cy, ben, key)
    assert refused["error"]["code"] == CODE, refused
    preview = _add_knows(call, cy, ben, key, preview=True)
    committed = _add_knows(call, cy, ben, key, review=preview["semantic"]["review_token"])
    assert "error" not in committed, committed
    assert f"- {key} [[{ben}]]" in _page(vault, cy)


def test_a_successor_with_a_weak_relation_is_refused_with_the_edit_note_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call, anchor = _anchored(tmp_path, monkeypatch)
    source = _source(call, "Crane")
    old = _page_path(_note(call, source, f"supports [[{anchor}]]"))

    refused = call(
        "supersede_note",
        {
            "old_path": old,
            "why": "revise the crane note",
            "title": "Crane revised",
            "note_type": "insight",
            "content": "## Observations\n\n- [fact] Crane was revised.\n\n## Relations\n\n"
            f"- mentions [[{anchor}]]\n",
            "sources": [source],
            "response_detail": "full",
        },
    )

    assert refused["error"]["code"] == CODE, refused
    routes = refused["diagnostics"]["error"]["routes"]
    assert set(routes) == {"specific", "propose", "add_later", "prose_link"}
    assert "edit_note" in routes["add_later"]["do"]


def test_an_appended_weak_relation_is_refused_with_the_edit_note_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a file append that takes a weak relation, or refuses it with a route it cannot use."""
    vault, call = _served(tmp_path, monkeypatch)
    cy, ben = _two_people(call)
    before = _page(vault, cy)

    refused = call(
        "manage_memory_file",
        {
            "operation": "append",
            "path": cy,
            "content": f"\n## Relations\n\n- knows [[{ben}]]\n",
            "allow_curated": True,
            "response_detail": "full",
        },
    )

    assert refused["error"]["code"] == CODE, refused
    routes = refused["diagnostics"]["error"]["routes"]
    assert "edit_note" in routes["add_later"]["do"]
    assert "preview" not in routes
    assert _page(vault, cy) == before


def test_a_created_file_with_a_weak_relation_is_refused_with_the_edit_note_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a file create that sends the agent to a preview it cannot follow: `manage_memory`
    takes no `review` and no draft hash for a file."""
    vault, call = _served(tmp_path, monkeypatch)
    _cy, ben = _two_people(call)
    page = "Knowledge Base/Notes/Insights/crane-file.md"

    refused = call(
        "manage_memory_file",
        {
            "operation": "create",
            "path": page,
            "content": "---\ntype: insight\ntitle: Crane file\nstatus: active\n---\n\n# Crane file\n"
            f"\n## Relations\n\n- mentions [[{ben}]]\n",
            "response_detail": "full",
        },
    )

    assert refused["error"]["code"] == CODE, refused
    routes = refused["diagnostics"]["error"]["routes"]
    assert "edit_note" in routes["add_later"]["do"]
    assert "preview" not in routes
    assert not (vault / page).exists()


def test_an_entity_with_a_weak_relation_is_created_without_it_and_names_the_reviewed_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    ben = _target(_entity(call, "person", "Ben Quay"))

    saved = _entity(call, "person", "Cy Dock", relations=[{"kind": "knows", "target": ben}])

    assert "error" not in saved, saved
    assert "knows" not in _page(vault, _page_path(saved))
    assert "saved without its link to Ben Quay" in saved["user_summary"]
    next_action = saved["next_action"]
    assert "edit_note on Cy Dock" in next_action
    assert "knows" in next_action
    assert "preview the edit" in next_action and "`review_token`" in next_action


def test_accepting_a_knows_candidate_from_the_queue_commits_as_its_own_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call, person, other = _person_and_organization(
        tmp_path, monkeypatch, other=("person", "Bram Wick")
    )
    group, item = _shared_source_item(call, person, other)
    # `knows` is a weak relation, so no menu lists it: the agent records its choice of it first.
    binding = _decided_choice(call, group, item, "knows")

    accepted = _accept_as(vault, call, group, item, "knows", binding)

    assert "error" not in accepted, accepted
    assert f"- knows [[{other.removesuffix('.md')}]]" in _page(vault, person)


def test_the_queue_review_is_not_a_parameter_of_a_direct_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a wire or leaf parameter that lets an agent mark its own edit as reviewed."""
    vault, call = _served(tmp_path, monkeypatch)
    cy, ben = _two_people(call)
    before = _page(vault, cy)

    with pytest.raises(ValueError, match="INVALID_EDIT"):
        commands.op_edit_memory(
            vault,
            path=cy,
            why="mark my own edit reviewed",
            operation={"kind": "replace_string", "old_string": SUMMARY, "new_string": "Known."},
            accepted_relation=("knows", ben),
        )
    wire = _add_knows(call, cy, ben, accepted_relation=["knows", ben])

    assert "accepted_relation" in str(wire["error"]), wire
    assert _page(vault, cy) == before


@pytest.mark.parametrize(
    ("relation", "code"),
    [("relates_to", "GENERIC_RELATION_REFUSED"), ("links_to", "UNTYPED_ENTITY_RELATION_REFUSED")],
)
def test_the_queue_review_covers_the_weak_check_and_no_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relation: str, code: str
) -> None:
    """Catches a flag that exempts the accepted edge from every check, not only the weak review."""
    vault, call = _served(tmp_path, monkeypatch)
    cy, ben = _two_people(call)
    before = _page(vault, cy)

    with pytest.raises(edit.EditError) as refused:
        edit.edit(
            vault,
            path=cy,
            why="accept a candidate",
            heading="Relations",
            section_position="append",
            new_string=f"- {relation} [[{ben}]]",
            create_missing_section=True,
            accepted_relation=(relation, ben),
        )

    assert refused.value.code == code
    assert _page(vault, cy) == before
