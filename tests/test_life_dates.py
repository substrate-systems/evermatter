"""Registry, write and read checks for entity life dates."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from evermatter import (
    audit,
    commands,
    entity_types,
    life_dates,
    page_fields,
    read_engine_client,
    record_currency,
    time_zone_setting,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.governance import egress, principal
from evermatter.vocabulary import registry


def test_life_date_pack_rejects_an_invalid_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = registry.pack_entries(page_fields.PACK)
    monkeypatch.setattr(
        registry, "pack_entries",
        lambda name: tuple(
            replace(entry, attributes={**entry.attributes, "bound": "past"})
            if entry.key == "birth-date" else entry
            for entry in entries
        ),
    )
    with pytest.raises(RuntimeError, match="life-date bound must be start or end"):
        page_fields.SPEC.adapter.parse_document({"entries": {}})


def test_overlay_cannot_grant_a_life_date_role(vault: Path) -> None:
    page_fields.registry_path(vault).write_text(
        "schema_version: 1\nentries:\n  extra-date:\n    label: Extra date\n"
        "    attributes: {field: extra_date, role: life-date, bound: start}\n",
        encoding="utf-8",
    )
    snapshot = registry.load(page_fields.SPEC, vault)
    assert page_fields.WIDENING_CODE in snapshot.findings[0]["detail"]
    assert page_fields.life_date_fields(vault) == {"start": "birth_date", "end": "death_date"}


def test_life_span_does_not_inherit_and_survives_saving_the_registry(vault: Path) -> None:
    def row(label: str) -> dict:
        return {
            "folder": f"{label}s", "label": label, "parent": "concept",
            "aliases": [],
            "capture_guidance": f"A {label.lower()} page.",
        }

    proposal = entity_types.empty_proposal()
    proposal["entity_types"] = {
        "horse": row("Horse"),
        "place": {**row("Place"), "life_span": False},
    }
    entity_types.save_registry(vault, proposal, expected_hash=None, observed_ids=())
    types = entity_types.load_entity_types(vault)
    assert not types.findings
    assert types.has_life_span("horse")
    assert types.has_life_span("unregistered")
    for type_id in ("organization", "concept", "library", "decision", "place"):
        assert not types.has_life_span(type_id)
    assert registry.load(entity_types.SPEC, vault).entries["place"].attributes["life_span"] is False
    horse = commands.op_link(
        vault, entity_type="horse", name="Brindle Reed", summary="A fictional horse.",
        facets={"birth_date": "2011~"},
    )
    assert _front(vault / horse["path"])["birth_date"] == "2011~"


@pytest.mark.parametrize(
    ("value", "bound", "earliest", "latest", "display"),
    [
        (2011, "start", "2011-01-01", "2011-12-31", "2011"),
        (date(2011, 5, 3), "start", "2011-05-03", "2011-05-03", "2011-05-03"),
        ("2012-02", "start", "2012-02-01", "2012-02-29", "2012-02"),
        ("2011~", "start", "2011-01-01", "2011-12-31", "about 2011"),
        ("2011-05~", "start", "2011-05-01", "2011-05-31", "about 2011-05"),
        ("2011-05-03~", "start", "2011-05-03", "2011-05-03", "about 2011-05-03"),
        ("../2026-12-26", "end", "0001-01-01", "2026-12-26", "on or before 2026-12-26"),
    ],
)
def test_life_date_forms(value, bound, earliest, latest, display) -> None:
    parsed = life_dates.parse(value, bound)
    assert parsed.earliest == date.fromisoformat(earliest)
    assert parsed.latest == date.fromisoformat(latest)
    assert parsed.display == display


@pytest.mark.parametrize(
    ("value", "bound"),
    [
        ("2011-02-30", "start"), ("about 2011", "start"), ("20110503", "start"),
        ("../2011-05-03", "start"), ("../2011-05", "end"), ("../2011-05-03~", "end"),
        ("0000", "start"), ("2011-13", "end"), (True, "start"), (2011.5, "start"),
    ],
)
def test_life_date_refuses_values_outside_the_forms(value, bound) -> None:
    with pytest.raises(ValueError, match="Use YYYY-MM-DD, YYYY-MM or YYYY"):
        life_dates.parse(value, bound)


@pytest.mark.parametrize(
    ("birth", "death", "today", "expected"),
    [
        ("1990-06-15", None, "2026-06-14", "35"),
        ("1990-06-15", None, "2026-06-15", "36"),
        ("2012-02-29", None, "2025-02-28", "12"),
        ("2012-02-29", None, "2025-03-01", "13"),
        ("1990-06", None, "2026-06-14", "35 or 36"),
        ("1990-06", None, "2026-06-30", "36"),
        ("1990", None, "2026-03-01", "35 or 36"),
        ("2026", None, "2026-03-01", "under 1"),
        ("2011~", None, "2026-10-01", "about 15"),
        ("2011~", None, "2024-05-03", "about 12"),
        ("2016~", None, "2026-06-30", "about 9"),
        ("2016~", None, "2026-07-01", "about 10"),
        ("2011-05~", None, "2026-05-10", "about 14"),
        ("2011-05-03~", None, "2026-05-03", "about 15"),
        ("1930-02-01", "2010-05-01", "2026-10-01", "80"),
        ("1950-06-01", "2026", "2026-03-01", "75"),
        ("1950-06-15", "2026-06", "2026-10-01", "75 or 76"),
        ("1950-06-15", "2026-06~", "2026-10-01", "about 76"),
        ("1950-06-15", "2026-06-15~", "2026-10-01", "about 76"),
        ("1950-06-15", "2026~", "2026-10-01", "about 76"),
        ("1950", "2026", "2026-10-01", "75 or 76"),
        ("1950", "2026~", "2026-10-01", "about 75 or 76"),
        ("1950", "../2026-10-01", "2026-10-01", None),
        ("2015", "2015-03-01", "2026-10-01", "under 1"),
        ("1950-12", "2026-01", "2026-10-01", "75"),
        ("1950-12", "2026", "2026-12-31", "75 or 76"),
    ],
)
def test_age_uses_full_years_at_both_ends(birth, death, today, expected) -> None:
    parsed_birth = life_dates.parse(birth, "start")
    parsed_death = life_dates.parse(death, "end") if death else None
    assert life_dates.age(parsed_birth, parsed_death, date.fromisoformat(today)) == expected


_PERSON = "Knowledge Base/Entities/People/Rin Fallow.md"
_ORGANIZATION = "Knowledge Base/Entities/Organizations/Rin Fallow.md"
_BODY = "# Rin Fallow\n\n## Summary\n\nA fictional entity.\n"
_FRONT = {"type": "entity", "entity_type": "person", "title": "Rin Fallow", "status": "active"}


def _page(root: Path, path: str, frontmatter: dict) -> Path:
    page = root / path
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\n{vault_module.serialize_frontmatter(frontmatter)}\n---\n\n{_BODY}", encoding="utf-8"
    )
    return page


def _front(page: Path) -> dict:
    return vault_module.parse_frontmatter(page.read_text(encoding="utf-8"))[0]


def _edit_field(vault: Path, path: str, field: str, value: object) -> dict:
    return commands.op_edit_memory(
        vault, path=path, why="Correct the date.",
        operation={"kind": "patch_frontmatter", "field": field, "value": value},
    )


@pytest.mark.parametrize("writer", ["edit", "link", "create", "overwrite", "move"])
def test_writers_agree_on_a_life_date_and_its_refusal(vault: Path, writer: str) -> None:
    if writer in {"edit", "overwrite"}:
        _page(vault, _PERSON, _FRONT)
    elif writer == "move":
        _page(vault, _ORGANIZATION, {**_FRONT, "entity_type": "organization"})
        (vault / _PERSON).parent.mkdir(parents=True, exist_ok=True)

    def write(value: str) -> dict:
        if writer == "edit":
            return _edit_field(vault, _PERSON, "birth_date", value)
        if writer == "link":
            return commands.op_link(
                vault, entity_type="person", name="Rin Fallow", summary="A fictional person.",
                facets={"birth_date": value},
            )
        if writer == "move":
            return commands.op_move_file(
                vault, old_path=_ORGANIZATION, new_path=_PERSON,
                fields={"entity_type": "person", "birth_date": value},
            )
        if writer == "overwrite":
            return commands.op_create_file(
                vault, path=_PERSON, overwrite=True,
                content=f"---\n{vault_module.serialize_frontmatter(_FRONT)}\nbirth_date: {value}\n---\n\n{_BODY}",
            )
        (vault / _PERSON).parent.mkdir(parents=True, exist_ok=True)
        return commands.op_create_file(
            vault, path=_PERSON, content=_BODY, frontmatter={**_FRONT, "birth_date": value},
        )

    with pytest.raises((ValueError, OpError)) as refused:
        write("2011-02-30")
    assert "birth_date has an invalid date." in str(refused.value)
    assert "Use YYYY-MM-DD, YYYY-MM or YYYY. Add ~ for an estimate (for example 2011~)." in str(refused.value)
    if writer in {"edit", "overwrite"}:
        assert _front(vault / _PERSON) == _FRONT
    else:
        assert not (vault / _PERSON).exists()
    result = write("2011~")
    path = result.get("path") if writer == "link" else _PERSON
    assert _front(vault / path)["birth_date"] == "2011~"


def test_kind_move_to_a_type_without_life_span_refuses(vault: Path) -> None:
    person = _page(vault, _PERSON, {**_FRONT, "birth_date": "2011~"})
    (vault / _ORGANIZATION).parent.mkdir(parents=True, exist_ok=True)
    with pytest.raises((ValueError, OpError), match="birth_date.*organization.*life_span: false"):
        commands.op_move_file(
            vault, old_path=_PERSON, new_path=_ORGANIZATION, fields={"entity_type": "organization"},
        )
    assert _front(person)["birth_date"] == "2011~"
    assert not (vault / _ORGANIZATION).exists()


def test_unrelated_edits_keep_old_entity_values_and_ordinary_note_keys(vault: Path) -> None:
    person = _page(vault, _PERSON, {**_FRONT, "birth_date": "spring 2011"})
    commands.op_edit_memory(
        vault, path=_PERSON, why="Add detail.",
        operation={
            "kind": "replace_body", "new_body": _BODY + "\nNew detail.\n",
            "expected_hash": commands.op_get(vault, path=_PERSON)["content_hash"],
        },
    )
    assert "New detail." in person.read_text(encoding="utf-8")
    assert _front(person)["birth_date"] == "spring 2011"
    note = "Knowledge Base/Loose note.md"
    ordinary = _page(vault, note, {"title": "Loose note", "birth_date": "12/05/1990"})
    _edit_field(vault, note, "birth_date", "12/06/1990")
    assert _front(ordinary)["birth_date"] == "12/06/1990"


def test_writes_check_the_owner_day_and_which_dates_can_overlap(vault: Path, monkeypatch) -> None:
    monkeypatch.setattr(record_currency, "owner_day", lambda root: record_currency.Day(date(2026, 3, 1), UTC))
    person = _page(vault, _PERSON, {**_FRONT, "birth_date": "2015"})
    _edit_field(vault, _PERSON, "death_date", "2015-03-01")
    with pytest.raises(ValueError, match="death_date ends before the earliest day of birth_date"):
        _edit_field(vault, _PERSON, "death_date", "../2014-12-31")
    assert _front(person)["death_date"] == "2015-03-01"
    with pytest.raises(ValueError, match="birth_date starts after the owner's local day"):
        _edit_field(vault, _PERSON, "birth_date", "2026-03-02")


def test_declared_facet_keeps_working_on_an_opted_out_type(vault: Path) -> None:
    proposal = entity_types.empty_proposal()
    proposal["facets"] = {"concept": {"birth_date": {"cardinality": "single", "value": "date"}}}
    saved = entity_types.save_registry(vault, proposal, expected_hash=None, observed_ids=())
    assert not entity_types.load_entity_types(vault).findings

    page = commands.op_link(
        vault, entity_type="concept", name="Rin Fallow", summary="A fictional entity.",
        facets={"birth_date": "2011~", "death_date": "2026-03-01"},
    )
    assert _front(vault / page["path"])["birth_date"] == "2011~"
    assert commands.op_read_memory(vault, path=page["path"])["age"] == "about 14"
    proposal["facets"]["person"] = {"birth_date": {"cardinality": "single", "value": "date"}}
    entity_types.save_registry(vault, proposal, expected_hash=saved["content_hash"], observed_ids=())
    report = audit.audit(vault, categories=["frontmatter_compliance"])
    unneeded = [finding.detail for finding in report.findings if "no longer needed" in finding.detail]
    assert len(unneeded) == 1 and "'person'" in unneeded[0]


def test_a_facet_of_several_values_keeps_its_own_rules_and_gives_no_age(vault: Path) -> None:
    proposal = entity_types.empty_proposal()
    proposal["facets"] = {"person": {"birth_date": {"cardinality": "multi", "value": "date"}}}
    entity_types.save_registry(vault, proposal, expected_hash=None, observed_ids=())
    page = commands.op_link(
        vault, entity_type="person", name="Rin Fallow", summary="A fictional person.",
        facets={"birth_date": ["2011-01-02", "2012-01-02"]},
    )
    assert _front(vault / page["path"])["birth_date"] == ["2011-01-02", "2012-01-02"]
    read = commands.op_read_memory(vault, path=page["path"])
    assert not {"age", "life_dates", "life_date_warning"} & set(read)

    # An edit is held to the same rules as the creation.
    _edit_field(vault, page["path"], "birth_date", ["2011-01-03"])
    assert _front(vault / page["path"])["birth_date"] == ["2011-01-03"]
    for refused in (["spring 2011"], ["2011-01-03", ""], "2011-01-03"):
        with pytest.raises(Exception, match="facet 'birth_date' takes|facet 'birth_date' values"):
            _edit_field(vault, page["path"], "birth_date", refused)
    assert _front(vault / page["path"])["birth_date"] == ["2011-01-03"]


def test_a_retired_death_date_stops_the_age(vault: Path) -> None:
    _page(vault, _PERSON, {**_FRONT, "birth_date": "1950-06-01", "death_date": "2000-06-01"})
    assert _read_entity(vault, "full")["age"] == "50"
    page_fields.registry_path(vault).write_text(
        "schema_version: 1\nentries:\n  death-date: {status: deprecated}\n", encoding="utf-8",
    )
    assert page_fields.life_date_fields(vault) == {"start": "birth_date"}
    assert "age" not in _read_entity(vault, "full")


def _read_entity(vault: Path, reader: str, path: str = _PERSON) -> dict:
    if reader == "fetch":
        return commands.op_fetch(vault, id=path)
    return commands.op_read_memory(vault, path=path, frontmatter_only=reader == "header")


@pytest.mark.parametrize("reader", ["full", "header", "fetch"])
def test_readers_change_age_at_the_owners_midnight_without_a_write(
    vault: Path, reader: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _page(vault, _PERSON, {**_FRONT, "birth_date": "1990-06-15"})
    page.write_text(page.read_text(encoding="utf-8").replace('"1990-06-15"', "1990-06-15"), encoding="utf-8")
    before_bytes = page.read_bytes()
    with principal.request_scope(principal.owner_principal()):
        time_zone_setting.set_zone(vault, "Pacific/Auckland")
    monkeypatch.setattr(record_currency, "_now", lambda: datetime(2026, 6, 14, 11, 59, tzinfo=UTC))
    before = _read_entity(vault, reader)
    monkeypatch.setattr(record_currency, "_now", lambda: datetime(2026, 6, 14, 12, 0, tzinfo=UTC))
    after = _read_entity(vault, reader)
    assert before["age"] == "35"
    assert after["age"] == "36"
    assert before["life_dates"] == after["life_dates"] == {"birth_date": "1990-06-15"}
    if "content_hash" in before:
        assert before["content_hash"] == after["content_hash"]
    assert page.read_bytes() == before_bytes


@pytest.mark.parametrize("reader", ["full", "header", "fetch"])
def test_restricted_reader_sees_neither_the_date_nor_the_age(vault: Path, reader: str) -> None:
    _page(vault, _PERSON, {**_FRONT, "birth_date": "2011~"})
    scope_id = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    audience = principal.normalize_audience(subject="fictional-reader", issuer="https://issuer.example")
    governance = vault / "Knowledge Base" / "_Governance"
    for folder in ("scopes", "rules"):
        (governance / folder).mkdir(parents=True, exist_ok=True)
    (governance / "scopes" / "people.yaml").write_text(
        f"governance_version: 1\nid: {scope_id}\nname: People\n"
        'paths: ["Entities/People/**"]\n', encoding="utf-8",
    )
    (governance / "rules" / "people.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
        f'scope_ids: ["{scope_id}"]\naudience: "{audience}"\nceiling: {egress.LEVEL_EXCERPT}\n',
        encoding="utf-8",
    )
    with principal.request_scope(principal.RequestPrincipal(audience_id=audience, surface="mcp", resolved=True)):
        reply = _read_entity(vault, reader)
    assert "life_dates" not in reply
    assert "birth_date" not in reply.get("frontmatter", {})
    assert "birth_date" not in reply.get("metadata", {})
    assert "age" not in reply
    assert "life_date_warning" not in reply


@pytest.mark.parametrize("withheld", [("page-fields",), ("page-fields", "entity-types")])
def test_guidance_never_shows_a_restricted_caller_that_a_life_date_was_retired(vault: Path, withheld: tuple) -> None:
    """The refusal of a person note and the bootstrap name the date fields; a withheld registry must not shape either."""
    scope_id = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    audience = principal.normalize_audience(subject="fictional-reader", issuer="https://issuer.example")
    governance = vault / "Knowledge Base" / "_Governance"
    for folder in ("scopes", "rules"):
        (governance / folder).mkdir(parents=True, exist_ok=True)
    paths = ", ".join(f'"_Schema/{name}.yaml"' for name in withheld)
    (governance / "scopes" / "vocabulary.yaml").write_text(
        f"governance_version: 1\nid: {scope_id}\nname: Vocabulary\npaths: [{paths}]\n", encoding="utf-8",
    )
    (governance / "rules" / "vocabulary.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
        f'scope_ids: ["{scope_id}"]\naudience: "{audience}"\nceiling: {egress.LEVEL_EXCERPT}\n', encoding="utf-8",
    )
    (vault / "Knowledge Base" / "_Schema").mkdir(parents=True, exist_ok=True)
    (vault / "Knowledge Base" / "_Schema" / "entity-types.yaml").write_text(
        "schema_version: 1\nentity_types: {}\n", encoding="utf-8",
    )
    reader = principal.RequestPrincipal(audience_id=audience, surface="mcp", resolved=True)

    def guidance(who: principal.RequestPrincipal) -> tuple[str, object]:
        with principal.request_scope(who):
            with pytest.raises(Exception, match="is an entity page") as refused:
                commands.op_note(vault, content="A neighbour.", note_type="person", title="Tomas Quill")
            return str(refused.value), commands.op_bootstrap(vault, section="all")["entity_registry"]

    seen = {}
    for status in ("active", "deprecated"):
        page_fields.registry_path(vault).write_text(
            f"schema_version: 1\nentries:\n  death-date: {{status: {status}}}\n", encoding="utf-8",
        )
        seen[status] = guidance(reader), guidance(principal.owner_principal())
    assert seen["active"][0] == seen["deprecated"][0]
    assert "deaths in death_date" in seen["active"][1][0]
    assert "death_date" not in seen["deprecated"][1][0]


def test_read_reports_an_old_invalid_date_and_keeps_non_entity_keys(vault: Path) -> None:
    person = _page(vault, _PERSON, {**_FRONT, "birth_date": "spring 2011"})
    invalid = _read_entity(vault, "full")
    assert "age" not in invalid
    assert "birth_date has an invalid date." in invalid["life_date_warning"]
    person.write_text(person.read_text(encoding="utf-8").replace("spring 2011", "2011-02-30"), encoding="utf-8")
    unparsed = _read_entity(vault, "full")
    assert "age" not in unparsed
    assert "life_date_warning" not in unparsed

    note = "Knowledge Base/Loose note.md"
    _page(vault, note, {"title": "Loose note", "birth_date": "12/05/1990"})
    ordinary = _read_entity(vault, "full", note)
    assert ordinary["frontmatter"]["birth_date"] == "12/05/1990"
    assert "age" not in ordinary
    assert "life_date_warning" not in ordinary


def test_engine_frame_leaves_both_life_date_fields_to_python(vault: Path) -> None:
    fields = {"birth_date", "death_date"}
    state = read_engine_client.read_frame_state(vault)
    assert fields <= set(state["refuse_keys"])
    assert fields <= set(state["refuse_header_keys"])
