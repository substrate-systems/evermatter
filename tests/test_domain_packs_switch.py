"""Disable and enable: one switch rule decides every skill status, and neither operation touches data.

Most cases use a temporary file vault. A mapped store collection reads its current manifest from the store.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from domain_pack_support import files_of, write_folder  # noqa: F401
from test_collection_store_writer import store  # noqa: F401

from evermatter import (
    capture_method,
    commands,
    edit,
    lifecycle_statuses,
    memory_refs,
    record_memory,
    request_budget,
    vault,
)
from evermatter.cli_ops import OpError
from evermatter.domain_packs import apply as pack_apply
from evermatter.domain_packs import disable as pack_disable
from evermatter.domain_packs import install as pack_install
from evermatter.domain_packs import plan as pack_plan
from evermatter.domain_packs import record as pack_record
from evermatter.domain_packs import source as pack_source
from evermatter.domain_packs import switch
from evermatter.domain_packs import upgrade as pack_upgrade
from evermatter.domain_packs.errors import PackError
from evermatter.governance.principal import library_scope
from evermatter.save_answer import BUSY_CODE

SKILL_PAGE = "Knowledge Base/Skills/note-keeper/SKILL.md"
MY_NOTES = "Knowledge Base/Records/My notes/_collection.md"
PACK_NOTES = "Knowledge Base/Records/Notes/_collection.md"
NOTES_PACK = {
    "pack.yaml": (
        b"pack_format: 1\nid: note-pack\nversion: 1.0.0\ntitle: Note pack\ndescription: Keep small notes.\n"
        b"parts:\n"
        b"  - {id: notes, kind: collection, file: collections/notes.md, path: Records/Notes}\n"
        b"  - {id: keeper, kind: skill, file: skills/keeper/SKILL.md, path: Skills/note-keeper}\n"
    ),
    "collections/notes.md": (
        b"---\ntype: collection\ntitle: Pack notes\nsemantic_profile: records\ncollection_version: 1\nschema_version: 1\n"
        b"lifecycle: active\nitem_schema:\n  natural_key: [note_key]\n  fields:\n    note_key: {type: string, required: true}\n"
        b"    mood: {type: string}\n---\n\nSmall notes.\n"
    ),
    "skills/keeper/SKILL.md": (
        b"---\nname: note-keeper\ndescription: Use when the user wants a small note kept.\nstatus: active\n---\n\n"
        b"# Note keeper\n\n1. Add the note to [[@notes]].\n"
    ),
}
# A user's own collection that lacks the pack's optional `mood` field: a blocking difference when the pack maps onto it.
MY_NOTES_MANIFEST = (
    "---\ntype: collection\ntitle: My notes\nsemantic_profile: records\ncollection_version: 1\nschema_version: 1\n"
    "lifecycle: active\nstorage: {strategy: markdown-items, source: Entries, format_version: 1}\n"
    "item_schema:\n  natural_key: [note_key]\n  fields:\n    note_key: {type: string, required: true}\n---\n\nMine.\n"
)


def install(vault_root: Path, tmp_path: Path, resolutions: dict | None = None, files: dict | None = None) -> dict:
    source = write_folder(tmp_path, files or NOTES_PACK)
    plan = pack_plan.preview(vault_root, source, resolutions, surface="local")
    return pack_install.install(vault_root, source, resolutions, plan["plan_id"], surface="local")


def my_notes(vault_root: Path) -> str:
    created = commands.op_record_memory(vault_root, action="create", manifest_path=MY_NOTES, manifest_text=MY_NOTES_MANIFEST, why="test")
    return created["collection_id"]


def status_of(vault_root: Path) -> str | None:
    return vault.parse_frontmatter((vault_root / SKILL_PAGE).read_text(), strict=False)[0].get("status") or None


def manifest_of(vault_root: Path, page: str) -> dict:
    return vault.parse_frontmatter((vault_root / page).read_text(), strict=False)[0]


def record_of(vault_root: Path):
    return pack_record.read(vault_root, "note-pack").entry


def test_disable_switches_the_skill_off_and_enable_restores_the_declared_status_and_no_data_moves(vault, tmp_path):
    installed = install(vault, tmp_path)
    collection = next(part["target"] for part in installed["parts"] if part["part"] == "notes")
    commands.op_record_memory(vault, action="append", collection=collection, item={"note_key": "first", "mood": "calm"}, why="test")
    data = {path: path.read_bytes() for path in sorted((vault / "Knowledge Base/Records").rglob("*")) if path.is_file()}
    assert status_of(vault) == "active"

    off = pack_disable.disable(vault, "note-pack")

    assert status_of(vault) == lifecycle_statuses.pack_status_for_class("retired") and record_of(vault).state == "disabled"
    assert off["outcome"].startswith("Switched off Note pack") and "stays" in off["outcome"] and "pack.enable" in off["outcome"]
    on = pack_disable.enable(vault, "note-pack")
    assert status_of(vault) == "active" and record_of(vault).state == "installed"
    assert on["outcome"].startswith("Switched on Note pack")
    assert data == {path: path.read_bytes() for path in sorted((vault / "Knowledge Base/Records").rglob("*")) if path.is_file()}


def test_disable_switches_the_skill_off_even_when_the_kept_source_is_gone(vault, tmp_path):
    install(vault, tmp_path)
    (vault / pack_record.source_rel("note-pack", "1.0.0")).unlink()

    off = pack_disable.disable(vault, "note-pack")

    assert status_of(vault) == lifecycle_statuses.pack_status_for_class("retired") and record_of(vault).state == "disabled"
    assert "Note pack" in off["outcome"] and "off" in off["outcome"]


def test_disable_says_so_when_a_status_set_by_hand_keeps_the_skill_on(vault, tmp_path):
    install(vault, tmp_path)
    page = vault / SKILL_PAGE
    page.write_text(page.read_text().replace("status: active", "status: published", 1))

    off = pack_disable.disable(vault, "note-pack")

    assert status_of(vault) == "published"
    assert not off["outcome"].startswith("Switched off") and "stays on" in off["outcome"]


def test_enable_after_a_fixed_blocking_difference_gives_the_declared_status_never_the_placeholder(vault, tmp_path):
    mine = my_notes(vault)
    held = install(vault, tmp_path, {"notes": {"map": MY_NOTES}})
    assert held["held"] == ["notes"] and status_of(vault) == lifecycle_statuses.pack_status_for_class("retired")
    pack_disable.disable(vault, "note-pack")

    # The user fixes the difference: their collection gains the optional field the pack declares.
    _manifest, text = record_memory.collection_manifest(vault, mine)
    revised = text.replace("    note_key: {type: string, required: true}\n", "    note_key: {type: string, required: true}\n    mood: {type: string}\n")
    guards = record_memory.record_memory(vault, action="inspect", collection=mine)["lifecycle_guards"]
    record_memory.record_memory(vault, action="revise", collection=mine, manifest_text=revised, why="test", **guards)
    enabled = pack_disable.enable(vault, "note-pack")

    assert enabled["held"] == [] and status_of(vault) == "active"
    assert record_of(vault).parts["keeper"].written_status == "active"


def test_enable_with_a_held_part_clears_the_mark_and_keeps_the_skill_off(vault, tmp_path):
    my_notes(vault)
    install(vault, tmp_path, {"notes": {"map": MY_NOTES}})
    pack_disable.disable(vault, "note-pack")

    enabled = pack_disable.enable(vault, "note-pack")

    assert record_of(vault).state == "installed" and enabled["held"] == ["notes"]
    assert status_of(vault) == lifecycle_statuses.pack_status_for_class("retired")
    assert "skills stay off" in enabled["outcome"] and "notes" in enabled["outcome"]


def test_enable_reports_a_busy_store_as_busy_and_does_not_hold_the_mapped_collection(vault, tmp_path, monkeypatch):
    mine = my_notes(vault)
    install(vault, tmp_path, {"notes": {"map": MY_NOTES}})
    pack_disable.disable(vault, "note-pack")
    _manifest, text = record_memory.collection_manifest(vault, mine)
    revised = text.replace("    note_key: {type: string, required: true}\n", "    note_key: {type: string, required: true}\n    mood: {type: string}\n")
    guards = record_memory.record_memory(vault, action="inspect", collection=mine)["lifecycle_guards"]
    record_memory.record_memory(vault, action="revise", collection=mine, manifest_text=revised, why="test", **guards)

    def store_busy(*_args, **_kwargs):
        raise OpError(BUSY_CODE, "collection store handoff is in progress", details={"status": "retryable"})

    with monkeypatch.context() as busy_store:
        busy_store.setattr(record_memory, "collection_manifest", store_busy)
        with pytest.raises(OpError) as busy:
            pack_disable.enable(vault, "note-pack")
    # The part keeps the difference that install recorded; the busy read added no "could not be verified" hold of its own.
    assert busy.value.code == BUSY_CODE and record_of(vault).parts["notes"].held["blocking"] == ["mood:missing"]

    enabled = pack_disable.enable(vault, "note-pack")

    assert enabled["held"] == [] and status_of(vault) == "active"


def test_mapping_onto_a_collection_while_the_store_is_busy_is_reported_as_busy_not_as_an_invalid_target(vault, tmp_path, monkeypatch):
    my_notes(vault)
    source = write_folder(tmp_path, NOTES_PACK)

    def store_busy(*_args, **_kwargs):
        raise OpError(BUSY_CODE, "collection store handoff is in progress", details={"status": "retryable"})

    with monkeypatch.context() as busy_store:
        busy_store.setattr(record_memory, "collection_manifest", store_busy)
        with pytest.raises(OpError) as busy:
            pack_plan.preview(vault, source, {"notes": {"map": MY_NOTES}}, surface="local")

    assert busy.value.code == BUSY_CODE
    assert pack_plan.preview(vault, source, {"notes": {"map": MY_NOTES}}, surface="local")["plan_id"]


def test_enable_checks_more_mapped_collections_without_more_store_queries(store, tmp_path):  # noqa: F811
    from test_collection_store_writer import CID, OTHER, create, manifest_path, manifest_text

    from evermatter.collection_store.preview import preview_store
    from evermatter.governance.principal import owner_principal, request_scope

    create(store)
    home = manifest_text().replace(CID, OTHER).replace("Work", "Home").replace("    count: {type: integer}\n", "")
    store.create_collection(manifest_path().replace("Work", "Home"), home, why="capture", scaffold=False)
    store.reconcile_views()

    def queries(pack_id, targets):
        manifest = NOTES_PACK["collections/notes.md"].replace(b"note_key", b"title").replace(
            b"mood: {type: string}", b"count: {type: integer}")
        header = f"pack_format: 1\nid: {pack_id}\nversion: 1.0.0\ntitle: Counts\ndescription: Track counts.\nparts:\n"
        parts = "".join(f"  - {{id: {key}, kind: collection, file: {key}.md, path: Records/{key}}}\n" for key in targets)
        files = {f"{key}.md": manifest for key in targets}
        files["pack.yaml"] = (header + parts).encode()
        install(store.root, tmp_path / pack_id, {key: {"map": cid} for key, cid in targets.items()}, files)
        pack_disable.disable(store.root, pack_id)
        calls = []
        store.connection.set_trace_callback(calls.append)
        try:
            result = pack_disable.enable(store.root, pack_id)
        finally:
            store.connection.set_trace_callback(None)
        assert result["held"] == (["home"] if "home" in targets else [])
        return sum(sql.lstrip().upper().startswith("SELECT") for sql in calls)

    with request_scope(owner_principal(surface="mcp")), preview_store(store.root, store.handle):
        one = queries("single", {"work": CID})
        both = queries("pair", {"work": CID, "home": OTHER})
        assert 0 < both <= one, (one, both)


def skill_without_status(status_line: bytes) -> dict:
    return {**NOTES_PACK, "skills/keeper/SKILL.md": NOTES_PACK["skills/keeper/SKILL.md"].replace(b"status: active\n", status_line)}


def test_preview_rejects_a_skill_inside_a_planned_collection_source(vault, tmp_path):
    files = {**NOTES_PACK, "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"Skills/note-keeper", b"Records/Notes/Items/keeper")}
    with pytest.raises(PackError) as refused:
        pack_plan.preview(vault, write_folder(tmp_path, files), surface="local")
    assert refused.value.code == "CREATE_ONLY_CONFLICT"
    assert not (vault / PACK_NOTES).exists()


@pytest.mark.parametrize("fields", [b"status: [retired]\n", b"speakers: [7]\n"])
def test_preview_refuses_skill_fields_that_would_change_type_on_install(vault, tmp_path, fields):
    files = skill_without_status(fields)
    with pytest.raises(PackError) as refused:
        pack_plan.preview(vault, write_folder(tmp_path, files), surface="local")
    assert refused.value.code == "PACK_PART_INVALID"


def test_skill_description_and_body_resolve_the_same_link_and_keep_field_types_on_upgrade(vault, tmp_path):
    files = skill_without_status(b"example: 1\ndepths: [1, 2.5]\nstatus: active\n")
    skill = "skills/keeper/SKILL.md"
    files[skill] = files[skill].replace(b"Use when the user wants a small note kept.", br'"Keep a note in \x5b\x5b@notes]]."')
    install(vault, tmp_path, files=files)
    description = vault_front(vault)["description"]
    assert "@notes" not in description and "Records/Notes" in description
    assert [type(depth) for depth in vault_front(vault)["depths"]] == [int, float]
    files[skill] = files[skill].replace(b"example: 1", b"example: true")
    files["pack.yaml"] = files["pack.yaml"].replace(b"1.0.0", b"1.1.0")
    source = write_folder(tmp_path, files, "upgrade")
    shown = pack_plan.preview(vault, source, surface="local")
    result = pack_upgrade.upgrade(vault, source, plan_id=shown["plan_id"], surface="local")
    assert not result["held"]
    assert vault_front(vault)["example"] is True


def test_enable_leaves_a_skill_off_when_another_live_skill_took_its_name(vault, tmp_path):
    from test_context_catalogue import _built

    install(vault, tmp_path)
    pack_disable.disable(vault, "note-pack")
    other = "Knowledge Base/Skills/independent/SKILL.md"
    (vault / other).parent.mkdir()
    (vault / other).write_text("---\nname: note-keeper\ndescription: Another note taker.\n---\n\nSave the note.\n")
    _built(vault).close()

    with pytest.raises(PackError) as refused:
        pack_disable.enable(vault, "note-pack")
    assert refused.value.details["conflict"] == other
    assert status_of(vault) == switch.off_status() and record_of(vault).state == "disabled"


def test_previous_catalogue_index_cannot_hide_a_live_skill_on_enable(vault, tmp_path):
    from test_context_catalogue import _built

    install(vault, tmp_path)
    pack_disable.disable(vault, "note-pack")
    for number in range(10):
        page = vault / f"Knowledge Base/Skills/older-{number}/SKILL.md"
        page.parent.mkdir()
        page.write_text(f"---\nname: note-keeper\ndescription: Older skill.\nstatus: {switch.off_status()}\n---\n")
    other = "Knowledge Base/Skills/other/SKILL.md"
    (vault / other).parent.mkdir()
    (vault / other).write_text("---\nname: note-keeper\ndescription: A different note keeper.\n---\n")
    with closing(_built(vault)) as catalogue:
        path = catalogue.path
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP INDEX entries_skill")
        conn.execute("CREATE INDEX entries_skill ON entries(skill) WHERE skill != ''")

    # The previous index can answer a small request. A larger one waits for the normal catalogue upgrade.
    assert catalogue.skills_named(["note-keeper"], limit=12) == ({"note-keeper": [other]}, True)
    with pytest.raises(PackError) as refused:
        pack_disable.enable(vault, "note-pack")
    assert refused.value.code == "PACK_SKILL_INDEX_UPGRADE"
    assert status_of(vault) == switch.off_status()
    with closing(catalogue):
        assert catalogue.built()
    with pytest.raises(PackError) as verified:
        pack_disable.enable(vault, "note-pack")
    assert verified.value.details["conflict"] == other


def test_enable_leaves_no_status_key_on_a_skill_whose_pack_file_declares_none(vault, tmp_path):
    install(vault, tmp_path, files=skill_without_status(b""))
    pack_disable.disable(vault, "note-pack")

    pack_disable.enable(vault, "note-pack")

    assert "status" not in vault_front(vault) and record_of(vault).parts["keeper"].written_status is None


def test_enable_keeps_the_empty_status_key_that_the_pack_file_itself_carries(vault, tmp_path):
    install(vault, tmp_path, files=skill_without_status(b"status:\n"))
    pack_disable.disable(vault, "note-pack")

    pack_disable.enable(vault, "note-pack")

    assert "status" in vault_front(vault) and status_of(vault) is None


def vault_front(vault_root: Path) -> dict:
    return vault.parse_frontmatter((vault_root / SKILL_PAGE).read_text(), strict=False)[0]


def test_a_status_the_user_set_by_hand_is_left_alone_and_reported(vault, tmp_path):
    install(vault, tmp_path)
    page = vault / SKILL_PAGE
    page.write_text(page.read_text().replace("status: active", "status: draft"))

    result = pack_disable.disable(vault, "note-pack")

    assert status_of(vault) == "draft"
    assert [item["path"] for item in result["diagnostics"]["switch"]["left_alone"]] == [SKILL_PAGE]
    assert SKILL_PAGE in result["outcome"]


def test_disable_stays_off_after_the_user_repairs_a_skill_description(vault, tmp_path):
    install(vault, tmp_path)
    page = vault / SKILL_PAGE
    description = "description: Use when the user wants a small note kept."
    page.write_text(page.read_text().replace(description, "description: ''"))

    pack_disable.disable(vault, "note-pack")
    page.write_text(page.read_text().replace("description: ''", description))

    assert record_of(vault).state == "disabled" and status_of(vault) == switch.off_status()


def test_an_unknown_or_unfinished_pack_is_refused_with_the_fix(vault, tmp_path):
    with pytest.raises(PackError) as unknown:
        pack_disable.disable(vault, "no-such-pack")
    assert unknown.value.code == "PACK_NOT_INSTALLED" and "installed pack" in unknown.value.fix

    install(vault, tmp_path)
    record = pack_record.read(vault, "note-pack")
    record.installed().state = pack_record.INSTALLING
    pack_record.write(vault, record)
    with pytest.raises(PackError) as unfinished:
        pack_disable.enable(vault, "note-pack")
    assert unfinished.value.code == "PACK_NOT_SETTLED" and "pack.install again" in unfinished.value.fix


def test_a_disable_waits_for_a_moved_skill_and_resumes_after_its_path_is_verified(vault, tmp_path, monkeypatch):
    install(vault, tmp_path)
    original = vault / SKILL_PAGE
    moved = original.parent.with_name("note-keeper-moved") / original.name
    moved.parent.mkdir()
    original.rename(moved)
    replacement = "---\nname: independently-kept\ndescription: Some other skill.\nstatus: active\n---\n"
    original.write_text(replacement)
    identity = memory_refs.identity_from_markdown(moved.read_text())
    assert identity and record_of(vault).parts["keeper"].skill_identity == identity

    with monkeypatch.context() as cold:
        cold.setattr(memory_refs, "owners_without_walk", lambda *_: None)
        with pytest.raises(PackError) as deferred:
            pack_disable.disable(vault, "note-pack")
    assert deferred.value.code == "PACK_SWITCH_SKILL_UNVERIFIED"
    assert record_of(vault).state == "installed" and record_of(vault).switch_pending == "disable"
    with pytest.raises(PackError, match="finish switching"):
        pack_disable.enable(vault, "note-pack")
    assert switch.page_status(vault, moved.relative_to(vault).as_posix()) == "active"

    def published_owner(_root, ref):
        assert ref == memory_refs.memory_ref(identity)
        return (moved.relative_to(vault).as_posix(),)

    monkeypatch.setattr(memory_refs, "owners_without_walk", published_owner)
    pack_disable.disable(vault, "note-pack")
    assert record_of(vault).state == "disabled" and record_of(vault).switch_pending is None
    assert switch.page_status(vault, moved.relative_to(vault).as_posix()) == switch.off_status()
    assert original.read_text() == replacement


@pytest.mark.parametrize("later_edit", [False, True])
def test_a_confirmed_skill_replacement_survives_a_stop_without_claiming_an_owners_later_edit(vault, tmp_path, monkeypatch, later_edit):
    install(vault, tmp_path)
    page = vault / SKILL_PAGE
    page.write_text(page.read_text().replace("Add the note", "Keep my annotation with the note"))
    source = write_folder(tmp_path, {
        **NOTES_PACK,
        "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"1.1.0"),
        "skills/keeper/SKILL.md": NOTES_PACK["skills/keeper/SKILL.md"].replace(b"Add the note", b"Review the note"),
    }, "new")
    shown = pack_plan.preview(vault, source, surface="local")
    assert pack_upgrade.upgrade(vault, source, plan_id=shown["plan_id"], surface="local")["held"] == ["keeper"]
    choices = {"keeper": {"take_pack": True}}
    confirmed = pack_plan.preview(vault, source, choices, surface="local")["plan_id"]
    commit = edit.commit_edit

    def stop_after_commit(*args, **kwargs):
        commit(*args, **kwargs)
        raise OpError(BUSY_CODE, "Stopped after writing the skill")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(edit, "commit_edit", stop_after_commit)
        with pytest.raises(OpError):
            pack_install.install(vault, source, choices, confirmed, surface="local")
    assert "Review the note" in page.read_text()
    if later_edit:
        page.write_text(page.read_text().replace("Review the note", "My later edit"))
    before = page.read_bytes()

    resumed = pack_install.install(vault, source, plan_id=confirmed, surface="local")
    assert resumed["held"] == (["keeper"] if later_edit else [])
    assert page.read_bytes() == before


def test_disabling_mid_enable_still_allows_the_next_enable(vault, tmp_path, monkeypatch):
    install(vault, tmp_path)
    pack_disable.disable(vault, "note-pack")
    record_path = vault / pack_record.record_rel("note-pack")
    skill_path = vault / SKILL_PAGE
    write = switch.vault.batch_atomic_write

    def stop_between_files(writes, *args, **kwargs):
        if {record_path, skill_path} <= {item.path for item in writes}:
            write([item for item in writes if item.path == record_path], vault_root=vault)
            raise OpError(BUSY_CODE, "Stopped before writing the skill status")
        return write(writes, *args, **kwargs)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(switch.vault, "batch_atomic_write", stop_between_files)
        with pytest.raises(OpError):
            pack_disable.enable(vault, "note-pack")
    pack_disable.disable(vault, "note-pack")
    assert status_of(vault) == switch.off_status()
    pack_disable.enable(vault, "note-pack")
    assert status_of(vault) == "active"


def test_an_interrupted_upgrade_lands_the_whole_new_skill_and_resumes(vault, tmp_path, monkeypatch):
    previous = skill_without_status(b"status: active\nexample: Old pack instruction.\n")
    install(vault, tmp_path, files=previous)
    identity = memory_refs.read_identity(vault_front(vault))
    next_source = write_folder(tmp_path, {
        **NOTES_PACK,
        "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"1.1.0"),
        "skills/keeper/SKILL.md": NOTES_PACK["skills/keeper/SKILL.md"].replace(b"wants a small note", b"wants notes").replace(
            b"Add the note", b"Record the short note"),
    }, "new")
    shown = pack_plan.preview(vault, next_source, surface="local")
    commit = edit.commit_edit

    def interrupt(*args, **kwargs):
        commit(*args, **kwargs)
        raise OpError(BUSY_CODE, "test stopped after the skill commit")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(edit, "commit_edit", interrupt)
        paused = pack_upgrade.upgrade(vault, next_source, plan_id=shown["plan_id"], surface="local")
    assert paused["paused"]
    front = vault_front(vault)
    assert "Record the short note" in (vault / SKILL_PAGE).read_text()
    assert "wants notes" in front["description"] and "example" not in front
    assert memory_refs.read_identity(front) == identity and front["status"] == "active"

    done = pack_upgrade.upgrade(vault, next_source, plan_id=shown["plan_id"], surface="local")
    assert done["held"] == [] and record_of(vault).state == "installed"


def test_upgrade_binds_its_confirmation_to_a_verified_moved_skill(vault, tmp_path, monkeypatch):
    files = {**NOTES_PACK, "collections/notes.md": NOTES_PACK["collections/notes.md"].replace(
        b"    mood: {type: string}\n", b"    mood: {type: string}\ncapture:\n  method: '@keeper'\n")}
    install(vault, tmp_path, files=files)
    source = write_folder(tmp_path, {
        **files,
        "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"1.1.0"),
        "skills/keeper/SKILL.md": NOTES_PACK["skills/keeper/SKILL.md"].replace(b"Add the note", b"Record the short note"),
    }, "new")
    original_plan = pack_plan.preview(vault, source, surface="local")
    original = vault / SKILL_PAGE
    moved = original.parent.with_name("note-keeper-moved") / original.name
    moved.parent.mkdir()
    original.rename(moved)
    path = moved.relative_to(vault).as_posix()
    identity = memory_refs.identity_from_markdown(moved.read_text())
    monkeypatch.setattr(memory_refs, "owners_without_walk", lambda *_: None)
    unavailable = pack_plan.preview(vault, source, surface="local")
    assert unavailable["plan_id"] is None and unavailable["needs"][0]["part"] == "keeper"

    def published_owner(_root, ref):
        assert ref == memory_refs.memory_ref(identity)
        return (path,)

    monkeypatch.setattr(memory_refs, "owners_without_walk", published_owner)
    moved_plan = pack_plan.preview(vault, source, surface="local")
    keeper = next(part for part in moved_plan["parts"] if part["part"] == "keeper")
    assert keeper["action"] == "apply" and keeper["path"] == path
    with pytest.raises(PackError) as changed:
        pack_upgrade.upgrade(vault, source, plan_id=original_plan["plan_id"], surface="local")
    assert changed.value.code == "PACK_PLAN_CHANGED"

    done = pack_upgrade.upgrade(vault, source, plan_id=moved_plan["plan_id"], surface="local")
    assert done["held"] == [] and not original.exists()
    assert "Record the short note" in moved.read_text() and record_of(vault).parts["keeper"].target == path
    manifest, _ = record_memory.collection_manifest(vault, record_of(vault).parts["notes"].target)
    assert capture_method.resolve(vault, manifest.capture_method).path == path


@library_scope()
def test_an_upgrade_preview_reports_a_busy_store_as_busy_not_as_a_collection_that_moved(vault, tmp_path, monkeypatch):
    install(vault, tmp_path)
    source = write_folder(tmp_path, {**NOTES_PACK, "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"1.1.0")}, "upgrade")

    def store_busy(*_args, **_kwargs):
        raise OpError(BUSY_CODE, "collection store handoff is in progress", details={"status": "retryable"})

    with monkeypatch.context() as busy_store:
        busy_store.setattr(record_memory, "collection_manifest", store_busy)
        with pytest.raises(OpError) as busy:
            pack_plan.preview(vault, source, surface="local")

    assert busy.value.code == BUSY_CODE
    assert pack_plan.preview(vault, source, surface="local")["plan_id"]


@library_scope()
def test_upgrade_holds_a_collection_edited_after_comparison(vault, tmp_path, monkeypatch):
    install(vault, tmp_path)
    files = {**NOTES_PACK, "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"2.0.0"),
             "collections/notes.md": NOTES_PACK["collections/notes.md"].replace(b"Small notes.", b"Pack upgrade text.")}
    source = write_folder(tmp_path, files, "upgrade")
    shown = pack_plan.preview(vault, source, surface="local")
    revise = pack_apply.revise_collection

    def owner_edits_first(root, identity, part, bindings, **kwargs):
        _, text = record_memory.collection_manifest(root, identity)
        edited = text.replace("Small notes.", "Notes kept for the second lesson.")
        guards = record_memory.record_memory(root, action="validate", collection=identity, manifest_text=edited)["lifecycle_guards"]
        record_memory.record_memory(root, action="revise", collection=identity, manifest_text=edited, why="owner edit", **guards)
        return revise(root, identity, part, bindings, **kwargs)

    monkeypatch.setattr(pack_apply, "revise_collection", owner_edits_first)
    result = pack_upgrade.upgrade(vault, source, plan_id=shown["plan_id"], surface="local")

    assert result["held"] == ["notes"]
    _, text = record_memory.collection_manifest(vault, record_of(vault).parts["notes"].target)
    assert "Notes kept for the second lesson." in text


@library_scope()
def test_a_governed_move_keeps_rewritten_skill_links_equivalent_to_the_base(vault, tmp_path, monkeypatch):
    helper = "Knowledge Base/Skills/helper/SKILL.md"
    moved = "Knowledge Base/Skills/helper-moved/SKILL.md"
    files = {**NOTES_PACK,
             "pack.yaml": NOTES_PACK["pack.yaml"] + b"  - {id: helper, kind: skill, file: skills/helper/SKILL.md, path: Skills/helper}\n",
             "skills/helper/SKILL.md": b"---\nname: helper\ndescription: Help with notes.\n---\n\nHelp with notes.\n",
             "skills/keeper/SKILL.md": NOTES_PACK["skills/keeper/SKILL.md"] + b"\nSee [[@helper]].\n"}
    install(vault, tmp_path, files=files)
    (vault / moved).parent.mkdir()
    commands.op_move_file(vault, helper, moved)
    assert "helper-moved/SKILL" in (vault / SKILL_PAGE).read_text()
    helper_ref = memory_refs.memory_ref(memory_refs.identity_from_markdown((vault / moved).read_text()))
    owners = memory_refs.owners_without_walk
    monkeypatch.setattr(memory_refs, "owners_without_walk", lambda root, ref: (moved,) if ref == helper_ref else owners(root, ref))
    upgrade = {**files, "pack.yaml": files["pack.yaml"].replace(b"1.0.0", b"2.0.0"),
               "skills/keeper/SKILL.md": files["skills/keeper/SKILL.md"].replace(b"Add the note", b"Record the short note")}
    source = write_folder(tmp_path, upgrade, "upgrade")

    shown = pack_plan.preview(vault, source, surface="local")

    assert next(item["action"] for item in shown["parts"] if item["part"] == "keeper") == "apply"


@library_scope()
def test_held_diff_follows_a_moved_skill_and_keeps_the_link_to_a_removed_part(vault, tmp_path, monkeypatch):
    install(vault, tmp_path)
    page = vault / SKILL_PAGE
    installed = page.read_text()
    linked_line = next(line for line in installed.splitlines() if "Add the note" in line)
    page.write_text(installed.replace("Add the note", "Keep this note"))
    files = {"pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"2.0.0").replace(
        b"  - {id: notes, kind: collection, file: collections/notes.md, path: Records/Notes}\n", b""),
        "skills/keeper/SKILL.md": NOTES_PACK["skills/keeper/SKILL.md"].replace(
            b"Add the note to [[@notes]].", b"Record a short summary.")}
    source = write_folder(tmp_path, files, "upgrade")
    shown = pack_plan.preview(vault, source, surface="local")
    result = pack_upgrade.upgrade(vault, source, plan_id=shown["plan_id"], surface="local")
    assert result["held"] == ["keeper"]

    # A later release retires the drop marker but the held base still needs its original link.
    files["pack.yaml"] = files["pack.yaml"].replace(b"2.0.0", b"3.0.0")
    source = write_folder(tmp_path, files, "third")
    shown = pack_plan.preview(vault, source, surface="local")
    assert pack_upgrade.upgrade(vault, source, plan_id=shown["plan_id"], surface="local")["held"] == ["keeper"]
    assert "notes" not in record_of(vault).parts and (vault / PACK_NOTES).exists()

    moved = page.parent.with_name("moved") / page.name
    moved.parent.mkdir()
    page.rename(moved)
    page.write_text("---\nname: replacement\ndescription: An unrelated skill.\n---\n")
    ref = "evermatter://review/pack/note-pack/keeper"
    monkeypatch.setattr(memory_refs, "owners_without_walk", lambda *_: None)
    unavailable = commands.op_review_item_context(vault, ref)
    assert unavailable["item"]["reasons"][0]["meta"]["diff"]["base_to_yours"]["unreadable"]
    monkeypatch.setattr(memory_refs, "owners_without_walk", lambda *_: (moved.relative_to(vault).as_posix(),))
    detail = commands.op_review_item_context(vault, ref)

    diff = detail["item"]["reasons"][0]["meta"]["diff"]
    assert f"-{linked_line}" in diff["base_to_pack"]["lines"]
    assert any("Keep this note" in line for line in diff["base_to_yours"]["lines"])


def test_upgrade_refuses_a_collection_that_reuses_a_skill_id(vault, tmp_path):
    install(vault, tmp_path)
    original = (vault / SKILL_PAGE).read_text()
    manifest = NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"1.1.0").replace(
        b"kind: skill, file: skills/keeper/SKILL.md, path: Skills/note-keeper",
        b"kind: collection, file: collections/keeper.md, path: Records/Keeper",
    )
    changed = write_folder(tmp_path, {
        "pack.yaml": manifest,
        "collections/notes.md": NOTES_PACK["collections/notes.md"],
        "collections/keeper.md": NOTES_PACK["collections/notes.md"].replace(b"Pack notes", b"Keeper"),
    }, "new")

    with pytest.raises(PackError) as refused:
        pack_plan.preview(vault, changed, surface="local")
    assert refused.value.code == "PACK_PART_KIND_CHANGED"
    assert (vault / SKILL_PAGE).read_text() == original


def test_a_returning_part_requires_resolving_the_page_the_user_kept(vault, tmp_path):
    install(vault, tmp_path)
    original = (vault / SKILL_PAGE).read_bytes()
    without_skill = write_folder(tmp_path, {
        "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"1.1.0").split(b"  - {id: keeper")[0],
        "collections/notes.md": NOTES_PACK["collections/notes.md"],
    }, "without-skill")
    down = pack_plan.preview(vault, without_skill, surface="local")
    pack_upgrade.upgrade(vault, without_skill, plan_id=down["plan_id"], surface="local")
    assert record_of(vault).parts["keeper"].in_pack is False

    returning = write_folder(tmp_path, {**NOTES_PACK, "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"1.2.0")}, "returning")
    preview = pack_plan.preview(vault, returning, surface="local")
    assert preview["plan_id"] is None and [entry["part"] for entry in preview["needs"]] == ["keeper"]
    mapped = {"keeper": {"map": SKILL_PAGE}}
    confirmed = pack_plan.preview(vault, returning, mapped, surface="local")
    pack_upgrade.upgrade(vault, returning, mapped, confirmed["plan_id"], surface="local")

    keeper = record_of(vault).parts["keeper"]
    assert keeper.in_pack and keeper.disposition == pack_record.MAPPED
    assert (vault / SKILL_PAGE).read_bytes() == original


def test_a_substituted_base_cannot_claim_a_field_the_user_added(vault, tmp_path):
    install(vault, tmp_path)
    page = vault / SKILL_PAGE
    page.write_text(page.read_text().replace("status: active\n", "status: active\nexample: Keep my field.\n"))
    original_zip = vault / record_of(vault).source
    substituted = skill_without_status(b"status: active\nexample: Keep my field.\n")
    original_zip.write_bytes(pack_source.zip_bytes(substituted))
    revised = write_folder(tmp_path, {
        **NOTES_PACK,
        "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"1.1.0"),
        "skills/keeper/SKILL.md": NOTES_PACK["skills/keeper/SKILL.md"].replace(b"Add the note", b"Record the short note"),
    }, "new")

    preview = pack_plan.preview(vault, revised, surface="local")
    upgraded = pack_upgrade.upgrade(vault, revised, plan_id=preview["plan_id"], surface="local")
    assert upgraded["held"] == ["keeper"] and "Add the note" in page.read_text()

    take_pack = {"keeper": {"take_pack": True}}
    resolution = pack_plan.preview(vault, revised, take_pack, surface="local")
    pack_install.install(vault, revised, take_pack, resolution["plan_id"], surface="local")

    assert "Record the short note" in page.read_text()
    assert vault_front(vault)["example"] == "Keep my field."

    claims_field = write_folder(tmp_path, {
        **skill_without_status(b"status: active\nexample: The pack asks for a different value.\n"),
        "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"1.2.0"),
    }, "claims-field")
    claimed = pack_plan.preview(vault, claims_field, surface="local")
    assert [part["action"] for part in claimed["parts"] if part["part"] == "keeper"] == ["hold"]


def test_a_hand_set_status_of_a_class_that_is_off_is_reported_as_off_not_on(vault, tmp_path):
    install(vault, tmp_path)
    page = vault / SKILL_PAGE
    page.write_text(page.read_text().replace("status: active", "status: draft", 1))

    off = pack_disable.disable(vault, "note-pack")
    on = pack_disable.enable(vault, "note-pack")

    assert "stays on" not in off["outcome"]
    assert status_of(vault) == "draft" and "a skill stays off" in on["outcome"]


@pytest.mark.parametrize("state", [pack_record.INSTALLING, pack_record.UPGRADING])
def test_disable_drops_an_unfinished_install_or_upgrade_that_a_rerun_cannot_finish(vault, tmp_path, state):
    # A refusal that only the commit makes would otherwise leave a pack that preview, upgrade and disable all refuse.
    install(vault, tmp_path)
    record = pack_record.read(vault, "note-pack")
    record.installed().state = state
    pack_record.write(vault, record)

    result = pack_disable.disable(vault, "note-pack")

    settled = record_of(vault)
    assert settled.state == "disabled" and settled.switch_pending is None and status_of(vault) == switch.off_status()
    assert "unfinished" in result["outcome"]


def test_a_pack_whose_unfinished_install_was_dropped_stays_off_until_a_higher_version_completes_it(vault, tmp_path):
    install(vault, tmp_path)
    record = pack_record.read(vault, "note-pack")
    record.installed().state = pack_record.INSTALLING
    pack_record.write(vault, record)
    pack_disable.disable(vault, "note-pack")

    with pytest.raises(PackError) as refused:
        pack_disable.enable(vault, "note-pack")

    assert refused.value.code == "PACK_DROPPED" and "raise its version" in refused.value.fix
    assert record_of(vault).dropped == "install"


def test_a_switch_paused_at_the_delivery_reserve_can_resume_or_be_superseded(vault, tmp_path):
    install(vault, tmp_path)
    with request_budget.bound_to(1):
        first = pack_disable.disable(vault, "note-pack")
    assert first["paused"] and "pack.disable" in first["outcome"]
    assert status_of(vault) == "active" and record_of(vault).switch_pending == "disable"
    pack_disable.disable(vault, "note-pack")
    assert record_of(vault).state == "disabled" and status_of(vault) == switch.off_status()
    with request_budget.bound_to(1):
        assert pack_disable.enable(vault, "note-pack")["paused"]
    pack_disable.disable(vault, "note-pack")
    assert record_of(vault).switch_pending is None and status_of(vault) == switch.off_status()


def test_a_mapping_proposes_the_new_version_and_never_extends_consent_to_a_changed_field(vault, tmp_path):
    my_notes(vault)
    install(vault, tmp_path, {"notes": {"map": MY_NOTES}})
    files = {**NOTES_PACK, "pack.yaml": NOTES_PACK["pack.yaml"].replace(b"1.0.0", b"1.1.0"),
             "collections/notes.md": NOTES_PACK["collections/notes.md"].replace(b"mood: {type: string}", b"mood: {type: integer}")}
    source = write_folder(tmp_path, files, "new")
    shown = pack_plan.preview(vault, source, {"notes": {"take_pack": True}}, surface="local")
    notes = next(part for part in shown["parts"] if part["part"] == "notes")
    assert notes["held"]["proposed"] == {"mood": {"type": "integer"}} and notes["optional_fields"] == ["mood"]

    original = write_folder(tmp_path, NOTES_PACK, "first")
    consent = {"notes": {"accept_differences": True}}
    first = pack_plan.preview(vault, original, consent, surface="local")
    pack_install.install(vault, original, consent, first["plan_id"], surface="local")
    assert status_of(vault) == "active"
    second = pack_plan.preview(vault, source, surface="local")
    result = pack_upgrade.upgrade(vault, source, plan_id=second["plan_id"], surface="local")
    assert result["held"] == ["notes"] and status_of(vault) == switch.off_status()


def test_take_pack_on_a_mapped_collection_writes_the_field_definitions_preview_showed(vault, tmp_path):
    files = {**NOTES_PACK, "collections/notes.md": NOTES_PACK["collections/notes.md"].replace(
        b"mood: {type: string}", b"mood: {type: string, description: 'Mood, see [[@keeper]]'}")}
    my_notes(vault)
    install(vault, tmp_path, {"notes": {"map": MY_NOTES}}, files)
    source = write_folder(tmp_path, files, "again")
    choice = {"notes": {"take_pack": True}}

    shown = pack_plan.preview(vault, source, choice, surface="local")
    pack_install.install(vault, source, choice, shown["plan_id"], surface="local")

    proposed = next(part for part in shown["parts"] if part["part"] == "notes")["held"]["proposed"]["mood"]
    assert "@keeper" not in proposed["description"]
    written = manifest_of(vault, MY_NOTES)["item_schema"]["fields"]["mood"]
    assert written == proposed


def test_preview_rejects_duplicate_names_among_new_skills(vault, tmp_path):
    files = {**NOTES_PACK, "skills/other/SKILL.md": NOTES_PACK["skills/keeper/SKILL.md"],
             "pack.yaml": NOTES_PACK["pack.yaml"] + b"  - {id: other, kind: skill, file: skills/other/SKILL.md, path: Skills/other}\n"}
    source = write_folder(tmp_path, files)
    shown = pack_plan.preview(vault, source, surface="local")
    assert not shown["plan_id"] and "keeper" in shown["needs"][0]["fix"] and "other" in shown["needs"][0]["fix"]
    assert shown["skills"][0]["frontmatter"]["name"] == "note-keeper"
    assert pack_plan.preview(vault, source, {"other": {"skip": True}}, surface="local")["plan_id"]
