"""Tests for project-key registry + auto-register behaviour.

The writer auto-registers unknown slug-shaped project keys so LLMs don't
have to drop out to YAML edits. Invalid slugs still get rejected.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from evermatter import note as note_module
from evermatter import project_keys as project_keys_module
from evermatter import semantic_units

TODAY = dt.date(2026, 5, 28)


def _reviewed_note(vault: Path, **kwargs):
    """Create an intentionally disconnected active fixture via the current protocol."""
    content = kwargs["content"]
    if not semantic_units.parse_semantic_units(content).units:
        kwargs = {
            **kwargs,
            "content": (
                content.rstrip()
                + "\n\n## Observations\n\n"
                "- [operating constraint] Keep retries bounded #reliability\n"
            ),
        }
    validation = note_module.note(vault, validate_only=True, **kwargs)
    return note_module.note(
        vault,
        draft_id=validation.draft_id,
        draft_hash=validation.draft_hash,
        draft_token=validation.draft_token,
        relation_disposition="reviewed_none",
        relation_review_hash=validation.draft_hash,
        relation_review_reason="Fixture has no honest relation.",
        **kwargs,
    )


def test_load_registry_falls_back_when_yaml_missing(vault: Path) -> None:
    """Fixture vault has no project-keys.yaml — loader returns fallback set."""
    registry = project_keys_module.load_project_registry(vault)
    assert "project-alpha" in registry.project_to_folder
    assert registry.folder_for("work") == "Work"


def test_register_new_project_key_writes_yaml(vault: Path) -> None:
    """`register_project_key` bootstraps the YAML if missing + adds the key."""
    key, folder, was_new = project_keys_module.register_project_key(
        vault, "vehicles"
    )
    assert was_new is True
    assert key == "vehicles"
    assert folder == "Vehicles"
    yaml_path = vault / "Knowledge Base" / "_Schema" / "project-keys.yaml"
    assert yaml_path.exists()
    registry = project_keys_module.load_project_registry(vault)
    assert registry.folder_for("vehicles") == "Vehicles"
    # Folder was created.
    folder_path = vault / "Knowledge Base" / "Notes" / "Research" / "Vehicles"
    assert folder_path.is_dir()


def test_register_existing_key_is_idempotent(vault: Path) -> None:
    """Registering the same key twice no-ops the second time."""
    project_keys_module.register_project_key(vault, "vehicles")
    _, _, was_new = project_keys_module.register_project_key(vault, "vehicles")
    assert was_new is False


def test_register_rejects_non_slug_keys(vault: Path) -> None:
    with pytest.raises(ValueError, match="not a valid slug"):
        project_keys_module.register_project_key(vault, "Vehicles!")
    with pytest.raises(ValueError):
        project_keys_module.register_project_key(vault, "UPPERCASE")
    with pytest.raises(ValueError):
        project_keys_module.register_project_key(vault, "")


def test_note_auto_registers_unknown_project_key(vault: Path) -> None:
    """`note(project=<new-slug>)` registers + creates folder + writes."""
    result = _reviewed_note(
        vault,
        content="# Test\n\n## Question\n\nWhat?\n",
        note_type="research-note",
        title="Vehicle test note",
        project="vehicles",
        today=TODAY,
    )
    # Note landed under the new folder.
    assert result.path == "Knowledge Base/Notes/Research/Vehicles/Vehicle test note.md"
    assert (vault / result.path).exists()
    # Warning surfaced the registration.
    assert any(
        "Auto-registered" in w and "vehicles" in w for w in result.warnings
    ), result.warnings
    # YAML now contains the key.
    yaml_path = vault / "Knowledge Base" / "_Schema" / "project-keys.yaml"
    assert "vehicles:" in yaml_path.read_text(encoding="utf-8")


def test_note_auto_register_is_silent_on_second_use(vault: Path) -> None:
    """Once a key is registered, subsequent uses don't warn again."""
    _reviewed_note(
        vault,
        content="# First\n\n## Question\n\nWhat?\n",
        note_type="research-note",
        title="First in new scope",
        project="vehicles",
        today=TODAY,
    )
    second = _reviewed_note(
        vault,
        content="# Second\n\n## Question\n\nWhat?\n",
        note_type="research-note",
        title="Second in new scope",
        project="vehicles",
        today=TODAY,
    )
    assert not any(
        "Auto-registered" in w and "vehicles" in w for w in second.warnings
    ), second.warnings


def test_note_rejects_non_slug_project(vault: Path) -> None:
    """Invalid project slugs (uppercase, special chars) fall through to validation."""
    with pytest.raises(note_module.NoteError) as excinfo:
        note_module.note(
            vault,
            content="# Test\n\n## Question\n\nWhat?\n",
            note_type="research-note",
            title="Bad project",
            project="BAD-SLUG",
            today=TODAY,
        )
    assert excinfo.value.code == "INVALID_NOTE"


def test_note_projects_plural_auto_registers_each(vault: Path) -> None:
    """`projects:` list (plural) auto-registers every unknown key."""
    result = _reviewed_note(
        vault,
        content="# Pat\n\n## Problem\n\nX.\n",
        note_type="pattern",
        title="Cross-project pattern",
        projects=["vehicles", "automotive-something"],
        today=TODAY,
    )
    # Both keys appear in warnings.
    msgs = " ".join(result.warnings)
    assert "vehicles" in msgs
    assert "automotive-something" in msgs


def test_project_category_lands_in_yaml(vault: Path) -> None:
    """`project_category` arg should propagate into the YAML on new-key registration."""
    _reviewed_note(
        vault,
        content="# Note\n\n## Question\n\nbody",
        note_type="research-note",
        title="Categorised probe",
        project="new-domain-key",
        project_category="domain",
        today=TODAY,
    )
    yaml_path = vault / "Knowledge Base" / "_Schema" / "project-keys.yaml"
    text = yaml_path.read_text(encoding="utf-8")
    assert "new-domain-key:" in text
    # The entry block should carry category: domain (not uncategorized).
    snippet = text.split("new-domain-key:", 1)[1].split("\n\n", 1)[0]
    assert "category: domain" in snippet


def test_levenshtein_basic() -> None:
    """Sanity check the edit-distance helper used by the typo guard."""
    lev = project_keys_module._levenshtein
    assert lev("project-alpha", "project-alpha") == 0
    assert lev("project-alpha", "project-alhpa") == 2  # adjacent swap = 2 edits
    assert lev("work", "works") == 1
    assert lev("project-alpha", "completely-different") > 2


def test_typo_within_distance_2_blocks_registration(vault: Path) -> None:
    """A single- or double-char typo of an existing key should raise."""
    # "project-alhpa" → distance 2 from "project-alpha" (the adjacent-swap typo).
    with pytest.raises(project_keys_module.ProjectKeyTypoError) as exc_info:
        project_keys_module.register_project_key(vault, "project-alhpa")
    assert exc_info.value.close_match == "project-alpha"
    assert exc_info.value.distance <= 2
    # YAML wasn't created (the fallback registry was used; no mutation happened).
    yaml_path = vault / "Knowledge Base" / "_Schema" / "project-keys.yaml"
    assert not yaml_path.exists()


def test_a_short_new_key_two_edits_away_is_a_word_of_its_own(vault: Path) -> None:
    """Defect: two edits turn any short word into another, so a short new project read as a typo of a known one."""
    key, folder, was_new = project_keys_module.register_project_key(vault, "wool")

    assert was_new and (key, folder) == ("wool", "Wool")
    for slip in ("wok", "wrok"):
        with pytest.raises(project_keys_module.ProjectKeyTypoError) as refused:
            project_keys_module.register_project_key(vault, slip)
        assert refused.value.close_match == "work"
        # The refusal names what to send, never a file that an agent in a chat cannot edit.
        assert "Send 'work'" in str(refused.value) and ".yaml" not in str(refused.value)


def test_typo_distance_3_or_more_registers_silently(vault: Path) -> None:
    """A clearly-new key (distance 3+) goes through without challenge."""
    key, folder, was_new = project_keys_module.register_project_key(
        vault, "wholly-unrelated-key"
    )
    assert was_new
    assert folder == "Wholly Unrelated Key"


def test_note_surfaces_typo_as_project_key_typo_error(vault: Path) -> None:
    """Typo via the note() entry point should raise NoteError code=PROJECT_KEY_TYPO."""
    with pytest.raises(note_module.NoteError) as exc_info:
        note_module.note(
            vault,
            content="# Note\n\n## Question\n\nbody",
            note_type="research-note",
            title="Typo probe",
            project="wrok",  # transposed — distance 2 from "work"
            today=TODAY,
        )
    assert exc_info.value.code == "PROJECT_KEY_TYPO"
    assert "work" in exc_info.value.reason  # suggestion present


def test_set_frontmatter_field_blocks_project_typo(vault: Path) -> None:
    """Patching `project` to a typo via set_frontmatter_field should raise."""
    from evermatter import set_frontmatter_field as sff_module
    # Land a note first so there's something to patch.
    r = _reviewed_note(
        vault,
        content="# Note\n\n## Question\n\nbody",
        note_type="research-note",
        title="Patch probe",
        project="health",
        today=TODAY,
    )
    with pytest.raises(sff_module.SetFrontmatterError) as exc_info:
        sff_module.set_frontmatter_field(
            vault, path=r.path, field="project", value="helath",
            why="testing typo guard",
        )
    assert exc_info.value.code == "PROJECT_KEY_TYPO"


def test_set_frontmatter_field_autoregisters_new_project(vault: Path) -> None:
    """Patching `project` to a genuinely new (distance ≥3) key should auto-register."""
    from evermatter import project_keys as pk_module
    from evermatter import set_frontmatter_field as sff_module
    r = note_module.note(
        vault,
        content="# Note\n\n## Question\n\nbody",
        note_type="research-note",
        title="Reassign probe",
        project="health",
        status="draft",
        today=TODAY,
    )
    sff_module.set_frontmatter_field(
        vault, path=r.path, field="project", value="wholly-new-domain",
        why="reassigning to a new scope",
    )
    reg = pk_module.load_project_registry(vault)
    assert "wholly-new-domain" in reg.project_to_folder


def test_link_decision_blocks_project_typo(vault: Path) -> None:
    """A typo via link(entity_type='decision') should raise LinkError code=PROJECT_KEY_TYPO."""
    from evermatter import link as link_module
    with pytest.raises(link_module.LinkError) as exc_info:
        link_module.link(
            vault,
            entity_type="decision",
            name="Test Decision",
            summary="testing typo guard via link",
            project="wrok",  # distance 2 from "work"
            decision_status="proposed",
            today=TODAY,
        )
    assert exc_info.value.code == "PROJECT_KEY_TYPO"
    assert "work" in exc_info.value.reason


def test_link_decision_autoregisters_new_project(vault: Path) -> None:
    """A genuinely new project (distance ≥3) on link(decision) should auto-register."""
    from evermatter import link as link_module
    from evermatter import project_keys as pk_module
    link_module.link(
        vault,
        entity_type="decision",
        name="New Decision",
        summary="testing auto-register via link",
        project="genuinely-new-domain",
        decision_status="proposed",
        today=TODAY,
    )
    reg = pk_module.load_project_registry(vault)
    assert "genuinely-new-domain" in reg.project_to_folder


def test_audit_flags_unregistered_project_key(vault: Path) -> None:
    """Audit's new category catches frontmatter project values not in the registry."""
    from evermatter import audit as audit_module
    # Seed historical/pre-guard drift directly. Tier 2 now shares the semantic
    # boundary and intentionally cannot be used to smuggle this malformed page.
    path = vault / "Knowledge Base/Notes/Research/Project Alpha/probe-drift.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "type: research-note\n"
        "project: completely-unknown-key\n"
        "status: active\n"
        "created: 2026-05-28\n"
        "updated: 2026-05-28\n"
        "tags: []\n"
        "---\n"
        "# Probe drift\n\n## Question\n\nbody\n",
        encoding="utf-8",
    )
    report = audit_module.audit(vault, categories=["unregistered_project_key"])
    drift_findings = [
        f for f in report.findings
        if f.category == "unregistered_project_key"
        and "probe-drift" in f.path
    ]
    assert drift_findings, (
        f"audit should flag the unknown project key; findings: {report.findings}"
    )
    assert "completely-unknown-key" in drift_findings[0].detail


def test_a_registry_without_domains_keeps_its_pre_field_content_hash() -> None:
    """The activation index keys on this hash; a changed digest rebuilds every vault on upgrade."""
    registry = project_keys_module._registry_from_data(
        {
            "projects": {
                "northern-corridor": {"folder": "Northern Corridor", "category": "logistics"},
                "personal": "Personal",
                "work": {"folder": "Work", "category": "uncategorized", "tenant_scoped": True},
            }
        }
    )
    assert registry is not None
    assert registry.content_hash == "2a27fcb608a0a5e2789df7472f1414168d69c8c0fa302725bd327cb1d24c7118"
    assert (
        project_keys_module._fallback_registry().content_hash
        == "f5f6ddbd925d9b38b27948a514bdb11123db43733357bbd065ae30ba1eb4d948"
    )


def test_a_declared_domain_changes_the_hash_and_reads_as_a_list() -> None:
    plain = project_keys_module._registry_from_data({"projects": {"harbour": {"folder": "Harbour"}}})
    single = project_keys_module._registry_from_data(
        {"projects": {"harbour": {"folder": "Harbour", "domain": "logistics"}}}
    )
    several = project_keys_module._registry_from_data(
        {"projects": {"harbour": {"folder": "Harbour", "domain": ["logistics", "ops", "ops", " "]}}}
    )
    assert single is not None and several is not None and plain is not None
    assert single.domains_for("harbour") == ("logistics",)
    assert several.domains_for("harbour") == ("logistics", "ops")
    assert len({plain.content_hash, single.content_hash, several.content_hash}) == 3


@pytest.mark.parametrize("damage", ["opened: 2026-02-31\n", "note: [open\n"], ids=["date", "syntax"])
def test_a_save_refuses_a_registry_that_does_not_load_and_leaves_it(vault: Path, damage: str) -> None:
    """Read as empty, the registry would gain a second entry for `hill-road`, and the last one wins."""
    path = vault / project_keys_module.registry_relpath(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{damage}projects:\n  hill-road:\n    folder: Hills\n    category: travel\n", encoding="utf-8")
    before = path.read_bytes()

    with pytest.raises(note_module.NoteError) as refused:
        _reviewed_note(
            vault, title="Walk plan", note_type="insight", project="hill-road", content="# Walk plan\n\nText.", today=TODAY,
        )
    with pytest.raises(project_keys_module.InvalidProjectKeyError):
        project_keys_module.register_project_key(vault, "hill-road")

    assert "project-keys.yaml cannot be read" in str(refused.value) and "Correct the file" in str(refused.value)
    assert "2026-02-31" not in str(refused.value) and "[open" not in str(refused.value)
    assert path.read_bytes() == before
    assert not project_keys_module.plan_project_keys(vault, []).writes


@pytest.mark.parametrize(("held", "expected"), [
    ("projects: {}\n", 'projects:\n{new}'),
    ("projects: {}  # none yet\nfilename_style: slug\n", 'projects:   # none yet\n{new}filename_style: slug\n'),
    ("filename_style: slug\n", 'filename_style: slug\nprojects:\n{new}'),
    ("# Mine.\n", '# Mine.\nprojects:\n{new}'),
    ("---\n# Mine.\n", '---\n# Mine.\nprojects:\n{new}'),
    ("", 'projects:\n{new}'),
    ("projects:\n", 'projects:\n{new}'),
    ("projects: null\nfilename_style: slug\n", 'projects:\n{new}filename_style: slug\n'),
    ("projects:\n  # Mine.\n", 'projects:\n  # Mine.\n{new}'),
    ("projects:\n  # Mine.\n\n# Names.\nfilename_style: slug\n",
     'projects:\n  # Mine.\n{new}\n# Names.\nfilename_style: slug\n'),
    ("projects:\n  hill-road:\n    folder: Hills  # kept\n    domain: [travel]\n\n# Names.\nfilename_style: slug\n",
     'projects:\n  hill-road:\n    folder: Hills  # kept\n    domain: [travel]\n{new}\n# Names.\nfilename_style: slug\n'),
    ("filename_style: slug\nprojects:\n  hill-road: Hills", 'filename_style: slug\nprojects:\n  hill-road: Hills\n{new}'),
    ("projects:\n    hill-road:\n        folder: Hills\n", None),
], ids=["braces", "braces and a comment", "no block", "comments only", "a document mark", "empty file", "empty block", "null",
        "commented block", "commented block before a field", "a later field", "last field", "wide indent"])
def test_new_keys_join_the_projects_mapping_whatever_the_file_holds(vault: Path, held: str, expected: str | None) -> None:
    path = vault / project_keys_module.registry_relpath(vault)
    path.write_text(held, encoding="utf-8")
    before = project_keys_module.bounded_yaml.safe_load(held) or {}

    project_keys_module.register_project_key(vault, "tide-tables")
    if expected is not None:
        new = (
            '\n  # auto-registered by evermatter\n  tide-tables:\n    folder: "Tide Tables"\n'
            "    category: uncategorized\n"
        )
        assert path.read_text(encoding="utf-8") == expected.replace("{new}", new)
    project_keys_module.register_project_key(vault, "lighthouse", category="coast")

    after = project_keys_module.bounded_yaml.safe_load(path.read_text(encoding="utf-8"))
    assert after == {**before, "projects": {
        **(before.get("projects") or {}),
        "tide-tables": {"folder": "Tide Tables", "category": "uncategorized"},
        "lighthouse": {"folder": "Lighthouse", "category": "coast"},
    }}
    registry = project_keys_module.load_project_registry(vault)
    assert (registry.folder_for("tide-tables"), registry.folder_for("lighthouse")) == ("Tide Tables", "Lighthouse")


def test_a_built_in_key_that_the_call_names_is_kept_beside_the_first_new_one(vault: Path) -> None:
    path = vault / project_keys_module.registry_relpath(vault)
    path.write_text("projects: {}\n", encoding="utf-8")

    plan = project_keys_module.plan_project_keys(vault, ["personal", "tide-tables"])
    path.write_text(plan.writes[0].content, encoding="utf-8")

    assert plan.introduced_keys == ("tide-tables",)
    assert set(project_keys_module.load_project_registry(vault).keys) == {"personal", "tide-tables"}


@pytest.mark.parametrize("held", [
    "projects: {hill-road: {folder: Hills}}\n",
    "{filename_style: slug}\n",
    "projects: [hill-road]\n",
    "projects:\n  tide-tables:\n  hill-road: Hills\n",
    "base: &base {}\nprojects: *base\n",
    "projects:\n  hill-road: Hills\n...\n",
], ids=["entries in braces", "file in braces", "list", "key without a folder", "alias", "end mark"])
def test_a_key_without_a_safe_place_is_refused_and_the_file_stays(vault: Path, held: str) -> None:
    path = vault / project_keys_module.registry_relpath(vault)
    path.write_text(held, encoding="utf-8")

    with pytest.raises(project_keys_module.InvalidProjectKeyError, match="cannot take the project key 'tide-tables'"):
        project_keys_module.register_project_key(vault, "tide-tables")
    with pytest.raises(project_keys_module.InvalidProjectKeyError):
        note_module._plan_project_registrations(vault, ["tide-tables"], category="uncategorized")

    assert path.read_text(encoding="utf-8") == held


def test_a_composed_registration_refuses_a_registry_that_does_not_load(vault: Path) -> None:
    path = vault / project_keys_module.registry_relpath(vault)
    path.write_text("note: [open\n", encoding="utf-8")

    with pytest.raises(project_keys_module.UnreadableProjectKeysError):
        note_module._plan_project_registrations(vault, ["tide-tables"], category="uncategorized")

    path.write_text("filename_style: slug\n", encoding="utf-8")
    _registry, write, warnings = note_module._plan_project_registrations(
        vault, ["tide-tables", "Not A Key"], category="coast",
    )
    assert project_keys_module.bounded_yaml.safe_load(write.content)["projects"] == {
        "tide-tables": {"folder": "Tide Tables", "category": "coast"},
    }
    assert warnings == ["Auto-registered project key 'tide-tables' (folder: 'Tide Tables', category: 'coast')."]


@pytest.mark.parametrize("held", ["~\n", "x: &x [*x]\nprojects:\n  hill-road:\n    folder: Hills\n"], ids=["null", "holds itself"])
def test_a_registry_that_a_key_cannot_join_is_refused_and_kept(vault: Path, held: str) -> None:
    path = vault / project_keys_module.registry_relpath(vault)
    path.write_text(held, encoding="utf-8")

    with pytest.raises(project_keys_module.NoPlaceForProjectKeyError):
        project_keys_module.plan_project_keys(vault, ["tide-tables"])
    assert path.read_text(encoding="utf-8") == held
