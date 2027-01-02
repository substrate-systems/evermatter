"""The `edit` MCP tool: lightweight in-place edit of a page.

For tweaks — typo fixes, sentence additions, tag corrections — without
going through full supersession via `replace`. Heavy rewrites still
belong in `replace`; this is for the trivial cases where creating a
whole superseded-link chain would be silly.

What it touches:
- The page body (if `new_body` provided)
- The `tags:` frontmatter field (if `tags` provided)
- The `updated:` frontmatter field (always — bumped to the write instant)

What it leaves alone:
- All other frontmatter fields (type, project, status, sources, etc.).
  If you need to change those, that's a `replace`.

Refuses:
- Sources/ and Evidence/ paths (rule 2: append-only).
- Metadata edits on pages without frontmatter (won't synthesize a frontmatter
  block); body-only edits preserve ordinary Markdown as-is.
- Pages already marked `status: superseded` (don't edit history; supersede
  the new page instead).

No type allowlist: any page outside Sources/Evidence with frontmatter is
editable. The KB taxonomy grows over time (`identity`, future types) and
gating editability on a closed type set creates needless friction.
Append-only paths and supersession status are the real safety.

Every edit appends a log entry naming `why` — so changes remain auditable
even though they didn't create a new file.
"""

from __future__ import annotations

import bisect
import datetime as dt
import functools
import logging
import operator
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from . import (
    capabilities,
    corpus_aware,
    indexes,
    lifecycle_statuses,
    markdown_regions,
    markdown_relations,
    page_ids,
    reserved_paths,
    semantic_contract,
    semantic_writes,
    tag_variants,
    temporal,
    unit_references,
)
from . import find as find_module
from .cli_ops import OpError
from .kbdir import (
    holds_managed_path,
    kb_page_target,
    managed_join,
    managed_relative,
    managed_root_label,
    managed_split,
    resolve_stored_page_target,
)
from .mutation_timings import MutationTimings, write_timings_enabled
from .vault import _FM_PATTERN as _VAULT_FM_PATTERN
from .vault import (
    DirectoryCensusGuard,
    PathGuard,
    PlannedWrite,
    VaultPathError,
    WikilinkResolver,
    admit_write_target,
    content_hash,
    document_newline,
    escape_wikilinks_for_log,
    excluded_path,
    in_append_only_tree,
    is_casing_only_rewrite,
    kb_root,
    log_failed_write,
    markdown_lf,
    normalize_body_wikilinks,
    plan_log_writes,
    read_guarded_text,
    relative_posix,
    render_frontmatter_document,
    render_title_links,
    rewritable_link_ranges,
    writer_link_visibility,
    yaml_flow_list,
)

log = logging.getLogger(__name__)


@dataclass
class EditResult:
    path: str  # vault-relative, with .md
    warnings: list[str]
    semantic: dict | None = None
    timings: dict | None = None  # only under EVERMATTER_WRITE_TIMINGS
    broken_links: dict | None = None  # see CommitEditResult.broken_links

    def as_dict(self) -> dict:
        value = {"path": self.path, "warnings": self.warnings}
        if self.semantic is not None:
            value["semantic"] = self.semantic
        if self.timings is not None:
            value["timings"] = self.timings
        if self.broken_links is not None:
            value.update(self.broken_links)
        return value


@dataclass
class EditValidation:
    """Preview returned by `edit(validate_only=True)` — no write performed."""

    path: str            # vault-relative, with .md
    validate_only: bool  # always True
    mode: str            # selected edit mode
    match_count: int     # occurrences of old_string for surgical edits
    matches: list[str]   # matching lines for surgical edits (capped)
    semantic: dict | None = None
    #: The refusal the commit gives this match (`match_refusal`); the preview reports it beside the count.
    refusal: EditError | None = None
    broken_links: dict | None = None  # the links the commit's retirements would break


    def as_dict(self) -> dict:
        value = {
            "path": self.path,
            "validate_only": self.validate_only,
            "mode": self.mode,
            "match_count": self.match_count,
            "matches": self.matches,
        }
        if self.semantic is not None:
            value["semantic"] = self.semantic
        if self.refusal is not None:
            value["refusal"] = self.refusal.as_dict()
        if self.broken_links is not None:
            value.update(self.broken_links)
        return value


#: The refusal for an edit sent without its reason, shared by every edit writer that audits one.
WHY_REQUIRED = "`why` must be one sentence on what the edit changes and why; edits without a rationale aren't auditable"


@dataclass
class EditError(Exception):
    code: str
    missing: list[str]
    reason: str

    def as_dict(self) -> dict:
        return {"code": self.code, "missing": self.missing, "reason": self.reason}


def _resolve_date_iso(
    semantic_transition_token: str | None, now: dt.date | dt.datetime
) -> str:
    """The `updated:` stamp to write, honouring a reviewed token when given.

    Thin `EditError`-flavored wrapper around the shared
    `semantic_writes.resolve_reviewed_date_iso` — every existing-page writer
    (`edit`, `multi_edit`, `set_frontmatter_field`, `create_file`'s
    overwrite-by-token path) shares that decision and only differs in which
    domain error it converts a refusal into. See its docstring for the full
    no-token/reviewed/expired/skewed/unreviewable breakdown.
    """
    try:
        return semantic_writes.resolve_reviewed_date_iso(semantic_transition_token, now)
    except semantic_writes.SemanticWriteError as error:
        raise EditError(error.code, [], error.reason) from error


@semantic_contract.share_writer_disk_census()
def edit(
    vault_root: Path,
    *,
    path: str,
    why: str,
    new_body: str | None = None,
    tags: list[str] | None = None,
    old_string: str | None = None,
    new_string: str | None = None,
    replace_all: bool = False,
    heading: str | None = None,
    section_position: str = "append",
    expected_hash: str | None = None,
    validate_only: bool = False,
    create_missing_section: bool = False,
    fixed_section_heading: bool = False,
    today: dt.date | None = None,
    semantic_transition_token: str | None = None,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
    read_dependency_guards: tuple[PathGuard | DirectoryCensusGuard, ...] = (),
    retire_units: tuple[str, ...] = (),
    accepted_relation: tuple[str, str] | None = None,
    stored_old_string: bool = False,
) -> EditResult | EditValidation:
    """Edit an existing page in place. Frontmatter pages bump `updated:`.

    Four (composable) modes:
    - `new_body` — replace the whole body. The heavyweight mode.
    - `tags` — replace the `tags:` frontmatter list.
    - `old_string`/`new_string` — **surgical** string-replace inside the body.
      Token-cheap: the caller sends only the changed snippet instead of the
      whole body. By default `old_string` must occur exactly once (an
      ambiguous match is an error so you never edit the wrong row); pass
      `replace_all=True` to replace every occurrence. Surgical mode cannot be
      combined with `new_body` (they both rewrite the body), but may be paired
      with `tags`.
    - `heading` + `section_position` — **section-targeted**. Locate the
      `## Heading` (or its bare text), take its section (from the heading line
      to the next heading of equal-or-higher level, or EOF), and
      replace/prepend/append `new_string` within it. Token-cheap: you don't
      re-send the page or quote the exact snippet. Mutually exclusive with
      `new_body`/`old_string`; may be paired with `tags`.

    `why` is required — it lands in the log entry so the change is auditable.

    `accepted_relation` is internal: only the relation queue's accept step sets it, as the
    review of the one weak relation it writes; no wire parameter reaches it.
    """
    missing: list[str] = []
    reasons: list[str] = []

    surgical = old_string is not None
    # A refusal names each field as the typed tool that serves the call spells it (`old_text` for `old_string`).
    from .capabilities import active_field as _f
    heading_mode = heading is not None

    if heading_mode and new_body is not None:
        missing.append("heading/new_body")
        reasons.append(
            f"section mode (`{_f('heading')}`) and whole-body mode (`{_f('new_body')}`) both rewrite "
            "the body — supply one or the other, not both"
        )
    if heading_mode and surgical:
        missing.append("heading/old_string")
        reasons.append(
            f"section mode (`{_f('heading')}`) and surgical mode (`{_f('old_string')}`) are mutually "
            "exclusive — supply one or the other"
        )
    if heading_mode and new_string is None:
        missing.append("new_string")
        reasons.append(f"`{_f('new_string')}` (the section content) is required in heading mode")
    if heading_mode and section_position not in ("replace", "prepend", "append"):
        missing.append("section_position")
        reasons.append(
            f"{_f('section_position')} must be replace|prepend|append, got {section_position!r}"
        )

    if surgical and new_body is not None:
        missing.append("old_string/new_body")
        reasons.append(
            f"surgical mode (`{_f('old_string')}`) and whole-body mode (`{_f('new_body')}`) both "
            "rewrite the body — supply one or the other, not both"
        )
    if surgical and new_string is None:
        missing.append("new_string")
        reasons.append(f"`{_f('new_string')}` is required when `{_f('old_string')}` is given")
    if surgical and new_string is not None and new_string == old_string:
        missing.append("new_string")
        reasons.append(f"`{_f('new_string')}` equals `{_f('old_string')}` — that's a no-op edit")
    if not surgical and not heading_mode and new_string is not None:
        missing.append("old_string")
        reasons.append(f"`{_f('new_string')}` given without `{_f('old_string')}` — nothing to match")
    if new_body is None and tags is None and not surgical and not heading_mode:
        missing.append("new_body, tags, heading, or old_string")
        reasons.append(
            f"must supply at least one of `{_f('new_body')}`, `{_f('tags')}`, `{_f('heading')}`, or "
            f"`{_f('old_string')}`/`{_f('new_string')}`; otherwise there's nothing to edit"
        )
    if not why or not why.strip():
        missing.append("why")
        reasons.append(WHY_REQUIRED)
    if missing:
        raise EditError(
            code="INVALID_EDIT", missing=missing, reason="; ".join(reasons)
        )

    now = today or temporal.now()
    date_iso = _resolve_date_iso(semantic_transition_token, now)

    editable = load_editable(
        vault_root,
        path,
        expected_hash=expected_hash,
        allow_frontmatterless=tags is None,
    )
    abs_path = editable.abs_path
    rel_path = editable.rel_path
    if not validate_only:
        from .write_intake_bound_target import remember_hash

        remember_hash(vault_root, rel_path, editable.raw_hash)
    raw_frontmatter = _FM_PATTERN.match(editable.raw_text) if heading_mode and editable.has_frontmatter else None
    newline = document_newline(editable.raw_text) if heading_mode else "\n"
    fm_text = raw_frontmatter[1] if raw_frontmatter is not None else editable.fm_text
    body = editable.body

    # Frontmatter-backed pages keep the server-owned timestamp contract.
    if editable.has_frontmatter:
        fm_text = _set_or_append(fm_text, "updated", date_iso, newline=newline)

    # Patch tags: if provided.
    tag_warnings: list[str] = []
    if tags is not None:
        tags_clean = _clean_tags(tags)
        tag_warnings = tag_variants.advise_authored(vault_root, tags_clean)
        fm_text = with_tags(fm_text, tags_clean, newline=newline)

    # Resolve the new body across the three modes.
    body_warnings: list[str] = []
    body_changed = False
    validation_mode = (
        "surgical"
        if surgical
        else "section"
        if heading_mode
        else "body"
        if new_body is not None
        else "tags"
    )
    match_count = 0
    matches: list[str] = []

    if surgical:
        # old_string/new_string are not None here (validated above).
        # One snapshot serves the preview count and the replace, built when first needed.
        # A preview counts without the corpus; a save has it brought forward first.
        snapshot = functools.cache(lambda: (
            find_module.writer_resolver_snapshot if validate_only else semantic_contract.save_resolver
        )(vault_root))
        if validate_only:
            # Preview only — report the count (don't raise on 0 or >1; seeing
            # the count is the whole point) and write nothing.
            found = match_old_string(
                body,
                old_string,  # type: ignore[arg-type]
                vault_root,
                snapshot,
                stored=stored_old_string,
            )
            match_count = found.count
            matches = (
                _match_contexts(body, old_string)  # type: ignore[arg-type]
                if found.shown_ranges is None
                else _lines_of(found.shown, found.shown_ranges)
            )
            from .governance import egress

            matches = egress.page_lines_by_view(vault_root, rel_path, matches)
            refusal = match_refusal(found, replace_all, rel_path=rel_path)  # type: ignore[arg-type]
            if refusal is not None:
                return EditValidation(
                    path=rel_path,
                    validate_only=True,
                    mode=validation_mode,
                    match_count=match_count,
                    matches=matches,
                    refusal=refusal,
                )
        new_body_final, body_warnings = apply_surgical_replace(
            body,
            old_string,  # type: ignore[arg-type]
            new_string,  # type: ignore[arg-type]
            replace_all,
            vault_root,
            rel_path=rel_path,
            resolver_of=snapshot,
            stored_old_string=stored_old_string,
        )
        body_changed = True
    elif heading_mode:
        # new_string is not None here (validated above).
        new_body_final, body_warnings = apply_section_edit(
            raw_frontmatter[2] if raw_frontmatter is not None else editable.raw_text,
            heading,  # type: ignore[arg-type]
            section_position,
            new_string,  # type: ignore[arg-type]
            vault_root,
            rel_path=rel_path,
            resolver_of=lambda: semantic_contract.save_resolver(vault_root),
            create_missing=create_missing_section,
            fixed_heading=fixed_section_heading,
            newline=newline,
        )
        body_changed = True
    elif new_body is not None:
        # Normalize wikilinks to canonical full form. Existing body is left
        # alone to preserve user-intended legacy forms in untouched files.
        new_body_final, body_warnings = normalize_body_wikilinks(
            new_body, vault_root, resolver=semantic_contract.save_resolver(vault_root)
        )
        body_changed = True
    else:
        new_body_final = body

    if heading_mode:
        if raw_frontmatter is None:
            new_text = new_body_final
        else:
            new_text = _render_raw_frontmatter(raw_frontmatter, fm_text, new_body_final, newline)
    else:
        new_text = render_editable(editable, new_body_final, fm_text)

    if validate_only:
        try:
            preview = semantic_writes.preflight_existing(
                vault_root,
                path=rel_path,
                after_source=new_text,
                operation="edit",
                expected_before_hash=editable.raw_hash,
                transition_token=semantic_transition_token,
                relation_disposition=relation_disposition,
                relation_review_hash=relation_review_hash,
                relation_review_reason=relation_review_reason,
                stamp=date_iso,
                validate_only=True,
                retire_units=retire_units,
                accepted_relation=accepted_relation,
            )
        except semantic_writes.SemanticWriteError as error:
            raise EditError(error.code, list(error.missing), error.reason) from error
        return EditValidation(
            path=rel_path,
            validate_only=True,
            mode=validation_mode,
            match_count=match_count,
            matches=matches,
            semantic=preview.as_dict(),
            broken_links=unit_references.retired_links_report(
                vault_root, rel_path, preview.before.document, preview.after.document,
                retired=retire_units, after_source=preview.after_source, planned=True,
            ) if retire_units else None,
        )

    changed: list[str] = []
    if body_changed:
        if surgical:
            changed.append("body (surgical)")
        elif heading_mode:
            changed.append(f"body (section: {heading})")
        else:
            changed.append("body")
    if tags is not None:
        changed.append("tags")

    committed = commit_edit(
        vault_root,
        abs_path=abs_path,
        rel_path=rel_path,
        new_text=new_text,
        date_iso=date_iso,
        why=why,
        changed=changed,
        extra_warnings=body_warnings + tag_warnings,
        expected_before_hash=editable.raw_hash,
        semantic_transition_token=semantic_transition_token,
        relation_disposition=relation_disposition,
        relation_review_hash=relation_review_hash,
        relation_review_reason=relation_review_reason,
        read_dependency_guards=read_dependency_guards,
        retire_units=retire_units,
        accepted_relation=accepted_relation,
    )
    return EditResult(
        path=rel_path,
        warnings=committed.warnings,
        semantic=committed.semantic,
        timings=committed.timings,
        broken_links=committed.broken_links,
    )


def revert(
    vault_root: Path,
    *,
    path: str,
    why: str,
    revision: str,
    expected_hash: str | None = None,
    validate_only: bool = False,
    today: dt.date | None = None,
    semantic_transition_token: str | None = None,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
    retire_units: tuple[str, ...] = (),
) -> EditResult | EditValidation:
    """Put a page back as it stood before one of its recorded changes: body and frontmatter, in one governed write.

    `revision` is a `version` from `read_page` part history. Each revision keeps the page as it was before that change
    (`prior.source`), so the revert restores exactly the text the history shows. Only `updated` is stamped anew; the
    write records its own revision, so a revert can itself be reverted.
    """
    if not why or not why.strip():
        raise EditError(code="INVALID_EDIT", missing=["why"], reason=WHY_REQUIRED)
    from . import compiled_history

    date_iso = _resolve_date_iso(semantic_transition_token, today or temporal.now())
    editable = load_editable(vault_root, path, expected_hash=expected_hash, allow_frontmatterless=True)
    kept = compiled_history.revision(vault_root, path=editable.rel_path, version=revision)
    if kept is None:
        raise EditError(
            code="UNKNOWN_REVISION",
            missing=["revision"],
            reason=(
                f"{editable.rel_path} keeps no revision {revision!r}. Read the page with part history and pass "
                "the `version` of the revision to restore."
            ),
        )
    prior = kept["prior"]["source"].replace("\r\n", "\n").replace("\r", "\n")
    fm_match = _FM_PATTERN.match(prior)
    if fm_match is None:
        new_text = prior.rstrip() + "\n"
    else:
        new_text = render_frontmatter_document(
            _set_or_append(fm_match.group(1), "updated", date_iso), fm_match.group(2).rstrip() + "\n", newline="\n",
        )
    if new_text == editable.original_text:
        raise EditError(
            code="INVALID_EDIT", missing=["revision"],
            reason=f"{editable.rel_path} already reads as revision {revision!r}; there is nothing to revert.",
        )
    review = {
        "transition_token": semantic_transition_token, "relation_disposition": relation_disposition,
        "relation_review_hash": relation_review_hash, "relation_review_reason": relation_review_reason,
    }
    if validate_only:
        try:
            preview = semantic_writes.preflight_existing(
                vault_root, path=editable.rel_path, after_source=new_text, operation="edit",
                expected_before_hash=editable.raw_hash, stamp=date_iso, validate_only=True, retire_units=retire_units, **review,
            )
        except semantic_writes.SemanticWriteError as error:
            raise EditError(error.code, list(error.missing), error.reason) from error
        return EditValidation(
            path=editable.rel_path, validate_only=True, mode="revert", match_count=0, matches=[],
            semantic=preview.as_dict(),
            broken_links=unit_references.retired_links_report(
                vault_root, editable.rel_path, preview.before.document, preview.after.document,
                retired=retire_units, after_source=preview.after_source, planned=True,
            ) if retire_units else None,
        )
    from .write_intake_bound_target import remember_hash

    remember_hash(vault_root, editable.rel_path, editable.raw_hash)
    committed = commit_edit(
        vault_root,
        abs_path=editable.abs_path,
        rel_path=editable.rel_path,
        new_text=new_text,
        date_iso=date_iso,
        why=why,
        changed=[f"page (reverted to before {revision})"],
        extra_warnings=[],
        expected_before_hash=editable.raw_hash,
        semantic_transition_token=semantic_transition_token,
        relation_disposition=relation_disposition,
        relation_review_hash=relation_review_hash,
        relation_review_reason=relation_review_reason,
        retire_units=retire_units,
    )
    return EditResult(
        path=editable.rel_path,
        warnings=committed.warnings,
        semantic=committed.semantic,
        timings=committed.timings,
        broken_links=committed.broken_links,
    )


# ---------------- path resolution ----------------


def _existing_page_outside_kb(vault_root: Path, given: str) -> str | None:
    """The vault-relative path of a real file inside the vault but beyond the managed root.

    Returns `None` for anything else. `_missing_page_error` uses it to choose
    between its two refusals. It confirms nothing that `get_page` does not
    already show, and it never accepts a path that leaves the vault. Like
    `_resolve`, it adds `.md` only when the text lacks it.
    """
    # Read the text exactly as typed: `kb_page_target` and `kb_page_relative_form`
    # prepend the managed root, which would hide what this function asks, namely
    # whether the caller named something outside it.
    page = given.strip().replace("\\", "/").lstrip("/")
    if managed_split(page) is not None:
        # The caller already addressed the managed root, so a miss there is a plain miss.
        return None
    if not page.endswith(".md"):
        page += ".md"
    try:
        vault = vault_root.resolve()
        real = (vault / page).resolve()
        inside_vault = real.is_relative_to(vault)
        under_root = real.is_relative_to(kb_root(vault_root).resolve())
        # `real` is the link target, so a symlink is judged by what it points at.
        found = inside_vault and not under_root and real.is_file() and not excluded_path(vault_root, page)
        return page if found else None
    except (ValueError, OSError):
        return None


def _write_target_withheld(vault_root: Path, rel: str) -> bool:
    from .governance import egress

    return egress.write_target_withheld(vault_root, rel)


def _missing_page_error(vault_root: Path, path: str, rel: str) -> EditError:
    """Distinguish a missing governed page from a real page outside the governed root."""
    outside = _existing_page_outside_kb(vault_root, path)
    if outside is not None:
        return EditError(
            code="OUTSIDE_GOVERNED_ROOT",
            missing=["path"],
            reason=(
                f"{outside} is a page in the vault, but it lies beyond the managed root "
                f"{managed_root_label()}, and governed edits apply only inside that root. "
                f"Move the page into {managed_root_label()} or refer to it by its location there."
            ),
        )
    return EditError(code="NOT_FOUND", missing=["path"], reason=f"file does not exist: {rel}")


def admitted_target(vault_root: Path, path: str) -> str:
    """The vault path an edit of `path` writes, after the edit's own write admission and missing-page check.

    A caller that must refuse before it reads the page, as a guarded write does before a replay, runs this.
    """
    return _resolve(vault_root, path)[1]


def _resolve(vault_root: Path, path: str) -> tuple[Path, str, bool]:
    """The file and vault-relative path that `path` names, and whether that path is a spelling found on disk.

    A spelling found on disk is opened as it is. Any other path opens as every door opens one, by its NFKC
    form, so an edit answers a path as `read_memory` does.
    """
    if not path or not path.strip():
        raise EditError(code="INVALID_PATH", missing=["path"], reason="path is empty")
    # Shared with `replace._resolve_kb_path` and the hosted protected-tree
    # guard. See `kbdir.kb_relative_form` for why this must not be inlined.
    candidate, rel = kb_page_target(vault_root, path)
    classification = reserved_paths.classify_logical(rel)
    if classification.invalid_code == "UNSAFE_NAME":
        raise EditError(code=classification.invalid_code, missing=["path"], reason=classification.reason)
    try:
        stored = resolve_stored_page_target(vault_root, rel)
        if stored is not None:
            # The store returned the page under its own key, so open that key as found.
            return *stored, True
        admit_write_target(vault_root, rel)
    except VaultPathError as refusal:
        if refusal.code == "NOT_FOUND":
            raise _missing_page_error(vault_root, path, rel) from None
        raise EditError(code=refusal.code, missing=[], reason=refusal.reason) from None
    # The page may be stored under a spelling that NFKC changes: a full-width bracket, or a
    # decomposed accent copied from a Mac, which a byte-exact filesystem (Linux ext4) keeps as
    # a different name from the composed one. Open the name found on disk, as `get_page` does,
    # so the edit lands in that file and never in a twin. A collision between two spellings
    # is refused even when the NFKC spelling exists, so reads and writes agree on the path.
    physical, refusal = reserved_paths.physical_spelling(vault_root, rel)
    if refusal is not None:
        from .get_page import path_withheld

        if path_withheld(vault_root, rel):
            # A withheld page answers exactly like a missing one.
            raise EditError(
                code="NOT_FOUND",
                missing=["path"],
                reason=f"file does not exist: {rel}",
            )
        raise EditError(code=refusal[0], missing=["path"], reason=refusal[1])
    found_on_disk = physical is not None
    named = rel  # A refusal names this one: the spelling on disk would tell that the page exists.
    if physical is not None:
        candidate, rel = Path(vault_root) / physical, physical
    try:
        resolved = candidate.resolve()
        kb_relative = resolved.relative_to(kb_root(vault_root).resolve())
        if not holds_managed_path(vault_root, resolved):
            raise ValueError(f"{resolved.name} is not managed content")
    except (ValueError, OSError) as e:
        raise EditError(
            code="INVALID_PATH",
            missing=["path"],
            reason=f"path escapes {managed_root_label()}: {e}",
        ) from None
    # A page the caller may not see is answered exactly as a missing one, and
    # never loaded (see `egress.write_target_withheld`).
    if not candidate.exists() or excluded_path(vault_root, rel) or _write_target_withheld(vault_root, rel):
        # Re-rooting the caller's path can miss a page that really exists elsewhere
        # in the vault (#599). `_missing_page_error` picks the refusal; nothing is
        # ever written outside the managed root.
        raise _missing_page_error(vault_root, path, named)
    # Return the rel-form re-spelled to the real on-disk casing, reusing the
    # `resolved` already computed for the escape check above (no extra
    # syscalls). On a case-insensitive filesystem a caller addressing
    # `…/Acme/x.md` for an on-disk `…/ACME/` would otherwise carry its own
    # spelling into every identity comparison keyed on `rel_path`. Rebuilding
    # from the managed root also re-spells segment 1 to the configured KB name,
    # matching `vault.canonical_vault_rel`; fail open to the literal form.
    #
    # Adopted ONLY when the rewrite is casing-only — `resolved` has followed any
    # symlink, expanded any junction/8.3 short name and collapsed any `..`, and
    # a rel-form silently swapped for a link's target defeats the callers that
    # re-check it (see `vault.is_casing_only_rewrite`). Comparing two strings
    # adds no syscalls, so the property this mirror exists for is preserved.
    canonical = kb_relative.as_posix()
    if canonical and canonical != ".":
        canonical = managed_join(canonical)
        if is_casing_only_rewrite(canonical, rel):
            rel = canonical
    return candidate, rel, found_on_disk


# ---------------- shared load / apply / commit (edit + multi_edit) ----------------


@dataclass
class _Editable:
    """A page resolved for editing with its exact stored-byte hash.

    `original_text` contains logical LF text for rendering. `raw_hash` guards
    the stored bytes through semantic preflight and commit.
    """

    abs_path: Path
    rel_path: str
    original_text: str
    raw_text: str
    raw_hash: str
    fm_text: str
    body: str
    has_frontmatter: bool


def append_only_refusal(vault_root: Path, path: str) -> EditError | None:
    """The refusal that `load_editable` gives `path` because its page is under Sources/ or Evidence/, or None.

    No save makes such a page editable, so the busy intake asks this at the call
    (`commands.declared_refusal_before_queueing`) and gives the commit's own refusal.
    """
    return _append_only_refusal(vault_root, _resolve(vault_root, path)[1])


def _append_only_refusal(vault_root: Path, rel_path: str) -> EditError | None:
    append_only = in_append_only_tree(rel_path)
    if append_only is None:
        return None
    from . import source_corrections

    # A captured Source has a governed correction; other append-only material keeps the general advice.
    route = source_corrections.correction_route(vault_root, rel_path) or (
        "Add a corrective source instead, or compile a downstream note that supersedes the framing."
    )
    return EditError(
        code="INVALID_EDIT",
        missing=["path"],
        reason=f"{rel_path} is in {append_only}/, which is append-only (SKILL.md rule 2). {route}",
    )


def load_editable(
    vault_root: Path,
    path: str,
    *,
    expected_hash: str | None = None,
    allow_frontmatterless: bool = False,
) -> _Editable:
    """Resolve + guard a page for in-place editing, returning its split parts.

    Runs every safety gate, in the exact order `edit` used inline: append-only
    refusal (Sources/Evidence), NOT_FOUND, superseded refusal, the optimistic-
    concurrency `expected_hash` guard, and the frontmatter-required check.
    `allow_frontmatterless` is owned by the requested operation: ordinary body
    edits may opt in, while metadata operations retain the strict requirement.
    Shared by `edit` and `multi_edit`.
    """
    try:
        abs_path, rel_path, found_on_disk = _resolve(vault_root, path)
        if (append_only := _append_only_refusal(vault_root, rel_path)) is not None:
            raise append_only
        # Only a spelling that `_resolve` found on disk opens as found. A path it did not find opens by its
        # NFKC form, so a name that NFKC turns into another path answers NOT_FOUND, as `read_memory` does.
        snapshot = reserved_paths.read_generic_bytes(vault_root, rel_path, physical=found_on_disk)
    except OpError as error:
        if reserved_paths.is_identity_warming(error):
            # The edit has only read its inputs. Intake can retain the original request safely.
            error.details.update(status="retryable", committed=False)
        raise
    except reserved_paths.ReservedPathLeafError as error:
        if error.code == "MISSING":
            raise EditError(
                code="NOT_FOUND",
                missing=["path"],
                reason=f"file does not exist: {rel_path}",
            ) from None
        if error.code in {
            "CAPABILITY_UNAVAILABLE",
            "IDENTITY_CHANGED",
            "RESERVED_PATH",
            "UNSAFE_PATH",
        }:
            raise EditError(
                code="RESERVED_PATH",
                missing=["path"],
                reason="path is reserved for its owning subsystem",
            ) from None
        raise EditError(
            code="UNREADABLE",
            missing=["path"],
            reason="page could not be read safely",
        ) from None

    parsed = find_module._parse_page(
        abs_path,
        snapshot.mtime,
        vault_root,
        content=snapshot.data,
        resolved_relative=rel_path,
    )
    if parsed is None:
        raise EditError(
            code="UNREADABLE",
            missing=["path"],
            reason=f"could not parse {rel_path} as markdown",
        )

    if (
        lifecycle_statuses.Basis(vault_root).classify(
            parsed.frontmatter.get("status"), path=rel_path, frontmatter=parsed.frontmatter
        ).require()
        == "superseded"
    ):
        raise EditError(
            code="ALREADY_SUPERSEDED",
            missing=["path"],
            reason=(
                f"{rel_path} is marked status: superseded. Don't edit history — "
                "supersede the new (active) page instead."
            ),
        )

    try:
        raw_text = snapshot.data.decode("utf-8")
    except UnicodeError as error:
        raise EditError(code="UNREADABLE", missing=["path"], reason=str(error)) from error
    # Edit reasons about logical Markdown with LF newlines, matching
    # `Path.read_text(newline=None)` and the body `get` returns.
    original_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")

    # Optimistic-concurrency guard. If the caller passed the hash it read via
    # `get` (or the short id of that version), refuse when the file changed on disk since — don't clobber another
    # writer. Checked before any mutation; the `updated:` bump happens after
    # this read, so it never self-trips.
    #
    # Hashed over `raw_text`, not the newline-normalized form: `content_hash`
    # is defined as the sha256 of a file's full raw text and `get_page` hands
    # out exactly that. Comparing the normalized hash made the two disagree on
    # every CRLF page, so the guard reported STALE_EDIT when nothing had
    # changed -- and re-reading returned the same raw hash, so the page could
    # never be edited through the guarded path at all.
    if expected_hash is not None and not page_ids.guard_matches(
        expected_hash, content_hash(raw_text)
    ):
        raise EditError(
            code="STALE_EDIT",
            missing=["expected_hash"],
            reason=(
                f"{rel_path} changed on disk since you read it "
                "(expected_hash mismatch). Re-read the page with `get` and "
                "retry the edit against the current content."
            ),
        )

    fm_match = _FM_PATTERN.match(original_text)
    if not fm_match:
        if allow_frontmatterless:
            return _Editable(
                abs_path=abs_path,
                rel_path=rel_path,
                original_text=original_text,
                raw_text=raw_text,
                raw_hash=content_hash(raw_text),
                fm_text="",
                body=original_text,
                has_frontmatter=False,
            )
        raise EditError(
            code="FRONTMATTER_REQUIRED",
            missing=[],
            reason=(
                f"{rel_path} has no frontmatter delimiters; this operation "
                "requires frontmatter and refuses to synthesize it."
            ),
        )
    return _Editable(
        abs_path=abs_path,
        rel_path=rel_path,
        original_text=original_text,
        raw_text=raw_text,
        raw_hash=content_hash(raw_text),
        fm_text=fm_match.group(1),
        body=fm_match.group(2),
        has_frontmatter=True,
    )


def render_editable(editable: _Editable, body: str, fm_text: str) -> str:
    """Render a candidate with the page's existing frontmatter policy.

    Emits LF deliberately, not `document_newline(...)`: `original_text` is
    already newline-normalized, so asking it for the document's line ending
    can only ever answer LF, and a call that reads as preservation while
    guaranteeing canonicalization is worse than none. Editing a CRLF page
    through this seam rewrites it as LF -- that is the current contract, not an
    accident. A section edit does not come through here: it keeps the page's own
    endings. Restoring real preservation is a larger change than it looks, because `SemanticPageState.source_hash` hashes whatever bytes it is handed
    while `semantic_index` compares that against a normalized re-read.
    """
    body = body.rstrip() + "\n"
    if not editable.has_frontmatter:
        return body
    return render_frontmatter_document(fm_text, body, newline="\n")


@dataclass(frozen=True, slots=True)
class OldStringMatch:
    """Where `old_string` is in a body: its occurrences, counted as the surgical replace will use them."""

    #: Occurrences as the caller reads the page, those inside a link's title included.
    count: int
    #: Stored ranges of the occurrences an edit may replace. None when the stored bytes were counted
    #: as they are: a caller that never saw the shown form.
    ranges: tuple[tuple[int, int], ...] | None = None
    #: Per occurrence in `ranges`: each link it holds as `(text new_string may repeat, stored bytes)`.
    links: tuple[tuple[tuple[str, str], ...], ...] = ()
    #: Occurrences in the shown body that start or end inside a link, so no stored bytes stand for them.
    cuts: int = 0
    #: The shown body, and the range in it of each occurrence counted, for the lines each spans in a
    #: preview. None when the caller sees the stored bytes.
    shown: str = ""
    shown_ranges: tuple[tuple[int, int], ...] | None = None


def _readable_body(body: str, old_string: str, vault_root: Path) -> tuple[str, str]:
    """`body` as a restricted caller may search it, and the character that fills each passage it may not read.

    Every offset stays the stored one. The character is not in `old_string`, so no part of a hidden name can be
    found, and a count tells the caller nothing about it. It is "" for a caller that reads the stored text.
    """
    from .governance import egress

    hidden_in = egress.hidden_spans_by_view(vault_root)
    hidden = hidden_in(body) if hidden_in is not None else ()
    if not hidden:
        return body, ""
    fill = next(char for char in map(chr, range(0xE000, 0xF900)) if char not in old_string and char not in body)
    pieces, at = [], 0
    for start, end in hidden:
        pieces += [body[at:start], fill * (end - start)]
        at = end
    return "".join([*pieces, body[at:]]), fill


def match_old_string(
    body: str,
    old_string: str,
    vault_root: Path,
    resolver: Callable[[], WikilinkResolver],
    *,
    stored: bool = False,
) -> OldStringMatch:
    """Count `old_string` as its caller reads the page.

    An agent on the public tool shape reads `[[Title]]` where the file holds the page's path, and
    cannot see the path's bytes. It is counted in the shown body, where the text outside a link is
    the stored text, and each occurrence maps back to the stored bytes it stands for. Failing that, a
    snippet in the stored form is counted in the stored bytes, minus any occurrence that only part
    covers a link the agent cannot see. Any other caller counts the stored bytes only. `resolver` is
    called only when a link may be shown by title. A restricted caller matches only the text that it can read.
    `stored` says that the server took `old_string` from the page, so it is no guess of the caller's.
    """
    body, fill = (body, "") if stored else _readable_body(body, old_string, vault_root)
    if not fill:
        return _match_readable(body, old_string, vault_root, resolver)
    found = _match_readable(body, old_string, vault_root, resolver)
    if found.ranges is None:
        # The edit replaces these ranges alone: the stored text may hold more matches inside a hidden name.
        ranges = tuple((match.start(), match.end()) for match in re.finditer(re.escape(old_string), body))
        found = OldStringMatch(len(ranges), ranges, ((),) * len(ranges), 0, body, ranges)
    from .governance import egress

    shown, moved, at = [], [], 0
    for piece in re.finditer(f"{fill}+", found.shown):
        shown += [found.shown[at:piece.start()], egress.UNAVAILABLE_REFERENCE]
        moved.append((piece.end(), len(egress.UNAVAILABLE_REFERENCE) - len(piece.group())))
        at = piece.end()

    def place(offset: int) -> int:
        return offset + sum(change for end, change in moved if end <= offset)

    return replace(
        found, shown="".join([*shown, found.shown[at:]]),
        shown_ranges=tuple((place(start), place(end)) for start, end in found.shown_ranges or ()),
    )


def _match_readable(
    body: str,
    old_string: str,
    vault_root: Path,
    resolver: Callable[[], WikilinkResolver],
) -> OldStringMatch:
    stored = OldStringMatch(body.count(old_string))
    if not old_string or not capabilities.shows_links_by_title() or "[[" not in body:
        return stored
    view = render_title_links(
        body, vault_root, resolver=resolver(), visible=writer_link_visibility(vault_root)
    )
    if not view.spans:
        return stored
    ranges: list[tuple[int, int]] = []
    links: list[tuple[tuple[str, str], ...]] = []
    shown_ranges: list[tuple[int, int]] = []
    cuts = 0
    at = view.text.find(old_string)
    while at != -1:
        end = at + len(old_string)
        shown_ranges.append((at, end))
        stored_range = view.stored_range(at, end)
        if stored_range is None:
            cuts += 1
        else:
            ranges.append(stored_range)
            links.append(
                tuple(
                    (view.text[shown_start:shown_end], body[stored_start:stored_end])
                    for stored_start, stored_end, shown_start, shown_end in view.links_in(at, end)
                )
            )
        at = view.text.find(old_string, end)
    if cuts or ranges:
        return OldStringMatch(
            len(ranges) + cuts, tuple(ranges), tuple(links), cuts, view.text, tuple(shown_ranges)
        )
    # Not in the shown body: a snippet in the stored form, as a read with no resolver resident shows
    # it. An occurrence inside the path of a link shown by title is text the agent never saw, and a
    # preview shows the lines of the occurrences it accepts, in the shown form.
    ranges, links, shown_ranges = [], [], []
    at = body.find(old_string)
    while at != -1:
        end = at + len(old_string)
        inside = view.links_in_stored(at, end)
        if inside is not None:
            ranges.append((at, end))
            links.append(tuple((body[start:stop], body[start:stop]) for start, stop, _, _ in inside))
            shown_ranges.append(view.shown_range(at, end))
        at = body.find(old_string, end)
    return OldStringMatch(
        len(ranges), tuple(ranges), tuple(links), 0, view.text, tuple(shown_ranges)
    )


def _live_links_after(
    body: str, ranges: tuple[tuple[int, int], ...], new_string: str
) -> list[list[tuple[int, int]]]:
    """Per occurrence in `ranges`: the links in `new_string` that are live in the page as edited.

    A link is live where a write reads it as a link, by the same masking: a link that `new_string`
    quotes in code is not, and a snippet that starts inside a code span is read in its page. The
    page is masked once, with every occurrence replaced. Each range is relative to `new_string`.
    """
    edited: list[str] = []
    regions: list[int] = []
    cursor = length = 0
    for start, end in ranges:
        edited.append(body[cursor:start])
        length += start - cursor
        regions.append(length)
        edited.append(new_string)
        length += len(new_string)
        cursor = end
    edited.append(body[cursor:])
    live = rewritable_link_ranges("".join(edited))
    per_occurrence = []
    for region in regions:
        first = bisect.bisect_left(live, region, key=operator.itemgetter(0))
        last = bisect.bisect_right(live, region + len(new_string), key=operator.itemgetter(1))
        per_occurrence.append([(start - region, end - region) for start, end in live[first:last]])
    return per_occurrence


def _restore_repeated_links(
    new_string: str, links: tuple[tuple[str, str], ...], live: list[tuple[int, int]]
) -> list[tuple[str, bool]]:
    """`new_string` in pieces: text to normalize, and the stored bytes of each repeated link.

    A link of the matched text that `new_string` repeats unchanged keeps its stored bytes, so it is
    not resolved by title again and is not normalized. `live` is where `new_string` holds links.
    """
    pieces: list[tuple[str, bool]] = []
    cursor = 0
    next_live = 0
    for text, stored_bytes in links:
        for index in range(next_live, len(live)):
            link_start, link_end = live[index]
            if new_string[link_start:link_end] == text:
                pieces.append((new_string[cursor:link_start], False))
                pieces.append((stored_bytes, True))
                cursor, next_live = link_end, index + 1
                break
    pieces.append((new_string[cursor:], False))
    return pieces


def replace_old_string(
    body: str,
    found: OldStringMatch,
    old_string: str,
    new_string: str,
    replace_all: bool,
    normalized: Callable[[str], str] = lambda text: text,
) -> str:
    """`body` with the first occurrence of `old_string`, or every one, replaced by `new_string`.

    `normalized` turns the text that goes in into the stored form of its links.
    """
    if found.ranges is None:
        return body.replace(old_string, normalized(new_string), -1 if replace_all else 1)
    chosen = found.ranges if replace_all else found.ranges[:1]
    live = (
        _live_links_after(body, chosen, new_string)
        if "[[" in new_string and any(found.links[: len(chosen)])
        else [[] for _ in chosen]
    )
    edited: list[str] = []
    cursor = 0
    for index, (start, end) in enumerate(chosen):
        edited.append(body[cursor:start])
        pieces = _restore_repeated_links(new_string, found.links[index], live[index])
        edited.extend(text if kept else normalized(text) for text, kept in pieces if text)
        cursor = end
    edited.append(body[cursor:])
    return "".join(edited)


def match_refusal(
    found: OldStringMatch, replace_all: bool, *, rel_path: str = "", pair_index: int | None = None,
) -> EditError | None:
    """The refusal a surgical replace gets for where `old_string` occurs (`found`), or None when it may run.

    The one source of `STRING_NOT_FOUND` and `AMBIGUOUS_MATCH`, so a preview and its commit give the same code,
    message and remediation. `pair_index` names the failing pair of a batch.
    """
    where = f" in {rel_path}" if rel_path else ""
    which = f" (edit #{pair_index})" if pair_index is not None else ""
    # A typed tool's caller reads the field as the tool spells it; the CLI keeps `old_string`.
    field = capabilities.active_field("old_string")
    count = found.count
    if count == 0 or count == found.cuts:
        return EditError(
            code="STRING_NOT_FOUND",
            missing=["old_string"],
            reason=(
                f"`{field}` not found{where}{which}. It must match the file "
                "exactly, including whitespace. Read the page (or the section) "
                "first to copy the snippet verbatim."
                + (
                    " It starts or ends inside a link; include each link it touches whole."
                    if found.cuts
                    else ""
                )
            ),
        )
    if found.cuts:
        return EditError(
            code="AMBIGUOUS_MATCH",
            missing=["old_string"],
            reason=(
                f"`{field}` occurs {count}×{where}{which}, {found.cuts} of them inside the title "
                "of a link, which an edit cannot change; refusing to guess which. Add surrounding "
                "text to select only the occurrence outside the link."
            ),
        )
    if count > 1 and not replace_all:
        return EditError(
            code="AMBIGUOUS_MATCH",
            missing=["old_string"],
            reason=(
                f"`{field}` occurs {count}×{where}{which}; refusing to guess "
                "which. Add surrounding context to make it unique, or pass "
                "replace_all=True to replace every occurrence."
            ),
        )
    return None


def apply_surgical_replace(
    body: str,
    old_string: str,
    new_string: str,
    replace_all: bool,
    vault_root: Path,
    *,
    rel_path: str = "",
    resolver_of: Callable[[], WikilinkResolver] | None = None,
    pair_index: int | None = None,
    stored_old_string: bool = False,
) -> tuple[str, list[str]]:
    """Count, validate, and apply one surgical replace → (new_body, warnings).

    Raises EditError (STRING_NOT_FOUND / AMBIGUOUS_MATCH) exactly as `edit`'s
    inline surgical mode did. `pair_index` is woven into messages when called
    from `multi_edit` so a failing pair is identifiable. Pass a cached
    `resolver_of` to avoid rebuilding the wikilink index per pair; it is called only when a link needs it.

    `old_string` may also be copied from the page as a reader sees it, with links shown by
    title (`match_old_string`); the stored bytes it stands for are replaced.
    """
    resolver_of = resolver_of or functools.cache(lambda: find_module.shared_resolver(vault_root))
    found = match_old_string(body, old_string, vault_root, resolver_of, stored=stored_old_string)
    if (refusal := match_refusal(found, replace_all, rel_path=rel_path, pair_index=pair_index)) is not None:
        raise refusal
    # Normalize wikilinks only in the inserted snippet — the rest of the body
    # is left byte-for-byte untouched (no incidental legacy rewrites).
    warnings: list[str] = []

    @functools.cache
    def normalized(text: str) -> str:
        text, found_warnings = normalize_body_wikilinks(text, vault_root, resolver=resolver_of())
        warnings.extend(found_warnings)
        return text

    return replace_old_string(body, found, old_string, new_string, replace_all, normalized), warnings


def _section_text_edit_tools() -> tuple[str, str]:
    read_tools = capabilities.active_tools("read_memory")
    read = f"Read the page with {read_tools[0]}." if read_tools else "Read the page."
    if not capabilities.active_tools("edit_memory"):
        return read, "Ask the page owner to make a text replacement"
    edit_tool, args = capabilities.active_spell_call(
        "edit_memory", {"operation": {"kind": "replace_string"}},
    )
    action = f"action={args['action']!r}" if "action" in args else "operation.kind='replace_string'"
    return read, f"Use {edit_tool} with {action}"


#: Two lists that meet become one, which changes no line of either.
_LISTS = frozenset({"bullet_list_open", "ordered_list_open"})
_CONTAINERS = _LISTS | {"list_item_open", "blockquote_open"}


def _keeps_blocks(above: str, below: str) -> bool:
    """Whether `below` reads as the same Markdown blocks under `above` as it does alone.

    `above` starts and `below` ends with a root heading or the page: no block goes on across one.
    """
    skipped = len(_BLANK_LINES.match(below)[0])
    above, below = above + below[:skipped], below[skipped:]
    first = len(markdown_regions.line_bounds(above)[0]) - 1

    def blocks(tokens, line: int) -> list[tuple[str, int, int]]:
        return [
            (token.type, token.level, token.map[0] - line) for token in tokens
            if token.map is not None and token.map[0] >= line and token.type not in _LISTS
        ]

    joined = markdown_regions.BlockStructure(above + below).tokens
    if any(t.map is not None and t.map[0] < first < t.map[1] and t.type not in _CONTAINERS for t in joined):
        return False
    return blocks(joined, first) == blocks(markdown_regions.BlockStructure(below).tokens, 0)


#: The blank lines at the start of a text; a line of spaces is blank in Markdown too.
_BLANK_LINES = re.compile(r"(?:[ \t]*(?:\r\n|\r|\n))*")


def apply_section_edit(
    body: str,
    heading: str,
    position: str,
    content: str,
    vault_root: Path,
    *,
    rel_path: str = "",
    resolver_of: Callable[[], WikilinkResolver] | None = None,
    create_missing: bool = False,
    fixed_heading: bool = False,
    newline: str | None = None,
) -> tuple[str, list[str]]:
    """Edit a section between root Markdown headings, preserving its heading and surrounding bytes."""
    from .governance import egress

    warnings: list[str] = []

    def normalized(text: str) -> str:
        text, found = normalize_body_wikilinks(
            text, vault_root, resolver=(resolver_of or (lambda: find_module.shared_resolver(vault_root)))()
        )
        warnings.extend(found)
        return text

    # A restricted caller can only match or receive titles as that caller reads them.
    by_view = egress.stored_values_by_view(vault_root)
    where = f" in {rel_path}" if rel_path else ""
    return place_in_section(
        body, heading, position, content, normalized, create_missing=create_missing, fixed_heading=fixed_heading,
        newline=newline, by_view=by_view, where=where), warnings


def place_in_section(
    body: str, heading: str, position: str, content: str, normalized: Callable[[str], str], *,
    create_missing: bool = False, fixed_heading: bool = False, newline: str | None = None,
    by_view: Callable[[list[str]], list[str]] | None = None, where: str = "",
) -> str:
    """``body`` with ``content``, once ``normalized``, in the section under ``heading``, as `apply_section_edit` says.

    ``by_view`` gives the titles as the caller reads them.
    """
    newline = newline or document_newline(body)
    supplied = next(markdown_regions.BlockStructure(heading).headings(), None)
    want_title = supplied.title if supplied is not None and supplied.start == 0 else heading.strip()
    want = markdown_relations.heading_key(want_title)
    headings = list(markdown_regions.BlockStructure(body).headings())
    starts, ends = markdown_regions.line_bounds(body)

    def offset(line: int) -> int:
        return starts[line] if line < len(starts) else len(body)

    def holds_relations(item: markdown_regions.BlockHeading) -> bool:
        text = body[offset(item.start):offset(item.end)]
        return markdown_relations.scan_markdown_relations(text).canonical_section_present

    titles = [item.title for item in headings]
    readable = titles if by_view is None else by_view(titles)
    # Exact spelling takes precedence. Document order only names the choices in a refusal.
    exact = [i for i, title in enumerate(readable) if title == want_title]
    matches = exact or [i for i, title in enumerate(readable) if markdown_relations.heading_key(title) == want]
    if len(matches) > 1 and supplied is not None and supplied.start == 0:
        # The caller gave the level too.
        matches = [i for i in matches if headings[i].level == supplied.level] or matches
    if fixed_heading:
        # The relation reader reads every such section, so a reviewed relation goes to the first one.
        matches = [i for i, item in enumerate(headings) if holds_relations(item)][:1]
    if len(matches) > 1:
        spelled = [f"{'#' * headings[i].level} {readable[i]}" for i in matches]
        choices = ", ".join(f"'{name}' ({n} of {len(matches)})" for n, name in enumerate(spelled, start=1))
        if len(set(spelled)) == len(matches):
            next_step = "Retry with one of the headings exactly as shown."
        else:
            read, replace_tool = _section_text_edit_tools()
            next_step = f"{read} {replace_tool} and nearby text to identify the edit."
        raise EditError(
            code="AMBIGUOUS_MATCH", missing=[],
            reason=f"Heading {heading!r} matches multiple sections{where}. {choices}. {next_step}",
        )

    if not matches:
        if not create_missing:
            raise EditError(
                code="HEADING_NOT_FOUND",
                missing=["heading"],
                reason=(
                    f"Heading {heading!r} was not found{where}. Read the page and use an existing title. "
                    "To add a section, retry with create_missing=true."
                ),
            )
        if not want_title or "\n" in heading.strip() or "\r" in heading.strip():
            raise EditError(
                code="INVALID_EDIT", missing=["heading"],
                reason="`heading` must be one non-empty line to create a section.",
            )

    inserted = markdown_lf(normalized(content)).replace("\n", newline)
    if not matches:
        prefix = body.rstrip("\r\n")
        joiner = newline * 2 if prefix else ""
        return f"{prefix}{joiner}## {want_title}{newline * 2}{inserted}{newline}"

    index = matches[0]
    target = headings[index]
    following = next((h for h in headings[index + 1:] if h.level <= target.level), None)
    section_end = following.start if following is not None else len(starts)
    while section_end > target.end and not body[starts[section_end - 1]:ends[section_end - 1]].strip(" \t"):
        section_end -= 1
    # Keep both the Setext title and underline, and keep the original separator beyond the body.
    start = offset(section_end if position == "append" else target.end)
    stop = offset(section_end) if position == "replace" else start
    before, after = body[:start], body[stop:]
    if inserted:
        if before and not before.endswith(("\r", "\n")):
            inserted = newline + inserted
        if (after or body.endswith(("\r", "\n"))) and not inserted.endswith(newline):
            inserted += newline
    if inserted and after.strip():
        above = before[offset(target.start):]
        below = body[stop:next((offset(h.end) for h in headings[index + 1:] if offset(h.start) >= stop), len(body))]
    if inserted and after.strip() and not _keeps_blocks(above + inserted, below):
        # A blank line ends a paragraph or a list item that would take in the line below it.
        inserted += newline
        if not _keeps_blocks(above + inserted, below):
            raise EditError(
                code="INVALID_EDIT", missing=[],
                reason="The new text leaves a Markdown block open that would take in the text below it. "
                "Close the block, or end the new text with a blank line and a line of ordinary text, and retry.",
            )
    return before + inserted + after


@dataclass(frozen=True, slots=True)
class CommitEditResult:
    warnings: list[str]
    semantic: dict
    timings: dict | None = None  # only under EVERMATTER_WRITE_TIMINGS
    # The pages whose links to the retired lines now point nowhere, as the reply reports them.
    broken_links: dict | None = None


def commit_edit(
    vault_root: Path,
    *,
    abs_path: Path,
    rel_path: str,
    new_text: str,
    date_iso: str,
    why: str,
    changed: list[str],
    op: str = "edit",
    extra_warnings: list[str] | None = None,
    expected_before_hash: str | None = None,
    semantic_transition_token: str | None = None,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
    read_dependency_guards: tuple[PathGuard | DirectoryCensusGuard, ...] = (),
    retire_units: tuple[str, ...] = (),
    accepted_relation: tuple[str, str] | None = None,
    auxiliary_writes: tuple[PlannedWrite, ...] = (),
) -> CommitEditResult:
    """Stage page write + opportunistic index refresh + ONE log entry; commit atomically.

    Shared by `edit` and `multi_edit` so both produce exactly one log entry and
    one embedding re-sync per call. Returns the warnings list (extended with any
    log-missing / partial-write warnings).
    """
    kb = kb_root(vault_root)
    writes = list(auxiliary_writes)
    derived_auxiliary_writes: list[tuple[str, PlannedWrite]] = []
    warnings: list[str] = list(extra_warnings or [])

    # Opportunistic sub-index refresh — surfacing any drift on every write
    # keeps the indexes self-healing.
    from .governance import connector_boundary
    from .vault_store import read as store_read

    top_index = kb / "index.md"
    # Read the navigation pages and counts at one revision. The snapshot ends
    # before preflight, and the commit still rechecks every write guard.
    with store_read.request_snapshot(vault_root):
        if (
            store_read.holds_file(vault_root, relative_posix(top_index, vault_root))
            and connector_boundary.effect_admission(vault_root)(top_index)
        ):
            current_top, top_guard = read_guarded_text(vault_root, top_index)
            sub_writes, new_top = indexes.compute_subindex_writes(
                vault_root, top_index_text=current_top
            )
            if new_top is not None and new_top != current_top:
                writes.append(
                    PlannedWrite(path=top_index, content=new_top, guard=top_guard)
                )
                derived_auxiliary_writes.append(("index", writes[-1]))
            writes.extend(sub_writes)
            derived_auxiliary_writes.extend(("index", write) for write in sub_writes)

    rel_no_ext = rel_path.removesuffix(".md")
    recorded = temporal.parse(date_iso)
    day = temporal.render_date(recorded.day) if recorded is not None else date_iso
    log_body_parts = [f"Edit via evermatter. {why.strip()}"]
    if changed:
        log_body_parts.append(f"Changed: {', '.join(changed)}.")
    log_body = " ".join(log_body_parts)

    semantic_operation = "edit" if op in {"edit", "multi_edit"} else op
    # One collector spans preflight+commit so the envelope accounts for the
    # whole governed write, not two unrelated halves. It is always built (the
    # `write.*` service histograms are unconditional); only the response key
    # is gated.
    timings = MutationTimings()
    from . import writer_lease

    # The default sweep reads only the new body's bare paragraphs, and only when
    # the body changed. Under fast acknowledgement the batch's `write_advisory`
    # component runs it with these exact inputs; an edit that does not touch
    # the body declares that it has no sweep, so it takes no advisory custody.
    body_changed = any(item.startswith("body") for item in changed)
    body_match = _FM_PATTERN.match(new_text)
    advisory_inputs = (
        corpus_aware.WriteAdvisoryInputs(
            route="edit",
            target_rel_path=rel_path,
            self_path=rel_path,
            body=body_match.group(2) if body_match is not None else new_text,
        )
        if body_changed
        else None
    )
    try:
        with semantic_contract.call_context("write"), writer_lease.declare_write_advisory(
            advisory_inputs
        ):
            preflight = semantic_writes.preflight_existing(
                vault_root,
                path=rel_path,
                after_source=new_text,
                operation=semantic_operation,  # type: ignore[arg-type]
                expected_before_hash=expected_before_hash,
                transition_token=semantic_transition_token,
                relation_disposition=relation_disposition,
                relation_review_hash=relation_review_hash,
                relation_review_reason=relation_review_reason,
                stamp=date_iso,
                timings=timings,
                retire_units=retire_units,
                accepted_relation=accepted_relation,
            )
            preflight = replace(preflight, read_dependency_guards=read_dependency_guards)
            broken_links = unit_references.retired_links_report(
                vault_root, rel_path, preflight.before.document, preflight.after.document,
                retired=retire_units, after_source=preflight.after_source,
            ) if retire_units else None
            try:
                from .relation_census import operation_provenance

                with store_read.request_snapshot(vault_root):
                    log_plan = plan_log_writes(
                        vault_root,
                        date_iso=date_iso,
                        op=op,
                        rel_path_no_ext=rel_no_ext,
                        body=log_body,
                        provenance=operation_provenance(preflight),
                        operation_token=(
                            "edit:"
                            + content_hash(
                                # The day keeps a replay idempotent across timestamps.
                                f"{day}\0{op}\0{rel_path}\0{why}\0{new_text}"
                            )
                        )
                    )
            except (OSError, UnicodeError, ValueError) as error:
                raise EditError(
                    "LOG_PLAN_CONFLICT", ["log"], "edit log update could not be planned safely"
                ) from error
            writes.extend(log_plan.writes)
            derived_auxiliary_writes.extend(("operation-log", write) for write in log_plan.writes)
            if log_plan.warning is not None:
                warnings.append(log_plan.warning)
            if log_plan.rotation_note is not None:
                warnings.append(log_plan.rotation_note)
            committed = semantic_writes.commit_existing(
                vault_root,
                preflight=preflight,
                history_reason=why,
                auxiliary_writes=tuple(writes),
                derived_auxiliary_writes=tuple(derived_auxiliary_writes),
                timings=timings,
            )
    except semantic_writes.SemanticWriteError as error:
        raise EditError(error.code, list(error.missing), error.reason) from error
    except OpError:
        # Ordinary boundary contention (MUTATION_BUSY/MUTATION_WARMING) from the commit seam's own guard.
        raise
    except Exception as e:
        log_failed_write(log, "edit", e)
        raise
    finally:
        # A refused or failed edit shows the stages it reached. The ledger gets them whatever the
        # envelope flag says; see `MutationTimings.emit_call_spans`.
        timings.emit_call_spans()
    warnings.extend(committed.receipt_warnings())

    # Suggestions are measurements, never dispositions. They run only after
    # the guarded semantic batch succeeds, so validation/blocking paths cannot
    # mutate model/cache state or spend embedding work.
    if (
        advisory_inputs is not None
        and not os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS")
        and not writer_lease.write_advisory_deferred(vault_root, advisory_inputs)
    ):
        try:
            warnings.extend(
                emitted.warning
                for emitted in corpus_aware.write_advisory_for(vault_root, advisory_inputs)
            )
        except Exception as error:  # noqa: BLE001 — nudges never break an edit
            log.debug(
                "corpus-aware contradiction check failed (non-fatal): %s", error
            )
    return CommitEditResult(
        warnings,
        committed.as_dict(),
        timings.as_dict() if write_timings_enabled() else None,
        broken_links,
    )


# ---------------- validate-only preview ----------------


def _match_contexts(body: str, old_string: str, *, max_matches: int = 5) -> list[str]:
    """Return the full line(s) each occurrence of `old_string` spans (capped).

    Used by validate_only so the caller can eyeball *which* rows a match (or a
    replace_all) would touch before committing.
    """
    ranges: list[tuple[int, int]] = []
    start = 0
    while len(ranges) < max_matches:
        idx = body.find(old_string, start)
        if idx == -1:
            break
        end = idx + len(old_string)
        ranges.append((idx, end))
        start = end if end > idx else idx + 1
    return _lines_of(body, ranges, max_matches=max_matches)


def _lines_of(
    text: str, ranges: tuple[tuple[int, int], ...] | list[tuple[int, int]], *, max_matches: int = 5
) -> list[str]:
    """The full line(s) that each of the first `max_matches` of `ranges` spans in `text`."""
    contexts: list[str] = []
    for start, end in ranges[:max_matches]:
        line_start = text.rfind("\n", 0, start) + 1
        nl = text.find("\n", end)
        contexts.append(text[line_start : nl if nl != -1 else len(text)])
    return contexts


# ---------------- frontmatter surgery ----------------


# One definition, shared with `vault`: these modules fold CRLF to LF before
# matching, but a private copy is free to drift out of that agreement.
_FM_PATTERN = _VAULT_FM_PATTERN


def _set_or_append(fm_text: str, key: str, value: str, *, newline: str = "\n") -> str:
    """Set `key: value` in YAML frontmatter — patch existing line or append."""
    pattern = re.compile(rf"^{re.escape(key)}:[^\r\n]*", re.MULTILINE)
    if pattern.search(fm_text):
        return pattern.sub(f"{key}: {value}", fm_text, count=1)
    return fm_text.rstrip() + f"{newline}{key}: {value}"


def _render_raw_frontmatter(match: re.Match[str], fm_text: str, body: str, newline: str) -> str:
    raw = match.string
    fence = raw[match.end(1):match.start(2)]
    if fence.startswith("---"):
        fence = newline + fence
    if body and not fence.endswith(("\r", "\n")):
        fence += newline
    return raw[:match.start(1)] + fm_text + fence + body


def reviewed_render(text: str, stamp: str) -> str:
    """The page `text` as this writer renders it at the reviewed instant `stamp`.

    An edit stamps `updated:` with its commit instant. This puts the reviewed
    instant back, so a page committed later can be compared with reviewed bytes.
    """
    match = _FM_PATTERN.match(text)
    if match is None:
        return text
    newline = document_newline(text)
    fm_text = _set_or_append(match[1], "updated", stamp, newline=newline)
    return _render_raw_frontmatter(match, fm_text, match[2], newline)


def _remove_yaml_key(fm_text: str, key: str) -> str:
    """Remove `key: <inline>` line OR `key:\\n  - item\\n  - item` block.

    Used when we're about to rewrite a key from scratch (e.g. tags) and
    don't want to leave the old form around.
    """
    lines = fm_text.split("\n")
    out: list[str] = []
    in_block = False
    key_prefix = f"{key}:"
    for line in lines:
        if in_block:
            if line.lstrip().startswith("- ") or line.startswith(("  ", "\t")):
                continue
            in_block = False
        if line.startswith(key_prefix):
            # Could be inline ("key: foo" or "key: [a,b]") or block header ("key:")
            rest = line[len(key_prefix):].strip()
            if rest == "":
                # block-style header — swallow following indented items
                in_block = True
                continue
            # inline — drop just this line
            continue
        out.append(line)
    return "\n".join(out)


def with_tags(fm_text: str, tags: list[str], *, newline: str = "\n") -> str:
    """The header with ``tags``, which `_clean_tags` made, as its whole list, at its end."""
    return f"{_remove_yaml_key(fm_text, 'tags').rstrip()}{newline}tags: {yaml_flow_list(tags)}"


def _clean_tags(tags: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for t in tags:
        norm = str(t).strip().lower().replace(" ", "-").replace("_", "-")
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _prepend_log_entry(
    text: str, *, date_iso: str, rel_no_ext: str, body: str, op: str = "edit"
) -> str:
    title = managed_relative(rel_no_ext)
    new_entry = f"## [{date_iso}] {op} | {title}\n\n{escape_wikilinks_for_log(body)}\n"
    sep_idx = text.find(indexes.LOG_SEPARATOR)
    if sep_idx == -1:
        return text.rstrip() + "\n\n" + new_entry + "\n"
    insertion_point = sep_idx + len(indexes.LOG_SEPARATOR)
    return text[:insertion_point] + "\n" + new_entry + "\n" + text[insertion_point:]
