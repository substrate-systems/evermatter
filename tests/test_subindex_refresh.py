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

    assert "- Decisions (7) — lightweight ADRs\n" in once, once
    assert once.count("- Decisions") == 1, once
    assert _refresh_entities_rows(once) == once


def test_a_hand_written_row_keeps_a_bracketed_number_inside_its_description_but_not_at_its_end() -> None:
    """A number that ends a row with no leading count is the old count (the Sources index writes its rows that way),
    so it is replaced by the current one; a number inside the description is the owner's text and stays."""
    text = _entities_index_with({
        "Decisions": "- Decisions — see RFC (42) for the format (9)",
        "Libraries": "- Libraries — vendored (2024) copies",
    })

    once = _refresh_entities_rows(text)

    assert "- Decisions (7) — see RFC (42) for the format\n" in once, once
    assert "- Libraries (1) — vendored (2024) copies\n" in once, once
    assert _refresh_entities_rows(once) == once


def test_a_typed_count_never_reaches_a_restricted_reader_in_any_spelling_or_place() -> None:
    """Every spelling of a trailing count is read as the old count, and a row outside `By type` or on a page with no
    such section that ends in one is dropped for a restricted reader, as main drops it, for a type that has released
    entities too."""
    spelled = "# Entities\n\n## By type\n\n- People —(2)\n- Organizations — partners(4)\n- Concepts — notes (5) (6)\n"
    elsewhere = "# Entities\n\n## Other\n\n- People — follow up (2)\n- Concepts — contacts (7)\n"
    shown = frozenset({"person", "organization", "concept"})
    counts = {"person": 1, "organization": 1, "concept": 1}

    restricted = indexes._refresh_entities_subindex_text(spelled, counts_by_type=counts, shown_types=shown)
    outside = indexes._refresh_entities_subindex_text(elsewhere, counts_by_type=counts, shown_types=shown)

    assert "- People (1)\n" in restricted and "- Organizations (1) — partners\n" in restricted
    assert "- Concepts (1) — notes\n" in restricted
    assert not any(number in restricted for number in ("(2)", "(4)", "(5)", "(6)"))
    assert "follow up" not in outside and "contacts" not in outside and "(7)" not in outside


def test_an_owners_prose_bullet_outside_by_type_is_never_given_a_count() -> None:
    text = "# Entities\n\n## Notes\n\n- People — follow up\n\n## By type\n\n- People (2)\n"

    owner = indexes._refresh_entities_subindex_text(text, counts_by_type={"person": 2})
    restricted_shown = indexes._refresh_entities_subindex_text(
        text, counts_by_type={"person": 1}, shown_types=frozenset({"person"}),
    )
    restricted_withheld = indexes._refresh_entities_subindex_text(
        text, counts_by_type={"person": 0}, shown_types=frozenset(),
    )

    assert "- People — follow up\n" in owner
    assert "- People — follow up\n" in restricted_shown  # no count added, so no filter will mistake it for a row
    assert "follow up" not in restricted_withheld


def test_a_count_typed_after_a_hand_written_description_never_reaches_a_restricted_reader() -> None:
    """The owner's number counts pages that the reader may not see, so a restricted view shows the current released
    count, and the old number is gone from the row the owner's refresh writes."""
    text = "# Entities\n\n## By type\n\n- People — contacts (2)\n- Organizations — partners (4)\n- Concepts — (12)\n"

    owner = indexes._refresh_entities_subindex_text(text, counts_by_type={"person": 2, "organization": 1, "concept": 3})
    restricted = indexes._refresh_entities_subindex_text(
        text, counts_by_type={"person": 0, "organization": 1, "concept": 1},
        shown_types=frozenset({"organization", "concept"}),
    )

    assert "- People (2) — contacts\n" in owner
    assert "- Concepts (3)\n" in owner  # a description that was only the old count is empty
    assert "contacts" not in restricted and "- Organizations (1) — partners\n" in restricted
    assert "- Concepts (1)\n" in restricted
    assert "(4)" not in restricted and "(12)" not in restricted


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


def test_a_restricted_notes_view_ends_a_section_at_a_heading_that_commonmark_does_not_read() -> None:
    """An agent reads the raw text, so a `###` line inside an unclosed comment or fence still starts a new section.
    Deciding the rows below it by the section above would show a withheld folder's description."""
    shown = frozenset({("Productions", "Alpha")})
    counts = {"Productions": {"Alpha": 1}, "Research": {"Alpha": 1}}
    for opener in ("<!-- reorganise later", "```", "<details>"):
        text = (
            "### Productions (1)\n\n- Alpha (1) — public alpha\n\n"
            f"{opener}\n### Research (2)\n\n- Alpha (1) — LEAK research alpha\n"
        )

        restricted = indexes._refresh_notes_subindex_text(
            text, counts_by_type={"Productions": 1, "Research": 0}, counts_by_subfolder=counts, shown_rows=shown,
        )

        assert "LEAK" not in restricted and "- Alpha (1) — public alpha" in restricted

        # The owner's write reads the same raw heading, so the row takes the count of the folder it sits under.
        owner = indexes._refresh_notes_subindex_text(
            text.replace("(1) — LEAK", "(1) — owner"), counts_by_type={"Productions": 1, "Research": 7},
            counts_by_subfolder={"Productions": {"Alpha": 5}, "Research": {"Alpha": 7}},
        )
        assert "- Alpha (7) — owner" in owner and "- Alpha (5) — public alpha" in owner


def test_the_owners_counts_keep_refreshing_below_a_tag_line_and_a_restricted_section_skip_does_not_end_at_one() -> None:
    """A line such as `#idea` is no heading to a parser or to a raw reader, so it ends no section for the owner's
    counts and none of a withheld home's section for a restricted reader."""
    owner_text = "### Research (5)\n\n- Open Project (9) — before\n#idea\n- Acme Merger (9) — after tag\n"
    home = indexes._NotesOwner(("Secret Home",), "home:secret", ("Secret Home",), "covert work", True)
    withheld_home = "### Secret Home — covert work (3)\nIntro\n#idea\nCovert prose after the tag\n### Research (1)\n"

    refreshed = indexes._refresh_notes_subindex_text(
        owner_text, counts_by_type={"Research": 5},
        counts_by_subfolder={"Research": {"Open Project": 1, "Acme Merger": 3}},
    )
    restricted = indexes._refresh_notes_subindex_text(
        withheld_home, counts_by_type={"Research": 1, "home:secret": 0}, counts_by_subfolder={},
        owners=(home,), shown_rows=frozenset(),
    )

    assert "- Acme Merger (3) — after tag" in refreshed
    assert "Covert prose" not in restricted and "Secret Home" not in restricted and "### Research" in restricted


def test_a_linked_notes_row_under_another_folders_heading_stays_linked() -> None:
    """A plain row is decided by the folder of its section. A row that links another folder, as a hand-grouped page
    does under a sub-heading, would read as plain text under the wrong folder's released count."""
    same_name_elsewhere = "- [[Knowledge Base/Notes/Productions/Alpha/|Alpha]] (1) — other folder"
    text = f"### Research (1)\n\n{same_name_elsewhere}\n\n#### Experiments\n\n{same_name_elsewhere}\n"
    counts = {"Research": {"Alpha": 1}, "Productions": {"Alpha": 1}}

    refreshed = indexes._refresh_notes_subindex_text(text, counts_by_type={"Research": 1}, counts_by_subfolder=counts)
    restricted = indexes._refresh_notes_subindex_text(
        text, counts_by_type={"Research": 1}, counts_by_subfolder=counts, shown_rows=frozenset({("Research", "Alpha")}),
    )

    assert refreshed.count(same_name_elsewhere) == 2
    # The row takes the count of the folder it names: the owner's write keeps its link, the restricted view writes the plain row.
    stale = same_name_elsewhere.replace("(1)", "(5)")
    owner_recount = indexes._refresh_notes_subindex_text(
        f"### Research (1)\n\n{stale}\n", counts_by_type={"Research": 1}, counts_by_subfolder={"Productions": {"Alpha": 6}},
    )
    restricted_recount = indexes._refresh_notes_subindex_text(
        f"### Research (1)\n\n{stale}\n", counts_by_type={"Research": 1},
        counts_by_subfolder={"Productions": {"Alpha": 1}}, shown_rows=frozenset({("Productions", "Alpha")}),
    )
    assert "|Alpha]] (6) — other folder" in owner_recount
    # The restricted view writes the plain row, so an alias that names another folder never reaches the reader.
    aliased = stale.replace("|Alpha]]", "|Old Folder Name]]")
    aliased_view = indexes._refresh_notes_subindex_text(
        f"### Research (1)\n\n{aliased}\n", counts_by_type={"Research": 1},
        counts_by_subfolder={"Productions": {"Alpha": 1}}, shown_rows=frozenset({("Productions", "Alpha")}),
    )
    assert "- Alpha (1) — other folder" in restricted_recount and "(5)" not in restricted_recount
    assert "Old Folder Name" not in aliased_view and "- Alpha (1) — other folder" in aliased_view
    assert "other folder" not in restricted


def test_a_linked_notes_row_of_a_folder_that_is_gone_stays_linked() -> None:
    """The conversion to a plain row needs a counted folder behind it: a plain row of a gone folder has no link for
    a restricted reader's filter to decide, so it would read as text that no page backs."""
    linked = "- [[Knowledge Base/Notes/Research/Gone Folder/|Gone Folder]] — renamed away"
    text = f"# Notes\n\n## By type\n\n### Research (1)\n\n{linked}\n"

    refreshed = indexes._refresh_notes_subindex_text(
        text, counts_by_type={"Research": 1}, counts_by_subfolder={"Research": {"Open Project": 1}},
    )

    assert linked in refreshed


def test_an_entities_type_row_outside_by_type_is_refreshed_and_filtered_like_one_inside() -> None:
    """A page with no `By type` heading still lists type rows. A plain row there takes the count it is given, and a
    restricted view drops the row of a type with no released entity."""
    text = "# Entities\n\n- People (2)\n- Organizations (1)\n"

    refreshed = indexes._refresh_entities_subindex_text(text, counts_by_type={"person": 1, "organization": 1})
    restricted = indexes._refresh_entities_subindex_text(
        text, counts_by_type={"person": 0, "organization": 1}, shown_types=frozenset({"organization"}),
    )

    assert "- People (1)" in refreshed
    assert "People" not in restricted and "- Organizations (1)" in restricted


def test_a_hand_written_entities_row_is_decided_like_a_plain_row_in_a_restricted_view() -> None:
    """A hand-edited row (`- People — met at a fair`, `- Organizations (3) — partners`) names a type without the
    generated shape, so the owner's refresh rewrites it with the current count and a restricted view drops the row
    of a type with no released entity, instead of showing its name, description or stale count."""
    text = "# Entities\n\n## By type\n\n- People — met at a fair\n- Organizations (3) — partners\n"

    owner = indexes._refresh_entities_subindex_text(text, counts_by_type={"person": 2, "organization": 1})
    restricted = indexes._refresh_entities_subindex_text(
        text, counts_by_type={"person": 0, "organization": 1}, shown_types=frozenset({"organization"}),
    )

    assert "- People (2) — met at a fair" in owner and "- Organizations (1) — partners" in owner
    assert "People" not in restricted and "met at a fair" not in restricted
    assert "- Organizations (1) — partners" in restricted


def test_a_converted_row_has_one_space_before_its_description() -> None:
    """The old linked-row patterns accept any whitespace before the dash, and the row it becomes must stay a row
    that `_PLAIN_FOLDER_BULLET` reads, or a restricted reader's filter cannot decide it and a later refresh skips it."""
    for separator in ("  ", "\t", "\u00a0"):
        notes = indexes._refresh_notes_subindex_text(
            "### Research (1)\n\n"
            f"- [[Knowledge Base/Notes/Research/Project Alpha/|Project Alpha]] (1){separator}— engine\n",
            counts_by_type={"Research": 1}, counts_by_subfolder={"Research": {"Project Alpha": 1}},
        )
        entities = indexes._refresh_entities_subindex_text(
            "## By type\n\n"
            f"- [[Knowledge Base/Entities/People/|People]] (1){separator}— friends\n",
            counts_by_type={"person": 1},
        )

        assert "- Project Alpha (1) — engine" in notes
        assert "- People (1) — friends" in entities


def test_a_restricted_notes_view_names_no_home_or_section_that_no_released_page_backs() -> None:
    """A home's heading carries an owner-chosen name and description. The owner's view adds and keeps it; a restricted
    view must not add it, nor keep it when no released page backs the home."""
    home = indexes._NotesOwner(("Acme Merger",), "home:acme", ("Acme Merger",), "merger planning", True)
    absent = "# Notes\n\n## By type\n\n"
    stored = (
        absent + "### Acme Merger — merger planning (2)\n\nConfidential merger prose.\n\n- Plan (2)\n\n"
        "### Research (1)\n\nShipped heading stays.\n"
    )
    common = {"counts_by_type": {"home:acme": 0}, "counts_by_subfolder": {}, "owners": (home,)}

    owner_view = indexes._refresh_notes_subindex_text(absent, **common)
    restricted_added = indexes._refresh_notes_subindex_text(absent, **common, shown_rows=frozenset())
    restricted_kept = indexes._refresh_notes_subindex_text(stored, **common, shown_rows=frozenset())

    assert "### Acme Merger — merger planning (0)" in owner_view
    assert "Acme Merger" not in restricted_added
    assert "Acme Merger" not in restricted_kept and "merger planning" not in restricted_kept
    assert "Confidential merger prose" not in restricted_kept and "- Plan" not in restricted_kept
    assert "### Research" in restricted_kept and "Shipped heading stays." in restricted_kept


def test_a_restricted_view_drops_a_linked_row_whose_name_no_released_page_backs() -> None:
    """A linked row reaches the owner refresh's pattern with whatever name the link carries, so its name may differ
    from the folder that the link filter checked."""
    anchored = "- [[Knowledge Base/Notes/Research/Open Project#Acme Merger/|Open Project]] (1) — anchored"
    text = f"### Research (1)\n\n{anchored}\n"

    restricted = indexes._refresh_notes_subindex_text(
        text, counts_by_type={"Research": 1}, counts_by_subfolder={"Research": {"Open Project": 1}},
        shown_rows=frozenset({("Research", "Open Project")}),
    )

    assert "Acme Merger" not in restricted


def test_a_row_under_an_owner_nested_three_folders_deep_takes_no_count_from_a_shallower_folder() -> None:
    """The counts are keyed by the first and second folder, so a deeper owner has no row of its own: its rows keep
    their stored text instead of taking the count of a first-level folder that shares the last name."""
    deep = indexes._NotesOwner(("Research", "Alpha", "Playbooks"), "home:deep", ("Deep Playbooks",), "deep", True)
    text = "## By type\n\n### Deep Playbooks — deep (3)\n\n- Playbooks (3) — deep rows\n"

    refreshed = indexes._refresh_notes_subindex_text(
        text, counts_by_type={"home:deep": 3}, counts_by_subfolder={"Research": {"Playbooks": 9}}, owners=(deep,),
    )

    assert "- Playbooks (3) — deep rows" in refreshed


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
