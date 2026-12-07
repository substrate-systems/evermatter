"""Kind and label saves through `schema_memory` (`promote-vocabulary-with-domain-registers`).

Each case drives the public tool over an initialised vault whose semantic-language file already
exists, because the registry once refused an added kind from that moment on.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from test_vocabulary_registries import _served

from evermatter import commands, freshness, lexstore
from evermatter import semantic_language_registry as slr
from evermatter.governance.principal import library_scope


def _vault_with_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    vault, call = _served(tmp_path, monkeypatch)
    # The registry once refused an added kind from the moment its file existed.
    assert slr.registry_path(vault).exists()
    return vault, call


def _save(call, subject: str, proposal: dict, why: str = "teach the vault a word") -> dict:
    """The owner's save: a spelling that takes headings over is previewed, then sent with its token."""
    current = call("schema_memory", {"subject": subject, "operation": "inspect"})
    arguments = {
        "subject": subject,
        "operation": "save",
        "proposal": proposal,
        "expected_hash": current["content_hash"],
        "why": why,
        "response_detail": "full",
    }

    def flat(result: dict) -> dict:
        return {**result, **result.get("diagnostics", {})}

    result = flat(call("schema_memory", arguments))
    if result.get("state") == "takeover_preview":
        result = flat(call("schema_memory", {**arguments, "review": result["review_token"]}))
    return result


def _promoted(vault: Path) -> set[tuple[str, str]]:
    from evermatter import review_state

    rows = review_state.ReviewStateStore(vault).load()["promotions"].values()
    return {
        (subject["registry"], subject["key"])
        for row in rows
        if row["kind"] == "registry"
        for subject in row["subjects"]
    }


def test_an_added_kind_commits_on_an_existing_registry_and_parses_its_heading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the leg that refused every added kind once the registry file existed, and a
    writer that commits a kind with no promotion record."""
    vault, call = _vault_with_registry(tmp_path, monkeypatch)

    saved = _save(
        call, "kinds", {"upsert": {"protocol": {"description": "A fixed procedure to follow"}}}
    )

    assert saved["valid"] is True, saved.get("findings")
    assert slr.load_registry(vault).resolve_heading("Protocol").resolved == "protocol"
    assert ("kinds", "protocol") in _promoted(vault)


def test_a_german_label_on_a_shipped_kind_names_its_heading_and_leaves_the_pack_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a label save that rewrites the shipped kind instead of adding a labels-only entry."""
    vault, call = _vault_with_registry(tmp_path, monkeypatch)

    saved = _save(
        call, "kinds", {"upsert": {"evidence": {"attributes": {"labels": {"en": "Evidence", "de": "Beleg"}}}}}
    )

    assert saved["valid"] is True, saved.get("findings")
    registry = slr.load_registry(vault)
    assert registry.resolve_heading("Beleg").resolved == "evidence"
    assert registry.kinds == {}
    assert registry.kind_label_entries == {"evidence": (("de", "Beleg"),)}


def test_a_save_cannot_rewrite_a_shipped_kind_or_drop_a_spelling_of_a_vault_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a kinds save that changes a shipped kind's meaning, or silently releases a heading
    that a vault kind captured by sending a label list without one of its labels."""
    _vault, call = _vault_with_registry(tmp_path, monkeypatch)
    _save(
        call,
        "kinds",
        {"upsert": {"protocol": {"description": "A fixed procedure", "attributes": {"labels": {"de": "Verfahren"}}}}},
    )

    shipped = _save(call, "kinds", {"upsert": {"claim": {"description": "Something else"}}})
    dropped = _save(
        call, "kinds", {"upsert": {"protocol": {"attributes": {"labels": {"fi": "Menettely"}}}}}
    )

    assert shipped["error"]["code"] == "PACK_ENTRY_FIXED"
    assert dropped["findings"][0]["code"] == "kind_spelling_dropped"


def test_a_reverted_verdict_is_deprecated_in_one_call_and_pages_keep_reading_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a label registry save that cannot write its section, a revert that refuses or
    deletes a verdict that pages store, and a deprecated verdict that a list still offers."""
    from evermatter import semantic_units

    vault, call = _vault_with_registry(tmp_path, monkeypatch)

    saved = _save(
        call,
        "verdicts",
        {"upsert": {"parked": {"description": "Set aside for now", "attributes": {"labels": {"en": "Parked"}}}}},
    )
    undone = _save(call, "verdicts", {"remove": ["parked"]})

    registry = slr.load_registry(vault)
    unit = semantic_units.parse_semantic_units(
        "## Prediction\n- verdict: Parked\n\nIt waits.\n", language_registry=registry
    ).units[0]
    assert saved["valid"] is True, saved.get("findings")
    assert undone.get("error") is None, undone
    assert undone["removal"]["parked"] == {"action": "deprecated", "replaced_by": None}
    assert unit.verdict == "parked"
    assert "parked" not in registry.label_keys(slr.semantic_labels.VERDICTS)


def test_a_reverted_dimension_keeps_its_definition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault, call = _vault_with_registry(tmp_path, monkeypatch)
    saved = _save(call, "dimensions", {"upsert": {"affiliations": {
        "description": "Claims about affiliations", "attributes": {"members": {"kinds": ["claim"]}},
    }}})
    undone = _save(call, "dimensions", {"remove": ["affiliations"]})

    assert saved["valid"] is True
    assert undone["removal"]["affiliations"] == {"action": "deprecated", "replaced_by": None}
    registry = slr.load_registry(vault)
    assert registry.findings == ()
    assert registry.resolve_label(slr.semantic_labels.DIMENSIONS, "affiliations") == "affiliations"
    assert "affiliations" not in registry.label_keys(slr.semantic_labels.DIMENSIONS)


@pytest.mark.parametrize(
    "proposal",
    [
        {"upsert": {"relations": {"description": "How things relate"}}},
        {"upsert": {"protocol": {"description": "A fixed procedure", "aliases": ["relations"]}}},
        {"upsert": {"evidence": {"attributes": {"labels": {"en": "Evidence", "de": "Relations"}}}}},
        {"upsert": {"evidence": {"attributes": {"labels": {"de": "Relations:"}}}}},
        {"upsert": {"evidence": {"attributes": {"labels": {"de": "Ｒｅｌａｔｉｏｎｓ"}}}}},
    ],
    ids=["kind-key", "alias", "language-label", "trailing-colon", "full-width"],
)
def test_a_kind_cannot_capture_the_relations_heading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proposal: dict
) -> None:
    """Catches a vault spelling that makes the note's relation section a unit, which would consume
    the section the relation parser reads."""
    vault, call = _vault_with_registry(tmp_path, monkeypatch)
    before = slr.registry_path(vault).read_bytes()

    refused = _save(call, "kinds", proposal)

    assert refused["valid"] is False
    assert [item["code"] for item in refused["findings"]] == ["reserved_heading"]
    assert "'Relations'" in refused["findings"][0]["detail"]
    assert slr.registry_path(vault).read_bytes() == before


def test_a_reserved_spelling_saved_by_an_older_reader_keeps_other_kinds_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault, call = _vault_with_registry(tmp_path, monkeypatch)
    overlay = slr.registry_path(vault)
    document = yaml.safe_load(overlay.read_text(encoding="utf-8"))
    document["kinds"] = {"protocol": {"description": "A fixed procedure", "aliases": ["relations"]}}
    overlay.write_text(yaml.safe_dump(document), encoding="utf-8")

    result = _save(call, "kinds", {"upsert": {"stage": {"description": "A step in a process"}}})

    assert result["valid"] is True, result
    registry = slr.load_registry(vault)
    assert registry.findings == ()
    assert registry.resolve_heading("Protocol").resolved == "protocol"
    assert registry.resolve_heading("Stage").resolved == "stage"

    refused = _save(call, "kinds", {"upsert": {"protocol": {"attributes": {"heading_aliases": ["relations"]}}}})
    assert refused["valid"] is False
    assert [finding["path"] for finding in refused["findings"]] == ["kinds.protocol.heading_aliases"]
    assert slr.load_registry(vault).resolve_heading("Relations").resolved is None


@pytest.mark.parametrize(
    ("attributes", "path"),
    [
        ({"scope": {"projects": "example"}}, "scope.projects"),
        ({"scope": {"projects": 42}}, "scope.projects"),
        ({"traits": ["assertion", 42]}, "traits"),
    ],
    ids=["scope-string", "scope-number", "mixed-traits"],
)
def test_a_kind_save_validates_scope_and_traits_as_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, attributes: dict, path: str,
) -> None:
    vault, call = _vault_with_registry(tmp_path, monkeypatch)
    before = slr.registry_path(vault).read_bytes()

    refused = _save(call, "kinds", {"upsert": {"protocol": {
        "description": "A fixed procedure", "attributes": attributes,
    }}})

    assert refused["valid"] is False
    assert f"kinds.protocol.{path}" in {finding["path"] for finding in refused["findings"]}
    assert slr.registry_path(vault).read_bytes() == before


def _rich_kinds(vault: Path, heading: str) -> list[str | None]:
    from evermatter import semantic_units

    page = f"## {heading}\n- id: wash-hands\n- category: rule\n\nWash for twenty seconds.\n"
    parsed = semantic_units.parse_semantic_units(
        page, path="Notes/hygiene.md", language_registry=slr.load_registry(vault)
    )
    return [unit.kind for unit in parsed.units if unit.form == "rich"]


def test_a_reverted_kind_leaves_plain_markdown_and_a_replaced_one_still_parses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a reverted kind that keeps capturing its headings after the owner undid it, and a
    kind deprecated in favour of another that stops parsing."""
    vault, call = _vault_with_registry(tmp_path, monkeypatch)
    _save(call, "kinds", {"upsert": {"protocol": {"description": "A fixed procedure"}}})
    _save(call, "kinds", {"upsert": {"routine": {"description": "A fixed routine"}}})
    _save(call, "kinds", {"upsert": {"checklist": {"description": "A tick list"}}})
    assert _rich_kinds(vault, "Protocol") == ["protocol"]

    replaced = _save(call, "kinds", {"deprecate": {"routine": "checklist"}})
    reverted = _save(call, "kinds", {"remove": ["protocol"]})

    assert replaced["valid"] is True, replaced.get("findings")
    assert reverted.get("error") is None, reverted
    assert reverted["removal"]["protocol"] == {"action": "deprecated", "replaced_by": None}
    assert _rich_kinds(vault, "Protocol") == []
    assert _rich_kinds(vault, "Routine") == ["routine"]


def _pages_under_a_heading(vault: Path, heading: str, count: int, *, indexed: bool) -> None:
    notes = vault / "Knowledge Base" / "Notes"
    notes.mkdir(parents=True, exist_ok=True)
    for number in range(count):
        (notes / f"minutes-{number}.md").write_text(
            f"---\ntype: insight\n---\n\n# Minutes {number}\n\n## {heading}\n\nWhy we met.\n",
            encoding="utf-8",
        )
    if indexed:
        entries = [(str(path), freshness.stat_signature(path)) for path in vault.rglob("*.md")]
        freshness.seed(vault, "kb", entries)
        freshness.seed(vault, "vault", entries)
        lexstore.ensure_fresh(vault)


def _kinds_save(vault: Path, proposal: dict, review: str | None = None) -> dict:
    current = commands.op_schema_memory(vault, operation="inspect", subject="kinds")
    return commands.op_schema_memory(
        vault, operation="save", subject="kinds", proposal=proposal,
        expected_hash=current["content_hash"], why="teach the vault a word", review=review,
    )


BACKGROUND_AS_ASSERTION = {
    "upsert": {"background": {"description": "Why a meeting happened", "attributes": {"traits": ["assertion"]}}}
}


@library_scope()
def test_a_claim_kind_commits_only_with_its_takeover_preview_token(vault: Path) -> None:
    """Catches a save that turns stored headings into claims with no preview, a preview that names
    more example pages than it promised, and a token that also approves a different save."""
    _pages_under_a_heading(vault, "Background", 6, indexed=True)

    before = commands.op_schema_memory(vault, operation="inspect", subject="kinds")["content_hash"]
    preview = _kinds_save(vault, BACKGROUND_AS_ASSERTION)
    unchanged = commands.op_schema_memory(vault, operation="inspect", subject="kinds")["content_hash"]
    wider = {"upsert": {"background": {**BACKGROUND_AS_ASSERTION["upsert"]["background"], "aliases": ["backdrop"]}}}
    other_save = _kinds_save(vault, wider, review=preview["review_token"])
    saved = _kinds_save(vault, BACKGROUND_AS_ASSERTION, review=preview["review_token"])

    row = preview["takeover"][0]
    assert preview["saved"] is None and unchanged == before
    assert (row["headings"], row["pages"], row["traits"]) == (6, 6, ["assertion"])
    assert len(row["example_paths"]) == 5 and all(path.endswith(".md") for path in row["example_paths"])
    assert other_save["saved"] is None and other_save["state"] == "takeover_preview"
    assert saved["valid"] is True and saved["saved"] is not None
    assert slr.load_registry(vault).resolve_heading("Background").resolved == "background"


@library_scope()
def test_a_language_label_on_a_shipped_kind_takes_the_same_preview(vault: Path) -> None:
    """Catches a label save that is exempt from the preview because it adds no kind."""
    _pages_under_a_heading(vault, "Hintergrund", 2, indexed=True)

    preview = _kinds_save(vault, {"upsert": {"evidence": {"attributes": {"labels": {"de": "Hintergrund"}}}}})

    assert preview["state"] == "takeover_preview" and preview["saved"] is None
    assert [(row["spelling"], row["kind"], row["headings"]) for row in preview["takeover"]] == [
        ("Hintergrund", "evidence", 2)
    ]


@library_scope()
def test_a_preview_is_refreshed_when_the_number_of_matching_pages_changes(vault: Path) -> None:
    _pages_under_a_heading(vault, "Background", 1, indexed=True)
    preview = _kinds_save(vault, BACKGROUND_AS_ASSERTION)

    _pages_under_a_heading(vault, "Background", 2, indexed=True)
    new_preview = _kinds_save(vault, BACKGROUND_AS_ASSERTION, review=preview["review_token"])

    assert new_preview["state"] == "takeover_preview"
    assert new_preview["takeover"][0]["pages"] == 2
    assert new_preview["review_token"] != preview["review_token"]
    assert slr.load_registry(vault).resolve_heading("Background").resolved is None


@library_scope()
def test_a_scoped_takeover_does_not_show_unchanged_pages_as_examples(vault: Path) -> None:
    _pages_under_a_heading(vault, "Background", 2, indexed=True)
    count = lexstore.get_store(vault).heading_unit_counts({"background"})
    assert count["background"].pages == 2
    proposal = {"upsert": {"background": {
        "description": "Why a meeting happened", "attributes": {"scope": {"projects": ["research"]}},
    }}}

    row = _kinds_save(vault, proposal)["takeover"][0]

    assert (row["headings"], row["pages"], row["example_paths"]) == ("unknown", "unknown", [])
    assert "scope" in row["unknown_because"]


@library_scope()
def test_a_plain_alias_is_not_previewed_as_taking_over_headings(vault: Path) -> None:
    """Catches a preview that tells the owner a plain alias takes over stored headings it never captures."""
    _pages_under_a_heading(vault, "Backdrop", 3, indexed=True)
    with_alias = {"upsert": {"background": {**BACKGROUND_AS_ASSERTION["upsert"]["background"], "aliases": ["backdrop"]}}}

    preview = _kinds_save(vault, with_alias)
    saved = _kinds_save(vault, with_alias, review=preview["review_token"])

    assert [(row["spelling"], row["headings"]) for row in preview["takeover"]] == [("background", 0)]
    assert "no stored heading uses this spelling" in preview["outcome"]
    assert "takes over existing" not in preview["outcome"]
    assert saved["saved"] is not None
    assert slr.load_registry(vault).resolve_heading("Backdrop").resolved is None


@library_scope()
def test_the_categories_route_cannot_add_a_spelling_without_the_preview(vault: Path) -> None:
    """Catches the older categories-and-kinds save committing what the kinds save previews."""
    _pages_under_a_heading(vault, "Hintergrund", 1, indexed=True)
    proposal = {"schema_version": 1, "categories": {}, "kinds": {
        "evidence": {"labels": {"de": "Hintergrund"}}, "protocol": {"description": "A fixed procedure"},
    }}
    created = slr.save_registry(vault, {"schema_version": 1, "categories": {}, "kinds": {}})

    first = commands.op_schema_memory(
        vault, operation="infer", subject="categories", save=True, proposal=proposal,
        expected_hash=created["content_hash"],
    )
    second = commands.op_schema_memory(
        vault, operation="infer", subject="categories", save=True, proposal=proposal,
        expected_hash=created["content_hash"], review=first["review_token"],
    )

    assert first["state"] == "takeover_preview" and first["saved"] is None
    assert second["saved"]["content_hash"] != created["content_hash"]
    assert ("kinds", "protocol") in _promoted(vault)


def test_restoring_a_wider_heading_scope_through_another_registry_requires_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault, call = _vault_with_registry(tmp_path, monkeypatch)
    _pages_under_a_heading(vault, "Protocol", 1, indexed=False)
    _save(call, "kinds", {"upsert": {"protocol": {
        "description": "A fixed procedure", "attributes": {"traits": ["assertion"]},
    }}})
    narrower = _save(call, "kinds", {"upsert": {"protocol": {"attributes": {
        "scope": {"page_types": ["insight"]},
    }}}})
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "fts5")
    _pages_under_a_heading(vault, "Protocol", 1, indexed=True)
    count = lexstore.get_store(vault).heading_unit_counts({"protocol"})
    assert count["protocol"].pages == 1

    current = call("schema_memory", {"operation": "inspect", "subject": "verdicts"})
    restore = {
        "operation": "restore", "subject": "verdicts", "version": narrower["saved"]["history"]["version"],
        "expected_hash": current["content_hash"], "why": "restore the reviewed registry",
        "response_detail": "full",
    }
    preview = call("schema_memory", restore)
    preview |= preview.get("diagnostics", {})
    assert preview["state"] == "takeover_preview"
    assert preview["saved"] is None
    assert preview["takeover"][0]["pages"] == "unknown"
    assert preview["takeover"][0]["example_paths"] == []
    assert slr.load_registry(vault).resolve_heading("Protocol", page_type="decision").resolved is None

    restored = call("schema_memory", {**restore, "review": preview["review_token"]})
    restored |= restored.get("diagnostics", {})
    assert restored["valid"] is True
    assert slr.load_registry(vault).resolve_heading("Protocol", page_type="decision").resolved == "protocol"


@library_scope()
def test_a_stale_lexical_store_reports_the_count_as_unknown_never_zero(vault: Path) -> None:
    """Catches a preview that reads an unreadable count as zero pages and so looks safe to approve."""
    _pages_under_a_heading(vault, "Background", 3, indexed=False)

    preview = _kinds_save(vault, BACKGROUND_AS_ASSERTION)
    row = preview["takeover"][0]

    assert (row["headings"], row["pages"], row["example_paths"]) == ("unknown", "unknown", [])
    assert row["unknown_because"] == "the lexical store is not current"
    assert "may take over existing" in preview["outcome"]
