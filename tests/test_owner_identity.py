"""The owner's own page: one live page carries the `self` mark, and an agent reads it from bootstrap."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from conftest import _drain_background_threads
from test_artifact_census_publication import _withhold_from_external
from test_vault_store_readers import EXTERNAL

from evermatter import (
    access,
    commands,
    context_catalogue,
    epistemic_graph,
    memory_refs,
    workflow_skills,
    working_set_index,
)
from evermatter.governance import principal
from evermatter.vault import content_hash

PEOPLE = "Knowledge Base/Entities/People"
ORGANIZATIONS = "Knowledge Base/Entities/Organizations"
ADA = f"{PEOPLE}/Ada Lovelace.md"
GRACE = f"{PEOPLE}/Grace Hopper.md"
ACME = f"{ORGANIZATIONS}/Acme Freight.md"
RESTRICTED = replace(EXTERNAL, administrative_ingress=True)
ADA_ID = "5b0f4a6e-3d41-4f6f-9a52-0c1f3b7d2e10"


def _mark(vault: Path, rel: str, value: bool = True) -> dict:
    page = vault / rel
    return commands.op_edit_memory(
        vault,
        path=rel,
        why="mark the owner's page",
        operation={
            "kind": "patch_frontmatter",
            "field": "self",
            "value": value,
            "expected_hash": content_hash(page.read_text(encoding="utf-8")),
        },
    )


def _page(vault: Path, rel: str, *, entity_type: str, frontmatter: str = "") -> str:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    name = path.stem
    path.write_text(
        f"---\ntype: entity\nentity_type: {entity_type}\nstatus: active\n{frontmatter}---\n\n# {name}\n\n## Summary\n\n{name}.\n",
        encoding="utf-8",
    )
    return rel


def _built(vault: Path) -> None:
    """Fold the vault into the context catalogue, as the background upkeep does after a write."""
    _drain_background_threads()
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    working_set_index.WorkingSetIndex(vault).rebuild()
    context_catalogue.ContextCatalogue(vault).rebuild()


def _session_bootstrap(vault: Path) -> dict:
    """The profile that carries the owner's page whole: the default compact core is full to its ceiling."""
    return commands.op_bootstrap(vault, profile="session", skill_contract=workflow_skills.skill_contract())


def _owner_page(vault: Path) -> dict | None:
    return _session_bootstrap(vault).get("owner_page")


def _mark_by_hand(vault: Path, *rels: str) -> None:
    """Give pages the mark the way an editor outside Evermatter can, bypassing the writer's checks."""
    for rel in rels:
        page = vault / rel
        page.write_text(page.read_text(encoding="utf-8").replace("status: active\n", "status: active\nself: true\n", 1), encoding="utf-8")


def _leave_pending(vault: Path, rel: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Change a page, then change it again while the catalogue folds it, so its path stays pending."""
    absolute = vault / rel
    absolute.write_text(absolute.read_text(encoding="utf-8") + "\nAdded before the fold.\n", encoding="utf-8")
    read = context_catalogue._read_page

    def read_then_rewrite(path: Path, root: Path):
        page = read(path, root)
        path.write_text(path.read_text(encoding="utf-8") + "\nAdded after the parse.\n", encoding="utf-8")
        return page

    with monkeypatch.context() as patch:
        patch.setattr(context_catalogue, "_read_page", read_then_rewrite)
        context_catalogue.ContextCatalogue(vault).update([rel])
    assert rel in context_catalogue.ContextCatalogue(vault).pending()


def _guest() -> principal.RequestPrincipal:
    return principal.RequestPrincipal(audience_id="external", surface="mcp")


def test_bootstrap_names_the_one_marked_page(vault: Path) -> None:
    _page(vault, ADA, entity_type="person", frontmatter=f"exomem_id: {ADA_ID}\n")

    _mark(vault, ADA)
    _built(vault)

    owner = _owner_page(vault)
    assert owner["state"] == "identified"
    assert owner["title"] == "Ada Lovelace"
    assert owner["ref"] == f"{memory_refs.REF_PREFIX}{ADA_ID}"
    assert "Ada Lovelace" in owner["summary"]


def test_bootstrap_says_no_page_is_marked_and_gives_the_route_that_marks_one(vault: Path) -> None:
    _built(vault)

    owner = _owner_page(vault)
    assert owner["state"] == "unidentified"
    assert "edit_memory" in owner["set_with"]
    assert "'field': 'self'" in owner["set_with"]
    assert "pages" not in owner


def test_two_marked_pages_are_ambiguous_and_neither_is_named_the_owner(vault: Path) -> None:
    _mark_by_hand(vault, ADA, GRACE)
    _built(vault)

    owner = _owner_page(vault)
    assert owner["state"] == "ambiguous"
    assert {page["title"] for page in owner["pages"]} == {"Ada Lovelace", "Grace Hopper"}
    assert "title" not in owner and "ref" not in owner


def test_the_audit_names_both_pages_that_claim_the_mark(vault: Path) -> None:
    _mark_by_hand(vault, ADA, GRACE)
    _built(vault)

    report = commands.op_audit(vault, categories=["owner_identity"])

    (finding,) = report["findings"]
    assert finding["category"] == "owner_identity"
    assert set(finding["paths"]) == {ADA, GRACE}
    assert "Ada Lovelace" in finding["detail"] and "Grace Hopper" in finding["detail"]


def test_the_audit_proposes_no_page_as_the_one_to_clear(vault: Path) -> None:
    _mark_by_hand(vault, ADA, GRACE)
    _built(vault)

    (finding,) = commands.op_audit(vault, categories=["owner_identity"])["findings"]

    assert "path='<path of a page the owner says is not theirs>'" in finding["proposed_fix"]
    assert f"path='{ADA}'" not in finding["proposed_fix"] and f"path='{GRACE}'" not in finding["proposed_fix"]


def test_a_mark_written_by_hand_on_a_type_that_cannot_carry_it_claims_nothing_and_the_audit_names_it(
    vault: Path,
) -> None:
    concept = "Knowledge Base/Entities/Concepts/Envelope.md"
    _mark_by_hand(vault, concept)
    _built(vault)

    assert _owner_page(vault)["state"] == "unidentified"
    (finding,) = commands.op_audit(vault, categories=["owner_identity"])["findings"]
    assert finding["paths"] == [concept]
    assert "Envelope" in finding["detail"]
    assert "one of: organization, person" in finding["proposed_fix"]


def test_a_stray_mark_on_a_type_that_cannot_carry_it_does_not_block_the_owners_own_mark(vault: Path) -> None:
    """The lookup ignores a misplaced mark, so the writer must not refuse the real one because of it."""
    _page(vault, ADA, entity_type="person", frontmatter=f"exomem_id: {ADA_ID}\n")
    _mark_by_hand(vault, "Knowledge Base/Entities/Concepts/Envelope.md")

    result = _mark(vault, ADA)
    _built(vault)

    assert result.get("success", True) is not False, result
    assert _owner_page(vault)["title"] == "Ada Lovelace"


def test_a_page_waiting_to_be_folded_does_not_hide_the_stored_owner(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_by_hand(vault, ADA)
    _built(vault)
    _leave_pending(vault, GRACE, monkeypatch)

    assert _owner_page(vault)["title"] == "Ada Lovelace"


def test_a_page_waiting_to_be_folded_leaves_a_vault_with_no_stored_owner_unknown(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _built(vault)
    _leave_pending(vault, GRACE, monkeypatch)

    assert _owner_page(vault)["state"] == "unknown"


def test_a_catalogue_that_is_not_loaded_is_unknown_and_asks_the_agent_for_nothing(vault: Path) -> None:
    _mark_by_hand(vault, ADA)

    owner = _owner_page(vault)

    assert owner["state"] == "unknown"
    assert set(owner) == {"summary", "state"}
    assert commands.op_audit(vault, categories=["owner_identity"])["meta"]["coverage"]["owner_identity"] == "unknown"


def test_a_guest_gets_no_owner_page(vault: Path) -> None:
    _mark_by_hand(vault, ADA)
    _built(vault)
    assert _owner_page(vault)["state"] == "identified"

    with principal.request_scope(_guest()):
        assert "owner_page" not in _session_bootstrap(vault)
        assert "owner_page" not in commands.op_activate_context(vault, turn="Who is the owner of this vault?")


def test_recall_carries_only_the_title_and_ref_of_the_owner_page(vault: Path) -> None:
    _page(vault, ADA, entity_type="person", frontmatter=f"exomem_id: {ADA_ID}\n")
    _mark(vault, ADA)
    _built(vault)

    packet = commands.op_activate_context(vault, turn="Who is the owner of this vault?")

    assert packet["owner_page"] == {"state": "identified", "title": "Ada Lovelace", "ref": f"{memory_refs.REF_PREFIX}{ADA_ID}"}


def test_recall_carries_only_the_state_when_no_page_is_marked(vault: Path) -> None:
    _built(vault)

    packet = commands.op_activate_context(vault, turn="Who is the owner of this vault?")

    assert packet["owner_page"] == {"state": "unidentified"}


def test_recall_names_the_pages_that_claim_the_mark(vault: Path) -> None:
    _mark_by_hand(vault, ADA, GRACE)
    _built(vault)

    packet = commands.op_activate_context(vault, turn="Who is the owner of this vault?")

    assert packet["owner_page"]["state"] == "ambiguous"
    assert {page["title"] for page in packet["owner_page"]["pages"]} == {"Ada Lovelace", "Grace Hopper"}
    assert "summary" not in packet["owner_page"]


def test_a_second_mark_is_refused_and_the_refusal_names_the_holder(vault: Path) -> None:
    _mark(vault, ADA)

    with pytest.raises(ValueError) as refused:
        _mark(vault, GRACE)

    assert "SELF_MARK_HELD" in str(refused.value)
    assert ADA in str(refused.value)
    assert "self" not in (vault / GRACE).read_text(encoding="utf-8").split("---")[1]


@pytest.mark.parametrize("holder", ["withheld", "absent"])
def test_a_restricted_caller_gets_one_refusal_of_the_mark_whether_or_not_a_withheld_page_holds_it(
    vault: Path, holder: str
) -> None:
    if holder == "withheld":
        _page(vault, ADA, entity_type="person", frontmatter="self: true\n")
    else:
        (vault / ADA).unlink(missing_ok=True)
    _withhold_from_external(vault, "Entities/People/Ada Lovelace.md")

    with principal.request_scope(RESTRICTED), pytest.raises(ValueError) as refused:
        _mark(vault, GRACE)

    message = str(refused.value)
    assert "SELF_MARK_OWNER_ONLY" in message and "SELF_MARK_HELD" not in message and "Ada" not in message
    assert "self" not in (vault / GRACE).read_text(encoding="utf-8").split("---")[1]


def test_the_owner_of_a_vault_with_a_closed_folder_sets_the_mark(vault: Path) -> None:
    """A closed folder leaves pages out for the owner too. The owner is no restricted caller, and no page there counts."""
    _page(vault, "Knowledge Base/Private/Grace.md", entity_type="person", frontmatter="self: true\n")
    access.access_config_path(vault).write_text("excluded: [Private]\n", encoding="utf-8")

    with principal.request_scope(principal.owner_principal()):
        _mark(vault, ADA)

    assert "self: true" in (vault / ADA).read_text(encoding="utf-8")


def test_a_mark_on_a_type_that_cannot_be_the_owner_is_refused_with_the_types_that_can(vault: Path) -> None:
    with pytest.raises(ValueError) as refused:
        _mark(vault, "Knowledge Base/Entities/Concepts/Envelope.md")

    assert "SELF_MARK_TYPE" in str(refused.value)
    assert "one of: organization, person" in str(refused.value)


def test_a_company_marks_its_organization_page(vault: Path) -> None:
    _page(vault, ACME, entity_type="organization")

    _mark(vault, ACME)
    _built(vault)

    owner = _owner_page(vault)
    assert owner["state"] == "identified"
    assert owner["title"] == "Acme Freight"


def test_a_vault_type_that_sets_self_identity_may_carry_the_mark(vault: Path) -> None:
    registry = vault / "Knowledge Base" / "_Schema" / "entity-types.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "entity_types": {
                    "crew": {
                        "folder": "Crew",
                        "label": "Crew",
                        "aliases": [],
                        "capture_guidance": "A member of a ship's crew.",
                        "status": "active",
                        "parent": "concept",
                        "self_identity": True,
                    }
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    _page(vault, "Knowledge Base/Entities/Crew/Mara Quill.md", entity_type="crew")

    _mark(vault, "Knowledge Base/Entities/Crew/Mara Quill.md")
    _built(vault)

    assert _owner_page(vault)["title"] == "Mara Quill"


def test_an_unrelated_edit_is_not_blocked_by_marks_already_on_two_pages(vault: Path) -> None:
    _mark_by_hand(vault, ADA, GRACE)

    result = commands.op_edit_memory(
        vault,
        path=GRACE,
        why="fix the affiliation",
        operation={
            "kind": "patch_frontmatter",
            "field": "affiliation",
            "value": "Navy",
            "expected_hash": content_hash((vault / GRACE).read_text(encoding="utf-8")),
        },
    )

    assert result["new_value"] == "Navy"


def test_an_ambiguous_report_names_a_bounded_number_of_pages_and_counts_the_rest(vault: Path) -> None:
    rels = [_page(vault, f"{PEOPLE}/Person {number}.md", entity_type="person") for number in range(7)]
    _mark_by_hand(vault, *rels)
    _built(vault)

    owner = _owner_page(vault)

    assert owner["state"] == "ambiguous"
    assert len(owner["pages"]) == 5
    assert owner["pages_total"] == 7
