"""note tool tests — covers canonical H1, slug truncation, and feedback."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from evermatter import note as note_module
from evermatter import relation_review
from evermatter import vault as vault_module

TODAY = dt.date(2026, 5, 18)


def _body_after_frontmatter(text: str) -> str:
    """Return the body markdown (everything after the closing `---\\n`)."""
    fm_end = text.find("\n---\n", 4)  # skip the opening "---"
    return text[fm_end + len("\n---\n"):]


def test_note_writes_caller_h1_verbatim_no_duplicate(vault: Path) -> None:
    """The caller supplies the H1 in content; the tool must not prepend one."""
    result = note_module.note(
        vault,
        content=(
            "# A note about retrieval pipelines\n"
            "\n"
            "## Question\n"
            "\n"
            "Does HyDE beat dense retrieval on your corpora?\n"
        ),
        note_type="insight",
        title="A note about retrieval pipelines",
        status="draft",
        today=TODAY,
    )
    text = (vault / result.path).read_text(encoding="utf-8")
    body = _body_after_frontmatter(text)
    # Exactly one H1 line, and it's the caller's.
    h1_count = sum(1 for ln in body.splitlines() if ln.startswith("# "))
    assert h1_count == 1, body
    assert body.lstrip().startswith("# A note about retrieval pipelines")


def test_a_project_partitioned_type_refuses_a_projects_list_that_names_no_single_project(vault: Path) -> None:
    """The type files by the one `project`; a `projects` list stands in for it only when it names exactly one."""
    with pytest.raises(note_module.NoteError) as refused:
        note_module.note(
            vault,
            content="## Findings\n\nThe bench run held its temperature.\n",
            note_type="research-note",
            title="Bench run",
            projects=["project-alpha", "project-beta"],
            status="draft",
            today=TODAY,
        )
    assert refused.value.code == "INVALID_NOTE"
    assert "project" in refused.value.missing
    assert refused.value.reason.startswith("project is required for research-note")


def test_note_renders_links_for_kb_rooted_obsidian_vault(vault: Path) -> None:
    (vault / "Knowledge Base" / ".obsidian").mkdir()
    source = "Knowledge Base/Sources/Articles/2026-05-04-best-egcg-supplements"
    target = (
        "Knowledge Base/Notes/Insights/"
        "progressive-disclosure-without-mode-fragmentation"
    )

    result = note_module.note(
        vault,
        content=f"## Claim\n\nSee [[{target}]].\n",
        note_type="insight",
        title="KB-rooted Obsidian links",
        sources=[source],
        status="draft",
        today=TODAY,
    )

    written = (vault / result.path).read_text(encoding="utf-8")
    assert "[[Notes/Insights/progressive-disclosure" in written
    assert "[[Sources/Articles/2026-05-04-best-egcg-supplements]]" in written
    assert "[[Knowledge Base/" not in written
    source_text = (vault / f"{source}.md").read_text(encoding="utf-8")
    assert f"[[Notes/Insights/{Path(result.path).stem}]]" in source_text


def test_a_source_name_with_a_quote_mark_leaves_the_new_note_readable(vault: Path) -> None:
    """Defect: the quote mark ends the value early, so no reader parses the new note's header."""
    known = "Knowledge Base/Sources/Articles/2026-05-04-best-egcg-supplements"
    source = 'Knowledge Base/Sources/Articles/The "best" supplements'
    (vault / f"{source}.md").write_bytes((vault / f"{known}.md").read_bytes())

    result = note_module.note(
        vault, content="## Claim\n\nIt works.\n", note_type="insight", title="Quoted source", sources=[source],
        status="draft", today=TODAY, _supersedes_target='Notes/The "old" one',
    )

    written = vault_module.parse_frontmatter((vault / result.path).read_text(encoding="utf-8"), strict=True)[0]
    assert written["sources"] == [f"[[{source}]]"]
    assert written["supersedes"] == '[[Notes/The "old" one]]'


def test_note_body_with_no_h1_gets_canonical_title(vault: Path) -> None:
    result = note_module.note(
        vault,
        content="## Claim\n\nNo H1 today.\n",
        note_type="insight",
        title="No H1 today",
        status="draft",
        today=TODAY,
    )
    text = (vault / result.path).read_text(encoding="utf-8")
    body = _body_after_frontmatter(text)
    assert body.lstrip().startswith("# No H1 today\n\n## Claim")


def test_note_returns_structural_write_feedback(vault: Path) -> None:
    result = note_module.note(
        vault,
        content=(
            "# Feedback note\n\n"
            "## Claim\n\n"
            "The writer should report the note structure.\n\n"
            "## Relations\n"
            "- supports [[Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation]]\n"
        ),
        note_type="insight",
        title="Feedback note",
        today=TODAY,
    )

    feedback = result.write_feedback
    assert feedback["contract"] == "compiled-note"
    assert feedback["note_type"] == "insight"
    assert feedback["semantic_blocks"]["by_kind"]["claim"] >= 1
    assert feedback["links"]["body_wikilinks"] == 1
    assert feedback["links"]["generic_wikilinks"] == 0
    assert feedback["links"]["unresolved_count"] == 0
    assert feedback["relations"]["typed_note"] == 1
    assert feedback["relations"]["typed_block"] == 0
    assert feedback["relations"]["errors"] == []
    assert feedback["relations"]["relation_debt"] is False
    assert "unregistered" not in feedback["relations"]
    assert "write_feedback" in result.as_dict()


def test_note_feedback_surfaces_unregistered_relation_promotion_route(
    vault: Path,
) -> None:
    target = (
        "Knowledge Base/Notes/Insights/"
        "progressive-disclosure-without-mode-fragmentation"
    )
    result = note_module.note(
        vault,
        content=(
            "# Vocabulary feedback\n\n"
            "## Observations\n\n"
            "- [constraint] Keep vocabulary promotion reviewed.\n\n"
            "## Relations\n"
            f"- supports [[{target}]]\n"
            f"- parent [[{target}]]\n"
        ),
        note_type="insight",
        title="Vocabulary feedback",
        today=TODAY,
    )

    assert (vault / result.path).exists()
    feedback = result.write_feedback
    signal = feedback["relations"]["unregistered"]
    assert feedback["relations"]["typed_note"] == 1
    assert signal["labels"] == ["parent"]
    assert signal["count"] == 1
    assert signal["promotion_route"] == {
        "tool": "schema_memory",
        "args": {"operation": "infer", "subject": "relations"},
    }
    assert any(
        "schema_memory" in action and "relations" in action
        for action in feedback["next_actions"]
    )


def test_draft_page_is_exempt_from_relation_debt_feedback(vault: Path) -> None:
    result = note_module.note(
        vault,
        content="## Finding\n\nA durable but currently isolated conclusion.\n",
        note_type="insight",
        title="Isolated conclusion",
        status="draft",
        today=TODAY,
    )

    assert result.write_feedback["relations"]["relation_debt"] is False
    assert not any(
        "suggest-relations" in action for action in result.write_feedback["next_actions"]
    )


def test_note_direct_leaf_canonicalizes_reviewed_none_hyphen_alias(vault: Path) -> None:
    kwargs = {
        "content": "# Direct alias\n\n## Observations\n\n- [constraint] Keep retries bounded.\n",
        "note_type": "insight",
        "title": "Direct alias",
        "suggestions": False,
        "today": TODAY,
    }
    validation = note_module.note(vault, validate_only=True, **kwargs)

    result = note_module.note(
        vault,
        draft_id=validation.draft_id,
        draft_hash=validation.draft_hash,
        draft_token=validation.draft_token,
        relation_disposition="reviewed-none",
        relation_review_hash=validation.draft_hash,
        relation_review_reason="No honest relation exists in this fixture corpus.",
        **kwargs,
    )

    assert (vault / result.path).is_file()
    artifact = relation_review.review_artifact_path(vault, validation.draft_id)
    assert json.loads(artifact.read_text(encoding="utf-8"))["kind"] == "reviewed_none"

def test_note_slug_truncation_emits_warning(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A title that exceeds SLUG_MAX_LENGTH should produce a slug_warning (in the `slug` style)."""
    very_long_title = (
        "Procedural pushback and evidentiary recording in "
        "opponent-controlled meetings spanning multiple jurisdictions "
        "and overlapping privilege regimes for the discovery period"
    )
    monkeypatch.setenv("EVERMATTER_FILENAME_STYLE", "slug")
    result = note_module.note(
        vault,
        content="# title H1\n\n## Claim\n\nBody.\n",
        note_type="insight",
        title=very_long_title,
        status="draft",
        today=TODAY,
    )
    # Path is on disk (truncated form).
    assert (vault / result.path).exists()
    # At least one warning mentions slug truncation.
    assert any(
        "slug truncated" in w.lower() for w in result.warnings
    ), result.warnings


def test_note_short_title_no_truncation_warning(vault: Path) -> None:
    result = note_module.note(
        vault,
        content="# t\n\n## Claim\n\nB.\n",
        note_type="insight",
        title="Short title",
        status="draft",
        today=TODAY,
    )
    assert not any(
        "slug truncated" in w.lower() for w in result.warnings
    )
    # Even with no truncation the authoritative slug is returned.
    assert result.slug == Path(result.path).stem


def test_note_returns_authoritative_slug_when_title_truncated(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The result carries the slug actually written, so a caller never guesses one.

    The vault keeps the `slug` style: `SLUG_TRUNCATED` is that style's warning. A title-style
    write reports a cut name as `FILENAME_ADJUSTED` (see test_default_filename_style).

    Regression: an agent linked to a note by re-deriving a slug from the title.
    The write had truncated it, so the relation named a slug that resolved to
    nothing and the semantic contract rejected the link. The written slug must
    be readable straight off the result.
    """
    very_long_title = (
        "Procedural pushback and evidentiary recording in "
        "opponent-controlled meetings spanning multiple jurisdictions "
        "and overlapping privilege regimes for the discovery period"
    )
    monkeypatch.setenv("EVERMATTER_FILENAME_STYLE", "slug")
    result = note_module.note(
        vault,
        content="# title H1\n\n## Claim\n\nBody.\n",
        note_type="insight",
        title=very_long_title,
        status="draft",
        today=TODAY,
    )
    # The slug is the on-disk filename stem — the thing a link must name.
    assert result.slug == Path(result.path).stem
    assert (vault / result.path).exists()
    # It survives serialisation to the MCP/REST caller.
    assert result.as_dict()["slug"] == result.slug
    # The warning is machine-readable, not just prose buried in a mixed list.
    assert any(w.startswith("SLUG_TRUNCATED:") for w in result.warnings), result.warnings


def test_note_no_cap50_warning(vault: Path) -> None:
    """The 'Recent activity trimmed at cap-50' warning was per-write noise; gone now."""
    # The fixture log/index has fewer than 50 entries; no trim should happen.
    # But even if one did, we don't want the warning surfaced.
    result = note_module.note(
        vault,
        content="# t\n",
        note_type="insight",
        title="cap warning test",
        status="draft",
        today=TODAY,
    )
    assert not any("trimmed at cap-50" in w for w in result.warnings)


def _activity(number: int) -> str:
    return f'2026-05-17 — `Notes/Insights/entry-{number}` (insight, mobile via evermatter) — "Entry {number}"'


def test_note_keeps_prose_and_extended_items_in_place_when_trimming(vault: Path) -> None:
    from evermatter import indexes, markdown_regions

    top = vault / "Knowledge Base" / "index.md"
    cap = indexes.RECENT_ACTIVITY_CAP
    plain = "".join(f"- {_activity(n)}\n" for n in range(cap - 1))
    first_trimmed = f"- {_activity(cap - 1)}\n"
    child = f"- {_activity(cap)}\n  - A child of this entry.\n"
    continuation = f"- {_activity(cap + 1)}\n\n  A continuation of this entry.\n"
    trailing = f"- {_activity(cap + 2)} (reviewed by hand)\n"
    comment = "\n<!-- This comment separates the lists. -->\n\n"
    manual = "- An independent reminder.\n- 2026-05-17 — A dated reminder.\n"
    tail = "\n```markdown\n- A sample bullet\n```\n\n## Later\n\nKeep this section.\n"
    top.write_text(
        "# Index\n\n## Recent activity\n\n" + plain + first_trimmed
        + child + comment + continuation + trailing + manual + tail,
        encoding="utf-8",
    )

    note_module.note(
        vault, content="# A field observation\n", note_type="insight",
        title="A field observation", status="draft", today=TODAY,
    )

    updated = top.read_text(encoding="utf-8")
    assert updated.index(f"- {TODAY} — ") < updated.index(plain)
    assert first_trimmed not in updated
    assert plain + child + comment + continuation + trailing + manual + tail in updated
    lines = updated.splitlines()
    items = {
        lines[token.map[0]]: lines[token.map[0]:token.map[1]]
        for token in markdown_regions.BlockStructure(updated).tokens
        if token.type == "list_item_open" and token.level == 1
    }
    assert "  - A child of this entry." in items[f"- {_activity(cap)}"]
    assert "  A continuation of this entry." in items[f"- {_activity(cap + 1)}"]
    assert "- An independent reminder." in items


@pytest.mark.parametrize("header, marker", [
    ("### Today", "- "), ("#### Today", "- "),
    ("### Today", "1. "), ("### Today", "2) "),
    ("### Today", "* "), ("### Today", "+ "), ("### Today", "  - "),
])
def test_replaying_a_reformatted_root_item_under_a_subheading(header: str, marker: str) -> None:
    from evermatter import indexes

    date, summary = _activity(1).split(" — ", 1)
    text = f"# Index\n\n## Recent activity\n\n{header}\n\n{marker}{date} — {summary}\n\n## Counts\n"
    assert indexes._prepend_recent_activity(text, date_iso=date, summary=summary) == (text, None)


def test_activity_ignores_nested_items_and_stops_at_a_setext_heading() -> None:
    from evermatter import indexes

    entry = _activity(1)
    date, summary = entry.split(" — ", 1)
    nested = f"- A hand-written parent\n  - {entry}\n"
    following = f"Another section\n---------------\n\n- {entry}\n"
    text = f"# Index\n\nRecent activity\n---------------\n\n{nested}\n{following}"
    changed, _ = indexes._prepend_recent_activity(text, date_iso=date, summary=summary)
    assert changed == text.replace(nested, f"- {entry}\n{nested}")


def _summaries(number: int) -> dict[str, str]:
    """What each writer says of an entry whose free text holds the marks that its own row uses."""
    from types import SimpleNamespace

    from evermatter import add, link

    title = f'The "blue" one (no. {number}) — "again"'
    return {
        "source": add._activity_summary(
            rel_source_no_ext=f"Sources/Papers (old)/page-{number}", title=title, source_type="article", tags=["it's", "a]b"]),
        "entity": link._activity_summary(
            rel_entity_no_ext=f"Entities/Tools/tool-{number}", name=title, entity_type="tool", fields=(), domain=None, project=None),
        "note": note_module._activity_summary(
            definition=SimpleNamespace(project_field=None, fields=(), partition=None, statuses=None), rel_note_no_ext=f"Notes/Insights/page-{number}", title=title,
            note_type="insight", project=None, projects=None),
        "evidence": f"`Evidence/Trial (one)/Scans (raw)/{number}.pdf` (evidence, Trial (one)/Scans (raw), mobile via evermatter)",
        "file": f"`Reference/a `quoted` name {number}` (Tier 2 create)",
    }


@pytest.mark.parametrize("writer", ["source", "entity", "note", "evidence", "file"])
@pytest.mark.parametrize("package", ["evermatter", "exomem"])
def test_the_activity_list_stays_within_its_cap_whatever_a_title_holds(
    monkeypatch: pytest.MonkeyPatch, writer: str, package: str
) -> None:
    from evermatter import indexes

    monkeypatch.setattr(indexes, "RECENT_ACTIVITY_CAP", 2)
    manual = (
        f'- 2026-05-17 — {_summaries(8)["source"]} → see [[Notes/Plan]]\n'
        f'- 2026-05-17 — {_summaries(9)["note"]} (reviewed by hand)\n')
    text = f"# Index\n\n## Recent activity (2025 archive)\n\nOld.\n\n## Recent activity\n\n{manual}"
    for number in range(4):
        summary = _summaries(number)[writer].replace("via evermatter", f"via {package}")
        text, _ = indexes._prepend_recent_activity(text, date_iso="2026-05-17", summary=summary)
    assert text.count("- 2026-05-17 — ") == 4
    assert text.endswith(manual)
    assert "Old.\n\n## Recent activity\n" in text


@pytest.mark.parametrize("folder", ["Papers (old)", "Talks: 2024"])
def test_a_count_row_is_refreshed_whatever_a_folder_is_called(folder: str) -> None:
    from evermatter import indexes

    text = "# Index\n\n## Counts\n\n- Sources: 0  \n- Notes: 1 \n"
    for total in (1, 2, 3):
        text, _ = indexes._patch_top_index(text, sources_counts={"Articles": 2, folder: total}, notes_counts={"insight": total})
    assert text == f"# Index\n\n## Counts\n\n- Sources: 5 (articles: 2, {folder.lower()}: 3)\n- Notes: 3\n"


@pytest.mark.parametrize("recent, counts", [
    ("## Recent activity: newest first", "## Counts:"),
    ("### Recent activity", "### Counts"),
    ("## Recent activity 2026", "## Counts and totals"),
    ("## Recent activity", "# Counts"),
    ("## Recent activity", "## Totals"),
], ids=["colon", "level", "words", "top-level", "own-title"])
def test_an_index_with_headings_that_a_person_changed_stays_up_to_date(recent: str, counts: str) -> None:
    from evermatter import indexes

    text = f"# Index\n\n{recent}\n\n- {_activity(1)}\n\n{counts}\n\n- Sources: 0\n- Notes: 1\n"
    written, _ = indexes._patch_top_index(
        text, entries=[_activity(2).split(" — ", 1)], sources_counts={}, notes_counts={"insight": 2})
    assert written == text.replace(f"- {_activity(1)}", f"- {_activity(2)}\n- {_activity(1)}").replace(
        "- Notes: 1", "- Notes: 2")


@pytest.mark.parametrize("text", [
    "## Counts of my own\n\n- Notes: 7\n\n## Counts\n\n- Notes: 1\n- Notes (insight): 1\n",
    "## Counts of my books\n\n- books: 4\n\n## Overview\n\n### Counts\n\n- Notes: 1\n- Notes (insight): 1\n",
    "## Counts of my books\n\n- books: 4\n\n## Totals\n\n- Notes: 1\n- Notes (insight): 1\n",
    "## Counts\n\n## Totals\n\n- Notes: 1\n- Notes (insight): 1\n",
    "## Countship\n\n- one\n\n## Totals\n\n- Notes: 1\n\n## More\n\n- Notes (insight): 1\n",
    "## Counts\n\n- Notes: 1\n  - without the drafts\n",
    "## Counts\n\n- Notes: 1\nDrafts are counted too.\n",
    "## Counts\n\n- Notes: 1\n- Notes (insight): 1\n\n## Mine\n\n- Notes (insight): 1\n",
], ids=["longer", "deeper", "own-title", "empty", "other-word", "remark", "text-below", "twice"])
def test_a_count_row_is_kept_right_where_it_stands(text: str) -> None:
    from evermatter import indexes

    assert indexes._patch_top_index(text, notes_counts={"insight": 2})[0] == text.replace(
        "- Notes: 1", "- Notes: 2").replace("- Notes (insight): 1", "- Notes (insight): 2")


def test_note_refreshes_sources_only_in_counts_and_preserves_line_endings(vault: Path) -> None:
    top = vault / "Knowledge Base" / "index.md"
    manual = f"- {_activity(1)}\r\n- Sources: read the field notes\n- {_activity(2)}\r\n"
    fenced = "```text\r\n- Sources: 999\r\n```\r\n"
    top.write_bytes((
        "# Index\r\n\r\n## Recent activity\r\n\r\n" + manual
        + "\r\nCounts\r\n------\r\n\r\n" + fenced + "\r\n- Sources: 888\r\n"
    ).encode())

    note_module.note(
        vault, content="# A field observation\n", note_type="insight",
        title="A field observation", status="draft", today=TODAY,
    )

    written = top.read_bytes()
    assert manual.encode() in written
    assert fenced.encode() in written
    assert b"- Sources: 888" not in written
    counts = written.split(b"Counts\r\n------\r\n", 1)[1]
    assert b"- Sources: " in counts.split(fenced.encode(), 1)[1]
    assert counts.replace(b"\r\n", b"").count(b"\n") == 0


def test_a_batch_parses_the_index_once_and_trims_in_write_order(monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import indexes, markdown_regions

    monkeypatch.setattr(indexes, "RECENT_ACTIVITY_CAP", 2)
    entries = [tuple(_activity(n).split(" — ", 1)) for n in (1, 2, 1, 3, 1)]
    original = f"## Recent activity\n\n- {_activity(0)}\n\n## Counts\n\n- Sources: 0\n"
    sequential = original
    for date, summary in entries:
        sequential, _ = indexes._update_top_index(
            sequential, counts={"Articles": 2}, date_iso=date, activity_summary=summary,
        )
    parse = markdown_regions._BLOCK_PARSER.parse
    parsed = []

    def count_parse(text, *args, **kwargs):
        parsed.append(text)
        return parse(text, *args, **kwargs)

    monkeypatch.setattr(markdown_regions._BLOCK_PARSER, "parse", count_parse)
    batched, _ = indexes._patch_top_index(original, entries=entries, sources_counts={"Articles": 2})
    assert batched == sequential
    assert f"- {_activity(1)}\n- {_activity(3)}\n" in batched
    assert parsed == [original]
