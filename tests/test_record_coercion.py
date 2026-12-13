"""An append or update converts a value of the wrong JSON type only when the conversion is exact.

Each case names the failure that only it catches: a mistyped value refused although its repair is
exact, a repair that changes what the caller sent, and a revision that rewrites stored values.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from test_collection_store_writer import CID, KEY, create, manifest_text
from test_collection_store_writer import store as store  # noqa: F401 - the fixture, by name
from test_write_no_loss import _mcp, _mcp_call

from evermatter import commands, records
from evermatter import structured_collections as collections
from evermatter.collection_store import tokens


def test_an_append_stores_each_exact_mismatch_in_its_field_type_and_says_so(
    vault: Path, monkeypatch
) -> None:
    """Defect: a model that sent 42 for a text field, "42" for a count or one tag for a tag list
    got a refusal and a round trip, although each value has exactly one stored form."""
    setup_ledger_collection(vault)
    item = ledger_item(word_count="42", exact_text=42, channels="digest")

    receipt = _mcp_call(_mcp(monkeypatch), "add_record",
                        {"collection": LEDGER_COLLECTION_PATH, "item": item, "why": "log the note"})

    assert receipt["coerced"] == [
        {"field": "word_count", "supplied": "42", "stored": 42},
        {"field": "exact_text", "supplied": 42, "stored": "42"},
        {"field": "channels", "supplied": "digest", "stored": ["digest"]},
    ]
    [row] = commands.op_record_memory(vault, "query", collection=LEDGER_COLLECTION_PATH,
                                      output_format="json")["rows"]
    assert (row["word_count"], row["exact_text"], row["channels"]) == (42, "42", ["digest"])


@pytest.mark.parametrize(
    ("field", "sent"),
    [
        ("word_count", "042"),  # integer text that does not read back as sent
        ("word_count", 3.5),  # a number with a fraction
        ("exact_text", True),  # a boolean is no integer
    ],
)
def test_a_mismatch_with_no_exact_conversion_stays_refused(
    vault: Path, field: str, sent: object
) -> None:
    """Defect: a conversion that changes the value, such as 3.5 to 3 or true to "True", would
    store what the caller never sent."""
    setup_ledger_collection(vault)

    with pytest.raises(collections.CollectionError) as refused:
        records.append_record(vault, LEDGER_COLLECTION_PATH, item=ledger_item(**{field: sent}),
                              why="log the note", hold=False)

    assert (refused.value.code, refused.value.details["field"]) == ("SCHEMA_FIELD_TYPE", field)
    assert list((vault / LEDGER_COLLECTION_PATH).parent.glob("Entries/*.md")) == []


def test_a_store_update_stores_canonical_integer_text_as_a_number(store) -> None:
    """Defect: the store's own write path, which most collections take, converted nothing."""
    create(store)
    first = store.append_record(CID, item={"title": "One", "count": 1}, item_key=KEY, why="observe")

    receipt = store.update_record(CID, item_key=KEY, changes={"count": "7"}, why="recount",
                                  expected_container_hash=first["after_container_hash"],
                                  expected_item_version=first["after_item_hash"])

    assert receipt["coerced"] == [{"field": "count", "supplied": "7", "stored": 7}]
    assert json.loads(store._item(CID, KEY)["values_json"])["count"] == 7


def test_a_planning_item_is_repaired_before_its_own_text_rules_read_it(store) -> None:
    """Defect: Planning checks its title before the shared value rules, so an integer title was
    refused there."""
    create(store, "planning")

    receipt = store.append_record(CID, item={"title": 3}, item_key=KEY, why="plan")

    assert receipt["coerced"] == [{"field": "title", "supplied": 3, "stored": "3"}]
    assert json.loads(store._item(CID, KEY)["values_json"])["title"] == "3"


def test_a_revision_converts_no_stored_value(store) -> None:
    """Defect: a revision that retypes a field would rewrite every stored value that no write
    supplied."""
    create(store)
    stored = store.append_record(CID, item={"title": "One", "count": 7}, item_key=KEY,
                                 why="observe")
    retyped = manifest_text().replace("count: {type: integer}", "count: {type: string}")

    with pytest.raises(collections.CollectionError) as refused:
        store.revise_collection(CID, manifest_text=retyped, why="retype the count",
                                expected_manifest_hash=tokens.manifest_hash(manifest_text()),
                                expected_container_hash=stored["after_container_hash"])

    assert refused.value.code == "SCHEMA_FIELD_TYPE"
    assert json.loads(store._item(CID, KEY)["values_json"])["count"] == 7
