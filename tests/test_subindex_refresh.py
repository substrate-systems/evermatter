"""Tests for sub-folder index auto-refresh in indexes.py.

The fixture vault doesn't ship with Notes/index.md or Entities/index.md
(a populated vault does). These tests synthesize the files into the
fixture, exercise the write tools, and confirm the indexes stay in sync.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from evermatter import indexes
from evermatter import link as link_module
from evermatter import note as note_module

TODAY = dt.date(2026, 5, 27)


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _seed_notes_index(vault: Path) -> Path:
    """Inject a Notes/index.md shaped like the real vault."""
    p = vault / "Knowledge Base" / "Notes" / "index.md"
    p.write_text(
        "# Notes — Index\n\n"
        "## By type\n\n"
        "### Research — project-or-domain-scoped synthesis (2)\n\n"
        "- [[Knowledge Base/Notes/Research/Project Alpha/|Project Alpha]] (1) — engine stuff\n"
        "- [[Knowledge Base/Notes/Research/Health/|Health]] (1) — health research\n\n"
        "### Insights — distilled cross-cutting lessons (1)\n\n"
        "### Failures — documented failure modes (1)\n\n"
        "### Patterns — reusable patterns (1)\n\n"
        "### Productions — creative artifacts (1)\n",
        encoding="utf-8",
    )
    return p


def _seed_entities_index(vault: Path) -> Path:
    p = vault / "Knowledge Base" / "Entities" / "index.md"
    p.write_text(
        "# Entities — Index\n\n"
        "## By type\n\n"
        "- [[Knowledge Base/Entities/People/|People]] (1)\n"
        "- [[Knowledge Base/Entities/Concepts/|Concepts]] (1)\n"
        "- [[Knowledge Base/Entities/Libraries/|Libraries]] (0)\n"
        "- [[Knowledge Base/Entities/Decisions/|Decisions]] — lightweight ADRs (0)\n",
        encoding="utf-8",
    )
    return p


def test_note_updates_top_index_notes_count(vault: Path) -> None:
    """Writing a new insight bumps `- Notes (insight): N` in the top index."""
    top = vault / "Knowledge Base" / "index.md"
    before = top.read_text(encoding="utf-8")
    assert "- Notes (insight): 4" in before

    note_module.note(
        vault,
        content="# t\n\n## Claim\n\nBody.\n",
        note_type="insight",
        title="New insight for count",
        status="draft",
        today=TODAY,
    )
    after = top.read_text(encoding="utf-8")
    assert "- Notes (insight): 5" in after, after


def test_link_updates_top_index_entities_count(vault: Path) -> None:
    """Writing a new person bumps `- Entities (person): N` in the top index."""
    top = vault / "Knowledge Base" / "index.md"
    before = top.read_text(encoding="utf-8")
    assert "- Entities (person): 2" in before

    link_module.link(
        vault,
        entity_type="person",
        name="Test Person For Count",
        summary="x",
        today=TODAY,
    )
    after = top.read_text(encoding="utf-8")
    assert "- Entities (person): 3" in after, after


def test_note_updates_notes_subindex_h3_count(vault: Path) -> None:
    """Writing an insight bumps `### Insights — ... (N)` in Notes/index.md."""
    notes_idx = _seed_notes_index(vault)

    note_module.note(
        vault,
        content="# t\n\n## Claim\n\nBody.\n",
        note_type="insight",
        title="Insight that bumps subindex",
        status="draft",
        today=TODAY,
    )
    text = notes_idx.read_text(encoding="utf-8")
    assert "### Insights — distilled cross-cutting lessons (5)" in text, text


def test_note_updates_notes_subindex_subfolder_count(vault: Path) -> None:
    """Writing a research-note bumps the per-project bullet count."""
    notes_idx = _seed_notes_index(vault)

    note_module.note(
        vault,
        content="# t\n\n## Question\n\nBody.\n",
        note_type="research-note",
        title="New project-alpha finding",
        project="project-alpha",
        status="draft",
        today=TODAY,
    )
    text = notes_idx.read_text(encoding="utf-8")
    assert "- Project Alpha (2) — engine stuff" in text, text
    # The Research H3 header recounts all research notes from disk (4 fixtures +
    # this new one = 5).
    assert "### Research — project-or-domain-scoped synthesis (5)" in text, text


def test_link_updates_entities_subindex_bullet(vault: Path) -> None:
    """Writing a concept bumps `- Concepts (N)` in Entities/index.md."""
    entities_idx = _seed_entities_index(vault)

    link_module.link(
        vault,
        entity_type="concept",
        name="Test Concept For Subindex",
        summary="x",
        today=TODAY,
    )
    text = entities_idx.read_text(encoding="utf-8")
    assert "- Concepts (4)" in text, text


def test_subindex_refresh_supports_nested_obsidian_root(vault: Path) -> None:
    (vault / "Knowledge Base" / ".obsidian").mkdir()
    notes_idx = _seed_notes_index(vault)
    entities_idx = _seed_entities_index(vault)

    note_module.note(
        vault,
        content="# t\n\n## Question\n\nBody.\n",
        note_type="research-note",
        title="Nested root subindex note",
        project="project-alpha",
        status="draft",
        today=TODAY,
    )
    link_module.link(
        vault,
        entity_type="concept",
        name="Nested Root Subindex Concept",
        summary="x",
        today=TODAY,
    )

    notes_text = notes_idx.read_text(encoding="utf-8")
    entities_text = entities_idx.read_text(encoding="utf-8")
    assert "- Project Alpha (2)" in notes_text
    assert "- Concepts (4)" in entities_text
    assert "[[Knowledge Base/" not in notes_text + entities_text


def test_subindex_preserves_hand_curated_descriptions(vault: Path) -> None:
    """The auto-refresh must not touch the `— description` tail on bullets."""
    notes_idx = _seed_notes_index(vault)

    note_module.note(
        vault,
        content="# t\n\n## Question\n\nBody.\n",
        note_type="research-note",
        title="Yet another project-alpha note",
        project="project-alpha",
        status="draft",
        today=TODAY,
    )
    text = notes_idx.read_text(encoding="utf-8")
    # Description tail "— engine stuff" must still be there.
    assert "Project Alpha (2) — engine stuff" in text, text


def test_subindex_skip_when_missing(vault: Path) -> None:
    """Writers do not error when Notes/index.md or Entities/index.md are absent.

    The fixture intentionally lacks these — they're optional sub-indexes
    that only some vaults maintain."""
    # No seeding here — both sub-indexes absent. Operation must succeed.
    result = note_module.note(
        vault,
        content="# t\n\n## Claim\n\nBody.\n",
        note_type="insight",
        title="Works without subindex",
        status="draft",
        today=TODAY,
    )
    assert (vault / result.path).exists()


def test_count_entities_helper(vault: Path) -> None:
    """`_count_entities` should mirror `_count_sources`'s shape."""
    counts = indexes._count_entities(vault / "Knowledge Base" / "Entities")
    # Fixture has 2 people + 3 concepts; libraries/decisions folders may not exist.
    assert counts.get("person", 0) == 2
    assert counts.get("concept", 0) == 3


def test_entities_index_adds_missing_registered_kind_without_rewriting_prose(
    vault: Path,
) -> None:
    entities_idx = _seed_entities_index(vault)
    original = entities_idx.read_text(encoding="utf-8")
    custom = original.replace(
        "# Entities — Index",
        "# Entities — Index\n\nCustom operator prose that must survive refresh.",
    )
    entities_idx.write_text(custom, encoding="utf-8")

    link_module.link(
        vault,
        entity_type="organization",
        name="Northwind Research",
        summary="A durable organization.",
        today=TODAY,
    )

    refreshed = entities_idx.read_text(encoding="utf-8")
    assert "Custom operator prose that must survive refresh." in refreshed
    assert "- Organizations (1)" in refreshed
    assert refreshed.count("- Organizations (1)") == 1
    # The count moves to its own position; a count inside a hand-written
    # description tail stays untouched (pre-refresh rows read this way too).
    assert "- Decisions (0) — lightweight ADRs (0)" in refreshed


def _seed_plain_entities_index(vault: Path) -> Path:
    """An Entities index already carrying plain rows, as a hand-edited file.

    `## By type:` and a trailing-space row exercise the refreshers' tolerance;
    the file is written CRLF to cover Windows-sourced vault pages."""
    p = vault / "Knowledge Base" / "Entities" / "index.md"
    p.write_bytes(
        b"# Entities \xe2\x80\x94 Index\r\n\r\n"
        b"## By type:\r\n\r\n"
        b"- People (0)\r\n"
        b"- Organizations (0)\r\n"
        b"- Concepts (0)  \r\n"
        b"- Libraries (0)\r\n"
        b"- Decisions (0)\r\n"
    )
    return p


def test_link_refreshes_already_plain_entities_rows(vault: Path) -> None:
    """Plain rows under `## By type:` update in place, never duplicate, once."""
    entities_idx = _seed_plain_entities_index(vault)

    link_module.link(
        vault,
        entity_type="concept",
        name="Plain Row Concept",
        summary="x",
        today=TODAY,
    )

    raw = entities_idx.read_bytes().decode("utf-8")
    text = raw.replace("\r\n", "\n")
    assert "- Concepts (4)" in text, text
    assert text.count("- Concepts") == 1, text
    assert "- People (2)" in text, text
    assert text.count("- People") == 1, text
    assert "- Decisions (0)" in text, text
    # CRLF endings survive the rewrite.
    assert b"- Concepts (4)\r\n" in entities_idx.read_bytes()

    writes, _ = indexes.compute_subindex_writes(vault, include_unchanged=True)
    refreshed = {write.path: write.content for write in writes}
    assert refreshed[entities_idx] == raw


def _entities_index_with(rows: dict[str, str]) -> str:
    canonical = {
        "People": "- People (0)",
        "Organizations": "- Organizations (0)",
        "Concepts": "- Concepts (0)",
        "Libraries": "- Libraries (0)",
        "Decisions": "- Decisions (0)",
    }
    canonical.update(rows)
    return "# Entities — Index\n\n## By type\n\n" + "\n".join(canonical.values()) + "\n"


def _refresh_entities_rows(text: str) -> str:
    return indexes._refresh_entities_subindex_text(
        text,
        counts_by_type={
            "person": 2,
            "organization": 5,
            "concept": 3,
            "library": 1,
            "decision": 7,
        },
    )


def test_entities_refresh_rewrites_handwritten_rows_without_counts() -> None:
    text = _entities_index_with({
        "People": "- People — people who matter",
        "Libraries": "- Libraries",
    })

    once = _refresh_entities_rows(text)

    assert "- People (2) — people who matter\n" in once, once
    assert "- Libraries (1)\n" in once, once
    assert once.count("- People") == 1, once
    assert once.count("- Libraries") == 1, once
    assert _refresh_entities_rows(once) == once


def test_entities_refresh_rewrites_handwritten_rows_with_odd_spacing() -> None:
    text = _entities_index_with({
        "Organizations": "- Organizations  (4) — groups",
        "Concepts": "- Concepts (1)  — ideas",
    })

    once = _refresh_entities_rows(text)

    assert "- Organizations (5) — groups\n" in once, once
    assert "- Concepts (3) — ideas\n" in once, once
    assert once.count("- Organizations") == 1, once
    assert once.count("- Concepts") == 1, once
    assert _refresh_entities_rows(once) == once


def test_entities_refresh_rewrites_handwritten_row_with_count_after_description() -> None:
    text = _entities_index_with({
        "Decisions": "- Decisions — lightweight ADRs (9)",
    })

    once = _refresh_entities_rows(text)

    assert "- Decisions (7) — lightweight ADRs (9)\n" in once, once
    assert once.count("- Decisions") == 1, once
    assert _refresh_entities_rows(once) == once


def test_entities_refresh_keeps_trailing_numbers_in_handwritten_descriptions() -> None:
    text = _entities_index_with({
        "Decisions": "- Decisions — architecture choices since (2024)",
        "Libraries": "- Libraries — see RFC (42)",
    })

    once = _refresh_entities_rows(text)

    assert "- Decisions (7) — architecture choices since (2024)\n" in once, once
    assert "- Libraries (1) — see RFC (42)\n" in once, once
    assert once.count("- Decisions") == 1, once
    assert once.count("- Libraries") == 1, once
    assert _refresh_entities_rows(once) == once


def test_entities_refresh_leaves_prose_bullets_starting_with_folder_names_untouched() -> None:
    text = _entities_index_with({
        "People": "- People (2)",
        "Organizations": "- Organizations (5)",
        "Concepts": "- Concepts (3)",
        "Libraries": "- Libraries (1)",
        "Decisions": "- Decisions (7)",
    }).replace(
        "- Decisions (7)\n",
        "- Decisions (7)\n"
        "- Concepts and how they relate\n"
        "- People I want to meet — notes (3)\n",
    )

    assert _refresh_entities_rows(text) == text


def _seed_plain_notes_index(vault: Path) -> Path:
    """A Notes index already carrying plain rows; `Health` ends in two spaces."""
    p = vault / "Knowledge Base" / "Notes" / "index.md"
    p.write_text(
        "# Notes — Index\n\n"
        "## By type\n\n"
        "### Research — project-or-domain-scoped synthesis (0)\n\n"
        "- Project Alpha (0) — engine stuff\n"
        "- Health (0)  \n\n"
        "### Insights — distilled cross-cutting lessons (0)\n\n"
        "### Failures — documented failure modes (0)\n\n"
        "### Patterns — reusable patterns (0)\n\n"
        "### Productions — creative artifacts (0)\n",
        encoding="utf-8",
    )
    return p


def test_note_refreshes_already_plain_notes_rows(vault: Path) -> None:
    """Plain notes rows update in place, including one with trailing spaces."""
    notes_idx = _seed_plain_notes_index(vault)

    note_module.note(
        vault,
        content="# t\n\n## Question\n\nBody.\n",
        note_type="research-note",
        title="Plain row refresh probe",
        project="project-alpha",
        status="draft",
        today=TODAY,
    )

    text = notes_idx.read_text(encoding="utf-8")
    assert "- Project Alpha (2) — engine stuff" in text, text
    assert text.count("- Project Alpha") == 1, text
    assert "- Health (1)" in text, text
    assert "### Research — project-or-domain-scoped synthesis (5)" in text, text

    writes, _ = indexes.compute_subindex_writes(vault, include_unchanged=True)
    refreshed = {write.path: write.content for write in writes}
    assert refreshed[notes_idx] == text


def test_count_notes_by_subfolder_helper(vault: Path) -> None:
    """Nested counts for Research/Experiments/Productions; flat for others."""
    counts = indexes._count_notes_by_subfolder(vault / "Knowledge Base" / "Notes")
    # Fixture has Research/Project Alpha (1), Research/Health (1), Research/Infrastructure (2).
    assert counts.get("Research", {}).get("Project Alpha") == 1
    assert counts.get("Research", {}).get("Health") == 1
    assert counts.get("Research", {}).get("Infrastructure") == 2
    # Flat types: Insights, Failures, Patterns — single "" key.
    assert "Insights" in counts
    assert counts["Insights"].get("") == 4


def test_no_obsolete_counts_warning_on_note(vault: Path) -> None:
    """Phase 2 removed the 'Counts in index.md not auto-updated' warning."""
    result = note_module.note(
        vault,
        content="# t\n\n## Claim\n\nB.\n",
        note_type="insight",
        title="No stale counts warning",
        status="draft",
        today=TODAY,
    )
    for w in result.warnings:
        assert "not auto-updated" not in w, w
