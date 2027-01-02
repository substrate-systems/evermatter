"""Structured, guarded mutation of first-class semantic units."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from dataclasses import field as _field
from pathlib import Path
from typing import Any, Literal, assert_never, get_args
from urllib.parse import unquote

from . import (
    access,
    capabilities,
    context_refs,
    edit,
    markdown_regions,
    memory_refs,
    note_types,
    origin_bindings,
    page_ids,
    project_membership,
    provenance,
    relation_options,
    relation_registry,
    relation_review,
    request_budget,
    semantic_blocks,
    semantic_contract,
    semantic_index,
    semantic_kinds,
    semantic_labels,
    semantic_language_registry,
    semantic_units,
    semantic_writes,
    session_units,
    temporal,
    unicode_forms,
    unit_edges,
    unit_references,
    vault,
    word_match,
    working_set_currency,
)
from .cli_ops import OpError, find_or_create_note_steps, target_unavailable
from .governance import egress
from .kbdir import managed_form
from .mutation_timings import MutationTimings, write_timings_enabled
from .vault_store import mode as store_mode
from .vault_store import read as store_read
from .vault_store import relationships as stored_relationships
from .vault_store import unit_anchors

ObserveOperation = Literal[
    "add", "insert", "update", "remove", "validate", "supersede", "assess", "embed", "move"
]
_OPERATIONS: tuple[str, ...] = get_args(ObserveOperation)

#: The arguments that a refusal of this module is about, for each code that names them. A code that
#: is not here, such as a busy vault or a version that changed, says nothing about a value.
# nosemgrep: ep-word-dict -- this module's own closed refusal codes, each with its closed arguments.
_REFUSED_ARGUMENTS: Mapping[str, str] = {
    "INVALID_SEMANTIC_CATEGORY": "category",
    "UNSUPPORTED_SEMANTIC_KIND": "kind",
    "COMPACT_METADATA_REQUIRES_RICH_KIND": "kind",
    "COMPACT_RELATIONS_REQUIRE_RICH_KIND": "kind",
    "INVALID_SEMANTIC_TAG": "tags",
    "INVALID_SEMANTIC_CONTEXT": "context",
    "INVALID_SEMANTIC_RELATION": "relations",
    "RELATIONSHIP_END_NOT_FOUND": "relations",
    "INVALID_SEMANTIC_VERDICT": "verdict",
    "INVALID_SEMANTIC_AS_OF": "as_of",
    "INVALID_SEMANTIC_UNTIL": "until",
    "INVALID_SEMANTIC_CHECK_BY": "check_by",
    "INVALID_SEMANTIC_DATE_ORDER": "as_of until",
    "INVALID_SEMANTIC_ANCHOR": "id",
    "DUPLICATE_SEMANTIC_ANCHOR": "id",
    "SUPERSEDE_TARGET_NOT_FOUND": "unit unit_ref span",
    "SUPERSEDE_TARGET_AMBIGUOUS": "unit unit_ref span",
    "UNIT_NOT_FOUND": "unit unit_ref span",
    "STALE_UNIT_REFERENCE": "unit unit_ref span",
    "AMBIGUOUS_UNIT_REFERENCE": "unit unit_ref span",
}


def refused_arguments(code: str | None) -> frozenset[str]:
    """The arguments that a refusal with `code` was about; none where the code does not say it."""
    return frozenset(_REFUSED_ARGUMENTS.get(code or "", "").split())


_FENCE_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
_UPDATED_RE = re.compile(r"^updated:.*$", re.MULTILINE)
_TAG_RE = re.compile(r"^[^\s#]{1,64}$")
_ANCHOR_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?$")

#: The governed unit-metadata keys this command takes as arguments. The language's other
#: governed rows, such as a belief unit's credence, are written by hand and carried through
#: an edit as written, so this command never writes a belief on a holder's behalf.
# nosemgrep: ep-word-set -- this command's own argument names, fixed by its tool schema
_RICH_ONLY_ARGUMENT_KEYS = ("verdict", "check_by")
#: The two governed arguments that a compact call may carry: the server writes them on a rich
#: unit of the kind that has the `dated_default` trait. Every other governed argument refuses
#: the compact call.
# nosemgrep: ep-word-set -- this command's own argument names, fixed by its tool schema
_DATE_ARGUMENT_KEYS = ("as_of", "until")
_GOVERNED_ARGUMENT_KEYS = (*_RICH_ONLY_ARGUMENT_KEYS, *_DATE_ARGUMENT_KEYS)
#: The arguments of an edit that `_require_edit_request` reads beside the unit and the guards.
# nosemgrep: ep-word-set -- this command's own argument names, fixed by its tool schema
_REQUEST_ARGUMENTS = (
    "category", "content", "kind", "tags", "context", "relations",
    "verdict", "check_by", "as_of", "until", "id",
)
#: The operations that relocate a unit and edit none:
#: they take a destination and the home unit.
# nosemgrep: ep-word-set -- this command's own operation names, fixed by its tool schema
_RELOCATION_OPERATIONS = frozenset({"embed", "move"})
#: The operations that preview with `validate_only`;
#: an add or an update previews as `operation="validate"`.
# nosemgrep: ep-word-set -- this command's own operation names, fixed by its tool schema
_VALIDATE_ONLY_PREVIEWED = frozenset({"supersede", "assess", "remove"})
#: The operations that preview as `operation="validate"`.
# nosemgrep: ep-word-set -- this command's own operation names, fixed by its tool schema
_VALIDATE_PREVIEWED = frozenset({"add", "update"})


def previews_as_validate(operation: Any) -> bool:
    """Whether an `operation` of this name previews as `operation="validate"`: an add or update."""
    return str(operation or "").strip().lower() in _VALIDATE_PREVIEWED


def profile_preview_step(op: str) -> str:
    """The preview step that a profile page's `op` takes.

    `semantic_writes.require_profile_preview` names it in its refusal.
    """
    if op in _RELOCATION_OPERATIONS:
        return "relocate"
    if op in _VALIDATE_ONLY_PREVIEWED:
        return "observe_claim"
    return "observe" if op in _VALIDATE_PREVIEWED else "observe_other"


#: The arguments that a relocation refuses.
# nosemgrep: ep-word-set -- this command's own argument names, fixed by its tool schema
_RELOCATION_FORBIDDEN = (
    *_REQUEST_ARGUMENTS, "relation_disposition", "relation_review_hash", "relation_review_reason",
    "target_fingerprints",
)

#: Metadata rows this module renders from its own arguments. Every *other*
#: authored row is carried through a reconstruction with its value intact.
#:
#: "With its value intact" rather than "verbatim": the row is re-emitted under
#: the parser's normalized key spelling, so `- source-note: x` comes back as
#: `- source_note: x`. That normalization already happened at parse time and is
#: what every consumer downstream sees; the authored value itself is untouched.
#:
#: This set is the whole reason the update path is safe. `_render_unit` rebuilds
#: a rich unit from arguments, so before governed metadata existed, any row not
#: listed here was silently deleted by an unrelated edit. Preserving the
#: remainder — not just the governed keys — keeps that true for the next
#: governed key, and for a row an author wrote by hand that the parser simply
#: does not interpret. Markdown is canonical; a mutation tool does not get to
#: delete bytes it does not understand.
_OWNED_METADATA_KEYS: frozenset[str] = frozenset(
    {"category", "id", "tags", "context", "relations"}
) | frozenset(_GOVERNED_ARGUMENT_KEYS)


@dataclass(slots=True)
class ObserveMemoryError(ValueError):
    code: str
    reason: str
    remediation: str | None = None
    resolution: dict[str, Any] | None = None
    #: The refusal read the kind of a target unit, which an observation queued ahead can change.
    reads_target_unit: bool = False

    def __post_init__(self) -> None:
        ValueError.__init__(self, f"{self.code}: {self.reason}")

    def leaf_error(self) -> ValueError:
        """The leaf-contract refusal a caller reads: the code and reason, then the remediation."""
        message = f"{self.code}: {self.reason}"
        if self.remediation:
            message += f" Remediation: {self.remediation}"
        return ValueError(message)


def page_refusal(error: edit.EditError) -> ObserveMemoryError:
    """The refusal an observation gets when `edit.load_editable` refuses its page.

    An example is a page under Sources/.
    """
    code = "STALE_PARENT_HASH" if error.code == "STALE_EDIT" else error.code
    # An observation never creates its page, so a missing page has to be found or created first.
    remediation = None
    if code == "NOT_FOUND":
        remediation = f"No note has that title or path. {find_or_create_note_steps()}"
    return ObserveMemoryError(code, error.reason, remediation)


def _legacy_routing_remediation(resolution: dict[str, Any]) -> str:
    """Keep unsupported structural edits with the existing authorized owner."""
    return (
        f"Use the existing authorized edit owner for {resolution['path']}; "
        "read its current content and hash first. If this surface cannot edit it, "
        "report that limit. Do not create a dated child or migrate the page for this correction."
    )


def observe_memory(
    vault_root: Path,
    *,
    path: str,
    operation: ObserveOperation = "add",
    category: str | list[str] | None = None,
    content: str | None = None,
    kind: str | None = None,
    tags: list[str] | None = None,
    context: str | None = None,
    relations: list[dict[str, Any]] | None = None,
    verdict: str | None = None,
    check_by: str | None = None,
    as_of: str | None = None,
    until: str | None = None,
    id: str | None = None,
    unit_ref: str | None = None,
    unit: str | None = None,
    span: str | None = None,
    expected_fingerprint: str | None = None,
    expected_hash: str | None = None,
    expected_revision: int | None = None,
    transition_token: str | None = None,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
    reason: str | None = None,
    target_fingerprints: dict[str, str] | None = None,
    today: dt.date | None = None,
    validate_only: bool = False,
) -> dict[str, Any]:
    """Validate or atomically mutate one semantic unit in a compiled or entity page.

    `validate_only` previews a supersede, assess, remove, embed or move, as `validate` previews an add or
    update: the reply carries the transition token that the same call then commits with.
    """
    op = str(operation or "").strip().lower()
    _require_operation(op)
    if op in _RELOCATION_OPERATIONS:
        from . import unit_embeds, unit_moves

        _require_relocation_request(op, {
            "unit_ref": unit_ref, "unit": unit, "span": span, "validate_only": validate_only,
            "transition_token": transition_token,
            "category": category, "content": content, "kind": kind, "tags": tags,
            "context": context, "relations": relations, "verdict": verdict, "check_by": check_by,
            "as_of": as_of, "until": until, "id": id, "relation_disposition": relation_disposition,
            "relation_review_hash": relation_review_hash,
            "relation_review_reason": relation_review_reason,
            "target_fingerprints": target_fingerprints,
        })
        relocate = unit_embeds.embed if op == "embed" else unit_moves.move
        return relocate(
            vault_root,
            path=path,
            unit_ref=unit_ref,
            expected_hash=expected_hash,
            expected_revision=expected_revision,
            expected_fingerprint=expected_fingerprint,
            reason=reason,
            validate_only=bool(validate_only),
            transition_token=transition_token,
        )
    previewing = op == "validate" or bool(validate_only)
    store_edges = store_mode.store_mode_for_reads(vault_root)
    _require_edit_request(
        op, store_edges=store_edges, validate_only=validate_only,
        unit=unit, unit_ref=unit_ref, span=span,
        category=category, content=content, kind=kind, tags=tags, context=context,
        relations=relations,
        verdict=verdict, check_by=check_by, as_of=as_of, until=until, id=id,
        expected_hash=expected_hash, expected_fingerprint=expected_fingerprint,
    )
    proposal_mode = _proposal_mode(op, unit_ref=unit_ref, unit=unit)

    origin_block = None
    if content is not None:
        try:
            content, origin_block = origin_bindings.extract_origin_metadata(str(content))
        except provenance.OriginError as error:
            raise ObserveMemoryError(error.code, error.reason) from error

    alias = unit_anchors.lookup(vault_root, unit_ref) if unit_ref else None
    alias_admitted = alias is not None and alias.parent_path in egress.full_release_among(
        vault_root, (alias.parent_path,),
    )
    if alias is not None and alias_admitted:
        path = alias.parent_path
    try:
        editable = edit.load_editable(vault_root, path, expected_hash=expected_hash)
    except edit.EditError as error:
        if error.code in {"FRONTMATTER_REQUIRED", "OUTSIDE_GOVERNED_ROOT"}:
            # `load_editable` raised before resolving a canonical `rel_path`
            # (frontmatterless: found under the managed root but refused before
            # reading further; outside-governed-root: never found under
            # the managed root at all), so both resolutions below are derived
            # from the caller's own path text, normalised the same way
            # `edit._existing_page_outside_kb` normalises it (strip,
            # backslash to slash, lstrip leading "/", ".md" suffix) — one
            # shared normalised form for both branches. Casing is left as the
            # caller spelled it; the true on-disk casing is only known once a
            # governed read/edit actually succeeds against the page.
            given = _legacy_page_given_form(path)
            if error.code == "FRONTMATTER_REQUIRED":
                # Reachable only for a page `load_editable` already found
                # under the managed root, so re-root the given form the same
                # way `kbdir.kb_page_relative_form` would.
                rel_path = (
                    managed_form(given)
                )
            else:
                # `_existing_page_outside_kb` never returns a hit for a given
                # form that already starts with the KB prefix, so this is
                # exactly the vault-relative path of the real, outside-KB page.
                rel_path = given
            resolution = _legacy_edit_resolution(rel_path)
            raise ObserveMemoryError(
                error.code,
                error.reason,
                _legacy_routing_remediation(resolution),
                resolution=resolution,
            ) from error
        raise page_refusal(error) from error

    if not previewing and (unit is not None or unit_ref is not None or span is not None):
        from .write_intake_bound_target import remember_hash

        remember_hash(vault_root, editable.rel_path, editable.raw_hash)
    stored_page = store_read.owned_meta(vault_root, editable.rel_path) if store_edges else None
    if expected_revision is not None and (
        stored_page is None
        or type(expected_revision) is not int
        or stored_page.revision != expected_revision
    ):
        raise ObserveMemoryError(
            "STALE_PAGE_REVISION", "the parent does not have the expected revision; read it again",
        )
    if stored_page is not None and stored_page.sha256 != editable.raw_hash:
        raise ObserveMemoryError("STALE_PARENT_HASH", "the parent changed while it was read")
    current = semantic_index.selected_parent_index_state(
        vault_root,
        editable.rel_path,
        source=editable.raw_text if stored_page is not None else editable.original_text,
    )
    language = _page_language(current)
    current_unit = None
    if unit is not None:
        if op in {"supersede", "assess"}:
            bound = _bind_claim_id_or_text(
                vault_root, current.document, vault.parse_frontmatter(editable.original_text)[1], unit,
                definitions_unavailable=current.definitions_unavailable,
            )
            if bound is None:
                unit, span = None, unit
            else:
                unit_ref, expected_fingerprint = bound
        else:
            unit_ref, expected_fingerprint = _bind_unit_id(
                vault_root, current.document, unit,
                definitions_unavailable=current.definitions_unavailable,
            )
    if unit_ref:
        if alias is None:
            resolution = current.document.resolve_unit(
                unit_ref, expected_fingerprint=expected_fingerprint
            )
        elif alias_admitted:
            resolution = unit_anchors.resolve(
                current.document, unit_ref, alias, expected_fingerprint=expected_fingerprint
            )
        else:
            resolution = unit_anchors.hidden(unit_ref)
        if resolution.status != "found" or resolution.unit is None:
            if current.definitions_unavailable and (resolution.status == "missing" or (
                resolution.status == "stale" and resolution.actual_fingerprint is None
            )):
                raise ObserveMemoryError(
                    "REGISTRY_UNAVAILABLE",
                    "the selected vocabulary definitions required to resolve this unit "
                    "are unavailable",
                    "Restore admitted definitions and read the unit again.",
                )
            status = resolution.status
            if (
                store_edges
                and status == "missing"
                and semantic_units.fingerprint_bound_parent(unit_ref)
            ):
                status = "stale"
            code = {
                "stale": "STALE_UNIT_REFERENCE",
                "ambiguous": "AMBIGUOUS_UNIT_REFERENCE",
                "missing": "UNIT_NOT_FOUND",
            }.get(status, "UNIT_NOT_FOUND")
            raise ObserveMemoryError(
                code,
                f"unit reference is {status}; re-read the parent and retry",
            )
        current_unit = resolution.unit

    position_unit = current_unit if op == "insert" else None
    position_anchor = None
    if position_unit is not None:
        current_unit = None

    frontmatter, body, _ = vault.parse_frontmatter(editable.original_text)
    if current_unit is not None and proposal_mode in {"update", "remove"}:
        _guard_nested_observation_span(body, current_unit)
    reserved_anchors = set()
    historical_names = None
    if stored_page is not None:
        with store_read.snapshot(vault_root) as snapshot:
            reserved_anchors = stored_relationships.anchor_names(
                snapshot.connection, (editable.rel_path,),
            ).get(editable.rel_path, set())
        historical_names = unit_anchors.name_reservations(
            vault_root, current.document.parent_ref, stored_page.revision,
        )
    if "^" in body and (
        current_unit is None or current_unit.anchor is None or op == "supersede" or id is not None
    ):
        reserved_anchors.update(
            marker.name for marker in markdown_regions.obsidian_blocks(body).names
        )
    stored_arguments: tuple[unit_edges.Edge, ...] = ()
    target_anchor: str | None = None
    removed_unit = None
    dropped_relations: tuple[tuple[str, str], ...] = ()
    dropped_outcome: str | None = None
    lifted_frontmatter: list[tuple[str, str]] | None = None
    lift_resolver: Any = None
    dated_default_kind: str | None = None
    dated_fields: tuple[str, ...] = ()
    placement_outcome: str | None = None
    link_warnings: list[str] = []
    if proposal_mode == "remove":
        assert current_unit is not None
        after_body = _remove_unit(
            body,
            current_unit.span.start_offset,
            current_unit.span.end_offset,
        )
        removed_unit = current_unit
    elif op in {"supersede", "assess"}:
        page_projects = project_membership.page_projects(frontmatter)
        page_type = _page_type(frontmatter)
        existing_anchors: set[str | None] = {
            unit.anchor
            for unit in current.document.units
            if unit.anchor
        }
        existing_anchors.update(reserved_anchors)
        rel_registry = _relationship_registry(current)
        resolved = (
            _span_claim_target(
                body,
                str(span),
                current.document,
                existing_anchors,
                historical_names=historical_names,
                by_view=egress.stored_values_by_view(vault_root),
            )
            if span is not None
            else _resolved_claim(
                body, current_unit, existing_anchors, historical_names=historical_names
            )
        )
        if op == "supersede":
            assert content is not None
            superseding = _superseding_unit(
                vault_root, current.document, rel_registry, editable.rel_path, resolved.unit
            )
            if superseding is not None:
                raise _already_superseded(superseding)
            if _labels_the_line(language, kind, category, projects=page_projects, page_type=page_type):
                category, kind = kind if _omitted(category) else category, None
            if kind is not None:
                selected_kind = _select_kind(
                    language,
                    kind=kind,
                    current_unit=None,
                    projects=page_projects,
                    page_type=page_type,
                )
            elif resolved.kind is not None:
                selected_kind = resolved.kind
            else:
                selected_kind = semantic_kinds.replacement_kind()
            if selected_kind in semantic_kinds.compact_kinds():
                raise ObserveMemoryError(
                    "UNSUPPORTED_SEMANTIC_KIND",
                    "supersede writes a rich replacement unit; a compact "
                    "observation cannot carry a supersedes relation",
                )
            normalized_category = (
                _canonical_category(category)
                if category is not None and str(category).strip()
                else resolved.category
            )
            normalized_content = str(content).strip()
            if "[[" in normalized_content:
                normalized_content, link_warnings = vault.normalize_body_wikilinks(
                    normalized_content,
                    vault_root,
                    resolver=semantic_contract.save_resolver(vault_root),
                )
            normalized_tags = _canonical_tags(tags or [])
            normalized_context = _canonical_context(context)
            successor_relations = unit_edges.add_unit_edges(
                (unit_edges.supersession_edge(rel_registry, resolved.anchor),),
                _canonical_relations(relations or [], rel_registry),
            )
            normalized_relations = () if store_edges else successor_relations
            stored_arguments = successor_relations if store_edges else ()
            normalized_verdict = None
            normalized_check_by = None
            normalized_as_of = _canonical_date(as_of, "as_of") if as_of else None
            normalized_until = None
            preserved_metadata: tuple[tuple[str, str], ...] = ()
            target_anchor = _generated_anchor(
                selected_kind,
                normalized_category,
                normalized_content,
                normalized_tags,
                normalized_context,
                normalized_relations,
                existing_anchors,
                historical_names=historical_names,
            )
            rendered = _render_unit(
                kind=selected_kind,
                category=normalized_category,
                content=normalized_content,
                tags=normalized_tags,
                context=normalized_context,
                relations=normalized_relations,
                anchor=target_anchor,
                as_of=normalized_as_of,
            )
            after_body = semantic_units.apply_splices(body, resolved.edits)
            after_body = _append_rich(after_body, rendered)
        else:
            # assess changes verdict, check_by, or relations — never the claim's text.
            normalized_verdict = _resolve_verdict(verdict, resolved.unit, language)
            normalized_check_by = _resolve_check_by(check_by, resolved.unit)
            added_relations = _canonical_relations(relations or [], rel_registry)
            if store_edges:
                stored_arguments, added_relations = added_relations, ()
            normalized_category = resolved.category
            normalized_content = resolved.content
            if resolved.unit is not None and resolved.unit.form == "rich":
                _guard_nested_observation_span(body, resolved.unit)
                selected_kind = str(resolved.kind)
                if kind is not None and _select_kind(
                    language,
                    kind=kind,
                    current_unit=None,
                    projects=page_projects,
                    page_type=page_type,
                ) != selected_kind:
                    raise ObserveMemoryError(
                        "INVALID_OBSERVE_INPUT",
                        "assess keeps the unit's kind",
                    )
                normalized_tags = tuple(resolved.unit.tags)
                normalized_context = resolved.unit.context
                authored = tuple(
                    (relation.kind, relation.target) for relation in resolved.unit.relations
                )
                normalized_relations = unit_edges.add_unit_edges(authored, added_relations)
                stored_arguments = tuple(edge for edge in stored_arguments if edge not in authored)
                normalized_as_of = resolved.unit.as_of
                normalized_until = resolved.unit.until
                preserved_metadata = _preserved_metadata(resolved.unit)
                target_anchor = resolved.anchor
                rendered = _render_unit(
                    kind=selected_kind,
                    category=normalized_category,
                    content=_preserve_block_names(normalized_content, resolved.unit),
                    tags=normalized_tags,
                    context=normalized_context,
                    relations=normalized_relations,
                    anchor=target_anchor,
                    verdict=normalized_verdict,
                    check_by=normalized_check_by,
                    as_of=normalized_as_of,
                    until=normalized_until,
                    preserved=preserved_metadata,
                    heading_level=resolved.unit.level or 2,
                )
                after_body = _replace_unit(
                    body,
                    resolved.unit.span.start_offset,
                    resolved.unit.span.end_offset,
                    rendered,
                )
            elif (
                store_edges
                and stored_arguments
                and not (normalized_verdict or normalized_check_by)
                and resolved.unit is not None
                and resolved.unit.form == "compact"
                and (kind is None or _select_kind(
                    language,
                    kind=kind,
                    current_unit=None,
                    projects=page_projects,
                    page_type=page_type,
                ) == resolved.unit.kind)
            ):
                # A call that only links a plain line leaves the line as it is, under the same rules as
                # a new one: source citations go to the page's fields, and a store keeps other links.
                selected_kind = resolved.unit.kind
                normalized_tags = tuple(resolved.unit.tags)
                normalized_context = resolved.unit.context
                normalized_relations = ()
                normalized_as_of = None
                normalized_until = None
                preserved_metadata = ()
                target_anchor = resolved.anchor
                after_body = semantic_units.apply_splices(body, resolved.edits)
                lift_resolver = semantic_contract.save_resolver(vault_root)
                lifted_frontmatter = _liftable_frontmatter_targets(
                    current.definitions.snapshots["relations"].typed
                    if current.definitions is not None
                    else relation_registry.core_registry(),
                    stored_arguments,
                    vault_root=vault_root,
                    resolver=lift_resolver,
                )
                if lifted_frontmatter is not None:
                    stored_arguments = ()
            else:
                # A compact target has nowhere to put governed metadata, so an
                # assessment promotes it to a rich block at the body's end with
                # the same anchor; rewriting it in place under `## Observations`
                # would drop the compact lines below it into the new block.
                if kind is None:
                    raise ObserveMemoryError(
                        "COMPACT_METADATA_REQUIRES_RICH_KIND",
                        "governed unit metadata requires an explicit governed "
                        "non-observation kind",
                        _rich_kind_remediation(
                            language,
                            category=resolved.category,
                            projects=page_projects,
                            page_type=page_type,
                        ),
                    )
                selected_kind = _select_kind(
                    language,
                    kind=kind,
                    current_unit=None,
                    projects=page_projects,
                    page_type=page_type,
                )
                if selected_kind in semantic_kinds.compact_kinds():
                    raise ObserveMemoryError(
                        "UNSUPPORTED_SEMANTIC_KIND",
                        "assessment metadata requires a rich unit",
                    )
                normalized_tags = (
                    () if resolved.unit is None else tuple(resolved.unit.tags)
                )
                normalized_context = (
                    None if resolved.unit is None else resolved.unit.context
                )
                normalized_relations = unit_edges.add_unit_edges((), added_relations)
                normalized_as_of = None
                normalized_until = None
                preserved_metadata = ()
                target_anchor = resolved.anchor
                rendered = _render_unit(
                    kind=selected_kind,
                    category=normalized_category,
                    content=_preserve_block_names(normalized_content, resolved.unit),
                    tags=normalized_tags,
                    context=normalized_context,
                    relations=normalized_relations,
                    anchor=target_anchor,
                    verdict=normalized_verdict,
                    check_by=normalized_check_by,
                )
                after_body = _remove_unit(body, *resolved.span)
                after_body = _append_rich(after_body, rendered)
                removed_unit = resolved.unit
    else:
        assert content is not None
        page_projects = project_membership.page_projects(frontmatter)
        page_type = _page_type(frontmatter)
        kind = _kind_of_new_text(language, kind, category, projects=page_projects, page_type=page_type,
                                 needs_kind=_needs_kind(verdict, check_by, () if store_edges else relations))
        selected_kind = _select_kind(
            language,
            kind=kind,
            current_unit=current_unit if proposal_mode == "update" else None,
            projects=page_projects,
            page_type=page_type,
        )
        normalized_category = (
            _kept_categories(current_unit)
            if proposal_mode == "update" and _omitted(category)
            else _canonical_category(category)
        )
        normalized_content = str(content).strip()
        base_unit = current_unit if proposal_mode == "update" else None
        category_edit = (
            base_unit if base_unit is not None and selected_kind == base_unit.kind
            and normalized_category != _authored_categories(base_unit) else None
        )
        if "[[" in normalized_content and (
            category_edit is None or normalized_content != category_edit.content
        ):
            resolver = semantic_contract.save_resolver(vault_root)
            # Public reads show titles even when a legacy link uses an older spelling.
            if (
                category_edit is not None
                and normalized_content
                == vault.render_title_links(
                    category_edit.content,
                    vault_root,
                    resolver=resolver,
                    visible=vault.writer_link_visibility(vault_root),
                ).text
            ):
                normalized_content = category_edit.content
            else:
                normalized_content, link_warnings = vault.normalize_body_wikilinks(
                    normalized_content, vault_root, resolver=resolver,
                )
        reclassified = (
            category_edit
            if category_edit is not None and normalized_content == category_edit.content
            else None
        )
        normalized_tags = (
            tuple(reclassified.tags)
            if reclassified is not None and tags is None
            else _canonical_tags(tags or [])
        )
        normalized_context = (
            reclassified.context
            if reclassified is not None and context is None
            else _canonical_context(context)
        )
        normalized_verdict = (
            _verdict_of_new_text(verdict, language) if proposal_mode != "update"
            else _resolve_verdict(verdict, base_unit, language)
        )
        normalized_check_by = _resolve_check_by(check_by, base_unit)
        normalized_as_of = _resolve_governed_value(
            as_of, base_unit, key="as_of",
            normalize=lambda value: _canonical_date(value, "as_of"),
        )
        normalized_until = _resolve_governed_value(
            until, base_unit, key="until",
            normalize=lambda value: _canonical_date(value, "until"),
        )
        _require_date_order(normalized_as_of, normalized_until)
        dated_fields = _governed_names(as_of=normalized_as_of, until=normalized_until)
        if (
            kind is None
            and selected_kind in semantic_kinds.compact_kinds()
            and dated_fields
            and not (normalized_verdict or normalized_check_by)
        ):
            # Only dates, and no kind: a compact unit carries no rows, so the dates go on a rich
            # unit of the one kind the registry marks as the default for them. The decision comes
            # before the relations below, so links on this call are handled as for a rich unit.
            dated_default_kind = _dated_default_kind(language)
            selected_kind = dated_default_kind
        # add and update both render the unit's whole edge set, which the seam owns.
        normalized_relations = unit_edges.add_unit_edges(
            (), _canonical_relations(relations or [], _relationship_registry(current)))
        compact_kinds = semantic_kinds.compact_kinds()
        cited_edges: tuple[tuple[str, str], ...] = ()
        explicit_rich_kind = dated_default_kind is not None or bool(
            kind is not None
            and semantic_language_registry.normalize_label(kind) not in compact_kinds
        )
        if normalized_relations and not explicit_rich_kind:
            sent_metadata = _governed_names(
                verdict=normalized_verdict, check_by=normalized_check_by,
                as_of=normalized_as_of, until=normalized_until,
            )
            # A store refuses a compact unit's metadata below, with or without relations.
            if (sent_metadata and not store_edges and selected_kind in compact_kinds
                    and (base_unit is None or base_unit.form != "rich")):
                # The call's own metadata condemns a compact unit whatever its relations do, so it
                # is refused before the lift, as the busy reply refuses it from the arguments alone.
                raise _compact_metadata_refusal(
                    passed=sent_metadata,
                    kinds=_rich_kind_remediation(
                        language,
                        category=normalized_category,
                        projects=page_projects,
                        page_type=page_type,
                    ),
                    with_relations=True,
                    kind_named=kind is not None,
                )
            # A rich unit that keeps its kind on update carries its own relations, so only a unit
            # that is compact lifts a provenance link to the page.
            if selected_kind in semantic_kinds.compact_kinds():
                lift_resolver = semantic_contract.save_resolver(vault_root)
                lifted_frontmatter = _liftable_frontmatter_targets(
                    current.definitions.snapshots["relations"].typed
                    if current.definitions is not None
                    else relation_registry.core_registry(),
                    normalized_relations,
                    vault_root=vault_root,
                    resolver=lift_resolver,
                )
            if lifted_frontmatter is None and not store_edges:
                raise ObserveMemoryError(
                    "COMPACT_RELATIONS_REQUIRE_RICH_KIND",
                    "typed unit relations require an explicit governed non-observation kind",
                    _rich_kind_remediation(
                        language,
                        category=normalized_category,
                        projects=page_projects,
                        page_type=page_type,
                    ),
                )
            # Every relation is a provenance link to captured material, so the unit commits
            # compact and each target lands in its page field in the same atomic write. A store
            # keeps any other set of links as stored rows of the unit, below.
            if lifted_frontmatter is not None:
                cited_edges, normalized_relations = normalized_relations, ()
        if reclassified is not None and relations is None:
            normalized_relations = tuple(
                (edge.kind, edge.target) for edge in reclassified.relations
            )
        elif base_unit is not None and relations is None and base_unit.relations:
            # `relations` replaces on update, so a call that omits it removes every relation the
            # unit had. A list the caller sent, even an empty one, is its stated intent.
            dropped_relations = tuple((item.kind, item.target) for item in base_unit.relations)
        if store_edges:
            authored = (() if base_unit is None else
                        tuple((relation.kind, relation.target) for relation in base_unit.relations))
            supplied = normalized_relations
            supplied_set = set(supplied)
            registry = _relationship_registry(current)
            held = tuple(
                edge for edge in authored
                if edge in supplied_set or registry.has(edge[0], "replaces")
            )
            # A plain line has no `relations:` row, so there every link that stays is a stored one,
            # a replacement that the call did not send again included.
            plain = selected_kind in compact_kinds
            normalized_relations = () if plain else held
            stored_arguments = tuple(dict.fromkeys(
                (*(held if plain else ()), *(edge for edge in supplied if edge not in normalized_relations))
            ))
            # A citation that went to the page's fields is not lost, so it is not named as dropped.
            dropped_relations = _dropped_links(
                vault_root, editable.rel_path,
                tuple(edge for edge in authored if edge not in (*held, *cited_edges)), (*supplied, *cited_edges),
            )
        if dropped_relations:
            # The reply shows each target as this caller reads it in the page, and before the write:
            # afterwards the page no longer holds the line.
            shown = egress.page_lines_by_view(
                vault_root, editable.rel_path, [target for _, target in dropped_relations],
            )
            dropped_relations = tuple(
                (kind, target)
                for (kind, _), target in zip(dropped_relations, shown, strict=True)
            )
            dropped_outcome = _dropped_relations_outcome(
                dropped_relations, compact=selected_kind in semantic_kinds.compact_kinds(),
            )
        preserved_metadata = _preserved_metadata(base_unit)
        governed_passed = _governed_names(
            verdict=normalized_verdict,
            check_by=normalized_check_by,
            as_of=normalized_as_of,
            until=normalized_until,
        )
        if selected_kind in compact_kinds and (governed_passed or preserved_metadata):
            if base_unit is None or base_unit.form != "rich":
                # A compact unit, new or existing, carries no rows, so the only exits that apply
                # are a rich kind, or leaving the other fields out so a date takes the default kind.
                raise _compact_metadata_refusal(
                    passed=governed_passed,
                    kinds=_rich_kind_remediation(
                        language,
                        category=normalized_category,
                        projects=page_projects,
                        page_type=page_type,
                    ),
                    kind_named=kind is not None,
                )
            # Every exit named here has to actually exist. `verdict=""` and
            # `check_by=""` really do clear those rows, but no argument clears
            # an unowned row, so converting a unit that carries one means
            # editing the page to remove it first. Naming a remediation the
            # caller cannot perform is how a refusal becomes a dead end.
            raise ObserveMemoryError(
                "COMPACT_METADATA_REQUIRES_RICH_KIND",
                "governed unit metadata requires an explicit governed "
                "non-observation kind",
                "Compact observations carry no metadata rows. "
                + _rich_kind_remediation(
                    language,
                    category=normalized_category,
                    projects=page_projects,
                    page_type=page_type,
                )
                + (
                    ""
                    if any(str(value or "").strip() for value in (as_of, until))
                    # A date in this call is there to be kept, so converting the unit is no exit.
                    else " Or, to convert this unit to compact form, clear each governed field "
                    "by passing an empty string and remove any remaining "
                    "metadata rows by editing the page, since no argument clears a "
                    "row this tool does not own."
                ),
            )
        existing_anchors = {
            unit.anchor
            for unit in current.document.units
            if unit.anchor and unit is not current_unit
        }
        existing_anchors.update(reserved_anchors)
        if current_unit is not None:
            existing_anchors.discard(current_unit.anchor)
        keeping_name = current_unit is not None and id == current_unit.anchor
        requested_anchor = _requested_anchor(
            id, existing_anchors, historical_names=None if keeping_name else historical_names
        )
        target_anchor = requested_anchor or (
            current_unit.anchor
            if current_unit is not None and current_unit.anchor
            else _generated_anchor(
                selected_kind,
                normalized_category,
                normalized_content,
                normalized_tags,
                normalized_context,
                normalized_relations,
                existing_anchors, historical_names=historical_names,
            )
        )

        def render(heading_level: int) -> str:
            content = (
                normalized_content
                if compact
                else _preserve_block_names(normalized_content, current_unit)
            )
            return _render_unit(
                kind=selected_kind, category=normalized_category, content=content,
                tags=normalized_tags, context=normalized_context, relations=normalized_relations,
                anchor=target_anchor, verdict=normalized_verdict, check_by=normalized_check_by,
                as_of=normalized_as_of, until=normalized_until, preserved=preserved_metadata,
                heading_level=heading_level,
            )

        compact = selected_kind in semantic_kinds.compact_kinds()
        if position_unit is not None:
            after_body = _insert_after_unit(
                body, position_unit, render(position_unit.level or 2), compact=compact
            )
            if position_unit.anchor is None:
                position = _resolved_claim(
                    body,
                    position_unit,
                    existing_anchors | {target_anchor},
                    historical_names=historical_names,
                )
                position_anchor = position.anchor
                for start, stop, value in reversed(position.edits):
                    after_body = after_body[:start] + value + after_body[stop:]
        elif dated_default_kind is not None:
            insertion_body = body if current_unit is None else _remove_unit(
                body, current_unit.span.start_offset, current_unit.span.end_offset,
            )
            # A vault may use this heading for a rich unit that owns its descendants.
            page_language = semantic_language_registry.for_attached_projects(
                language, page_projects,
            )
            observation_heading = page_language.resolve_heading("Observations", page_type=page_type)
            nested_body = (
                _place_dated_block(insertion_body, render(3))
                if observation_heading.resolved is None
                else None
            )
            if nested_body is None:
                after_body = _append_visible_record(insertion_body, render(2))
                placement_outcome = _end_placement_notice(previewing)
            else:
                after_body = nested_body
        elif current_unit is not None and proposal_mode == "update":
            start, end = current_unit.span.start_offset, current_unit.span.end_offset
            depth = current_unit.level or 2
            section = _observation_section_containing(body, start) if depth > 2 else None
            if section is not None and compact:
                after_body = _add_compact(
                    _remove_unit(body, start, end), render(2), section_start=section.start,
                )
            elif section is not None:
                rendered = render(depth)
                if _fits_nested_block(rendered, depth):
                    after_body = _replace_unit(body, start, end, rendered)
                else:
                    after_body = _append_visible_record(_remove_unit(body, start, end), render(2))
                    placement_outcome = _end_placement_notice(previewing)
            elif current_unit.form == "compact" and not compact:
                # A promoted compact line cannot become a rich block in place:
                # the compact lines after it would fall inside the new block.
                # The line leaves and the block lands at the body end instead.
                after_body = _append_rich(
                    _remove_unit(
                        body,
                        current_unit.span.start_offset,
                        current_unit.span.end_offset,
                    ),
                    render(2),
                )
            else:
                after_body = _replace_unit(
                    body,
                    current_unit.span.start_offset,
                    current_unit.span.end_offset,
                    render(2),
                )
        else:
            after_body = (
                _add_compact(body, render(2)) if compact else _append_rich(body, render(2))
            )

    # What the governed parser must read back for the rendered unit; a remove renders none.
    expected_unit: dict[str, Any] | None = None if proposal_mode == "remove" else {
        "kind": selected_kind,
        "category": normalized_category,
        "content": normalized_content,
        "tags": normalized_tags,
        "context": normalized_context,
        "relations": normalized_relations,
        "anchor": target_anchor,
        "verdict": normalized_verdict,
        "check_by": normalized_check_by,
        "as_of": normalized_as_of,
        "until": normalized_until,
        "preserved": preserved_metadata,
    }
    if origin_block is not None:
        after_body = origin_block + "\n\n" + after_body
    # Validation and its commit render the same authored day, including across midnight.
    pinned = temporal.parse(semantic_writes.transition_token_stamp(transition_token))
    authored_day = today or (pinned.day if pinned is not None else dt.date.today())
    fm_text = editable.fm_text
    lifted_cited: list[str] = []
    if lifted_frontmatter:
        fm_text, lifted_cited, lift_warnings = _lift_frontmatter_targets(
            fm_text,
            frontmatter,
            lifted_frontmatter,
            vault_root=vault_root,
            resolver=lift_resolver,
        )
        link_warnings.extend(lift_warnings)
    lifted_outcome = (
        _lifted_relations_outcome(lifted_cited, preview=previewing) if lifted_cited else None
    )
    dated_default_outcome = (
        _dated_default_outcome(dated_fields, preview=previewing)
        if dated_default_kind is not None
        else None
    )
    replaced_outcome = None
    if op == "supersede":
        by_view = egress.stored_values_by_view(vault_root)
        replaced = resolved.content if by_view is None else by_view([resolved.content])[0]
        replaced_outcome = _replaced_outcome(replaced, preview=previewing)
    relationship_plan = None
    replace_stored = proposal_mode == "update" and relations is not None
    old_unit = resolved.unit if op == "assess" else current_unit
    # The links this call names for one existing unit: an assess adds them,
    # an update states the full list.
    requested_links = (
        len(set(_canonical_relations(relations or [])))
        if op == "assess" or proposal_mode == "update" else 0
    )
    # An origin sent with the text is a change of its own: the page has to take the block.
    unchanged_unit = origin_block is None and bool(
        (requested_links or (store_edges and (stored_arguments or proposal_mode == "update")))
        and old_unit is not None and expected_unit is not None
        and _unchanged_unit(old_unit, expected_unit)
    )
    if unchanged_unit:
        after_body = body
    if (
        stored_page is not None
        and removed_unit is not None
        and proposal_mode == "remove"
        and removed_unit.anchor
    ):
        relationship_plan = unit_edges.plan_retire(
            vault_root, (editable.rel_path, removed_unit.anchor, current.parent_ref), reason=reason,
        )
    elif (store_edges and target_anchor is not None
            and (stored_arguments or replace_stored)):
        predecessor_anchor = resolved.unit.anchor if op == "supersede" and resolved.unit else None
        try:
            after_body, relationship_plan = _plan_stored_relationships(
                vault_root, editable, current, after_body, target_anchor, stored_arguments,
                selected_kind=selected_kind, replacing=replace_stored, reason=reason,
                predecessor_anchor=predecessor_anchor,
            )
        except OpError as error:
            raise ObserveMemoryError(error.code, error.message, error.remediation) from error
    kept_links = relationship_plan.kept if replace_stored and relationship_plan is not None else ()
    link_warnings.extend(
        f"The link {kind} -> {target} stays: an edit does not remove it."
        for kind, target in kept_links
    )
    after_source = (
        editable.raw_text
        if (relationship_plan is not None or unchanged_unit) and after_body == body
        and fm_text == editable.fm_text and origin_block is None
        else _rebuild_source(editable.original_text, fm_text, after_body, today=authored_day)
    )
    # One collector spans preflight+commit, so the response accounts for the
    # whole governed write rather than two unrelated halves. `validate` never
    # commits, so it stays entirely uninstrumented and byte-identical.
    timings = MutationTimings() if not previewing else None
    source_unit = resolved.unit if op in {"supersede", "assess"} else current_unit
    try:
        try:
            with semantic_contract.call_context("write"):
                preflight = semantic_writes.preflight_existing(
                    vault_root,
                    path=editable.rel_path,
                    after_source=after_source,
                    operation="observe",
                    profile_step=profile_preview_step(op),
                    # The semantic seam is keyed on the newline-normalized logical
                    # source, so hand it that hash instead of forwarding the
                    # caller's `expected_hash`, which is over the file's raw bytes.
                    # `load_editable` has already enforced the caller's guard
                    # against those bytes; forwarding it again made one parameter
                    # carry two conventions, which no single value satisfies on a
                    # CRLF page. Matches what `edit` passes at the same seam.
                    expected_before_hash=editable.raw_hash,
                    transition_token=transition_token,
                    relation_disposition=relation_disposition,
                    relation_review_hash=relation_review_hash,
                    relation_review_reason=relation_review_reason,
                    validate_only=previewing,
                    stamp=temporal.stamp(authored_day),
                    timings=timings,
                    relationship_plan=relationship_plan,
                    retire_units=(removed_unit.unit_ref,)
                    if removed_unit is not None and removed_unit.unit_ref
                    else (),
                    about_unit=source_unit,
                )
        except semantic_writes.SemanticWriteError as error:
            raise ObserveMemoryError(error.code, error.reason) from error

        anchor_target = source_unit or position_unit
        access_tier = access.access_tier(vault_root, editable.rel_path)
        if access_tier != access.TIER_READ_WRITE:
            if egress.caller_restricted(vault_root):
                # Other writers keep the access tier private from this caller too.
                raise target_unavailable()
            if (
                stored_page is not None
                and anchor_target is not None
                and anchor_target.anchor is None
                and op != "remove"
            ):
                raise ObserveMemoryError(
                    "UNIT_PAGE_NOT_WRITABLE",
                    f"The unit needs an anchor in {editable.rel_path}, which cannot be edited.",
                )
            # Same refusal code as an untyped page (compatibility), but a caller
            # cannot act on this one the way it can act on schema history: the
            # tier itself forbids the write, whatever the page's compiled type,
            # so no `resolution` is offered here.
            tools = capabilities.active_tools_text("observe_memory")
            raise ObserveMemoryError(
                "OBSERVE_TARGET_NOT_WRITABLE_COMPILED_PAGE",
                f"{tools} only mutates writable compiled pages",
                f"This page's access tier is {access_tier!r}, which is "
                f"policy-protected; {tools} has no override for it, "
                "regardless of the page's compiled type.",
            )
        # The authored type is looked up as written; a withheld definition refuses.
        note_type = note_types.Basis(vault_root).resolve(preflight.before.page_type).require()
        if note_type is None or not note_types.accepts_unit_writes(note_type):
            resolution = _legacy_edit_resolution(editable.rel_path)
            raise ObserveMemoryError(
                "OBSERVE_TARGET_NOT_WRITABLE_COMPILED_PAGE",
                f"{capabilities.active_tools_text('observe_memory')} only mutates "
                "writable compiled and entity pages",
                _legacy_routing_remediation(resolution),
                resolution=resolution,
            )

        proposed_unit = (
            _unit_by_anchor(preflight.after.document, target_anchor)
            if expected_unit is None
            else _round_tripped_unit(preflight.after.document, expected_unit)
        )
        suffix_read = (
            _suffix_read_fields(proposed_unit, expected_unit["tags"], expected_unit["context"])
            if expected_unit is not None
            else None
        )
        suffix_outcome = (
            _suffix_read_outcome(suffix_read, preview=previewing)
            if suffix_read is not None
            else None
        )

        if target_fingerprints is not None:
            # An episode correction must not change a different claim after target drift.
            # A refusal costs this leaf a re-read; ordinary page/heading edits keep their route.
            if not isinstance(target_fingerprints, dict):
                raise ObserveMemoryError(
                    "INVALID_UNIT_TARGETS", "target_fingerprints must be an object"
                )
            guards = []
            targets = {}
            for fact in semantic_contract.writer_authored_facts(
                preflight.after, preflight.after_corpus
            ):
                if fact.logical_source_ref != getattr(proposed_unit, "unit_ref", None):
                    continue
                if not semantic_contract.page_relation_has(
                    preflight.after, preflight.after_corpus, fact.canonical_relation, "corrects"
                ):
                    continue
                if fact.target_unit_status != "found" or fact.logical_target_ref is None:
                    raise ObserveMemoryError(
                        "EXACT_UNIT_TARGET_REQUIRED",
                        "a corrective target must name one current unit",
                    )
                targets[fact.logical_target_ref] = fact.target_unit_fingerprint
                state = preflight.after_corpus.pages[fact.logical_target_path]
                source, guard = vault.read_guarded_text(vault_root, Path(vault_root) / state.path)
                before_hash = preflight.before_corpus.pages[state.path].source_hash
                if vault.content_hash(source) != before_hash:
                    raise ObserveMemoryError(
                        "STALE_UNIT_TARGET", "a corrective target changed; read it again"
                    )
                if state.path != preflight.path:
                    guards.append(guard)
            if targets != target_fingerprints:
                raise ObserveMemoryError(
                    "STALE_UNIT_TARGET", "exact corrective target fingerprints do not match"
                )
            preflight = replace(preflight, read_dependency_guards=tuple(guards))

        # A write that changes neither the page nor a stored link has no transition to commit: its
        # before and after state are equal, which the lifecycle slot refuses. Everything else a call
        # can ask for shows in the page or the plan, except a review decision, which the reply names
        # as not recorded. The preflight above still refused a token of other bytes.
        nothing_changed = preflight.after_source == editable.raw_text and (
            relationship_plan is None
            or (relationship_plan.change is None and not relationship_plan.writes)
        )
        if nothing_changed and not previewing:
            link_warnings.extend(_unrecorded_review_warnings(preflight))
        if previewing or nothing_changed:
            unchanged = _result(
                operation=op,
                path=editable.rel_path,
                before_hash=editable.raw_hash,
                after_hash=vault.content_hash(preflight.after_source),
                mutated=False,
                unit=proposed_unit,
                removed_unit=removed_unit,
                semantic=preflight.as_dict(),
                dropped_relations=dropped_relations,
                dropped_outcome=dropped_outcome,
                lifted_cited=lifted_cited,
                lifted_outcome=lifted_outcome,
                dated_default_kind=dated_default_kind,
                dated_default_outcome=dated_default_outcome,
                placement_outcome=placement_outcome,
                replaced_outcome=replaced_outcome,
                suffix_read=suffix_read,
                suffix_outcome=suffix_outcome,
                warnings=link_warnings,
            )
            if previewing:
                return {**unchanged, "nothing_to_change": True} if nothing_changed else unchanged
            # No commit wraps a write that changed nothing, so the reply states that itself and
            # keeps the write's own record apart.
            return _nothing_changed_reply(unchanged, links=requested_links, kept=bool(kept_links))

        if stored_page is not None:
            from .vault_store.write import Expect

            alias_anchor = resolved.anchor if op == "supersede" else target_anchor
            landings = (
                list(relationship_plan.anchor_landings) if relationship_plan is not None else []
            )
            if source_unit is not None and source_unit.anchor is None and source_unit.unit_ref:
                if alias_anchor is None:
                    taken = {item.anchor for item in current.document.units} | reserved_anchors
                    alias_anchor = _resolved_claim(
                        body, source_unit, taken, historical_names=historical_names
                    ).anchor
                landings.append(
                    unit_anchors.AnchorLanding.proposed(
                        source_unit.unit_ref,
                        editable.rel_path,
                        alias_anchor,
                        current.parent_ref,
                        require_projected=False,
                        semantic_fingerprint=source_unit.fingerprint,
                    )
                )
            if position_anchor is not None and position_unit is not None and position_unit.unit_ref:
                landings.append(
                    unit_anchors.AnchorLanding.proposed(
                        position_unit.unit_ref,
                        editable.rel_path,
                        position_anchor,
                        current.parent_ref,
                        require_projected=False,
                        semantic_fingerprint=position_unit.fingerprint,
                    )
                )
            metas = {editable.rel_path: stored_page}
            other_paths = {landing.identity.parent_path for landing in landings} - metas.keys()
            if other_paths:
                with store_read.snapshot(vault_root) as snapshot:
                    metas.update(snapshot.page_metas(other_paths))
                if not other_paths <= metas.keys():
                    raise _relationship_end_missing()
            preflight = replace(
                preflight,
                anchor_landings=tuple(landings),
                store_expectations={
                    path: Expect(revision=meta.revision, sha256=meta.sha256)
                    for path, meta in metas.items()
                },
            )

        # Read before the commit, while links to the line still resolve. A deliberate remove stays
        # allowed (deleting a wrong line is common); a refusal would cost each such delete a call.
        broken_links: tuple[list[dict[str, str]], int] | None = (
            unit_references.visible_referrers(
                vault_root, editable.rel_path, current.document, (removed_unit,),
                after_text=after_source, limit=unit_references.MAX_BROKEN_LINK_PAGES,
            )
            if op == "remove" and removed_unit is not None
            else ([], 0)
        )
        try:
            relation_intent = (
                f"\0{relationship_plan.digest}" if relationship_plan and relationship_plan.digest else ""
            )
            log_plan = vault.plan_log_writes(
                vault_root,
                date_iso=temporal.stamp(today or temporal.now()),
                op="observe",
                rel_path_no_ext=editable.rel_path.removesuffix(".md"),
                body=f"Structured semantic-unit {op} via observe_memory.",
                operation_token=(
                    "observe:"
                    + hashlib.sha256(
                        f"{op}\0{editable.rel_path}\0{preflight.before.source_hash}"
                        f"\0{preflight.after.source_hash}{relation_intent}".encode()
                    ).hexdigest()
                ),
            )
        except (OSError, UnicodeError, ValueError) as error:
            raise ObserveMemoryError(
                "LOG_PLAN_CONFLICT", "observe log update could not be planned safely"
            ) from error
        try:
            with semantic_contract.call_context("write"):
                committed = semantic_writes.commit_existing(
                    vault_root,
                    preflight=preflight,
                    history_reason=reason,
                    auxiliary_writes=log_plan.writes,
                    derived_auxiliary_writes=tuple(
                        ("operation-log", write) for write in log_plan.writes
                    ),
                    timings=timings,
                )
        except semantic_writes.SemanticWriteError as error:
            raise ObserveMemoryError(error.code, error.reason) from error
        except OpError as error:
            if error.code != stored_relationships.ALREADY_SUPERSEDED:
                raise
            successor = _unit_by_anchor(current.document, error.details.get("successor_anchor"))
            if successor is not None:
                raise _already_superseded(successor) from error
            raise ObserveMemoryError(error.code, error.message, error.remediation) from error
        link_warnings.extend(committed.receipt_warnings())

        final = semantic_index.selected_parent_index_state(vault_root, editable.rel_path)
        final_unit = _unit_by_anchor(final.document, target_anchor)
        return _result(
            operation=op,
            path=editable.rel_path,
            # Both hashes are the whole-file `content_hash` the caller is told to
            # echo back as the next `expected_hash` -- the same convention `get`
            # emits and `load_editable` compares. `final.parent_source_hash` is the
            # semantic index's hash of the *normalized* logical source, so reporting
            # it here handed the caller a value its own guard would then refuse on
            # any CRLF page. The preflight's authoritative source includes origin
            # normalization and is written verbatim by `commit_existing`.
            before_hash=editable.raw_hash,
            after_hash=vault.content_hash(preflight.after_source),
            mutated=committed.mutated,
            unit=final_unit,
            removed_unit=removed_unit,
            semantic=committed.as_dict(),
            dropped_relations=dropped_relations,
            dropped_outcome=dropped_outcome,
            lifted_cited=lifted_cited,
            lifted_outcome=lifted_outcome,
            dated_default_kind=dated_default_kind,
            dated_default_outcome=dated_default_outcome,
            placement_outcome=placement_outcome,
            replaced_outcome=replaced_outcome,
            suffix_read=suffix_read,
            suffix_outcome=suffix_outcome,
            broken_links=broken_links,
            timings=(
                timings.as_dict() if timings is not None and write_timings_enabled() else None
            ),
            warnings=link_warnings,
        )

    finally:
        if timings is not None:
            # The ledger gets the stages whatever the envelope flag says, and of a refused write
            # as well as of a committed one; see `MutationTimings.emit_call_spans`.
            timings.emit_call_spans()

def unit_id(unit: Any) -> str:
    """The short id that names one unit and its current version."""
    return page_ids.part_id(str(unit.unit_ref), str(unit.fingerprint))


def _already_superseded(successor: semantic_units.SemanticUnit) -> ObserveMemoryError:
    return ObserveMemoryError(
        stored_relationships.ALREADY_SUPERSEDED,
        f"the claim is already superseded by unit {unit_id(successor)}",
        "Supersede the successor instead, or read the page's units for the current ids.",
    )


def page_units(vault_root: Path, page: dict[str, Any]) -> Any:
    """The units of a page just read, each with the id an edit of it takes.

    A principal that sees a released view of the page gets `unavailable`: the unit refs and
    fingerprints come from the full page, so listing them would name what the view withholds.
    """
    if egress.caller_restricted(vault_root):
        return {
            "status": "unavailable",
            "reason": "this principal sees a released view of the page",
        }
    path = page.get("path")
    if not isinstance(path, str) or not path.endswith(".md"):
        return []
    from .vault_store import read as store_read

    if store_read.parser_holds_units(vault_root, path):
        return {
            "status": "unavailable",
            "reason": (
                "Evermatter is re-reading stored pages after an update "
                "and has not reached this page's units yet"
            ),
        }
    selected = semantic_index.selected_parent_index_state(vault_root, path)
    if selected.definitions_unavailable:
        return {
            "status": "unavailable",
            "reason": (
                "the selected vocabulary definitions required to list all units are unavailable"
            ),
        }
    units = [unit for unit in selected.document.units if unit.unit_ref]
    rel_registry = (
        selected.definitions.snapshots["relations"].typed
        if selected.definitions is not None
        else relation_registry.core_registry()
    )
    # `superseded_by` is derived at read: the successor's `supersedes` edge is
    # the only record; nothing writes a back-pointer into the target.
    supersedes: dict[str, list[str]] = {}
    superseded_by: dict[str, list[str]] = {}
    for successor, target_unit in working_set_currency.same_page_supersessions(
        selected.document, path, rel_registry,
        unit_edges.current_supersessions(vault_root, (path,), rel_registry).get(path, ()),
    ):
        if successor.unit_ref and target_unit.unit_ref:
            supersedes.setdefault(unit_id(successor), []).append(unit_id(target_unit))
            superseded_by.setdefault(unit_id(target_unit), []).append(unit_id(successor))
    return [
        {
            "id": unit_id(unit),
            "unit_ref": unit.unit_ref,
            "category": unit.category,
            **({"categories": list(unit.resolved_categories)} if len(unit.categories) > 1 else {}),
            "text": unit.content,
            "as_of": unit.as_of,
            "supersedes": supersedes.get(unit_id(unit), []),
            "superseded_by": superseded_by.get(unit_id(unit), []),
        }
        for unit in units
    ]


def _unit_id_of_own_reference(document: Any, unit: str) -> str:
    """Resolve a full unit reference of this note to its current unit id.

    A read returns `unit_ref` using the note reference and unit anchor. Resolve its
    fragment the same way as the anchor alone. Refuse references to another note.
    Return other input unchanged for id or anchor lookup.
    """
    if not memory_refs.names_reference(unit):
        return unit
    parent, separator, fragment = unit.rpartition("#")
    if not separator or not document.parent_ref:
        return unit
    named = memory_refs.parse_memory_ref(parent)
    own_id = memory_refs.parse_memory_ref(document.parent_ref)
    if named is None and own_id is not None:
        # A path reference to a note that has an id now: leave it to the id or anchor lookup.
        return unit
    # A note without an id issues a path reference; compare it in the stored scheme, as ids are.
    if named is not None:
        own = named == own_id
    else:
        own = context_refs.stored(parent) == context_refs.stored(document.parent_ref)
    if not own:
        raise ObserveMemoryError(
            "UNIT_NOT_FOUND",
            f"unit {unit} belongs to another note ({parent}); "
            "name a unit of the note you are saving to",
        )
    found = document.resolve_fragment(unquote(fragment)).unit
    return unit_id(found) if found is not None and found.unit_ref else unit


def _bind_unit_id(
    vault_root: Path, document: Any, unit: str, *, definitions_unavailable: bool = False,
    by_anchor: bool = False,
) -> tuple[str, str]:
    """The unit_ref and fingerprint of the one unit `unit` names, or a refusal that says why.

    A principal that sees a released view is never given unit ids (`page_units`), so a unit reads
    as unknown to it, and a stale-id refusal cannot name the current id of a withheld unit.
    """
    visible = not egress.caller_restricted(vault_root)
    head, _, version = str(unit).partition(".")
    found = [
        u for u in document.units
        if visible and u.unit_ref and page_ids.part_head(u.unit_ref) == head
    ]
    if not found:
        if definitions_unavailable:
            raise ObserveMemoryError(
                "REGISTRY_UNAVAILABLE",
                "the selected vocabulary definitions required to resolve this unit are unavailable",
                "Restore admitted definitions and read the unit again.",
            )
        raise ObserveMemoryError(
            "UNIT_NOT_FOUND",
            f"unit id {unit} names no unit of this note; "
            "send the `id` that read_page lists for the unit"
            + (", its anchor, its `unit_ref`, or the line's exact text" if by_anchor else ""),
        )
    if len(found) > 1:
        raise ObserveMemoryError(
            "AMBIGUOUS_UNIT_REFERENCE", f"unit id {unit} names more than one unit of this note"
        )
    current = found[0]
    if unit_id(current) != unit:
        raise ObserveMemoryError(
            "STALE_UNIT_REFERENCE",
            f"unit id {unit} is stale; the unit now has id {unit_id(current)}. "
            "Read the unit again and retry with the current id.",
        )
    return str(current.unit_ref), str(current.fingerprint)


def _bind_claim_id(
    vault_root: Path, document: Any, unit: str, *, definitions_unavailable: bool = False,
) -> tuple[str, str]:
    """The unit_ref and fingerprint of the claim `unit` names.

    A supersede or assess target may name its claim by anchor (the stable name a
    `supersedes` edge keeps, in any form the fragment resolver takes) or by the
    versioned unit id a read returned. An anchor names the claim as it stands, so
    it binds through the unit's current id; every id then binds as any other unit
    write binds it (`_bind_unit_id`), with its visibility rule and refusals.
    """
    text = str(unit).strip()
    if not egress.caller_restricted(vault_root):
        # A stable reference identifies the current claim. Edits still require the caller's version.
        text = _unit_id_of_own_reference(document, text)
        resolution = document.resolve_fragment(text)
        if resolution.status == "ambiguous":
            raise ObserveMemoryError(
                "AMBIGUOUS_UNIT_REFERENCE", f"unit {unit} names more than one unit of this note"
            )
        if resolution.unit is not None and resolution.unit.unit_ref:
            text = unit_id(resolution.unit)
    return _bind_unit_id(
        vault_root, document, text, definitions_unavailable=definitions_unavailable, by_anchor=True
    )


def _bind_claim_id_or_text(
    vault_root: Path, document: Any, body: str, unit: str, *, definitions_unavailable: bool = False,
) -> tuple[str, str] | None:
    """As `_bind_claim_id`, or None when `unit` is no name but all of what a claim says.

    A line can be one word, or a sentence of a script that writes no spaces, so it arrives where an id is expected.
    """
    try:
        return _bind_claim_id(vault_root, document, unit, definitions_unavailable=definitions_unavailable)
    except ObserveMemoryError as error:
        text = str(unit).strip()
        claims = _claim_texts(body, document, egress.stored_values_by_view(vault_root))
        if error.code != "UNIT_NOT_FOUND" or not any(_said_by(claim, text) for claim in claims):
            raise
        return None


@dataclass(frozen=True, slots=True)
class _ResolvedClaim:
    """The claim a supersede or assess names: a parsed unit or a list item to convert."""

    unit: Any | None
    anchor: str
    category: str
    kind: str | None
    form: str
    content: str
    span: tuple[int, int]
    edits: tuple[tuple[int, int, str], ...] = ()


def _resolved_claim(
    body: str,
    unit: Any,
    existing_anchors: set[str | None],
    *,
    historical_names: unit_anchors.NameReservations | None = None,
    anchor_revision: int | None = None,
) -> _ResolvedClaim:
    """A parsed unit as a claim target, gaining an anchor by splice when it has none."""
    classification = _claim_classification(unit)
    kind, category = classification
    anchor = unit.anchor
    edits: tuple[tuple[int, int, str], ...] = ()
    if not anchor:
        anchor = _generated_anchor(
            *_claim_anchor_payload(unit, classification), existing_anchors,
            historical_names=historical_names,
            anchor_revision=anchor_revision,
        )
        edits = (_claim_anchor_edit(body, unit, anchor),)
    return _ResolvedClaim(
        unit=unit,
        anchor=anchor,
        category=category,
        kind=kind,
        form=unit.form,
        content=unit.content,
        span=(unit.span.start_offset, unit.span.end_offset),
        edits=edits,
    )


def _claim_classification(unit: semantic_units.SemanticUnit) -> tuple[str | None, str]:
    kind = unit.kind if unit.form == "rich" else None
    # A re-rendered claim keeps every authored category, so an assessment never drops one.
    category = _authored_categories(unit) or _canonical_category(unit.category or "")
    return kind, category


def _omitted(category: object) -> bool:
    """Whether a call names no category: none passed, or a blank one."""
    return category is None or (isinstance(category, str) and not category.strip())


def _kept_categories(unit: semantic_units.SemanticUnit | None) -> str:
    """The categories an update that names none keeps: the unit's whole list, in order."""
    kept = _authored_categories(unit) if unit is not None else None
    if not kept:
        raise ObserveMemoryError(
            "INVALID_OBSERVE_INPUT",
            "this unit has no category to keep; pass `category` with the update",
        )
    return kept


def _authored_categories(unit: semantic_units.SemanticUnit) -> str | None:
    """The unit's authored categories as one rendered `category` value."""
    if len(unit.categories) > 1:
        return semantic_units.render_categories(unit.category_keys)
    return unit.category_key


def _claim_anchor_payload(
    unit: semantic_units.SemanticUnit, classification: tuple[str | None, str],
) -> tuple[str, str, str, tuple[str, ...], str | None, tuple[tuple[str, str], ...]]:
    kind, category = classification
    return (
        kind or semantic_kinds.compact_kind(), category, unit.content,
        tuple(unit.tags), unit.context, (),
    )


def _claim_anchor_edit(
    body: str, unit: semantic_units.SemanticUnit, anchor: str,
) -> tuple[int, int, str]:
    if unit.form == "compact":
        return unit.span.end_offset, unit.span.end_offset, f" ^{anchor}"
    return _rich_id_edit(body, unit, anchor)


@dataclass(frozen=True, slots=True)
class _ClaimText:
    """The text that a caller reads of one claim, and the claim: a list item, or a rich unit by its statement."""

    text: str
    target: semantic_units.ClaimTarget | None
    unit: Any | None
    recalled: str | None = None
    """A rich unit's statement with the context that recall shows after it."""


def _claim_texts(
    body: str, document: Any, by_view: Callable[[list[Any]], list[Any]] | None,
) -> list[_ClaimText]:
    """Every claim of the note with its text, as `by_view` shows it to a restricted caller."""
    found = [
        _ClaimText(target.item.text, target, target.unit)
        for target in semantic_units.claim_targets(body, document.units)
        # A rich unit's list rows are its metadata, not claims: its statement names it.
        if target.unit is None or target.unit.form != "rich"
    ]
    found += [
        _ClaimText(unit.content.strip(), None, unit, session_units.authored_text(unit) if by_view is None else None)
        for unit in document.units if unit.form == "rich" and unit.content.strip()
    ]
    if by_view is None:
        return found
    shown = by_view([claim.text for claim in found])
    return [replace(claim, text=text) for claim, text in zip(found, shown, strict=True)]


def _said_by(claim: _ClaimText, text: str) -> bool:
    """Whether `text` is all that the claim says; a compact unit's label and anchor are no part of that."""
    return text in (claim.text, claim.recalled) or (claim.unit is not None and claim.target is not None
                                  and text in claim.text and text == claim.unit.content.strip())


def _span_claim_target(
    body: str, span: str, document: Any, existing_anchors: set[str | None],
    *, historical_names: unit_anchors.NameReservations | None = None,
    by_view: Callable[[list[Any]], list[Any]] | None = None,
) -> _ResolvedClaim:
    """The claim an exact span names: a unit it sits in, or the list item it converts.

    The claim that says exactly this comes before one that holds it among other words. A text that two claims say, or
    that is a part of two, is refused, also when a later line replaced one of them: a guess would replace a true line. A
    part of a rich unit is refused too, because the write would replace the whole unit. `by_view` gives the items as a
    restricted caller reads them, so its span confirms no hidden name.
    """
    claims = _claim_texts(body, document, by_view)
    said = [claim for claim in claims if _said_by(claim, span.strip())]
    matches = said or [claim for claim in claims if span in claim.text]
    if len(matches) > 1:
        raise ObserveMemoryError(
            "SUPERSEDE_TARGET_AMBIGUOUS",
            f"{len(matches)} lines of the note say this text" if said
            else f"this text lies inside {len(matches)} lines of the note",
            "Give the id that read_page lists for the line you mean." if said
            else "Quote more of the line's exact text, or give the id that read_page lists for it.",
        )
    if matches and not said and matches[0].target is None:
        raise ObserveMemoryError(
            "SUPERSEDE_TARGET_NOT_A_CLAIM",
            "this text is only a part of a longer observation",
            "To replace the whole observation, send all of its text or the id that read_page lists for it. "
            "To change only this part, edit the observation's text.",
        )
    if not matches and by_view is None:
        # A hand-written anchor can hold a space, so it arrives here as a text.
        named = document.resolve_fragment(span.strip()).unit
        matches = [_ClaimText(span, None, named)] if named is not None else []
    if not matches:
        raise ObserveMemoryError(
            "SUPERSEDE_TARGET_NOT_FOUND",
            "no list item or observation of the note says this text",
            "Quote the exact text of one, without its dash, or give the id that read_page lists for it.",
        )
    target, unit = matches[0].target, matches[0].unit
    if unit is not None:
        return _resolved_claim(body, unit, existing_anchors, historical_names=historical_names)
    assert target is not None
    if target.refusal is not None:
        raise ObserveMemoryError("SUPERSEDE_TARGET_NOT_A_CLAIM", *_not_a_claim(target.refusal))
    if target.category is None:
        raise ObserveMemoryError(
            "INVALID_SEMANTIC_CATEGORY",
            "the claim's `##` section names no governed category",
            "Move the claim under a section that names a category, then send this call again.",
        )
    anchor, conversion = claim_conversion(
        target, existing_anchors, historical_names=historical_names
    )
    return _ResolvedClaim(
        unit=None,
        anchor=anchor,
        category=target.category,
        kind=None,
        form="compact",
        content=target.item.text,
        span=(target.item.start, target.item.end),
        edits=(conversion,),
    )


def _not_a_claim(refusal: semantic_units.ClaimRefusal) -> tuple[str, str]:
    """Why a list item cannot become a unit in place, and the next step: one per refusal."""
    edit = capabilities.active_tools_text("edit_memory")
    other = "To correct a claim, quote that claim's own text or give its unit id."
    match refusal:
        case "relation":
            return (
                "this text lies inside a typed relation line, which is a link, not a claim",
                f"To change the relation, edit its line with {edit}. {other}",
            )
        case "links_only":
            return (
                "this text lies inside a list item that holds only links",
                f"To change the links, edit the line with {edit}. {other}",
            )
        case "task":
            return (
                "this text lies inside a task item (`- [ ] ...`), which stays a task, not a claim",
                f"To change the task, edit its line with {edit}. {other}",
            )
        case "inline_field":
            return (
                "this text lies inside a Dataview inline field (`key:: value`); "
                "a converted line would change what Dataview reads",
                f"Edit the field's value with {edit}. {other}",
            )
        case "wraps":
            return (
                "the claim item runs past one line, so it cannot become a compact unit in place",
                f"Join the item into one line with {edit}, then send this call again.",
            )
    assert_never(refusal)


def claim_conversion(
    target: semantic_units.ClaimTarget, existing_anchors: set[str | None],
    *, historical_names: unit_anchors.NameReservations | None = None,
) -> tuple[str, tuple[int, int, str]]:
    """The anchor a convertible claim item gains and the splice that makes it a compact unit.

    The span path and the reviewed audit fix both convert through here: the item
    keeps its indent and text bytes and gains `[<category>]` and `^<anchor>`. The
    anchor joins `existing_anchors`, so a batch of conversions never collides.
    """
    item = target.item
    category = str(target.category)
    anchor = _generated_anchor(
        semantic_kinds.compact_kind(), category, item.text, (), None, (), existing_anchors,
        historical_names=historical_names,
    )
    existing_anchors.add(anchor)
    return anchor, (item.start, item.end, f"{item.indent}- [{category}] {item.text} ^{anchor}")


def _rich_id_edit(body: str, unit: Any, anchor: str) -> tuple[int, int, str]:
    """The splice giving a rich unit an `- id:` row: after `category`, else first."""
    start = unit.span.start_offset
    end = unit.span.end_offset
    position = start
    fallback = start
    for index, line in enumerate(body[start:end].splitlines(keepends=True)):
        position += len(line)
        if index == 0:
            fallback = position
            continue
        key = semantic_units.rich_metadata_key(line)
        if key is None:
            break
        if key == "category":
            return (position, position, f"- id: {anchor}\n")
    return (fallback, fallback, f"- id: {anchor}\n")


def _superseding_unit(
    root: Path,
    document: Any,
    rel_registry: relation_registry.RelationRegistry,
    path: str,
    unit: Any | None,
) -> Any | None:
    """The unit already superseding `unit` on this page, if any; a converted item has none."""
    if unit is None or unit.unit_ref is None:
        return None
    for successor, target in working_set_currency.same_page_supersessions(
        document, path, rel_registry,
        unit_edges.current_supersessions(root, (path,), rel_registry).get(path, ()),
    ):
        if target.unit_ref == unit.unit_ref:
            return successor
    return None


def _relationship_registry(
    state: semantic_index.SemanticParentIndexState,
) -> relation_registry.RelationRegistry:
    if state.definitions is not None:
        return state.definitions.snapshots["relations"].typed
    return relation_registry.core_registry()


@dataclass
class _RelationshipPage:
    raw: str
    state: semantic_index.SemanticParentIndexState
    guard: vault.PathGuard | None = None
    anchored: dict[str, tuple[str, str | None]] = _field(default_factory=dict)
    edits: list[tuple[int, int, str]] = _field(default_factory=list)
    used: set[str | None] | None = None
    historical_names: unit_anchors.NameReservations | None = None
    anchor_revision: int | None = None

    def reserve_names(self, extra: set[str]) -> None:
        if self.used is None:
            self.used = {unit.anchor for unit in self.state.document.units}
            if "^" in self.state.body:
                self.used.update(
                    marker.name
                    for marker in markdown_regions.obsidian_blocks(self.state.body).names
                )
        self.used.update(extra)

    def anchor(
        self,
        unit: semantic_units.SemanticUnit,
        *,
        before: semantic_units.SemanticUnit | None = None,
    ) -> str:
        if unit.anchor is not None:
            return unit.anchor
        binding = before if before is not None else unit
        reference = binding.unit_ref
        assert reference is not None
        if reference not in self.anchored:
            self.reserve_names(set())
            assert self.used is not None
            resolved = _resolved_claim(
                self.state.body, unit, self.used, historical_names=self.historical_names,
                anchor_revision=self.anchor_revision,
            )
            self._stage_anchor(binding, resolved.anchor, resolved.edits)
        return self.anchored[reference][0]

    def anchor_many(self, units: tuple[semantic_units.SemanticUnit, ...]) -> list[str]:
        """Stage new anchors against one page image and reserve their names together."""
        self.reserve_names(set())
        assert self.used is not None and self.historical_names is not None
        payloads = (_claim_anchor_payload(unit, _claim_classification(unit)) for unit in units)
        bases = (
            _generated_anchor_base(*payload, self.anchor_revision) for payload in payloads
        )
        anchors = self.historical_names.allocate(bases, self.used)
        for unit, anchor in zip(units, anchors, strict=True):
            self._stage_anchor(unit, anchor, (_claim_anchor_edit(self.state.body, unit, anchor),))
        return anchors

    def _stage_anchor(
        self, unit: semantic_units.SemanticUnit, anchor: str,
        edits: tuple[tuple[int, int, str], ...],
    ) -> None:
        assert unit.unit_ref is not None and self.used is not None
        self.edits.extend(edits)
        self.anchored[unit.unit_ref] = anchor, unit.fingerprint
        self.used.add(anchor)


def _unchanged_staged_end(
    current: semantic_units.SemanticUnitDocument,
    staged: semantic_units.SemanticUnitDocument,
    fragment: str,
) -> tuple[semantic_units.SemanticUnit | None, semantic_units.SemanticUnit | None]:
    """Carry an admitted anonymous end through an edit of a different occurrence."""
    original = current.resolve_fragment(fragment).unit
    if original is None or original.unit_ref is None:
        return None, None
    identity = original.form, original.source_hash
    if sum((unit.form, unit.source_hash) == identity for unit in current.units) != 1:
        return None, None
    matches = [unit for unit in staged.units if (unit.form, unit.source_hash) == identity]
    return (matches[0], original) if len(matches) == 1 else (None, None)


def _plan_stored_relationships(
    root: Path, editable: edit._Editable, current: semantic_index.SemanticParentIndexState,
    body: str, anchor: str, arguments: tuple[unit_edges.Edge, ...], *,
    selected_kind: str, replacing: bool, reason: str | None, predecessor_anchor: str | None = None,
) -> tuple[str, unit_edges.StoredPlan | None]:
    """Resolve both ends in the writer's view before asking for any far-end write admission."""
    source_path = editable.rel_path
    initial_body = current.body
    original_body = vault.parse_frontmatter(editable.original_text)[1]
    source = editable.original_text[:len(editable.original_text) - len(original_body)] + body
    primary = _RelationshipPage(source, current)
    if body != initial_body and arguments:
        primary.state = semantic_index.selected_parent_index_state(
            root, source_path, source=source, bind_references=False,
        )
    pages = {source_path: primary}
    targets: list[tuple[str, unit_edges.End]] = []
    registry = _relationship_registry(current)
    supersession_check = None
    if predecessor_anchor is not None and current.parent_ref is not None:
        counts = Counter(unit.anchor for unit in current.document.units if unit.anchor is not None)
        supersession_check = stored_relationships.SupersessionCheck(
            source_path, current.parent_ref, predecessor_anchor,
            tuple(name for name, count in counts.items() if count == 1),
            tuple(sorted(registry.keys_with("replaces"))),
        )
    with store_read.request_snapshot(root):
        visible = vault.writer_link_visibility(root)
        resolver = semantic_contract.save_resolver(root) if arguments else None
        locators: list[tuple[str, str, str | None]] = []
        for kind, target in arguments:
            request_budget.checkpoint()
            assert resolver is not None
            by_ref = _resolve_ref_target(root, target, visible)
            if by_ref is not None:
                status, path, fragment = by_ref
            else:
                status, locator, fragment, _ = semantic_contract._resolve_target(
                    root, target, resolver, visible, source_path=source_path,
                )
                path = None if locator is None else locator.partition("#")[0]
            if status == "ambiguous":
                raise ObserveMemoryError(
                    "AMBIGUOUS_RELATIONSHIP_END", "name one relationship target",
                )
            if path is None:
                raise _relationship_end_missing()
            locators.append((kind, path, fragment))
        unit_paths = {path for _, path, fragment in locators if fragment is not None}
        restricted = bool(unit_paths) and egress.caller_restricted(root)
        if restricted:
            if egress.full_release_among(root, unit_paths) != unit_paths:
                raise _relationship_end_missing()
        for path in sorted(unit_paths - pages.keys()):
            pages[path] = _read_relationship_page(root, path)
        references = {
            (path, fragment): semantic_units._anchored_unit_ref(parent, fragment.removeprefix("^"))
            for _, path, fragment in locators
            if fragment is not None and (parent := pages[path].state.document.parent_ref)
        }
        anchor_names = {}
        aliases = {}
        metas = {}
        if unit_paths:
            with store_read.snapshot(root) as snapshot:
                aliases = unit_anchors.lookup_many(snapshot.connection, references.values())
                alias_paths = {target.parent_path for target in aliases.values()}
                if restricted and egress.full_release_among(root, alias_paths) != alias_paths:
                    raise _relationship_end_missing()
                anchor_names = stored_relationships.anchor_names(
                    snapshot.connection, unit_paths | alias_paths
                )
                metas = snapshot.page_metas(unit_paths | alias_paths)
            for path, names in anchor_names.items():
                if path in pages:
                    pages[path].reserve_names(names)
        for kind, path, fragment in locators:
            request_budget.checkpoint()
            reference = references.get((path, fragment)) if fragment is not None else None
            alias = aliases.get(reference)
            if alias is not None:
                path = alias.parent_path
            if path not in pages:
                page = pages[path] = _read_relationship_page(root, path)
                page.reserve_names(anchor_names.get(path, set()))
            page = pages[path]
            if (meta := metas.get(path)) is not None:
                # Use one batch of revisions for all new ends. Preflight checks their exact names.
                page.anchor_revision = meta.revision
            unit = None
            target_before = None
            if alias is not None:
                unit = unit_anchors.resolve(page.state.document, reference, alias).unit
            elif fragment is not None:
                if (path == source_path and page.state is not current and reference is not None
                        and semantic_units.fingerprint_bound_parent(reference)):
                    unit, target_before = _unchanged_staged_end(
                        current.document, page.state.document, fragment
                    )
                else:
                    unit = page.state.document.resolve_fragment(fragment).unit
            if fragment is not None and unit is None:
                raise _relationship_end_missing()
            definition = semantic_contract._registry_resolution(
                registry, kind, projects=project_membership.page_projects(current.frontmatter),
                page_type=_page_type(current.frontmatter), source_kind=selected_kind,
                target_kind=unit.kind if unit is not None else None, origin="semantic_relation",
            )
            if definition.canonical is None or definition.status == "scope_violation":
                raise ObserveMemoryError(
                    "INVALID_SEMANTIC_RELATION", _unfit_relation(registry, kind, definition),
                    # A relation the registry does not know is unavailable whatever its target is.
                    reads_target_unit=unit is not None and definition.canonical is not None,
                )
            target_anchor = page.anchor(unit, before=target_before) if unit is not None else None
            targets.append((
                definition.canonical, unit_edges.End(path, target_anchor, page.state.parent_ref),
            ))

        writes: list[vault.PlannedWrite] = []
        guards: list[vault.PathGuard] = []
        for path, page in pages.items():
            if page.guard is None:
                continue
            guards.append(page.guard)
            if page.edits:
                writes.append(vault.PlannedWrite(
                    root / path, _splice_relationship_anchors(page), guard=page.guard,
                ))
        if writes:
            try:
                vault._validate_batch_write_access(root, writes)
            except (ValueError, OSError) as error:
                raise ObserveMemoryError(
                    "RELATIONSHIP_END_NOT_WRITABLE",
                    "a target unit needs an anchor on a read-only page",
                ) from error
        plan = unit_edges.plan_change(
            root, source=unit_edges.End(source_path, anchor, current.parent_ref),
            targets=tuple(targets), visible=visible, replacing=replacing, reason=reason,
            writes=tuple(writes), guards=tuple(guards),
            preserved_types=registry.keys_with("replaces"),
            supersession_check=supersession_check,
        )
        if plan is not None and any(page.anchored for page in pages.values()):
            landings = tuple(
                unit_anchors.AnchorLanding.proposed(
                    reference, path, anchor, page.state.parent_ref, require_projected=False,
                    semantic_fingerprint=fingerprint,
                )
                for path, page in pages.items()
                for reference, (anchor, fingerprint) in page.anchored.items()
            )
            plan = replace(plan, anchor_landings=landings)
    return semantic_units.apply_splices(body, primary.edits), plan


def _relationship_end_missing() -> ObserveMemoryError:
    return ObserveMemoryError(
        "RELATIONSHIP_END_NOT_FOUND", "the relationship target is unavailable",
        "Name each link's page by the title, path or memory ref of a page that exists "
        "and that you can read.",
    )


def _resolve_ref_target(
    root: Path, target: str, visible: Callable[[str], bool] | None,
) -> tuple[str, str | None, str | None] | None:
    """A link target named by memory ref, as its status, page path and anchor; None otherwise.

    The wikilink resolver has no id axis. Resolving here, per supplied link, keeps the corpus-wide
    relation derive off a per-item identity lookup. The path is used as resolved and never parsed
    again as link text, because a page path may hold `#` or `|`. The lookup leaves out pages the
    caller may not see, so a hidden page answers as a missing one.
    """
    page, anchor, _alias = semantic_contract._target_parts(target)
    if not memory_refs.has_ref_prefix(page):
        return None
    try:
        path = egress.resolve_visible_identifier(root, page)
    except memory_refs.ReferenceError as error:
        return ("ambiguous" if error.code == "AMBIGUOUS_REFERENCE" else "unresolved"), None, anchor
    if visible is not None and not visible(path):
        return "unresolved", None, anchor
    return "resolved", path, anchor


def _dropped_links(
    root: Path, source_path: str, missing: tuple[unit_edges.Edge, ...], sent: tuple[unit_edges.Edge, ...],
) -> tuple[unit_edges.Edge, ...]:
    """The `missing` links that `sent` does not name in another spelling.

    A target that does not resolve in the writer's view, a withheld one included, matches no other spelling.
    """
    if not missing or not sent:
        return missing
    with store_read.request_snapshot(root):
        visible = vault.writer_link_visibility(root)
        resolver = semantic_contract.save_resolver(root)

        def end(edge: unit_edges.Edge) -> tuple[str, str, str] | None:
            kind, target = edge
            by_ref = _resolve_ref_target(root, target, visible)
            if by_ref is not None:
                status, path, fragment = by_ref
            else:
                status, locator, fragment, _ = semantic_contract._resolve_target(
                    root, target, resolver, visible, source_path=source_path,
                )
                path = None if locator is None else locator.partition("#")[0]
            if status != "resolved" or path is None:
                return None
            return kind, path, (fragment or "").removeprefix("^")

        kept = {end(edge) for edge in sent} - {None}
        return tuple(edge for edge in missing if end(edge) not in kept)


def _read_relationship_page(root: Path, path: str) -> _RelationshipPage:
    try:
        source, guard = vault.read_guarded_text(root, root / path)
        state = semantic_index.selected_parent_index_state(root, path, source=source)
    except (ValueError, OSError) as error:
        raise _relationship_end_missing() from error
    return _RelationshipPage(source, state, guard)


def _splice_relationship_anchors(page: _RelationshipPage) -> str:
    """Translate body offsets back to exact source bytes, including CRLF and a leading BOM."""
    original = page.raw.replace("\r\n", "\n").replace("\r", "\n")
    _, body, _ = vault.parse_frontmatter(original)
    offset = len(original) - len(body)
    crlf = [match.start() - index for index, match in enumerate(re.finditer("\r\n", page.raw))]
    newline = vault.document_newline(page.raw)

    def raw_position(position: int) -> int:
        logical = offset + position
        return logical + bisect_left(crlf, logical)

    return semantic_units.apply_splices(page.raw, (
        (raw_position(start), raw_position(end), text.replace("\n", newline))
        for start, end, text in page.edits
    ))


def _unchanged_unit(unit: semantic_units.SemanticUnit, expected: Mapping[str, Any]) -> bool:
    """Compare parsed fields so a relationship-only edit preserves even noncanonical layout."""
    relations = tuple((relation.kind, relation.target) for relation in unit.relations)
    return (
        unit.anchor == expected["anchor"]
        and unit.kind == expected["kind"]
        and _authored_categories(unit) == expected["category"]
        and unit.content == expected["content"]
        and unit.tags == expected["tags"]
        and unit.context == expected["context"]
        and relations == expected["relations"]
        and unit.verdict == expected["verdict"]
        and unit.check_by == expected["check_by"]
        and unit.as_of == expected["as_of"]
        and unit.until == expected["until"]
        and _preserved_metadata(unit) == expected["preserved"]
    )


def _legacy_page_given_form(path: str) -> str:
    """The caller's path text, normalised the way `edit._existing_page_outside_kb`
    normalises it: stripped, backslashes to slashes, leading `/` dropped, a
    `.md` suffix supplied. Shared by both `load_editable` failure branches
    that must build a legacy-page `resolution` before a canonical `rel_path`
    exists (`FRONTMATTER_REQUIRED`, `OUTSIDE_GOVERNED_ROOT`), so an inside-KB
    and an outside-KB caller path normalise through the exact same form
    before either branch decides what it means.
    """
    given = path.strip().replace("\\", "/").lstrip("/")
    return given if given.endswith(".md") else given + ".md"


def _legacy_edit_resolution(rel_path: str) -> dict[str, Any]:
    """A legacy correction stays with its existing authorized edit owner."""
    return {"action": "use-existing-edit-owner", "path": rel_path}


def _canonical_category(value: object) -> str:
    """Use the parser's list rules so each accepted category list survives a round trip."""
    from .semantic_units import canonicalize_category, parse_categories, render_categories

    try:
        if isinstance(value, list | tuple):
            if not all(isinstance(item, str) for item in value):
                raise ValueError("category is one label or a list of labels, primary first")
            # Each element is one label: a comma inside one would split it into two.
            for item in value:
                if item.strip():
                    canonicalize_category(item)
            value = ", ".join(item.strip() for item in value)
        return render_categories(key for _raw, key in parse_categories(str(value)))
    except ValueError as error:
        raise ObserveMemoryError("INVALID_SEMANTIC_CATEGORY", str(error)) from error


def _names_compact_kind(kind: str | None) -> bool:
    """Whether a `kind` argument picks the compact observation: none named, or its own name."""
    return (
        kind is None
        or semantic_language_registry.normalize_label(kind) in semantic_kinds.compact_kinds()
    )


def names_a_rich_kind(kind: Any) -> bool:
    """Whether a call's `kind` asks for a governed rich kind, which the registry may refuse."""
    return isinstance(kind, str) and not _names_compact_kind(kind)


def _labels_the_line(
    language: semantic_language_registry.SemanticLanguageRegistry,
    kind: str | None,
    category: str | list[str] | None,
    *,
    projects: tuple[str, ...],
    page_type: str | None,
) -> bool:
    """Whether a `kind` argument is no kind but a registered category, such as `fact`: the label of the line.

    A call that names categories repeats one of them in this way; a label that it does not name is no repetition,
    and its two arguments contradict each other."""
    if kind is None or _names_compact_kind(kind):
        return False
    label = semantic_language_registry.normalize_label(kind)
    if not _omitted(category) and label not in _canonical_category(category).split(", "):
        return False
    registry = semantic_language_registry.for_attached_projects(language, projects)
    return (
        registry.resolve_kind(kind, page_type=page_type).status == "unregistered"
        and registry.resolve_category(kind, page_type=page_type).definition is not None
    )


def _kind_of_new_text(
    language: semantic_language_registry.SemanticLanguageRegistry, kind: str | None,
    category: str | list[str] | None, *, projects: tuple[str, ...], page_type: str | None, needs_kind: bool,
) -> str | None:
    """The kind that a caller gives new text, or None where the word it sent only labels the line's category.

    Another spelling or a slip of an admitted kind is that kind. A word that names no kind and no category, such as
    `view`, does not stop the save of a line that has its category: the line gets no kind from it, and the reply says so.
    With `needs_kind` the line has a field that no line without a kind can hold, so the word stays and is refused.
    """
    if kind is None or _names_compact_kind(kind):
        return kind
    registry = semantic_language_registry.for_attached_projects(language, projects)
    if registry.resolve_kind(kind, page_type=page_type).status != "unregistered":
        return kind
    if not _omitted(category) and _labels_the_line(language, kind, category, projects=projects, page_type=page_type):
        return None
    spellings = word_match.known(_admitted_kind_keys(language, projects=projects, page_type=page_type))
    core_kinds = semantic_language_registry.core_registry().core_kinds
    if (same := word_match.same_word(kind, spellings, core_kinds)) is not None:
        return same
    if registry.resolve_category(kind, page_type=page_type).definition is not None:
        return kind  # a label beside another label: the two contradict each other, and the refusal names the kinds
    if (near := word_match.meant_word(kind, spellings, core_kinds)) is not None:
        word_match.note(f"The line's kind is {near}, read from {kind!r}")
        return near
    if _omitted(category) or needs_kind:
        return kind
    word_match.note(f"{kind!r} is no kind of claim, so the line keeps its category and no kind from that word")
    return None


def _needs_kind(verdict: object, check_by: object, relations: object) -> bool:
    """Whether a new line has a field that only a line of a named kind can hold. A date alone takes the default kind.

    `relations` are those that stand in the line's own text, so none for a vault in the store.
    """
    return bool(relations) or bool(str(check_by or "").strip()) or bool(str(verdict or "").strip() and not _says_no_verdict_yet(verdict))


def _select_kind(
    language: semantic_language_registry.SemanticLanguageRegistry,
    *,
    kind: str | None,
    current_unit: Any | None,
    projects: tuple[str, ...],
    page_type: str | None,
) -> str:
    raw = kind
    if raw is None and current_unit is not None and current_unit.form == "rich":
        raw = current_unit.kind
    if raw is None or _names_compact_kind(raw):
        return semantic_kinds.compact_kind()
    registry = semantic_language_registry.for_attached_projects(
        language, projects
    )
    resolution = registry.resolve_kind(raw, page_type=page_type)
    keeps_its_kind = (
        current_unit is not None
        and current_unit.form == "rich"
        and current_unit.kind == resolution.resolved
    )
    refusal = _kind_refusal(registry, raw, resolution, keeps_its_kind=keeps_its_kind)
    if refusal is not None:
        if refusal.remediation is None:
            admitted = ", ".join(_admitted_kind_keys(language, projects=projects, page_type=page_type))
            refusal.remediation = f"Pass a kind only for a claim, one of: {admitted}. The label of a line goes in `category`."
        # A unit that is updated is read for its kind, which an observation queued ahead can change.
        refusal.reads_target_unit = current_unit is not None
        raise refusal
    return str(resolution.resolved)


def _kind_refusal(
    registry: semantic_language_registry.SemanticLanguageRegistry,
    raw: str,
    resolution: Any,
    *,
    keeps_its_kind: bool,
) -> ObserveMemoryError | None:
    """Why this tool cannot write a unit of the resolved kind, or None when it can.

    `_select_kind` raises it and `_admitted_kind_keys` lists only the kinds it
    passes, so a remediation never offers a kind that the write then refuses.
    """
    if resolution.resolved is None or resolution.status in {
        "unregistered",
        "registry_invalid",
        "scope_violation",
        "deprecated",
    }:
        replacement = f"; use {resolution.replacement!r}" if resolution.replacement else ""
        return ObserveMemoryError(
            "UNSUPPORTED_SEMANTIC_KIND",
            f"kind {raw!r} is not an active governed rich kind{replacement}",
        )
    if registry.has(resolution.resolved, "credence") and not keeps_its_kind:
        # This tool takes no holder or credence, so a new belief from it would be nobody's.
        return ObserveMemoryError(
            "UNSUPPORTED_SEMANTIC_KIND",
            f"kind {raw!r} records one holder's credence, and "
            f"{capabilities.active_tools_text('observe_memory')} takes no holder or credence",
            _belief_remediation(),
        )
    return None


def _belief_remediation() -> str:
    """Where a belief is written instead: the page body, in the belief-unit form."""
    return (
        f"{semantic_units.BELIEF_FORM} Write that unit into the page body with "
        f"{capabilities.active_tools_text('edit_memory')}, or with "
        f"{capabilities.active_tools_text('remember')} for a new page."
    )


def _admitted_kind_keys(
    language: semantic_language_registry.SemanticLanguageRegistry,
    *,
    projects: tuple[str, ...],
    page_type: str | None,
) -> tuple[str, ...]:
    """The rich kind keys the page's selected registry admits for a new unit."""
    registry = semantic_language_registry.for_attached_projects(language, projects)
    return tuple(sorted(
        key
        for key in set(registry.registry.core_kinds) | set(registry.registry.kinds)
        if key not in semantic_kinds.compact_kinds()
        and _kind_refusal(
            registry, key, registry.resolve_kind(key, page_type=page_type), keeps_its_kind=False
        ) is None
    ))


def _rich_kind_remediation(
    language: semantic_language_registry.SemanticLanguageRegistry,
    *,
    category: str,
    projects: tuple[str, ...],
    page_type: str | None,
) -> str:
    """The named next step: pass `kind`, with the registry's admitted keys listed."""
    kinds = _admitted_kind_keys(language, projects=projects, page_type=page_type)
    hint = (
        f"`category` names the admitted kind {category!r}: pass `kind=\"{category}\"` instead. "
        if category in kinds else ""
    )
    return f"{hint}Pass `kind` with one of the admitted kinds: {', '.join(kinds)}."


def _dated_default_kind(
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> str:
    """The kind a dated observation takes when the caller names none.

    The registry lets only the shipped pack give the `dated_default` trait, and the shipped kinds
    are always admitted, so exactly one kind has it on every page.
    """
    (carrier,) = language.kinds_with("dated_default")
    return carrier


def _compact_metadata_refusal(
    *,
    passed: tuple[str, ...],
    kinds: str,
    with_relations: bool = False,
    kind_named: bool = False,
) -> ObserveMemoryError:
    """Governed metadata sent with a compact unit: name each field and the exits that apply.

    The refusal for converting a rich unit to compact names no field, and its exits (convert
    the unit, edit the page to drop its rows) do not apply to a compact unit, which has no
    rows. Both exits here are a retry of the same call; `kinds` says which rich kinds to pass.
    A call that also passes relations keeps only the rich-kind exit: without its metadata, the
    page may still refuse its relations for the same reason. A date is never offered up: the
    caller sent it to keep it, so the second exit leaves out the other governed fields (and a
    named compact `kind`, `kind_named`), and the date then lands in a dated block. A date alone
    with no `kind` never reaches here, so that second exit always has something to leave out.
    """
    fields = ", ".join(passed)
    dates = tuple(name for name in passed if name in _DATE_ARGUMENT_KEYS)
    if dates:
        leave_out = [name for name in passed if name not in dates]
        if kind_named:
            leave_out.append("kind")
        remediation = (
            f"Retry one of two ways: pass a rich kind to keep {fields}, or omit "
            f"{', '.join(leave_out)} to save {', '.join(dates)} in a dated block. {kinds}"
        )
    elif with_relations:
        remediation = f"Keep {fields} and the relations by passing a rich kind. {kinds}"
    else:
        remediation = (
            f"Retry one of two ways: omit {fields} to keep a compact observation, or keep "
            f"{fields} by passing a rich kind. {kinds}"
        )
    return ObserveMemoryError(
        "COMPACT_METADATA_REQUIRES_RICH_KIND",
        f"Governed unit metadata ({fields}) needs a rich kind, and a compact observation "
        "carries no metadata",
        remediation,
    )


def _require_operation(op: str) -> None:
    if op not in _OPERATIONS:
        raise ObserveMemoryError(
            "INVALID_OBSERVE_OPERATION",
            f"operation must be one of: {', '.join(_OPERATIONS)}",
        )


def _require_relocation_request(op: str, arguments: Mapping[str, Any]) -> None:
    """Refuse an embed or move that carries more than its destination, home unit and token."""
    if (
        not arguments.get("unit_ref")
        or arguments.get("unit")
        or arguments.get("span")
        or any(arguments.get(name) is not None for name in _RELOCATION_FORBIDDEN)
    ):
        raise ObserveMemoryError(
            "INVALID_OBSERVE_INPUT",
            f"{op} requires the destination path and exact home unit reference",
        )


def _require_edit_request(
    op: str,
    *,
    store_edges: bool | None,
    validate_only: bool,
    unit: str | None,
    unit_ref: str | None,
    span: str | None,
    category: str | list[str] | None,
    content: str | None,
    kind: str | None,
    tags: list[str] | None,
    context: str | None,
    relations: list[dict[str, Any]] | None,
    verdict: str | None,
    check_by: str | None,
    as_of: str | None,
    until: str | None,
    id: str | None,
    expected_hash: str | None,
    expected_fingerprint: str | None,
) -> bool:
    """Refuse invalid arguments in write order.

    Return False if the next check needs the storage mode.
    """
    # Only these operations have a preview entry; elsewhere the surface would queue
    # and report a preview as a write.
    if validate_only and op not in _VALIDATE_ONLY_PREVIEWED:
        raise ObserveMemoryError(
            "INVALID_OBSERVE_INPUT",
            f"validate_only previews a supersede, assess, remove, embed or move; "
            f"preview {op} as operation validate",
        )
    # Unlike the drift guards below, the vault mode gates no later check of an insert, so a call
    # that cannot read the mode still checks the rest of its arguments. A file-mode vault refuses
    # the insert before any argument, so a caller that can read the mode passes it.
    if op == "insert" and store_edges is False:
        raise ObserveMemoryError(
            "UNIT_STORE_MODE_REQUIRED", "this operation requires a store-mode vault"
        )
    if unit is not None and unit_ref:
        raise ObserveMemoryError(
            "INVALID_OBSERVE_INPUT",
            "give the unit id in `unit`, or unit_ref with its guards, not both",
        )
    if op in {"supersede", "assess"}:
        # The claim these operations correct is named exactly once: a unit id
        # or anchor, a raw unit_ref, or the exact text of one list item.
        named = sum(
            bool(target)
            for target in (unit, unit_ref, span and str(span).strip())
        )
        if named != 1:
            raise ObserveMemoryError(
                "INVALID_OBSERVE_INPUT",
                f"{op} names its target exactly once: `unit`, `unit_ref`, "
                "or an exact `span`",
            )
    if op == "supersede":
        if content is None or not str(content).strip():
            raise OpError(
                "INVALID_OBSERVE_INPUT",
                "The supersession is missing required fields.",
                "Provide the missing fields shown in the retry call.",
                details={"retry_with": {"content": "<text>"}},
            )
        if any(value is not None for value in (verdict, check_by, until, id)):
            raise ObserveMemoryError(
                "INVALID_OBSERVE_INPUT",
                "supersede takes no verdict, check_by, until, or id",
            )
    if op == "assess":
        if verdict is None and check_by is None and relations is None:
            raise ObserveMemoryError(
                "INVALID_OBSERVE_INPUT",
                "assess changes verdict, check_by, or relations; name at least one",
            )
        if any(
            value is not None
            for value in (category, content, tags, context, as_of, until, id)
        ):
            raise ObserveMemoryError(
                "INVALID_OBSERVE_INPUT",
                "assess changes only a unit's verdict, check_by, and relations; "
                "its text and other fields stay as they are",
            )
    # A unit id names the unit and the version the caller saw; the guards are filled from the
    # page the write reads under the lease, once the unit id has matched it.
    if op in {"update", "remove"} and not (unit_ref or unit):
        raise ObserveMemoryError(
            "UNIT_REFERENCE_REQUIRED",
            f"{op} requires the current unit_ref",
        )
    if (
        op in {"update", "remove"} and unit is None
        and (not expected_hash or not expected_fingerprint)
    ):
        if store_edges is None:
            return False
        if not store_edges:
            raise ObserveMemoryError(
                "DRIFT_GUARDS_REQUIRED",
                f"{op} requires the current parent hash and unit fingerprint",
                "Re-read the parent and exact unit, then echo both expected_hash "
                "and expected_fingerprint.",
            )
    if op == "remove" and any(
        value is not None
        for value in (
            category,
            content,
            kind,
            tags,
            context,
            relations,
            verdict,
            check_by,
            as_of,
            until,
            id,
        )
    ):
        raise ObserveMemoryError(
            "INVALID_OBSERVE_INPUT",
            "remove accepts only the parent, unit reference, and drift guards",
        )
    proposal_mode = _proposal_mode(op, unit_ref=unit_ref, unit=unit)
    if proposal_mode in {"add", "insert", "update"}:  # nosemgrep: ep-word-membership -- enum.
        # These are the closed required argument fields, spelled by the serving surface.
        missing = {}
        # An update that names no category keeps the unit's own list.
        if proposal_mode != "update" and _omitted(category):
            missing["category"] = "<category>"
        if content is None:
            missing["content"] = "<text>"
        if missing:
            raise OpError(
                "INVALID_OBSERVE_INPUT",
                "The observation is missing required fields.",
                "Provide the missing fields shown in the retry call.",
                details={"retry_with": missing},
            )

    return True


def _store_edges_for_insert(vault_root: Path | None, op: str) -> bool | None:
    """The vault's store mode for an insert, whose mode refusal precedes its argument refusals.

    None for any other operation, with no vault, or when the mode cannot be read:
    the commit then decides.
    """
    if op != "insert" or vault_root is None:
        return None
    try:
        return store_mode.store_mode_for_reads(vault_root)
    except Exception:  # noqa: BLE001 - an unreadable mode leaves the refusal to the commit, as no vault does
        return None


def argument_refusal(
    arguments: Mapping[str, Any], *, include_compact: bool = True, vault_root: Path | None = None,
) -> ObserveMemoryError | OpError | None:
    """Return the shared request refusal, with core compact guidance when the caller has no page.

    Given the vault, an insert in a file-mode vault hears the mode refusal first,
    as the commit gives it. Every other check reads the call alone.
    """
    op = str(arguments.get("operation") or "").strip().lower()
    try:
        _require_operation(op)
        if op in _RELOCATION_OPERATIONS:
            _require_relocation_request(op, arguments)
            return None
        complete = _require_edit_request(
            op, store_edges=_store_edges_for_insert(vault_root, op),
            validate_only=bool(arguments.get("validate_only")),
            unit=arguments.get("unit"), unit_ref=arguments.get("unit_ref"),
            span=arguments.get("span"),
            expected_hash=arguments.get("expected_hash"),
            expected_fingerprint=arguments.get("expected_fingerprint"),
            **{name: arguments.get(name) for name in _REQUEST_ARGUMENTS},
        )
        if not complete:
            return None
        if writes_new_unit(
            op, validate_only=bool(arguments.get("validate_only")),
            unit=arguments.get("unit"), unit_ref=arguments.get("unit_ref"),
        ):
            # A new unit's arguments are canonicalised from the call alone, and the commit
            # refuses each invalid one whatever the kind or verdict, so the busy intake gives the
            # refusal at once. A stated kind or verdict that the vault's vocabulary refuses is
            # checked first at the commit, so the call can name another fault than the commit
            # would; it never refuses a save that lands.
            _canonical_arguments(
                category=arguments.get("category"), tags=arguments.get("tags"),
                context=arguments.get("context"), relations=arguments.get("relations"),
                as_of=arguments.get("as_of"), until=arguments.get("until"),
                check_by=arguments.get("check_by"),
            )
    except (ObserveMemoryError, OpError) as error:
        return error
    if not include_compact:
        return None
    return refusal_before_page(
        None, page=lambda: None, operation=op, category=arguments.get("category"),
        content=arguments.get("content"),
        kind=arguments.get("kind"), unit=arguments.get("unit"), unit_ref=arguments.get("unit_ref"),
        verdict=arguments.get("verdict"), check_by=arguments.get("check_by"),
        as_of=arguments.get("as_of"),
        until=arguments.get("until"), tags=arguments.get("tags"), context=arguments.get("context"),
        relations=arguments.get("relations"), validate_only=bool(arguments.get("validate_only")),
    )


def _compact_names_passed(arguments: Mapping[str, Any]) -> tuple[str, ...] | None:
    """The governed names a compact unit would carry, when the arguments alone pick compact.

    The one rule that both the busy intake and the direct path apply before reading a page.
    """
    mode = _proposal_mode(
        str(arguments.get("operation") or "").strip().lower(),
        unit_ref=arguments.get("unit_ref"),
        unit=arguments.get("unit"),
    )
    kind = arguments.get("kind")
    compact_kind = mode in {"add", "validate"} if kind is None else _names_compact_kind(kind)
    if not compact_kind:
        return None
    # A blank value is no value, as `_resolve_governed_value` reads it on an add.
    passed = _governed_names(**{
        key: arguments[key]
        for key in _GOVERNED_ARGUMENT_KEYS
        if str(arguments.get(key) or "").strip()
    })
    if kind is None and not any(key in passed for key in _RICH_ONLY_ARGUMENT_KEYS):
        # With no `kind` the dates reach the page's registry, which may hold them on a default kind.
        # A stated compact `kind` is certain to refuse them, so that call is refused here too.
        return None
    return passed


def refusal_before_page(
    vault_root: Path | None,
    *,
    page: Callable[[], str | None],
    operation: str,
    category: str | list[str] | None,
    content: str | None,
    kind: str | None,
    unit: str | None,
    unit_ref: str | None,
    verdict: str | None,
    check_by: str | None,
    as_of: str | None,
    until: str | None,
    tags: list[str] | None,
    context: str | None,
    relations: list[dict[str, Any]] | None,
    validate_only: bool,
) -> ObserveMemoryError | None:
    """The compact-metadata refusal that an add's own arguments decide, or None.

    `observe_memory` reaches this refusal only after it has found and read the page, and finding a
    page by memory ref can walk the whole vault. A new unit's kind and governed fields are all in
    the arguments, so the caller refuses before it looks the page up. Only a new unit qualifies,
    from an add or an insert: an update keeps the unit's own kind and form, which only the page
    knows. Every refusal that `observe_memory` decides from the arguments before this one
    (category, tags, context, relations, dates and date order) is left to it, so it still wins. A
    call that also passes relations gets this refusal too, with only the rich-kind exit, because
    the metadata condemns the compact unit whatever its relations do. A refusal decided by the page
    (a missing path, an unknown reference, a stale hash, the page's verdict vocabulary, relations
    the page cannot lift) comes after this one.

    `page` names the page when it can do so without walking the vault, else None. Only the
    remediation reads the page, to list the rich kinds it admits; a page that `page` cannot name,
    or that cannot be read, gets the core kinds instead.
    """
    op = str(operation or "").strip().lower()
    if not writes_new_unit(op, validate_only=validate_only, unit=unit, unit_ref=unit_ref):
        return None
    if category is None or not str(category).strip() or content is None:
        return None
    passed = _compact_names_passed({
        "operation": op, "kind": kind,
        **dict(zip(_GOVERNED_ARGUMENT_KEYS, (verdict, check_by, as_of, until), strict=True)),
    })
    if not passed:
        return None
    try:
        origin_bindings.extract_origin_metadata(str(content))
    except provenance.OriginError:
        return None
    try:
        _canonical_arguments(
            category=category, tags=tags, context=context, relations=relations,
            as_of=as_of, until=until, check_by=check_by,
        )
    except (ObserveMemoryError, ValueError):
        return None  # an invalid argument or date order wins, as `observe_memory` checks them first
    rel_path = page()
    kinds = (_page_kinds_remediation(vault_root, rel_path, category)
             if vault_root is not None and rel_path is not None else None)
    return _compact_metadata_refusal(
        passed=passed, kinds=kinds or _core_kinds_remediation(), with_relations=bool(relations),
        kind_named=kind is not None,
    )


def writes_new_unit(
    op: str, *, validate_only: bool, unit: str | None, unit_ref: str | None,
) -> bool:
    """Whether the call writes a new unit, as `observe_memory` handles it.

    The operations that write one are `add`, `insert` and, without a unit reference, `validate`,
    which previews an add. An insert names by `unit` or `unit_ref` the unit it follows, and its
    write handles it as an add (`_proposal_mode`). An update keeps the unit's own kind and form,
    which only the page knows.
    """
    if validate_only:
        return False
    # nosemgrep: ep-word-membership -- operation names, fixed by the `ObserveOperation` tool schema
    return op == "insert" or (op in ("add", "validate") and unit is None and not unit_ref)


def _canonical_arguments(
    *,
    category: str | list[str] | None,
    tags: list[str] | None,
    context: str | None,
    relations: list[dict[str, Any]] | None,
    as_of: str | None,
    until: str | None,
    check_by: str | None,
) -> tuple[str, tuple[str, ...], str | None, dict[str, str]]:
    """The arguments `observe_memory` canonicalises before it renders, checked in its order.

    Returns the category, tags, context and the dates the call carries, and raises the refusal of
    the first one that is invalid, the date order included. The relations are checked and left to
    the caller. The page's verdict vocabulary, checked between the context and the dates, is left
    to the commit.
    """
    canonical_category = _canonical_category(category)
    canonical_tags = _canonical_tags(tags or [])
    canonical_context = _canonical_context(context)
    dates = {
        key: _canonical_date(str(value), key)
        for key, value in (("check_by", check_by), ("as_of", as_of), ("until", until))
        if value is not None and str(value).strip()
    }
    _require_date_order(dates.get("as_of"), dates.get("until"))
    _canonical_relations(relations or [])
    return canonical_category, canonical_tags, canonical_context, dates


def _require_date_order(as_of: str | None, until: str | None) -> None:
    """Refuse an `until` before its `as_of`; both are canonical ISO dates or None."""
    if as_of and until and dt.date.fromisoformat(until) < dt.date.fromisoformat(as_of):
        raise ObserveMemoryError("INVALID_SEMANTIC_DATE_ORDER", "until must be on or after as_of")


def one_line_refusal(
    arguments: Mapping[str, Any],
    *,
    kept_text: Callable[[Any, Any], tuple[Any, Any]],
) -> ObserveMemoryError | None:
    """The refusal that a compact add's own text is certain to get for its line structure, or None.

    The commit renders the unit as one Markdown line. It refuses blank content and content that
    holds a line break, and it refuses a line that the governed parser splits at another line
    separator, which leaves no unit to read at the anchor. All three follow from the arguments
    alone, and no page can change them. The busy intake runs this before it queues, so the caller
    hears of the refusal at once and not from a failed replay. The line is rendered and read by the
    commit's own code, in an empty page, so the refusal is the commit's.

    A trailing `#tag`, `(context)` or `^name` on one line is not judged here. The commit
    refuses it today, but the documented observation syntax allows trailing tags, so the
    commit stays its judge.

    `kept_text` maps the call's content and context to the text that the commit keeps (the caller
    removes card numbers and credentials). It runs only for a call that this check can judge.

    Only a compact new unit, from an add or an insert, is judged. A rich unit lands at a heading
    level that its page chooses, and a unit with governed fields takes its kind from the page's
    registry, so those stay with the commit. Every other refusal that the arguments decide is left
    to the commit too, so a call that this check passes is not necessarily accepted.
    """
    op = str(arguments.get("operation") or "").strip().lower()
    category, content = arguments.get("category"), arguments.get("content")
    if not writes_new_unit(
        op, validate_only=bool(arguments.get("validate_only")),
        unit=arguments.get("unit"), unit_ref=arguments.get("unit_ref"),
    ):
        return None
    if category is None or not str(category).strip() or content is None:
        return None
    if not _names_compact_kind(arguments.get("kind")) or any(
        str(arguments.get(key) or "").strip() for key in _GOVERNED_ARGUMENT_KEYS
    ):
        # Without a kind, a date moves the unit to a rich kind; any other governed field refuses it.
        return None
    kept_content, kept_context = kept_text(content, arguments.get("context"))
    try:
        text, _origin_block = origin_bindings.extract_origin_metadata(str(kept_content))
        category_key, tags, context, _dates = _canonical_arguments(
            category=category, tags=arguments.get("tags"), context=kept_context,
            relations=arguments.get("relations"), as_of=None, until=None, check_by=None,
        )
    except (provenance.OriginError, ObserveMemoryError, ValueError):
        return None
    fields: dict[str, Any] = {
        "kind": semantic_kinds.compact_kind(), "category": category_key, "content": text.strip(),
        "tags": tags, "context": context, "relations": (),
    }
    # The anchor's spelling cannot change how the content parses, so no page's names are read.
    anchor = _generated_anchor(**fields, existing=set())
    try:
        # The render refuses blank content and a "\n" or "\r" before any parse.
        rendered = _render_unit(**fields, anchor=anchor)
        # The parser reads lines by `str.splitlines`, as `semantic_units` does. A line that it
        # splits is read as no unit at the anchor, or as a unit that does not match the one
        # rendered.
        if rendered.splitlines() != [rendered]:
            _round_tripped_unit(
                semantic_units.parse_semantic_units(_add_compact("", rendered)),
                {**fields, "anchor": anchor},
            )
    except ObserveMemoryError as error:
        return error
    return None


def _page_kinds_remediation(
    vault_root: Path, rel_path: str, category: str | list[str],
) -> str | None:
    """The rich-kind step that `observe_memory` names for this page, or None if it is unreadable."""
    try:
        editable = edit.load_editable(vault_root, rel_path)
        current = semantic_index.selected_parent_index_state(
            vault_root, editable.rel_path, source=editable.original_text
        )
        normalized_category = _canonical_category(category)
    except (edit.EditError, ObserveMemoryError, OSError, ValueError):
        return None
    frontmatter, _body, _ = vault.parse_frontmatter(editable.original_text)
    return _rich_kind_remediation(
        _page_language(current),
        category=normalized_category,
        projects=project_membership.page_projects(frontmatter),
        page_type=_page_type(frontmatter),
    )


def new_unit_kind_refusal(
    vault_root: Path, rel_path: str, frontmatter: dict[Any, Any], *,
    kind: str | None, category: str | list[str] | None, verdict: object = None, check_by: object = None,
    relations: object = None,
) -> ObserveMemoryError | None:
    """The refusal that an add to the page `rel_path`, which has this `frontmatter`, gets for its `kind`, or None.

    It judges the kind as `observe_memory` does for a new unit, by the definitions that the page selects there
    (`semantic_index.selected_parent_index_state`), and parses no unit of the page, so a long page costs no more than
    a short one. A page or definitions that this caller cannot read are left to the commit.
    """
    from .vocabulary import instances

    if egress.page_visibility(vault_root, rel_path) is not egress.PageVisibility.VISIBLE:
        return None
    try:
        definitions = instances.page_definitions(vault_root, rel_path, dict(frontmatter), ("categories", "relations"))
    except (ValueError, OSError):
        return None
    language = definitions.snapshots["categories"].typed
    projects, page_type = project_membership.page_projects(frontmatter), _page_type(frontmatter)
    needs_kind = _needs_kind(verdict, check_by, () if store_mode.store_mode_for_reads(vault_root) else relations)
    try:
        _select_kind(
            language, kind=_kind_of_new_text(
                language, kind, category, projects=projects, page_type=page_type, needs_kind=needs_kind),
            current_unit=None, projects=projects, page_type=page_type,
        )
    except ObserveMemoryError as refusal:
        return refusal
    return None


def _core_kinds_remediation() -> str:
    """The rich-kind step without a page: the core kinds, and the vault's own by reference."""
    kinds = _admitted_kind_keys(
        semantic_language_registry.core_registry(), projects=(), page_type=None
    )
    return f"Pass `kind` with a core rich kind ({', '.join(kinds)}) or one this vault defines."


def _proposal_mode(op: str, *, unit_ref: str | None, unit: str | None) -> str:
    """The operation as the write handles it: a preview that names a unit previews an update."""
    if op == "insert":
        return "add"
    return "update" if op == "validate" and (unit_ref or unit) else op


def _governed_names(**values: Any) -> tuple[str, ...]:
    """The governed arguments that carry a value, named in `_GOVERNED_ARGUMENT_KEYS` order."""
    return tuple(key for key in _GOVERNED_ARGUMENT_KEYS if values.get(key) is not None)


def _page_type(frontmatter: dict[Any, Any]) -> str | None:
    return str(frontmatter["type"]) if frontmatter.get("type") is not None else None


def _page_language(current: Any) -> semantic_language_registry.SemanticLanguageRegistry:
    """The category language that a parent's selected definitions give, else the core one."""
    return (
        current.definitions.snapshots["categories"].typed
        if current.definitions is not None
        else semantic_language_registry.core_registry()
    )


def _canonical_tags(values: list[str]) -> tuple[str, ...]:
    tags: list[str] = []
    seen: set[str] = set()
    for raw in values:
        tag = unicode_forms.normalize("NFKC", str(raw).strip()).casefold()
        valid = bool(
            _TAG_RE.fullmatch(tag)
            and (tag[0].isalpha() or tag[0].isdigit())
            and not tag.endswith("/")
            and "//" not in tag
            and all(char.isalpha() or char.isdigit() or char in "_-/" for char in tag)
        )
        if not valid:
            raise ObserveMemoryError(
                "INVALID_SEMANTIC_TAG", f"invalid compact observation tag: {raw!r}"
            )
        if tag not in seen:
            seen.add(tag)
            tags.append(tag)
    return tuple(tags)


def _canonical_context(value: str | None) -> str | None:
    if value is None:
        return None
    context = str(value).strip()
    if not context or "\n" in context or "\r" in context:
        raise ObserveMemoryError(
            "INVALID_SEMANTIC_CONTEXT", "context must be non-empty single-line text"
        )
    return context


def _liftable_frontmatter_targets(
    rel_registry: relation_registry.RelationRegistry,
    relations: tuple[tuple[str, str], ...],
    *,
    vault_root: Path,
    resolver: Any,
) -> list[tuple[str, str]] | None:
    """Each relation's (field, target) when every one is a source citation, else None.

    A relation lifts only when the registry gives it the closed `sources` behaviour, its core
    relation binds the page's `sources` field forward, and its target names captured material.
    A vault extension takes the field of its core parent, because only the shipped pack binds
    fields. Anything else keeps the compact refusal, so a supersession, an association or an
    evidence link never reaches a page field through this path.
    """
    from . import epistemic_graph, source_closure

    sources_field, _ = epistemic_graph.declared_sources_binding()
    visible = vault.writer_link_visibility(vault_root)
    lifted: list[tuple[str, str]] = []
    for kind, target in relations:
        definition = rel_registry.resolve(kind).definition
        if definition is None or not rel_registry.has_label(kind, "sources"):
            return None
        core = definition if definition.core else rel_registry.core.get(definition.parent or "")
        # The lift writes only the field whose closure the commit verifies; a relation bound to
        # another field keeps the refusal that names the rich form.
        if core is None or (sources_field, "forward") not in core.frontmatter_fields:
            return None
        # A target that is no captured material cannot be cited here; the refusal that names the
        # rich form is the honest answer, where the commit's closure refusal would say to drop it.
        source = source_closure.resolve_reference(
            vault_root, target, resolver=resolver, visible=visible
        ) or source_closure.governed_page(vault_root, target, resolver=resolver, visible=visible)
        if source is None:
            return None
        lifted.append((sources_field, target))
    return lifted


def _lift_frontmatter_targets(
    fm_text: str,
    frontmatter: dict[str, Any],
    lifted: list[tuple[str, str]],
    *,
    vault_root: Path,
    resolver: Any,
) -> tuple[str, list[str], list[str]]:
    """Splice each lifted target into its declared frontmatter field.

    The writer is the same canonical-link normaliser `create_note` runs for its
    `sources` argument, and the value lands in the canonical `[[path]]` form.
    Existing entries keep their bytes; a target the field already cites, in any
    spelling the normaliser reads as the same page, is not duplicated. Returns
    the patched YAML, the rendered links this call cites and any normaliser
    warnings.
    """
    from . import note, record_formats

    grouped: dict[str, list[str]] = {}
    for field, target in lifted:
        grouped.setdefault(field, []).append(target)
    cited: list[str] = []
    warnings: list[str] = []
    for field, targets in grouped.items():
        canonicals, field_warnings = note._normalize_sources(
            targets, vault_root=vault_root, resolver=resolver
        )
        warnings.extend(field_warnings)
        existing_raw = frontmatter.get(field)
        existing_values: list[Any] = (
            []
            if existing_raw is None
            else [existing_raw]
            if isinstance(existing_raw, str)
            else list(existing_raw)
        )
        existing_canonicals, _ = note._normalize_sources(
            [str(value) for value in existing_values], vault_root=vault_root, resolver=resolver
        )
        known = set(existing_canonicals)
        additions: list[str] = []
        for canonical in canonicals:
            rendered = vault.render_wikilink_target(canonical, vault_root)
            cited.append(rendered)
            if canonical in known:
                continue
            additions.append(rendered)
            known.add(canonical)
        if not additions:
            continue
        merged = [
            *existing_values,
            *(f"[[{rendered}]]" for rendered in additions),
        ]
        # `fm_text` conventionally ends on its last content byte while the
        # splice contract takes a terminated block; normalize in both directions.
        fm_text = record_formats.splice_frontmatter_fields(
            fm_text if fm_text.endswith("\n") else fm_text + "\n",
            {field: merged},
        ).removesuffix("\n")
    return fm_text, cited, warnings


def _lifted_relations_outcome(cited: list[str], *, preview: bool) -> str:
    named = ", ".join(cited)
    if preview:
        return f"Committing this will cite {named} in the page's frontmatter."
    return f"Cited {named} in the page's frontmatter."


def _dated_default_outcome(fields: tuple[str, ...], *, preview: bool) -> str:
    """The sentence for a dated observation that the server saved on the dated default kind."""
    saved = "Committing this will save it" if preview else "Saved"
    dates = "dates" if len(fields) > 1 else "date"
    return f"{saved} with its {dates}."


#: The longest part of a replaced line that the reply quotes, in characters: enough to know the line by.
_QUOTED_LINE = 120


def _replaced_outcome(text: str, *, preview: bool) -> str:
    """The sentence that names the line a correction replaced, so that a wrong one is seen at once."""
    line = " ".join(text.split())
    quoted = line if len(line) <= _QUOTED_LINE else f"{line[:_QUOTED_LINE].rstrip()}…"
    return f"{'Committing this will replace' if preview else 'It replaces'} “{quoted}”, which stays readable."


def _unfit_relation(
    registry: relation_registry.RelationRegistry, kind: str, found: relation_registry.RelationResolution,
) -> str:
    """Why a relation cannot join these two ends, and which ones could; it never says what the target is."""
    others = relation_options.such_as(relation_options.named_relations(registry))
    if found.canonical is None or found.definition is None:
        return f"the relation {kind!r} is not known here; use a specific relation that the evidence states{others}"
    definition = found.definition
    limits = [f"{what} {' or '.join(sorted(allowed))}" for allowed, what in (
        (definition.source_kinds, "starts at a unit of kind"), (definition.target_kinds, "ends at a unit of kind"),
        (definition.page_types, "is written on a page of type"),
    ) if allowed]
    if definition.projects:
        limits.append("belongs to certain projects")
    rule = f": it {', '.join(limits)}" if limits else ""
    return f"the relation {kind!r} does not fit these ends{rule}; use another relation that the evidence states{others}"


def _canonical_relations(
    values: list[dict[str, Any]], registry: relation_registry.RelationRegistry | None = None,
) -> tuple[tuple[str, str], ...]:
    """The supplied relations as (kind, target), with a kind that `registry` holds as the registry spells it."""
    relations: list[tuple[str, str]] = []
    for index, value in enumerate(values):
        if not isinstance(value, dict) or set(value) != {"kind", "target"}:
            raise ObserveMemoryError(
                "INVALID_SEMANTIC_RELATION",
                f"relations[{index}] must contain exactly kind and target",
            )
        kind = semantic_language_registry.normalize_label(str(value["kind"]))
        if registry is not None and kind and registry.resolve(kind).status == "unregistered":
            kind = _relation_read(kind, registry)
        target = str(value["target"]).strip()
        if not kind or not target or any(char in target for char in "\r\n"):
            raise ObserveMemoryError(
                "INVALID_SEMANTIC_RELATION",
                f"relations[{index}] has an empty or multiline kind/target",
            )
        relations.append((kind, target))
    return tuple(relations)


def _relation_read(kind: str, registry: relation_registry.RelationRegistry) -> str:
    """The relation that `kind` spells otherwise or can only be a slip of, else `kind`.

    Two relations one letter apart can point opposite ways, such as `cites` and `cited`, so a near word is no answer.
    """
    spellings = word_match.known(registry.keys, registry.aliases)
    core = relation_registry.core_registry()
    if (same := word_match.same_word(kind, spellings, word_match.known(core.keys, core.aliases))) is not None:
        return same
    if (slip := word_match.meant_word(kind, spellings, core.keys)) is None:
        return kind
    word_match.note(f"The relation is {slip}, read from {kind!r}")
    return slip


def _resolve_verdict(
    supplied: str | None,
    current: Any | None,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> str | None:
    """Resolve `verdict` preserve-by-default; an explicit empty string clears it."""
    return _resolve_governed_value(
        supplied,
        current,
        key="verdict",
        normalize=lambda value: _canonical_verdict(value, language),
    )


def _resolve_check_by(supplied: str | None, current: Any | None) -> str | None:
    """Resolve `check_by` preserve-by-default; an explicit empty string clears it."""
    return _resolve_governed_value(
        supplied,
        current,
        key="check_by",
        normalize=_canonical_check_by,
    )


def _resolve_governed_value(
    supplied: str | None,
    current: Any | None,
    *,
    key: str,
    normalize: Any,
) -> str | None:
    """Preserve, clear, or replace one governed metadata value.

    Omission preserves, because the common edit is "fix the wording" and that
    must never cost the author their judgment. An explicit empty string is the
    one way to clear, so removing a verdict stays a deliberate act rather than
    something an incomplete argument list does by accident.

    An authored row the parser rejected has no normalized value to carry
    forward, and dropping it would be exactly the silent deletion this design
    exists to prevent. So an omitted argument over an invalid existing row is
    refused rather than resolved either way.
    """
    if supplied is None:
        if current is None:
            return None
        projected = getattr(current, key, None)
        if projected is None and key in dict(getattr(current, "metadata", {})):
            raise ObserveMemoryError(
                "INVALID_EXISTING_UNIT_METADATA",
                f"the current unit's authored {key} row is not valid, so an "
                "update can neither carry it forward nor drop it silently",
                f"Supply a valid {key} to replace the row, or an empty string "
                "to clear it deliberately.",
            )
        return projected
    if not str(supplied).strip():
        return None
    return normalize(str(supplied))


def _verdict_of_new_text(
    supplied: str | None, language: semantic_language_registry.SemanticLanguageRegistry,
) -> str | None:
    """The verdict of a new line. A word such as `untested` says that there is none yet, and the reply says so.

    Any other word that is no verdict is refused: `disproved` states a result, and the line must not be kept without it.
    """
    if supplied is None or not str(supplied).strip():
        return None
    if language.resolve_label(semantic_labels.VERDICTS, str(supplied)) is None and _says_no_verdict_yet(supplied):
        keys = ", ".join(language.label_keys(semantic_labels.VERDICTS))
        word_match.note(f"The line has no verdict yet, because {supplied!r} says so; the verdicts are {keys}")
        return None
    return _canonical_verdict(str(supplied), language)


def _says_no_verdict_yet(supplied: object) -> bool:
    return word_match.same_word(str(supplied), word_match.known(semantic_labels.no_verdict_yet())) is not None


def _canonical_verdict(
    value: str, language: semantic_language_registry.SemanticLanguageRegistry
) -> str:
    verdict = language.resolve_label(semantic_labels.VERDICTS, value)
    if verdict is None:
        keys = language.label_keys(semantic_labels.VERDICTS)
        spellings = word_match.known(keys)
        shipped = semantic_language_registry.core_registry().label_keys(semantic_labels.VERDICTS)
        if (same := word_match.same_word(value, spellings, shipped)) is not None:
            return same
        if (near := word_match.meant_word(value, spellings, shipped)) is not None:
            word_match.note(f"The verdict is {near}, read from {value!r}")
            return near
        raise ObserveMemoryError(
            "INVALID_SEMANTIC_VERDICT",
            f"verdict must be exactly one of {', '.join(keys)}, as the key or its label",
            semantic_units.verdict_remediation(keys),
        )
    return verdict


def _canonical_check_by(value: str) -> str:
    return _canonical_date(value, "check_by")


def _canonical_date(value: str, key: str) -> str:
    candidate = semantic_units.calendar_date(value)
    if candidate is None:
        message = f"{key} must be one exact ISO calendar date spelled YYYY-MM-DD"
        if key == "as_of":
            message += ". If you only know the month or year, omit as_of and put it in the text"
        raise ObserveMemoryError(
            f"INVALID_SEMANTIC_{key.upper()}",
            message,
        )
    return candidate


def _preserved_metadata(current: Any | None) -> tuple[tuple[str, str], ...]:
    """Authored rows this command does not own, in their authored order."""
    if current is None or getattr(current, "form", None) != "rich":
        return ()
    return tuple(
        (key, value)
        for key, value in dict(current.metadata).items()
        if key not in _OWNED_METADATA_KEYS
    )


def _requested_anchor(
    value: str | None,
    existing: set[str | None],
    *,
    historical_names: unit_anchors.NameReservations | None = None,
) -> str | None:
    if value is None:
        return None
    anchor = str(value).strip()
    if not anchor or _ANCHOR_RE.fullmatch(anchor) is None:
        raise ObserveMemoryError(
            "INVALID_SEMANTIC_ANCHOR",
            f"invalid semantic-unit anchor: {value!r}",
            "Use 1-64 ASCII letters, digits, or hyphens, beginning and ending "
            "alphanumeric.",
        )
    if anchor in existing or (historical_names is not None and historical_names.contains(anchor)):
        raise ObserveMemoryError(
            "DUPLICATE_SEMANTIC_ANCHOR",
            f"another semantic unit on this parent already uses anchor {anchor!r}",
            "Choose an anchor that is unique within the parent page.",
        )
    return anchor


def _generated_anchor(
    kind: str,
    category: str,
    content: str,
    tags: tuple[str, ...],
    context: str | None,
    relations: tuple[tuple[str, str], ...],
    existing: set[str | None],
    *,
    historical_names: unit_anchors.NameReservations | None = None,
    anchor_revision: int | None = None,
) -> str:
    base = _generated_anchor_base(
        kind, category, content, tags, context, relations, anchor_revision,
    )
    if historical_names is not None:
        return historical_names.allocate((base,), existing)[0]
    return semantic_units.available_name(base, existing)


def _generated_anchor_base(
    kind: str,
    category: str,
    content: str,
    tags: tuple[str, ...],
    context: str | None,
    relations: tuple[tuple[str, str], ...],
    anchor_revision: int | None,
) -> str:
    payload = json.dumps(
        [kind, category, content, tags, context, relations],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    prefix = "obs" if kind in semantic_kinds.compact_kinds() else "unit"
    base = f"{prefix}-{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:12]}"
    if anchor_revision is not None:
        return unit_anchors.revision_name(base, anchor_revision)
    return base


def _preserve_block_names(content: str, prior: semantic_units.SemanticUnit | None) -> str:
    """Keep existing Obsidian block names when the unit body is rendered again."""
    if prior is None:
        return content
    if prior.form == "rich":
        if not prior.block_names:
            return content
        previous = prior.span.text[semantic_blocks.body_offset(prior.span.text):]
        if content == prior.content:
            return previous
        return markdown_regions.retain_block_names(previous, content)
    if not prior.anchor:
        return content
    blocks = markdown_regions.obsidian_blocks(content)
    if any(block.name == prior.anchor for block in blocks.names):
        return content
    offset = blocks.first_paragraph_end
    if offset is None:
        raise ObserveMemoryError(
            "UNIT_EMBED_NO_PARAGRAPH",
            "the promoted unit needs a paragraph for its existing block ID",
            "Include a paragraph in the promoted unit's content.",
        )
    return content[:offset] + f" ^{prior.anchor}" + content[offset:]


def _render_unit(
    *,
    kind: str,
    category: str,
    content: str,
    tags: tuple[str, ...],
    context: str | None,
    relations: tuple[tuple[str, str], ...],
    anchor: str,
    verdict: str | None = None,
    check_by: str | None = None,
    as_of: str | None = None,
    until: str | None = None,
    preserved: tuple[tuple[str, str], ...] = (),
    heading_level: int = 2,
) -> str:
    clean_content = content.strip()
    if not clean_content:
        raise ObserveMemoryError("INVALID_OBSERVE_INPUT", "content must not be empty")
    if kind in semantic_kinds.compact_kinds():
        if "\n" in clean_content or "\r" in clean_content:
            raise ObserveMemoryError(
                "INVALID_COMPACT_CONTENT",
                "compact observation content must fit on one Markdown line",
            )
        suffix = "".join(f" #{tag}" for tag in tags)
        if context is not None:
            suffix += f" ({context})"
        return f"- [{category}] {clean_content}{suffix} ^{anchor}"

    heading = kind.replace("_", " ").title()
    metadata = [f"- category: {category}", f"- id: {anchor}"]
    if tags:
        metadata.append(f"- tags: {', '.join(tags)}")
    if context is not None:
        metadata.append(f"- context: {context}")
    if relations:
        metadata.append(
            "- relations: " + ", ".join(f"{rel}: {target}" for rel, target in relations)
        )
    if verdict is not None:
        metadata.append(f"- verdict: {verdict}")
    if check_by is not None:
        metadata.append(f"- check_by: {check_by}")
    if as_of is not None:
        metadata.append(f"- as_of: {as_of}")
    if until is not None:
        metadata.append(f"- until: {until}")
    # Rows this command does not own, re-emitted in their authored order.
    metadata.extend(_metadata_row(key, value) for key, value in preserved)
    return f"{'#' * heading_level} {heading}\n" + "\n".join(metadata) + f"\n\n{clean_content}"


def _metadata_row(key: str, value: str) -> str:
    return f"- {key}: {value}" if value else f"- {key}:"


def _replace_unit(body: str, start: int, end: int, rendered: str) -> str:
    if not 0 <= start <= end <= len(body):
        raise ObserveMemoryError("INVALID_UNIT_SPAN", "unit source span is outside its parent")
    original = body[start:end]
    trailing_newlines = original[len(original.rstrip("\r\n")) :]
    if trailing_newlines and not rendered.endswith(("\n", "\r")):
        rendered += trailing_newlines
    return body[:start] + rendered + body[end:]


def _remove_unit(body: str, start: int, end: int) -> str:
    if not 0 <= start <= end <= len(body):
        raise ObserveMemoryError("INVALID_UNIT_SPAN", "unit source span is outside its parent")
    if end < len(body) and body[end] == "\n":
        end += 1
    return body[:start] + body[end:]


def _add_compact(body: str, rendered: str, *, section_start: int | None = None) -> str:
    sections = _observation_sections(body)
    if section_start is not None:
        sections = [section for section in sections if section.start == section_start]
    if len(sections) > 1:
        raise ObserveMemoryError(
            "AMBIGUOUS_OBSERVATIONS_SECTION",
            "parent contains multiple canonical ## Observations sections",
        )
    if not sections:
        return _append_rich(body, f"## Observations\n\n{rendered}")
    return _insert_observation(body, sections[0].compact_at, rendered)


def _insert_observation(body: str, point: int, rendered: str) -> str:
    before, after = body[:point], body[point:]
    separator = "" if before.endswith("\n\n") else "\n" if before.endswith("\n") else "\n\n"
    tail = "\n" if not after else "\n\n"
    return before + separator + rendered + tail + after


def _insert_after_unit(
    body: str, position: semantic_units.SemanticUnit, rendered: str, *, compact: bool,
) -> str:
    """Insert at the named unit without changing the meaning of the surrounding Markdown."""
    end = position.span.end_offset
    outline = markdown_regions.block_headings(body)
    next_heading = next((start for start, _, _ in outline if start >= end), len(body))
    if (compact and position.form == "rich") or (not compact and body[end:next_heading].strip()):
        raise ObserveMemoryError(
            "UNIT_INSERT_POSITION_INVALID",
            "that position would change the surrounding Markdown units",
            "Choose a unit with the same form or omit the reference "
            "to insert at the end of its section.",
        )
    return _insert_observation(body, end, rendered)


def _end_placement_notice(preview: bool) -> str:
    return ("The observation will go at the end of the note." if preview
            else "The observation is at the end of the note.")


def _fits_nested_block(rendered: str, depth: int) -> bool:
    """Both readers must keep the block whole and see the section that follows it."""
    followed = f"{rendered}\n\n# Following section\n"
    headings = markdown_regions.block_headings(followed)
    semantic = semantic_blocks.scan_semantic_blocks(followed)
    boundary = len(rendered) + 2
    return (
        len(headings) >= 2 and headings[-1][:2] == (boundary, 1)
        and all(level > depth for _, level, _ in headings[1:-1])
        and len(semantic) >= 2 and semantic[0].end_line + 1 == semantic[-1].line
    )


def _place_dated_block(body: str, rendered: str) -> str | None:
    if not _fits_nested_block(rendered, 3):
        return None
    sections = _observation_sections(body)
    outline = markdown_regions.block_headings(body)
    visible = [
        offset for offset, level, title in outline
        if level == 2 and semantic_language_registry.normalize_label(title) == "observations"
    ]
    if not sections and not visible:
        candidate = _append_rich(body, f"## Observations\n\n{rendered}")
        point = len(body)
    elif len(sections) != 1 or visible != [sections[0].start]:
        return None
    else:
        section = sections[0]
        visible_end = next(
            (offset for offset, level, _ in outline if offset > section.start and level <= 2),
            len(body),
        )
        if section.end != visible_end:
            return None
        point = section.end
        candidate = _insert_observation(body, point, rendered)
    return candidate if _shows_rendered_heading(candidate, rendered, point) else None


def _shows_rendered_heading(body: str, rendered: str, point: int) -> bool:
    return any(offset >= point and body.startswith(rendered, offset)
               for offset, _, _ in markdown_regions.block_headings(body))


def _append_visible_record(body: str, rendered: str) -> str:
    candidate = _append_rich(body, rendered)
    if not _shows_rendered_heading(candidate, rendered, len(body)):
        raise _hidden_record_heading()
    return candidate


def _observation_section_containing(body: str, point: int) -> _ObservationSection | None:
    return next(
        (section for section in _observation_sections(body) if section.start < point < section.end),
        None,
    )


def _guard_nested_observation_span(body: str, unit: semantic_units.SemanticUnit) -> None:
    level = unit.level or 2
    start, end = unit.span.start_offset, unit.span.end_offset
    if level <= 2 or _observation_section_containing(body, start) is None:
        return
    outline = markdown_regions.block_headings(body)
    if not any(offset == start and depth == level for offset, depth, _ in outline):
        raise _hidden_record_heading()
    if any(start < offset < end and depth <= level for offset, depth, _ in outline):
        raise ObserveMemoryError(
            "AMBIGUOUS_SEMANTIC_UNIT_CONTENT",
            "the record crosses a Markdown section boundary",
            "Separate the heading from the record with a page edit, then read the unit and retry.",
        )


def _hidden_record_heading() -> ObserveMemoryError:
    return ObserveMemoryError(
        "INVALID_SEMANTIC_UNIT",
        "the note's Markdown hides the record heading",
        "Close the unfinished Markdown block, then retry.",
    )


def _append_rich(body: str, rendered: str) -> str:
    separator = _append_separator(body)
    return f"{body}{separator}{rendered}\n"


def _append_separator(body: str) -> str:
    if not body or body.endswith("\n\n"):
        return ""
    return "\n" if body.endswith("\n") else "\n\n"


@dataclass(frozen=True, slots=True)
class _ObservationSection:
    start: int
    compact_at: int
    end: int


def _observation_sections(body: str) -> list[_ObservationSection]:
    """The start, compact line insertion point and end of each canonical section."""
    lines = body.splitlines(keepends=True)
    sections = []
    offset = 0
    headings: list[tuple[int, int, str]] = []
    fence_char: str | None = None
    fence_length = 0
    for line in lines:
        text = line.rstrip("\r\n")
        fence = _FENCE_RE.match(text)
        if fence_char is not None:
            if (
                fence is not None
                and fence.group("fence")[0] == fence_char
                and len(fence.group("fence")) >= fence_length
                and not fence.group("info").strip()
            ):
                fence_char = None
                fence_length = 0
            offset += len(line)
            continue
        if fence is not None:
            marker = fence.group("fence")
            fence_char = marker[0]
            fence_length = len(marker)
            offset += len(line)
            continue
        heading = markdown_regions.heading_line(text, " \t")
        if heading is not None:
            headings.append((offset, heading[0], heading[1].strip()))
        offset += len(line)
    for index, (start, level, title) in enumerate(headings):
        if level != 2 or semantic_language_registry.normalize_label(title) != "observations":
            continue
        end = len(body)
        first_child = None
        for candidate_index in range(index + 1, len(headings)):
            candidate_start, candidate_level, _ = headings[candidate_index]
            if candidate_level <= level:
                end = candidate_start
                break
            if first_child is None:
                first_child = candidate_start
        compact_at = end if first_child is None else first_child
        sections.append(_ObservationSection(start, compact_at, end))
    return sections


def _rebuild_source(
    original: str,
    fm_text: str,
    body: str,
    *,
    today: dt.date,
) -> str:
    date = today.isoformat()
    updated = (
        _UPDATED_RE.sub(f"updated: {date}", fm_text, count=1)
        if _UPDATED_RE.search(fm_text)
        else fm_text.rstrip() + f"\nupdated: {date}"
    )
    newline = vault.document_newline(original)
    blank_line = bool(
        re.match(r"^---\r?\n.*?\r?\n---\r?\n\r?\n", original, re.DOTALL)
    )
    final_body = body if body.endswith(newline) else body + newline
    return vault.render_frontmatter_document(
        updated, final_body, newline=newline, blank_line=blank_line
    )


def _unit_by_anchor(document: Any, anchor: str | None) -> Any | None:
    if anchor is None:
        return None
    matches = [unit for unit in document.units if unit.anchor == anchor]
    return matches[0] if len(matches) == 1 else None


def _read_back_unit(document: Any, anchor: str | None) -> Any:
    """The rendered unit at `anchor` as the governed parser reads it, refused when it reads none."""
    unit = _unit_by_anchor(document, anchor)
    if unit is None:
        diagnostics = [item.code for item in document.errors]
        raise ObserveMemoryError(
            "INVALID_SEMANTIC_UNIT",
            "rendered unit did not round-trip through the governed parser"
            + (f" ({', '.join(diagnostics)})" if diagnostics else ""),
        )
    return unit


def _round_tripped_unit(document: Any, expected: Mapping[str, Any]) -> Any:
    """The rendered unit as the governed parser reads it back, refused unless it matches."""
    unit = _read_back_unit(document, expected["anchor"])
    _assert_round_trip(unit, **expected)
    return unit


def _assert_round_trip(
    unit: Any,
    *,
    kind: str,
    category: str,
    content: str,
    tags: tuple[str, ...],
    context: str | None,
    relations: tuple[tuple[str, str], ...],
    anchor: str | None,
    verdict: str | None = None,
    check_by: str | None = None,
    as_of: str | None = None,
    until: str | None = None,
    preserved: tuple[tuple[str, str], ...] = (),
) -> None:
    relation_values = tuple((item.kind, item.target) for item in unit.relations)
    compact = kind in semantic_kinds.compact_kinds()
    authored_names: set[str] = set()
    if not compact and "^" in content:
        # A rich block name is authored syntax. The parser compares the logical body without it.
        blocks = markdown_regions.obsidian_blocks(content)
        content = blocks.without_names(content).strip()
        authored_names.update(block.name for block in blocks.names)
    common_matches = bool(
        unit.kind == kind
        and _authored_categories(unit) == category
        and unit.content == content
        and authored_names.issubset(unit.block_names)
        and unit.anchor == anchor
        and relation_values == relations
    )
    if compact:
        matches = (
            common_matches and unit.tags == tags and unit.context == context
        ) or _suffix_read_from_text(
            unit, kind=kind, category=category, content=content, tags=tags, context=context,
            relation_values=relation_values, relations=relations, anchor=anchor,
        )
    else:
        # Preserved rows are part of the expectation, so a reconstruction that
        # drops one fails the write instead of round-tripping its own deletion.
        expected_metadata = {
            "category": category,
            "id": anchor,
            **({"tags": ", ".join(tags)} if tags else {}),
            **({"context": context} if context is not None else {}),
            **(
                {
                    "relations": ", ".join(
                        f"{relation}: {target}" for relation, target in relations
                    )
                }
                if relations
                else {}
            ),
            **({"verdict": verdict} if verdict is not None else {}),
            **({"check_by": check_by} if check_by is not None else {}),
            **({"as_of": as_of} if as_of is not None else {}),
            **({"until": until} if until is not None else {}),
            **dict(preserved),
        }
        matches = (
            common_matches
            and dict(unit.metadata) == expected_metadata
            and unit.verdict == verdict
            and unit.check_by == check_by
            and unit.as_of == as_of
            and unit.until == until
        )
    if not matches:
        raise ObserveMemoryError(
            "AMBIGUOUS_SEMANTIC_UNIT_CONTENT",
            "unit fields collide with Markdown suffix, metadata, or heading syntax",
            "Move reserved trailing syntax into explicit tags/context/relations fields "
            "or select content that round-trips without reinterpretation.",
        )


def _suffix_read_from_text(
    unit: Any,
    *,
    kind: str,
    category: str,
    content: str,
    tags: tuple[str, ...],
    context: str | None,
    relation_values: tuple[tuple[str, str], ...],
    relations: tuple[tuple[str, str], ...],
    anchor: str | None,
) -> bool:
    """Whether the parser read trailing tags or context out of the text and changed nothing else.

    The parse is accepted when the fields it read render the very line that the arguments rendered:
    nothing the caller wrote was moved or dropped, and only where the text ends reads as syntax.
    """
    if (
        unit.kind != kind
        or _authored_categories(unit) != category
        or unit.anchor != anchor
        or relation_values != relations
        or unit.tags[len(unit.tags) - len(tags) :] != tags
        or (context is not None and unit.context != context)
    ):
        return False

    def line(text: str, line_tags: tuple[str, ...], line_context: str | None) -> str:
        return _render_unit(
            kind=kind, category=category, content=text, tags=line_tags, context=line_context,
            relations=(), anchor=anchor or "",
        )

    return line(unit.content, unit.tags, unit.context) == line(content, tags, context)


def _suffix_read_fields(
    unit: Any, tags: tuple[str, ...], context: str | None,
) -> dict[str, Any] | None:
    """The tags and context that the parser read out of the text, or None when it read none."""
    read_tags = list(unit.tags[: len(unit.tags) - len(tags)])
    read_context = unit.context if context is None else None
    if not read_tags and read_context is None:
        return None
    return {"tags": read_tags, "context": read_context}


def _suffix_read_outcome(read: Mapping[str, Any], *, preview: bool) -> str:
    """The sentence that names what the parser read from the end of the text."""
    named = [f"#{tag}" for tag in read["tags"]]
    what = ["tags"] if named else []
    if read["context"] is not None:
        named.append(f"({read['context']})")
        what.append("the context")
    verb = ("would read", "would save") if preview else ("read", "saved")
    return (
        f"The text ends with {' '.join(named)}; Evermatter {verb[0]} that as {' and '.join(what)} "
        f"and {verb[1]} the line as you wrote it."
    )


#: How many dropped relations the outcome sentence names before it counts the rest.
_DROPPED_RELATIONS_NAMED = 5


def _dropped_relations_outcome(dropped: tuple[tuple[str, str], ...], *, compact: bool) -> str:
    """The sentence for an update that omits `relations` while its unit had some.

    An accepted update names the optional relations it dropped. Validation refuses an update
    that drops a required assessed-claim relation. A rich unit keeps relations when the call
    sends them again; a compact observation carries none.
    """
    named = "; ".join(f"{kind}: {target}" for kind, target in dropped[:_DROPPED_RELATIONS_NAMED])
    more = len(dropped) - _DROPPED_RELATIONS_NAMED
    if more > 0:
        named += f"; and {more} more"
    count = f"{len(dropped)} relation{'s' if len(dropped) > 1 else ''}"
    if compact:
        return (
            f"This update makes the unit a compact observation, which has no `relations:` line, so "
            f"it loses {count} ({named})."
        )
    # `edit_note` carries `links` but no `kind`, and an update that sends relations must name its
    # rich kind, so on the listed tools the only way back is the unit's `relations:` line in the
    # page body.
    if capabilities.current_tool_shape() == "grouped":
        restore = "to keep them, send them again in `relations`, with the unit's `kind`"
    else:
        restore = (
            "to restore them, write them back on the unit's `relations:` line in the page body "
            "with "
            f"{capabilities.active_tools_text('edit_memory')}"
        )
    return (
        f"This update drops {count} the unit had ({named}). An update replaces a unit's "
        f"relations: {restore}."
    )


#: The fields of an unchanged link reply that the agent's next call may take.
#: The rest are diagnostics.
#: The release gate binds `unit_ref` to its page by `path` and `after_hash`, so all three stay
#: together.
_NOTHING_CHANGED_FIELDS = ("path", "mutated", "after_hash", "unit_ref", "unit_id", "warnings")


def _unrecorded_review_warnings(preflight: semantic_writes.ExistingPreflight) -> list[str]:
    """What the reply to a call that changed nothing owes for the link review sent with it."""
    warnings = relation_review.review_field_warnings(preflight.review_fields)
    # Equal reviews before and after: the page's own record already holds this decision.
    decided = preflight.requested_decision is not None
    if decided and preflight.after_review != preflight.before_review:
        spelled = semantic_contract.spells_unlinked_reason()
        sent = "unlinked reason" if spelled else "relation review"
        warnings.append(f"Nothing was written, so the {sent} was not recorded.")
    return warnings


def _nothing_changed_reply(result: dict[str, Any], *, links: int, kept: bool) -> dict[str, Any]:
    """The reply to a call that changed nothing, naming the `links` it asked for: outcome first.

    With `kept`, a stored link is no part of what the call asked for; the reply's warnings name it.
    """
    if kept:
        summary = "The observation keeps a link that this call left out"
    elif links:
        summary = "The link is already recorded" if links == 1 else "The links are already recorded"
    else:
        summary = "The observation already says this"
    return {
        "user_summary": f"{summary}; nothing changed.",
        "input_already_present": True,
        **{key: result[key] for key in _NOTHING_CHANGED_FIELDS if key in result},
        "diagnostics": {
            key: value for key, value in result.items() if key not in _NOTHING_CHANGED_FIELDS
        },
    }


def _result(
    *,
    operation: str,
    path: str,
    before_hash: str,
    after_hash: str,
    mutated: bool,
    unit: Any | None,
    removed_unit: Any | None,
    semantic: dict[str, Any],
    dropped_relations: tuple[tuple[str, str], ...] = (),
    dropped_outcome: str | None = None,
    lifted_cited: list[str] | None = None,
    lifted_outcome: str | None = None,
    dated_default_kind: str | None = None,
    dated_default_outcome: str | None = None,
    placement_outcome: str | None = None,
    replaced_outcome: str | None = None,
    suffix_read: Mapping[str, Any] | None = None,
    suffix_outcome: str | None = None,
    broken_links: tuple[list[dict[str, str]], int] | None = ([], 0),
    timings: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "operation": operation,
        "path": path,
        "mutated": mutated,
        "before_hash": before_hash,
        "after_hash": after_hash,
        "semantic": semantic,
    }
    if dropped_relations:
        value["relations_dropped"] = [
            {"kind": kind, "target": target} for kind, target in dropped_relations
        ]
        value["outcome"] = dropped_outcome
    elif lifted_cited and lifted_outcome is not None:
        value["relations_cited"] = lifted_cited
        value["outcome"] = lifted_outcome
    elif dated_default_kind is not None and dated_default_outcome is not None:
        value["kind_defaulted"] = dated_default_kind
        value["outcome"] = dated_default_outcome
    if replaced_outcome is not None:
        value["line_replaced"] = True
        value["outcome"] = replaced_outcome
    if placement_outcome is not None:
        value["observation_at_end"] = True
        outcome = value.get("outcome")
        value["outcome"] = f"{outcome} {placement_outcome}" if outcome else placement_outcome
    if suffix_read is not None and suffix_outcome is not None:
        value["suffix_read"] = dict(suffix_read)
        outcome = value.get("outcome")
        value["outcome"] = f"{outcome} {suffix_outcome}" if outcome else suffix_outcome
    if (broken := unit_references.broken_links_report(broken_links)) is not None:
        sentence = broken.pop("outcome")
        value.update(broken)
        outcome = value.get("outcome")
        value["outcome"] = f"{outcome} {sentence}" if outcome else sentence
    if timings is not None:
        value["timings"] = timings
    if warnings:
        value["warnings"] = warnings
    if unit is not None:
        value["unit_ref"] = unit.unit_ref
        value["unit_id"] = unit_id(unit)
        value["unit"] = unit.to_dict()
    if removed_unit is not None:
        value["removed_unit_ref"] = removed_unit.unit_ref
        value["removed_unit_id"] = unit_id(removed_unit)
        value["removed_unit"] = removed_unit.to_dict()
    return value
