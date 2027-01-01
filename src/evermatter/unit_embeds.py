"""Write and expand unit embeds through the shared page and graph readers."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import replace
from itertools import chain, islice
from pathlib import Path
from sqlite3 import Connection

from . import (
    context_refs,
    edit,
    epistemic_graph,
    markdown_regions,
    relocation_proof,
    request_budget,
    semantic_blocks,
    semantic_units,
    semantic_writes,
    source_corrections,
    unit_references,
    vault,
)
from .cli_ops import OpError
from .governance import egress, trusted_views
from .graph_released import governed_reads
from .unit_edges import StoredPlan
from .vault_store import mode, read, relationships, unit_anchors
from .vault_store.write import Expect

# The page expansion contract fixes both bounds, including repeated embeds.
EXPANSION_LIMIT = 64
EXPANSION_BYTES = 256 * 1024
#: The most embeds that a reply names after it stopped.
NAMED_LIMIT = 200


def _choose_block(
    page, unit: semantic_units.SemanticUnit, anchor: str, physical: Counter[str], other_names: set[str],
    historical: unit_anchors.NameReservations,
) -> str:
    if unit.form == "compact":
        return anchor
    body_offset = semantic_blocks.body_offset(unit.span.text)
    blocks = markdown_regions.obsidian_blocks(unit.span.text[body_offset:])
    for block in blocks.names:
        if physical[block.name] == 1 and block.name not in other_names:
            return block.name
    if blocks.first_paragraph_end is None:
        raise OpError(
            "UNIT_EMBED_NO_PARAGRAPH", "the rich unit has no paragraph to embed",
            "Write a unit-level link to the unit instead.",
        )
    used = physical.keys() | other_names
    name = anchor
    if not markdown_regions.is_block_name(name) or name in used or historical.contains(name):
        # Hashed in the stored spelling, so a unit gets the same block name before and after the
        # emitted scheme changed.
        stored = context_refs.stored(str(unit.unit_ref))
        base = "block-" + hashlib.sha256(stored.encode()).hexdigest()[:12]
        [name] = historical.allocate((base,), used)
    start = unit.span.start_offset + body_offset
    marker = blocks.first_paragraph_marker
    end = blocks.first_paragraph_end if marker is None else marker.end
    page.edits.append((start + blocks.first_paragraph_end, start + end, f" ^{name}"))
    return name


def embed(
    root: Path, *, path: str, unit_ref: str, expected_hash: str | None,
    expected_revision: int | None, expected_fingerprint: str | None, reason: str | None,
    validate_only: bool = False, transition_token: str | None = None,
) -> dict:
    """Add one embed and the home block ID it needs, atomically.

    `validate_only` previews the embed and writes nothing; its `transition_token` commits that exact embed.
    """
    from .observe_memory import (
        _RelationshipPage,
        _splice_relationship_anchors,
        profile_preview_step,
    )

    if not mode.store_mode_for_reads(root):
        raise OpError("UNIT_STORE_MODE_REQUIRED", "this operation requires a store-mode vault")
    transition_token = relocation_proof.open_token(root, "embed", transition_token)
    located = unit_references.locate(root, unit_ref, expected_fingerprint=expected_fingerprint)
    raw, guard, state, unit = located.raw, located.guard, located.state, located.unit
    home = state.path
    physical = Counter(marker.name for marker in markdown_regions.obsidian_blocks(state.body).names)
    others = {item.anchor for item in state.document.units if item is not unit and item.anchor}
    with read.snapshot(root) as snapshot:
        history = relationships.anchor_names(snapshot.connection, (home,)).get(home, set())
        parent = state.document.parent_ref
        home_meta = snapshot.page_meta(home)
        historical = unit_anchors.NameReservations(
            home_meta.revision if home_meta is not None else 0,
            lambda proposed: unit_anchors.reserved_names(snapshot.connection, parent, proposed),
        )
        others.update(historical.lookup(physical))
        page = _RelationshipPage(raw, state, guard, used=physical.keys() | others | history,
                                 historical_names=historical)
        anchor = page.anchor(unit)
        block = _choose_block(page, unit, anchor, physical, others, historical)
    updated = _splice_relationship_anchors(page) if page.edits else raw

    try:
        destination = edit.load_editable(root, path, expected_hash=expected_hash)
    except edit.EditError as error:
        raise OpError(error.code, error.reason) from error
    destination_meta = read.owned_meta(root, destination.rel_path)
    if destination_meta is None or (expected_revision is not None and (
        type(expected_revision) is not int or expected_revision != destination_meta.revision
    )):
        raise OpError("STALE_PAGE_REVISION", "the destination does not have the expected revision; read it again")
    if destination_meta.sha256 != destination.raw_hash:
        raise OpError("STALE_PAGE_REVISION", "the destination changed while it was read")
    same = home == destination.rel_path
    writes = ()
    if page.edits:
        try:
            if home_meta is None:
                raise ValueError("the store does not hold the unit's home")
            if vault.in_append_only_tree(home) is not None:
                raise ValueError("the unit's home is append-only")
            proposed = unit_references.plan_reference_edit(root, home, updated, guard)
        except (ValueError, OSError) as error:
            raise OpError("UNIT_PAGE_NOT_WRITABLE", f"the unit needs a block ID in {home}, which cannot be edited") from error
        if not same:
            writes = (proposed,)
    text = updated if same else destination.raw_text
    newline = vault.document_newline(text)
    target = vault._wikilink_path_key(home)
    embed_text = f"![[{target}#^{block}]]"
    prefix = text.rstrip("\r\n")
    after = prefix + newline * 2 + embed_text + newline
    # The home's written bytes are in the key, so a preview's token commits only the anchor that preview showed.
    written = vault.content_hash(updated) if writes else ""
    plan = StoredPlan(
        hashlib.sha256(f"{unit_ref}\0{home}\0{guard.expected_content_hash}\0{block}\0{written}".encode()).hexdigest(),
        writes=writes, guards=(guard,), target_paths=(home,),
    )
    preflight = semantic_writes.preflight_existing(
        root, path=destination.rel_path, after_source=after, operation="edit",
        expected_before_hash=destination.raw_hash, relationship_plan=plan,
        transition_token=transition_token, validate_only=validate_only, profile_step=profile_preview_step("embed"),
    )
    if validate_only:
        from .unit_moves import relocation_preview

        shown = [(destination.rel_path, destination.raw_text, after)]
        if writes:
            shown.append((home, raw, updated))
        return relocation_preview(root, {
            "operation": "embed", "path": destination.rel_path, "embed": embed_text,
            "unit_ref": semantic_units._anchored_unit_ref(state.document.parent_ref, anchor),
        }, preflight, shown, home=home, same_page_append_at=len(prefix) if same and page.edits else None)
    expectations = {destination.rel_path: Expect(revision=destination_meta.revision, sha256=destination_meta.sha256)}
    if home_meta is not None:
        expectations[home] = Expect(revision=home_meta.revision, sha256=guard.expected_content_hash)
    landings = ()
    if unit.anchor is None:
        landings = (unit_anchors.AnchorLanding.proposed(
            unit_ref, home, anchor, state.parent_ref, require_projected=False,
            semantic_fingerprint=unit.fingerprint,
        ),)
    preflight = replace(preflight, store_expectations=expectations, anchor_landings=landings)
    committed = semantic_writes.commit_existing(root, preflight=preflight, history_reason=reason)
    return {
        "operation": "embed", "path": destination.rel_path, "mutated": committed.mutated,
        "unit_ref": semantic_units._anchored_unit_ref(state.document.parent_ref, anchor), "embed": embed_text,
        "before_hash": destination.raw_hash, "after_hash": vault.content_hash(preflight.after_source),
        "semantic": committed.as_dict(),
    }


def _authored_embeds(body: str, path: str) -> Iterator[tuple[str, str]]:
    for match in vault.iter_body_wikilinks(body, check=request_budget.checkpoint):
        start = match.start()
        if start and body[start - 1] == "!":
            address, fragment = epistemic_graph._split_target_fragment(match.group(0))
            if fragment.startswith("^") and semantic_units.is_unit_anchor_shaped(fragment):
                yield address or path, fragment


def _slice_rows(
    tx: Connection, ranges: dict[tuple[str, str], tuple[str, int, int, str]],
) -> dict[tuple[str, str], bytes]:
    """Read the exact logical unit spans in one indexed join to committed pages."""
    if not ranges:
        return {}
    keys = list(ranges)
    rows = tx.execute(
        "SELECT wanted.key, substr(CAST(substr("
        "replace(replace(CAST(p.body AS TEXT), char(13)||char(10), char(10)), char(13), char(10)),"
        "json_extract(wanted.value, '$[1]') + 1, json_extract(wanted.value, '$[2]')) AS BLOB), 1, ?) "
        f"FROM json_each(?) AS wanted CROSS JOIN {trusted_views.source(tx, 'store_pages')} AS p "  # noqa: S608
        "ON p.path = json_extract(wanted.value, '$[0]') "
        "AND p.sha256 = json_extract(wanted.value, '$[3]')",
        (EXPANSION_BYTES + 1, json.dumps(list(ranges.values()))),
    )
    return {keys[index]: body for index, body in rows}


def _allowed_span(parent, unit: semantic_units.UnitStructure) -> bool:
    carriers = parent.metadata.get("prose_carriers") or {}
    ranges = (*carriers.get("owned", ()), *carriers.get("withheld", ()))
    return not any(start < unit.end_offset and unit.start_offset < end for start, end in ranges)


def _released_ranges(root: Path, view: epistemic_graph.GraphView, addresses: list[tuple[str, str]]):
    """Land one bounded window against the reader's selected graph."""
    destinations: dict[str, str | None] = {}
    landed: dict[tuple[str, str], tuple[str, str] | None] = {}
    if not view._land_unit_addresses(set(addresses), destinations, landed):
        raise epistemic_graph.GraphSnapshotUnavailable("an embed target is not current")
    endpoints = [landed.get((destinations[address], fragment)) for address, fragment in addresses]
    candidates = {key for key in endpoints if key is not None}
    allowed = egress.full_release_among(root, {key[0] for key in candidates}, require_unstripped=True)
    ranges = {}
    selected = {}
    for path in allowed:
        parent = view.parent(path)
        if parent is None:
            continue
        start = parent.metadata.get("source_body_start")
        if type(start) is not int or start < 0:
            raise epistemic_graph.GraphSnapshotUnavailable("an embed target needs current source offsets")
        for unit in parent.structure.units:
            key = path, epistemic_graph._candidate_key(path, unit.occurrence_key, unit.form)
            if key not in candidates or not _allowed_span(parent, unit):
                continue
            ranges[key] = (
                path, start + unit.start_offset, unit.end_offset - unit.start_offset,
                parent.metadata["parent_source_hash"],
            )
            selected[key] = unit
    return endpoints, ranges, selected


def _expand(
    root: Path, tx: Connection, addresses: Iterator[tuple[str, str]], *,
    authored: Callable[[], Iterator[tuple[str, str]]], governed: bool = False,
) -> dict:
    """Expand `addresses`. `authored` gives the same embeds of the page again, for the ones that do not show."""
    view = epistemic_graph.GraphView(root, tx, keep=egress.restricted_release_filter(root),
                                    check=request_budget.checkpoint, governed=governed,
                                    replaced=source_corrections.silence(root))
    ordered: list[tuple[int, tuple[str, str] | None]] = []
    ranges = {}
    selected = {}
    found = missing = 0
    scanned = 0
    stopped = None
    # Scan at most one shared lookup window for an authored page. Missing
    # targets do not spend expansion slots, but their resolution takes work.
    while not stopped and (batch := list(islice(addresses, min(EXPANSION_LIMIT + 1, read.KEYS_PER_QUERY - scanned)))):
        scanned += len(batch)
        endpoints, available, units = _released_ranges(root, view, batch)
        for place, endpoint in enumerate(endpoints, start=scanned - len(batch)):
            if endpoint not in available:
                missing += 1
                if missing <= EXPANSION_LIMIT:
                    ordered.append((place, None))
                continue
            if found == EXPANSION_LIMIT:
                stopped = "embed_limit"
                break
            ordered.append((place, endpoint))
            ranges[endpoint] = available[endpoint]
            selected[endpoint] = units[endpoint]
            found += 1
    if stopped is None and scanned == read.KEYS_PER_QUERY and next(addresses, None) is not None:
        stopped = "scan_limit"
    # A missing unit never uses an expansion slot. The unfilled slots carry
    # bounded placeholders for hidden and genuinely absent targets alike.
    placeholders = EXPANSION_LIMIT - found
    if stopped is None and missing > placeholders:
        stopped = "embed_limit"
    bodies = _slice_rows(tx, ranges)
    items = []
    shown = set()
    remaining = EXPANSION_BYTES
    for place, endpoint in ordered:
        if endpoint is None:
            if placeholders:
                items.append({"status": "missing"})
                shown.add(place)
                placeholders -= 1
            continue
        body = bodies.get(endpoint)
        unit = selected[endpoint]
        if body is None:
            return {"state": "lag", "items": []}
        if len(body) > remaining:
            stopped = "byte_limit"
            break
        if hashlib.sha256(body).hexdigest() != unit.source_hash:
            return {"state": "lag", "items": []}
        items.append({"status": "found", "unit_ref": unit.unit_ref, "markdown": body.decode("utf-8")})
        shown.add(place)
        remaining -= len(body)
    return {"state": "ready", "items": items, "stopped": stopped, **(_not_shown(authored(), shown) if stopped else {})}


def _not_shown(authored: Iterator[tuple[str, str]], shown: set[int]) -> dict:
    """How many embeds a stopped expansion leaves out, and the page and block of each as the author wrote them.

    Nothing here looks a target up, so a withheld one and one that does not exist stand alike.
    """
    from .capabilities import active_call_text

    left = [(page, block) for place, (page, block) in enumerate(authored) if place not in shown]
    call = active_call_text("read_memory", {"path": "<page>", "unit_ref": "<unit_ref>"})
    more = f" The list names the first {NAMED_LIMIT}; the text of the page holds the others." if len(left) > NAMED_LIMIT else ""
    return {
        "not_shown": len(left),
        "rest": f"Not shown here: {len(left)} of the embeds of this page. To open one, call {call} with the page and unit_ref "
                f"of its entry in not_shown_embeds.{more}",
        "not_shown_embeds": [{"page": page, "unit_ref": f"#{block}"} for page, block in left[:NAMED_LIMIT]],
    }


def expand(root: Path, path: str, body: str) -> dict:
    """Expand only the released page's first-level unit embeds."""
    if not mode.store_mode_for_reads(root):
        raise OpError("UNIT_STORE_MODE_REQUIRED", "unit embed expansion requires a store-mode vault")
    addresses = _authored_embeds(body, path)
    first = next(addresses, None)
    if first is None:
        return {"state": "ready", "items": [], "stopped": None}
    with (
        governed_reads(root) as governed, read.snapshot(root) as snapshot, egress.release_decision_context(root),
    ):
        try:
            # Answer read that reads as exact (the embedded unit's text): during a pass the page reports lag,
            # never an embed that a stale parent's unit identity could misplace.
            read.require_current_parser(snapshot.connection, exact=True)
            return _expand(
                root, snapshot.connection, chain((first,), addresses),
                authored=lambda: _authored_embeds(body, path), governed=governed,
            )
        except epistemic_graph.GraphSnapshotUnavailable:
            return {"state": "lag", "items": []}
        except OpError as error:
            if error.code != read.DERIVED_BEHIND:
                raise
            return {"state": "lag", "items": []}
