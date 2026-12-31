"""The page that Python's own writers make of an edit that names a part of the page, for the audit of the save core.

`save_audit_pages` says how such a page is made and what a rule may leave open. Here stand the edits of `edit_note` other
than the one that replaces words. Each function calls the writer's own, and states only what the writer takes from elsewhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import edit, markdown_relations, save_state_fields_note, set_frontmatter_field, vault
from .save_audit_pages import (
    PYTHON_REFUSES,
    Clock,
    JudgeLink,
    Page,
    Unsettled,
    Wrong,
    marked,
    refuse_marks,
    with_text,
)


def with_tags_set(before: Page, now: Page, args: Mapping[str, Any], clock: Clock) -> tuple[str, str]:
    """The page ``before`` with the tags of the request as its whole list, and the key of its header that this changes."""
    if not isinstance(tags := args.get("tags"), list):
        raise Unsettled("request_form")
    header = edit._set_or_append(_header(before), "updated", clock.stamp(now, "updated", before))
    return vault.render_frontmatter_document(edit.with_tags(header, edit._clean_tags(tags)), before.below.rstrip() + "\n"), "tags"


def with_field_set(
    before: Page, now: Page, args: Mapping[str, Any], clock: Clock, root: Path, left: list[str],
) -> tuple[str, str]:
    """The page ``before`` with the one field of the request, and that field. The text keeps every blank line."""
    if not isinstance(fields := args.get("fields"), Mapping):
        raise Unsettled("request_form")
    if len(fields) != 1:
        raise Wrong(PYTHON_REFUSES)
    (field, value), = fields.items()
    try:
        set_frontmatter_field.require_writable_field(field)
    except set_frontmatter_field.SetFrontmatterError:
        raise Wrong(PYTHON_REFUSES) from None
    if field in save_state_fields_note.name_fields():
        left.append("claimed_names")  # Python refuses a name that another page had then
    elif field.strip().casefold() in save_state_fields_note.kept(root):
        raise Unsettled("field_worked_out")  # its value comes from the vault, or Python holds it against other pages
    header = set_frontmatter_field.with_field(_header(before), field, value, clock.stamp(now, "updated", before))
    page = vault.render_frontmatter_document(header, before.below)
    if field not in (values := vault.parse_frontmatter(page)[0]) or values[field] != value:
        raise Unsettled("field_form")  # Python refuses a page whose header it cannot read
    return page, field


def with_section_changed(
    before: Page, now: Page, args: Mapping[str, Any], heading: str, new: str, clock: Clock, judge: JudgeLink,
) -> tuple[Page, list[str]]:
    """The page ``before`` with the ``new`` words in the section under ``heading``, and what ``judge`` says of their links."""
    refuse_marks(before.below, heading, new)
    lines = before.below.split("\n")
    if any("[[" in title for title in (heading, *(title for _, _, title in markdown_relations.iter_headings(lines)))):
        raise Unsettled("matched_by_title")  # a caller may read the page of a link by its title
    try:
        text = edit.place_in_section(
            before.below, heading, args.get("position") or "append", new, marked, create_missing=bool(args.get("create_missing")))
    except edit.EditError:
        raise Wrong(PYTHON_REFUSES) from None
    return with_text(before, now, text, clock, judge)


def _header(before: Page) -> str:
    """The header of a page whose edit needs one."""
    if before.header is None:
        raise Wrong(PYTHON_REFUSES)
    return before.header
