"""set_take: fill a `[take: ]` opinion row by its natural leading text.

Filling blank `[take: ]` rows in an ever-living taste note is the single most
repeated edit. Doing it through surgical `edit` means the caller must first
fetch the whole (~tens-of-KB) note just to copy an exact byte-match string —
a big *client-token* read for a one-line write. But the server already has the
file on disk for free. So `set_take` does the locating server-side: give it the
row's natural leading text (`row_key`, e.g. "Whiplash (2014)") and it finds the
one fillable row, then delegates to `edit`'s surgical core — inheriting
atomicity, the `updated:` bump, the single log entry, and embedding re-sync.

Markdown stays the single source of truth: no row IDs, no sidecar. `row_key` is
matched against the text already in the row.

The `[take:` field is the only film/opinion-specific piece (see FIELD / the
regexes below); a future `set_field(field=...)` would parametrize it.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path

from . import edit as edit_module
from .edit import EditError, load_editable
from .governance import egress
from .vault import _mask_code_spans

FIELD = "take"
# An empty placeholder: `[take: ]` or `[take:]`.
_FIELD_EMPTY_RE = re.compile(rf"\[{FIELD}:\s*\]")
# Markdown list item (allowing leading indent + `-` or `*` bullet).
_LIST_ITEM_RE = re.compile(r"^\s*[-*]\s")


@dataclass
class SetTakeResult:
    path: str            # vault-relative, with .md
    row: str             # the row after filling (for caller confirmation)
    warnings: list[str]
    semantic: dict | None = None

    def as_dict(self) -> dict:
        value = {"path": self.path, "row": self.row, "warnings": self.warnings}
        if self.semantic is not None:
            value["semantic"] = self.semantic
        return value


@dataclass
class SetTakeValidation:
    path: str
    row: str
    validate_only: bool
    mode: str
    match_count: int
    matches: list[str]
    semantic: dict | None = None

    def as_dict(self) -> dict:
        value = {
            "path": self.path,
            "row": self.row,
            "validate_only": self.validate_only,
            "mode": self.mode,
            "match_count": self.match_count,
            "matches": self.matches,
        }
        if self.semantic is not None:
            value["semantic"] = self.semantic
        return value


@dataclass
class SetTakeError(Exception):
    code: str
    candidates: list[str]  # matched rows when AMBIGUOUS_ROW; else []
    reason: str
    missing: tuple[str, ...] = ()  # the arguments that the refusal is about, as `EditError.missing`

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "candidates": self.candidates,
            "reason": self.reason,
        }


def _normalize(s: str) -> str:
    """Fold for comparison only: lowercase, em/en-dash → hyphen, collapse space."""
    s = s.lower().replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", " ", s).strip()


def _find_field(line: str) -> tuple[int, int, str] | None:
    """The start, end and trimmed value of the first take field."""
    opener = f"[{FIELD}:"
    start = line.find(opener)
    if start == -1:
        return None
    value_start = start + len(opener)
    end = line.find("]", value_start)
    if end == -1:
        return None
    return start, end + 1, line[value_start:end].strip()


def _value(line: str, start: int, end: int) -> str:
    """The trimmed value of the take field at `start`."""
    return line[start + len(f"[{FIELD}:"):end - 1].strip()


def set_take(
    vault_root: Path,
    *,
    path: str,
    row_key: str,
    take: str,
    why: str,
    overwrite: bool = False,
    expected_hash: str | None = None,
    validate_only: bool = False,
    today: dt.date | None = None,
    semantic_transition_token: str | None = None,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
) -> SetTakeResult | SetTakeValidation:
    """Fill the `[take: ]` of the unique row whose item text matches `row_key`.

    By default only fills an EMPTY `[take: ]`; pass `overwrite=True` to replace
    a filled one. Raises ROW_NOT_FOUND (no fillable match), AMBIGUOUS_ROW
    (matches more than one — candidates listed), or any `edit` error
    (INVALID_EDIT for Sources/Evidence, NOT_FOUND, ALREADY_SUPERSEDED, …).
    """
    if not row_key or not row_key.strip():
        raise SetTakeError(code="INVALID_ARG", candidates=[], reason="row_key is empty")
    if not take or not take.strip():
        raise SetTakeError(code="INVALID_ARG", candidates=[], reason="take is empty")

    # Read + guard server-side (caller doesn't re-send the body).
    try:
        editable = load_editable(vault_root, path, expected_hash=expected_hash)
    except EditError as e:
        raise SetTakeError(code=e.code, candidates=[], reason=e.reason) from e

    body = editable.body
    masked = _mask_code_spans(body)
    key_norm = _normalize(row_key)

    lines = body.split("\n")
    masked_lines = masked.split("\n")

    # candidates: (original_line, field_start, field_end) for list items carrying a
    # take field (outside code) whose pre-field head matches row_key.
    rows: list[tuple[str, int, int]] = []
    for line, mline in zip(lines, masked_lines, strict=True):
        if not _LIST_ITEM_RE.match(line):
            continue
        visible_field = _find_field(mline)
        if visible_field is None:
            continue
        rows.append((line, *visible_field[:2]))  # the mask preserves offsets
    # A restricted caller finds a row by the text that it reads, so no key confirms a letter of a hidden name.
    by_view = egress.stored_values_by_view(vault_root)
    heads = [line[:start] for line, start, _ in rows]
    candidates = [
        row for row, head in zip(rows, heads if by_view is None else by_view(heads), strict=True)
        if key_norm in _normalize(head)
    ]

    fillable = candidates if overwrite else [row for row in candidates if not _value(*row)]

    if not fillable:
        filled = [row for row in candidates if _value(*row)]
        if filled and not overwrite:
            reason = (
                f"no UNFILLED `[{FIELD}: ]` row matching '{row_key}' in "
                f"{editable.rel_path}; {len(filled)} matching row(s) already have "
                "a take — pass overwrite=True to replace."
            )
        else:
            reason = (
                f"no `[{FIELD}: ]` row whose item text matches '{row_key}' in "
                f"{editable.rel_path}."
            )
        # A row that has its take was named right: that refusal is about `overwrite`.
        raise SetTakeError(code="ROW_NOT_FOUND", candidates=[], reason=reason, missing=() if filled else ("row_key",))

    if len(fillable) > 1:
        raise SetTakeError(
            code="AMBIGUOUS_ROW",
            candidates=[c[0] for c in fillable],
            reason=(
                f"row_key '{row_key}' matches {len(fillable)} fillable rows in "
                f"{editable.rel_path}; refine it. Candidates listed."
            ),
            missing=("row_key",),
        )

    target_line, start, end = fillable[0]
    new_line = f"{target_line[:start]}[{FIELD}: {take.strip()}]{target_line[end:]}"

    # Delegate the actual write to edit's surgical core. `target_line` is unique
    # among take-rows matching row_key (else AMBIGUOUS_ROW above); edit's own
    # count check is the backstop.
    try:
        result = edit_module.edit(
            vault_root,
            path=path,
            why=why,
            old_string=target_line,
            stored_old_string=True,
            new_string=new_line,
            expected_hash=expected_hash,
            validate_only=validate_only,
            today=today,
            semantic_transition_token=semantic_transition_token,
            relation_disposition=relation_disposition,
            relation_review_hash=relation_review_hash,
            relation_review_reason=relation_review_reason,
        )
    except EditError as e:
        raise SetTakeError(code=e.code, candidates=[], reason=e.reason) from e

    if isinstance(result, edit_module.EditValidation):
        return SetTakeValidation(
            path=result.path,
            row=new_line,
            validate_only=True,
            mode=result.mode,
            match_count=result.match_count,
            matches=result.matches,
            semantic=result.semantic,
        )
    return SetTakeResult(
        path=result.path,
        row=new_line,
        warnings=result.warnings,
        semantic=result.semantic,
    )
