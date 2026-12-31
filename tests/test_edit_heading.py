"""edit() heading/section-targeted mode (the 4th edit mode)."""

from __future__ import annotations

from pathlib import Path

import pytest

from evermatter import commands, temporal
from evermatter import edit as edit_module
from evermatter import find as find_module

NOTE_REL = "Knowledge Base/Notes/Insights/heading-test.md"

BODY = """\
---
type: insight
status: active
created: 2026-01-01
updated: 2026-01-01
---

# Heading Test

## Overview

Intro line.

## Details

Detail line.

## Connections
"""


def _seed(vault: Path) -> Path:
    p = vault / NOTE_REL
    p.write_text(BODY, encoding="utf-8")
    find_module.clear_cache()
    return p


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def test_append_lands_at_end_of_section(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    p = _seed(vault)
    edit_module.edit(
        vault, path=NOTE_REL, why="add a point",
        heading="Overview", section_position="append", new_string="Appended line.",
    )
    text = _read(p)
    assert "Appended line." in text
    # Stays inside Overview — before the next heading.
    assert text.index("Appended line.") < text.index("## Details")
    assert text.index("Intro line.") < text.index("Appended line.")


def test_prepend_lands_right_after_heading(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    p = _seed(vault)
    edit_module.edit(
        vault, path=NOTE_REL, why="lead with this",
        heading="Overview", section_position="prepend", new_string="Prepended line.",
    )
    text = _read(p)
    assert text.index("## Overview") < text.index("Prepended line.") < text.index("Intro line.")


def test_replace_swaps_section_body(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    p = _seed(vault)
    edit_module.edit(
        vault, path=NOTE_REL, why="rewrite",
        heading="Overview", section_position="replace", new_string="Brand new overview.",
    )
    text = _read(p)
    assert "Brand new overview." in text
    assert "Intro line." not in text
    assert "Detail line." in text  # other sections untouched


def test_hash_prefixed_heading_arg_matches(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    p = _seed(vault)
    edit_module.edit(
        vault, path=NOTE_REL, why="markers ok",
        heading="## Overview", section_position="append", new_string="With markers.",
    )
    assert "With markers." in _read(p)


@pytest.mark.parametrize("heading", ["## Field work", "field_work"])
def test_heading_collision_requires_an_exact_title(vault, heading) -> None:
    p = _seed(vault)
    p.write_text(
        BODY + "\n## Field-work\n\nFirst section.\n\n## Field work\n\nSecond section.\n",
        encoding="utf-8",
    )
    before = p.read_bytes()

    def replace_section():
        return edit_module.edit(
            vault, path=NOTE_REL, why="revise the observation", heading=heading,
            section_position="replace", new_string="Revised section.",
        )

    if heading == "field_work":
        with pytest.raises(edit_module.EditError) as refused:
            replace_section()
        assert refused.value.code == "AMBIGUOUS_MATCH"
        assert "'## Field-work'" in refused.value.reason
        assert "'## Field work'" in refused.value.reason
        assert p.read_bytes() == before
    else:
        replace_section()
        before_exact, exact = _read(p).split("## Field work\n", 1)
        assert "## Field-work\n\nFirst section." in before_exact
        assert exact.strip() == "Revised section."


def test_heading_not_found_raises(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(vault)
    with pytest.raises(edit_module.EditError) as ei:
        edit_module.edit(
            vault, path=NOTE_REL, why="x",
            heading="Nonexistent", section_position="append", new_string="y",
        )
    assert ei.value.code == "HEADING_NOT_FOUND"


def _section_operation(**fields) -> dict:
    return {
        "kind": "edit_section", "heading": "Observations",
        "new_string": "- [fact] Opens at nine. ^opens", **fields,
    }


def test_create_missing_adds_the_section_and_leaves_the_rest_of_the_body_untouched(vault) -> None:
    p = _seed(vault)
    before = _read(p).split("---\n", 2)[2]

    commands.op_edit_memory(
        vault, path=NOTE_REL, why="record a fact",
        operation=_section_operation(create_missing=True),
    )

    after = _read(p).split("---\n", 2)[2]
    assert after == before.rstrip("\n") + "\n\n## Observations\n\n- [fact] Opens at nine. ^opens\n"


def test_a_missing_heading_refuses_and_names_the_flag_that_adds_it(vault) -> None:
    p = _seed(vault)
    before = p.read_bytes()

    with pytest.raises(ValueError, match="HEADING_NOT_FOUND") as raised:
        commands.op_edit_memory(
            vault, path=NOTE_REL, why="record a fact", operation=_section_operation(),
        )

    assert "create_missing=true" in str(raised.value)
    assert p.read_bytes() == before


@pytest.mark.parametrize("heading", ["Observations\n\n## Injected\ntext", ""], ids=["multi-line", "empty"])
def test_a_section_is_never_created_under_a_heading_that_is_not_one_line(vault, heading) -> None:
    p = _seed(vault)
    before = p.read_bytes()

    with pytest.raises(ValueError, match="INVALID_EDIT"):
        commands.op_edit_memory(
            vault, path=NOTE_REL, why="record a fact",
            operation=_section_operation(heading=heading, create_missing=True),
        )

    assert p.read_bytes() == before


def test_heading_mutually_exclusive_with_new_body(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(vault)
    with pytest.raises(edit_module.EditError) as ei:
        edit_module.edit(
            vault, path=NOTE_REL, why="x",
            heading="Overview", new_string="y", new_body="whole new body",
        )
    assert ei.value.code == "INVALID_EDIT"


def test_heading_mutually_exclusive_with_old_string(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(vault)
    with pytest.raises(edit_module.EditError) as ei:
        edit_module.edit(
            vault, path=NOTE_REL, why="x",
            heading="Overview", new_string="y", old_string="Intro line.",
        )
    assert ei.value.code == "INVALID_EDIT"


def test_heading_requires_new_string(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(vault)
    with pytest.raises(edit_module.EditError) as ei:
        edit_module.edit(vault, path=NOTE_REL, why="x", heading="Overview")
    assert ei.value.code == "INVALID_EDIT"


def test_bad_section_position_rejected(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(vault)
    with pytest.raises(edit_module.EditError) as ei:
        edit_module.edit(
            vault, path=NOTE_REL, why="x",
            heading="Overview", section_position="sideways", new_string="y",
        )
    assert ei.value.code == "INVALID_EDIT"


def test_bumps_updated_and_writes_log(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    p = _seed(vault)
    # `temporal.stamp` folds the instant to UTC for storage, so the stamp's date
    # is the UTC day, not the local one. Asserting against `date.today()` failed
    # for every run between UTC midnight and local midnight.
    today = temporal.stamp(temporal.now())[: len("0000-00-00")]
    edit_module.edit(
        vault, path=NOTE_REL, why="section edit auditable",
        heading="Overview", section_position="append", new_string="Logged line.",
    )
    text = _read(p)
    assert f"updated: {today}" in text
    log_md = (vault / "Knowledge Base" / "log.md").read_text(encoding="utf-8")
    assert "section edit auditable" in log_md
    assert "heading-test" in log_md


def test_an_existing_relations_section_is_reused_whatever_its_casing(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The relation parser reads `## relations` as the Relations section, so a
    # create-missing write must append there instead of adding a second heading.
    p = vault / NOTE_REL
    text = BODY.replace("## Connections", "## relations\n\n- part_of [[Alpha]]")
    p.write_text(text, encoding="utf-8")
    find_module.clear_cache()
    edit_module.edit(
        vault, path=NOTE_REL, why="accept a relation", heading="Relations",
        section_position="append", new_string="- supports [[Beta]]",
        create_missing_section=True,
    )
    text = _read(p)
    assert text.lower().count("## relations") == 1
    assert text.index("- part_of [[Alpha]]") < text.index("- supports [[Beta]]")


def test_a_heading_inside_a_code_fence_is_not_a_section(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = vault / NOTE_REL
    p.write_text(
        BODY.replace("## Connections", "```\n## Relations\n```"), encoding="utf-8",
    )
    find_module.clear_cache()
    edit_module.edit(
        vault, path=NOTE_REL, why="accept a relation", heading="Relations",
        section_position="append", new_string="- supports [[Beta]]",
        create_missing_section=True,
    )
    text = _read(p)
    # The fenced example stays untouched; a real section is added after it.
    assert text.count("## Relations") == 2
    assert text.rindex("## Relations") < text.index("- supports [[Beta]]")
    assert text.index("```\n## Relations\n```") < text.rindex("## Relations")


def test_section_edit_keeps_a_shorter_fence_inside_a_longer_fence(vault) -> None:
    """A fenced heading cannot take the edit intended for the visible section."""
    body = (
        "# Page\n\n````markdown\n```\n## Relations\ncode content\n````\n\n"
        "## Relations\n\nvisible content\n"
    )
    changed, _warnings = edit_module.apply_section_edit(
        body, "Relations", "append", "Added content.", vault, create_missing=False,
    )
    assert "## Relations\ncode content\n````" in changed
    assert changed.index("visible content") < changed.index("Added content.")


def test_a_fenced_hash_line_does_not_end_the_section_it_sits_in(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = vault / NOTE_REL
    p.write_text(
        BODY.replace("Intro line.", "Intro line.\n\n```\n# shell comment\n```"),
        encoding="utf-8",
    )
    find_module.clear_cache()
    edit_module.edit(
        vault, path=NOTE_REL, why="extend overview", heading="Overview",
        section_position="append", new_string="Tail line.",
    )
    text = _read(p)
    assert text.index("# shell comment") < text.index("Tail line.") < text.index("## Details")


@pytest.mark.parametrize("target", ["## Field work", "Field work\r\n----------"])
def test_a_mixed_heading_replacement_keeps_the_following_setext_section(vault, target) -> None:
    from evermatter import markdown_regions

    p = _seed(vault)
    prefix = BODY.replace("\n", "\r\n") + "\r\n## Field-work\r\n\r\nFirst section.\r\n\r\n"
    # A Setext heading may follow a fenced block with no blank separator.
    tail = "Keep this\r\n---------\r\n\nA handwritten paragraph with spaces.  \r\n\r\n"
    p.write_bytes((prefix + target + "\r\n\r\n" + "```text\r\nOld.\r\n```\r\n" + tail).encode())

    edit_module.edit(
        vault, path=NOTE_REL, why="revise the observation", heading=target,
        section_position="replace", new_string="Revised section.",
    )

    written = p.read_bytes()
    assert (target + "\r\nRevised section.\r\n\r\n" + tail).encode() in written
    assert b"## Field-work\r\n\r\nFirst section.\r\n\r\n" in written
    assert b"Old." not in written
    assert "Keep this" in [h.title for h in markdown_regions.BlockStructure(written.decode()).headings()]


def test_an_unclosed_replacement_cannot_absorb_the_next_section(vault) -> None:
    p = _seed(vault)
    before = p.read_bytes()
    with pytest.raises(edit_module.EditError) as refused:
        edit_module.edit(
            vault, path=NOTE_REL, why="add a code example", heading="Overview",
            section_position="replace", new_string="```text\nUnclosed example.",
        )
    assert refused.value.code == "INVALID_EDIT"
    assert "leaves a Markdown block open" in refused.value.reason
    assert p.read_bytes() == before


def test_the_advice_of_a_refused_block_works(vault) -> None:
    body = "## Tasks\n\n  - Kept below.\n"
    with pytest.raises(edit_module.EditError) as refused:
        edit_module.apply_section_edit(body, "Tasks", "prepend", "- Call Ana", vault)
    assert "end the new text with a blank line and a line of ordinary text" in refused.value.reason
    written, _ = edit_module.apply_section_edit(body, "Tasks", "prepend", "- Call Ana\n\nMore:", vault)
    assert written.endswith("- Call Ana\n\nMore:\n\n  - Kept below.\n")


@pytest.mark.parametrize("position, text", [("replace", "```text\nUnclosed."), ("prepend", "<!-- Unclosed.")])
def test_an_unclosed_block_cannot_take_in_the_text_below_the_last_section(vault, position, text) -> None:
    body = "## First\n\nHandwritten.\n\n## Last\n\nKept below.\n"
    heading = "Last" if position == "prepend" else "First"
    with pytest.raises(edit_module.EditError) as refused:
        edit_module.apply_section_edit(body, heading, position, text, vault)
    assert "Close the block" in refused.value.reason


@pytest.mark.parametrize("position", ["append", "prepend", "replace"])
def test_a_closed_block_of_html_is_taken_beside_the_next_section(vault, position) -> None:
    body = "## First\n\nHandwritten.\n\n## Last\n\nKept below.\n"
    block = "<details>\nMore.\n</details>"
    changed, _ = edit_module.apply_section_edit(body, "First", position, block, vault)
    again, _ = edit_module.apply_section_edit(changed, "First", "append", "A plain line.", vault)
    assert block in again and again.endswith("\n\n## Last\n\nKept below.\n")


def test_the_refusal_shows_a_title_as_it_can_be_sent(vault) -> None:
    title = r"North\south"
    body = f"# Page\n\n### {title}\n\nOne.\n\n## {title}\n\nTwo.\n"
    with pytest.raises(edit_module.EditError) as refused:
        edit_module.apply_section_edit(body, title, "replace", "Changed.", vault)
    shown = refused.value.reason.split("'")[3]
    changed, _ = edit_module.apply_section_edit(body, shown, "replace", "Changed.", vault)
    assert "One." not in changed and "Two." in changed


def test_a_line_of_spaces_ends_a_block_of_html(vault) -> None:
    body = "# Quay\n \nThe text below.\n"
    text, _ = edit_module.apply_section_edit(body, "Quay", "prepend", "<x>", vault)
    assert text == "# Quay\n<x>\n \nThe text below.\n"


def test_a_heading_given_with_its_level_names_one_of_two_equal_titles(vault) -> None:
    body = "## Status\n\nOverall.\n\n### Status\n\nIn detail.\n"
    changed, _ = edit_module.apply_section_edit(body, "### Status", "replace", "Revised.", vault)
    assert changed == "## Status\n\nOverall.\n\n### Status\nRevised.\n"
    with pytest.raises(edit_module.EditError) as refused:
        edit_module.apply_section_edit(body, "Status", "replace", "Revised.", vault)
    assert "'## Status' (1 of 2), '### Status' (2 of 2). Retry with one of the headings" in refused.value.reason


@pytest.mark.parametrize("heading", ["Details", "details"])
def test_identical_headings_refuse_with_an_actionable_choice(vault, heading) -> None:
    p = _seed(vault)
    p.write_text(BODY + "\n\n## Details\n\nSeparate details.\n", encoding="utf-8")
    before = p.read_bytes()

    with pytest.raises(ValueError, match="AMBIGUOUS_MATCH") as refused:
        commands.op_edit_memory(
            vault, path=NOTE_REL, why="revise the details",
            operation=_section_operation(heading=heading, section_position="replace"),
        )

    message = str(refused.value)
    assert "'## Details' (1 of 2)" in message
    assert "'## Details' (2 of 2)" in message
    assert "replace_string" in message
    assert "nearby text" in message
    assert "missing:" not in message
    assert p.read_bytes() == before


def test_a_restricted_reader_only_gets_visible_titles_in_the_refusal(vault) -> None:
    from test_artifact_census_publication import _withhold_from_external

    from evermatter.governance import egress
    from evermatter.governance.principal import RequestPrincipal, request_scope

    sealed = "Knowledge Base/Notes/Patterns/unreleased-method.md"
    (vault / sealed).parent.mkdir(parents=True, exist_ok=True)
    (vault / sealed).write_text("---\ntype: pattern\n---\n# Unreleased method\n", encoding="utf-8")
    _withhold_from_external(vault, "Notes/Patterns/**")
    title = f"Details [[{sealed.removesuffix('.md')}]]"
    body = f"## {title}\n\nFirst version.\n\n### {title}\n\nSecond version.\n"
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        shown = egress.text_by_view(vault, title)
        assert "unreleased-method" not in shown
        with pytest.raises(edit_module.EditError) as refused:
            edit_module.apply_section_edit(body, shown, "replace", "Updated.", vault)

    assert refused.value.code == "AMBIGUOUS_MATCH"
    assert f"'## {shown}' (1 of 2)" in refused.value.reason
    assert f"'### {shown}' (2 of 2)" in refused.value.reason
    assert "unreleased-method" not in refused.value.reason


def test_an_adopted_relation_goes_to_the_first_of_two_relations_sections(vault) -> None:
    from evermatter import adoption_proposals
    from evermatter.vault import content_hash

    p = _seed(vault)
    p.write_text(BODY + "\n\n## relations\n\n## RELATIONS\n", encoding="utf-8")
    adoption_proposals._apply_relation_edit(
        vault, edit_module, from_path=NOTE_REL, to_path="Notes/Insights/other.md",
        relation_type="supports", why="accept the relation",
        expected_hash=content_hash(p.read_bytes().decode()),
    )

    first, second = p.read_text(encoding="utf-8").split("## relations", 1)[1].split("## RELATIONS")
    assert "- supports [[" in first and "supports" not in second


def test_an_adopted_relation_gets_a_section_that_the_relation_reader_reads(vault) -> None:
    body = "Relations\n---------\n\n- supports [[Alpha]]\n"
    written, _ = edit_module.apply_section_edit(
        body, "Relations", "append", "- supports [[Beta]]", vault, fixed_heading=True, create_missing=True)
    assert written.startswith(body) and "\n## Relations\n\n- supports [[" in written


def test_a_queued_relation_goes_to_the_first_of_two_relations_sections(vault) -> None:
    from test_relation_queue import _seed as seed_queue

    from evermatter import epistemic_graph, relation_queue

    seed_queue(vault)
    rel_path = "Knowledge Base/Notes/Insights/alpha.md"
    p = vault / rel_path
    p.write_text(
        p.read_text(encoding="utf-8") + "\n## relations\n\n## RELATIONS\n",
        encoding="utf-8",
    )
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    queue = relation_queue.build_queue(vault)
    group = next(group for group in queue["groups"] if group["path"] == rel_path)
    item = next(item for item in group["items"] if item["to"].endswith("/beta.md"))
    relation = item["options"][0]["key"]
    commands.op_connect_memory(
        vault, operation="accept-relation", path=rel_path, ref=item["ref"],
        expected_hash=group["content_hash"], expected_fingerprint=item["fingerprint"],
        requested_relation=relation, why="accept the relation",
    )

    first, second = p.read_text(encoding="utf-8").split("## relations", 1)[1].split("## RELATIONS")
    assert f"- {relation} [[" in first and "[[" not in second


@pytest.mark.parametrize("text, below", [
    ("- Call Ana", "Buy the paint."),
    ("Call Ana.", "---\n\nBuy the paint."),
    ("Call Ana.", "    paint --blue"),
    ("> Call Ana", "> Buy the paint."),
    ("Call Ana.", "[shop]: https://shop.example\n\nSee [shop]."),
], ids=["list", "rule", "code", "quote", "definition"])
def test_a_blank_line_keeps_new_text_apart_from_the_text_below(vault, text, below) -> None:
    body = f"## Tasks\n\n{below}\n"
    written, _ = edit_module.apply_section_edit(body.replace("\n\n", "\n", 1), "Tasks", "prepend", text, vault)
    assert written == f"## Tasks\n{text}\n\n{below}\n"


@pytest.mark.parametrize("text, below", [
    ("- Call Ana", "- Buy the paint."), ("1. Call Ana", "2. Buy the paint."),
    ("Call Ana.", "- Buy the paint."), ("Call Ana.", "## Shops"),
], ids=["bullets", "numbers", "text-above-list", "next-heading"])
def test_new_text_that_changes_no_block_below_gets_no_extra_line(vault, text, below) -> None:
    written, _ = edit_module.apply_section_edit(f"## Tasks\n{below}\n", "Tasks", "prepend", text, vault)
    assert written == f"## Tasks\n{text}\n{below}\n"


def test_a_list_that_would_take_in_an_indented_heading_is_refused(vault) -> None:
    with pytest.raises(edit_module.EditError) as refused:
        edit_module.apply_section_edit("## Tasks\n\n  ## Shops\n", "Tasks", "append", "- Call Ana", vault)
    assert "line of ordinary text" in refused.value.reason
