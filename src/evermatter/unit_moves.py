"""Move one unit and its writable referrers in the existing page transaction."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Collection, Iterable
from dataclasses import replace
from functools import partial
from itertools import groupby
from pathlib import Path

from . import (
    context_refs,
    edit,
    epistemic_graph,
    markdown_regions,
    provenance,
    relocation_proof,
    request_budget,
    semantic_blocks,
    semantic_index,
    semantic_units,
    semantic_writes,
    unit_references,
    vault,
)
from .cli_ops import OpError
from .governance import egress
from .graph_released import governed_reads
from .move_file import mover_view
from .unit_edges import StoredPlan
from .vault_store import batch, derivation, mode, read, rederive, relationships, unit_anchors
from .vault_store.write import Expect


def _referrers(
    snapshot: read.StoreSnapshot, root: Path, unit: semantic_units.SemanticUnit, home: str,
    scope: Callable[[str], bool] | None, limit: int,
) -> dict[str, set[str]]:
    if not unit.anchor:
        return {}
    conn = snapshot.connection
    try:
        if rederive.owner_schema_behind(conn, required_version=rederive.UNIT_LINKS_OWNER_VERSION):
            raise epistemic_graph.GraphSnapshotUnavailable("the unit link owner upgrade is pending")
        referrers = {}
        total = 0
        # The move holds the request's snapshot, which this joins: a restricted caller's referrers are read
        # from the pages it is released, so a withheld referrer spends none of the move limit.
        with governed_reads(root) as governed:
            view = epistemic_graph.GraphView(
                root, conn, keep=scope, check=request_budget.checkpoint, governed=governed,
            )
            links = view.visible_unit_links(
                home, incoming=True, bindings={epistemic_graph._unit_candidate_key(home, unit): None},
            )
            for source, group in groupby(links, key=lambda item: item[0]):
                total += 1
                if total <= limit:
                    referrers[source] = {link.raw_target for _, link in group}
        if total > limit:
            raise OpError(
                "UNIT_MOVE_TOO_WIDE", f"{total} referring pages are in scope. The move limit is {limit}.",
                "Embed the unit from the destination instead.", details={"referring_pages": total, "limit": limit},
            )
        return referrers
    except (epistemic_graph.GraphSnapshotUnavailable, request_budget.ReadBudgetExhausted) as error:
        raise OpError(read.DERIVED_BEHIND, "the current unit referrers are unavailable", "Retry the move.") from error


def _rename_anchor(text: str, unit: semantic_units.SemanticUnit, anchor: str) -> str:
    from .observe_memory import _rich_id_edit

    if unit.form == "compact":
        if unit.anchor is None:
            return text + " ^" + anchor
        suffix = "^" + unit.anchor
        if not text.endswith(suffix):
            raise OpError("STALE_UNIT_REFERENCE", "the unit's compact anchor changed; read it again")
        return text[:-len(suffix)] + "^" + anchor
    if unit.anchor is None:
        start, _, insert = _rich_id_edit(text, replace(unit, span=replace(
            unit.span, start_offset=0, end_offset=len(text),
        )), anchor)
        return text[:start] + insert + text[start:]
    stop = semantic_blocks.body_offset(text)
    prefix = text[:stop].splitlines(keepends=True)
    ids = [index for index, line in enumerate(prefix) if semantic_units.rich_metadata_key(line) == "id"]
    if len(ids) != 1:
        raise OpError("AMBIGUOUS_UNIT_REFERENCE", "the moved unit needs one authored id row")
    prefix[ids[0]] = f"- id: {anchor}\n"
    return "".join(prefix) + text[stop:]


def _render_moved_unit(
    unit: semantic_units.SemanticUnit, taken: set[str], home: str, destination: str,
    historical: unit_anchors.NameReservations,
) -> tuple[str, str, dict[str, str], dict[str, str]]:
    from .observe_memory import _generated_anchor

    anchor = unit.anchor
    if anchor is None or anchor in taken:
        anchor = _generated_anchor(
            unit.kind, unit.category_key, unit.content, unit.tags, unit.context, (), taken,
            historical_names=historical,
        )
    text = unit.span.text.rstrip("\r\n")
    if anchor != unit.anchor:
        text = _rename_anchor(text, unit, anchor)
    names = {unit.anchor: anchor} if unit.anchor is not None else {}
    blocks = {unit.anchor or anchor: anchor} if unit.form == "compact" else {}
    if unit.form == "rich" and unit.block_names:
        body_at = semantic_blocks.body_offset(text)
        used = taken | {anchor} | set(unit.block_names)
        edits = []
        markers = markdown_regions.obsidian_blocks(text[body_at:]).names
        blocks.update({marker.name: marker.name for marker in markers})
        renamed = [marker for marker in markers if marker.name in taken]
        # Hashed in the stored spelling, so a block gets the same name before and after the emitted
        # scheme changed.
        stored = context_refs.stored(str(unit.unit_ref))
        allocated = historical.allocate((
            "block-" + hashlib.sha256(f"{stored}#{marker.name}".encode()).hexdigest()[:12]
            for marker in renamed
        ), used)
        for marker, name in zip(renamed, allocated, strict=True):
            token = "^" + marker.name
            at = text.rfind(token, body_at + marker.start, body_at + marker.end)
            edits.append((at, at + len(token), "^" + name))
            blocks[marker.name] = name
        for start, stop, replacement in sorted(edits, reverse=True):
            text = text[:start] + replacement + text[stop:]
        names.update(blocks)
    text, _ = _rewrite(text, names, destination, anchor=anchor, blocks=blocks, local_home=home)
    return text, anchor, names, blocks


def _rewrite(
    text: str, names: dict[str, str], destination: str, *, anchor: str, blocks: dict[str, str],
    targets: Collection[str] = (), local_home: str | None = None,
) -> tuple[str, bool]:
    complete = True

    def replacement(raw: str, embed: bool) -> tuple[str, str] | None:
        nonlocal complete
        address, fragment = epistemic_graph._split_target_fragment(raw)
        if raw not in targets and (local_home is None or address or not fragment):
            return None
        name = fragment.removeprefix("^")
        if name in names or raw in targets:
            moved_name = names.get(name, anchor)
            if embed:
                physical = markdown_regions.physical_block_name(blocks.get(name, name), blocks.values())
                if physical is None:
                    complete = False
                    return None
                moved_name = physical
            return destination, "^" + moved_name
        return None if local_home is None else (local_home, fragment)

    rewritten = rewrite_selected_links(text, replacement)
    return rewritten, complete


def rewrite_selected_links(text: str, target: Callable[[str, bool], tuple[str, str] | None]) -> str:
    """Replace the selected authored addresses while preserving embed syntax and labels."""
    edits = []
    for start, end in vault.rewritable_link_ranges(text):
        raw = text[start + 2:end - 2]
        resolved = target(raw.strip(), start > 0 and text[start - 1] == "!")
        if resolved is None:
            continue
        path, fragment = resolved
        _, separator, label = raw.partition("|")
        edits.append((start, end, f"[[{vault._wikilink_path_key(path)}#{fragment}{separator}{label}]]"))
    for start, end, replacement in reversed(edits):
        text = text[:start] + replacement + text[end:]
    return text


def _body_text(raw: str, body: str) -> str:
    original = vault.parse_frontmatter(raw)[1]
    newline = vault.document_newline(raw)
    return raw[:len(raw) - len(original)] + body.replace("\n", newline)


_PREVIEW_INPUT_CHARS = 2 * 1024 * 1024
_PREVIEW_OUTPUT_CHARS = 64 * 1024
_REFERRER_BATCH_BYTES = 2 * 1024 * 1024


def _preview_lines(text: str) -> list[str]:
    # CommonMark keeps characters such as U+2028 inside a physical Markdown line.
    return vault.markdown_lf(text).removesuffix("\n").split("\n") if text else []


def _primary_line_change(before: list[str], after: list[str]) -> tuple[list[str], list[str]] | None:
    start = end = 0
    shared = min(len(before), len(after))
    while start < shared and before[start] == after[start]:
        start += 1
    while start + end < shared and before[-end - 1] == after[-end - 1]:
        end += 1
    removed = before[start:len(before) - end]
    added = after[start:len(after) - end]
    # A shared interior line needs alignment. Omitting that row keeps the preview bounded and exact.
    return (removed, added) if set(removed).isdisjoint(added) else None


def _same_page_embed_line_change(
    before: str, after: str, old_lines: list[str], new_lines: list[str], append_at: int,
) -> tuple[list[str], list[str]] | None:
    # Split complete line lists so the newline that ends an unterminated line adds no blank line.
    old_end = len(_preview_lines(before.rstrip("\r\n")))
    new_end = len(_preview_lines(after[:append_at]))
    anchor = _primary_line_change(old_lines[:old_end], new_lines[:new_end])
    tail = _primary_line_change(old_lines[old_end:], new_lines[new_end:])
    if anchor is None or tail is None:
        return None
    return anchor[0] + tail[0], anchor[1] + tail[1]


def changed_lines(
    pages: Iterable[tuple[str, str, str]], *, referrers: Collection[str] = (),
    same_page_append_at: int | None = None,
) -> tuple[list[dict], bool]:
    """Render exact changed lines where their positions can be proved within the preview allowance."""
    shown = []
    complete = True
    input_remaining, output_remaining = _PREVIEW_INPUT_CHARS, _PREVIEW_OUTPUT_CHARS
    for path, before, after in pages:
        request_budget.checkpoint()
        size = len(before) + len(after)
        if size > input_remaining:
            complete = False
            continue
        input_remaining -= size
        if provenance.has_reserved_opener(before) or provenance.has_reserved_opener(after):
            complete = False
            continue
        old_lines, new_lines = _preview_lines(before), _preview_lines(after)
        if path in referrers:
            # Referrer rewrites replace link targets in place. A changed line count invalidates that proof.
            if len(old_lines) != len(new_lines):
                complete = False
                continue
            pairs = [(old, new) for old, new in zip(old_lines, new_lines, strict=True) if old != new]
            removed, added = [old for old, _ in pairs], [new for _, new in pairs]
        else:
            if same_page_append_at is None:
                change = _primary_line_change(old_lines, new_lines)
            else:
                change = _same_page_embed_line_change(before, after, old_lines, new_lines, same_page_append_at)
            if change is None:
                complete = False
                continue
            removed, added = change
        if not (removed or added):
            continue
        size = len(path) + sum(len(line) + 4 for lines in (removed, added) for line in lines)
        if size > output_remaining:
            complete = False
            continue
        output_remaining -= size
        shown.append({"path": path, "removed": removed, "added": added})
    return shown, complete


def relocation_preview(
    root: Path, reply: dict, preflight: semantic_writes.ExistingPreflight, shown: Iterable[tuple[str, str, str]], *,
    home: str, referrers: Collection[str] = (), complete: bool = True, same_page_append_at: int | None = None,
) -> dict:
    """An embed's or a move's visible edits and a token that binds the full write plan.

    `complete` is False when planning has already omitted a diff row.
    """
    from . import capabilities

    preflight.require_contract()
    # The visible diff may omit referrers. Check every proposed page before offering a token.
    plan = preflight.relationship_plan
    assert plan is not None
    writes = [*plan.writes, preflight.primary_write(root)]
    try:
        vault._require_distinct_destinations(writes)
    except vault.PathGuardError as error:
        raise OpError(error.code, error.reason, "Give the colliding pages different names, then preview again.") from error
    try:
        batch.validate_write_access(root, writes)
    except (OSError, ValueError) as error:
        raise OpError(
            "UNIT_PAGE_NOT_WRITABLE",
            "The operation needs write access to every page it changes. Check the home and destination.",
        ) from error
    semantic = preflight.as_dict()
    # The unsigned inner token is only for semantic preflight. The caller must echo the signed proof below.
    semantic.pop("transition_token", None)
    # A relocation commits with `transition_token`, never with `review`, and a public caller previews on the read
    # door, so "the same call" would only preview again: the step names the call that commits.
    if "next_action" in semantic:
        public = capabilities.current_tool_shape() == "public"
        semantic["next_action"] = semantic["next_action"].replace(
            semantic_writes.PROFILE_PREVIEW_NEXT_ACTION,
            semantic_writes.profile_preview_next_action(
                "`transition_token` set to this preview's top-level `transition_token`",
                "the same operation and arguments to manage_memory" if public else "the same call without validate_only",
                relocation=True,
            ),
        )
        semantic.pop("review_token", None)
    pages, rendered_all = changed_lines(shown, referrers=referrers, same_page_append_at=same_page_append_at)
    return egress.RelocationPreview({
        **reply, "mutated": False, "pages": pages, "pages_complete": complete and rendered_all,
        "transition_token": relocation_proof.issue(root, reply["operation"], preflight.transition_token),
        "semantic": semantic,
    }, (home, reply["path"]))


def _revision(
    snapshot: read.StoreSnapshot, path: str, digest: str, wanted: int | None = None,
) -> Expect:
    meta = snapshot.page_meta(path)
    if meta is None or meta.sha256 != digest or (wanted is not None and (
        type(wanted) is not int or wanted != meta.revision
    )):
        raise OpError("STALE_PAGE_REVISION", "a page changed during the move; read it again")
    return Expect(revision=meta.revision, sha256=meta.sha256)


def move(
    root: Path, *, path: str, unit_ref: str, expected_hash: str | None, expected_revision: int | None,
    expected_fingerprint: str | None, reason: str | None, validate_only: bool = False,
    transition_token: str | None = None,
) -> dict:
    """Relocate the unit, retaining its stable ID and current typed relationships.

    `validate_only` previews the move and writes nothing; its `transition_token` commits that exact move.
    """
    from .observe_memory import (
        _add_compact,
        _append_visible_record,
        _guard_nested_observation_span,
        _remove_unit,
    )

    if not mode.store_mode_for_reads(root):
        raise OpError("UNIT_STORE_MODE_REQUIRED", "this operation requires a store-mode vault")
    transition_token = relocation_proof.open_token(root, "move", transition_token)
    with read.request_snapshot(root), read.snapshot(root) as snapshot:
        # A move needs all incoming references, even if the old parser indexed none.
        read.require_current_parser(snapshot.connection, exact=True)
        located = unit_references.locate(root, unit_ref, expected_fingerprint=expected_fingerprint)
        home, unit = located.state.path, located.unit
        if vault.in_append_only_tree(home) is not None:
            raise OpError("UNIT_PAGE_NOT_WRITABLE", f"the unit's home, {home}, is append-only")
        try:
            target = edit.load_editable(root, path, expected_hash=expected_hash)
        except edit.EditError as error:
            raise OpError(error.code, error.reason) from error
        destination = target.rel_path
        from .write_intake_bound_target import remember_hash

        remember_hash(root, destination, target.raw_hash)
        if home == destination:
            raise OpError("UNIT_ALREADY_HOME", "the unit already lives on the destination page")
        destination_expect = _revision(snapshot, destination, target.raw_hash, expected_revision)
        _, destination_guard = vault.read_guarded_text(root, target.abs_path)
        state = semantic_index.selected_parent_index_state(root, destination, source=target.raw_text)
        by_page = relationships.anchor_names(snapshot.connection, (home, destination))
        taken = by_page.get(destination, set()) | {item.anchor for item in state.document.units if item.anchor}
        assert destination_expect.revision is not None
        historical = unit_anchors.NameReservations(
            destination_expect.revision,
            partial(unit_anchors.reserved_names, snapshot.connection, state.document.parent_ref),
        )
        candidates = set(unit.block_names)
        if unit.anchor is not None:
            candidates.add(unit.anchor)
        taken.update(historical.lookup(candidates))
        taken.update(marker.name for marker in markdown_regions.obsidian_blocks(state.body).names)
        actual_body = vault.parse_frontmatter(located.raw.replace("\r\n", "\n").replace("\r", "\n"))[1]
        raw_unit = replace(unit, span=replace(unit.span, text=actual_body[unit.span.start_offset:unit.span.end_offset]))
        rendered, anchor, names, blocks = _render_moved_unit(raw_unit, taken, home, destination, historical)
        view = mover_view(root)
        # The configured bound is calibrated against the boundary hold before release.
        limit = int(os.environ.get("EVERMATTER_UNIT_MOVE_MAX_REFERRERS", "100"))
        with request_budget.bound_to(derivation.READ_WAIT_SECONDS):
            referrers = _referrers(snapshot, root, unit, home, view.scope, limit)
        _guard_nested_observation_span(actual_body, unit)
        home_body = _remove_unit(actual_body, unit.span.start_offset, unit.span.end_offset)
        rewrite = partial(_rewrite, names=names, destination=destination, anchor=anchor, blocks=blocks)
        home_body, home_complete = rewrite(home_body, targets=referrers.pop(home, set()))
        target_body, destination_complete = rewrite(target.body, targets=referrers.pop(destination, set()))
        target_body = (
            _add_compact(target_body, rendered) if unit.form == "compact"
            else _append_visible_record(target_body, rendered)
        )
        new_home = _body_text(located.raw, home_body)
        new_destination = edit.render_editable(target, target_body, target.fm_text)
        after = semantic_index.selected_parent_index_state(
            root, destination, source=new_destination, bind_references=False,
        )
        current_ref = semantic_units._anchored_unit_ref(after.document.parent_ref, anchor)
        result_unit = after.document.resolve_unit(current_ref).unit
        if result_unit is None or result_unit.form != unit.form or result_unit.kind != unit.kind:
            raise OpError("INVALID_SEMANTIC_UNIT", "the destination does not recognize the moved unit")
        planned = [vault.PlannedWrite(root / destination, new_destination, guard=destination_guard)]
        preview_edits = {}
        preview_remaining = _PREVIEW_INPUT_CHARS
        all_preview_edits = True
        expect = {
            home: _revision(snapshot, home, located.guard.expected_content_hash),
            destination: destination_expect,
        }
        left = [path for path, complete in ((home, home_complete), (destination, destination_complete)) if not complete]
        # Preserve the pinned guards while loading referrer bodies in byte-bounded, traversal-ordered batches.
        with snapshot.prefetch(referrers, max_bytes=_REFERRER_BATCH_BYTES):
            for referrer, targets in referrers.items():
                if vault.in_append_only_tree(referrer) is not None:
                    left.append(referrer)
                    continue
                try:
                    raw, guard = vault.read_guarded_text(root, root / referrer)
                    original_body = vault.parse_frontmatter(raw)[1]
                    rewritten_body, complete = rewrite(original_body, targets=targets)
                    rewritten = raw[:len(raw) - len(original_body)] + rewritten_body
                    if rewritten == raw:
                        left.append(referrer)
                        continue
                    change = unit_references.plan_reference_edit(root, referrer, rewritten, guard)
                except (OSError, ValueError):
                    left.append(referrer)
                    continue
                if not complete:
                    left.append(referrer)
                planned.append(change)
                if validate_only:
                    size = len(raw) + len(rewritten)
                    if size <= preview_remaining:
                        preview_edits[referrer] = (raw, rewritten)
                        preview_remaining -= size
                    else:
                        all_preview_edits = False
                expect[referrer] = _revision(snapshot, referrer, guard.expected_content_hash)

        # A commit reports only unresolved links. A preview also shows each visible rewrite.
        visible = set(left).union(preview_edits)
        if visible and view.visible is not None:
            with snapshot.prefetch(visible, max_bytes=_REFERRER_BATCH_BYTES):
                visible.intersection_update(egress.admitted(view.visible, visible))

        previous = None
        if unit.anchor is not None:
            locations = {(home, unit.anchor, located.state.parent_ref), (home, unit.anchor, None)}
            identities = relationships.identities_at(snapshot.connection, locations)
            previous = identities.get((home, unit.anchor, located.state.parent_ref)) or identities.get((home, unit.anchor, None))
        old_ref = unit.unit_ref
        assert old_ref is not None
        first = unit_anchors.AnchorLanding.proposed(
            old_ref, destination, anchor, after.parent_ref, require_projected=False,
            semantic_fingerprint=unit.fingerprint if unit.anchor is None else None,
        )
        if previous is not None:
            first = replace(first, identity=replace(first.identity, id=previous.id), previous=previous)
        all_old_refs = {semantic_units._anchored_unit_ref(located.state.document.parent_ref, name) for name in names}
        landings = (first, *(replace(first, old_ref=ref, previous=None, legacy_ref=None)
                             for ref in sorted(all_old_refs - {old_ref})))
        # Two spellings of a link can rewrite to the same bytes but remove different lines.
        writes = []
        for change in planned:
            path_key = change.path.relative_to(root).as_posix()
            writes.append((path_key, expect[path_key].sha256, vault.content_hash(str(change.content))))
        key = hashlib.sha256(json.dumps([old_ref, destination, anchor, sorted(writes)]).encode()).hexdigest()
        plan = StoredPlan(key, writes=tuple(planned), anchor_landings=landings, moved_unit_refs=(old_ref,))
    from .observe_memory import profile_preview_step

    preflight = semantic_writes.preflight_existing(
        root, path=home, after_source=new_home, operation="edit",
        expected_before_hash=located.guard.expected_content_hash, relationship_plan=plan,
        transition_token=transition_token, validate_only=validate_only, profile_step=profile_preview_step("move"),
        # Referrer types can be hidden from the mover. The required proof depends on the named endpoints.
        profile_pages=(destination,),
    )
    unchanged = [path for path in left if path in visible]
    if validate_only:
        shown = [(home, located.raw, new_home), (destination, target.raw_text, new_destination)]
        shown.extend((path, before, after) for path, (before, after) in preview_edits.items() if path in visible)
        return relocation_preview(
            root,
            {"operation": "move", "path": destination, "unit_ref": current_ref, "unchanged_referrers": unchanged},
            preflight, shown, home=home, referrers=preview_edits.keys(),
            complete=all_preview_edits and visible.issuperset(preview_edits),
        )
    preflight = replace(preflight, store_expectations=expect, anchor_landings=landings)
    committed = semantic_writes.commit_existing(root, preflight=preflight, history_reason=reason)
    return {
        "operation": "move", "path": destination, "unit_ref": current_ref, "mutated": committed.mutated,
        "unchanged_referrers": unchanged,
        "semantic": committed.as_dict(),
    }
