"""Registry, write and read checks for entity life dates."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from evermatter import entity_types, life_dates, page_fields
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
