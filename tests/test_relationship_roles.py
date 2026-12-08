"""The relationship-roles registry: which `relationship` values name a role, what a vault overlay may change,
and how a value that names no role reaches the owner."""

from __future__ import annotations

from pathlib import Path

from evermatter import attention as attention_module
from evermatter import audit as audit_module
from evermatter import commands, relationship_roles
from evermatter.governance.principal import library_scope
from evermatter.vocabulary import registry


def _write_overlay(vault: Path, text: str) -> None:
    path = relationship_roles.registry_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    registry.invalidate(vault)


def _write_person(vault: Path, name: str, relationship: str) -> str:
    path = vault / "Knowledge Base" / "Entities" / "People" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: entity\ntitle: {name}\nentity_type: person\nrelationship: {relationship}\n"
        "status: active\ncreated: 2026-08-22\nupdated: 2026-08-22\n---\n"
        f"# {name}\n",
        encoding="utf-8",
    )
    return path.relative_to(vault).as_posix()


def test_a_value_names_a_role_only_when_it_equals_one_of_its_forms() -> None:
    """A value that merely contains a form ("grandmother-in-law", "step mother") must not be read as that role."""
    roles = relationship_roles.load(None)

    assert roles.role_of("Mother") == "mother"
    assert roles.role_of("emal") == "mother"
    assert roles.role_of("õde") == "sister"
    assert roles.role_of("mother-in-law") is None
    assert roles.role_of("step mother") is None
    assert roles.role_of("grandmother") == "grandmother"


def test_an_overlay_adds_forms_and_bare_forms_to_a_shipped_role(tmp_path: Path) -> None:
    """An overlay form is added to the shipped ones, so the shipped forms keep naming the role."""
    _write_overlay(
        tmp_path,
        "schema_version: 1\nentries:\n  mother:\n    aliases: [mamma]\n    attributes: {bare: [mom]}\n"
        "  mother-in-law:\n    label: Mother-in-law\n",
    )

    roles = relationship_roles.load(tmp_path)

    assert roles.role_of("mamma") == "mother"
    assert roles.role_of("emal") == "mother"
    assert roles.role_of("Mother-in-law") == "mother-in-law"
    mother = next(role for role in roles.roles if role.key == "mother")
    assert mother.bare == ("mom",)


def test_a_refused_overlay_row_leaves_the_shipped_roles_and_the_other_rows_in_force(tmp_path: Path) -> None:
    """A typo in one row must not hide a shipped role from recall, nor drop the owner's other rows."""
    _write_overlay(
        tmp_path,
        "schema_version: 1\nentries:\n"
        "  sister:\n    label: Sibling lady\n"  # a shipped role's meaning is fixed
        "  stepmother:\n    aliases: [mom]\n"  # a form that already names another role
        "  nanny:\n    attributes: {bare: [nan]}\n"  # a bare form that is not a form of the role
        "  guardian:\n    label: Guardian\n",
    )

    snapshot = registry.load(relationship_roles.SPEC, tmp_path)
    roles = relationship_roles.load(tmp_path)

    refused = {finding["path"] for finding in snapshot.findings}
    assert refused == {"entries.sister", "entries.stepmother", "entries.nanny"}
    assert roles.role_of("Sister") == "sister"
    assert roles.role_of("mom") == "mother"
    assert roles.role_of("guardian") == "guardian"


def test_audit_reports_a_value_that_names_no_role_once_and_the_saved_proposal_maps_it(tmp_path: Path) -> None:
    """The owner meets an unmapped value once however many pages hold it, and its proposal ends the finding."""
    first = _write_person(tmp_path, "Aino Mets", "mother-in-law")
    second = _write_person(tmp_path, "Liis Kask", "Mother-in-law")
    _write_person(tmp_path, "Mari Tamm", "mother")

    [finding] = audit_module.audit(tmp_path, categories=[audit_module.RELATIONSHIP_ROLE_UNMAPPED]).findings

    assert finding.path == first
    assert finding.meta["examples"] == [first, second]
    assert finding.meta["page_count"] == 2
    with library_scope():
        saved = commands.op_schema_memory(
            tmp_path,
            operation="save",
            subject="relationship-roles",
            proposal=finding.meta["proposal"],
            why="Name the synthetic role the audit offered.",
            expected_hash=finding.meta["expected_hash"],
        )
    assert saved["valid"] is True
    assert audit_module.audit(tmp_path, categories=[audit_module.RELATIONSHIP_ROLE_UNMAPPED]).findings == []


def test_an_unmapped_value_that_is_no_family_role_stays_dismissed_as_pages_join_it(tmp_path: Path) -> None:
    """Many values ("colleague") are deliberately not roles, so the item must be dismissible, unlike an unregistered
    type. It used to reopen whenever the owner saved another page with the same value."""
    _write_person(tmp_path, "Piret Oja", "colleague")
    [item] = attention_module.attention(
        tmp_path, categories=[audit_module.RELATIONSHIP_ROLE_UNMAPPED], state="open"
    ).items

    commands.op_triage_memory(
        tmp_path, ref=item.ref, action="dismiss", why="A colleague is no family role.",
        expected_fingerprint=item.fingerprint,
    )

    _write_person(tmp_path, "Zelda Quorn", "colleague")

    assert attention_module.attention(
        tmp_path, categories=[audit_module.RELATIONSHIP_ROLE_UNMAPPED], state="open"
    ).items == []
