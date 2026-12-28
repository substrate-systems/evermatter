"""Export: a pack built from selected parts carries no identity or row, refuses what cannot travel, and lists what the user accepts.

A temporary file vault is enough for most cases: export reads a collection's manifest, a skill page and the vault's person
pages, never a row. The reading-list cases need the collection store, because that pack's collections reference each other.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest
from conftest import _drain_background_threads
from domain_pack_support import files_of, in_store, rendered, settled, write_folder  # noqa: F401
from starlette.testclient import TestClient
from test_collection_store_service import service as service  # noqa: F401
from test_collection_store_writer import CID, KEY, create, manifest_path, store  # noqa: F401
from test_domain_packs_install import confirmed_install
from test_latency_gate import _seed_freshness_live

from evermatter import (
    activation_conventions,
    commands,
    context_catalogue,
    epistemic_graph,
    find,
    freshness,
    record_memory,
    semantic_contract,
    server,
    structured_collections,
    upload_tokens,
    working_set_index,
    working_set_runtime,
    writer_lease,
)
from evermatter import (
    vault as vault_module,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.collection_store.preview import preview_store
from evermatter.domain_packs import export as pack_export
from evermatter.domain_packs import format as pack_format
from evermatter.domain_packs import install as pack_install
from evermatter.domain_packs import plan as pack_plan
from evermatter.domain_packs import upgrade as pack_upgrade
from evermatter.domain_packs.errors import PackError
from evermatter.governance import egress
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.vault import content_hash

NOTES_PAGE = "Knowledge Base/Records/Notes/_collection.md"
SKILL_PAGE = "Knowledge Base/Skills/note-keeper/SKILL.md"
EXPORT_ZIP = "Knowledge Base/_Packs/exports/note-pack-1.0.0.zip"
PEOPLE = "Knowledge Base/Entities/People"
ADA = f"{PEOPLE}/Ada Lovelace.md"
GRACE = f"{PEOPLE}/Grace Hopper.md"
NOTE_PACK = {
    "pack.yaml": (
        b"pack_format: 1\nid: note-pack\nversion: 1.0.0\ntitle: Note pack\ndescription: Keep small notes.\n"
        b"parts:\n"
        b"  - {id: notes, kind: collection, file: collections/notes.md, path: Records/Notes}\n"
        b"  - {id: keeper, kind: skill, file: skills/keeper/SKILL.md, path: Skills/note-keeper}\n"
    ),
    "collections/notes.md": (
        b"---\ntype: collection\ntitle: Pack notes\nsemantic_profile: records\ncollection_version: 1\nschema_version: 1\n"
        b"lifecycle: active\nitem_schema:\n  natural_key: [note_key]\n  fields:\n    note_key: {type: string, required: true}\n"
        b"    mood: {type: string}\ncapture:\n  method: '@keeper'\n---\n\nSmall notes, kept by [[@keeper]].\n"
    ),
    "skills/keeper/SKILL.md": (
        b"---\nname: note-keeper\ndescription: Use when the user wants a small note kept.\nstatus: active\n---\n\n"
        b"# Note keeper\n\n1. Add the note to [[@notes]].\n"
    ),
}


def installed_notes(vault_root: Path, tmp_path: Path, files=None) -> dict:
    source = write_folder(tmp_path, files or NOTE_PACK)
    plan = pack_plan.preview(vault_root, source, None, surface="local")
    return pack_install.install(vault_root, source, None, plan["plan_id"], surface="local")


def export(vault_root: Path, **overrides):
    arguments = {"pack_id": "note-pack", "version": "1.0.0", "title": "Note pack", "description": "Keep small notes.",
                 "collections": [{"ref": NOTES_PAGE, "id": "notes"}], "skills": [{"ref": SKILL_PAGE, "id": "keeper"}],
                 "surface": "local", **overrides}
    return pack_export.export(vault_root, **arguments)


def exported_pack(vault_root: Path, path: str = EXPORT_ZIP) -> pack_format.Pack:
    return pack_format.read_zip((vault_root / path).read_bytes())


def write_skill(vault_root: Path, name: str, description: str, body: str, *, rel: str = SKILL_PAGE) -> None:
    page = vault_root / rel
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n", encoding="utf-8")


def person(vault_root: Path, rel: str, *, aliases: str = "") -> None:
    page = vault_root / rel
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: entity\nentity_type: person\nstatus: active\n{aliases}---\n\n# {page.stem}\n\n## Summary\n\n{page.stem}.\n",
        encoding="utf-8",
    )


def mark_owner(vault_root: Path, rel: str) -> None:
    commands.op_edit_memory(
        vault_root, path=rel, why="mark the owner's page",
        operation={"kind": "patch_frontmatter", "field": "self", "value": True,
                   "expected_hash": content_hash((vault_root / rel).read_text(encoding="utf-8"))},
    )


def identify_owner(vault_root: Path, rel: str = ADA) -> None:
    person(vault_root, rel)
    mark_owner(vault_root, rel)
    fold_catalogue(vault_root)


def fold_catalogue(vault_root: Path) -> None:
    """Fold the vault into the context catalogue, as the background upkeep does after a write: the owner check reads it."""
    _drain_background_threads()
    _seed_freshness_live(vault_root)
    epistemic_graph.EpistemicGraphIndex(vault_root).rebuild_all()
    checkpoint = freshness.live_recall_checkpoint(vault_root, "kb")
    assert checkpoint is not None
    working_set_index.WorkingSetIndex(vault_root).rebuild(freshness_stamp=working_set_runtime.name_lookup_stamp(checkpoint))
    context_catalogue.ContextCatalogue(vault_root).rebuild()


def test_an_installed_pack_exports_as_the_pack_it_came_from_without_identity_storage_status_or_rows(vault, tmp_path):
    files = {**NOTE_PACK, "skills/keeper/SKILL.md": NOTE_PACK["skills/keeper/SKILL.md"].replace(
        b"small note kept.", b"small note kept in [[@notes]].")}
    installed = installed_notes(vault, tmp_path, files)
    person(vault, ADA)
    mark_owner(vault, ADA)
    collection = next(part["target"] for part in installed["parts"] if part["part"] == "notes")
    commands.op_record_memory(vault, action="append", collection=collection, item={"note_key": "first", "mood": "row-only-mood"}, why="test")
    fold_catalogue(vault)
    capability = {"id": "deliver-notes", "description": "Deliver a note.", "optional": True,
                  "used_by": ["keeper"], "without_it": "Save the note for later."}

    result = export(vault, capabilities=[capability])

    assert result["written"], result
    assert result["path"] == EXPORT_ZIP and not result["refused"]
    pack = exported_pack(vault)
    assert [item.as_dict() for item in pack.capabilities] == [capability]
    original = pack_format.parse(files)
    for part_id in ("notes", "keeper"):
        # The pack file declared the skill's status; the exported skill leaves it to the importing vault.
        declared = {key: value for key, value in original.part(part_id).frontmatter.items() if key != "status"}
        assert pack.part(part_id).frontmatter == declared
        assert pack.part(part_id).body == original.part(part_id).body
    # The vault's pages carry an identity, a storage block and a status that the exported text must not.
    page_text = (vault / NOTES_PAGE).read_text(encoding="utf-8")
    assert "storage:" in page_text and "status: active" in (vault / SKILL_PAGE).read_text(encoding="utf-8")
    assert b"row-only-mood" not in b"".join(pack.files.values())


def test_install_and_upgrade_read_a_file_collection_by_its_recorded_path(vault, tmp_path, monkeypatch):
    def unexpected_discovery(*_args, **_kwargs):
        pytest.fail("A file-backed install and upgrade must use the planned manifest path.")

    monkeypatch.setattr(structured_collections, "discover_collections", unexpected_discovery)
    installed_notes(vault, tmp_path)
    upgraded = {
        **NOTE_PACK,
        "pack.yaml": NOTE_PACK["pack.yaml"].replace(b"1.0.0", b"2.0.0"),
        "collections/notes.md": NOTE_PACK["collections/notes.md"].replace(b"Small notes", b"Daily notes"),
    }
    source = write_folder(tmp_path, upgraded, "v2")

    shown = pack_plan.preview(vault, source, None, surface="local")

    assert shown["plan_id"]
    assert next(item["action"] for item in shown["parts"] if item["part"] == "notes") == "apply"
    result = pack_upgrade.upgrade(vault, source, plan_id=shown["plan_id"], surface="local")
    assert result["held"] == [] and "Daily notes" in (vault / NOTES_PAGE).read_text()


def test_upgrade_preview_leaves_a_moved_collection_unconfirmed_while_the_index_is_cold(vault, tmp_path, monkeypatch):
    installed_notes(vault, tmp_path)
    original = vault / NOTES_PAGE
    moved = original.parent.with_name("Moved notes")
    original.parent.rename(moved)
    upgraded = {**NOTE_PACK, "pack.yaml": NOTE_PACK["pack.yaml"].replace(b"1.0.0", b"2.0.0")}
    source = write_folder(tmp_path, upgraded, "v2")
    monkeypatch.setattr(semantic_contract, "current_reference_identity_snapshot", lambda *_args, **_kwargs: None)

    shown = pack_plan.preview(vault, source, None, surface="local")

    assert shown["plan_id"] is None
    assert any(part["part"] == "notes" and "collection moved" in part["fix"] for part in shown["needs"])


def test_upgrade_confirmation_survives_the_resolver_warming(vault, tmp_path, monkeypatch):
    installed_notes(vault, tmp_path)
    topic = vault / "Knowledge Base/Notes/Topic.md"
    topic.parent.mkdir(parents=True, exist_ok=True)
    topic.write_text("# Topic\n")
    skill = "skills/keeper/SKILL.md"
    upgraded = {
        **NOTE_PACK,
        "pack.yaml": NOTE_PACK["pack.yaml"].replace(b"1.0.0", b"2.0.0"),
        skill: NOTE_PACK[skill] + b"\nRead [[Notes/Topic.md]] before the next note.\n",
    }
    source = write_folder(tmp_path, upgraded, "v2")
    resolver = vault_module.WikilinkResolver(vault)
    monkeypatch.setattr(find, "borrow_preview_resolver", lambda *_args, **_kwargs: None)
    shown = pack_plan.preview(vault, source, None, surface="local")
    assert shown["plan_id"]

    monkeypatch.setattr(find, "borrow_preview_resolver", lambda *_args, **_kwargs: resolver)
    upgraded = pack_upgrade.upgrade(vault, source, None, shown["plan_id"], surface="local")

    assert not upgraded["held"] and "before the next note" in (vault / SKILL_PAGE).read_text()


def plain_collection(vault_root: Path, *, method: str = "", body: str = "A few notes.") -> str:
    """A file-mode collection of the vault's own, with an optional capture method and a prose body."""
    capture = f"capture:\n  method: '{method}'\n" if method else ""
    manifest = (
        "---\ntype: collection\ntitle: My notes\nsemantic_profile: records\ncollection_version: 1\nschema_version: 1\n"
        "lifecycle: active\nstorage: {strategy: markdown-items, source: Entries, format_version: 1}\n"
        "item_schema:\n  natural_key: [note_key]\n  fields:\n    note_key: {type: string, required: true}\n"
        f"{capture}---\n\n{body}\n"
    )
    page = "Knowledge Base/Records/My notes/_collection.md"
    commands.op_record_memory(vault_root, action="create", manifest_path=page, manifest_text=manifest, why="test")
    return page


def test_a_method_and_a_link_that_leave_the_selection_refuse_the_export_and_name_each_place(vault):
    write_skill(vault, "other-keeper", "Use when another note is kept.", "Keep it.", rel="Knowledge Base/Skills/other-keeper/SKILL.md")
    page = plain_collection(vault, method="[[Skills/other-keeper/SKILL]]", body="First line.\nSee [[Some other page]] for more.")
    identify_owner(vault)

    result = export(vault, collections=[page], skills=[])

    assert not result["written"] and result["status"] == "refused"
    assert not (vault / EXPORT_ZIP).exists()
    found = {item["kind"]: item for item in result["refused"]}
    assert found["method_outside"]["where"] == "capture.method" and "Add the skill" in found["method_outside"]["fix"]
    assert found["link_outside"]["where"] == "body line 2" and found["link_outside"]["found"] == "Some other page"
    assert result["not_covered"]


def test_an_outside_link_in_a_skill_names_the_exact_field_to_edit(vault):
    write_skill(vault, "note-keeper", "Keep notes in [[Records/Outside/_collection]].", "Keep a short note.")
    identify_owner(vault)
    result = export(vault, collections=[])
    assert not result["written"]
    assert [(item["kind"], item["where"]) for item in result["refused"]] == [("link_outside", "description")]


def test_a_url_is_listed_with_an_id_and_the_zip_is_written_only_on_the_call_that_accepts_it(vault):
    write_skill(vault, "note-keeper", "Use when a note is kept.", "Read https://notes.example/guide first.")
    identify_owner(vault)

    first = export(vault, collections=[], pack_id="note-pack")

    (url,) = first["listed"]
    assert first["status"] == "needs_acceptance" and not (vault / EXPORT_ZIP).exists()
    assert url["kind"] == "url" and url["found"] == "https://notes.example/guide" and url["part"] == "keeper"
    second = export(vault, collections=[], accept=[url["id"]])
    assert second["written"] and (vault / EXPORT_ZIP).is_file()
    assert [item["id"] for item in second["listed"]] == [url["id"]]


def test_the_owner_name_in_a_skill_description_refuses_the_export_and_names_the_field(vault):
    identify_owner(vault)
    write_skill(vault, "note-keeper", "Use when Ada Lovelace wants a note kept.", "Keep it.")

    result = export(vault, collections=[])

    assert not result["written"] and not (vault / EXPORT_ZIP).exists()
    (refusal,) = result["refused"]
    assert (refusal["kind"], refusal["part"], refusal["where"], refusal["found"]) == ("owner_name", "keeper", "description", "Ada Lovelace")
    assert "neutral example" in refusal["fix"]


def test_the_owner_name_in_a_folder_path_or_an_id_slug_refuses_the_export(vault):
    identify_owner(vault)
    write_skill(vault, "ada-lovelace-reading", "Keep a small note.", "Keep it.", rel="Knowledge Base/Skills/Ada Lovelace/SKILL.md")

    result = export(vault, collections=[], skills=[{"ref": "Knowledge Base/Skills/Ada Lovelace/SKILL.md", "id": "ada-lovelace-reading"}])

    assert not result["written"] and not (vault / EXPORT_ZIP).exists()
    found = {(item["kind"], item["where"], item["found"]) for item in result["refused"]}
    assert ("owner_name", "parts[0].path", "Ada Lovelace") in found
    assert ("owner_name", "parts[0].id", "ada-lovelace") in found


def test_an_alias_of_the_owner_in_prose_refuses_the_export(vault):
    nested = Path(ADA).parent / "Nested" / Path(ADA).name
    person(vault, nested.as_posix(), aliases="aliases: [Countess Ada]\n")
    mark_owner(vault, nested.as_posix())
    fold_catalogue(vault)
    write_skill(vault, "note-keeper", "Use when a note is kept.", "Greet the Countess Ada first.")

    result = export(vault, collections=[])

    (refusal,) = result["refused"]
    assert (refusal["kind"], refusal["where"], refusal["found"]) == ("owner_name", "body line 1", "Countess Ada")


@pytest.mark.parametrize(("spelling", "found"), [
    ("Grace Hopper", "Grace Hopper"), ("Grace-Hopper", "Grace-Hopper"),
    ("Grace%20Hopper", "Grace Hopper"), ("GraceHopper", "GraceHopper"),
])
def test_another_persons_name_in_prose_is_listed_and_a_page_of_a_type_without_self_identity_is_not(vault, spelling, found):
    person(vault, ADA)
    mark_owner(vault, ADA)
    person(vault, GRACE)
    concept = vault / "Knowledge Base/Entities/Concepts/Rolling Review.md"
    concept.parent.mkdir(parents=True, exist_ok=True)
    concept.write_text("---\ntype: entity\nentity_type: concept\nstatus: active\n---\n\n# Rolling Review\n\n## Summary\n\nA habit.\n", encoding="utf-8")
    write_skill(vault, "note-keeper", "Use when a note is kept.", f"Ask {spelling}. Run the Rolling Review weekly.")
    fold_catalogue(vault)

    result = export(vault, collections=[])

    (name,) = result["listed"]
    assert (name["kind"], name["found"], name["of"]) == ("name", found, "Grace Hopper")
    assert result["status"] == "needs_acceptance" and not (vault / EXPORT_ZIP).exists()


def test_an_owner_page_that_is_not_identified_is_listed_because_the_owner_check_did_not_run(vault):
    person(vault, GRACE)
    write_skill(vault, "note-keeper", "Use when a note is kept.", "Keep it.")
    fold_catalogue(vault)

    result = export(vault, collections=[])

    (unchecked,) = result["listed"]
    assert unchecked["kind"] == "owner_unchecked" and unchecked["found"] == "unidentified" and "owner" in unchecked["fix"]
    assert result["status"] == "needs_acceptance"


def test_an_activation_skip_leaves_a_listed_gap_in_an_export(vault):
    person(vault, ADA)
    mark_owner(vault, ADA)
    person(vault, GRACE)
    write_skill(vault, "note-keeper", "Use when a note is kept.", "Ask Grace Hopper.")
    override = activation_conventions.override_path(vault)
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text("anchors:\n  add_skip_folders: [Grace Hopper.md]\n", encoding="utf-8")
    fold_catalogue(vault)

    result = export(vault, collections=[])

    (gap,) = result["listed"]
    assert gap["kind"] == "names_unchecked"
    assert result["status"] == "needs_acceptance" and not (vault / EXPORT_ZIP).exists()


# The backslash path is built with chr(92): a doubled backslash in the source reads as a network share to the privacy scan.
@pytest.mark.parametrize("path", [chr(92).join(["C:", "Users", "example", "notes"]), "Knowledge Base/Records/Private/_collection"])
def test_a_drive_path_and_a_vault_path_in_prose_refuse_the_export(vault, path):
    identify_owner(vault)
    write_skill(vault, "note-keeper", "Use when a note is kept.", f"The notes live at {path} on the machine.")

    result = export(vault, collections=[])

    (refusal,) = result["refused"]
    assert refusal["kind"] == "vault_path" and refusal["where"] == "body line 1"


def accepted_export(vault_root: Path, **overrides) -> dict:
    """Export a skill-only pack with every listed id accepted: the owner check cannot run in a vault without a catalogue."""
    write_skill(vault_root, "note-keeper", "Use when a note is kept.", "Keep it.")
    first = export(vault_root, collections=[], **overrides)
    return export(vault_root, collections=[], accept=[item["id"] for item in first["listed"]], **overrides)


def test_the_cli_writes_the_zip_to_a_local_folder_and_the_vault_keeps_the_same_bytes(vault, tmp_path):
    destination = tmp_path / "out"
    destination.mkdir()

    result = accepted_export(vault, to=str(destination))

    local = destination / "note-pack-1.0.0.zip"
    assert result["written"] and result["local_path"] == str(local)
    assert local.read_bytes() == (vault / EXPORT_ZIP).read_bytes()


def test_a_remote_call_cannot_write_to_a_host_path_and_nothing_is_written(vault, tmp_path):
    write_skill(vault, "note-keeper", "Use when a note is kept.", "Keep it.")

    with pytest.raises(PackError) as refused:
        export(vault, collections=[], to=str(tmp_path / "out.zip"), surface="mcp")

    assert refused.value.code == "PACK_SOURCE_NOT_ALLOWED" and "file download" in refused.value.fix
    assert not (tmp_path / "out.zip").exists() and not (vault / EXPORT_ZIP).exists()


def test_a_local_path_that_exists_is_never_overwritten_and_leaves_no_zip_in_the_vault(vault, tmp_path):
    taken = tmp_path / "taken.zip"
    taken.write_bytes(b"the user's own file")
    write_skill(vault, "note-keeper", "Use when a note is kept.", "Keep it.")
    first = export(vault, collections=[])

    with pytest.raises(PackError) as refused:
        export(vault, collections=[], to=str(taken), accept=[item["id"] for item in first["listed"]])

    assert refused.value.code == "PACK_EXPORT_PATH_INVALID" and taken.read_bytes() == b"the user's own file"
    assert not (vault / EXPORT_ZIP).exists()


def test_a_second_export_of_the_same_version_replaces_the_first_zip(vault):
    accepted_export(vault)
    write_skill(vault, "note-keeper", "Use when a note is kept, in a new way.", "Keep it, then say so.")
    first = export(vault, collections=[])

    second = export(vault, collections=[], accept=[item["id"] for item in first["listed"]])

    assert second["written"]
    assert "in a new way" in exported_pack(vault).part("keeper").frontmatter["description"]


def test_a_failed_replacement_preserves_the_previous_export(vault, monkeypatch):
    accepted_export(vault)
    previous = (vault / EXPORT_ZIP).read_bytes()
    write_skill(vault, "note-keeper", "Use when a note is kept, in a new way.", "Keep it, then say so.")
    first = export(vault, collections=[])
    publish = vault_module.held_fs.publish_bytes

    def full_disk(filesystem, directory, leaf, data, **kwargs):
        if leaf == Path(EXPORT_ZIP).name:
            return vault_module.held_fs.HeldResult(error=vault_module.held_fs.HeldFsError("IO_REFUSED", "disk is full"))
        return publish(filesystem, directory, leaf, data, **kwargs)

    monkeypatch.setattr(vault_module.held_fs, "publish_bytes", full_disk)
    with pytest.raises(PackError, match="zip could not be published"):
        export(vault, collections=[], accept=[item["id"] for item in first["listed"]])

    assert (vault / EXPORT_ZIP).read_bytes() == previous


@pytest.mark.skipif(os.name != "posix", reason="inject a POSIX directory sync failure after rename")
def test_export_reports_a_readable_replacement_when_directory_sync_fails(vault, monkeypatch):
    from evermatter import _held_fs_posix

    accepted_export(vault)
    write_skill(vault, "note-keeper", "Keep a note with new wording.", "New workflow.")
    preview = export(vault, collections=[])
    replace, fsync = _held_fs_posix._replace, _held_fs_posix._fsync
    replaced = False

    def observe_replace(*args, **kwargs):
        nonlocal replaced
        result = replace(*args, **kwargs)
        if args[1] == Path(EXPORT_ZIP).name:
            replaced = True
        return result

    def fail_directory_sync(descriptor):
        if replaced:
            raise OSError(errno.EIO, "directory sync interrupted after publication")
        return fsync(descriptor)

    monkeypatch.setattr(_held_fs_posix, "_replace", observe_replace)
    monkeypatch.setattr(_held_fs_posix, "_fsync", fail_directory_sync)
    result = export(vault, collections=[], accept=[item["id"] for item in preview["listed"]])

    assert result["written"] is True and result["durability"] == "unknown"
    assert "new wording" in exported_pack(vault).part("keeper").frontmatter["description"]


def test_a_selected_title_cannot_substitute_for_an_unselected_link_target(vault):
    (vault / "Knowledge Base/note-keeper.md").write_text("The unselected note.\n")
    write_skill(vault, "note-keeper", "Keep a note.", "Read [[note-keeper]].")

    result = export(vault, collections=[])

    assert not result["written"] and any(item["kind"] == "link_outside" for item in result["refused"])


def test_an_unverified_short_link_never_scans_reference_owners(vault, monkeypatch):
    from evermatter import memory_refs, page_ids

    short_id = "abcde23.abcd"
    assert page_ids.is_page_id(short_id)
    write_skill(vault, "note-keeper", "Keep a note.", f"Read [[{short_id}]].")

    def unexpected_scan(*_args, **_kwargs):
        pytest.fail("export walked the vault to resolve a short link")

    monkeypatch.setattr(memory_refs, "scan_reference_owners", unexpected_scan)
    monkeypatch.setattr(memory_refs, "scan_page_ids", unexpected_scan)
    exported = export(vault, collections=[])

    assert not exported["written"] and any(item["kind"] == "link_outside" for item in exported["refused"])
    with pytest.raises(PackError, match="unavailable for export"):
        export(vault, collections=[], skills=[short_id])
    # The refusal names the place in the caller's own list, so the caller knows which skill to correct.
    with pytest.raises(PackError, match="skill selection 2 is unavailable"):
        export(vault, collections=[], skills=[SKILL_PAGE, short_id])


def test_an_unverified_file_collection_identity_does_not_discover_collections(vault, monkeypatch):
    identity = "00000000-0000-4000-8000-000000000001"

    def unexpected_discovery(*_args, **_kwargs):
        pytest.fail("export walked the vault to resolve a collection identity")

    monkeypatch.setattr(structured_collections, "discover_collections", unexpected_discovery)

    with pytest.raises(PackError, match="exact vault path"):
        export(vault, collections=[identity], skills=[])


def test_an_oversized_export_is_refused_before_it_opens_the_selected_pages(vault):
    absent_skills = [f"Knowledge Base/Skills/example-{index}/SKILL.md" for index in range(pack_format.MAX_PARTS + 1)]

    with pytest.raises(PackError) as error:
        export(vault, collections=[], skills=absent_skills)

    assert error.value.code == "PACK_TOO_LARGE"


def test_export_preserves_a_file_release_ceiling_for_the_owner(vault):
    write_skill(vault, "note-keeper", "Keep a small note.", "A private instruction.")
    set_owner_export_ceiling(vault, "Skills/note-keeper/**")
    owner = owner_principal(surface="mcp")
    selection = {"version": "1.0.0", "title": "Note pack", "description": "Keep small notes.", "skills": [SKILL_PAGE]}

    with request_scope(owner):
        assert egress.unrestricted_content_access(vault, owner)
        assert egress.release_level_for(vault, SKILL_PAGE, record=False) == 2
        with pytest.raises(OpError) as error:
            commands.op_manage_packs(vault, "export", pack="note-pack", selection=selection)

    assert error.value.code == "PACK_EXPORT_SELECTION_UNAVAILABLE"
    assert not (vault / EXPORT_ZIP).exists()


def set_owner_export_ceiling(vault, relative):
    governance = vault / "Knowledge Base/_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(exist_ok=True)
    (governance / "scopes/skill.yaml").write_text(
        f'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\npaths: ["{relative}"]\n'
    )
    (governance / "rules/owner.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
        'audience: owner\nceiling: 2\n'
    )


def test_export_preserves_the_release_ceiling_of_the_selected_vocabulary_overlay(vault, tmp_path):
    source = write_folder(tmp_path, {
        "pack.yaml": (b"pack_format: 1\nid: reading-relations\nversion: 1.0.0\ntitle: Reading relations\n"
                      b"description: Relations for reading.\nparts:\n"
                      b"  - {id: relations, kind: vocabulary, file: vocabulary/relations.yaml, registry: relations}\n"),
        "vocabulary/relations.yaml": files_of("v1")["vocabulary/relations.yaml"],
    })
    owner = owner_principal(surface="mcp")
    with request_scope(owner):
        pack_install.install(vault, source, plan_id=pack_plan.preview(vault, source, None, surface="local")["plan_id"], surface="local")
    set_owner_export_ceiling(vault, "_Schema/relation-registry.yaml")
    selection = {"version": "1.0.0", "title": "Note pack", "description": "Keep small notes.",
                 "vocabulary": {"relations": ["vault.reading_note"]}}

    with request_scope(owner):
        assert egress.unrestricted_content_access(vault, owner)
        assert egress.release_level_for_path_only(vault, "Knowledge Base/_Schema/relation-registry.yaml") == 2
        with pytest.raises(OpError) as error:
            commands.op_manage_packs(vault, "export", pack="note-pack", selection=selection)

    assert error.value.code == "PACK_EXPORT_SELECTION_UNAVAILABLE"
    assert not (vault / EXPORT_ZIP).exists()


def test_export_refuses_an_oversized_skill_before_parsing_its_text(vault):
    write_skill(vault, "note-keeper", "Keep a note.", "*" * pack_format.MAX_PART_BYTES)

    with pytest.raises(PackError, match="unavailable for export") as oversized:
        export(vault, collections=[], skills=[SKILL_PAGE])

    assert not (vault / EXPORT_ZIP).exists()

    set_owner_export_ceiling(vault, "Skills/note-keeper/**")
    with request_scope(owner_principal(surface="mcp")), pytest.raises(PackError) as withheld:
        export(vault, collections=[], skills=[SKILL_PAGE])

    assert withheld.value.code == "PACK_EXPORT_SELECTION_UNAVAILABLE"
    assert str(oversized.value) == str(withheld.value)
    assert not (vault / EXPORT_ZIP).exists()

    # Through the command, the reply also hides withheld names, and still must not tell the two cases apart.
    command = next(item for item in commands.product_commands_for("mcp") if item.name == "manage_packs")
    selection = {"version": "1.0.0", "title": "Note pack", "description": "Keep small notes.", "skills": [SKILL_PAGE]}
    replies = []
    for page_exists in (True, False):
        if not page_exists:
            (vault / SKILL_PAGE).unlink()
        with request_scope(owner_principal(surface="mcp")), pytest.raises(OpError) as refused:
            writer_lease.invoke_command(command, vault, action="export", pack="note-pack", selection=selection)
        replies.append((refused.value.code, refused.value.message, refused.value.remediation))
    assert replies[0] == replies[1]


def test_a_collection_still_being_set_up_refuses_export_as_busy_not_as_a_wrong_selection(vault, tmp_path, monkeypatch):
    # A new collection answers busy until its setup finishes; an agent told to fix its selection would drop a valid path.
    installed_notes(vault, tmp_path)
    _drain_background_threads()

    def still_publishing(*_args, **_kwargs):
        raise OpError("COLLECTION_STORE_BUSY", "this collection's create is finishing its publication", "Retry shortly.")

    monkeypatch.setattr(record_memory, "collection_manifests_for_export", still_publishing)
    command = next(item for item in commands.product_commands_for("mcp") if item.name == "manage_packs")
    selection = {"version": "1.0.0", "title": "Note pack", "description": "Keep small notes.",
                 "collections": [{"ref": NOTES_PAGE, "id": "notes"}]}
    with request_scope(owner_principal(surface="mcp")), pytest.raises(OpError) as error:
        writer_lease.invoke_command(command, vault, action="export", pack="note-pack", selection=selection)

    assert error.value.code == "COLLECTION_STORE_BUSY", error.value
    assert not (vault / EXPORT_ZIP).exists()


@pytest.mark.parametrize("refusal", [
    OpError("COLLECTION_STORE_UNAVAILABLE", "the store is stopping", "Retry shortly."),
    CollectionStoreError("COLLECTION_STORE_PUBLICATION_HELD", "this collection's publication is held"),
], ids=["unavailable", "publication-held"])
def test_a_store_refusal_other_than_busy_is_not_reported_as_a_wrong_selection(vault, tmp_path, monkeypatch, refusal):
    installed_notes(vault, tmp_path)
    _drain_background_threads()

    def store_refuses(*_args, **_kwargs):
        raise refusal

    monkeypatch.setattr(record_memory, "collection_manifests_for_export", store_refuses)
    command = next(item for item in commands.product_commands_for("mcp") if item.name == "manage_packs")
    selection = {"version": "1.0.0", "title": "Note pack", "description": "Keep small notes.",
                 "collections": [{"ref": NOTES_PAGE, "id": "notes"}]}
    with request_scope(owner_principal(surface="mcp")), pytest.raises(OpError) as error:
        writer_lease.invoke_command(command, vault, action="export", pack="note-pack", selection=selection)

    assert error.value.code == "PACK_EXPORT_STORE_REFUSED", error.value
    assert "selection was not refused" in error.value.remediation and error.value.details["store_code"] == refusal.code
    assert not (vault / EXPORT_ZIP).exists()


def test_export_command_keeps_an_unreadable_manifest_bounded_and_its_refusal_uniform(vault, tmp_path, monkeypatch):
    installed_notes(vault, tmp_path)
    # Finish indexing from the install before observing reads from the export.
    _drain_background_threads()
    page = vault / NOTES_PAGE
    manifest = page.read_bytes()
    page.write_bytes(manifest + b"Note.\n" * (pack_format.MAX_PART_BYTES // 6))
    set_owner_export_ceiling(vault, "Skills/note-keeper/**")
    command = next(item for item in commands.product_commands_for("mcp") if item.name == "manage_packs")
    selection = {"version": "1.0.0", "title": "Note pack", "description": "Keep small notes.",
                 "collections": [{"ref": NOTES_PAGE, "id": "notes"}]}
    full_reads = []
    read_bytes = Path.read_bytes

    def observe_read(path):
        if path == page:
            full_reads.append(path)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", observe_read)

    def refusal():
        with request_scope(owner_principal(surface="mcp")), pytest.raises(OpError) as error:
            writer_lease.invoke_command(command, vault, action="export", pack="note-pack", selection=selection)
        result = error.value.as_public_dict()
        result.pop("request_id", None)
        return result

    oversized = refusal()
    assert not full_reads
    page.unlink()
    missing = refusal()
    page.write_bytes(manifest)
    set_owner_export_ceiling(vault, "Records/Notes/**")
    withheld = refusal()

    assert "collection 1" in missing["message"]
    assert "exact vault path" in missing["remediation"] and "file limit" in missing["remediation"]
    assert oversized == missing == withheld
    assert not (vault / EXPORT_ZIP).exists()


@pytest.mark.parametrize(("pack", "invalid_selection", "code"), [
    pytest.param("note-pack", {"vocabulary": {SKILL_PAGE: []}}, "PACK_EXPORT_SELECTION_INVALID", id="registry"),
    pytest.param("note-pack", {"vocabulary": {"relations": [SKILL_PAGE]}}, "PACK_EXPORT_SELECTION_INVALID", id="key"),
    pytest.param("note-pack", {"vocabulary": {"relations": [{"ref": SKILL_PAGE}]}},
                 "PACK_EXPORT_SELECTION_INVALID", id="malformed-key"),
    pytest.param("note-pack", {SKILL_PAGE: []}, "PACK_EXPORT_SELECTION_INVALID", id="field"),
    pytest.param("note-pack", {"collections": [SKILL_PAGE, {}]}, "PACK_EXPORT_SELECTION_INVALID", id="malformed-part"),
    pytest.param("SKILL.md", {"skills": [SKILL_PAGE]}, "PACK_MANIFEST_INVALID", id="pack-id"),
    pytest.param("note-pack\n", {"skills": [SKILL_PAGE]}, "PACK_MANIFEST_INVALID", id="pack-id-newline"),
    pytest.param("note-pack", {"skills": [SKILL_PAGE], "version": "SKILL.md"}, "PACK_MANIFEST_INVALID", id="version"),
    pytest.param("note-pack", {"skills": [SKILL_PAGE], "version": "1.0.0\n"}, "PACK_MANIFEST_INVALID", id="version-newline"),
    pytest.param("note-pack", {"skills": [{"ref": SKILL_PAGE, "id": "SKILL.md"}]}, "PACK_PART_INVALID", id="part-id"),
    pytest.param("note-pack", {"skills": [{"ref": SKILL_PAGE, "id": "keeper\n"}]}, "PACK_PART_INVALID", id="part-id-newline"),
    pytest.param("note-pack", {"skills": [SKILL_PAGE], "capabilities": [{"id": "SKILL.md"}]},
                 "PACK_CAPABILITY_INVALID", id="incomplete-capability"),
    pytest.param("note-pack", {"skills": [SKILL_PAGE], "capabilities": [{
        "id": "deliver-notes", "description": "Deliver a note.", "optional": True,
        "used_by": ["SKILL.md"], "without_it": "Save the note for later.",
    }]}, "PACK_CAPABILITY_INVALID", id="invalid-skill-reference"),
])
def test_invalid_export_metadata_returns_a_structured_refusal_without_reopening_a_file(vault, monkeypatch, pack, invalid_selection, code):
    write_skill(vault, "note-keeper", "Keep a small note.", "A private instruction.")
    set_owner_export_ceiling(vault, "Records/Private/**")
    command = next(item for item in commands.product_commands_for("mcp") if item.name == "manage_packs")
    selection = {"version": "1.0.0", "title": "Note pack", "description": "Keep small notes.", **invalid_selection}
    read_bytes = Path.read_bytes
    full_reads = []

    def observe_read(path):
        if path == vault / SKILL_PAGE:
            full_reads.append(path)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", observe_read)
    with request_scope(owner_principal(surface="mcp")), pytest.raises(OpError) as error:
        writer_lease.invoke_command(command, vault, action="export", pack=pack, selection=selection)

    assert error.value.code == code
    assert not full_reads
    assert not any((vault / EXPORT_ZIP).parent.glob("*.zip"))


def test_export_rejects_a_fullwidth_version_without_replacing_the_ascii_zip(vault):
    write_skill(vault, "note-keeper", "Keep a small note.", "Keep the note ready.")
    identify_owner(vault)
    command = next(item for item in commands.product_commands_for("mcp") if item.name == "manage_packs")
    selection = {"version": "2.0.0", "title": "Note pack", "description": "Keep small notes.", "skills": [SKILL_PAGE]}

    with request_scope(owner_principal(surface="mcp")):
        published = writer_lease.invoke_command(command, vault, action="export", pack="note-pack", selection=selection)
        assert published["written"] is True
        path = vault / published["path"]
        original = path.read_bytes()
        with pytest.raises(OpError) as refusal:
            writer_lease.invoke_command(command, vault, action="export", pack="note-pack",
                                        selection={**selection, "version": "２.０.０", "description": "Keep a longer note."})

    assert refusal.value.code == "PACK_MANIFEST_INVALID"
    assert path.name == "note-pack-2.0.0.zip"
    assert path.read_bytes() == original


@pytest.mark.skipif(os.name != "posix", reason="emulate a case-insensitive filesystem through the POSIX adapter")
def test_export_preserves_a_differently_cased_zip_on_a_case_insensitive_filesystem(vault, monkeypatch):
    from evermatter import _held_fs_posix

    write_skill(vault, "note-keeper", "Keep a small note.", "Keep the note ready.")
    identify_owner(vault)
    published = export(vault, collections=[], version="2.0.0-RC")
    assert published["written"] is True
    path = vault / published["path"]
    original = path.read_bytes()
    open_leaf, rename = _held_fs_posix.PosixHeldFilesystem.file, _held_fs_posix.PosixHeldFilesystem.rename

    def physical_leaf(leaf):
        return path.name if leaf == path.name.lower() else leaf

    def open_case_insensitively(filesystem, parent, leaf, **options):
        return open_leaf(filesystem, parent, physical_leaf(leaf), **options)

    def rename_case_insensitively(filesystem, source, parent, leaf, **options):
        return rename(filesystem, source, parent, physical_leaf(leaf), **options)

    monkeypatch.setattr(_held_fs_posix.PosixHeldFilesystem, "file", open_case_insensitively)
    monkeypatch.setattr(_held_fs_posix.PosixHeldFilesystem, "rename", rename_case_insensitively)
    with pytest.raises(PackError, match="different spelling") as refusal:
        export(vault, collections=[], version="2.0.0-rc", description="Keep a longer note.")

    assert refusal.value.code == "PACK_EXPORT_WRITE_FAILED"
    assert path.read_bytes() == original
    assert not path.with_name(path.name.lower()).exists()


def test_export_reads_a_collection_manifest_from_one_bounded_snapshot(vault, tmp_path, monkeypatch):
    installed_notes(vault, tmp_path)
    identify_owner(vault)
    bounded_read = vault_module.read_bounded_guarded_bytes
    reads = []

    def replace_after_read(root, target, *, limit, **options):
        raw, guard = bounded_read(root, target, limit=limit, **options)
        if target == NOTES_PAGE:
            reads.append(limit)
            (root / target).write_bytes(raw.replace(b"Small notes, kept by", b"Replacement text made by"))
        return raw, guard

    monkeypatch.setattr(vault_module, "read_bounded_guarded_bytes", replace_after_read)
    result = export(vault)

    assert result["written"], result
    assert reads == [pack_format.MAX_PART_BYTES]
    body = exported_pack(vault).part("notes").body
    assert "Small notes, kept by [[@keeper]]" in body and "Replacement text" not in body


def test_exporting_more_collections_does_not_issue_more_store_queries(store):  # noqa: F811
    from test_collection_store_writer import OTHER, manifest_text

    create(store)
    second = manifest_path().replace("Work", "Home")
    store.create_collection(second, manifest_text().replace(CID, OTHER).replace("Work", "Home"), why="capture", scaffold=False)
    store.reconcile_views()

    def queries(selected):
        calls = []
        store.connection.set_trace_callback(calls.append)
        try:
            result = export(store.root, collections=selected, skills=[])
            assert not result["refused"]
        finally:
            store.connection.set_trace_callback(None)
        return sum(sql.lstrip().upper().startswith("SELECT") for sql in calls)

    with request_scope(owner_principal(surface="mcp")), preview_store(store.root, store.handle):
        one = queries([CID])
        both = queries([CID, second])
        assert 0 < both <= one, (one, both)


def test_export_releases_a_store_manifest_without_releasing_its_rows(store):  # noqa: F811
    create(store)
    store.append_record(CID, item={"title": "Unselected row"}, item_key=KEY, why="capture")
    set_owner_export_ceiling(store.root, f"Records/**/{KEY}.md")
    owner = owner_principal(surface="mcp")
    selection = {"version": "1.0.0", "title": "Note pack", "description": "Keep small notes.",
                 "collections": [manifest_path()]}

    with request_scope(owner), preview_store(store.root, store.handle):
        candidate = commands.op_manage_packs(store.root, "export", pack="note-pack", selection=selection)
        assert not candidate["refused"], candidate
        if not candidate["written"]:
            candidate = commands.op_manage_packs(store.root, "export", pack="note-pack", selection=selection,
                                                  accept=[item["id"] for item in candidate["listed"]])

    assert candidate["written"], candidate
    assert b"Unselected row" not in b"".join(exported_pack(store.root).files.values())


def test_the_existing_file_download_serves_the_export_zip(vault, monkeypatch):
    accepted_export(vault)
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "sek")
    client = TestClient(server.build_server(require_auth=False).http_app())
    token = upload_tokens.mint_bound("sek", audience="owner")

    served = client.get("/download", params={"path": EXPORT_ZIP}, headers={"Authorization": f"Bearer {token}"})

    assert served.status_code == 200 and served.content == (vault / EXPORT_ZIP).read_bytes()


READING_PAGES = {
    "books": "Knowledge Base/Records/Reading/Books/_collection.md",
    "sessions": "Knowledge Base/Records/Reading/Sessions/_collection.md",
    "opinions": "Knowledge Base/Records/Reading/Opinions/_collection.md",
}
READING_SKILL = "Knowledge Base/Skills/reading-list/SKILL.md"
READING_ZIP = "Knowledge Base/_Packs/exports/reading-copy-1.0.0.zip"


def test_a_collection_that_references_another_and_a_vault_relation_exports_only_with_both_selected(service, tmp_path, monkeypatch):  # noqa: F811
    from evermatter import memory_refs
    from evermatter.domain_packs import record

    source = write_folder(tmp_path, files_of("v1"))
    confirmed_install(service, source)
    rendered(service, *READING_PAGES.values())
    # Finish indexing from the install, so both exports see one name index and list the same ids.
    _drain_background_threads()
    reading = {"pack_id": "reading-copy", "version": "1.0.0", "title": "Reading list", "description": "Track the books you read.", "surface": "local"}

    def run(**selection):
        return in_store(service, lambda: pack_export.export(service.root, **reading, **selection))

    partial = run(collections=[{"ref": READING_PAGES["sessions"], "id": "sessions"}], skills=[{"ref": READING_SKILL, "id": "reading"}])

    found = {item["kind"]: item for item in partial["refused"]}
    assert not partial["written"] and not (service.root / READING_ZIP).exists()
    assert found["reference_outside"]["where"] == "item_schema.fields.book.references.collection"
    assert found["vocabulary_outside"]["found"] == "vault.reading_note" and "relations vocabulary selection" in found["vocabulary_outside"]["fix"]
    first = run(collections=[{"ref": page, "id": part} for part, page in READING_PAGES.items()], skills=[{"ref": READING_SKILL, "id": "reading"}],
                vocabulary={"relations": ["vault.reading_note"]})
    whole = run(collections=[{"ref": page, "id": part} for part, page in READING_PAGES.items()], skills=[{"ref": READING_SKILL, "id": "reading"}],
                vocabulary={"relations": ["vault.reading_note"]}, accept=[item["id"] for item in first["listed"]])

    assert whole["written"], whole
    exported = pack_format.read_zip((service.root / READING_ZIP).read_bytes())
    original = pack_format.parse(files_of("v1"))
    for part in original.parts:
        if part.kind != "vocabulary":
            assert exported.part(part.id).frontmatter == part.frontmatter, part.id
            assert exported.part(part.id).body == part.body, part.id
    # The importer's own comparison finds the exported key identical to the one the vault holds, whatever the registry derived.
    plan = in_store(service, lambda: pack_plan.preview(service.root, {"zip": READING_ZIP}, None, surface="local"))
    assert next(item for item in plan["parts"] if item["part"] == "relations")["action"] == "present"

    collection = record.read(service.root, "reading-list").installed().parts["books"].target
    collection_ref = memory_refs.memory_ref(collection)
    skill = service.root / READING_SKILL
    skill.write_text(skill.read_text() + f"\nSee [[{collection_ref}]].\n")
    read_projected_owner = memory_refs.read_reference_owner
    read_indexed_owners = memory_refs.owners_by_id_without_walk

    def missing_projection(root, path):
        return None if path == service.root / READING_PAGES["books"] else read_projected_owner(root, path)

    def published_owners(root, ids):
        return {collection: (READING_PAGES["books"],)} if ids == {collection} else read_indexed_owners(root, ids)

    monkeypatch.setattr(memory_refs, "read_reference_owner", missing_projection)
    monkeypatch.setattr(memory_refs, "owners_by_id_without_walk", published_owners)
    selection = {"collections": [{"ref": page, "id": part} for part, page in READING_PAGES.items()],
                 "skills": [{"ref": READING_SKILL, "id": "reading"}], "vocabulary": {"relations": ["vault.reading_note"]}}
    linked = run(**selection)
    assert not linked["refused"], linked["refused"]
    if not linked["written"]:
        linked = run(**selection, accept=[item["id"] for item in linked["listed"]])

    assert linked["written"], linked
    assert "See [[@books]]." in exported_pack(service.root, READING_ZIP).part("reading").body


def test_a_restricted_audience_cannot_download_what_a_pack_operation_keeps_under_packs(vault, tmp_path):
    identify_owner(vault)
    write_skill(vault, "note-keeper", "Keep a small note.", "A private instruction.")
    governance = vault / "Knowledge Base/_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(exist_ok=True)
    (governance / "scopes/skill.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\npaths: ["Skills/**"]\n'
    )
    (governance / "rules/external.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
        'audience: external\nceiling: 0\n'
    )
    (governance / "rules/owner.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
        'audience: owner\nceiling: 6\n'
    )
    owner = owner_principal(surface="mcp")
    with request_scope(owner):
        exported = export(vault, collections=[], skills=[SKILL_PAGE])
    assert exported["written"]
    other = {name: data.replace(b"note-keeper", b"other-keeper") for name, data in NOTE_PACK.items()}
    source = write_folder(tmp_path, other)
    with request_scope(owner):
        pack_install.install(vault, source, None, pack_plan.preview(vault, source, None, surface="local")["plan_id"], surface="local")
    kept = sorted(path.relative_to(vault).as_posix() for path in (vault / "Knowledge Base/_Packs").rglob("*") if path.is_file())
    external = RequestPrincipal(audience_id="external", surface="mcp", resolved=True)

    assert any("/exports/" in path for path in kept) and any("/sources/" in path for path in kept)
    for path in kept:
        assert not egress.release_allows_download(vault, path, principal=external, snapshot=(vault / path).read_bytes())
        assert egress.release_allows_download(vault, path, principal=owner, snapshot=(vault / path).read_bytes())


def test_a_part_marked_sensitive_is_listed_so_the_owner_accepts_that_the_zip_keeps_the_mark(vault):
    identify_owner(vault)
    page = vault / SKILL_PAGE
    write_skill(vault, "note-keeper", "Use when a note is kept.", "Keep it short.")
    page.write_text(page.read_text().replace("description:", "sensitivity: [health]\ndescription:", 1))

    first = export(vault, collections=[], pack_id="note-pack")

    sensitive = [item for item in first["listed"] if item["kind"] == "sensitivity"]
    assert first["status"] == "needs_acceptance" and sensitive and sensitive[0]["found"] == "health"


@pytest.mark.parametrize("body", [
    "Use Ada Lovelace's list.", "Use Ada Lovelace’s list.", "Ask Ada\nLovelace first.", "See ada.lovelace.md.",
    "Open AdaLovelace now.", "Mail ada+lovelace@example.test.", "Ask Ada\u200bLovelace first.",
    "![photo](Attachments/Ada%20Lovelace.png)", "Signed, Ada&nbsp;Lovelace", "[CV](People/Ada%20Lovelace/CV.pdf)",
])
def test_the_owner_name_joined_by_any_character_or_by_none_refuses_the_export(vault, body):
    identify_owner(vault)
    write_skill(vault, "note-keeper", "Use when a note is kept.", body)

    result = export(vault, collections=[])

    assert not result["written"] and any(item["kind"] == "owner_name" for item in result["refused"])


def test_a_date_a_saved_view_filters_on_is_listed_like_any_other_literal():
    import datetime

    from evermatter.domain_packs import export_checks

    front = {"views": [{"name": "recent", "date_from": datetime.date(2021, 6, 1), "filters": {"seen_on": datetime.date(2024, 2, 1)}}]}

    found = export_checks.view_literals("books", front)

    assert {item.found for item in found} == {"2021-06-01", "2024-02-01"}



@pytest.mark.parametrize(("owner", "body"), [
    ("Jean-Luc Picard", "Folder Skills/jean-luc-picard here."), ("Jean-Luc Picard", "Jean-Luc Picard's log."),
    ("Patrick O'Brien", "Notes of patrick-obrien."), ("Patrick O'Brien", "Patrick O\u2019Brien's notes."),
    ("José García", "Folder jose-garcia here."), ("José García", "Jose Garcia wrote it."),
])
def test_an_owner_name_with_punctuation_or_accents_is_found_in_every_joined_form(owner, body):
    from types import SimpleNamespace

    from evermatter.domain_packs import export_checks

    # The matcher reads only `owners`: a name as the index keeps it, punctuation included, to the pages that answer to it.
    index = SimpleNamespace(owners={owner.casefold(): ("People/owner.md",)})

    assert export_checks._run_together(body, index)
