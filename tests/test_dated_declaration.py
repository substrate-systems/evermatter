"""The `dated` manifest declaration: which fields of a collection mark a date that binds the person."""

import pytest

from evermatter import planning
from evermatter import structured_collections as collections

DATED_ID = "d4a7e000-0000-4000-8000-000000000001"

FIELDS = (
    "    title: {type: string, required: true}\n"
    "    begins: {type: datetime}\n"
    "    finishes: {type: datetime}\n"
    "    pay_by: {type: date}\n"
    "    note: {type: string}\n"
    "    phase: {type: enum, enum: [booked, held, cancelled]}\n"
    "    outcome: {type: string}\n"
)


def manifest(dated: str, *, derived: bool = False, fields: str = FIELDS) -> bytes:
    """A small Records manifest that carries one `dated` declaration."""
    layout = ("view_mode: summary\nderived: true\nstorage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\n"
              if derived else "storage:\n  strategy: markdown-items\n  source: Items\n  format_version: 1\n")
    return (f"---\ntype: collection\nexomem_id: {DATED_ID}\ntitle: Visits\nsemantic_profile: records\n"
            f"collection_version: 1\nschema_version: 1\nlifecycle: active\n{dated}{layout}"
            f"item_schema:\n  natural_key: [title]\n  fields:\n{fields}---\n").encode()


def parse(tmp_path, dated: str, **options):
    return collections.parse_manifest_bytes(
        tmp_path, tmp_path / "Knowledge Base/Records/Visits/_collection.md", manifest(dated, **options))


def test_a_deadline_only_collection_is_dated(tmp_path):
    """A bills collection has a due date and no start; a rule that required `starts` would leave it off the agenda."""
    parsed = parse(tmp_path, "dated: {due: pay_by}\n")
    assert parsed.dated == collections.DatedDeclaration(due="pay_by")
    collections.require_valid_dated(parsed)


def test_a_declaration_carries_its_state_and_closed_values(tmp_path):
    parsed = parse(tmp_path, "dated: {starts: begins, ends: finishes, state: phase, closed_states: [cancelled], "
                             "label: title}\n")
    assert parsed.dated == collections.DatedDeclaration("begins", "finishes", None, "phase", ("cancelled",), "title")
    assert parse(tmp_path, "").dated is None


def test_a_plan_with_a_window_start_is_dated_by_default(tmp_path):
    """A plan written before `dated` existed keeps its dates once it has window fields, with no manifest edit."""
    both = parse(tmp_path, "", fields=FIELDS + "    window_start: {type: date}\n    window_end: {type: date}\n")
    start_only = parse(tmp_path, "", fields=FIELDS + "    window_start: {type: date}\n")
    none = parse(tmp_path, "")
    assert planning.default_dated(both.schema) == collections.DatedDeclaration(starts="window_start", ends="window_end")
    assert planning.default_dated(start_only.schema) == collections.DatedDeclaration(starts="window_start")
    assert planning.default_dated(none.schema) is None


@pytest.mark.parametrize(("dated", "fragment"), [
    ("dated: [begins]\n", "dated must be a mapping"),
    ("dated: {starts: begins, kind: appointment}\n", "dated has unknown key kind; remove it"),
    ("dated: {state: phase}\n", "dated.due is required"),
    ("dated: {starts: note}\n", "starts names the string field note; it must name a declared date or datetime field, one of:"),
    ("dated: {starts: missing}\n", "starts names no declared field"),
    ("dated: {due: pay_by, state: begins}\n", "state names the datetime field begins"),
    ("dated: {starts: begins, closed_states: [cancelled]}\n", "closed_states needs dated.state"),
    ("dated: {starts: begins, state: phase, closed_states: [gone]}\n", "lists gone, which is not a choice of phase"),
    ("dated: {starts: begins, state: outcome, closed_states: [done, done]}\n", "names a value twice"),
], ids=["not-a-mapping", "unknown-key", "no-date", "non-date-field", "undeclared-field", "date-as-state",
        "closed-without-state", "closed-not-a-choice", "closed-twice"])
def test_a_malformed_declaration_is_refused_naming_what_to_change(tmp_path, dated, fragment):
    parsed = parse(tmp_path, dated)
    with pytest.raises(collections.CollectionError) as refused:
        collections.require_valid_dated(parsed)
    assert refused.value.code == "INVALID_COLLECTION_DATED"
    assert fragment in str(refused.value)


def test_closed_values_of_a_free_text_state_are_taken_as_declared(tmp_path):
    """A state field with no declared choices has nothing to check the closed values against, so none is refused."""
    parsed = parse(tmp_path, "dated: {starts: begins, state: outcome, closed_states: [done, dropped]}\n")
    collections.require_valid_dated(parsed)
    assert parsed.dated.closed_states == ("done", "dropped")


def test_a_derived_collection_cannot_declare_dates(tmp_path):
    """A derived collection keeps its rows outside the store, so an index of its dates could never be built."""
    parsed = parse(tmp_path, "dated: {starts: begins}\n", derived=True)
    with pytest.raises(collections.CollectionError) as refused:
        collections.require_valid_dated(parsed)
    assert refused.value.code == "INVALID_COLLECTION_DATED"
    assert "derived collection" in str(refused.value)


def test_a_manifest_that_used_dated_for_something_else_stays_readable(tmp_path):
    """A manifest written before the declaration existed keeps working after an upgrade; it just lists no dates."""
    parsed = parse(tmp_path, "dated: yes\n")
    assert parsed.dated is None and parsed.collection_id == DATED_ID
