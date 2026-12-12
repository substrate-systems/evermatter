"""A mapped collection must admit the rows the pack declares."""

import pytest
from domain_pack_support import edited, write_folder
from test_domain_packs_switch import MY_NOTES, NOTES_PACK, install, my_notes, record_of

from evermatter import automatic_collection, record_memory
from evermatter import structured_collections as collections
from evermatter.domain_packs import mapped, plan, upgrade
from evermatter.domain_packs.errors import PackError


def manifest(value, **extra):
    fields = {"key": {"type": "string"}, "value": value, **extra}
    return {"item_schema": {"fields": fields, "natural_key": ["key"]}}


def objects(**properties):
    return {"type": "array", "items": {"type": "object", "properties": properties}}


@pytest.mark.parametrize(("wide", "narrow", "row"), [
    ({"type": "string"}, {"type": "string", "required": True}, {}),
    ({"type": "enum", "enum": [True, 1]}, {"type": "enum", "enum": [1]}, {"value": True}),
    (objects(), objects(amount={"type": "integer"}), {"value": [{"amount": "unknown"}]}),
    (objects(code={"type": "string"}), objects(code={"type": "string", "required": True}), {"value": [{}]}),
    ({"type": "array", "items": {"type": "enum", "enum": [1, 1.0]}},
     {"type": "array", "items": {"type": "enum", "enum": [1]}}, {"value": [1.0]}),
])
def test_a_row_the_destination_refuses_holds_the_mapping_only_in_that_direction(wide, narrow, row):
    pack, current = manifest(wide), manifest(narrow)
    values = {"key": "sample", **row}
    collections._parse_schema(1, pack["item_schema"]).validate(values)
    destination = collections._parse_schema(1, current["item_schema"])
    with pytest.raises(collections.CollectionError):
        destination.validate(values)

    hold, consent = mapped.assessment(pack, current, [])
    assert hold and hold["blocking"] and not hold["proposed"]
    assert mapped.assessment(pack, current, consent) == (None, [])
    assert mapped.assessment(current, pack, []) == (None, [])
    assert [item.field for item in mapped.differences(current, pack)] == ["value"]


def test_consent_covers_both_field_definitions_even_when_enum_choices_compare_equal_in_python():
    pack = manifest({"type": "enum", "enum": [1]})
    current = manifest({"type": "enum", "enum": [True]})
    hold, consent = mapped.assessment(pack, current, [])
    assert hold and consent
    changed = manifest({"type": "enum", "enum": [1.0]})
    assert mapped.assessment(pack, changed, consent)[0]
    assert mapped.assessment(changed, current, consent)[0]


def test_preview_shows_metadata_references_and_extra_optional_fields_without_holding():
    pack = manifest(objects(code={"type": "string", "references": {"collection": "@catalogue"}}))
    current = manifest(objects(code={"type": "string"}), extra={"type": "date"})
    current["item_schema"]["fields"]["key"]["description"] = "Identifier"
    assert {item.field for item in mapped.differences(pack, current)} == {"value", "key", "extra"}
    assert mapped.assessment(pack, current, []) == (None, [])


def test_a_different_nested_type_still_requires_consent_when_the_collection_accepts_both():
    pack = manifest(objects(amount={"type": "integer"}))
    current = manifest(objects(amount={"type": "number"}))
    hold, _ = mapped.assessment(pack, current, [])
    assert hold and hold["blocking"] and not hold["proposed"]


def test_upgrade_shows_the_current_mapping_and_refuses_a_plan_after_the_owner_fixes_it(vault, tmp_path):
    mine = my_notes(vault)
    install(vault, tmp_path, {"notes": {"map": MY_NOTES}})
    files = edited(NOTES_PACK, "pack.yaml", "1.0.0", "1.1.0")
    files = edited(files, "collections/notes.md", "mood: {type: string}", "mood: {type: integer}")
    source = write_folder(tmp_path, files, "new")

    before = plan.preview(vault, source, surface="local")
    notes = next(part for part in before["parts"] if part["part"] == "notes")
    assert notes["action"] == "hold"
    assert [item["field"] for item in notes["differences"] if item["blocking"]] == ["mood"]

    _, text = record_memory.collection_manifest(vault, mine)
    revised = automatic_collection.with_added_fields(text, {"mood": {"type": "integer"}})
    guards = record_memory.record_memory(vault, action="inspect", collection=mine)["lifecycle_guards"]
    record_memory.record_memory(vault, action="revise", collection=mine, manifest_text=revised, why="Add mood", **guards)

    after = plan.preview(vault, source, surface="local")
    notes = next(part for part in after["parts"] if part["part"] == "notes")
    assert notes["action"] == "hold" and notes["differences"] == []
    assert after["plan_id"] and after["plan_id"] != before["plan_id"]
    with pytest.raises(PackError) as refused:
        upgrade.upgrade(vault, source, plan_id=before["plan_id"], surface="local")
    assert refused.value.code == "PACK_PLAN_CHANGED"
    assert record_of(vault).version == "1.0.0"
