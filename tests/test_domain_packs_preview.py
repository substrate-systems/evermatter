"""Pack preview: the plan it shows, the collisions it finds by target, and what it refuses before install can."""

from __future__ import annotations

from pathlib import Path

import pytest
from domain_pack_support import (  # noqa: F401
    edited,
    files_of,
    in_store,
    settled,
    wait_for_files_at_rest,
    write_folder,
)
from test_collection_store_service import service as service  # noqa: F401

from evermatter import kbdir, record_memory, writer_lease
from evermatter.domain_packs import plan as pack_plan
from evermatter.domain_packs.errors import PackError
from evermatter.domain_packs.switch import NAME_CHECK_INCOMPLETE

SKILL_PAGE = "Knowledge Base/Skills/reading-list/SKILL.md"


def preview_in_store(service, source, resolutions=None):  # noqa: F811
    return in_store(service, lambda: pack_plan.preview(service.root, source, resolutions, surface="local"))


def tree(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


def parts_by_id(result: dict) -> dict[str, dict]:
    return {item["part"]: item for item in result["parts"]}


def test_a_fresh_vault_preview_lists_the_whole_install_and_writes_nothing(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    wait_for_files_at_rest(service)
    before = tree(service.root)

    result = preview_in_store(service, source)

    assert tree(service.root) == before
    parts = parts_by_id(result)
    assert [parts[name]["action"] for name in ("books", "sessions", "opinions", "reading")] == ["create"] * 4
    assert parts["relations"]["adds"] == ["vault.reading_note"]
    assert result["vocabulary"][0]["entries"]["vault.reading_note"]["parent"] == "supports"
    assert result["skills"][0]["text"].startswith("---\nname: reading")
    # The owner approves the collections' fields and views as they approve a skill's text, so the preview carries each manifest.
    shown = {item["part"]: item for item in result["collections"]}
    assert sorted(shown) == ["books", "opinions", "sessions"]
    assert "book_key" in shown["books"]["text"] and shown["books"]["frontmatter"]["item_schema"]["natural_key"] == ["book_key"]
    assert result["capabilities"][0]["without_it"].startswith("Reading sessions come only")
    assert result["plan_id"] and result["preconditions"] == [] and result["needs"] == []


def test_a_skill_the_page_writer_refuses_fails_at_preview_before_install_can_start(service, tmp_path):  # noqa: F811
    files = edited(files_of("v1"), "skills/reading/SKILL.md", "description:", "confidence: high\ndescription:")
    source = write_folder(tmp_path, files)
    wait_for_files_at_rest(service)
    before = tree(service.root)

    with pytest.raises(PackError) as refused:
        preview_in_store(service, source)

    assert refused.value.code == "PACK_SKILL_REFUSED" and "reading" in str(refused.value)
    assert tree(service.root) == before


def test_a_skill_path_that_the_vault_would_file_under_a_look_alike_folder_is_stopped_at_preview(vault, tmp_path):
    from test_domain_packs_switch import NOTES_PACK

    (vault / "Knowledge Base/Skills/_trash").mkdir(parents=True)
    source = write_folder(tmp_path, edited(NOTES_PACK, "pack.yaml", "path: Skills/note-keeper}", "path: Skills/_tra-sh/note-keeper}"))
    before = tree(vault)

    result = pack_plan.preview(vault, source, surface="local")

    keeper = parts_by_id(result)["keeper"]
    assert keeper["action"] == "collision" and "Skills/_trash/note-keeper/SKILL.md" in keeper["collision"]["why"]
    assert result["plan_id"] is None and "keeper" in result["needs"][0]["problem"] and tree(vault) == before


def test_a_skill_written_on_disk_is_a_collision_found_by_its_path(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    page = service.root / SKILL_PAGE
    page.parent.mkdir(parents=True)
    page.write_text("---\nname: other\ndescription: Not the pack's skill.\n---\n\nMine.\n")

    result = preview_in_store(service, source)

    assert parts_by_id(result)["reading"]["action"] == "collision"
    assert result["plan_id"] is None


def test_skill_only_preview_finds_a_live_name_elsewhere_without_a_collection_census(vault, tmp_path, monkeypatch):
    from test_context_catalogue import _built

    other_path = "Knowledge Base/Skills/another-reading/SKILL.md"
    skill = b"---\nname: reading\ndescription: Help log reading.\n---\n\nLog a session.\n"
    target = vault / other_path
    target.parent.mkdir(parents=True)
    target.write_bytes(skill)
    _built(vault).close()
    files = {
        "pack.yaml": (
            b"pack_format: 1\nid: reading\nversion: 1.0.0\ntitle: Reading\ndescription: Helps with a reading log.\n"
            b"parts:\n  - {id: reading, kind: skill, file: SKILL.md, path: Skills/reading-list}\n"
        ),
        "SKILL.md": skill,
    }

    def unexpected_records_call(*_args, **_kwargs):
        pytest.fail("A skill-only preview does not need to read collections.")

    monkeypatch.setattr(record_memory, "record_memory", unexpected_records_call)
    result = pack_plan.preview(vault, write_folder(tmp_path, files), surface="local")

    assert result["plan_id"] is None
    assert parts_by_id(result)["reading"]["collision"]["existing"]["path"] == other_path
    assert "map" in result["needs"][0]["fix"] and "skip" in result["needs"][0]["fix"]
    assert result["diagnostics"]["skill_name_check"] == "checked" and NAME_CHECK_INCOMPLETE not in result["outcome"]


READING_SKILL_PACK = {
    "pack.yaml": (
        b"pack_format: 1\nid: reading\nversion: 1.0.0\ntitle: Reading\ndescription: Helps with a reading log.\n"
        b"parts:\n  - {id: reading, kind: skill, file: SKILL.md, path: Skills/reading-list}\n"
    ),
    "SKILL.md": b"---\nname: reading\ndescription: Help log reading.\n---\n\nLog a session.\n",
}


def test_preview_tells_the_owner_when_the_catalogue_could_not_check_skill_names(vault, tmp_path):
    # Another skill page exists and no catalogue was built, so nothing proves that its name differs.
    other = vault / "Knowledge Base/Skills/another-reading/SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("---\nname: another-reading\ndescription: Help with another log.\n---\n\nLog it.\n")

    result = pack_plan.preview(vault, write_folder(tmp_path, READING_SKILL_PACK), surface="local")

    assert result["diagnostics"]["skill_name_check"] == "not checked"
    assert NAME_CHECK_INCOMPLETE in result["outcome"]


def test_preview_on_a_vault_with_no_skill_page_says_nothing_about_an_unbuilt_catalogue(vault, tmp_path):
    result = pack_plan.preview(vault, write_folder(tmp_path, READING_SKILL_PACK), surface="local")

    assert result["diagnostics"]["skill_name_check"] == "checked" and NAME_CHECK_INCOMPLETE not in result["outcome"]
    assert result["plan_id"]


def test_a_mapped_or_skipped_skill_resolves_its_collision(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    page = service.root / SKILL_PAGE
    page.parent.mkdir(parents=True)
    page.write_text("---\nname: mine\ndescription: My own reading skill.\n---\n\nMine.\n")

    mapped = preview_in_store(service, source, {"reading": {"map": SKILL_PAGE}})
    skipped = preview_in_store(service, source, {"reading": {"skip": True}})

    assert parts_by_id(mapped)["reading"]["action"] == "map" and mapped["plan_id"]
    # A skipped skill leaves Reading sessions without the method that its symbol names.
    assert skipped["plan_id"] is None
    assert "sessions" in skipped["needs"][0]["part"]


def test_skipping_a_collection_that_another_part_references_names_the_dependent_part(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))

    result = preview_in_store(service, source, {"books": {"skip": True}})

    assert result["plan_id"] is None
    assert {item["part"] for item in result["needs"]} >= {"sessions", "opinions"}


def test_a_collection_with_the_same_title_is_listed_and_never_mapped(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    manifest = (
        "---\ntype: collection\ntitle: Book opinions\nsemantic_profile: records\ncollection_version: 1\nschema_version: 1\n"
        "lifecycle: active\nstorage: {strategy: sqlite, source: Items, format_version: 1}\n"
        "item_schema:\n  natural_key: [note]\n  fields:\n    note: {type: string, required: true}\n---\n\nMy own opinions.\n"
    )

    def create_mine():
        with writer_lease.mutation_step("test:mine"):
            return record_memory.record_memory(service.root, action="create", why="test",
                                               manifest_path="Knowledge Base/Records/Mine/Opinions/_collection.md", manifest_text=manifest)

    mine = in_store(service, create_mine)["collection_id"]

    result = preview_in_store(service, source)

    opinions = parts_by_id(result)["opinions"]
    assert opinions["action"] == "create" and opinions["target"] is None
    assert [match["collection_id"] for match in opinions["possible_matches"]] == [mine]
    assert result["plan_id"]


def test_a_saved_view_over_a_missing_field_is_refused_as_create_would(service, tmp_path):  # noqa: F811
    files = edited(files_of("v1"), "collections/books.md", "lifecycle: active\n",
                   "lifecycle: active\nviews:\n  by_missing:\n    columns: [nothing_here]\n")
    source = write_folder(tmp_path, files)

    with pytest.raises(PackError) as refusal:
        preview_in_store(service, source)

    assert refusal.value.details["part"] == "books"
    assert refusal.value.code != "PACK_PART_INVALID"
    assert "nothing_here" in refusal.value.reason or refusal.value.code.startswith(("INVALID", "UNKNOWN"))


def test_a_reference_to_a_target_with_a_two_field_natural_key_is_refused_with_create_s_code(service, tmp_path):  # noqa: F811
    files = edited(files_of("v1"), "collections/books.md", "natural_key: [book_key]", "natural_key: [book_key, title]")
    source = write_folder(tmp_path, files)

    with pytest.raises(PackError) as refusal:
        preview_in_store(service, source)

    assert refusal.value.code == "UNSUPPORTED_REFERENCE_TARGET"
    assert refusal.value.details["target"] == "books"


def composite_pack(key: str) -> dict[str, bytes]:
    """The reading-list pack whose Books are keyed by two fields, and whose sessions map them with ``key``."""
    files = edited(files_of("v1"), "collections/books.md", "natural_key: [book_key]", "natural_key: [book_key, title]")
    for part in ("sessions", "opinions"):
        files = edited(files, f"collections/{part}.md", "references: {collection: '@books'}}",
                       f"references: {{collection: '@books', key: {key}}}}}\n    book_title: {{type: string}}")
    return files


def test_a_reference_that_maps_every_key_field_of_a_two_field_target_previews(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, composite_pack("{book_key: book, title: book_title}"))

    assert preview_in_store(service, source)["plan_id"]


@pytest.mark.parametrize(("key", "code", "named"), [
    ("{book_key: book}", "UNSUPPORTED_REFERENCE_TARGET", "title"),
    ("{book_key: book, title: book_title, author: book_title}", "UNSUPPORTED_REFERENCE_TARGET", "author"),
    ("{book_key: book, title: not_a_field}", "INVALID_FIELD_REFERENCE", "not_a_field"),
])
def test_a_reference_whose_key_cannot_work_is_refused_at_preview_with_create_s_code(  # noqa: F811
        service, tmp_path, key, code, named):
    source = write_folder(tmp_path, composite_pack(key))

    with pytest.raises(PackError) as refusal:
        preview_in_store(service, source)

    assert refusal.value.code == code and refusal.value.details["part"] in ("sessions", "opinions")
    assert named in str(refusal.value) or named in str(refusal.value.details)


def test_a_link_relation_that_only_the_pack_adds_is_accepted(service, tmp_path):  # noqa: F811
    files = edited(files_of(), "pack.yaml", "  - {id: relations,",
                   "  - {id: other-relations, kind: vocabulary, registry: relations, file: vocabulary/other.yaml}\n  - {id: relations,")
    files["vocabulary/other.yaml"] = files["vocabulary/relations.yaml"].replace(b"vault.reading_note", b"vault.other_note")
    source = write_folder(tmp_path, files)

    result = preview_in_store(service, source)

    assert result["plan_id"]  # Reading sessions has a link field whose relation is added by the pack's own vocabulary part.


def test_preview_refuses_a_skill_destination_below_a_file(vault, tmp_path):
    source = write_folder(tmp_path, files_of())
    target_folder = (vault / SKILL_PAGE).parent
    target_folder.parent.mkdir(parents=True, exist_ok=True)
    target_folder.write_text("A regular file occupies the folder.")

    result = pack_plan.preview(vault, source, surface="local")

    assert result["plan_id"] is None
    assert parts_by_id(result)["reading"]["collision"]["existing"]["path"] == SKILL_PAGE


def test_a_link_relation_that_nothing_adds_is_refused(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))

    with pytest.raises(PackError) as refusal:
        # Skipping the vocabulary part keeps the vault's registry, which lacks the relation.
        preview_in_store(service, source, {"relations": {"skip": True}})

    assert refusal.value.code == "INVALID_LINK_RELATION"
    assert refusal.value.details["part"] == "sessions"


def test_a_pack_with_references_reports_the_stores_own_refusal_in_a_file_vault(vault, tmp_path, monkeypatch):
    source = write_folder(tmp_path, files_of("v1"))
    for name, value in {"EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host", "EVERMATTER_WRITER_LEASE_URL": "http://127.0.0.1:1",
                        "EVERMATTER_WRITER_LEASE_VAULT_ID": "v", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "r"}.items():
        monkeypatch.setenv(name, value)

    result = pack_plan.preview(vault, source, None, surface="local")

    codes = {item["code"] for item in result["preconditions"]}
    assert codes == {"COLLECTION_STORE_ENROLLMENT_REQUIRED"}
    assert result["plan_id"] is None
    assert "offline" in result["preconditions"][0]["reason"]


def test_a_pack_with_references_without_a_coordinator_names_the_coordinator_setup(vault, tmp_path, monkeypatch):
    source = write_folder(tmp_path, files_of("v1"))
    monkeypatch.delenv("EVERMATTER_WRITER_LEASE_URL", raising=False)

    result = pack_plan.preview(vault, source, None, surface="local")

    assert {item["code"] for item in result["preconditions"]} == {"COLLECTION_STORE_COORDINATION_REQUIRED"}
    assert "coordinator" in result["preconditions"][0]["reason"]


def test_on_a_cloud_cell_the_pack_cannot_install_and_no_owner_step_is_named(vault, tmp_path, monkeypatch):
    source = write_folder(tmp_path, files_of("v1"))
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")

    result = pack_plan.preview(vault, source, None, surface="local")

    assert result["preconditions"][0]["installable"] is False
    assert "cannot install on this vault" in result["outcome"]
    assert "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN" not in result["outcome"]


def test_a_pack_without_references_plans_file_collections_in_a_file_vault(vault, tmp_path):
    files = files_of("v1")
    for name in ("collections/books.md", "collections/sessions.md", "collections/opinions.md"):
        text = files[name].decode()
        files = {**files, name: "\n".join(line for line in text.splitlines() if "references:" not in line).encode()}
    files = edited(files, "collections/sessions.md", "    source_page: {type: link, relation: vault.reading_note}\n", "")
    files = edited(files, "collections/books.md", "One row per book. Log a reading session in [[@sessions]] and record what you thought in [[@opinions]].", "One row per book.")
    source = write_folder(tmp_path, files)

    result = pack_plan.preview(vault, source, None, surface="local")

    assert result["preconditions"] == [] and result["plan_id"]
    assert result["diagnostics"]["storage"] == "markdown-items"


def test_a_skill_that_only_the_commit_refuses_fails_at_preview_too(service, tmp_path):  # noqa: F811
    # `type: procedure` passes the writer's dry run and is refused at commit, which left an install that could never finish.
    files = edited(files_of("v1"), "skills/reading/SKILL.md", "description:", "type: procedure\ndescription:")
    source = write_folder(tmp_path, files)
    wait_for_files_at_rest(service)
    before = tree(service.root)

    with pytest.raises(PackError) as refused:
        preview_in_store(service, source)

    assert refused.value.code == "PACK_SKILL_REFUSED" and "reading" in str(refused.value)
    assert tree(service.root) == before


def test_a_manifest_path_that_create_refuses_as_a_case_variant_fails_at_preview(service, tmp_path):  # noqa: F811
    # Create refuses a collection whose manifest differs from an existing one only by case; preview must too, or install stops half way.
    source = write_folder(tmp_path, files_of("v1"))
    variant = service.root / kbdir.managed_join("Records/Reading/BOOKS/_collection.md")
    variant.parent.mkdir(parents=True)
    variant.write_text("---\ntitle: Other\n---\n")
    wait_for_files_at_rest(service)
    before = tree(service.root)

    with pytest.raises(PackError) as refused:
        preview_in_store(service, source)

    assert refused.value.code == "CREATE_ONLY_CONFLICT"
    assert tree(service.root) == before
