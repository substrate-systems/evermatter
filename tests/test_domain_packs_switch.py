"""Disable and enable: one switch rule decides every skill status, and neither operation touches data.

A temporary file vault is enough here: a pack whose collection declares no reference installs without the store, and
these operations read only pages, the record and the kept source.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from domain_pack_support import files_of, write_folder  # noqa: F401

from evermatter import commands, lifecycle_statuses, record_memory, vault
from evermatter.domain_packs import disable as pack_disable
from evermatter.domain_packs import install as pack_install
from evermatter.domain_packs import plan as pack_plan
from evermatter.domain_packs import record as pack_record
from evermatter.domain_packs.errors import PackError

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


def record_of(vault_root: Path):
    return pack_record.read(vault_root).pack("note-pack")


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
    assert enabled["outcome"].startswith("Note pack is enabled, but its skills stay off")


def skill_without_status(status_line: bytes) -> dict:
    return {**NOTES_PACK, "skills/keeper/SKILL.md": NOTES_PACK["skills/keeper/SKILL.md"].replace(b"status: active\n", status_line)}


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


def test_an_unknown_or_unfinished_pack_is_refused_with_the_fix(vault, tmp_path):
    with pytest.raises(PackError) as unknown:
        pack_disable.disable(vault, "no-such-pack")
    assert unknown.value.code == "PACK_NOT_INSTALLED" and "installed pack" in unknown.value.fix

    install(vault, tmp_path)
    record = pack_record.read(vault)
    record.packs["note-pack"].state = pack_record.INSTALLING
    pack_record.write(vault, record)
    with pytest.raises(PackError) as unfinished:
        pack_disable.enable(vault, "note-pack")
    assert unfinished.value.code == "PACK_NOT_SETTLED" and "pack.install again" in unfinished.value.fix
