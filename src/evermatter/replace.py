"""The `replace` MCP tool: supersession of an existing page.

Per SKILL.md rule 6, supersession is metadata-only:
- The old page gets `status: superseded`, `superseded_by: "[[<new>]]"`, and a
  fresh `updated:` date.
- The new page is written with `supersedes: "[[<old>]]"` in its frontmatter.
- Inbound wikilinks STAY pointing at the old page — readers follow the chain.

Sources and Evidence are append-only (rule 2) and rejected with
INVALID_REPLACE. No type allowlist beyond that: any frontmatter-bearing
page outside append-only trees is supersedable. The KB taxonomy grows
over time and gating supersession on a closed type set creates needless
friction.

The new page is constructed via the existing `note.note()` machinery so it
gets full back-ref + index/log treatment for free. `replace_by_existing` takes
a page that exists already in its place: it writes the same two links and the
same log entry, and changes no text.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    access,
    header_links,
    indexes,
    lifecycle_statuses,
    memory_refs,
    note_types,
    obsidian_links,
    page_ids,
    relation_review,
    reserved_paths,
    semantic_writes,
    sensitivity_classes,
    temporal,
    vocabulary_resolution,
)
from . import find as find_module
from . import note as note_module
from .cli_ops import OpError
from .kbdir import (
    holds_managed_path,
    kb_page_target,
    managed_form,
    managed_join,
    managed_relative,
    managed_root,
    managed_root_label,
    resolve_stored_page_target,
)
from .vault import _FM_PATTERN as _VAULT_FM_PATTERN
from .vault import (
    PATH_GUARD_CHANGED,
    PATH_GUARD_CONTENT,
    ContentHashMismatchError,
    FrontmatterError,
    LogWritePlan,
    PathGuard,
    PathGuardError,
    PlannedWrite,
    VaultPathError,
    admit_write_target,
    append_frontmatter_list_item,
    batch_atomic_write,
    content_hash,
    document_newline,
    find_body_wikilinks,
    kb_root,
    kept_name_refusal,
    parse_frontmatter,
    plan_log_writes,
    render_frontmatter_document,
    render_wikilink_target,
    rotate_log_if_needed,
    set_frontmatter_entries,
    split_wikilink_target,
)
from .vocabulary import registry

log = logging.getLogger(__name__)


def _links_to(value: str, destination: str) -> bool:
    """Whether a wikilink in `value` names the page at `destination`.

    A `root` vault writes a link in its shortest unique form, so the full path need not appear. A link names
    the page when Obsidian's rule resolves its text to that page among the page alone.
    """
    index = obsidian_links.build_index([destination])
    return any(
        obsidian_links.resolve_link(split_wikilink_target(match.group(0))[0], index).path == destination
        for match in find_body_wikilinks(value)
    )


def _read_replace_source(
    vault_root: Path,
    relative: str,
) -> tuple[bytes, str, float]:
    """Read one replacement source through the retained generic leaf."""

    try:
        snapshot = reserved_paths.read_generic_bytes(vault_root, relative)
    except reserved_paths.ReservedPathLeafError as error:
        if error.code == "MISSING":
            raise ReplaceError(
                code="OLD_NOT_FOUND",
                missing=["old_path"],
                reason=f"file does not exist: {relative}",
            ) from None
        # Supersession rewrites the old page, and a write opens a path as the writers do, so a kept
        # name is refused here with the move that renames the page, not as a reserved path.
        if error.code == "UNSAFE_PATH" and (kept := kept_name_refusal(relative, action="superseded")) is not None:
            raise ReplaceError(code="UNSAFE_PATH", missing=["old_path"], reason=kept) from None
        if error.code in {
            "CAPABILITY_UNAVAILABLE",
            "IDENTITY_CHANGED",
            "RESERVED_PATH",
            "UNSAFE_PATH",
        }:
            raise ReplaceError(
                code="RESERVED_PATH",
                missing=["old_path"],
                reason="path is reserved for its owning subsystem",
            ) from None
        raise ReplaceError(
            code="UNREADABLE",
            missing=["old_path"],
            reason=f"{relative} could not be read safely",
        ) from None
    try:
        text = snapshot.data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ReplaceError(
            code="UNREADABLE",
            missing=["old_path"],
            reason=f"{relative} is unreadable",
        ) from error
    return snapshot.data, text, snapshot.mtime


@dataclass
class ReplaceResult:
    old_path: str   # vault-relative, with .md
    new_path: str   # vault-relative, with .md
    warnings: list[str]
    old_ref: str | None = None
    new_ref: str | None = None
    creation: dict | None = None
    #: The commit of an existing newer page. `creation` is the one of a page that this call wrote.
    semantic: dict | None = None
    #: On a replay of a committed draft, the hash of the page that the draft wrote. A service reply reports it;
    #: `as_dict` leaves it out, so the typed tool's reply does not change.
    committed_content_hash: str | None = None
    input_omitted: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        value = {
            "old_path": self.old_path,
            "new_path": self.new_path,
            "warnings": self.warnings,
            "old_ref": self.old_ref,
            "new_ref": self.new_ref,
        }
        if self.input_omitted:
            value["input_omitted"] = list(self.input_omitted)
        if self.semantic is not None:
            value["semantic"] = self.semantic
        if self.creation is not None:
            value["creation"] = self.creation
            resolution = self.creation.get("vocabulary_resolution")
            if isinstance(resolution, dict):
                value["vocabulary_resolution"] = resolution
        return value


@dataclass
class ReplaceError(Exception):
    code: str
    missing: list[str]
    reason: str

    def as_dict(self) -> dict:
        return {"code": self.code, "missing": self.missing, "reason": self.reason}


def _legacy_replace(
    vault_root: Path,
    *,
    old_path: str,
    reason: str | None = None,
    today: dt.date | None = None,
    **note_kwargs,
) -> ReplaceResult:
    """Supersede `old_path` with a new page built from `note_kwargs`.

    `note_kwargs` are passed through to `note.note()` — same args, same
    validation, same writes (back-refs, index, log). On top of that, this
    function:
    - Refuses if old_path is in Sources/ or Evidence/ (append-only).
    - Refuses if old_path is already superseded.
    - Patches the new page's frontmatter to include `supersedes:`.
    - Patches the old page's frontmatter to flip status + add `superseded_by:`.
    """
    now = today or temporal.now()
    stamp_iso = temporal.stamp(now)

    # Resolve + validate old_path.
    old_resolved, rel_old_with_ext = _resolve_predecessor(vault_root, old_path)
    rel_old_no_ext = rel_old_with_ext.removesuffix(".md")

    # Load one content version of the old page for both eligibility and CAS.
    old_bytes, old_text, _old_mtime = _read_replace_source(
        vault_root,
        rel_old_with_ext,
    )
    old_frontmatter, _old_body, _old_frontmatter_text = parse_frontmatter(old_text)
    old_expected_hash = hashlib.sha256(old_bytes).hexdigest()

    if (
        lifecycle_statuses.Basis(vault_root).classify(
            old_frontmatter.get("status"), path=rel_old_with_ext, frontmatter=old_frontmatter
        ).require()
        == "superseded"
    ):
        raise ReplaceError(
            code="ALREADY_SUPERSEDED",
            missing=["old_path"],
            reason=(
                f"{rel_old_with_ext} is already marked status: superseded. "
                "Supersede the page that already supersedes it, or start fresh."
            ),
        )

    # Construct note()'s complete write plan without committing it yet. The
    # public note() path still commits normally when this private list is absent.
    note_writes: list[PlannedWrite] = []
    new_result = note_module._legacy_note(
        vault_root,
        today=today,
        _planned_writes=note_writes,
        **note_kwargs,
    )
    new_path_str = new_result.path  # vault-relative, with .md
    rel_new_no_ext = new_path_str.removesuffix(".md")
    rel_new_no_ext = managed_form(rel_new_no_ext)
    new_resolved = vault_root / new_path_str

    warnings: list[str] = list(new_result.warnings)

    # Inject `supersedes:` into the planned new page's frontmatter.
    new_page_write = next(write for write in note_writes if write.path == new_resolved)
    new_text = new_page_write.content
    old_link_target = render_wikilink_target(rel_old_no_ext, vault_root)
    new_text_updated = _inject_supersedes(new_text, old_link_target)
    if new_text_updated == new_text:
        warnings.append(
            "could not inject supersedes: into new page frontmatter — "
            "frontmatter shape unexpected"
        )
    new_page_write.content = new_text_updated

    # Patch old page: status -> superseded, add superseded_by, refresh updated.
    new_link_target = render_wikilink_target(rel_new_no_ext, vault_root)
    old_text_updated = _mark_superseded(old_text, new_link_target, stamp_iso)
    if old_text_updated == old_text:
        warnings.append(
            "could not patch old page frontmatter (status/superseded_by/updated) — "
            "manual fixup needed"
        )

    # Append a log entry naming the supersession explicitly.
    kb = kb_root(vault_root)
    log_file = kb / "log.md"
    log_write = next(
        (write for write in reversed(note_writes) if write.path == log_file),
        None,
    )
    if log_write is not None:
        log_body_parts = [
            f"Supersedes `{rel_old_no_ext}` via evermatter."
        ]
        if reason and reason.strip():
            log_body_parts.append(reason.strip())
        log_body = " ".join(log_body_parts)
        new_log = _prepend_replace_log_entry(
            log_write.content,
            date_iso=stamp_iso,
            rel_new_no_ext=rel_new_no_ext,
            body=log_body,
        )
        log_write.content = new_log
    elif log_file.exists():
        warnings.append("note write plan omitted log.md; skipped replace log entry")
    else:
        warnings.append(f"{managed_join('log.md')} missing; skipped replace log entry")

    writes = note_writes + [
        PlannedWrite(
            path=old_resolved,
            content=old_text_updated,
            expected_hash=old_expected_hash,
        )
    ]

    try:
        batch_atomic_write(writes, vault_root=vault_root)
    except ContentHashMismatchError as e:
        _purge_planned_note(vault_root, rel_new_no_ext)
        raise ReplaceError(
            code="STALE_SUPERSEDE",
            missing=["old_path"],
            reason=(
                f"{rel_old_with_ext} changed after supersession eligibility was read; "
                "retry against the current active page"
            ),
        ) from e
    except Exception as e:
        _purge_planned_note(vault_root, rel_new_no_ext)
        log.exception("supersession batch failed and was rolled back")
        warnings.append(f"supersession batch rolled back: {e}")
        raise

    rotate_note = rotate_log_if_needed(vault_root)
    if rotate_note:
        warnings.append(rotate_note)

    return ReplaceResult(
        old_path=rel_old_with_ext,
        new_path=new_path_str,
        warnings=warnings,
        old_ref=memory_refs.ReferenceIndex(vault_root).ref_for_path(rel_old_with_ext),
        new_ref=new_result.ref,
        input_omitted=new_result.input_omitted,
    )


def _purge_planned_note(vault_root: Path, rel_new_no_ext: str) -> None:
    """Remove note()'s pending resolver entry when its composed batch fails."""
    try:
        find_module.on_resolver_files_changed(
            vault_root, [rel_new_no_ext + ".md"], []
        )
    except Exception:  # noqa: BLE001 — purge is best-effort cleanup
        log.debug("resolver pending-purge failed", exc_info=True)


# ---------------- path resolution ----------------


def _resolve_kb_path(vault_root: Path, path: str) -> tuple[Path, str]:
    """Resolve a KB-relative path; return (absolute, normalized-relative-with-.md)."""
    if not path or not path.strip():
        raise ReplaceError(
            code="INVALID_PATH",
            missing=["old_path"],
            reason="old_path is empty",
        )
    # Shared with `edit._resolve` and the hosted protected-tree guard. See
    # `kbdir.kb_relative_form` for why this must not be inlined.
    candidate, rel = kb_page_target(vault_root, path)
    try:
        stored = resolve_stored_page_target(vault_root, rel)
        if stored is not None:
            return stored
        admit_write_target(vault_root, rel)
    except VaultPathError as refusal:
        code = "OLD_NOT_FOUND" if refusal.code == "NOT_FOUND" else refusal.code
        missing = ["old_path"] if refusal.code == "NOT_FOUND" else []
        raise ReplaceError(code=code, missing=missing, reason=refusal.reason) from None
    # The literal (NFKC) spelling may be absent because the on-disk name is a
    # different Unicode normalization -- a macOS-origin NFD name on a
    # byte-exact filesystem (Linux ext4) -- or it may sit beside such a twin.
    # Resolving never renames: see `reserved_paths.physical_spelling_refusal`.
    # A collision is refused even when the NFKC spelling exists, so reads and
    # writes agree on the path; a non-canonical name only when the NFKC
    # spelling does not open, because a normalization-insensitive filesystem
    # (APFS) opens it through the NFD name and that edit always worked.
    refusal = reserved_paths.physical_spelling_refusal(vault_root, rel)
    if refusal is not None and (refusal[0] == "AMBIGUOUS_PATH" or not candidate.exists()):
        from .get_page import path_withheld

        if path_withheld(vault_root, rel):
            # A withheld page answers exactly like a missing one.
            raise ReplaceError(
                code="OLD_NOT_FOUND",
                missing=["old_path"],
                reason=f"file does not exist: {rel}",
            )
        raise ReplaceError(code=refusal[0], missing=["old_path"], reason=refusal[1])
    try:
        resolved = candidate.resolve()
        resolved.relative_to(kb_root(vault_root).resolve())
        if not holds_managed_path(vault_root, resolved):
            raise ValueError(f"{resolved.name} is not managed content")
    except (ValueError, OSError) as e:
        raise ReplaceError(
            code="INVALID_PATH",
            missing=["old_path"],
            reason=f"path escapes {managed_root_label()}: {e}",
        ) from None
    from .governance import egress

    # A page the caller may not see is answered exactly as a missing one.
    if not candidate.exists() or egress.write_target_withheld(vault_root, rel):
        raise ReplaceError(
            code="OLD_NOT_FOUND",
            missing=["old_path"],
            reason=f"file does not exist: {rel}",
        )
    return candidate, rel


# ---------------- frontmatter surgery ----------------


# Match "---\n<frontmatter>\n---\n<body>" exactly as find.py does.
# The canonical pattern from `vault`: a private LF-only copy here silently
# refused every CRLF page, so `replace` reported success while leaving the
# old page unmarked and the new page's `supersedes` pointer unwritten.
_FM_PATTERN = _VAULT_FM_PATTERN


def _unchangeable(text: str, page: str, missing: list[str], otherwise: str) -> ReplaceError:
    """The refusal for a page whose frontmatter cannot change: what the strict parser finds wrong, else `otherwise`."""
    try:
        parse_frontmatter(text, strict=True)
    except FrontmatterError as error:  # such as a field that the page holds twice
        otherwise = f"{error.reason}, in {page}. Correct that, then repeat the call; nothing was written"
    return ReplaceError("INVALID_FRONTMATTER", missing, otherwise)


def _set_line(fm_text: str, key: str, value: str, page: str) -> str:
    """Give the frontmatter field `key` the value `value`, or add it. Refuse when that would change another field of `page`."""
    changed, count = re.subn(
        rf"^(['\"]?){key}\1[ \t]*:.*$", lambda _: f"{key}: {value}", fm_text, count=1, flags=re.MULTILINE,
    )
    # The pattern keeps the field's place, but YAML has rarer spellings of a key, and values of several lines. So the
    # parser judges the result, and removes the whole entry when anything but this field changed. A block that the
    # parser cannot read holds no fields to compare, and the pattern alone changes it.
    before, line, after = (parse_frontmatter(f"---\n{text}\n---\n")[0] for text in (fm_text, f"{key}: {value}", changed))
    if count and (not before or after == {**before, **line}):
        return changed
    cleared = _FM_PATTERN.match(set_frontmatter_entries(f"---\n{fm_text}\n---\n", (key,), {}) or "")
    if cleared is None and before:
        raise _unchangeable(
            f"---\n{fm_text}\n---\n", page, [],
            f"the `{key}` field of {page} cannot change without another field: its frontmatter shares a value between "
            "fields (`&` and `*`) or holds all fields in one `{...}`. Give each field a line and a value of its own, "
            "then repeat the call; nothing was written",
        )
    return (cleared.group(1) if cleared else fm_text).rstrip() + f"\n{key}: {value}"


def _inject_supersedes(text: str, rel_old_no_ext: str) -> str:
    """Add the old page to `supersedes` in the new page's frontmatter.

    The first old page is one link, and each further one extends a list. A field that holds something else
    comes back unchanged, and so does a page that lists the same link already.
    """
    m = _FM_PATTERN.match(text)
    if not m:
        return text
    link = f"[[{rel_old_no_ext}]]"
    fields = parse_frontmatter(text)[0]
    held = fields.get("supersedes")
    if isinstance(held, list) and held:
        return append_frontmatter_list_item(text, "supersedes", link)
    if held == link or not (held is None or isinstance(held, str) or held == []):
        return text
    if "supersedes" not in fields:
        return render_frontmatter_document(
            m.group(1).rstrip() + f"\nsupersedes: {header_links.link_value(rel_old_no_ext)}", m.group(2),
            newline=document_newline(text),
        )
    value = [held, link] if isinstance(held, str) and held.strip() else link
    return set_frontmatter_entries(text, ("supersedes",), {"supersedes": value}) or text


def _mark_superseded(text: str, rel_new_no_ext: str, date_iso: str) -> str:
    """Patch an old page's frontmatter: status=superseded, +superseded_by, refresh updated."""
    m = _FM_PATTERN.match(text)
    if not m:
        return text
    fm_text = m.group(1)
    body = m.group(2)
    new_link = f"[[{rel_new_no_ext}]]"

    fm_text = _set_line(_set_line(fm_text, "status", "superseded", "the older note"), "updated", date_iso, "the older note")

    # superseded_by — missing: add the key. Present: append through the shared
    # list helper, which leaves the page as it was when it cannot append safely.
    newline = document_newline(text)
    # Debt (K21): the writer names the field it adds; the same pointer rule repeats in the readers.
    if "superseded_by" in parse_frontmatter(text)[0]:
        marked = render_frontmatter_document(fm_text, body, newline=newline)
        linked = append_frontmatter_list_item(marked, "superseded_by", new_link)
        listed = parse_frontmatter(linked)[0].get("superseded_by")
        # All or nothing: status and `updated` without the pointer to the
        # successor would strand a reader on a page that names no replacement.
        return linked if isinstance(listed, list) and new_link in listed else text
    fm_text = fm_text.rstrip() + f"\nsuperseded_by:\n  - {header_links.link_value(rel_new_no_ext)}"
    return render_frontmatter_document(fm_text, body, newline=newline)


def _prepend_replace_log_entry(
    text: str, *, date_iso: str, rel_new_no_ext: str, body: str
) -> str:
    title = managed_relative(rel_new_no_ext)
    new_entry = f"## [{date_iso}] replace | {title}\n\n{body}\n"
    if new_entry in text:
        return text
    sep_idx = text.find(indexes.LOG_SEPARATOR)
    if sep_idx == -1:
        return text.rstrip() + "\n\n" + new_entry + "\n"
    insertion_point = sep_idx + len(indexes.LOG_SEPARATOR)
    return text[:insertion_point] + "\n" + new_entry + "\n" + text[insertion_point:]


def _stale_predecessor(rel_old_with_ext: str) -> ReplaceError:
    return ReplaceError(
        "STALE_EDIT",
        ["expected_hash"],
        f"{rel_old_with_ext} changed since you read it (expected_hash mismatch); read it again and retry",
    )


def _refuse_moved_predecessor(
    root: Path, rel_old_with_ext: str, expected_hash: str | None, known: tuple[str, str], error: Exception
) -> None:
    """Refuse a refused commit as `STALE_EDIT` when the predecessor now holds a version the caller never held.

    `known` is the version the caller held and the version this commit would write. A predecessor in either
    one is no proof of another writer, so the commit's own refusal stands.
    """
    if expected_hash is None:
        return
    try:
        current = hashlib.sha256(reserved_paths.read_generic_bytes(root, rel_old_with_ext).data).hexdigest()
    except (reserved_paths.ReservedPathLeafError, OSError):
        return
    if current not in known:
        raise _stale_predecessor(rel_old_with_ext) from error


@contextmanager
def _commit_refusals(root: Path, rel_old: str, expected_hash: str | None, known: tuple[str, str]) -> Iterator[None]:
    """Turn what the commit of a replacement refuses into this module's refusal; see `_refuse_moved_predecessor`."""
    try:
        yield
    except (relation_review.RelationReviewError, semantic_writes.SemanticWriteError) as error:
        _refuse_moved_predecessor(root, rel_old, expected_hash, known, error)
        raise ReplaceError(error.code, list(error.missing), error.reason) from error
    except OpError as error:
        # A predecessor that another writer changed during the batch refuses as a moved planned write.
        if error.code == "MUTATION_BUSY":
            _refuse_moved_predecessor(root, rel_old, expected_hash, known, error)
        raise


def _marked_predecessor(root: Path, old_text: str, rel_new: str, date_iso: str) -> str:
    """The old page's text, marked superseded by the page at `rel_new`.

    Committing the successor beside an unmarked predecessor would leave two active conclusions and report
    success, so a page that cannot be marked is refused before any write, by a preview too.
    """
    marked = _mark_superseded(old_text, render_wikilink_target(rel_new.removesuffix(".md"), root), date_iso)
    if marked == old_text:
        raise _unchangeable(
            old_text, "the older note", ["old_path"],
            "old page frontmatter could not be marked superseded safely "
            "(its superseded_by list is not extendable); nothing was written",
        )
    return marked


def _plan_replacement_log(
    root: Path, preflight: Any, *, rel_old: str, old_hash: str, rel_new: str, reason: str | None, date_iso: str,
    operation_token: str,
) -> LogWritePlan:
    """The log entry of a replacement: it stands under the new page, and names the old one and the reason."""
    from .relation_census import operation_provenance

    body = f"Supersedes `{rel_old.removesuffix('.md')}` via evermatter."
    if reason and reason.strip():
        body += " " + reason.strip()
    try:
        return plan_log_writes(
            root,
            date_iso=date_iso,
            op="replace",
            rel_path_no_ext=rel_new.removesuffix(".md"),
            body=body,
            operation_token=operation_token,
            provenance=operation_provenance(
                preflight, predecessor_path=rel_old, predecessor_content_hash=old_hash,
            ),
        )
    except (OSError, UnicodeError, ValueError) as error:
        raise ReplaceError(
            "LOG_PLAN_CONFLICT",
            [],
            "replacement log update could not be planned safely",
        ) from error


def _load_predecessor(root: Path, old_path: str, *, newer: bool = False) -> tuple[Path, str, bytes, str, Any]:
    """The page a supersession replaces, as `replace` reads it: its file, path, bytes, text and parsed page.
    With `newer` it is the existing page that takes the other's place.

    Refuses a missing, append-only or unreadable page, so the call and the commit refuse the same predecessor.
    """
    old_resolved, rel_old_with_ext = _resolve_predecessor(root, old_path, newer=newer)
    old_bytes, old_text, old_mtime = _read_replace_source(root, rel_old_with_ext)
    old_parsed = find_module._parse_page(
        old_resolved,
        old_mtime,
        root,
        content=old_bytes,
        resolved_relative=rel_old_with_ext,
    )
    if old_parsed is None:
        raise ReplaceError("UNREADABLE", ["old_path"], f"{rel_old_with_ext} is unreadable")
    return old_resolved, rel_old_with_ext, old_bytes, old_text, old_parsed


def _resolve_predecessor(root: Path, old_path: str, *, newer: bool = False) -> tuple[Path, str]:
    """The page to replace, or with `newer` the page to put in its place: both must be open to this caller's write."""
    from .vault import APPEND_ONLY_KB_SUBPATHS, in_append_only_tree

    resolved, rel = _resolve_kb_path(root, old_path)
    tree = in_append_only_tree(rel) or next(
        (name for name in APPEND_ONLY_KB_SUBPATHS if f"/{name}/" in f"/{rel}"), None,
    )
    if tree is not None:
        if newer:
            route = "An original does not replace a note: send the note that draws the newer conclusion from it."
        else:
            route = (
                "Save the correction with save_evidence."
                if tree == "Evidence" else "Capture a corrective source."
            ) + " Supersede a downstream note to revise its framing."
        raise ReplaceError("INVALID_REPLACE", [], f"{rel} is in {tree}/, which is append-only. {route}")
    if (protected := access.writable_reason(root, rel)) is not None:
        raise ReplaceError("READONLY_PROTECTED", [], protected)
    return resolved, rel


def require_predecessor_page(vault_root: Path, old_path: str) -> None:
    """Apply the commit's path, visibility, and append-only checks without reading the full page."""
    _resolve_predecessor(Path(vault_root), old_path)


@contextmanager
def _about_by() -> Iterator[None]:
    """Name `by` in a refusal of the page that takes the other's place, which the same readers load."""
    try:
        yield
    except ReplaceError as error:
        code = "NOT_FOUND" if error.code == "OLD_NOT_FOUND" else error.code
        raise ReplaceError(code, ["by"] if error.missing else [], error.reason) from error


def require_successor_page(vault_root: Path, by: str) -> None:
    """What `require_predecessor_page` checks of the older page, for the existing page that takes its place."""
    with _about_by():
        _resolve_predecessor(Path(vault_root), by, newer=True)


def predecessor_type(vault_root: Path, old_path: str) -> object | None:
    """The `type` of the page that `replace` would supersede, or None where `replace` refuses that page first."""
    try:
        return _load_predecessor(Path(vault_root), old_path)[4].frontmatter.get("type")
    except ReplaceError:
        return None


def replace(
    vault_root: Path,
    *,
    old_path: str,
    content: str,
    note_type: str,
    title: str,
    slug: str | None = None,
    project: str | None = None,
    projects: list[str] | None = None,
    sources: list[str] | None = None,
    tags: list[str] | None = None,
    topics: str | list[str] | None = None,
    status: str | None = None,
    severity: str | None = None,
    pattern_type: str | None = None,
    domain: str | None = None,
    started: str | None = None,
    duration: str | None = None,
    hypothesis: str | None = None,
    n: int | None = None,
    concluded: str | None = None,
    outcome: str | None = None,
    medium: str | None = None,
    recorded: str | None = None,
    published: str | None = None,
    host: str | None = None,
    editor: str | None = None,
    bridge_of: list[str] | None = None,
    bridge_scope: str | None = None,
    bridge_review: str | None = None,
    # Inert on this path, kept aligned with `note()` on purpose. `replace()`
    # calls `note(..., _return_prepared=True)`, which returns a `_PreparedNote`
    # BEFORE the advisory block that reads this flag, so the value has never
    # reached the suggestion pass and flipping it changed no behaviour. It is
    # held at the same default so that if `_return_prepared` handling ever
    # changes, a stale `True` here cannot silently reintroduce the cost.
    suggestions: bool = False,
    project_category: str | None = None,
    reason: str | None = None,
    today: dt.date | None = None,
    validate_only: bool = False,
    draft_id: str | None = None,
    draft_hash: str | None = None,
    draft_token: str | None = None,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
    vocabulary_decision: dict[str, Any] | None = None,
    expected_hash: str | None = None,
) -> ReplaceResult | semantic_writes.CreationPreflight | vocabulary_resolution.VocabularyPreparation:
    """Supersede through one successor-last semantic creation batch.

    `expected_hash` is the predecessor version the caller holds: its content hash or short id. When it
    is set, any other predecessor version refuses with `STALE_EDIT`, before the draft and at the commit.
    A draft replay that the predecessor's backlink proves is not refused.
    """
    root = Path(vault_root)
    old_resolved, rel_old_with_ext, old_bytes, old_text, old_parsed = _load_predecessor(root, old_path)
    rel_old_no_ext = rel_old_with_ext.removesuffix(".md")
    held = set(sensitivity_classes.held_keys(root))
    carried_classes = list(dict.fromkeys(
        key for key in map(registry.token, sensitivity_classes.classes_of(old_parsed.frontmatter))
        if key in held
    ))
    # The new page keeps the topics of the page it replaces, unless the caller sends its own; an empty list clears them.
    old_topics = old_parsed.frontmatter.get("topics")
    held_topics = [
        topic for topic in ([old_topics] if isinstance(old_topics, str) else old_topics if isinstance(old_topics, list) else [])
        if isinstance(topic, str) and topic.strip()
    ]
    try:
        basis = note_types.Basis(root)
        successor = basis.resolve_input(note_type).note_type
        semantic_writes.refuse_profile_supersession(
            root, old_parsed.frontmatter.get("type"), successor.key if successor is not None else note_type, basis=basis,
        )
    except semantic_writes.SemanticWriteError as error:
        # Nothing is missing from the call, so the refusal names no field; its reason names the call to make.
        raise ReplaceError(error.code, [], error.reason) from error

    status_basis = lifecycle_statuses.Basis(root)
    predecessor_class = status_basis.classify(
        old_parsed.frontmatter.get("status"),
        path=rel_old_with_ext,
        frontmatter=old_parsed.frontmatter,
    ).require()
    recovery_receipt = None
    predecessor_hash = hashlib.sha256(old_bytes).hexdigest()
    try:
        predecessor_guard = PathGuard.capture(
            root,
            rel_old_with_ext,
            leaf_policy="content",
            expected_content_hash=predecessor_hash,
            expected_content_size=len(old_bytes),
        )
    except PathGuardError as error:
        if expected_hash is not None and error.code in (PATH_GUARD_CHANGED, PATH_GUARD_CONTENT):
            raise _stale_predecessor(rel_old_with_ext) from error
        raise ReplaceError(error.code, ["old_path"], error.reason) from error
    exact_backlink = False
    if predecessor_class == "superseded":
        if draft_id is not None and draft_token is not None:
            try:
                token = semantic_writes.DraftToken.decode(draft_token)
                recovery_receipt = relation_review.load_creation_receipt(root, draft_id)
                supplied_token_hash = relation_review.draft_token_hash(draft_token)
            except (semantic_writes.SemanticWriteError, relation_review.RelationReviewError):
                recovery_receipt = None
            exact_backlink = bool(
                recovery_receipt is not None
                and recovery_receipt.schema_version == 2
                and recovery_receipt.page_identity == draft_id
                and recovery_receipt.page_path_at_review == token.destination
                and recovery_receipt.draft_hash == draft_hash
                and recovery_receipt.operation == "replacement"
                and recovery_receipt.draft_token_hash == supplied_token_hash
                and recovery_receipt.predecessor_path == rel_old_with_ext
                and token.writer == "note"
                and token.operation == "replacement"
                and _links_to(str(old_parsed.frontmatter.get("superseded_by", "")), token.destination)
            )
            if exact_backlink:
                predecessor_hash = recovery_receipt.predecessor_content_hash or predecessor_hash
    # A replay of this draft is the caller's own landed write, so it is never stale.
    if (
        not exact_backlink
        and expected_hash is not None
        and not page_ids.guard_matches(expected_hash, predecessor_hash)
    ):
        raise _stale_predecessor(rel_old_with_ext)
    if predecessor_class == "superseded" and not exact_backlink:
        raise ReplaceError("ALREADY_SUPERSEDED", ["old_path"], "old page is already superseded")

    old_link_target = render_wikilink_target(rel_old_no_ext, root)
    try:
        prepared = note_module.note(
            root,
            content=content,
            note_type=note_type,
            title=title,
            slug=slug,
            project=project,
            projects=projects,
            sources=sources,
            tags=tags,
            topics=topics,
            status=status,
            severity=severity,
            pattern_type=pattern_type,
            domain=domain,
            started=started,
            duration=duration,
            hypothesis=hypothesis,
            n=n,
            concluded=concluded,
            outcome=outcome,
            medium=medium,
            recorded=recorded,
            published=published,
            host=host,
            editor=editor,
            bridge_of=bridge_of,
            bridge_scope=bridge_scope,
            bridge_review=bridge_review,
            suggestions=suggestions,
            today=today,
            project_category=project_category,
            draft_id=draft_id,
            draft_hash=draft_hash,
            draft_token=draft_token,
            relation_disposition=relation_disposition,
            relation_review_hash=relation_review_hash,
            relation_review_reason=relation_review_reason,
            vocabulary_decision=vocabulary_decision,
            # A replacement holds the same material, so it keeps every class of the page it supersedes that
            # the registry holds, a deprecated one included: a revert never strips a label. A class the
            # registry no longer holds is not carried, and never stops the replacement.
            sensitivity=carried_classes or None,
            _carried_sensitivity=carried_classes,
            _carried_topics=held_topics,
            _return_prepared=True,
            _supersedes_target=old_link_target,
            _preflight_operation="replacement",
            _predecessor_path=rel_old_with_ext,
            _predecessor_content_hash=predecessor_hash,
        )
    except note_module.NoteError as error:
        if error.code == "DRAFT_ALREADY_COMMITTED" and recovery_receipt is not None:
            destination = semantic_writes.DraftToken.decode(draft_token).destination
            committed = relation_review.committed_output(error)
            return ReplaceResult(
                rel_old_with_ext,
                destination,
                ["replacement draft was already committed"],
                memory_refs.ReferenceIndex(root).ref_for_path(rel_old_with_ext),
                memory_refs.memory_ref(draft_id),
                {"applicability": "full", "mutated": False, "already_committed": True},
                committed_content_hash=committed[1] if committed is not None else None,
            )
        raise
    if isinstance(prepared, vocabulary_resolution.VocabularyPreparation):
        return prepared
    assert isinstance(prepared, note_module._PreparedNote)
    if prepared.preflight.applicability != "full":
        raise ReplaceError(
            "INACTIVE_SUCCESSOR",
            ["status"],
            "replacement successor must be an active governed compiled conclusion",
        )
    # The draft token pins the path date across the draft->commit gap (it is
    # already baked into `prepared.destination`); knowledge time is stamped at
    # commit, when the supersession actually happened.
    stamp_iso = temporal.stamp(today or temporal.now())
    if predecessor_class == "superseded" and recovery_receipt is not None:
        old_updated = old_text
    else:
        old_updated = _marked_predecessor(root, old_text, prepared.destination, stamp_iso)
    if validate_only:
        return prepared.preflight

    auxiliary = list(prepared.auxiliary_writes)
    log_file = managed_root(root) / "log.md"
    log_archive_dir = managed_root(root) / "_archive" / "logs"
    auxiliary = [
        write
        for write in auxiliary
        if write.path != log_file and write.path.parent != log_archive_dir
    ]
    log_plan = _plan_replacement_log(
        root, prepared.preflight, rel_old=rel_old_with_ext, old_hash=predecessor_hash, rel_new=prepared.destination,
        reason=reason, date_iso=stamp_iso, operation_token=prepared.draft_token,
    )
    auxiliary.extend(log_plan.writes)
    auxiliary.append(PlannedWrite(old_resolved, old_updated, guard=predecessor_guard))
    with _commit_refusals(root, rel_old_with_ext, expected_hash, (predecessor_hash, content_hash(old_updated))):
        committed = semantic_writes.commit_creation(
            root,
            preflight=prepared.preflight,
            auxiliary_writes=tuple(auxiliary),
            relation_disposition=relation_disposition,
            relation_review_hash=relation_review_hash,
            relation_review_reason=relation_review_reason,
            operation="replacement",
            predecessor_path=rel_old_with_ext,
            predecessor_content_hash=predecessor_hash,
        )
    if prepared.topic_plan is not None:
        prepared.topic_plan.record_promotions(root)
    return ReplaceResult(
        rel_old_with_ext,
        prepared.destination,
        [*prepared.warnings, *committed.receipt_warnings()],
        memory_refs.ReferenceIndex(root).ref_for_path(rel_old_with_ext),
        memory_refs.memory_ref(prepared.identity),
        committed.as_dict(),
        input_omitted=prepared.input_omitted,
    )


def replace_by_existing(
    vault_root: Path,
    *,
    old_path: str,
    by: str,
    reason: str | None = None,
    today: dt.date | None = None,
    validate_only: bool = False,
) -> ReplaceResult:
    """Supersede `old_path` by the existing page `by`: one guarded batch, and no text of either page changes.

    `validate_only` runs every check and plans both pages, and writes nothing. A call that repeats a replacement
    that already landed succeeds and writes nothing.
    """
    root = Path(vault_root)
    old_file, rel_old, old_bytes, old_text, older = _load_predecessor(root, old_path)
    with _about_by():
        _new_file, rel_new, new_bytes, new_text, newer = _load_predecessor(root, by, newer=True)
    if rel_new == rel_old:
        raise ReplaceError("INVALID_REPLACE", [], "`by` names the same note as the one to replace; name the newer note in `by`")
    if not newer.frontmatter:
        raise ReplaceError("INVALID_REPLACE", [], f"{rel_new} is not a note, so it cannot replace one; name a note in `by`")
    basis = lifecycle_statuses.Basis(root)
    old_class = _status_class(basis, older)
    refs = memory_refs.ReferenceIndex(root)
    result = ReplaceResult(rel_old, rel_new, [], refs.ref_for_path(rel_old), refs.ref_for_path(rel_new))
    if old_class == "superseded":
        if not (older.superseded_by and _names_page(root, older.superseded_by[0], rel_new)):
            raise ReplaceError("ALREADY_SUPERSEDED", ["old_path"], "old page is already superseded")
        result.semantic = {"path": rel_new, "mutated": False, "already_committed": True}
        return result
    try:
        semantic_writes.refuse_profile_supersession(root, older.frontmatter.get("type"), newer.frontmatter.get("type"))
    except semantic_writes.SemanticWriteError as error:
        raise ReplaceError(error.code, [], error.reason) from error
    _refuse_stale_pair(root, older, newer, new_class=_status_class(basis, newer))

    stamp_iso = temporal.stamp(today or temporal.now())
    old_updated = _marked_predecessor(root, old_text, rel_new, stamp_iso)
    old_hash = hashlib.sha256(old_bytes).hexdigest()
    linked = _inject_supersedes(new_text, render_wikilink_target(rel_old.removesuffix(".md"), root))
    if linked == new_text and not any(_names_page(root, link, rel_old) for link in newer.supersedes):
        raise _unchangeable(
            new_text, rel_new, [],
            f"the `supersedes` field of {rel_new} cannot take another link. Make it a list of links with edit_note "
            "set_fields, then repeat the call; nothing was written",
        )
    matched = _FM_PATTERN.match(linked)
    new_updated = linked if matched is None else render_frontmatter_document(
        _set_line(matched.group(1), "updated", stamp_iso, rel_new), matched.group(2), newline=document_newline(linked)
    )
    from . import semantic_contract, writer_lease
    from .vault_store import read as store_read

    with (
        semantic_contract.call_context("write"), writer_lease.declare_write_advisory(None),
        _commit_refusals(root, rel_old, None, (old_hash, content_hash(old_updated))),
    ):
        preflight = semantic_writes.preflight_existing(
            root, path=rel_new, after_source=new_updated, operation="edit", stamp=stamp_iso,
            expected_before_hash=hashlib.sha256(new_bytes).hexdigest(), validate_only=validate_only,
            status_basis=basis,
        )
        if preflight.applicability != "full":
            raise ReplaceError(
                "INACTIVE_SUCCESSOR", [],
                f"{_named(root, newer)} is not a note that draws a conclusion, so it cannot replace one. "
                "Send such a note as `by`. When the two pages say the same, archive the older one instead",
            )
        preflight.require_contract()
        try:
            old_guard = PathGuard.capture(
                root, rel_old, leaf_policy="content", expected_content_hash=old_hash, expected_content_size=len(old_bytes),
            )
        except PathGuardError as error:
            raise ReplaceError(error.code, ["old_path"], error.reason) from error
        with store_read.request_snapshot(root):
            log_plan = _plan_replacement_log(
                root, preflight, rel_old=rel_old, old_hash=old_hash, rel_new=rel_new, reason=reason, date_iso=stamp_iso,
                operation_token="replace:" + content_hash(f"{reason}\0{old_updated}\0{new_updated}"),
            )
        if log_plan.warning is not None:
            result.warnings.append(log_plan.warning)
        if linked == new_text and not log_plan.writes:
            result.warnings.append(
                "the reason is not kept: the newer note listed the older one already, so its history stays as it is, "
                "and the log takes no entry"
            )
        if validate_only:
            return result
        committed = semantic_writes.commit_existing(
            root,
            preflight=preflight,
            history_reason=reason,
            auxiliary_writes=(*log_plan.writes, PlannedWrite(old_file, old_updated, guard=old_guard)),
            derived_auxiliary_writes=tuple(("operation-log", write) for write in log_plan.writes),
            status_basis=basis,
        )
    result.warnings.extend(committed.receipt_warnings())
    result.semantic = committed.as_dict()
    return result


def _status_class(basis: lifecycle_statuses.Basis, page: Any) -> str:
    return basis.classify(page.frontmatter.get("status"), path=page.rel_path, frontmatter=page.frontmatter).require()


def _names_page(root: Path, link: str, rel: str) -> bool:
    """Whether a supersession link names the page at `rel`: by the path it writes, or by the vault's link rule."""
    return rel in find_module.successor_link_paths(root, link, resolver=None, visible=None) or rel in (
        find_module.successor_link_paths(root, link, resolver=find_module.shared_resolver(root), visible=None)
    )


def _named(root: Path, page: Any) -> str:
    """A page in a refusal: its title, and the reference that the caller can send."""
    return f"\u201c{page.title}\u201d ({memory_refs.ReferenceIndex(root).ref_for_path(page.rel_path) or page.rel_path})"


def _refuse_stale_pair(root: Path, older: Any, newer: Any, *, new_class: str) -> None:
    """Refuse a newer page that is not current, and an older one that still names a successor.

    Readers follow the first `superseded_by` link of a page, whatever its status, so both fields must be empty.
    A successor that the caller may not see is never told: the refusal then says only that the note is not current.
    """
    from . import context_views, evolution

    # The caller's own view, which recall uses to decide whether it may name the successor of a replaced lead.
    keep = context_views.CallerView.current(root).visible
    if new_class == "superseded":
        reason = f"{_named(root, newer)} is not current"
        current = evolution.current_version(root, newer, keep)
        if current is not None and current.rel_path == older.rel_path:
            reason += ": the note to replace already took its place"
        elif current is not None:
            reason += f": {_named(root, current)} replaced it. Send that note as `by`"
        raise ReplaceError("INACTIVE_SUCCESSOR", [], reason)
    if new_class != "live":
        raise ReplaceError(
            "INACTIVE_SUCCESSOR", [],
            f"{_named(root, newer)} is not current: its status is {newer.frontmatter.get('status')}. "
            "Send a current note as `by`, or set its status with edit_note set_fields first",
        )
    for page, code in ((newer, "INACTIVE_SUCCESSOR"), (older, "ALREADY_SUPERSEDED")):
        if not page.superseded_by:
            continue
        reason = f"{_named(root, page)} is not current"
        if evolution.links_shown(root, page.superseded_by, keep):
            reason += (
                ": its `superseded_by` still names a successor. If nothing replaced it, clear that field with "
                "edit_note set_fields (`superseded_by` to `[]`), then repeat the call"
            )
        raise ReplaceError(code, [], reason)
