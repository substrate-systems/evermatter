"""The record of installed packs: hash-guarded writes, apart from the selection file; canonical hashes by kind."""

from __future__ import annotations

import json

import pytest

from evermatter import knowledge_packs
from evermatter.domain_packs import canonical, record
from evermatter.domain_packs.errors import PackError
from evermatter.vocabulary import registry


def entry(pack_id="reading-list", version="1.0.0", state=record.INSTALLED):
    plan = {"source_digest": "d" * 64, "strategy": "", "resolutions": {"sessions": {"map": "abc"}},
            "parts": [{"id": "sessions", "kind": "collection", "action": "map", "target": "abc",
                       "page": "Knowledge Base/Records/Sessions/_collection.md"}]}
    return record.PackRecord(id=pack_id, version=version, state=state, plan_id="p" * 64, plan=plan,
                             capabilities=[], source=record.source_rel(pack_id, version))


def test_a_pack_entry_survives_a_write_and_a_read_with_its_parts(vault):
    held = record.PartRecord("sessions", "collection", record.MAPPED, target="abc", base_hash="h", held={"reason": "blocking"})
    first = record.read(vault, "reading-list")
    pack = entry()
    pack.parts["sessions"] = held
    first.entry = pack

    reread = record.write(vault, first)

    assert reread.entry.parts["sessions"] == held
    assert reread.guard.expected_content_hash is not None


def test_a_write_from_a_stale_read_is_refused_so_two_operations_cannot_overwrite_each_other(vault):
    first, second = record.read(vault, "reading-list"), record.read(vault, "reading-list")
    first.entry = entry()
    second.entry = entry(version="2.0.0")
    record.write(vault, first)

    with pytest.raises(PackError) as error:
        record.write(vault, second)

    assert error.value.code == "PACK_RECORD_CHANGED" and "again" in error.value.fix
    assert record.read(vault, "reading-list").installed().version == "1.0.0"


def test_a_checkpoint_reads_and_changes_only_its_pack_even_if_another_record_is_damaged(vault):
    damaged = vault / record.record_rel("other")
    damaged.parent.mkdir(parents=True, exist_ok=True)
    damaged.write_text("{unreadable")
    current = record.read(vault, "reading-list")
    current.entry = entry()
    assert record.write(vault, current).installed().id == "reading-list"
    assert damaged.read_text() == "{unreadable"


def test_a_selection_write_keeps_the_record_because_the_two_files_are_apart(vault):
    current = record.read(vault, "reading-list")
    current.entry = entry()
    record.write(vault, current)
    before = (vault / record.record_rel("reading-list")).read_bytes()

    knowledge_packs.write_selected_packs(vault, ["creative"], source="test")
    knowledge_packs.write_selected_packs(vault, None, source="test")

    assert (vault / record.record_rel("reading-list")).read_bytes() == before
    assert json.loads(before)["pack"]["version"] == "1.0.0"


def test_a_malformed_confirmed_plan_is_rejected_before_publication(vault):
    current = record.read(vault, "reading-list")
    pack = entry()
    current.entry = pack
    reread = record.write(vault, current)
    path = vault / record.record_rel("reading-list")
    before = path.read_bytes()
    reread.installed().plan["parts"][0]["action"] = "unknown-action"

    with pytest.raises(PackError) as error:
        record.write(vault, reread)

    assert error.value.code == "PACK_RECORD_UPDATE_INVALID"
    assert path.read_bytes() == before


@pytest.mark.parametrize("content", ["{not json", '{"packs": []}', '{"packs": {"reading-list": {"parts": []}}}'])
def test_an_unreadable_record_names_the_file_to_restore(vault, content):
    path = vault / record.record_rel("reading-list")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)

    with pytest.raises(PackError) as error:
        record.read(vault, "reading-list")

    assert error.value.code == "PACK_RECORD_UNREADABLE" and record.record_rel("reading-list") in error.value.fix


# --- canonical hashes ------------------------------------------------------------------------------------------------


def test_a_skills_status_is_no_edit_but_a_changed_step_is():
    front = {"name": "reading", "description": "Use when reading."}
    base = canonical.skill(front, "# Steps\n\n1. Find the book.\n")

    assert canonical.skill({**front, "status": "archived"}, "# Steps\n\n1. Find the book.\n") == base
    assert canonical.skill(front, "# Steps\r\n\r\n1. Find the book.\r\n") == base
    assert canonical.skill(front, "# Steps\n\n1. Find the shelf.\n") != base


def test_a_collection_hash_ignores_what_the_vault_writes_and_notices_a_field_change():
    authored = {"type": "collection", "title": "Books", "item_schema": {"natural_key": ["key"], "fields": {"key": {"type": "string"}}}}
    stored = {**authored, "exomem_id": "x", "created": "2026-01-01", "storage": {"strategy": "sqlite", "source": "Items"}}
    changed = {**authored, "item_schema": {"natural_key": ["key"], "fields": {"key": {"type": "string"}, "note": {"type": "string"}}}}

    assert canonical.collection(stored, "") == canonical.collection(authored, "")
    assert canonical.collection(changed, "") != canonical.collection(authored, "")


def test_a_vocabulary_entry_hash_ignores_where_the_entry_was_loaded_from():
    pack = registry.Entry(key="vault.x", description="d", origin="pack")
    vault_entry = registry.Entry(key="vault.x", description="d", origin="vault")

    assert canonical.vocabulary_entry(pack) == canonical.vocabulary_entry(vault_entry)
    assert canonical.vocabulary_entry(registry.Entry(key="vault.x", description="other")) != canonical.vocabulary_entry(pack)
