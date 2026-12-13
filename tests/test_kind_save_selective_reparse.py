"""A kind or label save re-parses only the pages whose headings it reaches.

Task 3.5 of `promote-vocabulary-with-domain-registers`. The enriched corpus keeps each page's
earlier parse unless one of its stored rich headings spells a changed form, and the working-set
index keeps its rows. Each case compares the selective outcome with what a full re-parse gives. The
store-mode case, which starts no registry pass, sits with the pass's own tests in
`test_vault_store_rederive.py`.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from evermatter import (
    commands,
    find,
    freshness,
    lexstore,
    semantic_contract,
    semantic_units,
    working_set_index,
)
from evermatter import semantic_language_registry as slr
from evermatter import vault as vault_module
from evermatter.governance.principal import library_scope

PROTOCOL = {"upsert": {"protocol": {"description": "A fixed procedure to follow"}}}


def _page(vault: Path, name: str, heading: str) -> str:
    notes = vault / "Knowledge Base" / "Notes"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / f"{name}.md").write_text(
        f"---\ntype: insight\n---\n\n# {name}\n\n## {heading}\n\nThe lantern is lit at dusk.\n",
        encoding="utf-8",
    )
    return f"Knowledge Base/Notes/{name}.md"


def _seed(vault: Path) -> None:
    """Tell freshness about every page each scope's walk finds, as the watcher does before the
    indexer catches up."""
    walks = {"vault": vault_module.walk_vault_md(vault), "kb": find._walk_md(vault / "Knowledge Base")}
    for scope, paths in walks.items():
        freshness.seed(vault, scope, [(str(path), freshness.stat_signature(path)) for path in paths])


def _index(vault: Path) -> None:
    """Bring the lexical catalogue level with the files, as the service's indexer does."""
    _seed(vault)
    lexstore.ensure_fresh(vault)


def _kinds_save(vault: Path, proposal: dict) -> None:
    """The owner's save: preview what the spelling takes over, then commit with the token."""
    current = commands.op_schema_memory(vault, operation="inspect", subject="kinds")
    arguments = {
        "operation": "save", "subject": "kinds", "proposal": proposal,
        "expected_hash": current["content_hash"], "why": "teach the vault a word",
    }
    result = commands.op_schema_memory(vault, **arguments)
    if result.get("state") == "takeover_preview":
        result = commands.op_schema_memory(vault, **arguments, review=result["review_token"])
    assert result.get("saved") is not None, result


def _record_parses(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str | None, str | None]]:
    """Each page parse as (path, content hash of the language registry it parsed with)."""
    seen: list[tuple[str | None, str | None]] = []
    original = semantic_units.parse_semantic_units

    def recording(*args, **kwargs):
        language = kwargs.get("language_registry")
        language = getattr(language, "registry", language)
        seen.append((kwargs.get("path"), getattr(language, "content_hash", None)))
        return original(*args, **kwargs)

    monkeypatch.setattr(semantic_units, "parse_semantic_units", recording)
    return seen


def _parsed_with_the_vault_kinds(seen: list, paths: set[str]) -> set[str]:
    """The pages among `paths` parsed with the vault's registry, not the shipped one alone."""
    shipped = slr.core_registry().content_hash
    return {path for path, digest in seen if path in paths and digest != shipped}


def _kinds(context: semantic_contract.SemanticCorpusContext, path: str) -> list[str]:
    return [unit.kind for unit in context.pages[path].document.units if unit.form == "rich"]


@library_scope()
def test_a_kind_save_reparses_only_the_pages_holding_its_heading_and_the_rest_end_as_a_full_reparse(
    vault: Path, monkeypatch: pytest.MonkeyPatch, corpus_cache_on: None
) -> None:
    """Catches a build that misses a page that now holds a unit, a kept page whose stamps, units
    or diagnostics differ from a full re-parse, and a build that still re-parses every page."""
    holding = {_page(vault, f"protocol-{number}", "Protocol") for number in range(2)}
    others = {_page(vault, f"evidence-{number}", "Evidence") for number in range(2)}
    _index(vault)
    semantic_contract.build_corpus_context(vault)
    _kinds_save(vault, PROTOCOL)

    seen = _record_parses(monkeypatch)
    selective = semantic_contract.build_corpus_context(vault)
    reparsed = _parsed_with_the_vault_kinds(seen, holding | others)
    semantic_contract.reset_corpus_context_cache()
    full = semantic_contract.build_corpus_context(vault)

    assert reparsed == holding
    assert all(_kinds(selective, path) == ["protocol"] for path in holding)
    for path in sorted(holding | others):
        assert selective.pages[path] == full.pages[path], path


@library_scope()
def test_a_reverted_kind_leaves_its_former_pages_as_plain_markdown(
    vault: Path, monkeypatch: pytest.MonkeyPatch, corpus_cache_on: None
) -> None:
    """Catches a revert that keeps the reverted kind's units on the pages it captured, because
    the selective build looked only at the spellings the new registry still holds."""
    holding = {_page(vault, f"protocol-{number}", "Protocol") for number in range(2)}
    others = {_page(vault, "evidence-0", "Evidence")}
    _index(vault)
    _kinds_save(vault, PROTOCOL)
    captured = semantic_contract.build_corpus_context(vault)
    _kinds_save(vault, {"remove": ["protocol"]})

    seen = _record_parses(monkeypatch)
    reverted = semantic_contract.build_corpus_context(vault)
    reparsed = _parsed_with_the_vault_kinds(seen, holding | others)
    semantic_contract.reset_corpus_context_cache()
    full = semantic_contract.build_corpus_context(vault)

    assert all(_kinds(captured, path) == ["protocol"] for path in holding)
    assert reparsed == holding
    assert all(_kinds(reverted, path) == [] for path in holding)
    for path in sorted(holding | others):
        assert reverted.pages[path] == full.pages[path], path


@library_scope()
def test_a_claim_kind_save_reparses_a_page_whose_error_lists_the_claim_kinds(
    vault: Path, monkeypatch: pytest.MonkeyPatch, corpus_cache_on: None
) -> None:
    """Catches a kept page whose error still names the old set of assertion kinds after the owner
    adds one, because none of its headings spells the new kind."""
    misplaced = "Knowledge Base/Notes/nightly.md"
    (vault / misplaced).parent.mkdir(parents=True, exist_ok=True)
    (vault / misplaced).write_text(
        "---\ntype: insight\n---\n\n# Nightly\n\n## Procedure\n- inference_mode: induction\n\n"
        "Run the nightly build.\n",
        encoding="utf-8",
    )
    other = _page(vault, "evidence-0", "Evidence")
    _index(vault)
    semantic_contract.build_corpus_context(vault)
    _kinds_save(vault, {"upsert": {"protocol": {
        "description": "A fixed procedure", "attributes": {"traits": ["assertion"]},
    }}})

    seen = _record_parses(monkeypatch)
    selective = semantic_contract.build_corpus_context(vault)
    reparsed = _parsed_with_the_vault_kinds(seen, {misplaced, other})
    semantic_contract.reset_corpus_context_cache()
    full = semantic_contract.build_corpus_context(vault)

    (error,) = selective.pages[misplaced].document.errors
    assert reparsed == {misplaced}
    assert "protocol" in error.message
    assert selective.pages[misplaced] == full.pages[misplaced]
    assert selective.pages[other] == full.pages[other]


@library_scope()
def test_heading_forms_keep_the_reparse_selective_without_the_lexical_catalogue(
    vault: Path, monkeypatch: pytest.MonkeyPatch, corpus_cache_on: None
) -> None:
    """Catches a reparse that falls back to walking the vault when the lexical catalogue is off."""
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "python")  # the switch that retires the catalogue
    holding = _page(vault, "protocol-0", "Protocol")
    other = _page(vault, "evidence-0", "Evidence")
    _seed(vault)
    semantic_contract.build_corpus_context(vault)
    _kinds_save(vault, PROTOCOL)

    seen = _record_parses(monkeypatch)
    rebuilt = semantic_contract.build_corpus_context(vault)

    assert _parsed_with_the_vault_kinds(seen, {holding, other}) == {holding}
    assert _kinds(rebuilt, holding) == ["protocol"]


@library_scope()
def test_a_kind_save_keeps_the_working_set_rows_and_a_category_save_clears_them(vault: Path) -> None:
    """Catches a kind save that clears the activation index, whose rows read categories only, and
    a category save that keeps rows derived with the old categories."""
    _page(vault, "harbour-log", "Evidence")
    built = working_set_index.WorkingSetIndex(vault)
    built.rebuild()
    built.close()

    def anchors() -> int:
        reopened = working_set_index.WorkingSetIndex(vault)
        assert reopened.readable()  # opening compares the registry with the one the rows used
        reopened.close()
        with closing(sqlite3.connect(reopened.path)) as conn:
            return conn.execute("SELECT COUNT(*) FROM anchors").fetchone()[0]

    before = anchors()
    _kinds_save(vault, PROTOCOL)
    after_kind = anchors()
    document = slr.registry_proposal(slr.load_registry(vault))
    document["categories"] = {"lantern_sighting": {"description": "A lantern seen from the pier"}}
    current = commands.op_schema_memory(vault, operation="inspect", subject="kinds")["content_hash"]
    slr.save_registry(vault, document, expected_hash=current)
    after_category = anchors()

    assert before > 0
    assert after_kind == before
    assert after_category == 0
