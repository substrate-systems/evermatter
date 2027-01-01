"""Tests for claim extraction, the overlap advisory it once labelled, and the end of the claim index.

- extraction: claim-bearing sections -> a claim string (deterministic, no model).
- write path: `detect_contradictions` reports an overlap and carries no polarity.
- retired index: `.claims.sqlite` from an earlier version never outlives a page's removal.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from evermatter import (
    claims,
    corpus_aware,
    entity_types,
    index_sync,
    note_types,
    semantic_language_registry,
    server_runtime,
)
from evermatter import (
    find as find_module,
)
from evermatter import (
    reconcile as reconcile_module,
)

# ---------------- extraction (deterministic, torch-free) ----------------


def test_extract_insight_uses_claim_section() -> None:
    body = "# Retrieval needs owned files\n\n## Claim\n\nTools should retrieve from owned files.\n\n## Why\n\nBecause silos.\n"
    out = claims.extract_claim_text("Retrieval needs owned files", body, page_type="insight")
    assert out is not None
    assert out.startswith("Retrieval needs owned files\n\n")
    assert "Tools should retrieve from owned files." in out
    # The claim body is the Claim section, NOT the Why section.
    assert "Because silos." not in out


def test_extract_claim_uses_first_rich_claim_not_compact_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = """\
- [claim] Compact observation must not win

## Claim

First rich claim wins.

## Claim

Second rich claim loses.
"""
    parse_calls = 0
    original_parse = claims.semantic_units.parse_semantic_units

    def counted_parse(*args, **kwargs):
        nonlocal parse_calls
        parse_calls += 1
        return original_parse(*args, **kwargs)

    monkeypatch.setattr(claims.semantic_units, "parse_semantic_units", counted_parse)

    result = claims.extract_claim_text("Title", body, page_type="insight")

    assert result == "Title\n\nFirst rich claim wins."
    assert parse_calls == 1


def test_extract_experiment_uses_conclusion_section() -> None:
    body = "# Batch review\n\n## Hypothesis\n\nBatching helps.\n\n## Conclusion\n\nBatching cut context switches.\n"
    out = claims.extract_claim_text("Batch review", body, page_type="experiment")
    assert "Batching cut context switches." in out
    assert "Batching helps." not in out  # hypothesis is not the conclusion


def test_extract_decision_uses_decision_section() -> None:
    body = "# Adopt bge\n\n## Context\n\nNeeded a model.\n\n## Decision\n\nUse bge-base for retrieval.\n"
    out = claims.extract_claim_text(
        "Adopt bge", body, page_type="entity", entity_type="decision"
    )
    assert "Use bge-base for retrieval." in out
    assert "Needed a model." not in out


def test_extract_child_of_decision_keeps_its_conclusion_under_decision(vault: Path) -> None:
    """A promoted child of `decision` inherits its claim sections, so the conclusion stays under `## Decision`."""
    entity_types.save_registry(
        vault,
        {
            "schema_version": 1,
            "entity_types": {
                "design-decision": {
                    "folder": "DesignDecisions",
                    "label": "Design decision",
                    "aliases": [],
                    "capture_guidance": "A design decision.",
                    "parent": "decision",
                }
            },
        },
        expected_hash=None,
        observed_ids=(),
    )
    # `## Conclusion` outranks `## Decision` in the type-agnostic scan, so only the inherited sections pick Decision.
    body = "# Adopt bge\n\n## Conclusion\n\nA side remark.\n\n## Decision\n\nUse bge-base for retrieval.\n"
    out = claims.extract_claim_text(
        "Adopt bge",
        body,
        page_type="entity",
        entity_type="design-decision",
        basis=note_types.Basis(vault),
    )
    assert "Use bge-base for retrieval." in out
    assert "A side remark." not in out


def test_extract_type_agnostic_scan_finds_claim_when_type_unknown() -> None:
    # A write-time draft: only title+body in hand (page_type=None) → union scan.
    body = "# X\n\n## Claim\n\nThe asserted thing.\n"
    out = claims.extract_claim_text("X", body, page_type=None)
    assert "The asserted thing." in out


def test_extract_falls_back_to_lead_paragraph_without_sections() -> None:
    # No known claim section → H1 + first paragraph. No format is imposed.
    body = "# Some title\n\nA free-form first paragraph with no sections.\n\nSecond para.\n"
    out = claims.extract_claim_text("Some title", body, page_type="insight")
    assert out == "Some title\n\nA free-form first paragraph with no sections."


def test_extract_title_only_when_body_empty() -> None:
    assert claims.extract_claim_text("Just a title", "", page_type="insight") == "Just a title"


def test_extract_returns_none_when_nothing() -> None:
    assert claims.extract_claim_text("", "", page_type="insight") is None


def test_extract_caps_claim_words() -> None:
    long_claim = " ".join(f"w{i}" for i in range(400))
    body = f"# T\n\n## Claim\n\n{long_claim}\n"
    out = claims.extract_claim_text("T", body, page_type="insight")
    # title line + capped claim body.
    assert len(out.split("\n\n", 1)[1].split()) == claims.CLAIM_MAX_WORDS


def test_split_sections_separates_h1_and_h2() -> None:
    h1, sections = claims._split_sections("# Title\n\n## Claim\n\nBody a\n\n## Why\n\nBody b\n")
    assert h1 == "Title"
    assert sections["claim"] == "Body a"
    assert sections["why"] == "Body b"


def test_a_claim_never_falls_back_to_an_origin_carrier(vault: Path) -> None:
    """With no claim section the lead paragraph is the claim, and a carrier is not prose."""
    page_path = vault / "Knowledge Base" / "Notes" / "Insights" / "carrier-lead.md"
    page_path.write_text(
        "---\ntype: insight\nstatus: active\n---\n\n# Carrier lead\n\n"
        '<!-- exomem-origin:v1 {"reason":"PRIVATEREASON"} -->\n\n'
        "Plain lead paragraph.\n",
        encoding="utf-8",
    )
    page = find_module._CACHE.get(page_path, vault)

    claim = claims.extract_claim_for_page(page, vault)

    assert "Plain lead paragraph." in claim
    assert "PRIVATEREASON" not in claim


def test_a_vault_kind_with_the_page_claim_trait_names_the_claim(vault: Path) -> None:
    """A page's claim is read with the vault's own kinds, not only with the shipped ones."""
    semantic_language_registry.save_registry(vault, {
        "schema_version": 1,
        "categories": {},
        "kinds": {"thesis": {"description": "A page's one claim", "traits": ["page_claim"]}},
    })
    page_path = vault / "Knowledge Base" / "Notes" / "Insights" / "caches.md"
    page_path.write_text(
        "---\ntype: insight\nstatus: active\n---\n\n# Caches\n\nA lead paragraph.\n\n"
        "## Thesis\n\nWarm caches cut tail latency.\n",
        encoding="utf-8",
    )

    claim = claims.extract_claim_for_page(find_module._CACHE.get(page_path, vault), vault)

    assert claim == "Caches\n\nWarm caches cut tail latency."


# ---------------- write path: an overlap, never a polarity ----------------


def test_detect_contradictions_reports_an_overlap_without_a_polarity(vault: Path, monkeypatch) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    cand_rel = "Knowledge Base/Notes/Insights/caching.md"
    (vault / cand_rel).write_text(
        "---\ntype: insight\nstatus: active\ncreated: 2026-01-01\nupdated: 2026-01-01\n---\n\n"
        "# Caching improves latency\n\n## Claim\n\nCaching improves latency.\n",
        encoding="utf-8",
    )
    find_module.clear_cache()
    # precomputed keeps it torch-free (no _best_cosine_per_file / model).
    out = corpus_aware.detect_contradictions(
        vault,
        title="Caching latency note",
        body="# Caching latency note\n\n## Claim\n\nCaching degrades latency.\n",
        precomputed={cand_rel: 0.85},
        top_n=10,
    )
    assert [found.as_dict() for found in out] == [
        {"path": cand_rel, "title": "Caching improves latency", "cosine": 0.85}
    ]
    warning = corpus_aware.overlap_warning(out[0])
    assert "claim-level check" not in warning
    assert "CONTRADICTS" not in warning
    assert corpus_aware.detected_overlap_advisory_groups(out) == [("overlap", out)]


def test_write_path_carries_no_polarity_mechanism_at_all() -> None:
    """Removal, not capping: the functions, the clause table, and the fields are
    gone, so no configuration can bring write-time polarity back."""
    import dataclasses

    assert not hasattr(corpus_aware, "_refine_contradictions")
    assert not hasattr(corpus_aware, "_POLARITY_CLAUSE")
    assert corpus_aware._WRITE_ADVISORY_KINDS == frozenset({"near-duplicate", "overlap"})
    assert {f.name for f in dataclasses.fields(corpus_aware.DupCandidate)} == {
        "path", "title", "cosine",
    }


def test_overlap_warning_byte_identical_without_polarity() -> None:
    c = corpus_aware.DupCandidate(path="Notes/Insights/x", title="X", cosine=0.86)
    w = corpus_aware.overlap_warning(c)
    assert w == (
        "overlaps active note [[Notes/Insights/x]] (cosine 0.86) "
        "— review: does this restate, refine, or contradict it? supersede the "
        "stale one if they conflict"
    )


# ---------------- the retired claim index ----------------

_JOURNALS = ("-wal", "-shm", "-journal")


def _leave_claim_index(vault: Path, rel: str) -> list[Path]:
    """The files that an earlier version's opt-in left, holding `rel`'s text."""
    database = claims.sidecar_path(vault)
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE claims(file_path TEXT PRIMARY KEY, claim_text TEXT)")
    connection.execute("INSERT INTO claims VALUES (?, 'PRIVATE CLAIM')", (rel,))
    connection.commit()
    connection.close()
    files = [database.with_name(database.name + suffix) for suffix in _JOURNALS]
    for journal in files:
        journal.write_bytes(b"PRIVATE CLAIM")
    return [database, *files]


def _page(vault: Path, name: str = "left-behind.md") -> tuple[Path, str]:
    page = vault / "Knowledge Base" / "Notes" / "Insights" / name
    page.write_text("---\ntype: insight\nstatus: active\n---\n\n# Left behind\n", encoding="utf-8")
    return page, page.relative_to(vault).as_posix()


def test_deleting_a_page_removes_the_retired_index_and_its_journals(vault: Path) -> None:
    page, rel = _page(vault)
    files = _leave_claim_index(vault, rel)
    page.unlink()

    report = index_sync.delete_after_remove(vault, [rel])

    assert [path for path in files if path.exists()] == []
    assert next(item for item in report.components if item.component == "claims").outcome == "completed"


def test_withholding_a_page_removes_the_retired_index(vault: Path) -> None:
    _page_path, rel = _page(vault)
    files = _leave_claim_index(vault, rel)

    index_sync.purge_semantic_only(vault, [rel])

    assert [path for path in files if path.exists()] == []


def test_reconcile_removes_the_retired_index_and_a_dry_run_keeps_it(vault: Path) -> None:
    """The page went while an earlier version or nothing was watching, so only reconcile sees it."""
    files = _leave_claim_index(vault, "Knowledge Base/Notes/Insights/long-gone.md")

    reconcile_module.reconcile(vault, dry_run=True)
    assert all(path.exists() for path in files)

    reconcile_module.reconcile(vault)
    assert [path for path in files if path.exists()] == []


def test_service_start_removes_the_retired_index(vault: Path) -> None:
    files = _leave_claim_index(vault, "Knowledge Base/Notes/Insights/long-gone.md")

    server_runtime._discard_retired_claim_index(vault)

    assert [path for path in files if path.exists()] == []


def test_a_vault_without_the_retired_index_is_untouched(tmp_path: Path) -> None:
    assert claims.discard_retired_index(tmp_path) is True
    assert not claims.sidecar_path(tmp_path).parent.exists()


def test_an_index_file_that_cannot_be_removed_is_reported_and_the_rest_still_goes(vault: Path) -> None:
    page, rel = _page(vault)
    database, wal, *others = _leave_claim_index(vault, rel)
    wal.unlink()
    wal.mkdir()  # `unlink` refuses a directory on every platform.
    page.unlink()

    report = index_sync.delete_after_remove(vault, [rel])

    outcome = next(item for item in report.components if item.component == "claims")
    assert (outcome.outcome, outcome.code) == ("degraded", "reported_incomplete")
    assert [path for path in (database, *others) if path.exists()] == []
    wal.rmdir()
    assert claims.discard_retired_index(vault) is True
