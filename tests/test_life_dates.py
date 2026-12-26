"""Registry, write and read checks for entity life dates."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from evermatter import entity_types, page_fields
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
