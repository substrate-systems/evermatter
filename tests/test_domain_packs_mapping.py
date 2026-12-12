"""A mapped collection must admit the rows the pack declares."""

import pytest

from evermatter import structured_collections as collections
from evermatter.domain_packs import mapped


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
