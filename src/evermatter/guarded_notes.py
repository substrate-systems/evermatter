"""Guarded note operations: a service caller's read, create, supersede and status change of one note.

Each write binds to the version the caller holds (`expected_hash`), commits only a draft it previewed, and
answers a resend of its own landed write with that write. The four leaves are service commands, reached as
`notes.*` door operations; no agent listing names them. Each runs the existing note code for its effect.
"""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field

from . import record_history
from .cli_ops import OpError

#: The service feature that the four commands declare and discovery lists.
FEATURE = "guarded_notes"
#: The largest note text, in UTF-8 bytes, that a create or a supersede takes.
MAX_TEXT_BYTES = 262_144
#: The most revision-history entries one read returns: the history reader's own page bound.
MAX_HISTORY_PAGE = record_history.PAGE_MAX
DEFAULT_HISTORY_PAGE = 10

# nosemgrep: ep-word-set -- the three draft parameter names of the preview/commit protocol; closed API tokens.
_DRAFT_FIELDS = ("draft_id", "draft_hash", "draft_token")
# nosemgrep: ep-word-set -- the semantic contract's two finding codes for an absent or stale relation decision.
_REVIEW_DECISION_FINDINGS = frozenset({"RELATION_DISPOSITION_MISSING", "RELATION_DISPOSITION_STALE"})
# nosemgrep: ep-word-set -- the writer's own codes for a write whose guarded page moved before it landed.
_MOVED_TARGET_CODES = frozenset({"STALE_SEMANTIC_WRITE", "MUTATION_BUSY"})


def op_read_guarded_note(
    vault_root: Path,
    path: str,
    history_limit: Annotated[int, Field(ge=1, le=MAX_HISTORY_PAGE)] = DEFAULT_HISTORY_PAGE,
    history_continuation: str | None = None,
) -> dict:
    """Read one note with the content_hash that guards its next write, and one page of its revision history.

    Args:
        path: The note's path or memory ref.
        history_limit: Revision-history entries in this page.
        history_continuation: The continuation of the previous history page.
    """
    from . import compiled_history, lifecycle_statuses, memory_refs, source_corrections
    from . import page_names as page_names_module
    from .commands import _withheld_page_refusal, op_get
    from .governance import kept_secrets

    resolved = page_names_module.resolve_page(vault_root, path, serve_stale=True)
    try:
        resolved = source_corrections.speaking_path(vault_root, resolved)
    except source_corrections.SourceCorrectionUnavailable:
        raise _withheld_page_refusal(vault_root, path, resolved) from None
    # The history and the links are read below, once each; the read itself is the page alone.
    page = op_get(
        vault_root, path=resolved, frontmatter_only=False, include_history=False, links=False,
        include_raw=False, follow_corrections=False,
    )
    if not all(key in page for key in ("path", "frontmatter", "body", "content_hash")):
        # A release below the whole page cannot carry the hash a write binds to, so it answers as a missing page.
        raise _withheld_page_refusal(vault_root, path, resolved)
    frontmatter = page["frontmatter"]
    if kept_secrets.marked(page["path"], frontmatter):
        return kept_secrets.title_only(page)  # a Source takes no guarded write, so nothing here needs its hash
    status = frontmatter.get("status")
    return {
        "path": page["path"],
        "ref": page.get("ref") or memory_refs.ReferenceIndex(vault_root).ref_for_path(page["path"]),
        "frontmatter": frontmatter,
        "text": page["body"],
        "content_hash": page["content_hash"],
        "status": status,
        "status_class": lifecycle_statuses.Basis(vault_root).classify(
            status, path=page["path"], frontmatter=frontmatter
        ).lifecycle_class,
        "supersedes": _linked_notes(vault_root, "supersedes", frontmatter.get("supersedes")),
        "superseded_by": _linked_notes(vault_root, "superseded_by", frontmatter.get("superseded_by")),
        "revision_history": compiled_history.read(
            vault_root, path=page["path"], limit=history_limit, continuation=history_continuation
        ),
    }


def op_create_guarded_note(
    vault_root: Path,
    title: str,
    text: str,
    note_type: str = "insight",
    slug: str | None = None,
    project: str | None = None,
    projects: list[str] | None = None,
    sources: list[str] | None = None,
    tags: list[str] | None = None,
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
    project_category: str | None = None,
    summary: str | None = None,
    topics: str | list[str] | None = None,
    sensitivity: list[str] | None = None,
    validate_only: bool = False,
    draft_id: str | None = None,
    draft_hash: str | None = None,
    draft_token: str | None = None,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
) -> dict:
    """Create one note: preview it with validate_only, then commit the previewed draft.

    A commit needs the preview's draft_id, draft_hash and draft_token. Resending a committed draft returns
    its note with already_committed true. content_hash in a commit reply guards the next write.

    Args:
        text: The note's Markdown body.
        validate_only: Preview the draft; nothing is written.
        draft_id: From the preview; required to commit.
        draft_hash: From the preview; required to commit.
        draft_token: From the preview; required to commit.
        relation_disposition: reviewed_none when the preview reports reviewed_none_required.
        relation_review_hash: The preview's relation_review_hash.
        relation_review_reason: Why the note stands without a relation.
    """
    from .commands import op_remember

    _require_text_bound(text)
    draft = {"draft_id": draft_id, "draft_hash": draft_hash, "draft_token": draft_token}
    if not validate_only:
        _require_draft(draft)
    arguments = {
        "content": text, "title": title, "slug": slug, "note_type": note_type, "project": project,
        "projects": projects, "sources": sources, "tags": tags, "status": status, "severity": severity,
        "pattern_type": pattern_type, "domain": domain, "started": started, "duration": duration,
        "hypothesis": hypothesis, "n": n, "concluded": concluded, "outcome": outcome, "medium": medium,
        "recorded": recorded, "published": published, "host": host, "editor": editor,
        "bridge_of": bridge_of, "bridge_scope": bridge_scope, "bridge_review": bridge_review,
        "project_category": project_category, "summary": summary, "topics": topics, "sensitivity": sensitivity,
    }
    review = {
        "relation_disposition": relation_disposition,
        "relation_review_hash": relation_review_hash,
        "relation_review_reason": relation_review_reason,
    }
    if validate_only:
        try:
            # A draft_id sent with a preview pins the draft identity, as the leaf's own preview does.
            preview = op_remember(vault_root, **arguments, draft_id=draft_id, validate_only=True)
        except ValueError as error:
            raise _mapped(error, review) from error
        return _preview_reply(_without_vocabulary_preparation(preview))
    try:
        result = op_remember(vault_root, **arguments, **draft, **review)
    except ValueError as error:
        replay = _draft_replay(vault_root, error, draft_id=str(draft_id), draft_token=str(draft_token))
        if replay is not None:
            return replay
        raise _mapped(error, review) from error
    result = _without_vocabulary_preparation(result)
    return {
        "path": result["path"],
        "ref": result["ref"],
        "content_hash": result["creation"]["after_hash"],
        "already_committed": False,
        "warnings": list(result.get("warnings") or ()),
    }


def op_supersede_guarded_note(
    vault_root: Path,
    path: str,
    expected_hash: str,
    title: str,
    text: str,
    note_type: str,
    reason: str | None = None,
    slug: str | None = None,
    project: str | None = None,
    projects: list[str] | None = None,
    sources: list[str] | None = None,
    tags: list[str] | None = None,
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
    project_category: str | None = None,
    validate_only: bool = False,
    draft_id: str | None = None,
    draft_hash: str | None = None,
    draft_token: str | None = None,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
) -> dict:
    """Supersede one note with a new note, only while it still holds the version the caller read.

    Preview with validate_only, then commit the previewed draft. expected_hash is the content_hash of the
    version the caller holds; another version refuses with STALE_EDIT. Resending a committed draft returns its
    successor with already_committed true.

    Args:
        path: The note being superseded.
        expected_hash: The content_hash of the version the caller holds.
        text: The successor's Markdown body.
        reason: Why the note is superseded.
        validate_only: Preview the draft; nothing is written.
        draft_id: From the preview; required to commit.
        draft_hash: From the preview; required to commit.
        draft_token: From the preview; required to commit.
        relation_disposition: reviewed_none when the preview reports reviewed_none_required.
        relation_review_hash: The preview's relation_review_hash.
        relation_review_reason: Why the note stands without a relation.
    """
    from . import memory_refs
    from . import note as note_module
    from . import page_names as page_names_module
    from . import replace as replace_module
    from .commands import _leaf_error_message, _replacement_predecessor_hash

    _require_text_bound(text)
    draft = {"draft_id": draft_id, "draft_hash": draft_hash, "draft_token": draft_token}
    if not validate_only:
        _require_draft(draft)
    old_path = page_names_module.resolve_page(
        vault_root, path, prefer=page_names_module.prefer_editable, field="path"
    )
    # The typed supersede's own predecessor check: write admission, then a withheld page as a missing one.
    _replacement_predecessor_hash(vault_root, old_path)
    review = {
        "relation_disposition": relation_disposition,
        "relation_review_hash": relation_review_hash,
        "relation_review_reason": relation_review_reason,
    }
    try:
        result = replace_module.replace(
            vault_root, old_path=old_path, reason=reason, content=text, note_type=note_type, title=title,
            slug=slug, project=project, projects=projects, sources=sources, tags=tags, status=status,
            severity=severity, pattern_type=pattern_type, domain=domain, started=started, duration=duration,
            hypothesis=hypothesis, n=n, concluded=concluded, outcome=outcome, medium=medium,
            recorded=recorded, published=published, host=host, editor=editor, bridge_of=bridge_of,
            bridge_scope=bridge_scope, bridge_review=bridge_review, project_category=project_category,
            validate_only=validate_only, expected_hash=expected_hash, **draft, **review,
        )
    except (replace_module.ReplaceError, note_module.NoteError) as error:
        if not validate_only:
            replay = _draft_replay(vault_root, error, draft_id=str(draft_id), draft_token=str(draft_token))
            if replay is not None:
                return {
                    **replay,
                    "old_path": old_path,
                    "old_ref": memory_refs.ReferenceIndex(vault_root).ref_for_path(old_path),
                }
        raise _mapped(ValueError(_leaf_error_message(error)), review, cause=error) from error
    if validate_only:
        return _preview_reply(_without_vocabulary_preparation(result.as_dict()))
    if isinstance(result, replace_module.ReplaceResult) and result.committed_content_hash is not None:
        return _replayed(
            vault_root, path=result.new_path, ref=result.new_ref, content_hash=result.committed_content_hash,
        ) | {"old_path": result.old_path, "old_ref": result.old_ref}
    value = _without_vocabulary_preparation(result.as_dict())
    return {
        "path": value["new_path"],
        "ref": value["new_ref"],
        "content_hash": value["creation"]["after_hash"],
        "old_path": value["old_path"],
        "old_ref": value["old_ref"],
        "already_committed": False,
        "warnings": list(value.get("warnings") or ()),
    }


def op_set_guarded_note_status(
    vault_root: Path,
    path: str,
    expected_hash: str,
    status: str,
    why: str,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
) -> dict:
    """Set one note's status to a status its type declares, only while it holds the version the caller read.

    A status equal to the current one writes nothing. A restore to a live status can need a relation review:
    send relation_disposition reviewed_none with relation_review_reason. Use notes.supersede to supersede.

    Args:
        path: The note's path or memory ref.
        expected_hash: The content_hash of the version the caller holds.
        status: The status to set.
        why: Why the status changes.
        relation_disposition: reviewed_none when the note needs a relation review.
        relation_review_hash: Not needed for a status change.
        relation_review_reason: Why the note stands without a relation.
    """
    from . import lifecycle_statuses, memory_refs, note_types, page_ids, reserved_paths
    from . import page_names as page_names_module
    from .commands import op_edit_memory
    from .vault import parse_frontmatter

    rel = admit_status_target(
        vault_root,
        page_names_module.resolve_page(vault_root, path, prefer=page_names_module.prefer_editable, field="path"),
    )
    raw = reserved_paths.read_generic_bytes(vault_root, rel).data
    current_hash = hashlib.sha256(raw).hexdigest()
    if not page_ids.guard_matches(expected_hash, current_hash):
        raise _stale(rel)
    frontmatter = parse_frontmatter(raw.decode("utf-8"))[0]
    statuses = lifecycle_statuses.Basis(vault_root)
    if statuses.classify(frontmatter.get("status"), path=rel, frontmatter=frontmatter).lifecycle_class == "superseded":
        raise ValueError(f"ALREADY_SUPERSEDED: {rel} is superseded; change its successor instead")
    ref = memory_refs.ReferenceIndex(vault_root).ref_for_path(rel)
    if status == frontmatter.get("status"):
        return {"path": rel, "ref": ref, "content_hash": current_hash, "status": status, "warnings": []}
    definition = note_types.Basis(vault_root).resolve(frontmatter.get("type")).require()
    declared = definition.statuses if definition is not None else ()
    if status not in declared:
        raise ValueError(
            f"INVALID_NOTE: the note's type declares the statuses {list(declared)}, got {status!r}"
            " (missing: ['status'])"
        )
    if statuses.classify(status, path=rel, frontmatter=frontmatter).lifecycle_class == "superseded":
        raise ValueError(
            "INVALID_NOTE: a superseded status needs links on both notes; use notes.supersede"
            " (missing: ['status'])"
        )
    review = {
        "relation_disposition": relation_disposition,
        "relation_review_hash": relation_review_hash,
        "relation_review_reason": relation_review_reason,
    }
    operation = {"kind": "patch_frontmatter", "field": "status", "value": status,
                 "expected_hash": expected_hash, **{k: v for k, v in review.items() if v is not None}}
    try:
        result = op_edit_memory(vault_root, path=rel, why=why, operation=operation)
    except ValueError as error:
        if _codes(error) & _MOVED_TARGET_CODES and _current_hash(vault_root, rel) != current_hash:
            raise _stale(rel) from error
        raise _mapped(error, review) from error
    return {
        "path": rel,
        "ref": ref,
        # The hash of the bytes the edit wrote, not a read after it: a later writer's change is not this one's.
        "content_hash": (result.get("semantic") or {}).get("after_hash"),
        "status": status,
        "warnings": list(result.get("warnings") or ()),
    }


def recover_create_reply(vault_root: Path, kwargs: Mapping[str, Any]) -> dict | None:
    """The reply of a create commit whose writer kept only its portable receipt (`Command.recover_reply`).

    The receipt holds no leaf content. A preview bound to the draft's token renders the bytes that the commit
    wrote and writes nothing; the draft's receipt proves them, so the reply is a resend's reply. None when no
    receipt proves them.
    """
    from .commands import op_remember

    values = _leaf_values(op_create_guarded_note, vault_root, kwargs)
    if values is None or not all(values[name] for name in _DRAFT_FIELDS):
        return None
    try:
        op_remember(vault_root, **_note_fields(values), validate_only=True)
    except ValueError as error:
        return _draft_replay(
            vault_root, error, draft_id=str(values["draft_id"]), draft_token=str(values["draft_token"])
        )
    return None


def recover_supersede_reply(vault_root: Path, kwargs: Mapping[str, Any]) -> dict | None:
    """The reply of a supersede commit whose writer kept only its portable receipt (`Command.recover_reply`).

    As `recover_create_reply`: a preview of the committed draft proves the bytes that its commit wrote, also
    after another writer edited the successor (`DRAFT_ID_IN_USE`).
    """
    from . import memory_refs
    from . import note as note_module
    from . import page_names as page_names_module
    from . import replace as replace_module

    values = _leaf_values(op_supersede_guarded_note, vault_root, kwargs)
    if values is None or not all(values[name] for name in _DRAFT_FIELDS):
        return None
    old_path = page_names_module.resolve_page(
        vault_root, values["path"], prefer=page_names_module.prefer_editable, field="path"
    )
    fields = {name: value for name, value in _note_fields(values).items() if name != "path"}
    try:
        result = replace_module.replace(vault_root, old_path=old_path, **fields, validate_only=True)
    except (replace_module.ReplaceError, note_module.NoteError) as error:
        replay = _draft_replay(
            vault_root, error, draft_id=str(values["draft_id"]), draft_token=str(values["draft_token"])
        )
        if replay is None:
            return None
        return replay | {"old_path": old_path, "old_ref": memory_refs.ReferenceIndex(vault_root).ref_for_path(old_path)}
    if not isinstance(result, replace_module.ReplaceResult) or result.committed_content_hash is None:
        return None
    return _replayed(
        vault_root, path=result.new_path, ref=result.new_ref, content_hash=result.committed_content_hash,
    ) | {"old_path": result.old_path, "old_ref": result.old_ref}


def recover_status_reply(vault_root: Path, kwargs: Mapping[str, Any]) -> dict | None:
    """The reply of a status commit whose writer kept only its portable receipt (`Command.recover_reply`).

    The semantic writer keeps one history entry with each edit, so the one entry from the version the caller
    held names the hash that the commit wrote. None when the newest history page holds no such entry, or more
    than one, or is truncated.
    """
    from . import compiled_history, memory_refs, page_ids
    from . import page_names as page_names_module

    values = _leaf_values(op_set_guarded_note_status, vault_root, kwargs)
    if values is None:
        return None
    rel = admit_status_target(
        vault_root,
        page_names_module.resolve_page(vault_root, values["path"], prefer=page_names_module.prefer_editable, field="path"),
    )
    history = compiled_history.read(vault_root, path=rel, limit=MAX_HISTORY_PAGE)
    written = [
        revision["after_hash"] for revision in history["revisions"]
        if page_ids.guard_matches(values["expected_hash"], revision["before_hash"])
    ]
    if history["truncated"] or len(written) != 1:
        return None
    return {
        "path": rel,
        "ref": memory_refs.ReferenceIndex(vault_root).ref_for_path(rel),
        "content_hash": written[0],
        "status": values["status"],
        "warnings": [],
    }


def _leaf_values(leaf: Any, vault_root: Path, kwargs: Mapping[str, Any]) -> dict[str, Any] | None:
    """The leaf's arguments for `kwargs`, its defaults included, or None when they do not bind to it."""
    try:
        bound = inspect.signature(leaf).bind(vault_root, **kwargs)
    except TypeError:
        return None
    bound.apply_defaults()
    return {name: value for name, value in bound.arguments.items() if name != "vault_root"}


def _note_fields(values: Mapping[str, Any]) -> dict[str, Any]:
    """A create or supersede leaf's arguments as the note writer takes them, without `validate_only`."""
    return {("content" if name == "text" else name): value for name, value in values.items() if name != "validate_only"}


def admit_create_target(vault_root: Path, kwargs: Mapping[str, Any]) -> None:
    """Under a read view, admit a create's draft destination before a key or draft replay (`Command.admit_before_replay`)."""
    _admit_draft_destination(vault_root, kwargs, operation="create")


def admit_supersede_target(vault_root: Path, kwargs: Mapping[str, Any]) -> None:
    """Admit a supersede's predecessor, and under a read view its successor, before a key replay can answer for them
    (`Command.admit_before_replay`)."""
    from . import page_names as page_names_module
    from .commands import _replacement_predecessor_hash

    path = kwargs.get("path")
    if isinstance(path, str):
        _replacement_predecessor_hash(
            vault_root,
            page_names_module.resolve_page(vault_root, path, prefer=page_names_module.prefer_editable, field="path"),
        )
    _admit_draft_destination(vault_root, kwargs, operation="replacement")


def _admit_draft_destination(vault_root: Path, kwargs: Mapping[str, Any], *, operation: str) -> None:
    """Under a read view, admit the note that a draft token names before a replay can answer for it.

    The token is unsigned, so the call is a resend only when the draft's receipt proves that this draft committed
    (`relation_review.receipt_proves_commit`). The resend's note must pass both write checks of a view, from its
    path and bytes, or it refuses as a target this caller cannot use (`WRITE_REFUSED`). Any other token must name
    a destination that carries its draft's view tag (`connector_boundary.view_name_tag`), whatever lies there, so
    an outside page answers exactly as a missing one, and the leaf's view check decides the proposed note.
    """
    from . import relation_review, reserved_paths, semantic_writes
    from .cli_ops import target_unavailable
    from .governance import connector_boundary, egress, principal

    token = kwargs.get("draft_token")
    who = principal.effective_principal()
    if who.read_view is None or not isinstance(token, str):
        return
    try:
        destination = semantic_writes.DraftToken.decode(token).destination
    except semantic_writes.SemanticWriteError:
        return  # the leaf refuses the token
    draft_id = kwargs.get("draft_id")
    if not relation_review.receipt_proves_commit(
        vault_root, draft_id=draft_id, draft_token=token, draft_hash=kwargs.get("draft_hash"),
        destination=destination, operation=operation,
    ):
        try:
            tag = connector_boundary.view_name_tag(draft_id) if isinstance(draft_id, str) else None
        except ValueError:
            tag = None
        if tag is None or not Path(destination).stem.endswith(tag):
            raise ValueError("INVALID_DRAFT_TOKEN: draft token does not match this draft; preview it again")
        return
    try:
        written = reserved_paths.read_generic_bytes(vault_root, destination).data
    except (reserved_paths.ReservedPathLeafError, OSError):
        return
    # The two write checks of a view: the caller's own ceiling without the view, then the view scope decided
    # from the note's path and bytes (`require_in_view`), never from rows that a store derivation still owes.
    if egress.write_target_withheld(vault_root, destination, principal=who.without_read_view()):
        raise target_unavailable()
    try:
        connector_boundary.require_in_view(vault_root, destination, content=written)
    except OpError as error:
        if error.code != "READ_VIEW_WRITE_OUTSIDE":
            raise
        raise target_unavailable() from None


def admit_status_target(vault_root: Path, path: str) -> str:
    """The vault path an edit of `path` writes, after its write admission; a withheld page refuses as missing."""
    from . import edit as edit_module

    try:
        return edit_module.admitted_target(vault_root, path)
    except edit_module.EditError as error:
        raise ValueError(f"{error.code}: {error.reason}") from None


def admit_status_change(vault_root: Path, kwargs: Mapping[str, Any]) -> None:
    """Admit a status change's note before a key replay can answer for it (`Command.admit_before_replay`)."""
    from . import page_names as page_names_module

    path = kwargs.get("path")
    if not isinstance(path, str):
        return
    admit_status_target(
        vault_root,
        page_names_module.resolve_page(vault_root, path, prefer=page_names_module.prefer_editable, field="path"),
    )


def _require_text_bound(text: str) -> None:
    size = len(text.encode("utf-8"))
    if size > MAX_TEXT_BYTES:
        raise OpError(
            "CONTENT_TOO_LARGE",
            f"text is {size} UTF-8 bytes; the limit is {MAX_TEXT_BYTES}",
            "Shorten the note, or split it into notes that link to each other.",
        )


def _require_draft(draft: Mapping[str, Any]) -> None:
    missing = [name for name in _DRAFT_FIELDS if not draft.get(name)]
    if missing:
        raise ValueError(
            "INVALID_DRAFT_TOKEN: a commit needs the draft_id, draft_hash and draft_token of its preview; "
            f"preview with validate_only first (missing: {missing})"
        )


def _without_vocabulary_preparation(value: Any) -> Any:
    """The leaf's reply; a vocabulary preparation refuses, because a service caller never decides vocabulary."""
    if isinstance(value, Mapping) and "vocabulary_preparation" in value:
        raise OpError(
            "VOCABULARY_DECISION_REQUIRED",
            "the note needs a vocabulary decision that only the owner makes",
            "Ask the owner to decide the term through an agent, then send the call again.",
            # The refusal reply carries a producer's `diagnostics` to the caller; other details stay in the envelope.
            details={"diagnostics": {"vocabulary_preparation": value["vocabulary_preparation"]}},
        )
    return value


def _preview_reply(preview: Mapping[str, Any]) -> dict:
    return {
        "draft_id": preview["draft_id"],
        "draft_hash": preview["draft_hash"],
        "draft_token": preview["draft_token"],
        "path": preview["destination"],
        "relation_disposition": preview.get("relation_disposition"),
        "reviewed_none_required": bool(preview.get("reviewed_none_required")),
        "relation_review_hash": preview.get("relation_review_hash"),
        "relation_candidates": list(preview.get("relation_candidates") or ()),
        "candidates_truncated": bool(preview.get("candidates_truncated")),
    }


def _draft_replay(vault_root: Path, error: BaseException, *, draft_id: str, draft_token: str) -> dict | None:
    """The reply for a resend of a draft that already committed, or None when `error` is another refusal.

    The draft's receipt proves the hash of the bytes its commit wrote, also after another writer's edit.
    """
    from . import memory_refs, relation_review, semantic_writes

    committed = relation_review.committed_output(error)
    if committed is None:
        return None
    return _replayed(
        vault_root,
        path=semantic_writes.DraftToken.decode(draft_token).destination,
        ref=memory_refs.memory_ref(draft_id),
        content_hash=committed[1],
    )


def _replayed(vault_root: Path, *, path: str, ref: str | None, content_hash: str) -> dict:
    """A replay reply: the draft's own output, and the note's current hash when another writer changed it."""
    reply: dict[str, Any] = {
        "path": path, "ref": ref, "content_hash": content_hash, "already_committed": True, "warnings": [],
    }
    current = _visible_hash(vault_root, path)
    if current != content_hash:
        # None says the note is gone, or the caller may no longer see it: either way it no longer holds the draft.
        reply["current_content_hash"] = current
    return reply


def _visible_hash(vault_root: Path, rel: str) -> str | None:
    from .governance import egress

    if egress.write_target_withheld(vault_root, rel):
        return None
    return _current_hash(vault_root, rel)


def _current_hash(vault_root: Path, rel: str) -> str | None:
    from . import reserved_paths

    try:
        return hashlib.sha256(reserved_paths.read_generic_bytes(vault_root, rel).data).hexdigest()
    except (reserved_paths.ReservedPathLeafError, OSError):
        return None


def _stale(rel: str) -> ValueError:
    return ValueError(
        f"STALE_EDIT: {rel} changed since you read it (expected_hash mismatch); read it again and retry"
        " (missing: ['expected_hash'])"
    )


def _codes(error: BaseException | None) -> set[str]:
    """The structured codes along `error`'s cause chain."""
    codes: set[str] = set()
    while error is not None:
        code = getattr(error, "code", None)
        if isinstance(code, str):
            codes.add(code)
        elif isinstance(error, ValueError) and error.args and isinstance(error.args[0], str):
            codes.add(error.args[0].split(":", 1)[0])
        error = error.__cause__
    return codes


def _findings(error: BaseException | None) -> set[str]:
    found: set[str] = set()
    while error is not None:
        for finding in getattr(error, "validation_findings", ()) or ():
            code = getattr(finding, "code", None)
            if isinstance(code, str):
                found.add(code)
        error = error.__cause__
    return found


def _mapped(error: Exception, review: Mapping[str, Any], *, cause: BaseException | None = None) -> Exception:
    """`error`, or `INVALID_RELATION_REVIEW` when the contract refused only for a missing relation decision.

    The contract reports that refusal as a blocked write whose findings name the absent or stale decision; the
    service contract names it as a review refusal, so the caller sends the review fields.
    """
    chain = cause if cause is not None else error
    findings = _findings(chain)
    if "SEMANTIC_CONTRACT_BLOCKED" in _codes(chain) and findings and findings <= _REVIEW_DECISION_FINDINGS:
        missing = [name for name, value in review.items() if value is None and name != "relation_review_hash"]
        return ValueError(
            "INVALID_RELATION_REVIEW: the note has no qualifying relation and needs a reviewed-none decision; "
            "send relation_disposition=reviewed_none with relation_review_reason, and on a create or supersede "
            f"the preview's relation_review_hash (missing: {missing or ['relation_disposition']})"
        )
    return error


def _linked_notes(vault_root: Path, field: str, value: Any) -> list[dict[str, str | None]]:
    """Each note a supersession link names, as its path and ref; a link that does not resolve keeps a null ref.

    A restricted caller reads the marker as the path of a note that it may not see, or that is not there.
    """
    from . import find, memory_refs
    from .governance import egress
    from .vault import normalize_wikilink, writer_link_visibility

    links = value if isinstance(value, list) else [value] if isinstance(value, str) and value.strip() else []
    visible = writer_link_visibility(vault_root)
    index = memory_refs.ReferenceIndex(vault_root)
    by_view = egress.stored_values_by_view(vault_root)
    notes: list[dict[str, str | None]] = []
    for link in links:
        if not isinstance(link, str):
            continue
        canonical, warning = normalize_wikilink(
            link, vault_root, resolver_factory=lambda: find.shared_resolver(vault_root), visible=visible
        )
        target = canonical.split("#", 1)[0]
        target = target if target.endswith(".md") else f"{target}.md"
        if by_view is not None and any(by_view.frontmatter(field, text) != text or text == egress.UNAVAILABLE_REFERENCE
                                       for text in (link, target)):
            notes.append({"path": egress.UNAVAILABLE_REFERENCE, "ref": None})
            continue
        notes.append({"path": target, "ref": None if warning is not None else index.ref_for_path(target)})
    return notes
